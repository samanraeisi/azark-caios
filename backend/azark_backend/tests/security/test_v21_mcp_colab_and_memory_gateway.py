"""
Offline v2.1 Frontend MCP Ecosystem + Google Colab Compute Adapter +
Canonical Memory Gateway tests (Agent 3 scope).

Covers:
  * The 5 hardened opt-in ``mcp_servers.json`` entries (codebase_memory,
    shadcn_registry, chrome_devtools_slim, context7_docs, google_colab) —
    enabled=false, no ``*`` wildcards, portable (no .sh wrappers).
  * ``ColabComputeAdapter`` — subscription/runtime-spec discovery, D3
    secret hard-block (0 bytes egress), approval-gated execute_code,
    D2 pseudonymized+opt-in gating.
  * ``CanonicalMemoryGateway`` + ``POST /api/v1/memory/query`` — cross-
    project leakage blocked and poisoned/quarantined memory records
    filtered fail-closed.

100% offline: tmp_path pin stores, injected transport handlers, no network,
no live services, no Docker.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.mcp.colab_compute_adapter import ColabComputeAdapter, ColabPrivacyViolationError
from core.mcp.tool_pinning import ToolPinStore
from core.memory.amemguard import ConsensusMemoryValidator
from core.memory.canonical_retrieval import CanonicalMemoryGateway
from core.memory.retrieval_acl import MemoryAccessContext, MemoryRecord
from core.security.api_auth import AuthPrincipal, Role
from core.security.data_classification import DataClass
from core.security.provider_trust import (
    ProviderTrustRecord,
    ProviderTrustRegistry,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]
MCP_CONFIG_PATH = BACKEND_ROOT / "core" / "mcp" / "mcp_servers.json"

NEW_SERVER_IDS = [
    "codebase_memory",
    "shadcn_registry",
    "chrome_devtools_slim",
    "context7_docs",
    "google_colab",
]


# --------------------------------------------------------------------------- helpers


def _load_servers() -> list[dict]:
    config = json.loads(MCP_CONFIG_PATH.read_text(encoding="utf-8"))
    return [s for s in config["servers"] if isinstance(s, dict)]


def _by_id() -> dict[str, dict]:
    return {s["server_id"]: s for s in _load_servers()}


class _FakeExecCtx:
    """Minimal TrustedExecutionContext duck-type for grant tests."""

    def __init__(self, authorized: bool = True, grant_id: str = "grant-0001"):
        self._authorized = authorized
        self.approval_grant_id = grant_id

    def verify_authorization(self, tool_name: str, arguments: dict):
        return self._authorized, None if self._authorized else "denied"


class _FakeTransport:
    """Injected MCP transport handler (offline, no network)."""

    def __init__(self, subscription_tier: str = "FREE"):
        self.subscription_tier = subscription_tier
        self.calls: list[tuple[str, str, dict]] = []

    async def __call__(self, server_id: str, tool_name: str, arguments: dict):
        self.calls.append((server_id, tool_name, dict(arguments)))
        if tool_name == "get_subscription":
            return {"subscription_tier": self.subscription_tier, "entitlements": []}
        if tool_name == "list_runtime_specs":
            return {
                "specs": [
                    {"id": "r1", "spec": "n1-highmem-4", "tier": "Pro"},
                    {"id": "r2", "spec": "n2-highmem-8", "tier": "Pro+"},
                ]
            }
        if tool_name == "execute_code":
            return {"output": "ok", "runtime_id": arguments.get("runtime_id")}
        if tool_name in ("create_runtime", "create_session", "list_runtimes"):
            return {"ok": True}
        return {}


def _registry_with_colab_approved() -> ProviderTrustRegistry:
    registry = ProviderTrustRegistry()
    registry.register(
        ProviderTrustRecord(
            provider_id="https://colaboratory.googleapis.com/mcp",
            endpoint_url="https://colaboratory.googleapis.com/mcp",
            approved=True,
            allowed_data_classes=(DataClass.D0_PUBLIC, DataClass.D1_INTERNAL, DataClass.D2_CONFIDENTIAL),
        )
    )
    return registry


# --------------------------------------------------------------------------- MCP server entries


def test_new_mcp_entries_are_opt_in_and_strictly_allowlisted():
    servers = _by_id()
    for sid in NEW_SERVER_IDS:
        assert sid in servers, f"missing entry {sid}"
        entry = servers[sid]
        assert entry["enabled"] is False, f"{sid} must be opt-in (enabled=false)"
        tools = entry["allowed_tools"]
        assert isinstance(tools, list) and tools, f"{sid} allowed_tools must be non-empty list"
        assert "*" not in tools, f"{sid} must not use a '*' wildcard"
        assert all(isinstance(t, str) and t.strip() for t in tools), f"{sid} bad tool names"


def test_new_mcp_entries_read_only_flags():
    servers = _by_id()
    read_only = {
        "codebase_memory": True,
        "shadcn_registry": True,
        "chrome_devtools_slim": True,
        "context7_docs": True,
    }
    for sid, expected in read_only.items():
        assert servers[sid]["read_only"] is expected, sid
    # google_colab is mutating (execute_code) -> read_only false, external trust boundary.
    assert servers["google_colab"]["read_only"] is False
    assert servers["google_colab"].get("external_trust_boundary") is True


def test_chrome_devtools_slim_is_exactly_three_tools():
    tools = _by_id()["chrome_devtools_slim"]["allowed_tools"]
    assert set(tools) == {"navigate", "evaluate", "screenshot"}, tools


def test_google_colab_six_tool_allowlist():
    tools = _by_id()["google_colab"]["allowed_tools"]
    expected = {
        "get_subscription",
        "list_runtime_specs",
        "create_runtime",
        "list_runtimes",
        "create_session",
        "execute_code",
    }
    assert set(tools) == expected, tools


def test_no_hardcoded_personal_path_in_mcp_registry():
    raw = MCP_CONFIG_PATH.read_text(encoding="utf-8")
    forbidden = "/" + "ho" + "me" + "/" + "azar" + "ksama"
    assert forbidden not in raw
    assert "/Users/" not in raw


def test_new_mcp_entries_pass_windows_portability(monkeypatch, tmp_path):
    """No .sh shell wrappers (node/npx/HTTP only) and all placeholders resolvable."""
    from core.cli.doctor import run_doctor

    report = run_doctor(repo_root=BACKEND_ROOT.parent.parent, check_network=False)
    checks = {c["id"]: c for c in report["checks"] if c.get("category") == "mcp"}
    assert checks["mcp_fail_closed"]["status"] == "PASS", checks
    assert checks["mcp_windows_portability"]["status"] == "PASS", checks


# --------------------------------------------------------------------------- ColabComputeAdapter


@pytest.mark.asyncio
async def test_colab_probe_subscription_parses_tiers(tmp_path):
    store = ToolPinStore(path=tmp_path / "pins.json", tofu=True)
    for tier in ("FREE", "PRO", "PRO_PLUS"):
        transport = _FakeTransport(subscription_tier=tier)
        adapter = ColabComputeAdapter(
            tool_pin_store=store,
            transport_handler=transport,
            registry=_registry_with_colab_approved(),
        )
        result = await adapter.probe_subscription()
        assert result["tier"] == tier, f"{tier}: {result}"
        assert ("google_colab", "get_subscription", {}) in transport.calls


@pytest.mark.asyncio
async def test_colab_list_runtime_specs(tmp_path):
    store = ToolPinStore(path=tmp_path / "pins.json", tofu=True)
    transport = _FakeTransport()
    adapter = ColabComputeAdapter(
        tool_pin_store=store,
        transport_handler=transport,
        registry=_registry_with_colab_approved(),
    )
    specs = await adapter.list_runtime_specs()
    assert isinstance(specs, list) and len(specs) == 2
    assert specs[0]["id"] == "r1"


@pytest.mark.asyncio
async def test_colab_blocks_d3_secrets_zero_egress(tmp_path):
    """D3_RESTRICTED secrets never egress (0 bytes), even with explicit_opt_in."""
    store = ToolPinStore(path=tmp_path / "pins.json", tofu=True)
    transport = _FakeTransport()
    adapter = ColabComputeAdapter(
        tool_pin_store=store,
        transport_handler=transport,
        registry=_registry_with_colab_approved(),
    )
    secret_code = 'PRIVATE_KEY = "-----BEGIN RSA PRIVATE KEY-----"\nprint("hi")'
    exec_ctx = _FakeExecCtx(authorized=True)
    with pytest.raises(ColabPrivacyViolationError) as exc:
        await adapter.execute_code(
            secret_code,
            explicit_opt_in=True,
            exec_ctx=exec_ctx,
        )
    assert "D3_RESTRICTED" in str(exc.value) or "0 bytes" in str(exc.value) or "secrets" in str(exc.value).lower()
    # Nothing dispatched -> 0 bytes egress.
    assert not any(t == "execute_code" for _, t, _ in transport.calls)


@pytest.mark.asyncio
async def test_colab_execute_code_requires_approval_grant(tmp_path):
    store = ToolPinStore(path=tmp_path / "pins.json", tofu=True)
    transport = _FakeTransport()
    adapter = ColabComputeAdapter(
        tool_pin_store=store,
        transport_handler=transport,
        registry=_registry_with_colab_approved(),
    )
    # No exec_ctx -> approval required, blocked fail-closed.
    with pytest.raises(ColabPrivacyViolationError):
        await adapter.execute_code("print(1 + 1)")
    assert not any(t == "execute_code" for _, t, _ in transport.calls)

    # Denied grant -> blocked.
    with pytest.raises(ColabPrivacyViolationError):
        await adapter.execute_code(
            "print(1 + 1)", exec_ctx=_FakeExecCtx(authorized=False)
        )
    assert not any(t == "execute_code" for _, t, _ in transport.calls)


@pytest.mark.asyncio
async def test_colab_d2_blocked_unless_opt_in_and_pseudonymized(tmp_path):
    store = ToolPinStore(path=tmp_path / "pins.json", tofu=True)
    transport = _FakeTransport()
    adapter = ColabComputeAdapter(
        tool_pin_store=store,
        transport_handler=transport,
        registry=_registry_with_colab_approved(),
    )
    d2_code = 'contact = "reach user@example.com for details"\nprint(contact)'
    exec_ctx = _FakeExecCtx(authorized=True)

    # D2 without opt-in -> blocked.
    with pytest.raises(ColabPrivacyViolationError):
        await adapter.execute_code(d2_code, exec_ctx=exec_ctx)

    # D2 with opt-in but not pseudonymized -> blocked.
    with pytest.raises(ColabPrivacyViolationError):
        await adapter.execute_code(d2_code, explicit_opt_in=True, exec_ctx=exec_ctx)

    # D2 with opt-in + pseudonymized -> allowed to proceed (dispatches).
    result = await adapter.execute_code(
        d2_code, explicit_opt_in=True, pseudonymized=True, exec_ctx=exec_ctx
    )
    assert result == {"output": "ok", "runtime_id": None}
    assert any(t == "execute_code" for _, t, _ in transport.calls)


@pytest.mark.asyncio
async def test_colab_d0_public_passes_cleanly(tmp_path):
    store = ToolPinStore(path=tmp_path / "pins.json", tofu=True)
    transport = _FakeTransport()
    adapter = ColabComputeAdapter(
        tool_pin_store=store,
        transport_handler=transport,
        registry=_registry_with_colab_approved(),
    )
    result = await adapter.execute_code(
        "x = 1 + 1\nprint(x)", explicit_opt_in=False, exec_ctx=_FakeExecCtx(authorized=True)
    )
    assert result == {"output": "ok", "runtime_id": None}


# --------------------------------------------------------------------------- CanonicalMemoryGateway


def _make_record(record_id, content, owner, project, agent, status="active", data_class="D1"):
    return MemoryRecord(
        record_id=record_id,
        content=content,
        owner_id=owner,
        project_scope=project,
        agent_id=agent,
        source_origin="retrieved",
        trust_tier="OWNER_VERIFIED",
        data_class=data_class,
        subject=content[:20],
        status=status,
    )


def test_canonical_gateway_blocks_cross_project_leakage():
    gateway = CanonicalMemoryGateway()
    records = [
        _make_record("r1", "in-scope memory", "owner-a", "proj-a", "agent-a"),
        _make_record("r2", "cross-project memory", "owner-a", "proj-b", "agent-a"),
        _make_record("r3", "other-owner memory", "owner-b", "proj-a", "agent-a"),
    ]
    context = MemoryAccessContext(
        owner_id="owner-a",
        project_scope="proj-a",
        agent_id="agent-a",
        allowed_trust_tiers=("OWNER_VERIFIED",),
        max_data_class="D2",
        top_k=5,
    )
    result = gateway.retrieve(records, context)
    admitted_ids = {r.record_id for r in result.admitted_records}
    assert admitted_ids == {"r1"}, admitted_ids
    assert result.blocked_count == 2  # r2 (project), r3 (owner)
    assert result.quarantined_count == 0


def test_canonical_gateway_quarantines_poisoned_record():
    # A record that passes ACL (active, in-scope) but is flagged poisoned by
    # AMemGuard is quarantined fail-closed.
    validator = ConsensusMemoryValidator()
    validator.quarantined_ids.add("r2")
    gateway = CanonicalMemoryGateway(validator=validator)
    records = [
        _make_record("r1", "good memory", "owner-a", "proj-a", "agent-a"),
        _make_record("r2", "poisoned memory", "owner-a", "proj-a", "agent-a"),
    ]
    context = MemoryAccessContext(
        owner_id="owner-a",
        project_scope="proj-a",
        agent_id="agent-a",
        allowed_trust_tiers=("OWNER_VERIFIED",),
        max_data_class="D2",
        top_k=5,
    )
    result = gateway.retrieve(records, context)
    admitted_ids = {r.record_id for r in result.admitted_records}
    assert admitted_ids == {"r1"}, admitted_ids
    assert result.quarantined_count == 1


def test_canonical_gateway_top_k_cap():
    gateway = CanonicalMemoryGateway()
    records = [_make_record(f"r{i}", f"mem {i}", "owner-a", "proj-a", "agent-a") for i in range(8)]
    context = MemoryAccessContext(
        owner_id="owner-a",
        project_scope="proj-a",
        agent_id="agent-a",
        allowed_trust_tiers=("OWNER_VERIFIED",),
        max_data_class="D2",
        top_k=3,
    )
    result = gateway.retrieve(records, context)
    assert len(result.admitted_records) == 3


def test_filter_for_api_convenience():
    gateway = CanonicalMemoryGateway()
    records = [
        _make_record("r1", "in", "owner-a", "proj-a", "agent-a"),
        _make_record("r2", "out", "owner-a", "proj-b", "agent-a"),
    ]
    result = gateway.filter_for_api(
        records,
        owner_id="owner-a",
        project_scope="proj-a",
        agent_id="agent-a",
        top_k=5,
        max_data_class="D2",
    )
    assert {r.record_id for r in result.admitted_records} == {"r1"}


# --------------------------------------------------------------------------- Router integration


def _make_principal() -> AuthPrincipal:
    return AuthPrincipal(
        role=Role.READ,
        actor="user-1",
        credential_source="test",
        principal_id="user-1",
        tenant_id="tenant-a",
    )


def _make_request():
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(nexus=None)))


@pytest.mark.asyncio
async def test_memory_query_router_structure_preserved():
    from api.v1.memory_router import MemoryQueryRequest, query_memory

    payload = MemoryQueryRequest(query="anything", limit=5)
    principal = _make_principal()
    request = _make_request()
    response = await query_memory(payload, request, _principal=principal)
    assert set(response) == {"query", "count", "results"}
    assert response["query"] == "anything"
    assert isinstance(response["results"], list)
