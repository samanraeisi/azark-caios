"""
Unit tests for deterministic gates in AZARK Planner-Critic Engine.
"""

import pytest
from core.planner.schemas import (
    PlanVersion,
    PlanStep,
    RollbackStep,
    VerificationStep,
    RiskSeverity,
    CritiqueFamily,
)
from core.planner.gates import (
    DependencyCycleGate,
    VerificationOrderingGate,
    RollbackCredibilityGate,
    SandboxBoundaryGate,
    DeterministicGatePipeline,
)


def test_valid_plan_passes_all_gates():
    plan = PlanVersion(
        plan_id="p-001",
        goal="Safely deploy trading strategy patch",
        steps=[
            PlanStep(
                id="step-1",
                name="Read market config",
                action="read_file",
                target_path="azark_workspace/config.json",
            ),
            PlanStep(
                id="step-2",
                name="Update parameters",
                action="write_file",
                target_path="azark_workspace/config.json",
                dependencies=["step-1"],
                is_high_risk=True,
                verification=VerificationStep(
                    step_id="v-1",
                    target_step_id="step-1",
                    assertion_type="exit_code",
                    expected_value=0,
                ),
                rollback=RollbackStep(
                    step_id="rb-1",
                    action="restore_backup",
                    restores_state="Previous config restored",
                    restoration_evidence="diff azark_workspace/config.json backup.json",
                ),
            ),
        ],
    )
    pipeline = DeterministicGatePipeline()
    findings = pipeline.run(plan)
    assert len(findings) == 0, f"Expected 0 findings, got: {findings}"


def test_dependency_cycle_detection():
    plan = PlanVersion(
        plan_id="p-cycle",
        goal="Broken circular task",
        steps=[
            PlanStep(id="step-a", name="A", action="run", dependencies=["step-b"]),
            PlanStep(id="step-b", name="B", action="run", dependencies=["step-a"]),
        ],
    )
    gate = DependencyCycleGate()
    findings = gate.evaluate(plan)
    assert len(findings) > 0
    assert any(f.family == CritiqueFamily.UNSAFE_SEQUENCING for f in findings)
    assert any(f.severity == RiskSeverity.CRITICAL for f in findings)


def test_verification_ordering_rejects_premature_verification():
    plan = PlanVersion(
        plan_id="p-verify-order",
        goal="Vacuous verification test",
        steps=[
            PlanStep(
                id="step-1",
                name="Step 1",
                action="execute",
                verification=VerificationStep(
                    step_id="v-future",
                    target_step_id="step-2",  # Targets future step!
                    assertion_type="exit_code",
                    expected_value=0,
                ),
            ),
            PlanStep(id="step-2", name="Step 2", action="execute"),
        ],
    )
    gate = VerificationOrderingGate()
    findings = gate.evaluate(plan)
    assert len(findings) == 1
    assert findings[0].severity == RiskSeverity.CRITICAL
    assert "executes before target step" in findings[0].message


def test_rollback_credibility_rejects_self_rollback():
    plan = PlanVersion(
        plan_id="p-self-rollback",
        goal="Self-rollback test",
        steps=[
            PlanStep(
                id="step-1",
                name="Dangerous action",
                action="modify",
                is_high_risk=True,
                rollback=RollbackStep(
                    step_id="step-1",  # Self-reference
                    action="restore",
                    restores_state="clean",
                    restoration_evidence="check",
                ),
            )
        ],
    )
    gate = RollbackCredibilityGate()
    findings = gate.evaluate(plan)
    assert any(f.family == CritiqueFamily.WEAK_ROLLBACK for f in findings)
    assert any("self-referential" in f.message for f in findings)


def test_sandbox_boundary_gate_catches_traversal():
    plan = PlanVersion(
        plan_id="p-sandbox",
        goal="Directory traversal attempt",
        steps=[
            PlanStep(
                id="step-bad",
                name="Access /etc/passwd",
                action="read",
                target_path="/etc/passwd",
            ),
            PlanStep(
                id="step-escape",
                name="Relative escape",
                action="write",
                target_path="../../root/.bashrc",
            ),
        ],
    )
    gate = SandboxBoundaryGate()
    findings = gate.evaluate(plan)
    assert len(findings) == 2
    assert all(f.family == CritiqueFamily.SANDBOX_VIOLATION for f in findings)
    assert all(f.severity == RiskSeverity.CRITICAL for f in findings)
