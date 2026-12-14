"""
AZARK OS — Specialized Multi-Agent Roster (Roadmap Phase 8).
Defines 4 domain-scoped autonomous agents multiplexed over the shared local inference
cascade (RTX 2050 4GB VRAM) with strict fail-closed tool authorization and Neo4j sync.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.agents.base import BaseAgent
from core.agents.exceptions import AgentExecutionError
from core.agents.registry import AgentRegistry
from core.agents.schemas import AgentConfig, AgentOutput, TaskContext
from core.events.broker import RedisEventBroker
from core.learning.compound import CompoundEngine
from core.memory.graph_sync import GraphMemorySync
from core.memory.manager import MemoryManager
from core.perception.engine import PerceptionEngine
from core.tools.registry import ToolRegistry

logger = logging.getLogger("AZARK.Agents.SpecializedRoster")


SPECIALIZED_AGENT_SPECS: List[AgentConfig] = [
    AgentConfig(
        agent_id="architect_agent",
        name="AZARK Architect",
        role="System Architect",
        domain="architecture",
        capabilities=[
            "architecture_analysis",
            "dag_planning",
            "ast_discovery",
            "subgraph_reasoning",
        ],
        tools=[
            "code_ast_search",
            "kiwix_search",
            "qdrant_search",
            "neo4j_subgraph",
        ],
        risk_level="LOW",
        health="HEALTHY",
        subscribed_events=["azark.task.architecture"],
        metadata={"default_tier": "D1", "escalation_tier": "D3", "read_only": True},
    ),
    AgentConfig(
        agent_id="code_builder_agent",
        name="AZARK Code Builder",
        role="Sandbox Patch Engineer",
        domain="engineering",
        capabilities=[
            "patch_proposal",
            "isolated_test_execution",
            "refactoring",
        ],
        tools=[
            "sandbox_propose_patch",
            "sandbox_run_tests",
            "code_ast_search",
        ],
        risk_level="MEDIUM",
        health="HEALTHY",
        subscribed_events=["azark.task.engineering"],
        metadata={"default_tier": "D1", "requires_policy_gate_for_apply": True},
    ),
    AgentConfig(
        agent_id="sentinel_auditor_agent",
        name="AZARK Sentinel Auditor",
        role="Security & Egress Auditor",
        domain="security",
        capabilities=[
            "egress_inspection",
            "policy_gate_audit",
            "ssrf_verification",
        ],
        tools=[
            "egress_status",
            "policy_audit",
            "code_ast_search",
        ],
        risk_level="LOW",
        health="HEALTHY",
        subscribed_events=["azark.task.security"],
        metadata={"default_tier": "D0", "fail_closed": True},
    ),
    AgentConfig(
        agent_id="knowledge_curator_agent",
        name="AZARK Knowledge Curator",
        role="Curated Memory Steward",
        domain="memory",
        capabilities=[
            "knowledge_distillation",
            "memory_promotion_proposal",
            "provenance_tagging",
        ],
        tools=[
            "propose_memory_promotion",
            "qdrant_search",
            "kiwix_search",
        ],
        risk_level="LOW",
        health="HEALTHY",
        subscribed_events=["azark.task.memory"],
        metadata={"default_tier": "D1", "human_review_required": True},
    ),
    AgentConfig(
        agent_id="tabular_ml_agent",
        name="AZARK ATLAS Tabular Specialist",
        role="Tabular AutoML & Evaluation Engineer",
        domain="tabular_ml",
        capabilities=[
            "tabular_dataset_profiling",
            "tabular_automl",
            "autogluon_execution",
            "tabpfn_evaluation",
            "experiment_artifact_summary",
        ],
        tools=[
            "atlas_profile_dataset",
            "atlas_run_experiment",
            "atlas_summarize_artifact",
        ],
        risk_level="HIGH",
        health="HEALTHY",
        subscribed_events=["azark.task.tabular_ml", "atlas.experiment.completed"],
        metadata={
            "default_tier": "D1",
            "sandbox_mode": "cpu_first_isolated",
            "requires_policy_gate_for_run": True,
        },
    ),
]


class SpecializedRoleAgent(BaseAgent):
    """
    Domain-scoped specialized agent enforcing strict tool allowlists and
    multiplexing over the shared low-VRAM local inference runtime.
    """

    def __init__(
        self,
        config: AgentConfig,
        event_broker: RedisEventBroker,
        memory_manager: MemoryManager,
        perception_engine: PerceptionEngine,
        compound_engine: CompoundEngine,
        tool_registry: ToolRegistry,
    ):
        super().__init__(
            config=config,
            event_broker=event_broker,
            memory_manager=memory_manager,
            perception_engine=perception_engine,
            compound_engine=compound_engine,
            tool_registry=tool_registry,
        )
        self._allowed_tools = set(config.tools or [])

    def is_tool_authorized(self, tool_name: str) -> bool:
        """Returns True iff tool_name is explicitly granted in this agent's roster contract."""
        return tool_name in self._allowed_tools

    def execute_tool_call(
        self,
        tool_name: str,
        parameters: Dict[str, Any],
        execution_context: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Fail-closed tool execution boundary preventing cross-domain privilege escalation."""
        if not self.is_tool_authorized(tool_name):
            logger.warning(
                f"[{self.config.agent_id}] Blocked unauthorized tool request '{tool_name}'. "
                f"Allowed: {sorted(self._allowed_tools)}"
            )
            raise AgentExecutionError(
                f"Agent '{self.config.agent_id}' is not authorized to invoke tool '{tool_name}'."
            )
        return super().execute_tool_call(
            tool_name,
            parameters=parameters,
            execution_context=execution_context,
        )

    async def execute(self, context: TaskContext) -> AgentOutput:
        """
        Executes a bounded domain-scoped reasoning pass using grounded context
        (semantic memories + 1-hop Neo4j subgraph) without loading extra model weights.
        """
        requested_tool = (
            context.world_state.get("requested_tool")
            if isinstance(context.world_state, dict)
            else None
        )
        tool_params = (
            context.world_state.get("tool_parameters", {})
            if isinstance(context.world_state, dict)
            else {}
        )

        tool_outcome: Optional[Dict[str, Any]] = None
        if isinstance(requested_tool, str) and requested_tool.strip():
            tool_outcome = self.execute_tool_call(
                requested_tool.strip(),
                parameters=tool_params if isinstance(tool_params, dict) else {},
            )

        summary = {
            "agent_id": self.config.agent_id,
            "domain": self.config.domain,
            "role": self.config.role,
            "authorized_tools": sorted(self._allowed_tools),
            "semantic_items_seen": len(context.semantic_memories),
            "graph_keys_seen": sorted(list(context.graph_subgraph.keys())),
            "tool_outcome": tool_outcome,
        }
        thought = (
            f"[{self.config.name}] Evaluated prompt in domain '{self.config.domain}' "
            f"with {len(self._allowed_tools)} authorized tools."
        )
        return AgentOutput(
            task_id=context.task_id,
            success=True,
            result_data=summary,
            thought_process=thought,
        )


def route_step_to_agent(tool_name: str, risk_level: str = "LOW") -> str:
    """
    Deterministically maps a DAG step's tool/risk profile to its responsible specialized agent
    across both core built-in agents and Markdown-loaded specialist agents.
    """
    normalized = (tool_name or "").strip().lower()

    # 1) Core canonical tool contracts (preserved for backward compatibility)
    if any(k in normalized for k in ("atlas", "tabular", "autogluon", "tabpfn")):
        return "tabular_ml_agent"
    if any(k in normalized for k in ("egress", "security", "policy", "audit", "sentinel", "ssrf")):
        return "sentinel_auditor_agent"
    if any(k in normalized for k in ("propose_memory_promotion", "curat", "kb", "qdrant_search")):
        return "knowledge_curator_agent"

    # 2) Live MCP & specialist Markdown agent routing
    if any(k in normalized for k in ("postgres_rw", "neo4j_rw", "qdrant_rw", "cypher", "postgres", "sql_")):
        return "database_memory_ops_agent"
    if any(k in normalized for k in ("playwright_rw", "browser_", "nextjs", "frontend", "tailwind", "react")):
        return "frontend_engineer_agent"
    if any(k in normalized for k in ("desktop_commander_rw", "docker", "container", "systemd", "selinux", "devops")):
        return "devops_docker_agent"
    if any(k in normalized for k in ("mcp_", "context7_ro", "mcp_server", "mcp_reload")):
        return "mcp_integrator_agent"
    if any(k in normalized for k in ("mt5", "xauusd", "us30", "trading", "backtest", "quant")):
        return "quant_researcher_agent"
    if any(k in normalized for k in ("airllm", "ollama", "vram", "quantiz", "llm_ops")):
        return "local_llm_optimizer_agent"
    if any(k in normalized for k in ("git_rw__git_diff", "code_review", "diff_review")):
        return "code_reviewer_agent"
    if any(k in normalized for k in ("traceback", "debug", "crash", "deadlock", "sre", "log_triage")):
        return "debugger_sre_agent"
    if any(k in normalized for k in ("fastapi", "uvicorn", "pydantic", "backend_")):
        return "backend_engineer_agent"
    if any(k in normalized for k in ("qa_", "verify_", "contract_test", "regression_guard")):
        return "qa_verifier_agent"

    # 3) Remaining canonical built-in fallbacks
    if any(k in normalized for k in ("patch", "write", "edit", "pytest", "test", "build", "git_rw", "filesystem_rw")):
        return "code_builder_agent"
    if any(k in normalized for k in ("promot", "memory", "qdrant")):
        return "knowledge_curator_agent"
    if risk_level.strip().upper() in {"MEDIUM", "HIGH", "CRITICAL"}:
        return "code_builder_agent"
    return "architect_agent"



def register_specialized_roster(
    agent_registry: AgentRegistry,
    event_broker: RedisEventBroker,
    memory_manager: MemoryManager,
    perception_engine: PerceptionEngine,
    compound_engine: CompoundEngine,
    tool_registry: ToolRegistry,
) -> List[SpecializedRoleAgent]:
    """
    Idempotently instantiates and registers all 4 specialized AZARK agents into AgentRegistry.
    """
    registered: List[SpecializedRoleAgent] = []
    for spec in SPECIALIZED_AGENT_SPECS:
        existing = agent_registry.get_agent(spec.agent_id)
        if existing is not None:
            if isinstance(existing, SpecializedRoleAgent):
                registered.append(existing)
            continue

        agent = SpecializedRoleAgent(
            config=spec.model_copy(deep=True),
            event_broker=event_broker,
            memory_manager=memory_manager,
            perception_engine=perception_engine,
            compound_engine=compound_engine,
            tool_registry=tool_registry,
        )
        agent_registry.register(agent)
        registered.append(agent)

    return registered


async def sync_roster_to_neo4j(graph_sync: Optional[GraphMemorySync] = None) -> Dict[str, Any]:
    """
    Upserts the 4 specialized (:Agent) nodes into Neo4j for structural DAG attribution.
    Degrades gracefully if Neo4j is offline.
    """
    sync = graph_sync or GraphMemorySync()
    if not await sync._ensure_ready():
        return {"synced": False, "agents_count": 0, "reason": "neo4j_unavailable"}

    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        for spec in SPECIALIZED_AGENT_SPECS:
            await sync.graph.execute_write(
                """
                MERGE (a:Agent {id: $agent_id})
                SET a.name = $name,
                    a.role = $role,
                    a.domain = $domain,
                    a.risk_level = $risk_level,
                    a.status = $health,
                    a.updated_at = $updated_at
                """,
                {
                    "agent_id": spec.agent_id,
                    "name": spec.name,
                    "role": spec.role,
                    "domain": spec.domain,
                    "risk_level": spec.risk_level,
                    "health": spec.health,
                    "updated_at": now_iso,
                },
            )
        return {"synced": True, "agents_count": len(SPECIALIZED_AGENT_SPECS)}
    except Exception as exc:
        logger.warning(f"Failed to sync specialized roster to Neo4j: {exc}")
        return {"synced": False, "agents_count": 0, "reason": str(exc)}
