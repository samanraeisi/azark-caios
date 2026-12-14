"""
Regression tests enforcing AZARK OS Option A (AirLLM-Only Single Serialized Worker):
- ModelRouter defaults strictly to a single shared AirLLMProvider (zero Ollama).
- D3 deep worker failures fail closed with zero silent fallback to fast/Ollama providers.
- AirLLMProvider enforces a bounded waiting queue (default max 5 waiting jobs).
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from core.llm.providers.airllm_provider import AirLLMProfileProvider, AirLLMProvider
from core.llm.providers.contracts import InferenceRequest
from core.llm.rahc_schemas import CognitiveComplexity, OperationalPath, ResourceState, TaskImpact
from core.llm.router import ModelRouter


def test_model_router_defaults_to_single_shared_airllm_worker():
    router = ModelRouter()
    assert isinstance(router.fast_provider, AirLLMProfileProvider)
    assert isinstance(router.deep_provider, AirLLMProfileProvider)
    assert router.fast_provider.parent is router.deep_provider.parent
    assert router.fast_provider.load_mode == "vram_4bit"
    assert router.deep_provider.load_mode == "airllm_layered"


@pytest.mark.asyncio
async def test_model_router_d3_failure_fails_closed_without_silent_fallback():
    fast_mock = AsyncMock()
    fast_mock.generate.return_value = "SHOULD_NEVER_BE_CALLED"

    deep_mock = AsyncMock()
    deep_mock.generate.side_effect = RuntimeError("AirLLM deep checkpoint missing")

    router = ModelRouter(fast_provider=fast_mock, deep_provider=deep_mock)
    res = await router.route_and_generate(
        prompt="Perform deep architecture audit",
        complexity=CognitiveComplexity.HIGH,
        task_impact=TaskImpact.HIGH,
        resource_state=ResourceState.AVAILABLE,
    )

    assert res.selected_route == OperationalPath.D3_DEEP_WORKER
    assert res.provider_used == "airllm_deep_worker"
    assert res.error is not None and "AirLLM deep checkpoint missing" in res.error
    fast_mock.generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_airllm_provider_enforces_bounded_waiting_queue():
    provider = AirLLMProvider(max_queue_size=2)

    # Simulate an active job holding the single GPU worker lock
    await provider._proc_lock.acquire()
    try:
        provider._waiting_jobs = 2
        res = await provider.generate_unified(InferenceRequest(prompt="overflow test", model="fast"))
        assert res.status == "error"
        assert "queue full" in (res.error or "").lower()
        assert res.metadata.get("queue_rejected") is True
    finally:
        provider._waiting_jobs = 0
        provider._proc_lock.release()
