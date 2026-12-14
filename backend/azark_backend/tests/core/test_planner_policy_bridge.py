"""
Unit tests for HeuristicCritic and PlannerPolicyBridge integration.
"""

import pytest
from core.planner.schemas import (
    PlanVersion,
    PlanStep,
    PlanStatus,
    RiskSeverity,
    CritiqueReport,
    Finding,
    CritiqueFamily,
)
from core.planner.critic import HeuristicCritic
from core.planner.policy_bridge import PlannerPolicyBridge
from core.security.execution_context import TrustedExecutionRegistry


def test_heuristic_critic_detects_destructive_command():
    plan = PlanVersion(
        plan_id="p-destruct",
        goal="Dangerous cleanup",
        steps=[
            PlanStep(
                id="step-rm",
                name="Force delete",
                action="terminal_exec",
                parameters={"command": "rm -rf /workspace/data"},
            )
        ],
    )
    critic = HeuristicCritic()
    findings = critic.critique(plan)

    assert len(findings) == 1
    assert findings[0].severity == RiskSeverity.CRITICAL
    assert "destructive command tokens" in findings[0].message


def test_heuristic_critic_detects_blast_radius_overflow():
    steps = [
        PlanStep(id=f"step-{i}", name=f"Mutate {i}", action="write_file")
        for i in range(6)
    ]
    plan = PlanVersion(plan_id="p-blast", goal="Mass changes", steps=steps)
    critic = HeuristicCritic(max_mutations=5)
    findings = critic.critique(plan)

    assert any(f.id == "critic-blast-radius-exceeded" for f in findings)
    assert any(f.severity == RiskSeverity.HIGH for f in findings)


def test_policy_bridge_authorizes_approved_plan():
    plan = PlanVersion(
        plan_id="p-approved",
        goal="Safe read task",
        steps=[PlanStep(id="step-1", name="Read", action="read_file", target_path="data.txt")],
    )
    report = CritiqueReport(
        plan_id=plan.plan_id,
        version=1,
        approved=True,
        status=PlanStatus.APPROVED,
        reason_code="CRITIC_SATISFIED",
        findings=[],
    )

    registry = TrustedExecutionRegistry()
    bridge = PlannerPolicyBridge(registry=registry)
    result = bridge.process_report(report, plan)

    assert result["decision"] == "AUTHORIZED"
    assert result["requires_human_approval"] is False
    assert result["execution_id"] == "exec-p-approved"
    assert result["grant_id"] is not None
    assert result["approved_steps"] == 1


def test_policy_bridge_handles_escalation_decision():
    plan = PlanVersion(
        plan_id="p-escalate",
        goal="Risky migration",
        steps=[PlanStep(id="step-1", name="Migrate", action="modify")],
    )
    report = CritiqueReport(
        plan_id=plan.plan_id,
        version=1,
        approved=False,
        status=PlanStatus.ESCALATED,
        reason_code="CRITICAL_GATE_VIOLATION",
        findings=[
            Finding(
                id="f-1",
                family=CritiqueFamily.RISK,
                severity=RiskSeverity.CRITICAL,
                message="Unverified database modification.",
            )
        ],
        requires_escalation=True,
    )

    bridge = PlannerPolicyBridge()
    result = bridge.process_report(report, plan)

    assert result["decision"] == "ESCALATED_TO_HUMAN"
    assert result["requires_human_approval"] is True
    assert result["approval_id"] is not None
    assert result["findings_count"] == 1
