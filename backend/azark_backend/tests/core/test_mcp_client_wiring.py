"""
Phase M2 Core MCP Client Wiring Tests (STDIO + Streamable HTTP via pinned mcp==2.3.0).
Verifies real protocol calls, allowlist filtering, ToolContract mapping, SecretVault
redaction, Sentinel EgressPolicy private/metadata IP blocking, repo_allowlist, timeout,
offline graceful failure, and mcp.* EventBus lifecycle events.
"""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, List

import pytest

from core.events.local_broker import LocalEventBroker
from core.security.vault import SecretVault
from nexus.infrastructure.adapters.mcp_adapter import McpNexusAdapter, McpServerRegistration

_STDIO_SERVER_SOURCE = r"""
import json, os, sys, time

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    mid = msg.get("id")
    method = msg.get("method", "")
    params = msg.get("params") or {}
    if method == "initialize":
        resp = {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "protocolVersion": params.get("protocolVersion", "2025-11-25"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "mini-stdio", "version": "1.0.0"},
            },
        }
    elif mid is None:
        continue
    elif method == "tools/list":
        resp = {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "tools": [
                    {
                        "name": "ping_repo",
                        "description": "Read-only ping tool",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"owner": {"type": "string"}, "repo": {"type": "string"}},
                            "required": ["owner", "repo"],
                        },
                    },
                    {
                        "name": "slow_op",
                        "description": "Sleeps to test timeout",
                        "inputSchema": {"type": "object", "properties": {}},
                    },
                    {
                        "name": "unlisted_danger",
                        "description": "Must be filtered out by allowlist",
                        "inputSchema": {"type": "object", "properties": {}},
                    },
                ]
            },
        }
    elif method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "slow_op":
            time.sleep(3.0)
        resp = {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps({
                            "ok": True,
                            "tool": name,
                            "args": args,
                            "has_secret_env": bool(os.environ.get("TEST_MCP_TOKEN")),
                        }),
                    }
                ],
                "isError": False,
            },
        }
    else:
        resp = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "not found"}}
    print(json.dumps(resp), flush=True)
"""


def _write_stdio_echo_server(tmp_path: Path) -> Path:
    script = tmp_path / "mini_stdio_mcp.py"
    script.write_text(_STDIO_SERVER_SOURCE.lstrip(), encoding="utf-8")
    return script


@pytest.mark.asyncio
async def test_mcp_stdio_real_client_list_call_repo_guard_timeout_and_events(tmp_path: Path, monkeypatch):
    secret_val = "ghp_SUPER_SECRET_TEST_TOKEN_999"
    monkeypatch.setenv("AZARK_TEST_MCP_SECRET", secret_val)

    bus = LocalEventBroker()
    captured_events: List[Any] = []
    bus.subscribe("*", lambda evt: captured_events.append(evt))

    server_script = _write_stdio_echo_server(tmp_path)
    adapter = McpNexusAdapter(event_bus=bus, vault=SecretVault())
    adapter.register_server(
        McpServerRegistration(
            server_id="local_git_ro",
            transport="stdio",
            command=[sys.executable, str(server_script)],
            allowed_tools=["ping_repo", "slow_op"],
            env_secret_keys={"TEST_MCP_TOKEN": "AZARK_TEST_MCP_SECRET"},
            repo_allowlist=["example-org/roadmap_os"],
            read_only=True,
            timeout_seconds=1.5,
            pinned_version="1.0.0",
        )
    )

    listed = await adapter.execute("list_tools", {"server_id": "local_git_ro", "task_id": "t-m2-1"})
    assert listed.success is True, listed.error
    names = {t["namespaced_name"] for t in listed.output["tools"]}
    assert names == {"local_git_ro.ping_repo", "local_git_ro.slow_op"}

    ok = await adapter.execute(
        "call_tool",
        {
            "server_id": "local_git_ro",
            "tool_name": "ping_repo",
            "arguments": {"owner": "example-org", "repo": "roadmap_os"},
            "task_id": "t-m2-1",
        },
    )
    assert ok.success is True, ok.error
    parsed_out = json.loads(ok.output["result"]["content"][0]["text"])
    assert parsed_out["ok"] is True
    assert parsed_out["has_secret_env"] is True

    blocked_repo = await adapter.execute(
        "call_tool",
        {
            "server_id": "local_git_ro",
            "tool_name": "ping_repo",
            "arguments": {"owner": "otherorg", "repo": "otherrepo"},
            "task_id": "t-m2-1",
        },
    )
    assert blocked_repo.success is False
    assert "repo_allowlist" in (blocked_repo.error or "")

    timed_out = await adapter.execute(
        "call_tool",
        {"server_id": "local_git_ro", "tool_name": "slow_op", "arguments": {}, "task_id": "t-m2-1"},
    )
    assert timed_out.success is False
    assert "timed out" in (timed_out.error or "").lower() or "failed" in (timed_out.error or "").lower()

    event_types = [e.type for e in captured_events]
    assert "mcp.server.connected" in event_types
    assert "mcp.server.catalog_refreshed" in event_types
    assert "mcp.tool.started" in event_types
    assert "mcp.tool.succeeded" in event_types
    assert "mcp.tool.blocked" in event_types
    assert "mcp.tool.failed" in event_types
    assert secret_val not in json.dumps([e.data for e in captured_events], default=str)
    assert secret_val not in json.dumps(adapter.audit_log, default=str)


@pytest.mark.asyncio
async def test_mcp_streamable_http_real_client_auth_egress_and_offline_failure(monkeypatch):
    expected_token = "azark-http-mcp-secret-2026"
    monkeypatch.setenv("AZARK_HTTP_MCP_TOKEN", expected_token)
    seen_auth_headers: List[str] = []

    class _MiniMcpHttpHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            self.send_response(405)
            self.end_headers()

        def do_POST(self) -> None:
            auth = self.headers.get("Authorization", "")
            seen_auth_headers.append(auth)
            if auth != f"Bearer {expected_token}":
                self.send_response(401)
                self.end_headers()
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            mid = body.get("id")
            method = body.get("method", "")
            params = body.get("params") or {}
            if mid is None and method.startswith("notifications/"):
                self.send_response(202)
                self.end_headers()
                return
            if method == "initialize":
                res = {
                    "jsonrpc": "2.0",
                    "id": mid,
                    "result": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "mini-http", "version": "1.0.0"},
                    },
                }
            elif method == "tools/list":
                res = {
                    "jsonrpc": "2.0",
                    "id": mid,
                    "result": {
                        "tools": [
                            {
                                "name": "get_repo_meta",
                                "description": "Get repo metadata",
                                "inputSchema": {"type": "object", "properties": {"repo": {"type": "string"}}},
                            }
                        ]
                    },
                }
            elif method == "tools/call":
                res = {
                    "jsonrpc": "2.0",
                    "id": mid,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps({"repo": params.get("arguments", {}).get("repo"), "visibility": "private"})}],
                        "isError": False,
                    },
                }
            else:
                res = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "unknown"}}

            raw = json.dumps(res).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Mcp-Session-Id", "sess-test-1")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_DELETE(self) -> None:
            self.send_response(204)
            self.end_headers()

    httpd = HTTPServer(("127.0.0.1", 0), _MiniMcpHttpHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    try:
        adapter = McpNexusAdapter(vault=SecretVault())
        adapter.register_server(
            McpServerRegistration(
                server_id="http_local_mcp",
                transport="streamable_http",
                endpoint_or_cmd=f"http://127.0.0.1:{port}/mcp",
                allowed_tools=["get_repo_meta"],
                auth_secret_key="AZARK_HTTP_MCP_TOKEN",
                allow_localhost=True,
                read_only=True,
                timeout_seconds=5.0,
            )
        )
        adapter.register_server(
            McpServerRegistration(
                server_id="ssrf_metadata",
                transport="streamable_http",
                endpoint_or_cmd="https://169.254.169.254/latest/meta-data",
                allowed_tools=["read"],
                allowed_hosts=["169.254.169.254"],
                allow_localhost=False,
                read_only=True,
            )
        )
        adapter.register_server(
            McpServerRegistration(
                server_id="offline_server",
                transport="streamable_http",
                endpoint_or_cmd="http://127.0.0.1:1/mcp",
                allowed_tools=["get_repo_meta"],
                allow_localhost=True,
                read_only=True,
                timeout_seconds=1.5,
            )
        )

        listed = await adapter.execute("list_tools", {"server_id": "http_local_mcp"})
        assert listed.success is True, listed.error
        assert listed.output["tools"][0]["namespaced_name"] == "http_local_mcp.get_repo_meta"

        called = await adapter.execute(
            "call_tool",
            {"server_id": "http_local_mcp", "tool_name": "get_repo_meta", "arguments": {"repo": "roadmap_os"}},
        )
        assert called.success is True, called.error
        assert f"Bearer {expected_token}" in seen_auth_headers
        assert expected_token not in json.dumps(adapter.audit_log, default=str)

        blocked_ssrf = await adapter.execute(
            "call_tool",
            {"server_id": "ssrf_metadata", "tool_name": "read", "arguments": {}},
        )
        assert blocked_ssrf.success is False
        assert "EgressPolicy" in (blocked_ssrf.error or "")

        offline_res = await adapter.execute(
            "call_tool",
            {"server_id": "offline_server", "tool_name": "get_repo_meta", "arguments": {}},
        )
        assert offline_res.success is False
    finally:
        httpd.shutdown()
        httpd.server_close()
