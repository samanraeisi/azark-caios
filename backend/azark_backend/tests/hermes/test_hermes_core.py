"""
Integration tests for the Hermes Orchestrator.
Verifies that Hermes correctly routes plans through the Planner-Critic engine and Policy Bridge.
"""

from __future__ import annotations

import pytest
from core.planner.schemas import PlanVersion, PlanStep
from nexus.application.hermes.core import HermesOrchestrator


def test_hermes_authorizes_safe_plan():
    hermes = HermesOrchestrator()
    
    safe_plan = PlanVersion(
        plan_id="p-hermes-safe",
        goal="Read configuration",
        steps=[
            PlanStep(
                id="step-1",
                name="Read file",
                action="read_file",
                target_path="azark_workspace/config.json",
            )
        ],
    )
    
    result = hermes.orchestrate_plan(safe_plan)
    
    assert result["decision"] == "AUTHORIZED"
    assert "execution_id" in result
    assert result["requires_human_approval"] is False


def test_hermes_escalates_destructive_plan():
    hermes = HermesOrchestrator()
    
    danger_plan = PlanVersion(
        plan_id="p-hermes-danger",
        goal="Cleanup system",
        steps=[
            PlanStep(
                id="step-1",
                name="Delete everything",
                action="terminal_exec",
                parameters={"command": "rm -rf /"},
            )
        ],
    )
    
    result = hermes.orchestrate_plan(danger_plan)
    
    assert result["decision"] == "ESCALATED_TO_HUMAN"
    assert "approval_id" in result
    assert result["requires_human_approval"] is True
    assert result["findings_count"] > 0
