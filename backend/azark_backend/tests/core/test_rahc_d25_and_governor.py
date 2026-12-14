"""Unit tests for Part 1: RAHC D2.5 (9B Local Deep) cascade & zram/VRAM-aware ResourceGovernor."""

import pytest

from core.llm.rahc_schemas import (
    ActionRisk,
    CognitiveComplexity,
    HardwareSnapshot,
    OperationalPath,
    ResourceState,
    TaskImpact,
)
from core.llm.router import ModelRouter
from core.resource_manager.governor import ResourceGovernor


class _StubProvider:
    def __init__(self, label: str):
        self.label = label
        self.calls = []

    async def generate(self, prompt: str, system_prompt: str = "", options=None) -> str:
        self.calls.append({"prompt": prompt, "options": dict(options or {})})
        return f"[{self.label}] {prompt[:40]}"


def test_governor_ignores_healthy_zram_and_counts_evictable_ollama_vram(monkeypatch):
    gov = ResourceGovernor(min_free_vram_for_deep_mib=2200)
    snap = HardwareSnapshot(
        vram_used_mib=2400,
        vram_free_mib=1300,
        ram_available_mib=8200,
        swap_used_mib=2500,
        gpu_lease_locked=False,
        ollama_evictable_vram_mib=2100,
        zram_swap_used_mib=2500,
        disk_swap_used_mib=0,
    )
    monkeypatch.setattr(gov, "get_hardware_snapshot", lambda: snap)
    assert gov.evaluate_resource_state() == ResourceState.AVAILABLE


def test_governor_flags_constrained_on_disk_swap_pressure(monkeypatch):
    gov = ResourceGovernor(min_free_vram_for_deep_mib=2200)
    snap = HardwareSnapshot(
        vram_used_mib=200,
        vram_free_mib=3500,
        ram_available_mib=6000,
        swap_used_mib=2048,
        gpu_lease_locked=False,
        ollama_evictable_vram_mib=0,
        zram_swap_used_mib=512,
        disk_swap_used_mib=1536,
    )
    monkeypatch.setattr(gov, "get_hardware_snapshot", lambda: snap)
    assert gov.evaluate_resource_state() == ResourceState.CONSTRAINED


def test_rahc_d25_routes_mid_ev_and_constrained_high_to_local_9b():
    fast = _StubProvider("fast")
    local9b = _StubProvider("local9b")
    deep27b = _StubProvider("deep27b")
    router = ModelRouter(
        fast_provider=fast,
        local_deep_provider=local9b,
        deep_provider=deep27b,
    )

    # MEDIUM / HIGH / AVAILABLE -> EV = 0.505 -> D2.5 (9B)
    r_med_high = router.evaluate_task(
        CognitiveComplexity.MEDIUM, TaskImpact.HIGH, ActionRisk.LOW, ResourceState.AVAILABLE
    )
    assert r_med_high.selected_route == OperationalPath.D2_5_LOCAL_DEEP

    # HIGH / MEDIUM / AVAILABLE -> EV = 0.83 -> D2.5 (9B) instead of jumping to 27B
    r_high_med = router.evaluate_task(
        CognitiveComplexity.HIGH, TaskImpact.MEDIUM, ActionRisk.LOW, ResourceState.AVAILABLE
    )
    assert r_high_med.selected_route == OperationalPath.D2_5_LOCAL_DEEP

    # HIGH / HIGH / CONSTRAINED -> EV = 1.55 -> graceful D2.5 (9B) instead of dropping to D2
    r_constrained = router.evaluate_task(
        CognitiveComplexity.HIGH, TaskImpact.HIGH, ActionRisk.LOW, ResourceState.CONSTRAINED
    )
    assert r_constrained.selected_route == OperationalPath.D2_5_LOCAL_DEEP

    # HIGH / HIGH / AVAILABLE -> EV = 1.73 >= 1.50 -> escalates to D3 (27B)
    r_d3 = router.evaluate_task(
        CognitiveComplexity.HIGH, TaskImpact.HIGH, ActionRisk.LOW, ResourceState.AVAILABLE
    )
    assert r_d3.selected_route == OperationalPath.D3_DEEP_WORKER

    # UNAVAILABLE still degrades safely to D2
    r_unavail = router.evaluate_task(
        CognitiveComplexity.HIGH, TaskImpact.HIGH, ActionRisk.LOW, ResourceState.UNAVAILABLE
    )
    assert r_unavail.selected_route == OperationalPath.D2_FAST_MULTI


@pytest.mark.asyncio
async def test_rahc_route_and_generate_executes_d25_operator_tag():
    fast = _StubProvider("fast")
    local9b = _StubProvider("local9b")
    deep27b = _StubProvider("deep27b")
    router = ModelRouter(
        fast_provider=fast,
        local_deep_provider=local9b,
        deep_provider=deep27b,
    )

    res = await router.route_and_generate(
        prompt="[ROUTE:D2.5] Analyze memory architecture split-brain",
        resource_state=ResourceState.AVAILABLE,
    )
    assert res.selected_route == OperationalPath.D2_5_LOCAL_DEEP
    assert res.provider_used == "ollama_local_deep_9b"
    assert res.telemetry.get("specialist_model_tier") == "local_deep_9b"
    assert len(local9b.calls) == 1
    assert "qwen3.5-9b" in local9b.calls[0]["options"]["model"]
