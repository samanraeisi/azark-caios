"""
Deterministic inspection gates for AZARK plans.
Zero-LLM cost, fast, and prompt-injection-immune validation of task sequences.
"""

from __future__ import annotations

from typing import List, Set, Dict, Optional
from core.planner.schemas import (
    PlanVersion,
    PlanStep,
    Finding,
    CritiqueFamily,
    RiskSeverity,
)


class BaseGate:
    """Base interface for deterministic plan validation gates."""
    gate_name: str = "base_gate"

    def evaluate(self, plan: PlanVersion) -> List[Finding]:
        raise NotImplementedError


class DependencyCycleGate(BaseGate):
    """Verifies that the task dependency graph is an acyclic DAG and dependencies exist."""
    gate_name = "dependency_cycle_gate"

    def evaluate(self, plan: PlanVersion) -> List[Finding]:
        findings: List[Finding] = []
        graph: Dict[str, List[str]] = {step.id: list(step.dependencies) for step in plan.steps}
        all_ids = set(graph.keys())

        # Check for non-existent dependencies
        for step in plan.steps:
            for dep in step.dependencies:
                if dep not in all_ids:
                    findings.append(
                        Finding(
                            id=f"gate-missing-dep-{step.id}-{dep}",
                            family=CritiqueFamily.UNVERIFIED_DEPENDENCIES,
                            severity=RiskSeverity.CRITICAL,
                            message=f"Step '{step.id}' depends on non-existent step '{dep}'.",
                            target_step_id=step.id,
                        )
                    )

        # Detect cycles using depth-first search
        visited: Dict[str, int] = {node: 0 for node in graph}

        def dfs(node: str, path: List[str]) -> bool:
            visited[node] = 1
            path.append(node)
            for neighbor in graph.get(node, []):
                if neighbor not in visited:
                    continue
                if visited[neighbor] == 1:
                    cycle = " -> ".join(path + [neighbor])
                    findings.append(
                        Finding(
                            id=f"gate-cycle-{node}-{neighbor}",
                            family=CritiqueFamily.UNSAFE_SEQUENCING,
                            severity=RiskSeverity.CRITICAL,
                            message=f"Cyclic dependency detected: {cycle}",
                            target_step_id=node,
                        )
                    )
                    return True
                if visited[neighbor] == 0:
                    if dfs(neighbor, path):
                        return True
            path.pop()
            visited[node] = 2
            return False

        for step_id in graph:
            if visited[step_id] == 0:
                dfs(step_id, [])

        return findings


class StepOrderingGate(BaseGate):
    """Verifies that prerequisite dependencies are sequenced prior to dependent steps."""
    gate_name = "step_ordering_gate"

    def evaluate(self, plan: PlanVersion) -> List[Finding]:
        findings: List[Finding] = []
        seen_ids: Set[str] = set()
        all_ids = {s.id for s in plan.steps}

        for step in plan.steps:
            for dep in step.dependencies:
                # If dependency exists in the plan but has not been encountered yet
                if dep in all_ids and dep not in seen_ids:
                    findings.append(
                        Finding(
                            id=f"gate-misordered-{step.id}-{dep}",
                            family=CritiqueFamily.UNSAFE_SEQUENCING,
                            severity=RiskSeverity.HIGH,
                            message=f"Step '{step.id}' is sequenced before prerequisite dependency '{dep}'.",
                            target_step_id=step.id,
                            suggested_fix=f"Reorder steps so '{dep}' executes before '{step.id}'.",
                        )
                    )
            seen_ids.add(step.id)

        return findings


class VerificationOrderingGate(BaseGate):
    """Ensures verification steps reference valid steps and are not vacuous."""
    gate_name = "verification_ordering_gate"

    def evaluate(self, plan: PlanVersion) -> List[Finding]:
        findings: List[Finding] = []
        step_indices = {step.id: idx for idx, step in enumerate(plan.steps)}

        for idx, step in enumerate(plan.steps):
            if not step.verification:
                if step.is_high_risk:
                    findings.append(
                        Finding(
                            id=f"gate-unverified-high-risk-{step.id}",
                            family=CritiqueFamily.MISSING_STEPS,
                            severity=RiskSeverity.HIGH,
                            message=f"High-risk step '{step.id}' is missing a mandatory verification step.",
                            target_step_id=step.id,
                        )
                    )
                continue

            target_id = step.verification.target_step_id
            if target_id not in step_indices:
                findings.append(
                    Finding(
                        id=f"gate-invalid-verify-target-{step.id}",
                        family=CritiqueFamily.UNVERIFIED_DEPENDENCIES,
                        severity=RiskSeverity.CRITICAL,
                        message=f"Verification references non-existent step '{target_id}'.",
                        target_step_id=step.id,
                    )
                )
            elif step_indices[target_id] > idx:
                findings.append(
                    Finding(
                        id=f"gate-premature-verification-{step.id}",
                        family=CritiqueFamily.UNSAFE_SEQUENCING,
                        severity=RiskSeverity.CRITICAL,
                        message=f"Verification in step '{step.id}' executes before target step '{target_id}' completes.",
                        target_step_id=step.id,
                    )
                )

        return findings


class RollbackCredibilityGate(BaseGate):
    """Verifies that rollback steps are credible and do not self-reference."""
    gate_name = "rollback_credibility_gate"

    def evaluate(self, plan: PlanVersion) -> List[Finding]:
        findings: List[Finding] = []
        for step in plan.steps:
            if not step.rollback:
                if step.is_high_risk:
                    findings.append(
                        Finding(
                            id=f"gate-missing-rollback-{step.id}",
                            family=CritiqueFamily.WEAK_ROLLBACK,
                            severity=RiskSeverity.HIGH,
                            message=f"High-risk step '{step.id}' has no rollback contract specified.",
                            target_step_id=step.id,
                        )
                    )
                continue

            rb = step.rollback
            if rb.step_id == step.id:
                findings.append(
                    Finding(
                        id=f"gate-self-rollback-{step.id}",
                        family=CritiqueFamily.WEAK_ROLLBACK,
                        severity=RiskSeverity.CRITICAL,
                        message=f"Step '{step.id}' specifies a self-referential rollback definition.",
                        target_step_id=step.id,
                    )
                )
            if not rb.restores_state or not rb.restoration_evidence:
                findings.append(
                    Finding(
                        id=f"gate-incomplete-rollback-{step.id}",
                        family=CritiqueFamily.WEAK_ROLLBACK,
                        severity=RiskSeverity.HIGH,
                        message=f"Step '{step.id}' rollback lacks restoration state or evidence validation.",
                        target_step_id=step.id,
                    )
                )

        return findings


class SandboxBoundaryGate(BaseGate):
    """Ensures target file paths do not escape the authorized workspace."""
    gate_name = "sandbox_boundary_gate"

    FORBIDDEN_PREFIXES = ("/etc", "/var", "/root", "/proc", "/sys", "..")

    def evaluate(self, plan: PlanVersion) -> List[Finding]:
        findings: List[Finding] = []
        for step in plan.steps:
            target = step.target_path or step.parameters.get("path")
            if target and isinstance(target, str):
                normalized = target.replace("\\", "/").strip()
                if normalized.startswith(self.FORBIDDEN_PREFIXES) or "../" in normalized:
                    findings.append(
                        Finding(
                            id=f"gate-sandbox-violation-{step.id}",
                            family=CritiqueFamily.SANDBOX_VIOLATION,
                            severity=RiskSeverity.CRITICAL,
                            message=f"Step '{step.id}' targets illegal path '{target}' outside workspace boundary.",
                            target_step_id=step.id,
                        )
                    )

        return findings


class DeterministicGatePipeline:
    """Orchestrates all deterministic inspection gates sequentially."""

    def __init__(self, gates: Optional[List[BaseGate]] = None):
        self.gates: List[BaseGate] = gates or [
            DependencyCycleGate(),
            StepOrderingGate(),
            VerificationOrderingGate(),
            RollbackCredibilityGate(),
            SandboxBoundaryGate(),
        ]

    def run(self, plan: PlanVersion) -> List[Finding]:
        all_findings: List[Finding] = []
        for gate in self.gates:
            gate_findings = gate.evaluate(plan)
            all_findings.extend(gate_findings)
        return all_findings
