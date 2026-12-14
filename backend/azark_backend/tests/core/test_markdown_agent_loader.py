import uuid
import pytest

from core.agents.exceptions import AgentExecutionError
from core.agents.markdown_loader import (
    load_markdown_agent_definitions,
    register_markdown_agents,
)
from core.agents.registry import AgentRegistry
from core.agents.schemas import TaskContext
from core.events.local_broker import LocalEventBroker
from core.learning.compound import CompoundEngine
from core.learning.repositories import InMemoryLearningRepository
from core.llm.router import ModelRouter
from core.memory.manager import MemoryManager
from core.perception.engine import PerceptionEngine
from core.tools.registry import ToolRegistry


def test_catalog_loads_all_10_specialist_markdown_agents():
    defs = load_markdown_agent_definitions()
    ids = {d.config.agent_id for d in defs}
    assert len(defs) >= 10
    expected = {
        "backend_engineer_agent",
        "frontend_engineer_agent",
        "debugger_sre_agent",
        "devops_docker_agent",
        "database_memory_ops_agent",
        "mcp_integrator_agent",
        "qa_verifier_agent",
        "quant_researcher_agent",
        "code_reviewer_agent",
        "local_llm_optimizer_agent",
    }
    assert expected.issubset(ids)
    for d in defs:
        assert d.system_prompt.strip()
        assert d.config.capabilities
        assert d.config.tools


@pytest.mark.asyncio
async def test_markdown_agents_register_idempotently_and_enforce_fail_closed_tools():
    registry = AgentRegistry()
    broker = LocalEventBroker()
    memory = MemoryManager(episodic_db=None, semantic_db=None, graph_db=None, event_broker=broker)
    perception = PerceptionEngine()
    compound = CompoundEngine(repository=InMemoryLearningRepository())
    tools = ToolRegistry()

    first = register_markdown_agents(
        agent_registry=registry,
        event_broker=broker,
        memory_manager=memory,
        perception_engine=perception,
        compound_engine=compound,
        tool_registry=tools,
    )
    second = register_markdown_agents(
        agent_registry=registry,
        event_broker=broker,
        memory_manager=memory,
        perception_engine=perception,
        compound_engine=compound,
        tool_registry=tools,
    )
    assert len(first) >= 10
    assert second == []

    dbg = registry.get_agent("debugger_sre_agent")
    assert dbg is not None
    assert not dbg.is_tool_authorized("unauthorized_root_shell")
    with pytest.raises(AgentExecutionError):
        dbg.execute_tool_call("unauthorized_root_shell", {})

    out = await dbg.execute(
        TaskContext(
            trace_id=str(uuid.uuid4()),
            prompt="Debug a crash traceback in FastAPI router and trace root cause",
        )
    )
    assert out.success is True
    assert "systematic_debugging" in out.result_data["active_skills"]
    assert out.result_data["skill_tier"] == "deep"


def test_model_router_injects_deep_skills_for_27b_and_records_telemetry():
    telemetry = {}
    augmented = ModelRouter._inject_tiered_skills(
        prompt="Debug a crash in NexusGateway architecture and write an atomic refactor plan",
        system_prompt="You are AZARK Deep 27B.",
        tier="deep",
        task_type="architecture",
        telemetry=telemetry,
    )
    assert "## ACTIVE AZARK SKILLS" in augmented
    assert telemetry.get("skill_tier") == "deep"
    assert telemetry.get("active_skills")
def test_route_step_to_agent_covers_markdown_specialist_agents():
    from core.agents.specialized_roster import route_step_to_agent

    assert route_step_to_agent("postgres_rw__query", "LOW") == "database_memory_ops_agent"
    assert route_step_to_agent("neo4j_rw__read_neo4j_cypher", "LOW") == "database_memory_ops_agent"
    assert route_step_to_agent("qdrant_rw__qdrant-find", "LOW") == "database_memory_ops_agent"
    assert route_step_to_agent("playwright_rw__browser_navigate", "LOW") == "frontend_engineer_agent"
    assert route_step_to_agent("desktop_commander_rw__start_process", "HIGH") == "devops_docker_agent"
    assert route_step_to_agent("context7_ro__query-docs", "LOW") == "mcp_integrator_agent"
    assert route_step_to_agent("xauusd_backtest_eval", "LOW") == "quant_researcher_agent"
    assert route_step_to_agent("airllm_vram_profile", "LOW") == "local_llm_optimizer_agent"
    assert route_step_to_agent("git_rw__git_diff", "LOW") == "code_reviewer_agent"
    assert route_step_to_agent("traceback_debug_trace", "LOW") == "debugger_sre_agent"
