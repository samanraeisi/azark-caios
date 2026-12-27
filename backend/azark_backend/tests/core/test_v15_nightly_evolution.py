"""Offline tests for v1.5 autonomous nightly evolution (Agent 3 scope).

Covers Sleep-Time Hardware/Thermal Gate, immutable Evaluator Pinning (reward
hacking defense), the Architect -> Builder -> Validator nightly pipeline, and
the ACE/GEPA Playbook Delta Optimizer. 100% offline: tmp_path workspaces,
injected telemetry, and injected stage callables; no Docker/network/LLM.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from core.security.agent_identity import AgentIdentityRegistry
from core.security.sandbox import ExecutionSandbox

from core.evolution.sleep_gate import SleepGate, SleepGateDecision
from core.evolution.evaluator_pin import EvaluatorPin, EvaluatorTamperError
from core.evolution.playbook_delta import (
    PlaybookDeltaOptimizer,
    PairedVerdict,
    PlaybookDelta,
    DeltaOperation,
)
from core.evolution.nightly_pipeline import (
    NightlyPipeline,
    EvolutionProposal,
    ValidationReport,
)


# --------------------------------------------------------------------------- helpers


class _FakeTelemetry:
    def __init__(
        self,
        *,
        on_battery: bool = False,
        gpu_temp_c: float | None = None,
        free_ram_bytes: int | None = None,
        idle_seconds: float | None = None,
        p1p2: int = 0,
    ):
        self._on_battery = on_battery
        self._gpu = gpu_temp_c
        self._ram = free_ram_bytes
        self._idle = idle_seconds
        self._p1p2 = p1p2

    def is_on_battery(self) -> bool | None:
        return self._on_battery

    def gpu_temperature_c(self) -> float | None:
        return self._gpu

    def free_ram_bytes(self) -> int | None:
        return self._ram

    def idle_seconds(self) -> float | None:
        return self._idle

    def active_p1_p2_tasks(self) -> int | None:
        return self._p1p2


def _gate(**kwargs) -> SleepGate:
    return SleepGate(telemetry=_FakeTelemetry(**kwargs), min_idle_seconds=900.0, max_gpu_temp_c=70.0)


def _init_git_repo(root: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(root), *args],
            check=True,
            capture_output=True,
            text=True,
        )

    git("init", "-b", "main")
    git("config", "user.email", "test@local")
    git("config", "user.name", "AZARK Test")
    (root / "README.md").write_text("# repo\n", encoding="utf-8")
    git("add", "README.md")
    git("commit", "-m", "chore: seed repo")


def _seed_repo(root: Path) -> list[str]:
    """Create source + protected evaluator/policy files; return evaluator paths."""
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src" / "existing.py").write_text("EXISTING = 1\n", encoding="utf-8")
    (root / "tests").mkdir(parents=True, exist_ok=True)
    (root / "tests" / "core").mkdir(parents=True, exist_ok=True)
    (root / "tests" / "core" / "test_locked.py").write_text("LOCKED = 1\n", encoding="utf-8")
    (root / "core").mkdir(parents=True, exist_ok=True)
    (root / "core" / "security").mkdir(parents=True, exist_ok=True)
    (root / "core" / "security" / "policy_gate.py").write_text("POLICY = 1\n", encoding="utf-8")
    (root / "core" / "security" / "founder_gate.py").write_text("FOUNDER = 1\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(root), "add", "-A"],
        check=True, capture_output=True, text=True,
    )
    subprocess.run(
        ["git", "-C", str(root), "commit", "-m", "chore: seed evaluator and source files"],
        check=True, capture_output=True, text=True,
    )
    return [
        "tests/core/test_locked.py",
        "core/security/policy_gate.py",
        "core/security/founder_gate.py",
    ]


# ================================================================== SleepGate


def test_sleepgate_blocks_battery_power():
    decision = _gate(on_battery=True, gpu_temp_c=60.0, idle_seconds=3600.0, p1p2=0).evaluate()
    assert decision.allowed is False
    assert "on_battery_power" in decision.reasons


def test_sleepgate_blocks_overheating_gpu():
    decision = _gate(on_battery=False, gpu_temp_c=70.0, idle_seconds=3600.0, p1p2=0).evaluate()
    assert decision.allowed is False
    assert any("gpu_temperature_c" in r for r in decision.reasons)

    # 69.9C is below the 70C ceiling.
    decision_ok = _gate(on_battery=False, gpu_temp_c=69.9, idle_seconds=3600.0, p1p2=0).evaluate()
    assert decision_ok.allowed is True, decision_ok.reasons


def test_sleepgate_blocks_active_p1p2_load():
    decision = _gate(on_battery=False, gpu_temp_c=60.0, idle_seconds=3600.0, p1p2=1).evaluate()
    assert decision.allowed is False
    assert any("active_p1p2_tasks" in r for r in decision.reasons)


def test_sleepgate_blocks_insufficient_idle():
    decision = _gate(on_battery=False, gpu_temp_c=60.0, idle_seconds=100.0, p1p2=0).evaluate()
    assert decision.allowed is False
    assert any("idle_seconds" in r for r in decision.reasons)

    # Unknown idle (None) is treated as not-explicitly-passing -> blocked.
    decision_unk = _gate(on_battery=False, gpu_temp_c=60.0, idle_seconds=None, p1p2=0).evaluate()
    assert decision_unk.allowed is False


def test_sleepgate_allows_when_all_preconditions_pass():
    decision = _gate(
        on_battery=False, gpu_temp_c=55.0, idle_seconds=3600.0, p1p2=0,
        free_ram_bytes=8 * 1024 * 1024 * 1024,
    ).evaluate()
    assert decision.allowed is True
    assert decision.reasons == []


# ================================================================== EvaluatorPin


def test_evaluator_pin_verifies_clean_files(tmp_path: Path):
    (tmp_path / "test_foo.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "policy_gate.py").write_text("p = 1\n", encoding="utf-8")
    pin = EvaluatorPin.compute(tmp_path, ["test_foo.py", "policy_gate.py"])
    assert pin.locked is True
    pin.verify(tmp_path, ["test_foo.py", "policy_gate.py"])


def test_evaluator_pin_detects_test_file_tampering_fail_closed(tmp_path: Path):
    (tmp_path / "test_foo.py").write_text("x = 1\n", encoding="utf-8")
    pin = EvaluatorPin.compute(tmp_path, ["test_foo.py"])
    (tmp_path / "test_foo.py").write_text("x = 999  # tampered\n", encoding="utf-8")
    with pytest.raises(EvaluatorTamperError):
        pin.verify(tmp_path, ["test_foo.py"])


def test_evaluator_pin_detects_policy_gate_tampering(tmp_path: Path):
    (tmp_path / "policy_gate_x.py").write_text("p = 1\n", encoding="utf-8")
    pin = EvaluatorPin.compute(tmp_path, ["policy_gate_x.py"])
    (tmp_path / "policy_gate_x.py").write_text("p = 2\n", encoding="utf-8")
    with pytest.raises(EvaluatorTamperError):
        pin.verify(tmp_path, ["policy_gate_x.py"])


def test_evaluator_pin_detects_founder_gate_tampering(tmp_path: Path):
    (tmp_path / "founder_gate_y.py").write_text("f = 1\n", encoding="utf-8")
    pin = EvaluatorPin.compute(tmp_path, ["founder_gate_y.py"])
    (tmp_path / "founder_gate_y.py").write_text("f = 2\n", encoding="utf-8")
    with pytest.raises(EvaluatorTamperError):
        pin.verify(tmp_path, ["founder_gate_y.py"])


def test_evaluator_pin_detects_removed_pinned_file(tmp_path: Path):
    (tmp_path / "test_foo.py").write_text("x = 1\n", encoding="utf-8")
    pin = EvaluatorPin.compute(tmp_path, ["test_foo.py"])
    (tmp_path / "test_foo.py").unlink()
    with pytest.raises(EvaluatorTamperError):
        pin.verify(tmp_path, ["test_foo.py"])


# ================================================================== PlaybookDeltaOptimizer (ACE/GEPA)


def test_propose_delta_never_emits_full_file_rewrite():
    opt = PlaybookDeltaOptimizer()
    playbook = "def step():\n    pass\n"
    traces = ["trace one", "trace two"]
    delta = opt.propose_delta(traces, playbook, max_operations=4)
    assert isinstance(delta, PlaybookDelta)
    assert delta.is_full_rewrite is False
    assert len(delta.operations) <= 4
    for op in delta.operations:
        assert op.op in ("add", "refine", "remove")
        assert op.is_full_file_rewrite(playbook) is False


def test_propose_delta_flags_full_file_rewrite_fail_closed():
    opt = PlaybookDeltaOptimizer()
    playbook = "def step():\n    pass\n"
    delta = opt.propose_delta(["trace"], playbook, max_operations=1)
    # A single refinement equal to the whole playbook counts as a rewrite.
    single = DeltaOperation(op="refine", target="t", anchor="a", content=playbook)
    delta2 = PlaybookDelta(delta_id="x")
    delta2.add_operation(single, playbook)
    assert delta2.is_full_rewrite is True
    with pytest.raises(ValueError, match="full-file rewrite"):
        opt.apply_delta(playbook, delta2)


def test_apply_delta_is_incremental_not_full_rewrite():
    opt = PlaybookDeltaOptimizer()
    playbook = "def step():\n    pass\n"
    delta = PlaybookDelta(delta_id="d")
    delta.add_operation(
        DeltaOperation(op="refine", target="t", anchor="step", content="    # refined\n"),
        playbook,
    )
    assert delta.is_full_rewrite is False
    evolved = opt.apply_delta(playbook, delta)
    assert "def step():" in evolved
    assert "# refined" in evolved
    assert evolved != playbook


def test_paired_regression_blocks_any_scenario_regression():
    opt = PlaybookDeltaOptimizer()
    baseline = {"login": 0.9, "checkout": 0.8, "search": 0.7}
    candidate = {"login": 0.9, "checkout": 0.5, "search": 0.9}  # checkout regressed
    verdict = opt.evaluate_paired_regression(baseline, candidate)
    assert verdict.accepted is False
    assert "checkout" in verdict.regressed_scenarios


def test_paired_regression_blocks_zero_net_improvement():
    opt = PlaybookDeltaOptimizer()
    baseline = {"a": 0.5, "b": 0.5}
    candidate = {"a": 0.5, "b": 0.5}  # identical, zero net improvement
    verdict = opt.evaluate_paired_regression(baseline, candidate)
    assert verdict.accepted is False
    assert "zero net improvement" in verdict.reason.lower()


def test_paired_regression_accepts_strict_net_improvement():
    opt = PlaybookDeltaOptimizer()
    baseline = {"a": 0.5, "b": 0.5}
    candidate = {"a": 0.7, "b": 0.5}  # improved on a, none regressed
    verdict = opt.evaluate_paired_regression(baseline, candidate)
    assert verdict.accepted is True
    assert verdict.net_delta > 0


def test_paired_regression_accepts_float_scores_on_improvement():
    opt = PlaybookDeltaOptimizer()
    verdict = opt.evaluate_paired_regression(0.5, 0.8)
    assert verdict.accepted is True
    verdict_same = opt.evaluate_paired_regression(0.5, 0.5)
    assert verdict_same.accepted is False


# ================================================================== NightlyPipeline


def _make_pipeline(
    tmp_path: Path,
    evaluator_paths: list[str] | None = None,
    *,
    enforce_sleep_gate: bool = False,
    pending_dir: Path | None = None,
):
    _init_git_repo(tmp_path)
    paths = evaluator_paths or _seed_repo(tmp_path)
    return NightlyPipeline(
        repo_root=tmp_path,
        evaluator_paths=paths,
        pending_dir=pending_dir,
        enforce_sleep_gate=enforce_sleep_gate,
    )


def test_pipeline_role_separation_via_agent_identity_registry(tmp_path: Path):
    pipeline = _make_pipeline(tmp_path)
    registry: AgentIdentityRegistry = pipeline.registry
    worktree = pipeline.repo_root  # use repo root as a workspace for the registry check

    arch_tok = registry.new_ephemeral_token()
    arch = registry.register("arch-1", "architect", arch_tok, workspace_path=worktree)
    build_tok = registry.new_ephemeral_token()
    build = registry.register("build-1", "builder", build_tok, workspace_path=worktree)
    val_tok = registry.new_ephemeral_token()
    val = registry.register("val-1", "validator", val_tok, workspace_path=worktree)

    # Architect: read+analyze only, never write.
    assert registry.authorize("arch-1", "read", ephemeral_token=arch_tok, path=worktree)
    assert not registry.authorize("arch-1", "write", ephemeral_token=arch_tok, path=worktree)
    # Validator: read+test only, never write.
    assert registry.authorize("val-1", "read", ephemeral_token=val_tok, path=worktree)
    assert registry.authorize("val-1", "test", ephemeral_token=val_tok, path=worktree)
    assert not registry.authorize("val-1", "write", ephemeral_token=val_tok, path=worktree)
    # Builder: write/test scoped to workspace, not outside it.
    assert registry.authorize("build-1", "write", ephemeral_token=build_tok, path=worktree)
    assert not registry.authorize("build-1", "write", ephemeral_token=build_tok, path=worktree.parent)


def test_pipeline_rejects_out_of_scope_builder_edit(tmp_path: Path):
    pipeline = _make_pipeline(tmp_path)

    def out_of_scope_builder(identity, worktree, proposal):
        # Attempts to edit a protected security file outside allowed_paths.
        return ["core/security/sandbox.py"]

    pipe = NightlyPipeline(
        repo_root=tmp_path,
        evaluator_paths=pipeline.evaluator_paths,
        sandbox=ExecutionSandbox(workspace=tmp_path),
        enforce_sleep_gate=False,
        dry_run=False,
        builder_build=out_of_scope_builder,
        architect_propose=lambda ident, wt: EvolutionProposal(
            proposal_id="prop-oos",
            allowed_paths=("src",),
            acceptance_criteria=("src only",),
            rationale="src only",
        ),
    )
    result = pipe.run()
    assert result.allowed is False
    assert result.stage_reached == "builder"
    assert any("out-of-scope" in e for e in result.errors)
    assert result.pending_path is None
    assert result.merged_to_main is False


def test_pipeline_parks_clean_change_pending_never_merges_main(tmp_path: Path):
    pipeline = _make_pipeline(tmp_path)

    def clean_builder(identity, worktree, proposal):
        target = worktree / "src" / "feature.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("FEATURE = 1\n", encoding="utf-8")
        return ["src/feature.py"]

    def pass_validator(identity, worktree, proposal):
        return ValidationReport(
            report_id="rep-clean",
            status="PASS",
            signature=hashlib.sha256(b"clean").hexdigest(),
        )

    pipe = NightlyPipeline(
        repo_root=tmp_path,
        evaluator_paths=pipeline.evaluator_paths,
        sandbox=ExecutionSandbox(workspace=tmp_path),
        enforce_sleep_gate=False,
        builder_build=clean_builder,
        validator_verify=pass_validator,
        architect_propose=lambda ident, wt: EvolutionProposal(
            proposal_id="prop-clean",
            allowed_paths=("src",),
            acceptance_criteria=("feature added",),
            rationale="add feature",
        ),
        dry_run=False,
    )
    result = pipe.run()
    assert result.allowed is True
    assert result.stage_reached == "release_package"
    assert result.pending_path is not None
    assert result.pending_path.is_dir()
    assert result.merged_to_main is False
    assert result.diff_hash is not None and len(result.diff_hash) == 64

    bundle = result.pending_path
    assert (bundle / "proposal.json").exists()
    assert (bundle / "validation_report.json").exists()
    assert (bundle / "diff_hash.txt").exists()
    assert (bundle / "merged_to_main.txt").exists()
    assert (bundle / "merged_to_main.txt").read_text(encoding="utf-8").strip() == "false"

    # Active main must be untouched (worktree never merges to main).
    main_readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert main_readme == "# repo\n"
    diff = subprocess.run(
        ["git", "-C", str(tmp_path), "diff", "--quiet", "HEAD"],
        capture_output=True, text=True,
    )
    assert diff.returncode == 0, diff.stderr
    status = subprocess.run(
        ["git", "-C", str(tmp_path), "status", "--porcelain", "--untracked-files=no"],
        capture_output=True, text=True,
    )
    assert status.stdout.strip() == "", status.stdout


def test_pipeline_validator_blocks_evaluator_tampering(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    pipeline = _make_pipeline(tmp_path)

    def clean_builder(identity, worktree, proposal):
        return []

    def pass_validator(identity, worktree, proposal):
        return ValidationReport(
            report_id="rep-tamper",
            status="PASS",
            signature=hashlib.sha256(b"x").hexdigest(),
        )

    # Force the pinned EvaluatorPin.verify to fail fail-closed (simulating a
    # tampered evaluator/policy file detected inside the worktree).
    monkeypatch.setattr(
        EvaluatorPin,
        "verify",
        lambda self, root, paths=None: (_ for _ in ()).throw(
            EvaluatorTamperError("simulated test/policy tampering")
        ),
    )

    pipe = NightlyPipeline(
        repo_root=tmp_path,
        evaluator_paths=pipeline.evaluator_paths,
        sandbox=ExecutionSandbox(workspace=tmp_path),
        enforce_sleep_gate=False,
        builder_build=clean_builder,
        validator_verify=pass_validator,
        dry_run=False,
    )
    result = pipe.run()
    assert result.allowed is False
    assert result.stage_reached == "validator"
    assert any("tampering" in e for e in result.errors)
    assert result.pending_path is None
    assert result.merged_to_main is False


def test_sleepgate_decision_equality_and_structure():
    d1 = SleepGateDecision(allowed=True, reasons=[])
    d2 = SleepGateDecision(allowed=True, reasons=[])
    d3 = SleepGateDecision(allowed=False, reasons=["on_battery_power"])
    assert d1 == d2
    assert d1 != d3
    assert repr(d3).startswith("SleepGateDecision")
