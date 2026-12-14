"""
AZARK OS — Canonical Model Gateway Facade (Option A: AirLLM-Only).
Enforces local-first offline inference through the single serialized AirLLMProvider
with zero silent cloud or Ollama fallback.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from core.llm.providers.airllm_provider import AirLLMProfileProvider, AirLLMProvider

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
    ) -> None:
        self.engine = "airllm"
        self.profile = profile
        self._shared_provider = airllm_provider or AirLLMProvider()
        self.llm: AirLLMProfileProvider = self._shared_provider.for_profile(profile)
        logger.info("UniversalLLMProvider initialized in strict AirLLM-only mode (profile=%s)", profile)

    async def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        options: Optional[dict[str, Any]] = None,
    ) -> str:
        return await self.llm.generate(
            prompt=prompt,
            system_prompt=system_prompt,
            options=options,
        )
