from __future__ import annotations

from pathlib import Path
import pytest

from core.agents.developer import AgentTaskContext
from core.brain.brain import AzarkBrain
from nexus.main import run_nexus


def test_part2_files_contain_zero_dummy_or_mock_classes():
    targets = [
        Path("core/agents/developer.py"),
        Path("core/brain/brain.py"),
        Path("nexus/interfaces/api/views.py"),
        Path("nexus/main.py"),
    ]
    forbidden = ("class DummyContext", "class MockEventBus", "class MockIntentEngine", "class MockContextEngine", "Mocked streaming")
    for path in targets:
        content = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in content, f"Found forbidden token '{token}' in {path}"


def test_agent_task_context_holds_structured_fields():
    ctx = AgentTaskContext(trace_id="t-1", prompt="inspect mcp", raw_input={"instruction": "inspect mcp"})
    assert ctx.trace_id == "t-1"
    assert ctx.prompt == "inspect mcp"
    assert ctx.world_state is None
    assert ctx.episodic_history is None


@pytest.mark.asyncio
async def test_azark_brain_streams_real_async_chunks_from_gateway():
    brain = AzarkBrain.__new__(AzarkBrain)

    class _StreamingGateway:
        async def stream(self, instruction: str, context_data: dict):
            yield f"chunk1:{instruction}"
            yield f"chunk2:{context_data['session_id']}"

    brain.nexus = _StreamingGateway()
    chunks = [c async for c in brain.stream_user_instruction("status", session_id="s-42")]
    assert chunks == ["chunk1:status", "chunk2:s-42"]


@pytest.mark.asyncio
async def test_run_nexus_requires_explicit_instruction(monkeypatch):
    monkeypatch.setattr("sys.argv", ["nexus.main"])
    monkeypatch.delenv("AZARK_CLI_INSTRUCTION", raising=False)
    with pytest.raises(ValueError, match="No instruction provided"):
        await run_nexus()
