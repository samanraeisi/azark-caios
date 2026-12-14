import time
from types import SimpleNamespace
import pytest

from core.memory.graph import Neo4jGraphMemory
from core.memory.graph_sync import GraphMemorySync
from core.operator.dag_dispatcher import (
    MultiAgentDagDispatcher,
    build_dag_snapshot,
    compute_execution_waves,
    get_latest_dag_snapshot,
)
from core.operator.models import ValidatedActionStep, ValidatedTaskPlan


class _FakeResult:
    async def data(self):
        return []


class _FakeSession:
    def __init__(self, queries):
        self.queries = queries

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def run(self, query, parameters=None):
        self.queries.append((query.strip(), dict(parameters or {})))
        return _FakeResult()


class _FakeDriver:
    def __init__(self):
        self.queries = []

    def session(self):
        return _FakeSession(self.queries)

    async def verify_connectivity(self):
        return True


class _ConcurrentToolRegistry:
    def __init__(self):
        self.executed = []

    def execute_tool(self, tool_name: str, **kwargs):
        time.sleep(0.03)
        self.executed.append((tool_name, dict(kwargs)))
        data = {"tool": tool_name}
        if tool_name == "sandbox_propose_patch":
            data["patch_sha256"] = "sha256-deadbeef"
            data["file_path"] = kwargs.get("file_path", "core/demo.py")
        return SimpleNamespace(
            success=True,
            evidence=f"ok:{tool_name}",
            data=data,
            error_message=None,
        )


def test_topological_wave_partitioning_and_agent_routing():
    plan = ValidatedTaskPlan(
        summary="Inspect, propose patch, apply patch, and verify",
        approved_steps=[
            ValidatedActionStep(
                step_id="s1",
                tool_name="git_status_inspect",
                rationale="Check git status",
                risk_level="LOW",
                requires_human_approval=False,
            ),
            ValidatedActionStep(
                step_id="s2",
                tool_name="sandbox_read_file",
                arguments={"file_path": "core/security/policy_gate.py"},
                rationale="Read PolicyGate",
                risk_level="LOW",
                requires_human_approval=False,
            ),
            ValidatedActionStep(
                step_id="s3",
                tool_name="sandbox_propose_patch",
                arguments={"file_path": "core/security/policy_gate.py"},
                rationale="Propose patch",
                risk_level="LOW",
                requires_human_approval=False,
            ),
            ValidatedActionStep(
                step_id="s4",
                tool_name="sandbox_apply_patch",
                arguments={"file_path": "core/security/policy_gate.py"},
                rationale="Apply patch",
                risk_level="MEDIUM",
                requires_human_approval=True,
            ),
            ValidatedActionStep(
                step_id="s5",
                tool_name="bounded_pytest_run",
                arguments={"target_path": "tests/core/test_graph_sync.py"},
                rationale="Run pytest",
                risk_level="LOW",
                requires_human_approval=False,
            ),
        ],
    )

    snap = build_dag_snapshot(task_id="op-task-900", goal="Test wave partitioning", plan=plan)
    waves = compute_execution_waves(snap.steps)

    # Wave 0: s1, s2, s3 (no write dependencies) -> run concurrently
    assert [n.id for n in waves[0]] == ["s1", "s2", "s3"]
    # Wave 1: s4 (depends on s3)
    assert [n.id for n in waves[1]] == ["s4"]
    # Wave 2: s5 (depends on s3 and s4)
    assert [n.id for n in waves[2]] == ["s5"]

    by_id = {n.id: n for n in snap.steps}
    assert by_id["s1"].agent_id == "architect_agent"
    assert by_id["s3"].agent_id == "code_builder_agent"
    assert "core/security/policy_gate.py" in by_id["s2"].impacted_entities


@pytest.mark.asyncio
async def test_dispatcher_runs_wave0_concurrently_pauses_at_policy_gate_and_syncs_neo4j():
    neo = Neo4jGraphMemory(uri="bolt://localhost:7687", user="neo4j", password="secret")
    driver = _FakeDriver()
    neo.driver = driver
    sync = GraphMemorySync(graph_memory=neo)

    tools = _ConcurrentToolRegistry()
    dispatcher = MultiAgentDagDispatcher(tool_registry=tools, graph_sync=sync)

    plan = ValidatedTaskPlan(
        summary="Multi-agent wave execution test",
        approved_steps=[
            ValidatedActionStep(
                step_id="w0-a",
                tool_name="git_status_inspect",
                risk_level="LOW",
                requires_human_approval=False,
            ),
            ValidatedActionStep(
                step_id="w0-b",
                tool_name="sandbox_propose_patch",
                arguments={"file_path": "core/demo.py"},
                risk_level="LOW",
                requires_human_approval=False,
            ),
            ValidatedActionStep(
                step_id="w1-apply",
                tool_name="sandbox_apply_patch",
                arguments={"file_path": "core/demo.py"},
                risk_level="MEDIUM",
                requires_human_approval=True,
            ),
        ],
    )

    outputs = {}
    snap, paused_step, err = await dispatcher.dispatch_plan(
        task_id="op-task-901",
        goal="Concurrent wave + PolicyGate pause",
        plan=plan,
        step_outputs=outputs,
    )

    assert err is None
    assert paused_step is not None
    assert paused_step.step_id == "w1-apply"
    assert paused_step.arguments["expected_patch_sha256"] == "sha256-deadbeef"
    assert snap.status == "PAUSED_FOR_APPROVAL"
    assert get_latest_dag_snapshot() is not None
    assert get_latest_dag_snapshot().task_id == "op-task-901"

    # Both Wave 0 tools completed before Wave 1 paused
    assert "git_status_inspect" in outputs
    assert "sandbox_propose_patch" in outputs
    assert any("MERGE (t:Task {id: $task_id})" in q for q, _ in driver.queries)
