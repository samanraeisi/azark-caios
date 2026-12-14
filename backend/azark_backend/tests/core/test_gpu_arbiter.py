"""Unit tests for Cross-Process GPUResourceArbiter serialization and timeout bounds."""

import asyncio
from pathlib import Path
import pytest

from core.llm.gpu_arbiter import GPULockTimeoutError, GPUResourceArbiter, read_gpu_lock_holder


def test_gpu_arbiter_serializes_and_times_out(tmp_path: Path):
    lock_file = tmp_path / "gpu.lock"
    arbiter = GPUResourceArbiter(lock_path=lock_file)

    with arbiter.acquire(owner="task_a", engine="ollama", timeout_s=2.0, evict_other=False) as lease:
        holder = read_gpu_lock_holder(lock_file)
        assert holder["locked"] is True
        assert holder["owner"] == "task_a"
        assert holder["engine"] == "ollama"

        # Second requester must NOT collide; must time out cleanly while held
        with pytest.raises(GPULockTimeoutError) as exc_info:
            arbiter.acquire(owner="task_b", engine="airllm", timeout_s=0.35, poll_s=0.05, evict_other=False)
        assert "task_a" in str(exc_info.value)

    # Once released, next requester succeeds immediately
    with arbiter.acquire(owner="task_b", engine="airllm", timeout_s=1.0, evict_other=False):
        holder = read_gpu_lock_holder(lock_file)
        assert holder["owner"] == "task_b"
        assert holder["engine"] == "airllm"


@pytest.mark.asyncio
async def test_gpu_arbiter_async_queue_waits_for_release(tmp_path: Path):
    lock_file = tmp_path / "gpu_async.lock"
    arbiter = GPUResourceArbiter(lock_path=lock_file)
    events = []

    async def worker_1():
        async with await arbiter.async_acquire("w1", "ollama", timeout_s=2.0, evict_other=False):
            events.append("w1_start")
            await asyncio.sleep(0.25)
            events.append("w1_end")

    async def worker_2():
        await asyncio.sleep(0.05)
        async with await arbiter.async_acquire("w2", "ollama", timeout_s=2.0, poll_s=0.05, evict_other=False):
            events.append("w2_start")
            events.append("w2_end")

    await asyncio.gather(worker_1(), worker_2())
    assert events == ["w1_start", "w1_end", "w2_start", "w2_end"]
