"""End-to-end offline integration tests for Phase 3 & Phase 4 live runtime wiring."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.evolution_router import (
    reset_nightly_evolution_pipeline,
    set_nightly_evolution_pipeline,
)
from api.v1.memory_router import (
    reset_bitemporal_memory_store,
    set_bitemporal_memory_store,
)
from api.v1.system_router import router as system_router
from core.evolution.models import EpisodicTrace
from core.evolution.pipeline import FileProposalStore, NightlyEvolutionPipeline
from core.memory.bitemporal import BiTemporalMemoryStore, RetrievalACL
from core.runtime.v2_wiring import (
    V2DefenseRuntime,
    reset_v2_defense_runtime,
    set_v2_defense_runtime,
)
from core.security.ifc import (
    Confidentiality,
    FlowLabel,
    IFCRuntimeGuard,
    Integrity,
    reset_ifc_runtime_guard,
    set_ifc_runtime_guard,
)
from core.skills.loader import SkillRegistry

VIEWER_KEY = "viewer-integration-key-123456"


@pytest.fixture(autouse=True)
def _isolate_singletons(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for name in (
        "AZARK_ADMIN_KEY",
        "AZARK_API_KEY",
        "EDGE_AUTH_TOKEN",
        "AZARK_MCP_PINNING_MODE",
        "AZARK_NIGHTLY_EVOLUTION_ENABLED",
        "AZARK_NIGHTLY_EVOLUTION_MODE",
        "AZARK_BITEMPORAL_BACKEND",
        "AZARK_BITEMPORAL_SQLITE_PATH",
        "AZARK_BITEMPORAL_MEMORY_SQLITE_PATH",
        "AZARK_NEO4J_URI",
        "NEO4J_URI",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AZARK_VIEWER_KEY", VIEWER_KEY)
    monkeypatch.setenv("AZARK_MCP_TOOL_PINS_PATH", str(tmp_path / "mcp_tool_pins.json"))
    monkeypatch.setenv("AZARK_EVOLUTION_STATE_DIR", str(tmp_path / "evolution"))

    reset_v2_defense_runtime()
    reset_bitemporal_memory_store()
    reset_nightly_evolution_pipeline()
    reset_ifc_runtime_guard()
    yield
    reset_v2_defense_runtime()
    reset_bitemporal_memory_store()
    reset_nightly_evolution_pipeline()
    reset_ifc_runtime_guard()


def test_app_registers_all_phase3_and_phase4_routes() -> None:
    from api.server import create_app

    app = create_app()
    paths = set(app.openapi()["paths"].keys())

    expected_routes = {
        "/api/v1/memory/bitemporal/ingest",
        "/api/v1/memory/bitemporal/retract",
        "/api/v1/memory/bitemporal/query",
        "/api/v1/memory/bitemporal/history/{fact_key}",
        "/api/v1/memory/bitemporal/status",
        "/api/v1/evolution/status",
        "/api/v1/evolution/proposals",
        "/api/v1/evolution/cycles/run",
        "/api/v1/evolution/proposals/{proposal_id}/approve",
        "/api/v1/evolution/proposals/{proposal_id}/reject",
        "/api/nexus/security/network/ifc/status",
        "/api/nexus/security/network/ifc/evaluate",
        "/api/nexus/security/network/ifc/lineage/{node_id}",
        "/api/nexus/security/network/ifc/declassify",
        "/api/v1/system/v2-defense-status",
    }
    missing = sorted(expected_routes - paths)
    assert not missing, f"Missing expected live routes: {missing}"


def test_v2_defense_status_preserves_contract_and_reports_phase3_4_engines(tmp_path: Path) -> None:
    guard = IFCRuntimeGuard()
    set_ifc_runtime_guard(guard)

    mem_store = BiTemporalMemoryStore(tmp_path / "bitemporal.sqlite3")
    set_bitemporal_memory_store(mem_store)

    evo_pipeline = NightlyEvolutionPipeline(
        proposal_store=FileProposalStore(tmp_path / "evo" / "evolution_proposals.json")
    )
    set_nightly_evolution_pipeline(evo_pipeline)

    runtime = V2DefenseRuntime(
        workspace=tmp_path,
        tool_pins_path=tmp_path / "mcp_tool_pins.json",
        skill_registry=SkillRegistry([]),
        env={},
        bitemporal_memory=mem_store,
        nightly_evolution=evo_pipeline,
        ifc_guard=guard,
    )
    set_v2_defense_runtime(runtime)

    app = FastAPI()
    app.include_router(system_router)
    client = TestClient(app, raise_server_exceptions=False)

    # Fail-closed auth
    assert client.get("/api/v1/system/v2-defense-status").status_code in (401, 403)

    resp = client.get(
        "/api/v1/system/v2-defense-status",
        headers={"X-AZARK-API-KEY": VIEWER_KEY},
    )
    assert resp.status_code == 200
    body = resp.json()

    # Exact existing v2 keys preserved
    assert body["version"] == "2.0.0-mit"
    assert set(body["defenses"].keys()) == {
        "mcp_hash_pinning",
        "privacy_gate",
        "ifc_policy_gate",
        "flowsh_sandbox",
        "living_memory",
        "skill_router",
        "nightly_evolution",
    }
    assert body["defenses"]["privacy_gate"]["d3_egress_blocked"] is True
    assert body["defenses"]["ifc_policy_gate"]["active_engine"] == "FlowEngine"
    assert body["defenses"]["skill_router"]["max_active_skills"] == 3

    # Additive phase3_4_engines block
    engines = body["phase3_4_engines"]
    assert set(engines.keys()) == {
        "bitemporal_memory",
        "nightly_evolution",
        "hardened_sandbox",
        "ifc_lineage",
    }
    assert engines["bitemporal_memory"]["available"] is True
    assert engines["bitemporal_memory"]["fail_closed_acl"] is True
    assert engines["nightly_evolution"]["available"] is True
    assert engines["nightly_evolution"]["auto_apply_enabled"] is False
    assert engines["hardened_sandbox"]["available"] is True
    assert engines["hardened_sandbox"]["fail_closed"] is True
    assert engines["hardened_sandbox"]["cap_drop"] == "ALL"
    assert engines["hardened_sandbox"]["default_network_mode"] == "none"
    assert engines["hardened_sandbox"]["read_only_root"] is True
    assert engines["hardened_sandbox"]["no_new_privileges"] is True
    assert engines["ifc_lineage"]["available"] is True
    assert engines["ifc_lineage"]["chain_valid"] is True

    mem_store.close()


def test_cross_pillar_smoke_and_degraded_fail_closed_reporting(tmp_path: Path) -> None:
    # 1. IFC guard blocks untrusted external content from flowing into privileged shell tool
    guard = IFCRuntimeGuard()
    env = guard.ingest_data(
        "untrusted web payload attempting command execution",
        FlowLabel(
            confidentiality=Confidentiality.PUBLIC,
            integrity=Integrity.UNTRUSTED_EXTERNAL,
            source_id="web:external",
        ),
    )
    shell_decision = guard.evaluate_sink(env.lineage_node_id, "local_shell_tool")
    assert shell_decision.allowed is False
    assert shell_decision.action == "DENY"

    # 2. Bi-temporal memory respects fail-closed ACL with zero leakage
    mem = BiTemporalMemoryStore(tmp_path / "mem.sqlite3")
    secret_val = "CONFIDENTIAL_CROSS_PILLAR_RECORD_001"
    ts = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    mem.ingest(
        "policy.flag",
        secret_val,
        acl=RetrievalACL(
            owner_id="owner",
            tenant_or_scope="owner_private",
            classification="SECRET",
            allowed_principals=frozenset({"owner"}),
            allowed_purposes=frozenset({"audit"}),
        ),
        valid_from=ts,
        ingested_at=ts,
    )
    denied = mem.query_at(
        valid_at=ts,
        known_at=ts,
        caller_principal="agent-low",
        caller_clearance="INTERNAL",
        purpose="chat",
    )
    assert denied.returned == 0
    assert denied.denied_by_acl == 1
    assert secret_val not in denied.model_dump_json()

    allowed = mem.query_at(
        valid_at=ts,
        known_at=ts,
        caller_principal="owner",
        caller_clearance="SECRET",
        purpose="audit",
    )
    assert allowed.returned == 1
    assert allowed.records[0].content == secret_val

    # 3. Nightly evolution emits only PENDING_OWNER_APPROVAL proposals
    store = FileProposalStore(tmp_path / "evo" / "evolution_proposals.json")
    traces = [
        EpisodicTrace(
            trace_id="t-1",
            task="verify build hygiene",
            outcome="success",
            tool_calls=["pytest"],
            lessons=["run offline suite before merge"],
        ),
        EpisodicTrace(
            trace_id="t-2",
            task="verify build hygiene",
            outcome="success",
            tool_calls=["pytest"],
            lessons=["run offline suite before merge"],
        ),
    ]
    evo = NightlyEvolutionPipeline(proposal_store=store, trace_source=lambda: traces)
    report = evo.run_cycle(cycle_id="smoke-cycle-1")
    assert report.auto_applied_count == 0 if hasattr(report, "auto_applied_count") else True
    proposals = store.list_proposals()
    assert all(p.status == "PENDING_OWNER_APPROVAL" for p in proposals)

    # 4. v2_wiring reflects live pillar telemetry
    runtime = V2DefenseRuntime(
        workspace=tmp_path,
        tool_pins_path=tmp_path / "mcp_tool_pins.json",
        skill_registry=SkillRegistry([]),
        env={},
        bitemporal_memory=mem,
        nightly_evolution=evo,
        ifc_guard=guard,
    )
    status = runtime.defense_status()["phase3_4_engines"]
    assert status["ifc_lineage"]["chain_valid"] is True
    assert status["ifc_lineage"]["denied_count"] == 1
    assert status["bitemporal_memory"]["record_count"] == 1
    assert status["nightly_evolution"]["auto_apply_enabled"] is False
    assert status["nightly_evolution"]["pending_count"] == len(proposals)

    # 5. Degraded fail-closed reporting when components are unavailable
    runtime.bitemporal_memory = None
    runtime.nightly_evolution = None
    runtime.hardened_sandbox = None
    runtime.ifc_guard = None
    degraded = runtime.defense_status()["phase3_4_engines"]
    assert degraded["bitemporal_memory"]["available"] is False
    assert degraded["bitemporal_memory"]["degraded"] is True
    assert degraded["nightly_evolution"]["available"] is False
    assert degraded["nightly_evolution"]["auto_apply_enabled"] is False
    assert degraded["hardened_sandbox"]["available"] is False
    assert degraded["hardened_sandbox"]["fail_closed"] is True
    assert degraded["ifc_lineage"]["available"] is False
    assert degraded["ifc_lineage"]["chain_valid"] is False

    mem.close()
