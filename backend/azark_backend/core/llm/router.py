"""
AZARK RAHC Model Router.
Evaluates 3-axis cognitive & hardware constraints:
1. Cognitive Complexity (Reasoning depth required)
2. Task Impact (Domain/analytical cost of failure) vs Action Risk (Tool execution blast radius)
3. Resource State (Real-time VRAM/RAM availability via ResourceGovernor)

Enforces D0, D1, D2, and D3 routing without false fall-throughs.
"""

import logging
import os
from typing import Any, Dict, Optional, Protocol, runtime_checkable
from uuid import uuid4

from core.llm.rahc_schemas import (
    CognitiveComplexity,
    TaskImpact,
    ActionRisk,
    ResourceState,
    OperationalPath,
    RAHCDecisionEvaluation,
    RoutingResult,
)

logger = logging.getLogger("AZARK.LLM.Router")

_P_FAIL_MAP = {
    CognitiveComplexity.LOW: 0.05,
    CognitiveComplexity.MEDIUM: 0.25,
    CognitiveComplexity.HIGH: 0.60,
}

_LOSS_MAP = {
    TaskImpact.LOW: 1.0,
    TaskImpact.MEDIUM: 2.0,
    TaskImpact.HIGH: 3.5,
    TaskImpact.CRITICAL: 5.0,
}


@runtime_checkable
class LLMProviderProtocol(Protocol):
    async def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        options: Optional[Dict[str, Any]] = None,
    ) -> Any:
        ...


class ModelRouter:
    """
    Resource-Aware Hierarchical Cascade (RAHC) Model Router.
    Calculates Expected Value (EV_deep) and selects D0, D1, D2, or D3.
    """

    def __init__(
        self,
        fast_provider: Optional[Any] = None,
        deep_provider: Optional[Any] = None,
        resource_governor: Optional[Any] = None,
        governor: Optional[Any] = None,
        threshold_theta: float = 0.65,
        local_deep_provider: Optional[Any] = None,
        enable_local_deep_tier: Optional[bool] = None,
        local_deep_theta: float = 0.45,
        d3_escalation_theta: float = 1.50,
        local_deep_model: Optional[str] = None,
        **kwargs: Any,
    ):
        self.threshold_theta = threshold_theta
        self.local_deep_theta = local_deep_theta
        self.d3_escalation_theta = d3_escalation_theta
        self.local_deep_provider = local_deep_provider
        self.local_deep_model = (
            local_deep_model
            or os.getenv(
                "AZARK_LOCAL_DEEP_MODEL",
                "pdurugyan/qwen3.5-9b-deepseek-v4-flash-Q4_K_M-v_2:latest",
            )
        )
        if enable_local_deep_tier is not None:
            self.enable_local_deep_tier = bool(enable_local_deep_tier)
        elif local_deep_provider is not None:
            self.enable_local_deep_tier = True
        else:
            self.enable_local_deep_tier = (
                os.getenv("AZARK_RAHC_ENABLE_D25", "0").strip() == "1"
                and not os.getenv("PYTEST_CURRENT_TEST")
            )
        self.resource_governor = resource_governor or governor

        if fast_provider is None and deep_provider is None:
            from core.llm.providers.airllm_provider import AirLLMProvider
            shared_airllm = AirLLMProvider()
            self.fast_provider = shared_airllm.for_profile("fast")
            self.deep_provider = shared_airllm.for_profile("deep")
        else:
            if fast_provider is not None:
                self.fast_provider = fast_provider
            else:
                from core.llm.providers.airllm_provider import AirLLMProfileProvider, AirLLMProvider
                if isinstance(deep_provider, AirLLMProvider):
                    self.fast_provider = deep_provider.for_profile("fast")
                elif isinstance(deep_provider, AirLLMProfileProvider):
                    self.fast_provider = deep_provider.parent.for_profile("fast")
                else:
                    self.fast_provider = AirLLMProvider().for_profile("fast")

            if deep_provider is not None:
                self.deep_provider = deep_provider
            else:
                from core.llm.providers.airllm_provider import AirLLMProfileProvider, AirLLMProvider
                if isinstance(self.fast_provider, AirLLMProvider):
                    self.deep_provider = self.fast_provider.for_profile("deep")
                elif isinstance(self.fast_provider, AirLLMProfileProvider):
                    self.deep_provider = self.fast_provider.parent.for_profile("deep")
                else:
                    self.deep_provider = AirLLMProvider().for_profile("deep")

    def _resolve_resource_state(self, explicit_state: Optional[ResourceState] = None) -> ResourceState:
        if explicit_state is not None:
            if not isinstance(explicit_state, ResourceState):
                raise ValueError(f"Invalid resource_state type: {type(explicit_state)}")
            return explicit_state

        if self.resource_governor is not None:
            for method_name in ("get_resource_state", "evaluate_resource_state", "check_state"):
                method = getattr(self.resource_governor, method_name, None)
                if callable(method):
                    try:
                        state = method()
                        if isinstance(state, ResourceState):
                            return state
                        logger.warning(
                            "ResourceGovernor.%s() returned invalid state %r; failing closed to UNAVAILABLE.",
                            method_name,
                            state,
                        )
                        return ResourceState.UNAVAILABLE
                    except Exception as exc:
                        logger.warning(
                            "ResourceGovernor.%s() failed (%s); failing closed to UNAVAILABLE.",
                            method_name,
                            exc,
                        )
                        return ResourceState.UNAVAILABLE
            logger.warning(
                "ResourceGovernor attached without a valid telemetry probe; failing closed to UNAVAILABLE."
            )
            return ResourceState.UNAVAILABLE
        logger.warning("No ResourceGovernor is configured; failing closed to UNAVAILABLE.")
        return ResourceState.UNAVAILABLE

    def evaluate_task(
        self,
        *args: Any,
        task_type: Optional[str] = None,
        complexity: Optional[CognitiveComplexity] = None,
        task_impact: Optional[TaskImpact] = None,
        action_risk: Optional[ActionRisk] = None,
        resource_state: Optional[ResourceState] = None,
        is_deterministic: bool = False,
        **kwargs: Any,
    ) -> RoutingResult:
        """
        Evaluates task across the 3 RAHC axes and produces a complete RoutingResult
        with a valid RAHCDecisionEvaluation payload.
        """
        pos_t_type: Optional[str] = None
        pos_comp: Any = None
        pos_impact: Any = None
        pos_risk: Any = None
        pos_res: Any = None

        if args:
            # Check CognitiveComplexity before str because str-Enum inherits from str
            if isinstance(args[0], CognitiveComplexity):
                pos_comp = args[0]
                if len(args) > 1:
                    pos_impact = args[1]
                if len(args) > 2:
                    pos_risk = args[2]
                if len(args) > 3:
                    pos_res = args[3]
            elif type(args[0]) is str:
                pos_t_type = args[0]
                if len(args) > 1:
                    pos_comp = args[1]
                if len(args) > 2:
                    pos_impact = args[2]
                if len(args) > 3:
                    pos_risk = args[3]
                if len(args) > 4:
                    pos_res = args[4]
            else:
                pos_comp = args[0]

        t_type = task_type if task_type is not None else (pos_t_type or "general")
        comp = complexity if complexity is not None else (
            pos_comp if pos_comp is not None else kwargs.get("task_complexity", CognitiveComplexity.LOW)
        )
        t_impact = task_impact if task_impact is not None else (
            pos_impact if pos_impact is not None else kwargs.get("impact", TaskImpact.LOW)
        )
        act_risk = action_risk if action_risk is not None else (
            pos_risk if pos_risk is not None else kwargs.get("risk", ActionRisk.LOW)
        )
        res_raw = resource_state if resource_state is not None else pos_res

        if not isinstance(comp, CognitiveComplexity):
            raise ValueError(f"Invalid complexity type: {type(comp)}")
        if not isinstance(t_impact, TaskImpact):
            raise ValueError(f"Invalid task_impact type: {type(t_impact)}")
        if not isinstance(act_risk, ActionRisk):
            raise ValueError(f"Invalid action_risk type: {type(act_risk)}")

        res_state = self._resolve_resource_state(res_raw)
        det = bool(is_deterministic or kwargs.get("deterministic", False) or t_type == "deterministic")
        requires_approval = act_risk in (ActionRisk.MEDIUM, ActionRisk.HIGH, ActionRisk.CRITICAL)

        # Step 1: Deterministic Route (D0)
        if det:
            eval_d0 = RAHCDecisionEvaluation(
                task_id=str(uuid4()),
                complexity=comp,
                risk=act_risk,
                task_impact=t_impact,
                resource_state=res_state,
                prob_small_failure=0.0,
                loss_on_failure=0.0,
                estimated_delta_time_sec=0.0,
                resource_cost=0.0,
                queue_cost=0.0,
                ev_deep_score=0.0,
                threshold_theta=self.threshold_theta,
                selected_path=OperationalPath.D0_DETERMINISTIC,
                requires_policy_approval=requires_approval,
            )
            return RoutingResult(
                selected_route=OperationalPath.D0_DETERMINISTIC,
                task_complexity=comp,
                task_impact=t_impact,
                action_risk=act_risk,
                decision_rationale="Deterministic capability matched. Bypassing neural LLM inference (D0).",
                resource_constraints=res_state,
                requires_human_approval=requires_approval,
                ev_score=0.0,
                decision_evaluation=eval_d0,
                provider_used="deterministic_engine",
            )

        cal = None
        cal_override = kwargs.get("calibration_path")
        if cal_override or os.getenv("AZARK_RAHC_USE_CALIBRATION", "0").strip() == "1":
            from core.llm.rahc_calibrator import load_active_rahc_calibration
            cal = load_active_rahc_calibration(cal_override)

        # Step 2: Failure probability of small planner based on CognitiveComplexity
        comp_key = getattr(comp, "value", str(comp)).lower()
        p_fail_small = cal.p_fail_for(comp_key, _P_FAIL_MAP[comp]) if cal is not None else _P_FAIL_MAP[comp]

        # Step 3: Analytical loss magnitude based strictly on TaskImpact
        l_failure = _LOSS_MAP[t_impact]

        # Step 4: Hardware penalty calculation
        delta_time = cal.delta_time_d25_sec if cal is not None else 15.0
        r_cost = (
            (0.2 if res_state == ResourceState.AVAILABLE else cal.r_cost_constrained)
            if cal is not None
            else (0.2 if res_state == ResourceState.AVAILABLE else 0.8)
        )
        q_cost = 0.1

        ev_score = round(
            (p_fail_small * l_failure) - (0.02 * delta_time) - (0.3 * r_cost) - (0.1 * q_cost),
            3,
        )

        force_local_deep = bool(kwargs.get("force_local_deep", False))
        use_d25 = self.enable_local_deep_tier or force_local_deep

        # Step 5: Route Selection Rules
        if force_local_deep and res_state != ResourceState.UNAVAILABLE:
            selected_path = OperationalPath.D2_5_LOCAL_DEEP
            provider_name = "ollama_local_deep_9b"
            rationale = (
                f"Explicit D2.5/9B operator tag matched (EV={ev_score}) "
                f"under {res_state.value} resources. Routed to Local Deep 9B Tier (D2.5)."
            )
        elif use_d25:
            if ev_score >= self.d3_escalation_theta and res_state == ResourceState.AVAILABLE:
                selected_path = OperationalPath.D3_DEEP_WORKER
                provider_name = "airllm_deep_worker"
                rationale = (
                    f"Critical cognitive benefit (EV={ev_score} >= theta_D3={self.d3_escalation_theta}) "
                    f"with available resources. Escalated to Deep Reasoning Tier (D3)."
                )
            elif ev_score > self.local_deep_theta and res_state in (
                ResourceState.AVAILABLE,
                ResourceState.CONSTRAINED,
            ):
                selected_path = OperationalPath.D2_5_LOCAL_DEEP
                provider_name = "ollama_local_deep_9b"
                rationale = (
                    f"High cognitive benefit (EV={ev_score} > theta_D2.5={self.local_deep_theta}) "
                    f"under {res_state.value} resources. Routed to Local Deep 9B Tier (D2.5)."
                )
            elif comp == CognitiveComplexity.HIGH:
                selected_path = OperationalPath.D2_FAST_MULTI
                provider_name = "airllm_fast_worker"
                rationale = (
                    f"High complexity task retained in Multi-step Fast Planning Tier (D2) "
                    f"due to EV ({ev_score} <= {self.local_deep_theta}) or resource constraints ({res_state.value})."
                )
            elif comp == CognitiveComplexity.MEDIUM:
                selected_path = OperationalPath.D2_FAST_MULTI
                provider_name = "airllm_fast_worker"
                rationale = "Medium complexity task routed to Multi-step Fast Planning Tier (D2)."
            else:
                selected_path = OperationalPath.D1_FAST_SINGLE
                provider_name = "airllm_fast_worker"
                rationale = "Low complexity task routed to Single-pass Fast Interactive Tier (D1)."
        elif ev_score > self.threshold_theta and res_state == ResourceState.AVAILABLE:
            selected_path = OperationalPath.D3_DEEP_WORKER
            provider_name = "airllm_deep_worker"
            rationale = (
                f"High cognitive benefit (EV={ev_score} > theta={self.threshold_theta}) "
                f"with available resources. Escalated to Deep Reasoning Tier (D3)."
            )
        elif comp == CognitiveComplexity.HIGH:
            selected_path = OperationalPath.D2_FAST_MULTI
            provider_name = "airllm_fast_worker"
            rationale = (
                f"High complexity task retained in Multi-step Fast Planning Tier (D2) "
                f"due to EV ({ev_score} <= {self.threshold_theta}) or resource constraints ({res_state.value})."
            )
        elif comp == CognitiveComplexity.MEDIUM:
            selected_path = OperationalPath.D2_FAST_MULTI
            provider_name = "airllm_fast_worker"
            rationale = "Medium complexity task routed to Multi-step Fast Planning Tier (D2)."
        else:
            selected_path = OperationalPath.D1_FAST_SINGLE
            provider_name = "airllm_fast_worker"
            rationale = "Low complexity task routed to Single-pass Fast Interactive Tier (D1)."

        eval_obj = RAHCDecisionEvaluation(
            task_id=str(uuid4()),
            complexity=comp,
            risk=act_risk,
            task_impact=t_impact,
            resource_state=res_state,
            prob_small_failure=p_fail_small,
            loss_on_failure=l_failure,
            estimated_delta_time_sec=delta_time,
            resource_cost=r_cost,
            queue_cost=q_cost,
            ev_deep_score=ev_score,
            threshold_theta=self.threshold_theta,
            selected_path=selected_path,
            requires_policy_approval=requires_approval,
        )

        return RoutingResult(
            selected_route=selected_path,
            task_complexity=comp,
            task_impact=t_impact,
            action_risk=act_risk,
            decision_rationale=rationale,
            resource_constraints=res_state,
            requires_human_approval=requires_approval,
            ev_score=ev_score,
            decision_evaluation=eval_obj,
            provider_used=provider_name,
        )

    @staticmethod
    def _extract_text(raw_output: Any) -> str:
        if isinstance(raw_output, str):
            return raw_output
        if hasattr(raw_output, "text") and isinstance(raw_output.text, str):
            return raw_output.text
        if hasattr(raw_output, "response") and isinstance(raw_output.response, str):
            return raw_output.response
        if isinstance(raw_output, dict):
            return str(raw_output.get("text") or raw_output.get("response") or raw_output)
        return str(raw_output)

    @staticmethod
    def _inject_tiered_skills(
        prompt: str,
        system_prompt: str,
        tier: str,
        task_type: str,
        telemetry: Dict[str, Any],
    ) -> str:
        """Selects On-Demand SKILL.md modules for 27B (deep) or local fast models with telemetry."""
        try:
            from core.skills import get_default_skill_registry
            reg = get_default_skill_registry()
            domain = None if not task_type or task_type == "general" else task_type
            max_skills = 2 if tier == "deep" else 1
            max_tokens = 650 if tier == "deep" else 220
            chosen = reg.select_skills(
                prompt,
                tier=tier,
                domain=domain,
                max_skills=max_skills,
                max_tokens=max_tokens,
            )
            if not chosen:
                return system_prompt
            telemetry["active_skills"] = [s.name for s in chosen]
            telemetry["skill_tier"] = tier
            block = "## ACTIVE AZARK SKILLS\n" + "\n\n".join(
                f"### SKILL: {s.name} ({s.source})\n{s.body}" for s in chosen
            )
            return f"{system_prompt}\n\n{block}".strip() if system_prompt else block
        except Exception as exc:
            logger.debug(f"SkillRegistry injection skipped for tier={tier}: {exc}")
            return system_prompt

    async def route_and_generate(
        self,
        prompt: str,
        system_prompt: str = "",
        task_type: str = "general",
        complexity: CognitiveComplexity = CognitiveComplexity.LOW,
        task_impact: TaskImpact = TaskImpact.LOW,
        action_risk: ActionRisk = ActionRisk.LOW,
        resource_state: Optional[ResourceState] = None,
        is_deterministic: bool = False,
        options: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> RoutingResult:
        """
        Evaluates task routing and executes generation on the selected tier.
        Supports explicit [ROUTE:D3] / [ROUTE:D0] operator tags in prompt.
        """
        force_local_deep = False
        if "[ROUTE:D0]" in prompt or prompt.strip().lower().startswith("status --kernel"):
            is_deterministic = True
        elif "[ROUTE:D2.5]" in prompt or "[ROUTE:9B]" in prompt:
            complexity = CognitiveComplexity.HIGH
            task_impact = TaskImpact.MEDIUM
            force_local_deep = True
        elif "[ROUTE:D3]" in prompt:
            complexity = CognitiveComplexity.HIGH
            task_impact = TaskImpact.HIGH

        result = self.evaluate_task(
            task_type=task_type,
            complexity=complexity,
            task_impact=task_impact,
            action_risk=action_risk,
            resource_state=resource_state,
            is_deterministic=is_deterministic,
            force_local_deep=force_local_deep,
            **kwargs,
        )

        if result.selected_route == OperationalPath.D0_DETERMINISTIC:
            result.response = None
            result.provider_used = "deterministic_engine"
            return result

        try:
            if result.selected_route == OperationalPath.D3_DEEP_WORKER:
                deep_system = self._inject_tiered_skills(
                    prompt, system_prompt, "deep", task_type, result.telemetry
                )
                raw_resp = await self.deep_provider.generate(
                    prompt=prompt, system_prompt=deep_system, options=options
                )
                if (hasattr(raw_resp, "ok") and not raw_resp.ok) or getattr(raw_resp, "status", None) == "error":
                    # Enforce AirLLM-only fail-closed policy: never silently fall back to Ollama or another engine
                    err_msg = getattr(raw_resp, "error_message", getattr(raw_resp, "error", "AirLLM deep worker unavailable"))
                    logger.error(f"AirLLM D3 worker failed (fail-closed, no fallback): {err_msg}")
                    result.error = str(err_msg)
                    result.response = f"Inference error: {err_msg}"
                    result.provider_used = "airllm_deep_worker"
                    result.telemetry["d3_error"] = str(err_msg)
                else:
                    result.response = self._extract_text(raw_resp)
                    result.provider_used = "airllm_deep_worker"
            elif result.selected_route == OperationalPath.D2_5_LOCAL_DEEP:
                deep_system = self._inject_tiered_skills(
                    prompt, system_prompt, "deep", task_type, result.telemetry
                )
                local_opts = dict(options or {})
                local_opts.setdefault("model", self.local_deep_model)
                result.telemetry["specialist_model_tier"] = "local_deep_9b"
                target_provider = self.local_deep_provider or self.fast_provider
                raw_resp = await target_provider.generate(
                    prompt=prompt, system_prompt=deep_system, options=local_opts
                )
                if (hasattr(raw_resp, "ok") and not raw_resp.ok) or getattr(raw_resp, "status", None) == "error":
                    err_msg = getattr(raw_resp, "error_message", getattr(raw_resp, "error", "Local Deep 9B worker unavailable"))
                    logger.error(f"Local Deep D2.5 worker failed: {err_msg}")
                    result.error = str(err_msg)
                    result.response = f"Inference error: {err_msg}"
                    result.provider_used = "ollama_local_deep_9b"
                    result.telemetry["d25_error"] = str(err_msg)
                else:
                    result.response = self._extract_text(raw_resp)
                    result.provider_used = "ollama_local_deep_9b"
            else:
                effective_options = dict(options or {})
                if task_type == "coding" or "[ROUTE:CODER]" in prompt:
                    effective_options.setdefault("model", "coder")
                    result.telemetry["specialist_model_tier"] = "coder"
                elif task_type == "classify":
                    effective_options.setdefault("model", "qwen3-0.6b")
                    result.telemetry["specialist_model_tier"] = "tiny"
                fast_system = system_prompt if task_type == "classify" else self._inject_tiered_skills(prompt, system_prompt, "fast", task_type, result.telemetry)
                raw_resp = await self.fast_provider.generate(
                    prompt=prompt, system_prompt=fast_system, options=effective_options
                )
                if (hasattr(raw_resp, "ok") and not raw_resp.ok) or getattr(raw_resp, "status", None) == "error":
                    err_msg = getattr(raw_resp, "error_message", getattr(raw_resp, "error", "AirLLM fast worker unavailable"))
                    logger.error(f"AirLLM fast worker failed (fail-closed, no fallback): {err_msg}")
                    result.error = str(err_msg)
                    result.response = f"Inference error: {err_msg}"
                    result.provider_used = "airllm_fast_worker"
                else:
                    result.response = self._extract_text(raw_resp)
                    result.provider_used = "airllm_fast_worker"
        except Exception as exc:
            logger.error(f"Generation error on route {result.selected_route}: {exc}")
            result.error = str(exc)
            result.response = f"Inference error: {exc}"

        return result
