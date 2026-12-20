"""
AZARK OS — Canonical Model Gateway Facade (Option A: AirLLM-Only).
Enforces local-first offline inference through the single serialized AirLLMProvider
with zero silent cloud or Ollama fallback.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from core.llm.gpu_arbiter import (
    Priority,
    UnifiedGPUGovernor,
    get_gpu_governor,
)
from core.llm.providers.airllm_provider import AirLLMProfileProvider, AirLLMProvider
from core.security.privacy_gate import (
    EgressMode,
    PrivacyEgressBlockedError,
    PrivacyGate,
)

logger = logging.getLogger("AZARK.ModelGateway")

try:
    from core.llm.base import BaseLLMProvider
except ImportError:
    class BaseLLMProvider:
        pass


class UniversalLLMProvider(BaseLLMProvider):
    """
    Backward-compatible gateway facade strictly bound to the serialized local AirLLM worker.
    """

    def __init__(
        self,
        airllm_provider: Optional[AirLLMProvider] = None,
        profile: str = "fast",
        *,
        privacy_gate: Optional[PrivacyGate] = None,
        target_provider: str = "local-airllm",
        mode: EgressMode = EgressMode.LOCAL_ONLY,
        explicit_opt_in: bool = False,
        local_available: bool = True,
        remote_fallback: Optional[Callable[..., Any]] = None,
        gpu_governor: Optional[UnifiedGPUGovernor] = None,
    ) -> None:
        self.engine = "airllm"
        self.profile = profile
        self._shared_provider = airllm_provider or AirLLMProvider()
        self.llm: AirLLMProfileProvider = self._shared_provider.for_profile(profile)
        self._privacy_gate = privacy_gate or PrivacyGate()
        self._target_provider = target_provider
        self._mode = mode
        self._explicit_opt_in = explicit_opt_in
        self._local_available = local_available
        self._remote_fallback = remote_fallback
        self._gpu_governor = gpu_governor
        logger.info("UniversalLLMProvider initialized in strict AirLLM-only mode (profile=%s)", profile)

    async def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        options: Optional[dict[str, Any]] = None,
        *,
        privacy_gate: Optional[PrivacyGate] = None,
        target_provider: Optional[str] = None,
        mode: Optional[EgressMode] = None,
        explicit_opt_in: Optional[bool] = None,
        local_available: Optional[bool] = None,
        gpu_priority: Optional[Priority] = None,
    ) -> str:
        gate = privacy_gate or self._privacy_gate
        target = target_provider or self._target_provider
        egress_mode = mode or self._mode
        opt_in = self._explicit_opt_in if explicit_opt_in is None else explicit_opt_in
        local_ok = self._local_available if local_available is None else local_available

        combined = f"{prompt}\n\n{system_prompt}" if system_prompt else prompt
        decision = gate.evaluate(
            combined,
            target,
            egress_mode,
            opt_in,
            local_available=local_ok,
        )

        effective_prompt = prompt
        effective_system = system_prompt
        token_map: Optional[dict[str, str]] = None
        if decision.requires_restoration and decision.pseudonymized_payload is not None:
            parts = [prompt]
            if system_prompt:
                parts.append(system_prompt)
            redacted_parts, token_map = gate.pseudonymize_parts(parts)
            effective_prompt = redacted_parts[0]
            if len(redacted_parts) > 1:
                effective_system = redacted_parts[1]

        try:
            governor = self._gpu_governor or get_gpu_governor()
            # Accept either a UnifiedGPUGovernor directly or a facade wrapping one.
            if hasattr(governor, "governor"):
                governor = governor.governor
            target_lower = target.strip().lower()
            backend_kind = (
                "ollama"
                if "ollama" in target_lower
                else "airllm"
                if "airllm" in target_lower
                else self.engine
            )
            async with governor.acquire(
                priority=gpu_priority or Priority.P1_INTERACTIVE,
                caller_id=f"gateway:{target}",
                backend_kind=backend_kind,
            ):
                raw = await self.llm.generate(
                    prompt=effective_prompt,
                    system_prompt=effective_system,
                    options=options,
                )
        except Exception as exc:
            # Zero silent cloud fallback: a local runtime failure must never be
            # silently rerouted to a remote provider.
            if self._remote_fallback is None:
                raise
            if (
                egress_mode in (EgressMode.APPROVED_REMOTE, EgressMode.EXPLICIT_OPT_IN)
                and opt_in
                and target not in ("local-airllm", "ollama", "local", "airllm")
            ):
                logger.warning("Local runtime failed; using explicitly approved remote fallback.")
                raw = await self._remote_fallback(
                    prompt=effective_prompt,
                    system_prompt=effective_system,
                    options=options,
                )
            else:
                logger.error("Local runtime failed; refusing silent cloud fallback.")
                raise PrivacyEgressBlockedError(
                    "Local runtime unavailable/failed; zero silent cloud fallback enforced."
                ) from exc

        if token_map and isinstance(raw, str):
            raw = gate.restore(raw, token_map)
        return raw
