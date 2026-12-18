from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from core.llm.gateway import UniversalLLMProvider
from core.llm.gpu_arbiter import (
    GPUResourceArbiter,
    Priority,
    UnifiedGPUGovernor,
    reset_gpu_governor,
)
from core.llm.providers.ollama import OllamaProvider
from core.security.privacy_gate import (
    EgressMode,
    PrivacyEgressBlockedError,
    PrivacyGate,
)
from core.security.provider_trust import ProviderTrustRegistry


@pytest.fixture(autouse=True)
def isolate_gpu_governor_singleton():
    reset_gpu_governor()
    yield
    reset_gpu_governor()


@pytest.mark.asyncio
async def test_priority_serialization_and_p3_yields_to_p1_and_p2(tmp_path: Path):
    governor = UnifiedGPUGovernor(lock_path=tmp_path / "priority.lock")
    events: list[str] = []
    p3_started = asyncio.Event()

    async def background():
        try:
            async with governor.acquire(
                Priority.P3_BACKGROUND,
                "background",
                "training",
            ):
                events.append("p3-start")
                p3_started.set()
                await asyncio.Event().wait()
        except asyncio.CancelledError:
            events.append("p3-yield")
            raise

    async def caller(priority: Priority, name: str):
        async with governor.acquire(priority, name, "general"):
            events.append(f"{name}-start")
            await asyncio.sleep(0.01)
            events.append(f"{name}-end")

    p3 = asyncio.create_task(background())
    await p3_started.wait()
    p2 = asyncio.create_task(caller(Priority.P2_MISSION, "mission"))
    p1 = asyncio.create_task(caller(Priority.P1_INTERACTIVE, "gateway"))
    results = await asyncio.gather(p3, p2, p1, return_exceptions=True)

    assert isinstance(results[0], asyncio.CancelledError)
    assert events == [
        "p3-start",
        "p3-yield",
        "gateway-start",
        "gateway-end",
        "mission-start",
        "mission-end",
    ]
    snapshot = governor.snapshot()
    assert snapshot["total_preemptions_or_yields"] == 1
    assert snapshot["active_lease"] is None
    assert snapshot["queue_depth"] == 0


@pytest.mark.asyncio
async def test_gateway_mission_and_background_paths_share_one_priority_slot(
    tmp_path: Path,
    monkeypatch,
):
    from core.operator import mission_runner

    governor = UnifiedGPUGovernor(lock_path=tmp_path / "canonical-paths.lock")
    events: list[str] = []
    active_leases = []
    p3_started = asyncio.Event()
    gateway_started = asyncio.Event()
    release_gateway = asyncio.Event()

    async def initial_background():
        try:
            async with governor.acquire(
                Priority.P3_BACKGROUND,
                "training-initial",
                "training",
            ):
                events.append("p3-initial-start")
                p3_started.set()
                await asyncio.Event().wait()
        except asyncio.CancelledError:
            events.append("p3-initial-yield")
            raise

    async def queued_background():
        async with governor.acquire(
            Priority.P3_BACKGROUND,
            "training-queued",
            "training",
        ):
            active_leases.append(governor.snapshot()["active_lease"])
            events.append("p3-queued-start")
            events.append("p3-queued-end")

    class MockResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "eval_count": 1,
                "eval_duration": 1_000_000_000,
                "message": {"content": "mission-result"},
            }

    class MockClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def post(self, *args, **kwargs):
            active_leases.append(governor.snapshot()["active_lease"])
            events.append("mission-start")
            events.append("mission-end")
            return MockResponse()

    monkeypatch.setattr(mission_runner, "get_gpu_governor", lambda: governor)
    monkeypatch.setattr(mission_runner.httpx, "Client", MockClient)

    class GatewayProfile:
        async def generate(self, prompt, system_prompt="", options=None):
            active_leases.append(governor.snapshot()["active_lease"])
            events.append("gateway-start")
            gateway_started.set()
            await release_gateway.wait()
            events.append("gateway-end")
            return "gateway-result"

    class GatewayProvider:
        def for_profile(self, _profile):
            return GatewayProfile()

    async def wait_for_queue(priority: Priority):
        for _ in range(600):
            if governor.snapshot()["queue_depth_by_priority"][priority.value] > 0:
                return
            await asyncio.sleep(0.005)
        raise AssertionError(f"GPU caller did not queue at {priority.name}.")

    gateway = UniversalLLMProvider(
        airllm_provider=GatewayProvider(),
        privacy_gate=PrivacyGate(registry=ProviderTrustRegistry()),
        target_provider="local-airllm",
        gpu_governor=governor,
    )

    p3_initial = asyncio.create_task(initial_background())
    await asyncio.wait_for(p3_started.wait(), timeout=3)
    gateway_task = asyncio.create_task(gateway.generate("gateway prompt"))
    await asyncio.wait_for(gateway_started.wait(), timeout=3)

    mission_task = asyncio.create_task(
        asyncio.to_thread(
            mission_runner.AutonomousMissionRunner._call_ollama,
            "qwen3:1.7b",
            "mission prompt",
        )
    )
    await wait_for_queue(Priority.P2_MISSION)

    background_task = asyncio.create_task(queued_background())
    await wait_for_queue(Priority.P3_BACKGROUND)
    release_gateway.set()

    result = await gateway_task
    mission_result = await mission_task
    await background_task
    await asyncio.gather(p3_initial, return_exceptions=True)

    assert result == "gateway-result"
    assert mission_result == ("mission-result", 1.0)
    assert events == [
        "p3-initial-start",
        "p3-initial-yield",
        "gateway-start",
        "gateway-end",
        "mission-start",
        "mission-end",
        "p3-queued-start",
        "p3-queued-end",
    ]
    assert [entry["priority"] for entry in active_leases] == [
        Priority.P1_INTERACTIVE.value,
        Priority.P2_MISSION.value,
        Priority.P3_BACKGROUND.value,
    ]
    assert governor.snapshot()["total_preemptions_or_yields"] == 1


@pytest.mark.asyncio
async def test_gateway_to_ollama_reuses_one_reentrant_lease(tmp_path: Path, monkeypatch):
    handoffs: list[tuple[str, str]] = []
    governor = UnifiedGPUGovernor(
        lock_path=tmp_path / "reentrant.lock",
        handoff_handler=lambda old, new: handoffs.append((old, new)),
    )
    monkeypatch.setattr(
        "core.llm.providers.ollama.resolve_available_fast_model",
        lambda _host, preferred: _async_value(preferred),
    )
    ollama_module = __import__("core.llm.providers.ollama", fromlist=["OllamaProvider"])

    snapshots = []

    class MockResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"response": "ollama-result", "eval_count": 1}

    class MockAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, _url, json=None):
            snapshots.append(governor.snapshot()["active_lease"])
            return MockResponse()

    monkeypatch.setattr(ollama_module.httpx, "AsyncClient", MockAsyncClient)
    ollama = OllamaProvider(model="azark-4b-artemis-textonly:latest")

    class Profile:
        async def generate(self, prompt, system_prompt="", options=None):
            before = governor.snapshot()["active_lease"]
            snapshots.append(before)
            legacy_lock = await GPUResourceArbiter(
                lock_path=governor.lock_path
            ).async_acquire(
                owner="nested_airllm",
                engine="airllm",
            )
            legacy_lock.release()
            return await ollama.generate(prompt, system_prompt=system_prompt)

    class ProfileProvider:
        def for_profile(self, _profile):
            return Profile()

    gateway = UniversalLLMProvider(
        airllm_provider=ProfileProvider(),
        privacy_gate=PrivacyGate(registry=ProviderTrustRegistry()),
        target_provider="local-airllm",
        gpu_governor=governor,
    )

    assert await gateway.generate("offline test") == "ollama-result"
    assert len({item["lease_id"] for item in snapshots}) == 1
    assert snapshots[-1]["backend_kind"] == "ollama"
    assert handoffs == [("airllm", "ollama")]
    assert governor.snapshot()["handoffs"] == 1
    assert governor.snapshot()["active_lease"] is None


async def _async_value(value):
    return value


@pytest.mark.asyncio
async def test_privacy_gate_blocks_before_gateway_acquires_gpu(tmp_path: Path):
    class CountingGovernor:
        calls = 0

        @asynccontextmanager
        async def acquire(self, *args, **kwargs):
            self.calls += 1
            yield None

    provider = SimpleNamespace(llm=SimpleNamespace(received=[]))

    class EchoProfile:
        async def generate(self, prompt, system_prompt="", options=None):
            provider.llm.received.append(prompt)
            return prompt

    class EchoProvider:
        def for_profile(self, _profile):
            return EchoProfile()

    governor = CountingGovernor()
    gateway = UniversalLLMProvider(
        airllm_provider=EchoProvider(),
        privacy_gate=PrivacyGate(registry=ProviderTrustRegistry()),
        target_provider="unlisted-cloud",
        mode=EgressMode.APPROVED_REMOTE,
        explicit_opt_in=True,
        gpu_governor=governor,
    )

    with pytest.raises(PrivacyEgressBlockedError):
        await gateway.generate("-----BEGIN PRIVATE KEY-----")
    assert governor.calls == 0
    assert provider.llm.received == []


def test_cross_process_lock_and_stale_lease_recovery(tmp_path: Path):
    lock_path = tmp_path / "process.lock"
    governor = UnifiedGPUGovernor(lock_path=lock_path, poll_s=0.01)
    child_script = """
import sys
from core.llm.gpu_arbiter import GPULockTimeoutError, Priority, UnifiedGPUGovernor
governor = UnifiedGPUGovernor(lock_path=sys.argv[1], poll_s=0.01)
try:
    with governor.sync_acquire(Priority.P1_INTERACTIVE, "child-process", "general", timeout_s=float(sys.argv[2])):
        print("acquired")
except GPULockTimeoutError:
    print("timeout")
"""

    with governor.sync_acquire(Priority.P1_INTERACTIVE, "parent", "ollama"):
        blocked_child = subprocess.run(
            [sys.executable, "-c", child_script, str(lock_path), "0.2"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert blocked_child.stdout.strip() == "timeout"

    acquired_child = subprocess.run(
        [sys.executable, "-c", child_script, str(lock_path), "2.0"],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert acquired_child.stdout.strip() == "acquired"

    lock_path.write_text(
        json.dumps(
            {
                "locked": True,
                "pid": -1,
                "acquired_at": datetime.now(UTC).isoformat(),
                "expires_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
                "backend_kind": "general",
            }
        ),
        encoding="utf-8",
    )
    with governor.sync_acquire(Priority.P2_MISSION, "stale-dead-pid", "general"):
        assert governor.snapshot()["stale_leases_recovered"] == 1

    lock_path.write_text(
        json.dumps(
            {
                "locked": True,
                "pid": os.getpid(),
                "acquired_at": datetime.now(UTC).isoformat(),
                "expires_at": (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
                "backend_kind": "general",
            }
        ),
        encoding="utf-8",
    )
    with governor.sync_acquire(Priority.P2_MISSION, "stale-expired", "general"):
        assert governor.snapshot()["stale_leases_recovered"] == 2


def test_ollama_airllm_handoff_stays_under_one_lease(tmp_path: Path):
    transitions: list[tuple[str, str]] = []
    governor = UnifiedGPUGovernor(
        lock_path=tmp_path / "handoff.lock",
        handoff_handler=lambda old, new: transitions.append((old, new)),
    )

    with governor.sync_acquire(
        Priority.P2_MISSION,
        "handoff-test",
        "ollama",
    ) as lease:
        first_id = lease.lease_id
        lease.handoff_sync("airllm")
        snapshot = governor.snapshot()
        assert snapshot["active_lease"]["lease_id"] == first_id
        assert snapshot["active_lease"]["backend_kind"] == "airllm"
        assert transitions == [("ollama", "airllm")]
        assert snapshot["handoffs"] == 1


def test_mission_runner_uses_unified_p2_lease(tmp_path: Path, monkeypatch):
    from core.operator import mission_runner

    governor = UnifiedGPUGovernor(lock_path=tmp_path / "mission.lock")
    observed = []

    class MockResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "eval_count": 2,
                "eval_duration": 1_000_000_000,
                "message": {"content": "mission-result"},
            }

    class MockClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def post(self, *args, **kwargs):
            observed.append(governor.snapshot()["active_lease"])
            return MockResponse()

    monkeypatch.setattr(mission_runner, "get_gpu_governor", lambda: governor)
    monkeypatch.setattr(mission_runner.httpx, "Client", MockClient)

    result = mission_runner.AutonomousMissionRunner._call_ollama("qwen3:1.7b", "prompt")

    assert result == ("mission-result", 2.0)
    assert observed[0]["priority"] == Priority.P2_MISSION.value
    assert observed[0]["caller_id"] == "mission_runner_ollama"
    assert observed[0]["backend_kind"] == "ollama"
    assert governor.snapshot()["active_lease"] is None
