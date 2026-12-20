"""P2 audit regression tests for the unified GPU resource governor contract.

Covers:
  * Single-device serialization across GPUResourceArbiter and PriorityGPUArbiter
    sharing the exact same UnifiedGPUGovernor lease authority.
  * Strict priority ordering (P1 and P2 ahead of queued P3) with yield and
    preemption signaling and deterministic status_snapshot() telemetry.
  * Stale lockfile lease recovery when the recorded owner PID is dead/invalid.
  * Model gateway (UniversalLLMProvider) and AutonomousMissionRunner acquiring
    typed GPULease handles at P1_INTERACTIVE and P2_MISSION respectively.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.llm.gateway import UniversalLLMProvider
from core.llm.gpu_arbiter import (
    GPULease,
    GPULockTimeoutError,
    GPUResourceArbiter,
    Priority,
    PriorityGPUArbiter,
    UnifiedGPUGovernor,
    get_gpu_governor,
    reset_gpu_governor,
)
from core.security.privacy_gate import PrivacyGate
from core.security.provider_trust import ProviderTrustRegistry


@pytest.fixture(autouse=True)
def _isolate_governor():
    reset_gpu_governor()
    yield
    reset_gpu_governor()


def test_legacy_and_priority_arbiters_share_single_governor_authority(tmp_path: Path) -> None:
    lock_path = tmp_path / "shared_gpu.lock"
    legacy = GPUResourceArbiter(lock_path=lock_path)
    priority = PriorityGPUArbiter(lock_path=lock_path)
    canonical = get_gpu_governor(lock_path=lock_path)

    assert legacy.governor is priority.governor
    assert priority.governor is canonical

    with legacy.acquire(owner="legacy_holder", engine="ollama", timeout_s=2.0, evict_other=False) as lease:
        assert isinstance(lease, GPULease)
        snap_legacy = legacy.status_snapshot()
        snap_priority = priority.status_snapshot()
        snap_gov = canonical.status_snapshot()
        assert snap_legacy == snap_priority == snap_gov
        assert snap_gov["active_holder"] == "legacy_holder"
        assert snap_gov["active_priority"] == Priority.P2_MISSION.value
        assert set(snap_gov["queue_depth_by_priority"]) == {
            Priority.P1_INTERACTIVE.value,
            Priority.P2_MISSION.value,
            Priority.P3_BACKGROUND.value,
        }

        with pytest.raises(GPULockTimeoutError, match="legacy_holder"):
            legacy.acquire(
                owner="second_legacy",
                engine="airllm",
                timeout_s=0.15,
                poll_s=0.02,
                evict_other=False,
            )

    after = canonical.status_snapshot()
    assert after["active_holder"] is None
    assert after["active_priority"] is None


@pytest.mark.asyncio
async def test_priority_ordering_and_p3_preemption_across_facades(tmp_path: Path) -> None:
    lock_path = tmp_path / "priority_shared.lock"
    priority_arbiter = PriorityGPUArbiter(lock_path=lock_path)
    legacy_arbiter = GPUResourceArbiter(lock_path=lock_path)
    events: list[str] = []
    p3_started = asyncio.Event()
    p3_yield_flag = []

    async def p3_background() -> None:
        try:
            async with priority_arbiter.acquire(
                Priority.P3_BACKGROUND,
                caller_id="bg-distill",
                timeout_s=5.0,
            ) as lease:
                assert isinstance(lease, GPULease)
                assert lease.priority == Priority.P3_BACKGROUND
                events.append("p3-start")
                p3_started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    p3_yield_flag.append(lease.yield_requested.is_set())
        except asyncio.CancelledError:
            events.append("p3-yield")
            raise

    async def p2_mission() -> None:
        async with await legacy_arbiter.async_acquire(
            owner="mission-worker",
            engine="ollama",
            timeout_s=5.0,
            poll_s=0.01,
            evict_other=False,
        ) as lease:
            assert isinstance(lease, GPULease)
            assert lease.priority == Priority.P2_MISSION
            events.append("p2-start")
            await asyncio.sleep(0.01)
            events.append("p2-end")

    async def p1_interactive() -> None:
        async with priority_arbiter.acquire(
            Priority.P1_INTERACTIVE,
            caller_id="interactive-chat",
            timeout_s=5.0,
        ) as lease:
            assert isinstance(lease, GPULease)
            assert lease.priority == Priority.P1_INTERACTIVE
            events.append("p1-start")
            await asyncio.sleep(0.01)
            events.append("p1-end")

    async def p3_queued() -> None:
        async with priority_arbiter.acquire(
            Priority.P3_BACKGROUND,
            caller_id="bg-eval",
            timeout_s=5.0,
        ):
            events.append("p3-queued-start")
            events.append("p3-queued-end")

    bg_task = asyncio.create_task(p3_background())
    await asyncio.wait_for(p3_started.wait(), timeout=2.0)

    p3_next = asyncio.create_task(p3_queued())
    await asyncio.sleep(0.01)
    p2_task = asyncio.create_task(p2_mission())
    p1_task = asyncio.create_task(p1_interactive())
    results = await asyncio.gather(bg_task, p3_next, p2_task, p1_task, return_exceptions=True)

    assert isinstance(results[0], asyncio.CancelledError)
    assert p3_yield_flag == [True]
    assert events[0:2] == ["p3-start", "p3-yield"]
    assert events.index("p1-start") < events.index("p2-start")
    assert events.index("p2-end") < events.index("p3-queued-start")

    snap = priority_arbiter.status_snapshot()
    assert snap["preemptions"] >= 1
    assert snap["active_holder"] is None
    assert sum(snap["queue_depth_by_priority"].values()) == 0


def test_stale_lease_recovery_with_dead_pid(tmp_path: Path) -> None:
    lock_path = tmp_path / "stale.lock"
    governor = UnifiedGPUGovernor(lock_path=lock_path, poll_s=0.01)
    # Write lockfile metadata referencing a non-existent PID while unlocked.
    lock_path.write_text(
        json.dumps(
            {
                "locked": True,
                "pid": 999999,
                "owner": "crashed-worker",
                "caller_id": "crashed-worker",
                "backend_kind": "general",
                "engine": "general",
                "acquired_at": datetime.now(UTC).isoformat(),
                "expires_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
            }
        ),
        encoding="utf-8",
    )

    with governor.sync_acquire(
        priority=Priority.P2_MISSION,
        caller_id="recovery-caller",
        backend_kind="general",
        evict_other=False,
    ) as lease:
        assert isinstance(lease, GPULease)
        assert lease.is_valid is True
        snap = governor.status_snapshot()
        assert snap["stale_leases_recovered"] == 1
        assert snap["active_holder"] == "recovery-caller"
        assert snap["active_priority"] == Priority.P2_MISSION.value

    assert governor.status_snapshot()["active_holder"] is None


@pytest.mark.asyncio
async def test_gateway_and_mission_runner_acquire_expected_priority_leases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from core.operator import mission_runner

    governor = UnifiedGPUGovernor(lock_path=tmp_path / "gateway_mission.lock")
    observed_gateway: list[dict] = []
    observed_mission: list[dict] = []

    class _FakeProfile:
        async def generate(self, prompt, system_prompt="", options=None):
            observed_gateway.append(governor.status_snapshot())
            return "chat-ok"

    class _FakeAirLLMProvider:
        def for_profile(self, _profile):
            return _FakeProfile()

    # Pass a PriorityGPUArbiter facade to confirm gateway resolves its shared governor.
    facade = PriorityGPUArbiter(lock_path=governor.lock_path)
    assert facade.governor is get_gpu_governor(governor.lock_path)
    gateway = UniversalLLMProvider(
        airllm_provider=_FakeAirLLMProvider(),
        privacy_gate=PrivacyGate(registry=ProviderTrustRegistry()),
        target_provider="local-airllm",
        gpu_governor=governor,
    )
    assert await gateway.generate("hello") == "chat-ok"
    assert len(observed_gateway) == 1
    assert observed_gateway[0]["active_priority"] == Priority.P1_INTERACTIVE.value
    assert observed_gateway[0]["active_holder"] == "gateway:local-airllm"

    # Verify gateway unwraps a PriorityGPUArbiter facade directly.
    facade = PriorityGPUArbiter(lock_path=governor.lock_path)
    facade_observed: list[dict] = []

    class _FacadeProfile:
        async def generate(self, prompt, system_prompt="", options=None):
            facade_observed.append(facade.status_snapshot())
            return "facade-ok"

    class _FacadeProvider:
        def for_profile(self, _profile):
            return _FacadeProfile()

    facade_gateway = UniversalLLMProvider(
        airllm_provider=_FacadeProvider(),
        privacy_gate=PrivacyGate(registry=ProviderTrustRegistry()),
        target_provider="local-airllm",
        gpu_governor=facade,
    )
    assert await facade_gateway.generate("hello-facade") == "facade-ok"
    assert len(facade_observed) == 1
    assert facade_observed[0]["active_priority"] == Priority.P1_INTERACTIVE.value
    assert facade_observed[0]["active_holder"] == "gateway:local-airllm"

    class _FakeResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "eval_count": 3,
                "eval_duration": 1_000_000_000,
                "message": {"content": "mission-ok"},
            }

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def post(self, *args, **kwargs):
            observed_mission.append(governor.status_snapshot())
            return _FakeResponse()

    monkeypatch.setattr(mission_runner, "get_gpu_governor", lambda: governor)
    monkeypatch.setattr(mission_runner.httpx, "Client", _FakeClient)

    text, tps = mission_runner.AutonomousMissionRunner._call_ollama(
        "azark-4b-artemis-textonly:latest",
        "fix bug",
    )
    assert text == "mission-ok"
    assert tps == 3.0
    assert len(observed_mission) == 1
    assert observed_mission[0]["active_priority"] == Priority.P2_MISSION.value
    assert observed_mission[0]["active_holder"] == "mission_runner_ollama"
    assert governor.status_snapshot()["active_holder"] is None
