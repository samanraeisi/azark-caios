"""
Package 3 Test Suite: RAHC Model Router & Cognitive Risk Separation.
Validates scenarios T3.1 through T3.10 completely offline without live LLM or GPU dependencies.
"""

import sys
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

# Resolve project root
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from core.llm.rahc_schemas import (
    CognitiveComplexity,
    TaskImpact,
    ActionRisk,
    DecisionRisk,
    ResourceState,
    OperationalPath,
    RoutingResult,
    RAHCDecisionEvaluation,
)
from core.llm.router import ModelRouter


class MockLLMProvider:
    """Mock provider simulating inference without sockets or daemons."""
    def __init__(self, name: str):
        self.name = name

    async def generate(self, prompt: str, system_prompt: str = "", options=None) -> str:
        return f"[{self.name}] response to: {prompt[:30]}"


async def run_tests():
    print("\n--- RUNNING PACKAGE 3 ROUTER VERIFICATION SUITE ---")
    mock_fast = MockLLMProvider("Ollama-Mock")
    mock_deep = MockLLMProvider("AirLLM-Mock")
    router = ModelRouter(fast_provider=mock_fast, deep_provider=mock_deep)

    # ------------------------------------------------------------------
    # T3.1: Independent Separation of TaskImpact and ActionRisk
    # ------------------------------------------------------------------
    # ActionRisk must NOT influence ev_score
    r_low_risk = router.evaluate_task(
        complexity=CognitiveComplexity.LOW,
        task_impact=TaskImpact.LOW,
        action_risk=ActionRisk.LOW,
        resource_state=ResourceState.AVAILABLE
    )
    r_crit_risk = router.evaluate_task(
        complexity=CognitiveComplexity.LOW,
        task_impact=TaskImpact.LOW,
        action_risk=ActionRisk.CRITICAL,
        resource_state=ResourceState.AVAILABLE
    )
    assert r_low_risk.ev_score == r_crit_risk.ev_score, "T3.1 Failed: ActionRisk altered EV score."
    assert r_low_risk.selected_route == r_crit_risk.selected_route == OperationalPath.D1_FAST_SINGLE
    assert r_low_risk.requires_human_approval is False
    assert r_crit_risk.requires_human_approval is True

    # TaskImpact MUST influence ev_score
    r_high_impact = router.evaluate_task(
        complexity=CognitiveComplexity.HIGH,
        task_impact=TaskImpact.HIGH,
        action_risk=ActionRisk.LOW,
        resource_state=ResourceState.AVAILABLE
    )
    assert r_high_impact.ev_score > r_low_risk.ev_score, "T3.1 Failed: TaskImpact did not alter EV score."
    print("[PASS] T3.1 — TaskImpact and ActionRisk are strictly decoupled.")

    # ------------------------------------------------------------------
    # T3.2: Valid RoutingResult Structure
    # ------------------------------------------------------------------
    res = router.evaluate_task(
        complexity=CognitiveComplexity.MEDIUM,
        task_impact=TaskImpact.MEDIUM,
        action_risk=ActionRisk.HIGH,
        resource_state=ResourceState.AVAILABLE
    )
    assert isinstance(res, RoutingResult)
    assert res.selected_route == OperationalPath.D2_FAST_MULTI
    assert res.task_complexity == CognitiveComplexity.MEDIUM
    assert res.task_impact == TaskImpact.MEDIUM
    assert res.action_risk == ActionRisk.HIGH
    assert len(res.decision_rationale) > 10
    assert res.resource_constraints == ResourceState.AVAILABLE
    assert res.requires_human_approval is True
    assert isinstance(res.ev_score, float)
    assert isinstance(res.decision_evaluation, RAHCDecisionEvaluation)
    print("[PASS] T3.2 — RoutingResult satisfies complete structured schema.")

    # ------------------------------------------------------------------
    # T3.3: Prevention of False Fall-Through from HIGH Complexity to D1
    # ------------------------------------------------------------------
    # Scenario: High complexity but low analytical impact (EV <= theta)
    res_high_low = router.evaluate_task(
        complexity=CognitiveComplexity.HIGH,
        task_impact=TaskImpact.LOW,
        action_risk=ActionRisk.LOW,
        resource_state=ResourceState.AVAILABLE
    )
    assert res_high_low.ev_score <= router.threshold_theta
    assert res_high_low.selected_route == OperationalPath.D2_FAST_MULTI, (
        f"T3.3 Failed: High complexity fell to {res_high_low.selected_route.value} instead of D2!"
    )
    print("[PASS] T3.3 — HIGH complexity prevented from dropping to D1.")

    # ------------------------------------------------------------------
    # T3.4: Deterministic Route Execution (D0)
    # ------------------------------------------------------------------
    res_d0_flag = router.evaluate_task(is_deterministic=True)
    res_d0_type = router.evaluate_task(task_type="deterministic")
    assert res_d0_flag.selected_route == OperationalPath.D0_DETERMINISTIC
    assert res_d0_type.selected_route == OperationalPath.D0_DETERMINISTIC
    assert res_d0_flag.ev_score == 0.0

    # Ensure async route_and_generate does not call providers on D0
    gen_d0 = await router.route_and_generate(prompt="read config", is_deterministic=True)
    assert gen_d0.selected_route == OperationalPath.D0_DETERMINISTIC
    assert gen_d0.provider_used == "deterministic_engine"
    assert gen_d0.response is None
    print("[PASS] T3.4 — Deterministic D0 route adheres to capability protocol.")

    # ------------------------------------------------------------------
    # T3.5: Canonical Decision Verification (D1, D2, D3)
    # ------------------------------------------------------------------
    # D1: Low complexity, Low impact
    r_d1 = router.evaluate_task(CognitiveComplexity.LOW, TaskImpact.LOW, ActionRisk.LOW, ResourceState.AVAILABLE)
    assert r_d1.selected_route == OperationalPath.D1_FAST_SINGLE

    # D2: Medium complexity, Medium impact
    r_d2 = router.evaluate_task(CognitiveComplexity.MEDIUM, TaskImpact.MEDIUM, ActionRisk.LOW, ResourceState.AVAILABLE)
    assert r_d2.selected_route == OperationalPath.D2_FAST_MULTI

    # D3: High complexity, High impact, Resources Available
    r_d3 = router.evaluate_task(CognitiveComplexity.HIGH, TaskImpact.HIGH, ActionRisk.LOW, ResourceState.AVAILABLE)
    assert r_d3.selected_route == OperationalPath.D3_DEEP_WORKER
    print("[PASS] T3.5 — Canonical D1, D2, and D3 routes verified.")

    # ------------------------------------------------------------------
    # T3.6: Resource Constraints Impact on Route Selection
    # ------------------------------------------------------------------
    # High/High under CONSTRAINED resources must downgrade D3 -> D2
    r_constrained = router.evaluate_task(
        complexity=CognitiveComplexity.HIGH,
        task_impact=TaskImpact.HIGH,
        action_risk=ActionRisk.LOW,
        resource_state=ResourceState.CONSTRAINED
    )
    assert r_constrained.selected_route == OperationalPath.D2_FAST_MULTI

    # High/High under UNAVAILABLE resources must downgrade D3 -> D2
    r_unavail = router.evaluate_task(
        complexity=CognitiveComplexity.HIGH,
        task_impact=TaskImpact.HIGH,
        action_risk=ActionRisk.LOW,
        resource_state=ResourceState.UNAVAILABLE
    )
    assert r_unavail.selected_route == OperationalPath.D2_FAST_MULTI
    print("[PASS] T3.6 — Hardware constraints properly downgrade execution to D2.")

    # ------------------------------------------------------------------
    # T3.7: Incomplete or Invalid Input Rejection
    # ------------------------------------------------------------------
    try:
        router.evaluate_task(complexity="SUPER_HIGH")  # type: ignore
        assert False, "T3.7 Failed: String accepted instead of CognitiveComplexity enum."
    except ValueError:
        pass

    try:
        router.evaluate_task(task_impact="EXTREME")  # type: ignore
        assert False, "T3.7 Failed: String accepted instead of TaskImpact enum."
    except ValueError:
        pass
    print("[PASS] T3.7 — Invalid input types rejected cleanly with ValueError.")

    # ------------------------------------------------------------------
    # T3.8: Complete Offline Mocking (No Live Daemons/Sockets)
    # ------------------------------------------------------------------
    # Verify execution of D1, D2, D3 via mock providers
    out_d1 = await router.route_and_generate("fast task", complexity=CognitiveComplexity.LOW)
    assert out_d1.provider_used == "airllm_fast_worker"
    assert "Ollama-Mock" in out_d1.response

    out_d3 = await router.route_and_generate(
        "deep architecture task",
        complexity=CognitiveComplexity.HIGH,
        task_impact=TaskImpact.HIGH,
        resource_state=ResourceState.AVAILABLE
    )
    assert out_d3.provider_used == "airllm_deep_worker"
    assert "AirLLM-Mock" in out_d3.response
    print("[PASS] T3.8 — Tests execute 100% offline with zero external services.")

    # ------------------------------------------------------------------
    # T3.9: Schema Backward Compatibility
    # ------------------------------------------------------------------
    # Existing consumers importing DecisionRisk must not break
    assert DecisionRisk == ActionRisk
    assert DecisionRisk.HIGH == ActionRisk.HIGH
    eval_rec = RAHCDecisionEvaluation(
        complexity=CognitiveComplexity.LOW,
        risk=DecisionRisk.MEDIUM,
        resource_state=ResourceState.AVAILABLE,
        prob_small_failure=0.15,
        loss_on_failure=1.0,
        estimated_delta_time_sec=15.0,
        resource_cost=0.2,
        ev_deep_score=-0.22,
        threshold_theta=0.65,
        selected_path=OperationalPath.D1_FAST_SINGLE,
    )
    assert eval_rec.risk == ActionRisk.MEDIUM
    assert eval_rec.task_impact == TaskImpact.LOW
    print("[PASS] T3.9 — Schema backward compatibility with DecisionRisk preserved.")

    # ------------------------------------------------------------------
    # T3.10: Router Decision Never Converts to Tool Authorization
    # ------------------------------------------------------------------
    # A routing decision with requires_human_approval=False or True has NO tool grant
    r_auto = router.evaluate_task(complexity=CognitiveComplexity.LOW, action_risk=ActionRisk.LOW)
    assert not hasattr(r_auto, "approval_grant_id")
    assert not hasattr(r_auto, "is_human_approved")

    r_human = router.evaluate_task(complexity=CognitiveComplexity.LOW, action_risk=ActionRisk.HIGH)
    assert r_human.requires_human_approval is True
    assert not hasattr(r_human, "approval_grant_id")
    # Authorization remains strictly enforced by BaseTool/PolicyGate via TrustedExecutionContext
    print("[PASS] T3.10 — Router decision strictly isolated from tool execution permission.")

    print("\n[SUCCESS] ALL 10 ROUTER TESTS (T3.1 - T3.10) PASSED PERFECTLY!")


if __name__ == "__main__":
    asyncio.run(run_tests())
