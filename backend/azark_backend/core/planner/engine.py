"""
Core loop orchestration engine and auto-repair controller for AZARK OS.
Manages the draft -> deterministic gates -> auto-repair -> critic -> revise -> escalate lifecycle.
"""

from __future__ import annotations

from typing import List, Optional, Callable, Dict, Set
from core.planner.schemas import (
    PlanVersion,
    PlanStep,
    Finding,
    CritiqueReport,
    PlanStatus,
    RiskSeverity,
    CritiqueFamily,
)
from core.planner.gates import DeterministicGatePipeline


def topological_sort_steps(steps: List[PlanStep]) -> Optional[List[PlanStep]]:
    """
    Deterministically reorder steps so all dependencies appear before dependent steps.
    Returns None if a cycle is detected.
    """
    step_map = {step.id: step for step in steps}
    adj: Dict[str, List[str]] = {step.id: list(step.dependencies) for step in steps}
    in_degree: Dict[str, int] = {step.id: 0 for step in steps}

    for step_id, deps in adj.items():
        for dep in deps:
            if dep not in step_map:
                return None  # Missing dependency cannot be topologically sorted

    # Calculate in-degree based on dependents
    dependents: Dict[str, List[str]] = {step.id: [] for step in steps}
    for step_id, deps in adj.items():
        for dep in deps:
            dependents[dep].append(step_id)
            in_degree[step_id] += 1

    # Queue of steps with 0 unresolved dependencies
    queue: List[str] = [step_id for step_id, deg in in_degree.items() if deg == 0]
    # Deterministic alphabetical ordering for equal-tier tasks
    queue.sort()

    sorted_ids: List[str] = []
    while queue:
        current = queue.pop(0)
        sorted_ids.append(current)
        for dep_of in dependents.get(current, []):
            in_degree[dep_of] -= 1
            if in_degree[dep_of] == 0:
                queue.append(dep_of)
                queue.sort()

    if len(sorted_ids) != len(steps):
        return None  # Cycle detected

    return [step_map[sid] for sid in sorted_ids]


class PlannerCriticEngine:
    """
    Executes the hierarchical planning review loop.
    Enforces deterministic gate immunity, auto-repairs ordering defects,
    and coordinates independent critic evaluations.
    """

    def __init__(
        self,
        gate_pipeline: Optional[DeterministicGatePipeline] = None,
        max_revisions: int = 3,
        auto_repair: bool = True,
    ):
        self.gate_pipeline = gate_pipeline or DeterministicGatePipeline()
        self.max_revisions = max(1, max_revisions)
        self.auto_repair = auto_repair

    def evaluate_plan(
        self,
        plan: PlanVersion,
        critic_fn: Optional[Callable[[PlanVersion], List[Finding]]] = None,
        revision_fn: Optional[Callable[[PlanVersion, List[Finding]], PlanVersion]] = None,
    ) -> CritiqueReport:
        """
        Runs the full planning evaluation loop through gates, repair, and critic.
        """
        current_plan = plan

        for revision_idx in range(1, self.max_revisions + 1):
            current_plan.version = revision_idx

            # Step 1: Run deterministic gates
            gate_findings = self.gate_pipeline.run(current_plan)

            # Step 2: Attempt deterministic auto-repair if sequence defects are found
            if gate_findings and self.auto_repair:
                has_ordering_issues = any(
                    f.family in (CritiqueFamily.UNSAFE_SEQUENCING, CritiqueFamily.UNVERIFIED_DEPENDENCIES)
                    and "cycle" not in f.message.lower()
                    for f in gate_findings
                )
                if has_ordering_issues:
                    reordered = topological_sort_steps(current_plan.steps)
                    if reordered is not None:
                        current_plan.steps = reordered
                        # Re-run gates after auto-repair
                        gate_findings = self.gate_pipeline.run(current_plan)

            # Step 3: Handle persistent critical gate violations (Fail-Closed)
            critical_gate_findings = [
                f for f in gate_findings if f.severity in (RiskSeverity.CRITICAL, RiskSeverity.HIGH)
            ]
            if critical_gate_findings:
                if revision_fn and revision_idx < self.max_revisions:
                    current_plan = revision_fn(current_plan, critical_gate_findings)
                    continue

                return CritiqueReport(
                    plan_id=current_plan.plan_id,
                    version=current_plan.version,
                    approved=False,
                    status=PlanStatus.ESCALATED,
                    reason_code="CRITICAL_GATE_VIOLATION",
                    findings=critical_gate_findings,
                    requires_escalation=True,
                )

            # Step 4: Run independent critic evaluation (LLM or mock callback)
            critic_findings: List[Finding] = []
            if critic_fn is not None:
                critic_findings = critic_fn(current_plan)

            # Step 5: Check critic satisfaction
            blocking_critic_findings = [
                f for f in critic_findings if f.severity in (RiskSeverity.CRITICAL, RiskSeverity.HIGH)
            ]

            if not blocking_critic_findings:
                # All gates passed and critic is satisfied
                return CritiqueReport(
                    plan_id=current_plan.plan_id,
                    version=current_plan.version,
                    approved=True,
                    status=PlanStatus.APPROVED,
                    reason_code="CRITIC_SATISFIED",
                    findings=critic_findings,
                    requires_escalation=False,
                )

            # Step 6: Revise plan if budget allows
            if revision_fn and revision_idx < self.max_revisions:
                current_plan = revision_fn(current_plan, blocking_critic_findings)
            else:
                return CritiqueReport(
                    plan_id=current_plan.plan_id,
                    version=current_plan.version,
                    approved=False,
                    status=PlanStatus.ESCALATED,
                    reason_code="REVISION_BUDGET_EXHAUSTED",
                    findings=blocking_critic_findings,
                    requires_escalation=True,
                )

        return CritiqueReport(
            plan_id=current_plan.plan_id,
            version=current_plan.version,
            approved=False,
            status=PlanStatus.ESCALATED,
            reason_code="LOOP_TERMINATED_WITHOUT_CONVERGENCE",
            findings=[],
            requires_escalation=True,
        )
