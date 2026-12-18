"""Offline v2.0 Edge 4 GB model routing & priority GPU arbiter tests (Agent 3 scope).

Covers:
  * PriorityGPUArbiter: strict serialization (max_concurrency=1), priority-ordered
    serving (P1_INTERACTIVE ahead of P2_MISSION/P3_BACKGROUND), P3 deferral when
    P1/P2 is active or queued, and preemption telemetry.
  * Canonical edge 4 GB model profiles: Apache-2.0 azark-4b-artemis-textonly:latest
    as the default, zero qwen2.5-coder:3b default references in core/llm/.
  * build_ollama_edge_options: 4 GB VRAM-safe num_ctx cap and think-mode disable
    for structured_json.

100% offline: no Ollama, no network, no live services.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from core.llm.gpu_arbiter import (
    GPUAcquireTimeoutError,
    Priority,
    PriorityGPUArbiter,
    read_gpu_lock_holder,
)
from core.llm.providers.ollama import (
    DEFAULT_EDGE_4B_MODEL,
    build_ollama_edge_options,
    resolve_edge_4b_model,
    resolve_fast_model,
)


# --------------------------------------------------------------------------- PriorityGPUArbiter


@pytest.mark.asyncio
async def test_arbiter_max_concurrency_is_one():
    arbiter = PriorityGPUArbiter()
    assert arbiter.max_concurrency == 1
    assert arbiter.snapshot()["max_concurrency"] == 1


@pytest.mark.asyncio
async def test_arbiter_serializes_gpu_access():
    arbiter = PriorityGPUArbiter()
    order = []

    async def holder(caller_id: str, hold_s: float):
        async with arbiter.acquire(Priority.P1_INTERACTIVE, caller_id):
            order.append(f"{caller_id}-start")
            await asyncio.sleep(hold_s)
            order.append(f"{caller_id}-end")

    await asyncio.gather(holder("a", 0.1), holder("b", 0.1))
    # Strict serialization: each start must be followed by its own end before the other starts.
    assert order == ["a-start", "a-end", "b-start", "b-end"] or order == [
        "b-start",
        "b-end",
        "a-start",
        "a-end",
    ]


@pytest.mark.asyncio
async def test_arbiter_p1_preempts_p3_and_takes_gpu():
    """P1_INTERACTIVE takes precedence over P3_BACKGROUND via preemption."""
    arbiter = PriorityGPUArbiter()
    events = []

    async def p3_holder():
        try:
            async with arbiter.acquire(Priority.P3_BACKGROUND, "bg"):
                events.append("p3-granted")
                await asyncio.sleep(1.0)  # long hold; P1 should preempt
                events.append("p3-done")
        except asyncio.CancelledError:
            events.append("p3-yielded")
            raise

    async def p1_arrives():
        await asyncio.sleep(0.1)
        async with arbiter.acquire(Priority.P1_INTERACTIVE, "chat"):
            events.append("p1-granted")
            assert arbiter.active_priority == Priority.P1_INTERACTIVE
            await asyncio.sleep(0.1)

    await asyncio.gather(p3_holder(), p1_arrives(), return_exceptions=True)
    assert arbiter.total_preemptions_or_yields >= 1, arbiter.snapshot()
    assert "p3-yielded" in events, events  # P3 yielded to P1
    assert "p1-granted" in events, events
    assert "p3-done" not in events, events  # P3 did not complete its long hold


@pytest.mark.asyncio
async def test_arbiter_p2_preempts_p3():
    arbiter = PriorityGPUArbiter()
    events = []

    async def p3_holder():
        try:
            async with arbiter.acquire(Priority.P3_BACKGROUND, "bg"):
                events.append("p3-granted")
                await asyncio.sleep(1.0)
                events.append("p3-done")
        except asyncio.CancelledError:
            events.append("p3-yielded")
            raise

    async def p2_arrives():
        await asyncio.sleep(0.1)
        async with arbiter.acquire(Priority.P2_MISSION, "mission"):
            events.append("p2-granted")
            assert arbiter.active_priority == Priority.P2_MISSION

    await asyncio.gather(p3_holder(), p2_arrives(), return_exceptions=True)
    assert arbiter.total_preemptions_or_yields >= 1
    assert "p3-yielded" in events


@pytest.mark.asyncio
async def test_arbiter_p3_defers_when_p1_active():
    arbiter = PriorityGPUArbiter()
    events = []

    async def p1_holder():
        async with arbiter.acquire(Priority.P1_INTERACTIVE, "chat"):
            events.append("p1-active")
            await asyncio.sleep(0.5)  # hold longer than P3's timeout
            events.append("p1-done")

    async def p3_attempt():
        # P3 must NOT be granted while P1 is active -> reports busy (timeout).
        try:
            async with arbiter.acquire(Priority.P3_BACKGROUND, "bg", timeout_s=0.2):
                events.append("p3-granted")
        except GPUAcquireTimeoutError:
            events.append("p3-busy")

    await asyncio.gather(p1_holder(), p3_attempt())
    assert "p3-busy" in events, events
    assert "p3-granted" not in events, events


@pytest.mark.asyncio
async def test_arbiter_p3_defers_when_p1_queued_and_holding():
    arbiter = PriorityGPUArbiter()
    events = []

    async def p1_holder():
        async with arbiter.acquire(Priority.P1_INTERACTIVE, "chat"):
            events.append("p1-granted")
            await asyncio.sleep(0.5)

    async def p3_attempt():
        await asyncio.sleep(0.05)  # queue after P1
        try:
            async with arbiter.acquire(Priority.P3_BACKGROUND, "bg", timeout_s=0.2):
                events.append("p3-granted")
        except GPUAcquireTimeoutError:
            events.append("p3-busy")

    await asyncio.gather(p1_holder(), p3_attempt())
    assert "p3-busy" in events, events
    assert events.index("p1-granted") < len(events)  # P1 was served


@pytest.mark.asyncio
async def test_arbiter_preemption_telemetry_increments():
    arbiter = PriorityGPUArbiter()
    before = arbiter.total_preemptions_or_yields

    async def p3_holder():
        try:
            async with arbiter.acquire(Priority.P3_BACKGROUND, "bg"):
                await asyncio.sleep(1.0)
        except asyncio.CancelledError:
            raise

    async def p1_preempts():
        await asyncio.sleep(0.05)
        async with arbiter.acquire(Priority.P1_INTERACTIVE, "chat"):
            await asyncio.sleep(0.05)

    await asyncio.gather(p3_holder(), p1_preempts(), return_exceptions=True)
    assert arbiter.total_preemptions_or_yields > before, arbiter.snapshot()


@pytest.mark.asyncio
async def test_arbiter_telemetry_snapshot_shape():
    arbiter = PriorityGPUArbiter()
    snap = arbiter.snapshot()
    assert set(snap) == {
        "max_concurrency",
        "active_priority",
        "active_callers",
        "queue_depth_by_priority",
        "queue_depth",
        "total_preemptions_or_yields",
    }
    assert snap["active_priority"] is None
    assert snap["queue_depth"] == 0
    assert snap["total_preemptions_or_yields"] == 0
    assert set(snap["queue_depth_by_priority"]) == {1, 2, 3}


@pytest.mark.asyncio
async def test_arbiter_active_priority_reflects_current_holder():
    arbiter = PriorityGPUArbiter()
    assert arbiter.active_priority is None

    async def hold(prio: Priority, caller: str, hold_s: float):
        async with arbiter.acquire(prio, caller):
            assert arbiter.active_priority == prio
            await asyncio.sleep(hold_s)

    async def p2_holds():
        async with arbiter.acquire(Priority.P2_MISSION, "mission"):
            assert arbiter.active_priority == Priority.P2_MISSION
            await asyncio.sleep(0.1)

    await p2_holds()
    assert arbiter.active_priority is None


# --------------------------------------------------------------------------- Canonical model profiles


def test_edge_4b_default_is_apache2_artemis():
    assert DEFAULT_EDGE_4B_MODEL == "azark-4b-artemis-textonly:latest"
    assert resolve_edge_4b_model() == "azark-4b-artemis-textonly:latest"


def test_fast_model_default_is_qwen3_family():
    assert resolve_fast_model() in ("qwen3.5:2b", "qwen3:1.7b")


def test_zero_qwen2_5_coder_3b_default_in_core_llm():
    """No default reference to non-commercial qwen2.5-coder:3b in core/llm/."""
    llm_root = Path(__file__).resolve().parents[3] / "core" / "llm"
    for py_file in llm_root.rglob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        # qwen2.5-coder:3b must not appear as a default/model constant.
        assert "qwen2.5-coder:3b" not in text, f"{py_file} still references qwen2.5-coder:3b"


# --------------------------------------------------------------------------- build_ollama_edge_options


def test_build_edge_options_4gb_ctx_cap():
    opts = build_ollama_edge_options("azark-4b-artemis-textonly:latest")
    assert opts["num_ctx"] <= 32768
    assert opts["num_ctx"] >= 256
    assert opts["temperature"] == 0.3


def test_build_edge_options_structured_json_disables_think():
    opts = build_ollama_edge_options(
        "azark-4b-artemis-textonly:latest", structured_json=True, num_ctx=40000
    )
    # num_ctx capped to 4 GB safe max.
    assert opts["num_ctx"] <= 32768
    # Thinking preamble disabled so strict JSON schemas stay intact.
    assert opts["think"] is False
    assert "num_predict" in opts


def test_build_edge_options_full_gqa_tighter_cap():
    opts = build_ollama_edge_options("llama3:8b")
    assert opts["num_ctx"] <= 4096


def test_build_edge_options_respects_explicit_num_ctx_within_cap():
    opts = build_ollama_edge_options("azark-4b-artemis-textonly:latest", num_ctx=8192)
    assert opts["num_ctx"] == 8192


def test_build_edge_options_structured_json_on_small_model():
    opts = build_ollama_edge_options("qwen3.5:2b", structured_json=True)
    assert opts["think"] is False
    assert opts["num_ctx"] <= 32768


def test_resolve_functions_are_deterministic():
    assert resolve_edge_4b_model() == resolve_edge_4b_model()
    assert resolve_fast_model() == resolve_fast_model()


def test_env_example_documents_edge_defaults():
    env_file = Path(__file__).resolve().parents[2] / ".env.example"
    text = env_file.read_text(encoding="utf-8")
    assert "AZARK_EDGE_4B_MODEL=azark-4b-artemis-textonly:latest" in text
    assert "AZARK_FAST_MODEL=qwen3.5:2b" in text
    assert "qwen2.5-coder:3b" not in text
