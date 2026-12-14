"""
Independent heuristic and LLM-ready critic implementation for AZARK plans.
Audits subtasks for blast-radius limits, unmonitored mutations, and operational risks.
"""

from __future__ import annotations

from typing import List, Optional
from core.planner.schemas import (
    PlanVersion,
    PlanStep,
    Finding,
    CritiqueFamily,
    RiskSeverity,
)


class HeuristicCritic:
    """
    Evaluates plan steps against operational safety heuristics:
    1. Blast Radius Quota: Caps maximum mutating steps in a single plan.
    2. Unmonitored Write Check: High-risk file modifications must have preconditions.
    3. Terminal Command Guard: Dangerous destructive bash tokens flagged immediately.
    """

    DESTRUCTIVE_TOKENS = ("rm -rf", "mkfs", "dd if=", "> /dev/sd", "chmod -R 777")

    def __init__(self, max_mutations: int = 5):
        self.max_mutations = max_mutations

    def critique(self, plan: PlanVersion) -> List[Finding]:
        findings: List[Finding] = []
        mutating_steps_count = 0

        for step in plan.steps:
            action_lower = step.action.lower()
            params = step.parameters

            # Check 1: Count mutating actions for blast radius quota
            if action_lower in ("write_file", "delete_file", "terminal_exec", "modify"):
                mutating_steps_count += 1

            # Check 2: Destructive terminal tokens
            if action_lower == "terminal_exec":
                command = params.get("command", "")
                if any(token in command for token in self.DESTRUCTIVE_TOKENS):
                    findings.append(
                        Finding(
                            id=f"critic-destructive-command-{step.id}",
                            family=CritiqueFamily.RISK,
                            severity=RiskSeverity.CRITICAL,
                            message=f"Step '{step.id}' contains highly destructive command tokens: '{command}'.",
                            target_step_id=step.id,
                            suggested_fix="Break down command into verifiable isolated actions or escalate to human.",
                        )
                    )

            # Check 3: Mutating actions without state preconditions
            if action_lower in ("write_file", "modify") and step.is_high_risk:
                if not step.preconditions:
                    findings.append(
                        Finding(
                            id=f"critic-missing-precondition-{step.id}",
                            family=CritiqueFamily.FEASIBILITY,
                            severity=RiskSeverity.HIGH,
                            message=f"High-risk mutation in step '{step.id}' specifies no prerequisite preconditions.",
                            target_step_id=step.id,
                            suggested_fix="Declare expected state in 'preconditions' before mutating target.",
                        )
                    )

        # Check 4: Blast radius breach
        if mutating_steps_count > self.max_mutations:
            findings.append(
                Finding(
                    id="critic-blast-radius-exceeded",
                    family=CritiqueFamily.RISK,
                    severity=RiskSeverity.HIGH,
                    message=f"Plan mutation count ({mutating_steps_count}) exceeds blast-radius limit ({self.max_mutations}).",
                    suggested_fix="Decompose goal into smaller hierarchical sub-plans.",
                )
            )

        return findings
