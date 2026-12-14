"""
Offline regression tests for the Operator Zero-LLM Fast-Path (Agent 02).

Deterministic read-only inspection commands must resolve without any
LLM/Planner invocation, in steady-state <100ms. Mutating or ambiguous
instructions must return ``None`` from ``try_fast_path`` and fall through
to the Planner + PolicyGate pipeline (``RoadMapOperator.submit_task``
branch at core/operator/orchestrator.py:163).
"""

from __future__ import annotations

import time
from unittest.mock import AsyncMock

import pytest

from core.operator.fast_path import get_fast_path_summary, try_fast_path
from core.operator.models import OperatorTaskState
from core.operator.pydantic_planner import PydanticOperatorPlanner
from core.security.execution_context import TrustedExecutionRegistry
from core.security.policy_gate import PendingApprovalStore, PolicyGate
from core.tools.registry import ToolRegistry

CANONICAL_COMMANDS = {
    "list mcp servers": ("mcp_servers", "MCP servers"),
    "list skills": ("skills", "Loaded skills"),
    "show quick commands": ("quick_commands", "Quick Commands"),
    "system status": ("system_status", "Operator status"),
}

MUTATING_COMMANDS = [
    "create workflow",
    "delete file",
    "git commit",
    "run shell command",
    "list mcp servers and delete workflow",
    "update the workflow",
]

AMBIGUOUS_PROMPTS = [
    "fix the bug in the parser",
    "why is the build failing?",
    "summarize the repository and suggest improvements",
    "help me brainstorm what to build next",
    "what do you think about the architecture?",
]


@pytest.fixture(scope="module", autouse=True)
def _warm_fast_path_imports():
    """Absorb one-time lazy imports (operator catalog, skills registry,
    MCP config load) so <100ms assertions measure steady-state execution,
    not first-import cost."""
    for command in CANONICAL_COMMANDS:
        try_fast_path(command)
    get_fast_path_summary()
    yield


@pytest.fixture(autouse=True)
def no_llm_or_planner(monkeypatch):
    """Sentinel: any Planner/LLM invocation fails the test immediately."""
    planner_mock = AsyncMock(
        side_effect=AssertionError("Planner/LLM must not be invoked on Fast-Path")
    )
    monkeypatch.setattr(PydanticOperatorPlanner, "plan", planner_mock)
    yield planner_mock
    assert planner_mock.call_count == 0


# ---------------------------------------------------------------------------
# Direct try_fast_path behaviour
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("command", list(CANONICAL_COMMANDS))
def test_deterministic_readonly_commands_use_fast_path(command):
    expected_intent, expected_marker = CANONICAL_COMMANDS[command]
    started = time.perf_counter()
    result = try_fast_path(command)
    wall_ms = (time.perf_counter() - started) * 1000

    assert result is not None, command
    assert result.intent == expected_intent
    assert result.fast_path is True
    assert result.read_only is True
    assert result.output
    assert expected_marker in result.output
    assert result.latency_ms < 100
    assert wall_ms < 100


def test_fast_path_is_case_and_punctuation_tolerant():
    result = try_fast_path("List MCP Servers!")
    assert result is not None
    assert result.intent == "mcp_servers"
    assert result.fast_path is True and result.read_only is True


@pytest.mark.parametrize("command", MUTATING_COMMANDS)
def test_mutating_commands_fall_through_to_planner(command):
    assert try_fast_path(command) is None


@pytest.mark.parametrize("prompt", AMBIGUOUS_PROMPTS)
def test_ambiguous_prompts_fall_through_to_planner(prompt):
    assert try_fast_path(prompt) is None


def test_empty_and_non_string_instructions_fall_through():
    assert try_fast_path("") is None
    assert try_fast_path("   ") is None
    assert try_fast_path(None) is None  # type: ignore[arg-type]


def test_fast_path_summary_reports_no_llm_or_gpu():
    summary = get_fast_path_summary()
    assert summary["enabled"] is True
    assert summary["read_only"] is True
    assert summary["llm_invoked"] is False
    assert summary["gpu_invoked"] is False
    assert set(summary["intents"]) == {
        "mcp_servers",
        "skills",
        "quick_commands",
        "system_status",
    }


# ---------------------------------------------------------------------------
# Orchestrator integration: fast-path short-circuits before the pipeline,
# everything else falls through to Planner + PolicyGate execution.
# ---------------------------------------------------------------------------


@pytest.fixture()
def operator(tmp_path):
    registry = TrustedExecutionRegistry(storage_path=str(tmp_path / "fp.sqlite3"))
    store = PendingApprovalStore(storage_path=str(tmp_path / "fp.sqlite3"))
    gate = PolicyGate(registry=registry, store=store)

    async def _exploding_diagnosis_provider(instruction, observation, understanding):
        raise AssertionError("Diagnosis/LLM provider must not run on Fast-Path")

    from core.operator import OperatorTaskJournal, RoadMapOperator

    mock_rag = AsyncMock()
    op = RoadMapOperator(
        tool_registry=ToolRegistry(),
        policy_gate=gate,
        journal=OperatorTaskJournal(),
        rag_pipeline=mock_rag,
        diagnosis_provider=_exploding_diagnosis_provider,
    )
    yield op
    store.close()
    registry.close()


@pytest.mark.asyncio
async def test_orchestrator_fast_path_bypasses_planner_pipeline(operator, no_llm_or_planner):
    # If Fast-Path regresses, the MVP pipeline would run and hit the
    # exploding diagnosis provider / planner sentinel above.
    execute_mock = AsyncMock(side_effect=AssertionError("MVP pipeline must not run"))
    operator._execute_mvp_pipeline = execute_mock  # type: ignore[method-assign]

    for command, (expected_intent, _) in CANONICAL_COMMANDS.items():
        started = time.perf_counter()
        record = await operator.submit_task(instruction=command)
        wall_ms = (time.perf_counter() - started) * 1000

        assert record.engine == "operator_fast_path", command
        assert record.state == OperatorTaskState.COMPLETED
        assert record.final_response
        assert record.step_execution_output is not None
        assert record.step_execution_output["fast_path"] is True
        assert record.step_execution_output["read_only"] is True
        assert record.step_execution_output["intent"] == expected_intent
        assert record.step_execution_output["latency_ms"] < 100
        assert wall_ms < 100
    assert execute_mock.await_count == 0
    assert no_llm_or_planner.call_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("command", MUTATING_COMMANDS + AMBIGUOUS_PROMPTS[:2])
async def test_orchestrator_falls_through_for_mutating_and_ambiguous(operator, command):
    async def _fake_execute(record):
        return record

    execute_mock = AsyncMock(side_effect=_fake_execute)
    operator._execute_mvp_pipeline = execute_mock  # type: ignore[method-assign]

    record = await operator.submit_task(instruction=command)
    assert execute_mock.await_count == 1, command
    assert record.engine != "operator_fast_path"
    assert not (record.step_execution_output or {}).get("fast_path")
