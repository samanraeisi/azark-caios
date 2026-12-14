"""
ATLAS Tabular Intelligence Integration Test Suite (Phase 1).
Verifies dataset profiling, path boundaries, PolicyGate/Zero-Trust enforcement,
ResourceGovernor RAM/VRAM admission, hardened Docker command invariants,
artifact summarization, and ControlledMemoryPromoter compatibility.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from core.llm.rahc_schemas import HardwareSnapshot
from core.memory.promoter import ControlledMemoryPromoter
from core.resource_manager.governor import ResourceGovernor
from core.security.execution_context import (
    ApprovalSource,
    TrustedExecutionContext,
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from core.security.tool_audit import OperatorToolAuditLedger, ToolAuditOutcome
from core.tabular.schemas import (
    AtlasEngineMode,
    AtlasExperimentSpec,
    TabularProblemType,
)
from core.tools.atlas_tools import (
    AtlasProfileDatasetTool,
    AtlasRunExperimentTool,
    AtlasSummarizeArtifactTool,
)
from core.tools.registry import ToolRegistry


@pytest.fixture(autouse=True)
def _clean_audit(monkeypatch):
    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    prev = OperatorToolAuditLedger._store
    OperatorToolAuditLedger.set_store(None)
    OperatorToolAuditLedger.clear_memory()
    yield
    OperatorToolAuditLedger.clear_memory()
    OperatorToolAuditLedger.set_store(prev)


@pytest.fixture
def sample_csv_workspace(tmp_path: Path) -> Path:
    ds_dir = tmp_path / "datasets"
    ds_dir.mkdir(parents=True, exist_ok=True)
    csv_path = ds_dir / "credit_sample.csv"
    rows = ["age,income,segment,defaulted"]
    for i in range(40):
        rows.append(f"{22 + (i % 35)},{30000 + i * 1200},{'A' if i % 2 == 0 else 'B'},{i % 2}")
    csv_path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return tmp_path


def _make_trusted_context(tool_name: str, args: dict) -> TrustedExecutionContext:
    reg = TrustedExecutionRegistry()
    task_id = f"task-{uuid4().hex[:8]}"
    action_id = f"act-{uuid4().hex[:8]}"
    fp = generate_action_fingerprint(task_id, action_id, tool_name, args)
    grant = reg.issue_grant(
        tool_name=tool_name,
        task_id=task_id,
        action_id=action_id,
        fingerprint=fp,
        source=ApprovalSource.USER_CLI,
    )
    return TrustedExecutionContext(
        task_id=task_id,
        action_id=action_id,
        tool_name=tool_name,
        action_fingerprint=fp,
        approval_grant_id=grant.grant_id,
        registry=reg,
    )


def test_atlas_profile_dataset_and_path_traversal_guard(sample_csv_workspace: Path):
    tool = AtlasProfileDatasetTool(workspace_root=sample_csv_workspace)

    ok = tool.execute(dataset_path="datasets/credit_sample.csv", target_column="defaulted")
    assert ok.success is True
    assert ok.data["row_count"] == 40
    assert ok.data["column_count"] == 4
    assert ok.data["inferred_problem_type"] == TabularProblemType.BINARY.value
    assert ok.data["tabpfn_eligible"] is True
    assert len(ok.data["sha256"]) == 64

    # Path traversal must be rejected deterministically
    escape = tool.execute(dataset_path="../../etc/passwd")
    assert escape.success is False
    assert escape.evidence == "PATH_BOUNDARY_VIOLATION"


def test_atlas_run_experiment_zero_trust_and_injection_audit(sample_csv_workspace: Path):
    registry = ToolRegistry()
    registry.register(AtlasRunExperimentTool(workspace_root=sample_csv_workspace))

    # 1. Missing TrustedExecutionContext -> blocked by PolicyGate
    res_no_ctx = registry.execute_tool(
        "atlas_run_experiment",
        dataset_path="datasets/credit_sample.csv",
        target_column="defaulted",
    )
    assert res_no_ctx.success is False
    assert res_no_ctx.evidence == "POLICY_GATE_BLOCKED"

    # 2. Reserved approval injection -> blocked and audited as BLOCKED_INJECTION
    res_inj = registry.execute_tool(
        "atlas_run_experiment",
        dataset_path="datasets/credit_sample.csv",
        target_column="defaulted",
        user_approved=True,
    )
    assert res_inj.success is False
    assert res_inj.evidence == "POLICY_GATE_BLOCKED"

    events = OperatorToolAuditLedger.get_recent_events(limit=5)
    assert events[0]["outcome"] == ToolAuditOutcome.BLOCKED_INJECTION.value
    assert events[1]["outcome"] == ToolAuditOutcome.BLOCKED_POLICY.value


def test_resource_governor_tabular_ram_and_gpu_admission():
    gov = ResourceGovernor()

    # Scenario 1: AirLLM holds GPU lease, plenty of RAM -> CPU AutoGluon ALLOWED, GPU TabPFN BLOCKED
    gov.get_hardware_snapshot = MagicMock(
        return_value=HardwareSnapshot(
            vram_used_mib=2100,
            vram_free_mib=1900,
            ram_available_mib=8192,
            swap_used_mib=256,
            gpu_lease_locked=True,
        )
    )
    cpu_decision = gov.evaluate_tabular_budget(required_ram_mib=4096, require_gpu=False)
    assert cpu_decision.allowed is True

    gpu_decision = gov.evaluate_tabular_budget(required_ram_mib=4096, require_gpu=True)
    assert gpu_decision.allowed is False
    assert "GPU lease" in gpu_decision.reason

    # Scenario 2: Low host RAM -> CPU AutoGluon BLOCKED
    gov.get_hardware_snapshot = MagicMock(
        return_value=HardwareSnapshot(
            vram_used_mib=500,
            vram_free_mib=3500,
            ram_available_mib=1500,
            swap_used_mib=100,
            gpu_lease_locked=False,
        )
    )
    low_ram_decision = gov.evaluate_tabular_budget(required_ram_mib=4096, require_gpu=False)
    assert low_ram_decision.allowed is False
    assert "Insufficient host RAM" in low_ram_decision.reason


def test_atlas_tabpfn_license_gate_and_hardened_docker_command(sample_csv_workspace: Path):
    gov = ResourceGovernor()
    gov.get_hardware_snapshot = MagicMock(
        return_value=HardwareSnapshot(
            vram_used_mib=400,
            vram_free_mib=3600,
            ram_available_mib=10000,
            swap_used_mib=0,
            gpu_lease_locked=False,
        )
    )
    tool = AtlasRunExperimentTool(workspace_root=sample_csv_workspace, governor=gov)

    # TabPFN without explicit license acknowledgement must fail closed
    args = {
        "dataset_path": "datasets/credit_sample.csv",
        "target_column": "defaulted",
        "engine_mode": AtlasEngineMode.TABPFN_FAST.value,
        "tabpfn_license_acknowledged": False,
    }
    ctx = _make_trusted_context(tool.name, args)
    res = tool.execute(execution_context=ctx, **args)
    assert res.success is False
    assert res.evidence == "TABPFN_LICENSE_REQUIRED"

    # Verify hardened Docker command invariants
    spec = AtlasExperimentSpec(
        experiment_id="atlas-sec-check",
        dataset_path="datasets/credit_sample.csv",
        target_column="defaulted",
        max_ram_mib=4096,
    )
    cmd = tool.build_docker_command(
        dataset_host_path=sample_csv_workspace / "datasets" / "credit_sample.csv",
        artifact_host_dir=sample_csv_workspace / "artifacts" / "atlas" / "atlas-sec-check",
        spec=spec,
        cpu_threads=3,
    )
    cmd_str = " ".join(cmd)
    assert "--network none" in cmd_str
    assert "--read-only" in cmd_str
    assert "--cap-drop=ALL" in cmd_str
    assert "--security-opt=no-new-privileges:true" in cmd_str
    assert "--user 1000:1000" in cmd_str
    assert ":ro" in cmd_str
    assert "--gpus" not in cmd_str
    assert "AZARK_DIRECT_DB_ACCESS=denied" in cmd_str


@pytest.mark.asyncio
async def test_atlas_summarize_artifact_and_controlled_memory_promotion(sample_csv_workspace: Path):
    exp_dir = sample_csv_workspace / "artifacts" / "atlas" / "exp-001"
    exp_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "experiment_id": "exp-001",
        "engine_mode": "autogluon_cpu",
        "dataset_path": "datasets/credit_sample.csv",
        "dataset_sha256": "abc123",
        "target_column": "defaulted",
        "eval_metric": "roc_auc",
        "best_model": "CatBoost",
        "best_score": 0.942,
        "leaderboard": [
            {"model_name": "CatBoost", "engine": "autogluon", "score_val": 0.942},
            {"model_name": "LightGBM", "engine": "autogluon", "score_val": 0.931},
        ],
        "completed_at": "2026-11-19T18:00:00+00:00",
    }
    (exp_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    summarize_tool = AtlasSummarizeArtifactTool(workspace_root=sample_csv_workspace)
    res = summarize_tool.execute(experiment_id="exp-001")
    assert res.success is True
    assert res.data["best_model"] == "CatBoost"
    assert res.data["provenance"]["source_type"] == "atlas_experiment_artifact"

    # Controlled promotion into existing AZARK Memory ledger
    kb = MagicMock()
    kb.query = AsyncMock(return_value=[])
    promoter = ControlledMemoryPromoter(kb=kb, ledger_path=sample_csv_workspace / "promo.json")
    promo_rec = await promoter.promote(
        subject="ATLAS Experiment exp-001",
        content=res.data["summary"],
        target_tier="EPISODIC_FACT",
        source_type=res.data["provenance"]["source_type"],
        source_ref=res.data["provenance"]["source_ref"],
        sensitivity="internal",
        promoted_by="tabular_ml_agent",
        task_id="task-atlas-01",
        agent_id="tabular_ml_agent",
    )
    assert promo_rec.status == "ACTIVE"
    assert "CatBoost" in promo_rec.content


@pytest.mark.skipif(
    os.environ.get("AZARK_RUN_TABULAR_SANDBOX_INTEGRATION") != "1",
    reason="Live AutoGluon sandbox integration test requires AZARK_RUN_TABULAR_SANDBOX_INTEGRATION=1",
)
def test_live_autogluon_sandbox_execution(sample_csv_workspace: Path):
    tool = AtlasRunExperimentTool(workspace_root=sample_csv_workspace)
    args = {
        "experiment_id": "atlas-live-smoke",
        "dataset_path": "datasets/credit_sample.csv",
        "target_column": "defaulted",
        "presets": "medium_quality",
        "time_limit_seconds": 30,
        "engine_mode": AtlasEngineMode.AUTOGLUON_CPU.value,
        "max_ram_mib": 3072,
    }
    ctx = _make_trusted_context(tool.name, args)
    res = tool.execute(execution_context=ctx, **args)
    assert res.success is True, res.error_message
    assert res.data["best_model"] is not None
    assert len(res.data["leaderboard"]) >= 1
