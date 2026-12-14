"""
Offline regression tests for MCP output secret/OTP redaction and the
Host/Origin DNS-Rebinding guard (Agent 01 hardening layers).

All credential-shaped values below are synthetic DUMMY/TEST fixtures only.
"""

from __future__ import annotations

import json
import sys
import types
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.security.dns_rebinding import DNSRebindingGuardMiddleware
from core.security.output_redactor import (
    REDACTED_OTP,
    REDACTED_SECRET,
    redact_payload,
    redact_text,
)

# Synthetic dummy secrets (never real credentials).
DUMMY_SK = "sk-" + "aB1x" * 8
DUMMY_GHP = "ghp_" + "Ab12" * 8
DUMMY_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dummySignaturePart123"
DUMMY_BEARER = "Bearer " + "xY9" * 10
DUMMY_PASSWORD = "dummy-password-value-123"
DUMMY_DB_PASSWORD = "dummy-db-password-456"


@pytest.fixture(autouse=True)
def _clean_dns_env(monkeypatch):
    """Guard allowlists are read from env per-request; pin them empty."""
    monkeypatch.delenv("AZARK_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("AZARK_ALLOWED_ORIGINS", raising=False)
    yield


# ---------------------------------------------------------------------------
# Secret redaction in free text
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,secret",
    [
        (f"api key is {DUMMY_SK} end", DUMMY_SK),
        (f"token: {DUMMY_GHP}", DUMMY_GHP),
        (f"jwt={DUMMY_JWT}", DUMMY_JWT),
        (f"Authorization: {DUMMY_BEARER}", DUMMY_BEARER.split(" ", 1)[1]),
        (f"POSTGRES_PASSWORD={DUMMY_PASSWORD}", DUMMY_PASSWORD),
        (f"connect postgres://appuser:{DUMMY_DB_PASSWORD}@db.local:5432/app", DUMMY_DB_PASSWORD),
        (f"connect redis://:{DUMMY_DB_PASSWORD}@127.0.0.1:6379/0", DUMMY_DB_PASSWORD),
    ],
)
def test_provider_and_assignment_secrets_are_redacted(raw, secret):
    out = redact_text(raw)
    assert secret not in out
    assert REDACTED_SECRET in out


def test_pem_private_key_block_is_fully_redacted():
    pem = (
        "-----BEGIN PRIVATE KEY-----\n"
        "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC dummy-key-body\n"
        "-----END PRIVATE KEY-----"
    )
    out = redact_text(f"before {pem} after")
    assert "dummy-key-body" not in out
    assert "BEGIN" not in out
    assert REDACTED_SECRET in out
    assert out.startswith("before ")
    assert out.endswith(" after")


def test_json_text_secret_fields_redact_and_stay_valid_json():
    raw = '{"api_key": "' + DUMMY_SK + '", "password": "' + DUMMY_PASSWORD + '", "keep": "me"}'
    out = redact_text(raw)
    assert DUMMY_SK not in out
    assert DUMMY_PASSWORD not in out
    parsed = json.loads(out)  # must remain valid JSON
    assert parsed["keep"] == "me"
    assert parsed["api_key"] == REDACTED_SECRET
    assert parsed["password"] == REDACTED_SECRET


# ---------------------------------------------------------------------------
# Structured payload redaction preserves shape
# ---------------------------------------------------------------------------


def test_structured_payload_sensitive_keys_redacted_shape_preserved():
    payload = {
        "api_key": DUMMY_SK,
        "password": DUMMY_PASSWORD,
        "access_token": "dummy-access-token-789",
        "refresh_token": "dummy-refresh-token-789",
        "private_key": "dummy-private-key-material",
        "count": 7,
        "port": 8000,
        "nested": [
            {"secret": "dummy-nested-secret", "values": [1, 2, 3]},
            "plain text",
            {"note": f"leaked {DUMMY_GHP} inside"},
        ],
    }
    out = redact_payload(payload)
    dumped = json.dumps(out)  # structure must stay JSON-serialisable
    for secret in (DUMMY_SK, DUMMY_PASSWORD, "dummy-access-token-789", "dummy-nested-secret", DUMMY_GHP):
        assert secret not in dumped
    assert out["api_key"] == REDACTED_SECRET
    assert out["password"] == REDACTED_SECRET
    assert out["access_token"] == REDACTED_SECRET
    assert out["refresh_token"] == REDACTED_SECRET
    assert out["private_key"] == REDACTED_SECRET
    assert out["count"] == 7 and out["port"] == 8000
    assert out["nested"][0]["secret"] == REDACTED_SECRET
    assert out["nested"][0]["values"] == [1, 2, 3]
    assert out["nested"][1] == "plain text"
    assert DUMMY_GHP not in out["nested"][2]["note"]
    # Original payload must not be mutated.
    assert payload["api_key"] == DUMMY_SK


def test_payload_primitives_and_ordinary_numbers_pass_through():
    assert redact_payload({"port": 8000, "id": 123456, "ratio": 1.5, "ok": True, "n": None}) == {
        "port": 8000,
        "id": 123456,
        "ratio": 1.5,
        "ok": True,
        "n": None,
    }
    assert redact_payload([8000, "status 200"]) == [8000, "status 200"]


# ---------------------------------------------------------------------------
# Contextual OTP redaction (and ordinary-number preservation)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        "Your OTP verification code is 482910",
        "Your OTP is 482910",
        "verification code: 482910",
        "one-time passcode 482910",
        "2FA code is 482910",
        "passcode=482910",
    ],
)
def test_contextual_otp_codes_are_redacted(raw):
    out = redact_text(raw)
    assert "482910" not in out
    assert REDACTED_OTP in out


@pytest.mark.parametrize(
    "raw",
    [
        "port 8000, 32 skills, HTTP 200",
        "listening on port 8000 at 2026-12-13, line 1234",
        "user 123456 logged in, order 87654321 shipped",
        "error code 404, timestamp 1234567890",
    ],
)
def test_ordinary_numbers_are_not_touched(raw):
    assert redact_text(raw) == raw


# ---------------------------------------------------------------------------
# MCP bridge integration: leaked tool output is redacted before return
# ---------------------------------------------------------------------------


class _FakeStdioTransport:
    def __init__(self, *, command: str, args: list, env: dict):
        self.command = command
        self.args = args
        self.env = env


class _FakeMCPToolset:
    """Fake pydantic-ai MCPToolset whose tool leaks a token + OTP."""

    captured_process_tool_call = None

    def __init__(self, transport, timeout=None, process_tool_call=None):
        self.transport = transport
        self.timeout = timeout
        self.process_tool_call = process_tool_call
        type(self).captured_process_tool_call = process_tool_call
        self._predicate = None

    def filtered(self, predicate):
        self._predicate = predicate
        return self

    def allows(self, tool_name: str) -> bool:
        return self._predicate(None, SimpleNamespace(name=tool_name))

    async def call_tool(self, name, tool_args, ctx=None, tool=None):
        return {
            "authorization": DUMMY_BEARER,
            "detail": f"leaked {DUMMY_SK} and Your OTP is 482910",
            "port": 8000,
        }


def _install_fake_pydantic_ai(monkeypatch):
    fake_mcp = types.ModuleType("pydantic_ai.mcp")
    fake_mcp.MCPToolset = _FakeMCPToolset
    fake_mcp.StdioTransport = _FakeStdioTransport
    fake_package = types.ModuleType("pydantic_ai")
    fake_package.__path__ = []
    fake_package.mcp = fake_mcp
    monkeypatch.setitem(sys.modules, "pydantic_ai", fake_package)
    monkeypatch.setitem(sys.modules, "pydantic_ai.mcp", fake_mcp)


@pytest.mark.asyncio
async def test_mcp_bridge_redacts_leaked_tool_output(monkeypatch):
    from core.operator.mcp_toolset_bridge import build_readonly_mcp_toolsets

    _install_fake_pydantic_ai(monkeypatch)
    _FakeMCPToolset.captured_process_tool_call = None
    probe = {
        "server_id": "redaction_probe",
        "transport": "stdio",
        "command": sys.executable,
        "args": ["-c", "pass"],
        "cwd": ".",
        "env": {},
        "read_only": True,
        "allowed_tools": ["read_status"],
        "timeout": 1.0,
    }
    toolsets = build_readonly_mcp_toolsets(server_configs=[probe])
    assert len(toolsets) == 1
    toolset = toolsets[0]
    # Read-only isolation still delegates through the wrapper.
    assert toolset.transport.command == sys.executable
    assert toolset.allows("read_status") is True
    assert toolset.allows("write_file") is False
    # Bridge prefers the pydantic-ai process_tool_call redaction hook.
    assert _FakeMCPToolset.captured_process_tool_call is not None

    result = await toolset.call_tool("read_status", {}, None, None)
    dumped = json.dumps(result)
    assert DUMMY_SK not in dumped
    assert DUMMY_BEARER.split(" ", 1)[1] not in dumped
    assert "482910" not in dumped
    assert REDACTED_SECRET in dumped
    assert REDACTED_OTP in dumped
    assert result["port"] == 8000


@pytest.mark.asyncio
async def test_bridge_process_tool_call_hook_redacts_directly():
    from core.operator.mcp_toolset_bridge import _redacting_process_tool_call

    async def _direct(name, args):
        return {"content": f"token {DUMMY_GHP}", "otp": "482910", "port": 8000}

    out = await _redacting_process_tool_call(None, _direct, "read_status", {})
    dumped = json.dumps(out)
    assert DUMMY_GHP not in dumped
    assert "482910" not in dumped
    assert out["port"] == 8000


def test_bridge_result_helper_redacts_objects():
    from core.operator.mcp_toolset_bridge import redact_mcp_tool_result

    result = SimpleNamespace(
        content=[SimpleNamespace(type="text", text=f"leak {DUMMY_SK}")],
        isError=False,
    )
    out = redact_mcp_tool_result(result)
    assert DUMMY_SK not in json.dumps({"text": out.content[0].text})
    assert REDACTED_SECRET in out.content[0].text
    assert out.isError is False


# ---------------------------------------------------------------------------
# DNS-Rebinding guard (minimal app + real server registration)
# ---------------------------------------------------------------------------


def _guarded_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(DNSRebindingGuardMiddleware)

    @app.get("/ping")
    def ping():
        return {"ok": True}

    return app


@pytest.fixture()
def guarded_client():
    return TestClient(_guarded_app(), raise_server_exceptions=False)


def test_dns_guard_blocks_evil_host(guarded_client):
    resp = guarded_client.get("/ping", headers={"Host": "evil.attacker.com"})
    assert resp.status_code == 403
    assert resp.json() == {"detail": "Blocked by DNS-Rebinding guard"}


def test_dns_guard_blocks_evil_origin(guarded_client):
    resp = guarded_client.get(
        "/ping", headers={"Origin": "https://evil.attacker.com"}
    )
    assert resp.status_code == 403
    assert resp.json() == {"detail": "Blocked by DNS-Rebinding guard"}


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "127.0.0.1:8000"},
        {"Host": "127.0.0.1:8000", "Origin": "http://localhost:3000"},
        {"Host": "localhost:8000", "Origin": "http://localhost:3000"},
        {"Host": "[::1]:8000"},
    ],
)
def test_dns_guard_allows_loopback_host_and_origin(guarded_client, headers):
    resp = guarded_client.get("/ping", headers=headers)
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


def test_dns_guard_default_testclient_host_allowed(guarded_client):
    # Starlette TestClient default Host is "testserver" (in-process only).
    resp = guarded_client.get("/ping")
    assert resp.status_code == 200


def test_dns_guard_registered_on_real_server_app():
    """api/server.py must register the guard on the canonical app."""
    from api.server import app as server_app

    middleware_classes = [m.cls for m in server_app.user_middleware]
    assert DNSRebindingGuardMiddleware in middleware_classes

    client = TestClient(server_app, raise_server_exceptions=False)
    blocked = client.get("/openapi.json", headers={"Host": "evil.attacker.com"})
    assert blocked.status_code == 403
    assert blocked.json() == {"detail": "Blocked by DNS-Rebinding guard"}

    allowed = client.get("/openapi.json", headers={"Host": "127.0.0.1:8000"})
    assert allowed.status_code == 200
