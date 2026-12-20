"""Offline wiring tests for the centralized v2.0 defense runtime.

Proves default-on attachment of FlowEngine / FlowshCommandGuard /
ConsensusMemoryValidator / BiTemporalGraphStore / SkillRouter(max_active=3),
the exact ``GET /api/v1/system/v2-defense-status`` JSON contract, and
fail-closed authentication. Everything runs offline with tmp paths.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.system_router import router as system_router
from core.memory.amemguard import ConsensusMemoryValidator
from core.memory.bitemporal_graph import BiTemporalGraphStore
from core.memory.retrieval_acl import (
    MemoryAccessContext,
    MemoryRecord,
    RetrievalACL,
)
from core.operator.mission_runner import AutonomousMissionRunner
from core.runtime.v2_wiring import (
    V2DefenseRuntime,
    get_v2_defense_status,
    reset_v2_defense_runtime,
)
from core.security.execution_context import TrustedExecutionRegistry
from core.security.flowsh_guard import FlowshCommandGuard
from core.security.ifc_lattice import FlowEngine
from core.security.policy_gate import PendingApprovalStore, PolicyGate
from core.skills.loader import SkillDefinition, SkillRegistry
from core.skills.skill_compiler import SkillRouter

VIEWER_KEY = "viewer-test-key-123456789"


def _expected_status(*, bwrap_available: bool, backend_mode: str = "in_memory") -> dict:
    return {
        "version": "2.0.0-mit",
        "defenses": {
            "mcp_hash_pinning": {"enabled": True, "mode": "tofu", "pinned_count": 0},
            "privacy_gate": {
                "enabled": True,
                "d3_egress_blocked": True,
                "egress_mode": "LOCAL_ONLY",
            },
            "ifc_policy_gate": {"enabled": True, "active_engine": "FlowEngine"},
            "flowsh_sandbox": {"enabled": True, "bwrap_available": bwrap_available},
            "living_memory": {
                "bitemporal_enabled": True,
                "amemguard_enabled": True,
                "retrieval_acl_enabled": True,
                "backend_mode": backend_mode,
                "persistent": backend_mode in {"sqlite", "neo4j"},
            },
            "skill_router": {
                "enabled": True,
                "max_active_skills": 3,
                "meta_skill_compiler": True,
            },
            "nightly_evolution": {
                "enabled": False,
                "mode": "dry_run",
                "sleep_gate_ready": True,
            },
        },
    }


@pytest.fixture(autouse=True)
def _reset_runtime():
    reset_v2_defense_runtime()
    yield
    reset_v2_defense_runtime()


def _runtime(tmp_path: Path, **kwargs) -> V2DefenseRuntime:
    kwargs.setdefault("workspace", tmp_path)
    kwargs.setdefault("tool_pins_path", tmp_path / "mcp_tool_pins.json")
    kwargs.setdefault("skill_registry", SkillRegistry([]))
    kwargs.setdefault("env", {})
    return V2DefenseRuntime(**kwargs)


def test_default_runtime_attaches_all_defenses(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)

    assert isinstance(runtime.flow_engine, FlowEngine)
    assert isinstance(runtime.flowsh_guard, FlowshCommandGuard)
    assert runtime.execution_sandbox.flowsh_guard is runtime.flowsh_guard
    assert isinstance(runtime.amemguard, ConsensusMemoryValidator)
    assert runtime.consensus_memory_validator is runtime.amemguard
    assert isinstance(runtime.bitemporal_store, BiTemporalGraphStore)
    assert runtime.bitemporal_graph_store is runtime.bitemporal_store
    assert isinstance(runtime.retrieval_acl, RetrievalACL)
    assert runtime.retrieval_acl.amemguard is runtime.amemguard
    assert runtime.retrieval_acl.bitemporal_store is runtime.bitemporal_store
    assert isinstance(runtime.skill_router, SkillRouter)
    assert runtime.skill_router.max_active == 3
    assert runtime.skill_router.registry is runtime.skill_registry
    assert SkillRouter(runtime.skill_registry, max_active=99).max_active == 3


def test_policy_gate_default_engine_with_explicit_opt_out_preserved(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    registry = TrustedExecutionRegistry(":memory:")
    store = PendingApprovalStore()

    wired = runtime.create_policy_gate(registry=registry, store=store)
    assert wired.ifc_engine is runtime.flow_engine

    # Omitting the argument defaults on; explicit None remains the legacy opt-out.
    defaulted = PolicyGate(registry=registry, store=store)
    assert isinstance(defaulted.ifc_engine, FlowEngine)
    opted_out = PolicyGate(registry=registry, store=store, ifc_engine=None)
    assert opted_out.ifc_engine is None


def test_retrieval_acl_defaults_attach_validator_and_bitemporal_store() -> None:
    acl = RetrievalACL()
    assert isinstance(acl.amemguard, ConsensusMemoryValidator)
    assert isinstance(acl.bitemporal_store, BiTemporalGraphStore)

    record = MemoryRecord(
        content="Project uses documented verification steps.",
        owner_id="owner-1",
        project_scope="project-a",
        agent_id="agent-1",
        source_origin="owner",
        trust_tier="OWNER_VERIFIED",
        data_class="D1",
    )
    context = MemoryAccessContext(
        owner_id="owner-1", project_scope="project-a", agent_id="agent-1"
    )
    assert acl.filter_records([record], context) == [record]


def test_live_skill_matching_enforces_max_three_and_conflict_exclusivity() -> None:
    registry = SkillRegistry([])

    def _skill(name: str, priority: int, group: str) -> SkillDefinition:
        return SkillDefinition(
            name=name,
            description=name,
            tiers=["agent"],
            domains=["general"],
            triggers=["needle"],
            priority=priority,
            conflict_group=group,
            body=f"body for {name}",
        )

    registry._skills = {
        "a1": _skill("a1", 90, "g1"),
        "a2": _skill("a2", 80, "g1"),
        "b": _skill("b", 70, "g2"),
        "c": _skill("c", 60, "g3"),
        "d": _skill("d", 50, "g4"),
    }
    selected = registry.select_skills("needle", tier="agent", max_skills=10)
    assert len(selected) == 3
    assert [s.name for s in selected] == ["a1", "b", "c"]
    groups = [s.conflict_group for s in selected]
    assert len(set(groups)) == len(groups)


def test_mission_runner_wires_flowsh_guard_and_sandbox_by_default(tmp_path: Path) -> None:
    subprocess.run(
        ["git", "init", "-b", "main", str(tmp_path)],
        check=False,
        capture_output=True,
        text=True,
    )
    runner = AutonomousMissionRunner(
        repo_root=tmp_path,
        backend_root=tmp_path,
        llm_caller=lambda _model, _prompt: ("```python\nVALUE = 1\n```", 50.0),
        gpu_temp_override_c=55.0,
    )
    assert isinstance(runner.flowsh_guard, FlowshCommandGuard)
    assert runner.sandbox is not None
    assert runner.sandbox.flowsh_guard is runner.flowsh_guard
    assert isinstance(runner.gate.ifc_engine, FlowEngine)


def test_defense_status_exact_schema_and_dynamic_fields(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    status = get_v2_defense_status(runtime)
    assert "phase3_4_engines" in status
    assert "desktop_perception" in status
    assert "acie" in status
    assert status["acie"]["founder_gate_required"] is True
    assert {
        k: v
        for k, v in status.items()
        if k not in ("phase3_4_engines", "desktop_perception", "acie")
    } == _expected_status(bwrap_available=shutil.which("bwrap") is not None)

    dynamic = _runtime(
        tmp_path,
        env={
            "AZARK_MCP_PINNING_MODE": "strict",
            "AZARK_NIGHTLY_EVOLUTION_ENABLED": "1",
        },
    )
    dynamic_status = dynamic.defense_status()
    assert dynamic_status["defenses"]["mcp_hash_pinning"]["mode"] == "strict"
    assert dynamic_status["defenses"]["nightly_evolution"]["enabled"] is True
    assert dynamic_status["defenses"]["nightly_evolution"]["mode"] == "execute"


@pytest.fixture
def _endpoint_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for name in (
        "AZARK_ADMIN_KEY",
        "AZARK_API_KEY",
        "EDGE_AUTH_TOKEN",
        "AZARK_MCP_PINNING_MODE",
        "AZARK_NIGHTLY_EVOLUTION_ENABLED",
        "AZARK_NIGHTLY_EVOLUTION_MODE",
        "AZARK_BITEMPORAL_BACKEND",
        "AZARK_BITEMPORAL_SQLITE_PATH",
        "AZARK_NEO4J_URI",
        "NEO4J_URI",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AZARK_VIEWER_KEY", VIEWER_KEY)
    monkeypatch.setenv("AZARK_MCP_TOOL_PINS_PATH", str(tmp_path / "mcp_tool_pins.json"))
    reset_v2_defense_runtime()
    yield tmp_path
    reset_v2_defense_runtime()


def test_v2_defense_status_endpoint_fail_closed_and_exact_schema(_endpoint_env: Path) -> None:
    app = FastAPI()
    app.include_router(system_router)
    client = TestClient(app, raise_server_exceptions=False)

    unauthenticated = client.get("/api/v1/system/v2-defense-status")
    assert unauthenticated.status_code in (401, 403)

    invalid = client.get(
        "/api/v1/system/v2-defense-status",
        headers={"X-AZARK-API-KEY": "invalid-credential-value-000"},
    )
    assert invalid.status_code in (401, 403)

    authorized = client.get(
        "/api/v1/system/v2-defense-status",
        headers={"X-AZARK-API-KEY": VIEWER_KEY},
    )
    assert authorized.status_code == 200
    assert "phase3_4_engines" in authorized.json()
    assert "desktop_perception" in authorized.json()
    assert "acie" in authorized.json()
    assert authorized.json()["acie"]["founder_gate_required"] is True
    assert {
        k: v
        for k, v in authorized.json().items()
        if k not in ("phase3_4_engines", "desktop_perception", "acie")
    } == _expected_status(
        bwrap_available=shutil.which("bwrap") is not None,
        backend_mode="sqlite",
    )
