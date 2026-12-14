"""
Phase M4 GitHub Read-Only MCP Connector Tests (github/github-mcp-server).
Verifies:
1. Default-Deny registration when GITHUB_MCP_RO_TOKEN is absent.
2. Read-only allowlist & repo_allowlist enforcement (blocks out-of-scope repos and missing scope).
3. Mutating GitHub tools blocked fail-closed with full audit trail.
4. Invalid/missing token rejection with zero secret leakage.
5. Read success over Streamable HTTP with Bearer token + X-MCP-Readonly header + mcp.* events.
6. Offline / ISOLATED NetworkProfile graceful fail-closed behavior.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Dict, List

import pytest

from core.events.local_broker import LocalEventBroker
from core.security.egress.state import NetworkSecurityState
from core.security.egress.types import NetworkProfile
from core.security.vault import SecretVault
from nexus.infrastructure.adapters.mcp_adapter import (
    GITHUB_RO_ALLOWED_TOOLS,
    McpNexusAdapter,
    build_github_readonly_registration,
)


def _start_mock_github_mcp_server(valid_token: str) -> tuple[HTTPServer, int, List[Dict[str, str]]]:
    seen_headers: List[Dict[str, str]] = []

    class _GitHubMcpHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            self.send_response(405)
            self.end_headers()

        def do_POST(self) -> None:
            auth = self.headers.get("Authorization", "")
            ro_hdr = self.headers.get("X-MCP-Readonly", "")
            seen_headers.append({"authorization": auth, "x-mcp-readonly": ro_hdr})
            if auth != f"Bearer {valid_token}":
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
                        "serverInfo": {"name": "github-mcp-server", "version": "1.0.0"},
                    },
                }
            elif method == "tools/list":
                res = {
                    "jsonrpc": "2.0",
                    "id": mid,
                    "result": {
                        "tools": [
                            {
                                "name": "get_file_contents",
                                "description": "Read file contents from repository",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {
                                        "owner": {"type": "string"},
                                        "repo": {"type": "string"},
                                        "path": {"type": "string"},
                                    },
                                    "required": ["owner", "repo", "path"],
                                },
                            },
                            {
                                "name": "list_commits",
                                "description": "List commits on repository",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {"owner": {"type": "string"}, "repo": {"type": "string"}},
                                    "required": ["owner", "repo"],
                                },
                            },
                            {
                                "name": "create_issue",
                                "description": "Mutating tool that must be filtered out",
                                "inputSchema": {"type": "object", "properties": {}},
                            },
                            {
                                "name": "push_files",
                                "description": "Mutating tool that must be filtered out",
                                "inputSchema": {"type": "object", "properties": {}},
                            },
                        ]
                    },
                }
            elif method == "tools/call":
                t_name = params.get("name")
                t_args = params.get("arguments") or {}
                res = {
                    "jsonrpc": "2.0",
                    "id": mid,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {
                                        "tool": t_name,
                                        "repo": f"{t_args.get('owner')}/{t_args.get('repo')}",
                                        "path": t_args.get("path", ""),
                                        "readonly_header": ro_hdr,
                                    }
                                ),
                            }
                        ],
                        "isError": False,
                    },
                }
            else:
                res = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "not found"}}

            raw = json.dumps(res).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Mcp-Session-Id", "gh-ro-sess-1")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_DELETE(self) -> None:
            self.send_response(204)
            self.end_headers()

    httpd = HTTPServer(("127.0.0.1", 0), _GitHubMcpHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port, seen_headers


@pytest.mark.asyncio
async def test_github_ro_default_deny_when_token_missing(monkeypatch):
    monkeypatch.setenv("GITHUB_MCP_RO_TOKEN", "")
    adapter = McpNexusAdapter(vault=SecretVault())
    spec = adapter.register_github_readonly_from_env()
    assert spec.server_id == "github_ro"
    assert spec.read_only is True
    assert spec.enabled is False
    assert spec.repo_allowlist == []
    scope_ok, scope_error = adapter._check_repo_allowlist(
        build_github_readonly_registration(enabled=True),
        {"owner": "example-org", "repo": "roadmap_os"},
    )
    assert scope_ok is False
    assert "repo_allowlist" in (scope_error or "")

    # Calling while disabled must fail closed
    res = await adapter.execute(
        "call_tool",
        {
            "server_id": "github_ro",
            "tool_name": "list_commits",
            "arguments": {"owner": "example-org", "repo": "roadmap_os"},
        },
    )
    assert res.success is False
    assert "disabled" in (res.error or "").lower()


@pytest.mark.asyncio
async def test_github_ro_read_success_mutation_block_repo_guard_and_invalid_token(monkeypatch):
    valid_token = "github_pat_RO_TEST_TOKEN_NEVER_LEAK_2026"
    httpd, port, seen_headers = _start_mock_github_mcp_server(valid_token)
    bus = LocalEventBroker()
    events: List[Any] = []
    bus.subscribe("*", lambda evt: events.append(evt))

    try:
        monkeypatch.setenv("GITHUB_MCP_RO_TOKEN", valid_token)
        adapter = McpNexusAdapter(event_bus=bus, vault=SecretVault())
        adapter.register_server(
            build_github_readonly_registration(
                repo_allowlist=["example-org/roadmap_os"],
                enabled=True,
                endpoint=f"http://127.0.0.1:{port}/mcp/",
                allow_localhost=True,
                timeout_seconds=5.0,
            )
        )

        # 1. list_tools filters out mutating tools (create_issue, push_files)
        listed = await adapter.execute("list_tools", {"server_id": "github_ro", "task_id": "m4-t1"})
        assert listed.success is True, listed.error
        discovered = {t["namespaced_name"] for t in listed.output["tools"]}
        assert discovered == {"github_ro.get_file_contents", "github_ro.list_commits"}

        # 2. Read allowlisted repository succeeds and sends X-MCP-Readonly: true
        read_ok = await adapter.execute(
            "call_tool",
            {
                "server_id": "github_ro",
                "tool_name": "get_file_contents",
                "arguments": {
                    "owner": "example-org",
                    "repo": "roadmap_os",
                    "path": "backend/azark_backend/requirements.txt",
                },
                "task_id": "m4-t1",
            },
        )
        assert read_ok.success is True, read_ok.error
        payload = json.loads(read_ok.output["result"]["content"][0]["text"])
        assert payload["repo"] == "example-org/roadmap_os"
        assert payload["readonly_header"] == "true"
        assert any(h["x-mcp-readonly"] == "true" for h in seen_headers)

        # 3. Repository outside allowlist blocked fail-closed
        out_repo = await adapter.execute(
            "call_tool",
            {
                "server_id": "github_ro",
                "tool_name": "list_commits",
                "arguments": {"owner": "torvalds", "repo": "linux"},
                "task_id": "m4-t1",
            },
        )
        assert out_repo.success is False
        assert "repo_allowlist" in (out_repo.error or "")

        # 4. Missing repository scope blocked fail-closed (require_repo_scope=True)
        no_scope = await adapter.execute(
            "call_tool",
            {
                "server_id": "github_ro",
                "tool_name": "list_commits",
                "arguments": {},
                "task_id": "m4-t1",
            },
        )
        assert no_scope.success is False
        assert "repo_allowlist" in (no_scope.error or "")

        # 5. Mutating tools rejected fail-closed
        for mut_tool in ("create_issue", "push_files", "merge_pull_request", "create_or_update_file"):
            assert mut_tool not in GITHUB_RO_ALLOWED_TOOLS
            blocked = await adapter.execute(
                "call_tool",
                {
                    "server_id": "github_ro",
                    "tool_name": mut_tool,
                    "arguments": {"owner": "example-org", "repo": "roadmap_os"},
                    "task_id": "m4-t1",
                },
            )
            assert blocked.success is False
            assert "not allowlisted" in (blocked.error or "")

        # 6. Invalid token rejected cleanly by remote server (HTTP 401)
        bad_token = "github_pat_INVALID_TOKEN_999"
        monkeypatch.setenv("GITHUB_MCP_RO_TOKEN", bad_token)
        bad_auth = await adapter.execute(
            "call_tool",
            {
                "server_id": "github_ro",
                "tool_name": "list_commits",
                "arguments": {"owner": "example-org", "repo": "roadmap_os"},
                "task_id": "m4-t1",
            },
        )
        assert bad_auth.success is False

        # 7. Audit & EventBus contain complete trace and ZERO token leakage
        events_blob = json.dumps([e.data for e in events], default=str)
        audit_blob = json.dumps(adapter.audit_log, default=str)
        assert valid_token not in events_blob
        assert valid_token not in audit_blob
        assert bad_token not in events_blob
        assert bad_token not in audit_blob
        assert any(a["decision"] == "EXECUTED" and a["tool_name"] == "get_file_contents" for a in adapter.audit_log)
        assert any(a["decision"] == "POLICY_GATE_BLOCKED" for a in adapter.audit_log)
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.asyncio
async def test_github_ro_blocks_remote_egress_in_isolated_offline_mode(monkeypatch):
    monkeypatch.setenv("GITHUB_MCP_RO_TOKEN", "github_pat_offline_check")
    adapter = McpNexusAdapter(vault=SecretVault())
    adapter.register_server(
        build_github_readonly_registration(
            repo_allowlist=["example-org/roadmap_os"],
            enabled=True,
            endpoint="https://api.githubcopilot.com/mcp/",
            allow_localhost=False,
        )
    )

    prev_override = NetworkSecurityState.active_owner_override
    try:
        NetworkSecurityState.active_owner_override = NetworkProfile.ISOLATED
        res = await adapter.execute(
            "call_tool",
            {
                "server_id": "github_ro",
                "tool_name": "list_commits",
                "arguments": {"owner": "example-org", "repo": "roadmap_os"},
                "task_id": "m4-offline",
            },
        )
        assert res.success is False
        assert "ISOLATED" in (res.error or "")
    finally:
        NetworkSecurityState.active_owner_override = prev_override
