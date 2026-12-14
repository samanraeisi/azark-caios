"""
Unit tests for the PlannerCriticEngine loop and auto-repair capabilities.
"""

import pytest
from core.planner.schemas import (
    PlanVersion,
    PlanStep,
    RollbackStep,
    VerificationStep,
    Finding,
    PlanStatus,
    RiskSeverity,
    CritiqueFamily,
)
from core.planner.engine import PlannerCriticEngine, topological_sort_steps


def test_topological_sort_orders_dependencies_correctly():
    steps = [
        PlanStep(id="step-3", name="Deploy", action="deploy", dependencies=["step-2"]),
        PlanStep(id="step-1", name="Init", action="init"),
        PlanStep(id="step-2", name="Build", action="build", dependencies=["step-1"]),
    ]
    sorted_steps = topological_sort_steps(steps)
    assert sorted_steps is not None
    sorted_ids = [s.id for s in sorted_steps]
    assert sorted_ids == ["step-1", "step-2", "step-3"]


def test_engine_auto_repairs_misordered_plan():
    # step-2 is defined before step-1 in the list, but depends on step-1
    misordered_plan = PlanVersion(
        plan_id="p-misordered",
        goal="Auto repair sequence test",
        steps=[
            PlanStep(
                id="step-2",
                name="Execute mutation",
                action="modify",
                dependencies=["step-1"],
            ),
            PlanStep(
                id="step-1",
                name="Prepare environment",
                action="setup",
            ),
        ],
    )
    engine = PlannerCriticEngine(max_revisions=2, auto_repair=True)
    report = engine.evaluate_plan(misordered_plan)

    assert report.approved is True
    assert report.status == PlanStatus.APPROVED
    assert report.reason_code == "CRITIC_SATISFIED"
    assert misordered_plan.steps[0].id == "step-1"
    assert misordered_plan.steps[1].id == "step-2"


def test_engine_escalates_on_uncorrectable_cycle():
    cyclic_plan = PlanVersion(
        plan_id="p-cycle",
        goal="Unresolvable cycle",
        steps=[
            PlanStep(id="step-1", name="Step 1", action="run", dependencies=["step-2"]),
            PlanStep(id="step-2", name="Step 2", action="run", dependencies=["step-1"]),
        ],
    )
    engine = PlannerCriticEngine(max_revisions=2)
    report = engine.evaluate_plan(cyclic_plan)

    assert report.approved is False
    assert report.status == PlanStatus.ESCALATED
    assert report.reason_code == "CRITICAL_GATE_VIOLATION"
    assert report.requires_escalation is True
    assert any("cyclic dependency" in f.message.lower() for f in report.findings)


def test_engine_revision_loop_converges_to_approval():
    initial_plan = PlanVersion(
        plan_id="p-converge",
        goal="Plan requiring revision to satisfy critic",
        steps=[
            PlanStep(id="step-1", name="Initial unverified step", action="execute", is_high_risk=True)
        ],
    )

    def mock_critic(plan: PlanVersion) -> list[Finding]:
        # Critic flags high-risk steps without verification
        findings = []
        for s in plan.steps:
            if s.is_high_risk and not s.verification:
                findings.append(
                    Finding(
                        id=f"critic-missing-verify-{s.id}",
                        family=CritiqueFamily.MISSING_STEPS,
                        severity=RiskSeverity.HIGH,
                        message=f"Step '{s.id}' lacks safety verification.",
                        target_step_id=s.id,
                    )
                )
        return findings

    def mock_planner_reviser(plan: PlanVersion, findings: list[Finding]) -> PlanVersion:
        # Planner adds verification to resolve critic finding
        revised_steps = []
        for s in plan.steps:
            revised_step = s.model_copy()
            if revised_step.is_high_risk:
                revised_step.verification = VerificationStep(
                    step_id="v-fixed",
                    target_step_id=s.id,
                    assertion_type="exit_code",
                    expected_value=0,
                )
                revised_step.rollback = RollbackStep(
                    step_id="rb-fixed",
                    action="restore",
                    restores_state="clean",
                    restoration_evidence="verify_clean",
                )
            revised_steps.append(revised_step)
        plan.steps = revised_steps
        return plan

    engine = PlannerCriticEngine(max_revisions=3)
    report = engine.evaluate_plan(
        initial_plan, critic_fn=mock_critic, revision_fn=mock_planner_reviser
    )

    assert report.approved is True
    assert report.status == PlanStatus.APPROVED
    assert report.version == 2
    assert report.reason_code == "CRITIC_SATISFIED"


def test_engine_escalates_when_budget_exhausted():
    stubborn_plan = PlanVersion(
        plan_id="p-stubborn",
        goal="Unconverging plan",
        steps=[PlanStep(id="step-1", name="Step", action="exec")],
    )

    def strict_never_satisfied_critic(plan: PlanVersion) -> list[Finding]:
        return [
            Finding(
                id="critic-always-reject",
                family=CritiqueFamily.RISK,
                severity=RiskSeverity.HIGH,
                message="Persistent risk detected across all revisions.",
            )
        ]

    engine = PlannerCriticEngine(max_revisions=2)
    report = engine.evaluate_plan(stubborn_plan, critic_fn=strict_never_satisfied_critic)

    assert report.approved is False
    assert report.status == PlanStatus.ESCALATED
    assert report.reason_code == "REVISION_BUDGET_EXHAUSTED"
    assert report.requires_escalation is True
