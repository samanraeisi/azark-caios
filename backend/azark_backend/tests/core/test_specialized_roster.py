import uuid
import pytest
from types import SimpleNamespace

from core.agents.exceptions import AgentExecutionError
from core.agents.registry import AgentRegistry
from core.agents.schemas import TaskContext
from core.agents.specialized_roster import (
    SPECIALIZED_AGENT_SPECS,
    register_specialized_roster,
    route_step_to_agent,
    sync_roster_to_neo4j,
)
from core.memory.graph import Neo4jGraphMemory
from core.memory.graph_sync import GraphMemorySync


class _FakeToolRegistry:
    def __init__(self):
        self.calls = []

    def execute_tool(self, tool_name: str, execution_context=None, **kwargs):
        self.calls.append((tool_name, kwargs))
        return SimpleNamespace(
            success=True,
            data={"tool": tool_name, "args": kwargs},
            error_message=None,
            evidence=f"executed:{tool_name}",
        )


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


def test_register_specialized_roster_is_idempotent_and_discovers_by_domain():
    registry = AgentRegistry()
    tools = _FakeToolRegistry()
    broker = SimpleNamespace()
    mem = SimpleNamespace()
    perc = SimpleNamespace()
    comp = SimpleNamespace()

    first = register_specialized_roster(registry, broker, mem, perc, comp, tools)
    second = register_specialized_roster(registry, broker, mem, perc, comp, tools)

    assert len(first) == len(SPECIALIZED_AGENT_SPECS)
    assert len(second) == len(SPECIALIZED_AGENT_SPECS)
    assert set(registry._agents.keys()) == {spec.agent_id for spec in SPECIALIZED_AGENT_SPECS}

    arch = registry.find_best_agent(domain="architecture", required_capabilities=["ast_discovery"])
    assert arch is not None
    assert arch.config.agent_id == "architect_agent"

    sec = registry.find_best_agent(domain="security", required_capabilities=["egress_inspection"])
    assert sec is not None
    assert sec.config.agent_id == "sentinel_auditor_agent"


@pytest.mark.asyncio
async def test_specialized_agent_enforces_fail_closed_tool_allowlist():
    registry = AgentRegistry()
    tools = _FakeToolRegistry()
    register_specialized_roster(
        registry,
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(),
        tools,
    )

    architect = registry.get_agent("architect_agent")
    assert architect is not None

    # Authorized read-only tool succeeds
    ctx_ok = TaskContext(
        trace_id=uuid.uuid4(),
        prompt="Inspect PolicyGate references",
        world_state={"requested_tool": "code_ast_search", "tool_parameters": {"symbol": "PolicyGate"}},
    )
    out = await architect.execute(ctx_ok)
    assert out.success is True
    assert out.result_data["tool_outcome"]["success"] is True

    # Unauthorized mutation tool is blocked fail-closed
    ctx_blocked = TaskContext(
        trace_id=uuid.uuid4(),
        prompt="Attempt unauthorized patch",
        world_state={"requested_tool": "sandbox_apply_patch", "tool_parameters": {}},
    )
    with pytest.raises(AgentExecutionError, match="not authorized"):
        await architect.execute(ctx_blocked)


def test_route_step_to_agent_deterministic_mapping():
    assert route_step_to_agent("code_ast_search", "LOW") == "architect_agent"
    assert route_step_to_agent("sandbox_propose_patch", "MEDIUM") == "code_builder_agent"
    assert route_step_to_agent("egress_status", "LOW") == "sentinel_auditor_agent"
    assert route_step_to_agent("propose_memory_promotion", "LOW") == "knowledge_curator_agent"
    assert route_step_to_agent("atlas_run_experiment", "HIGH") == "tabular_ml_agent"


@pytest.mark.asyncio
async def test_sync_roster_to_neo4j_upserts_all_four_agents():
    neo = Neo4jGraphMemory(uri="bolt://localhost:7687", user="neo4j", password="secret")
    driver = _FakeDriver()
    neo.driver = driver
    sync = GraphMemorySync(graph_memory=neo)

    res = await sync_roster_to_neo4j(sync)
    assert res["synced"] is True
    assert res["agents_count"] == len(SPECIALIZED_AGENT_SPECS)
    agent_merges = [q for q, _ in driver.queries if "MERGE (a:Agent {id: $agent_id})" in q]
    assert len(agent_merges) == len(SPECIALIZED_AGENT_SPECS)
