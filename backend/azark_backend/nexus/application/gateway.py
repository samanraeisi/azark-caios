from core.security.execution_context import TrustedExecutionRegistry
from core.security.policy_gate import PolicyGate, PendingApprovalStore
from core.agents.adapters.opencode_acp_adapter import OpenCodeACPAdapter
import sys
from pathlib import Path
_ROOT = str(Path(__file__).resolve().parent if "gateway" not in str(Path(__file__)) else Path(__file__).resolve().parents[2])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import os
import logging
import socket
import uuid
from urllib.parse import urlparse

from core.agents.registry import AgentRegistry
from core.agents.specialized_roster import register_specialized_roster
from nexus.infrastructure.adapters.base import NexusAdapterCatalog
from nexus.infrastructure.adapters.kiwix_adapter import KiwixNexusAdapter
from nexus.infrastructure.adapters.mcp_adapter import McpNexusAdapter
from nexus.infrastructure.adapters.opencode_acp_adapter import OpenCodeNexusAdapter
from nexus.infrastructure.adapters.openhands_adapter import OpenHandsNexusAdapter
from nexus.infrastructure.adapters.playwright_browser_adapter import PlaywrightBrowserAdapter
from core.tools.opencode_tool import OpenCodeTool
from core.tools.hardware_tools import HardwareControlTool, HardwareTelemetryTool
from core.tools.registry import ToolRegistry

from core.events.broker import RedisEventBroker
try:
    from core.events.local_broker import LocalEventBroker
except ImportError:
    from core.events.broker import LocalEventBroker
from core.memory.manager import MemoryManager
from core.memory.episodic import PostgresEpisodicMemory
from core.memory.semantic import QdrantSemanticMemory
from core.memory.graph import Neo4jGraphMemory
from core.memory.database_config import docker_dbs_enabled, postgres_dsn_from_env

from core.perception.engine import PerceptionEngine
from core.cognitive import get_advisory_bridge
from core.learning.compound import CompoundEngine
from nexus.application.execution import AsyncExecutionEngine
from nexus.application.hermes.core import HermesCore
from nexus.domain.cognitive import Context, Goal
from nexus.domain.events import AzarkEvent

# Agent & Brain imports
from core.agents.developer import DeveloperAgent
from core.agents.schemas import AgentConfig
from core.llm.providers.airllm_provider import AirLLMProvider
from core.llm.providers.ollama import OllamaProvider, default_fast_model
from core.llm.providers.colibri_provider import ColibriProvider
from core.resource_manager.governor import ResourceGovernor
from core.llm.router import ModelRouter

# Real Tools Imports (Exact Paths based on system audit)
from core.tools.workspace_tool import WorkspaceTool
from plugins.file_system import FileSystemPlugin

from core.tools.code_intelligence_tool import CodeIntelligenceTool
from nexus.infrastructure.adapters.local_code_intelligence import LocalCodeIntelligenceAdapter

from core.tools.webops_tool import WebOpsTool
from core.tools.economic_calendar_tool import EconomicCalendarTool
from core.tools.bounded_diagnostic_tools import (
    GitStatusInspectTool,
    BoundedPytestTool,
    WorkspaceListTool,
    KiwixSearchTool,
)
from core.operator import BoostExecutionCoordinator, OperatorTaskJournal, RoadMapOperator
from core.tools.atlas_tools import (
    AtlasProfileDatasetTool,
    AtlasRunExperimentTool,
    AtlasSummarizeArtifactTool,
)
from core.tools.sandbox_patch_tools import (
    SandboxApplyPatchTool,
    SandboxProposePatchTool,
    SandboxReadFileTool,
)

logger = logging.getLogger("AZARK.Nexus.Gateway")

class NexusGateway:
    def __init__(self):
        self.agent_registry = AgentRegistry()
        self.tool_registry = ToolRegistry()

        # --- AUTHORITATIVE SECURITY & APPROVAL GATEWAY (AG10-02-A) ---
        self.security_registry = TrustedExecutionRegistry()
        self.approval_store = PendingApprovalStore()
        from core.security.permission_bridge import AgentPermissionBridge
        self.policy_gate = PolicyGate(registry=self.security_registry, store=self.approval_store)
        self.permission_bridge = AgentPermissionBridge(policy_gate=self.policy_gate)

        # --- 1. HYBRID DATABASE INITIALIZATION (Docker / Local Fallback) ---
        use_docker = docker_dbs_enabled()

        if use_docker:
            redis_url = os.getenv("REDIS_URL", "").strip()
            use_redis_bus = False
            if redis_url:
                try:
                    parsed = urlparse(redis_url)
                    with socket.create_connection((parsed.hostname or "127.0.0.1", parsed.port or 6379), timeout=0.3):
                        use_redis_bus = True
                except OSError:
                    logger.warning("REDIS_URL configured (%s) but unreachable; using LocalEventBroker.", redis_url)
            self.event_bus = RedisEventBroker(redis_url=redis_url) if use_redis_bus else LocalEventBroker()
            self.postgres_db = PostgresEpisodicMemory(
                dsn=postgres_dsn_from_env()
            )
            self.qdrant_db = QdrantSemanticMemory(
                host=os.getenv("QDRANT_HOST", "localhost"),
                port=int(os.getenv("QDRANT_PORT", 16333)),
            )
            neo4j_password = os.getenv("NEO4J_PASSWORD", "")
            if not neo4j_password:
                raise RuntimeError("NEO4J_PASSWORD must be configured when USE_DOCKER_DBS=true.")
            self.neo4j_db = Neo4jGraphMemory(
                uri=os.getenv("NEO4J_URI", "bolt://localhost:17687"),
                user=os.getenv("NEO4J_USER", "neo4j"),
                password=neo4j_password,
            )
        else:
            from core.memory.fallbacks import InMemoryEpisodicMemory, InMemorySemanticMemory, InMemoryGraphMemory
            self.event_bus = LocalEventBroker()
            self.postgres_db = InMemoryEpisodicMemory()
            self.qdrant_db = InMemorySemanticMemory()
            self.neo4j_db = InMemoryGraphMemory()
        self.memory_manager = MemoryManager(
            episodic_db=self.postgres_db,
            semantic_db=self.qdrant_db,
            graph_db=self.neo4j_db,
            event_broker=self.event_bus
        )
        self.policy_gate.event_bus = self.event_bus
        from nexus.infrastructure.adapters.local_context import LocalContextAdapter
        self.context_store = LocalContextAdapter()
        # --------------------------------------------------------

        self.perception_engine = PerceptionEngine()

        # Note: CompoundEngine lacked a repository in the original server.py.
        # Bypassing its missing dependency explicitly so the system boots.
        from core.learning.ci_feedback import PersistentLearningRepository
        self.learning_repo = PersistentLearningRepository()
        self.compound_engine = CompoundEngine(repository=self.learning_repo)

        # 2. Register Workspace Tool (Using exact argument: workspace_dir)
        self.workspace_adapter = FileSystemPlugin(workspace_dir="azark_workspace")
        self.workspace_tool = WorkspaceTool(provider=self.workspace_adapter)
        self.tool_registry.register(self.workspace_tool)
        self.tool_registry.register(EconomicCalendarTool())
        self.tool_registry.register(GitStatusInspectTool())
        self.tool_registry.register(KiwixSearchTool())
        self.tool_registry.register(BoundedPytestTool())
        self.tool_registry.register(HardwareTelemetryTool())
        self.tool_registry.register(HardwareControlTool())
        repo_workspace = Path(os.getenv("AZARK_WORKSPACE_ROOT", str(Path(__file__).resolve().parents[4]))).resolve()
        self.tool_registry.register(WorkspaceListTool(workspace_root=repo_workspace))
        self.tool_registry.register(SandboxReadFileTool(workspace_root=repo_workspace))
        self.tool_registry.register(SandboxProposePatchTool(workspace_root=repo_workspace))
        self.tool_registry.register(SandboxApplyPatchTool(workspace_root=repo_workspace))
        self.tool_registry.register(AtlasProfileDatasetTool(workspace_root=repo_workspace))
        self.tool_registry.register(AtlasRunExperimentTool(workspace_root=repo_workspace))
        self.tool_registry.register(AtlasSummarizeArtifactTool(workspace_root=repo_workspace))
        # Initialize Single Serialized AirLLM Worker & ResourceGovernor (AirLLM-Only Policy)
        self.governor = ResourceGovernor()
        self.airllm_provider = AirLLMProvider()
        self.airllm_fast_provider = self.airllm_provider.for_profile("fast")
        ollama_url = os.getenv("AZARK_OLLAMA_URL") or "http://localhost:11434"
        self.fast_provider = OllamaProvider(host=ollama_url, model=default_fast_model())
        self.deep_provider = self.airllm_provider.for_profile("deep")
        # Dedicated local Colibri OpenAI-compatible adapter for the explicit
        # "azark-deep" route. Isolated from the AirLLM worker/RAHC paths; the
        # gateway fails closed rather than falling back to fast/AirLLM.
        self.colibri_provider = ColibriProvider()
        self.boost_coordinator = BoostExecutionCoordinator(
            resource_governor=self.governor,
            deep_provider=self.deep_provider,
        )

        self.operator_journal = OperatorTaskJournal()
        operator_model = (
            os.getenv("AZARK_OPERATOR_MODEL", "").strip() or self.fast_provider.model
        )
        operator_provider = (
            self.fast_provider
            if operator_model == self.fast_provider.model
            else OllamaProvider(host=ollama_url, model=operator_model)
        )
        self.operator = RoadMapOperator(
            tool_registry=self.tool_registry,
            policy_gate=self.policy_gate,
            journal=self.operator_journal,
            boost_coordinator=self.boost_coordinator,
            ollama_url=ollama_url,
            lite_model=operator_model,
            llm_provider=operator_provider,
        )

        # 3. Register Code Intelligence Tool
        self.code_intel_adapter = LocalCodeIntelligenceAdapter(root_path=".")
        self.code_intel_tool = CodeIntelligenceTool(provider=self.code_intel_adapter)
        self.tool_registry.register(self.code_intel_tool)

        # 4. Register WebOps (Browser) Tool
        self.webops_tool = WebOpsTool()
        self.tool_registry.register(self.webops_tool)
        self.opencode_tool = OpenCodeTool()
        self.tool_registry.register(self.opencode_tool)

        # Initialize RAHC ModelRouter over the single shared AirLLM worker
        self.model_router = ModelRouter(
            fast_provider=self.airllm_fast_provider,
            deep_provider=self.deep_provider,
            governor=self.governor,
        )

        # Register explicit external providers (fail-closed local_only by default; never alters RAHC/local paths)
        from core.llm.providers.external_openai import build_external_providers_from_env

        self.external_providers = build_external_providers_from_env()

        # Initialize Developer Agent with the Universal Brain
        dev_config = AgentConfig(
            agent_id="azark-dev-01",
            name="AZARK Developer",
            role="Senior Software Engineer",
            domain="software_engineering",
            capabilities=["code_generation", "architecture", "web_automation"],
            permissions=["read_workspace", "write_workspace", "execute_code", "internet_access"]
        )

        self.dev_agent = DeveloperAgent(
            config=dev_config,
            event_broker=self.event_bus,
            memory_manager=self.memory_manager,
            perception_engine=self.perception_engine,
            compound_engine=self.compound_engine,
            tool_registry=self.tool_registry,
            llm_provider=self.fast_provider
        )
        self.dev_agent.memory_manager = self.memory_manager
        self.agent_registry.register(self.dev_agent)
        register_specialized_roster(
            agent_registry=self.agent_registry,
            event_broker=self.event_bus,
            memory_manager=self.memory_manager,
            perception_engine=self.perception_engine,
            compound_engine=self.compound_engine,
            tool_registry=self.tool_registry,
        )
        from core.agents.markdown_loader import register_markdown_agents
        register_markdown_agents(
            agent_registry=self.agent_registry,
            event_broker=self.event_bus,
            memory_manager=self.memory_manager,
            perception_engine=self.perception_engine,
            compound_engine=self.compound_engine,
            tool_registry=self.tool_registry,
        )

        # Initialize Execution & Hermes Core
        from core.security.redaction import redact_sensitive_data

        def _log_event(e):
            print(f"[EVENT] {e.time.strftime('%H:%M:%S')} | {e.type} | {redact_sensitive_data(e.data)}")
        self.event_bus.subscribe("*", _log_event)

        self.execution_engine = AsyncExecutionEngine(
            self.tool_registry,
            event_bus=self.event_bus,
            security_registry=self.security_registry,
        )
        # Resolve repository root dynamically for cross-platform (Fedora/Windows) compatibility
        default_workspace = str(Path(__file__).resolve().parents[4])
        workspace_root = os.getenv("AZARK_WORKSPACE_ROOT", default_workspace)
        allow_host_exec = os.getenv("AZARK_ALLOW_HOST_EXECUTION_TEST_ONLY", "false").strip().lower() == "true"

        # Initialize OpenCode ACP bridge with sandbox isolation enforced by default
        self.runtime_adapter = OpenCodeACPAdapter(
            workspace_root=workspace_root,
            event_bus=self.event_bus,
            security_registry=self.security_registry,
            permission_bridge=self.permission_bridge,
            tool_registry=self.tool_registry,
            enable_host_execution_test_only=allow_host_exec,
        )
        self.adapter_catalog = NexusAdapterCatalog()
        self.adapter_catalog.register(KiwixNexusAdapter())
        mcp_adapter = McpNexusAdapter(event_bus=self.event_bus)
        mcp_adapter.register_github_readonly_from_env()
        from core.mcp.azark_mcp_server import register_azark_local_mcp
        register_azark_local_mcp(mcp_adapter)
        from core.mcp.code_intelligence_mcp import register_code_intelligence_mcps
        register_code_intelligence_mcps(mcp_adapter, workspace_root=workspace_root)
        self.adapter_catalog.register(mcp_adapter)
        self.adapter_catalog.register(PlaywrightBrowserAdapter(headless=True))
        self.adapter_catalog.register(
            OpenHandsNexusAdapter(
                workspace_root=workspace_root,
                llm_provider=self.fast_provider,
                event_bus=self.event_bus,
            )
        )
        self.adapter_catalog.register(
            OpenCodeNexusAdapter(
                workspace_root=workspace_root,
                runtime_adapter=self.runtime_adapter,
            )
        )

        self.hermes = HermesCore(
            agent_registry=self.agent_registry,
            execution_engine=self.execution_engine,
            event_bus=self.event_bus,
            model_router=self.model_router,
            runtime_adapter=self.runtime_adapter,
            permission_bridge=self.permission_bridge,
        )
        self.advisory_bridge = get_advisory_bridge()

        logger.info("Nexus Gateway Initialized with Hermes Core and RAHC Router.")

    def _maybe_record_cognitive_outcome(
        self,
        *,
        workflow_id: str,
        session_key: str,
        instruction: str,
        ctx: dict,
        result: object,
    ) -> None:
        """Forward only objective, policy-cleared outcomes to azark-cogd."""
        res_map = result if isinstance(result, dict) else {}
        status_val = str(
            res_map.get("status")
            or getattr(result, "status", "")
            or ""
        ).strip().lower()
        blocked_by_policy = bool(
            res_map.get("blocked_by_policy")
            or res_map.get("policy_denied")
            or ctx.get("blocked_by_policy")
            or getattr(result, "blocked_by_policy", False)
            or status_val in {"denied", "blocked", "policy_denied", "privacy_denied"}
        )
        policy_clearance_id = str(
            res_map.get("policy_clearance_id")
            or getattr(result, "policy_clearance_id", "")
            or ctx.get("policy_clearance_id")
            or ""
        ).strip()
        verifier_id = str(
            res_map.get("verifier_id")
            or getattr(result, "verifier_id", "")
            or ctx.get("verifier_id")
            or ""
        ).strip()

        raw_reward = res_map.get("reward_signal", getattr(result, "reward_signal", None))
        if raw_reward is None:
            if status_val in {"completed", "success", "succeeded", "ok"}:
                raw_reward = 1.0
            elif status_val in {"failed", "error"}:
                raw_reward = -0.5

        if not blocked_by_policy and (not policy_clearance_id or not verifier_id or raw_reward is None):
            return

        bridge = getattr(self, "advisory_bridge", None) or get_advisory_bridge()
        evidence = {
            "workflow_id": workflow_id,
            "instruction": instruction,
            "status": status_val or ("denied" if blocked_by_policy else "unknown"),
        }
        bridge.record_verified_outcome(
            workflow_id=workflow_id,
            session_key=session_key,
            verifier_id=verifier_id or "nexus_gateway",
            policy_clearance_id=policy_clearance_id,
            reward_signal=0.0 if raw_reward is None else float(raw_reward),
            evidence_payload=evidence,
            blocked_by_policy=blocked_by_policy,
        )

    async def submit(self, instruction: str, context_data: dict = None):
        logger.info(f"Nexus Gateway routing instruction: {instruction}")

        ctx = dict(context_data or {})
        user_uuid = uuid.uuid4()
        trace_uuid = uuid.uuid4()
        goal = Goal(
            id=uuid.uuid4(),
            user_id=user_uuid,
            description=instruction,
            status="PENDING"
        )
        session_key = str(
            ctx.get("session_id")
            or ctx.get("session_key")
            or user_uuid
        )

        advisory_result = None
        try:
            bridge = getattr(self, "advisory_bridge", None) or get_advisory_bridge()
            candidates = list(
                ctx.get("skill_candidates")
                or sorted(getattr(self.agent_registry, "_agents", {}).keys())
            )
            advisory_result = bridge.consult_skills(
                prompt=instruction,
                candidates=candidates,
                session_key=session_key,
                user_pinned=bool(ctx.get("user_pinned", False)),
            )
        except Exception as exc:
            logger.warning("Cognitive advisory consultation failed (non-fatal): %s", exc)

        if (
            advisory_result is not None
            and getattr(self, "event_bus", None) is not None
            and hasattr(self.event_bus, "publish")
        ):
            try:
                await self.event_bus.publish(
                    AzarkEvent(
                        type="cognitive.advisory.evaluated",
                        source="nexus_gateway",
                        trace_id=trace_uuid,
                        data={
                            "mode": advisory_result.mode,
                            "available": advisory_result.available,
                            "latency_ms": advisory_result.latency_ms,
                            "agreement": advisory_result.agreement,
                            "priors_count": advisory_result.priors_count,
                            "read_only_advisory": True,
                            "reranked": advisory_result.reranked,
                            "baseline_top": advisory_result.baseline_top,
                            "cognitive_top": advisory_result.cognitive_top,
                            "reason": advisory_result.reason,
                        },
                    )
                )
            except Exception as exc:
                logger.warning(
                    "EventBus publish failed for cognitive.advisory.evaluated (non-fatal): %s",
                    exc,
                )

        context = Context(
            user_id=user_uuid,
            goal=goal,
            runtime_data=ctx
        )

        result = await self.hermes.process_request(instruction, context)

        try:
            self._maybe_record_cognitive_outcome(
                workflow_id=str(goal.id),
                session_key=session_key,
                instruction=instruction,
                ctx=ctx,
                result=result,
            )
        except Exception as exc:
            logger.warning("Cognitive verified outcome hook failed (non-fatal): %s", exc)

        return result
