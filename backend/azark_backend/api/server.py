from core.tools.opencode_tool import OpenCodeTool
from core.tools.economic_calendar_tool import EconomicCalendarTool
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv
load_dotenv('.env', override=False)

import os
import asyncio
import logging
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI
from core.security.api_auth import Role, get_allowed_origins, require_role, validate_auth_configuration
from core.security.dns_rebinding import DNSRebindingGuardMiddleware
from core.memory.database_config import docker_dbs_enabled, persistent_stores_required, postgres_dsn_from_env

from nexus.application.gateway import NexusGateway
from core.communication.ws_manager import ws_manager
from api.v1.websocket_router import router as ws_router
from api.v1.instruct_router import router as instruct_router
from api.v1.permissions_router import router as permissions_router
from api.v1.nomad_router import router as nomad_router
from api.v1.tools_router import router as tools_router
from api.v1.operator_router import router as operator_router
from api.v1.atlas_router import router as atlas_router
from api.v1.openai_compat_router import router as openai_compat_router
from api.v1.mcp_router import router as mcp_router
from api.v1.shell_router import router as shell_router
from api.v1.codebase_graph_router import router as codebase_graph_router
from api.v1.kiwix_router import router as kiwix_router
from api.v1.playbooks_router import router as playbooks_router
from core.operator import PostgresTaskJournalStore
from core.security.tool_audit import (
    OperatorToolAuditLedger,
    PostgresToolAuditStore,
    SQLiteToolAuditStore,
)
from api.v1.security_router import router as security_router
from api.v1.overview_router import router as overview_router
from api.v1.cognitive_router import router as cognitive_router
from core.cognitive import configure_consolidation_event_bus
from api.v1.dag_router import router as dag_router
from api.v1.skills_router import router as skills_router
from api.v1.voice_router import router as voice_router
from api.v1.autonomous_router import router as autonomous_router
from api.v1.hardware_router import router as hardware_router
from api.v1.memory_router import router as memory_router
from api.v1.evolution_router import router as evolution_router
from api.v1.perception_router import router as perception_router
from api.v1.acie_router import router as acie_router
from api.v1.system_router import router as system_router
from api.v1.redesign_router import router as redesign_router
from api.v1.distillation_router import router as distillation_router
from api.v1.distillation_lifecycle_router import router as distillation_lifecycle_router
from core.distillation.harvester import TeacherHarvester
from core.distillation.store import DistillationStore
from core.security.egress.store import PostgresNetworkAuditStore
from core.security.egress.audit import NetworkAuditLedger
from core.security.egress.sqlite_store import SQLiteNetworkAuditStore
from core.security.durable_state import security_state_path
from core.security.redaction import redact_sensitive_data
from core.llm.fusion_router import LocalFusionRouter
from core.llm.providers.ollama import OllamaProvider
from core.llm.providers.airllm_provider import AirLLMProvider
from core.llm.fusion_judge import LocalFusionJudge
from core.llm.gpu_arbiter import GPUResourceArbiter

logger = logging.getLogger("AZARK.API.Server")

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Canonical Composition Root for AZARK OS.
    Boots the unified Nexus Runtime, hooks events into WebSocketManager,
    and exposes a unified execution interface to REST and WebSocket endpoints.
    """
    logger.info(">>> [AZARK OS] Booting Canonical Nexus Runtime...")
    validate_auth_configuration()
    require_persistent_stores = persistent_stores_required()
    
    # 1. Initialize Canonical Nexus Gateway (degraded-safe when memory stores are offline)
    nexus_gateway = NexusGateway()
    try:
        await nexus_gateway.memory_manager.initialize_subsystems()
    except Exception as exc:
        if require_persistent_stores:
            raise RuntimeError("Persistent memory stores are required but unavailable.") from exc
        logger.warning(
            ">>> [AZARK OS] Memory subsystems unavailable at boot; continuing in degraded mode: %s",
            exc,
        )

    # 2. Bridge Nexus Event Broker to WebSocket Manager for real-time frontend streaming
    def event_stream_bridge(event):
        try:
            payload = {
                "type": getattr(event, "type", "event"),
                "source": getattr(event, "source", "nexus"),
                "data": redact_sensitive_data(getattr(event, "data", {})),
                "time": event.time.isoformat() if hasattr(event.time, "isoformat") else str(event.time),
                "schemaVersion": "1.0",
                "classification": "INTERNAL_REDACTED",
            }
            loop = asyncio.get_running_loop()
            loop.create_task(ws_manager.broadcast(payload))
        except Exception as exc:
            logger.warning("Could not bridge a Nexus event to the WebSocket stream: %s", exc)

    nexus_gateway.event_bus.subscribe("*", event_stream_bridge)
    configure_consolidation_event_bus(nexus_gateway.event_bus)

    # 3. Mount Canonical Runtime to App State (ensure workspace tool registration)
    if "opencode_engine" not in nexus_gateway.tool_registry._tools:
        nexus_gateway.tool_registry.register(OpenCodeTool())

    app.state.nexus = nexus_gateway
    app.state.active_components = [
        "NexusGateway",
        "HermesCore",
        "ToolRegistry",
        "AgentRegistry",
        "AirLLMProvider",
        "WebSocketManager",
        "RoadMapOperator",
        "AtlasTabularWorkflow",
    ]
    logger.info(">>> [AZARK OS] Canonical Composition Root online and stabilized.")

    # 4. Attach durable audit and task-journal stores with local fallback
    try:
        db_url = postgres_dsn_from_env()
    except RuntimeError:
        if require_persistent_stores:
            raise
        db_url = ""
    connected_stores = []
    local_network_audit_store = SQLiteNetworkAuditStore(security_state_path())
    local_tool_audit_store = SQLiteToolAuditStore(security_state_path())
    await local_network_audit_store.connect()
    await local_tool_audit_store.connect()
    NetworkAuditLedger.set_local_store(local_network_audit_store)
    OperatorToolAuditLedger.set_local_store(local_tool_audit_store)
    connected_stores.extend([local_network_audit_store, local_tool_audit_store])

    if db_url:
        try:
            audit_store = PostgresNetworkAuditStore(db_url)
            await audit_store.connect()
            if not audit_store.pool:
                raise RuntimeError("PostgreSQL Network Audit store did not establish a connection pool.")
            NetworkAuditLedger.set_store(audit_store)
            connected_stores.append(audit_store)
        except Exception as exc:
            if require_persistent_stores:
                raise RuntimeError("Persistent network audit storage is required but unavailable.") from exc
            logger.warning(">>> [AZARK OS] NetworkAuditStore unavailable; using durable local SQLite: %s", exc)
            NetworkAuditLedger.set_store(local_network_audit_store)

        try:
            tool_audit_store = PostgresToolAuditStore(db_url)
            await tool_audit_store.connect()
            if not tool_audit_store.pool:
                raise RuntimeError("PostgreSQL Tool Audit store did not establish a connection pool.")
            OperatorToolAuditLedger.set_store(tool_audit_store)
            connected_stores.append(tool_audit_store)
        except Exception as exc:
            if require_persistent_stores:
                raise RuntimeError("Persistent tool audit storage is required but unavailable.") from exc
            logger.warning(">>> [AZARK OS] ToolAuditStore unavailable; using durable local SQLite: %s", exc)
            OperatorToolAuditLedger.set_store(local_tool_audit_store)

        try:
            task_journal_store = PostgresTaskJournalStore(db_url)
            await task_journal_store.connect()
            nexus_gateway.operator_journal.set_store(task_journal_store)
            await nexus_gateway.operator_journal.recover_after_restart()
            connected_stores.append(task_journal_store)
        except Exception as exc:
            if require_persistent_stores:
                raise RuntimeError("Persistent task journal storage is required but unavailable.") from exc
            logger.warning(">>> [AZARK OS] TaskJournalStore offline; using in-memory journal: %s", exc)
    elif require_persistent_stores:
        raise RuntimeError("Persistent storage is enabled but PostgreSQL configuration is missing.")
    else:
        NetworkAuditLedger.set_store(local_network_audit_store)
        OperatorToolAuditLedger.set_store(local_tool_audit_store)
        logger.info("PostgreSQL is not configured; using durable local SQLite audit stores.")

    distillation_dsn = postgres_dsn_from_env() if docker_dbs_enabled() else None
    distillation_store = DistillationStore(dsn=distillation_dsn)
    app.state.distillation_store_degraded = False
    try:
        await distillation_store.connect()
    except Exception as exc:
        if require_persistent_stores:
            raise RuntimeError(
                "Persistent distillation storage is required but unavailable."
            ) from exc
        app.state.distillation_store_degraded = True
        logger.warning(
            ">>> [AZARK OS] DistillationStore unavailable; continuing in degraded offline mode: %s",
            exc,
        )
    else:
        connected_stores.append(distillation_store)
    app.state.distillation_store = distillation_store
    app.state.distillation_harvester = TeacherHarvester(distillation_store)

    # Initialize LocalFusionRouter for azark-fusion & employee aliases
    fast_provider = OllamaProvider()
    teacher_provider = AirLLMProvider().for_profile("deep")
    judge = LocalFusionJudge(
        arbiter=GPUResourceArbiter(),
        thermal_guard=None,
    )
    fusion_router = LocalFusionRouter(
        fast_provider=fast_provider,
        teacher_provider=teacher_provider,
        judge=judge,
        arbiter=GPUResourceArbiter(),
        thermal_guard=None,
        distillation_store=distillation_store,
        enable_teacher_revision=True,
    )
    app.state.nexus.fusion_router = fusion_router
    app.state.active_components.append("LocalFusionRouter")

    # 5. Optional durable 24/7 mission worker (fail-closed: env-gated, off by default).
    mission_worker_task = None
    try:
        from core.operator.mission_worker import (
            get_default_mission_worker,
            worker_enabled_from_env,
        )

        if worker_enabled_from_env():
            mission_worker_task = asyncio.create_task(get_default_mission_worker().run_forever())
            app.state.mission_worker_task = mission_worker_task
            logger.info("24/7 mission worker enabled via AZARK_24X7_WORKER_ENABLED.")
    except Exception as exc:
        logger.warning("24/7 mission worker failed to start; continuing without it: %s", exc)
        mission_worker_task = None

    yield

    if mission_worker_task is not None:
        mission_worker_task.cancel()
        try:
            await mission_worker_task
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("24/7 mission worker shutdown warning: %s", exc)

    for store in reversed(connected_stores):
        try:
            await store.disconnect()
        except Exception as exc:
            logger.warning(">>> [AZARK OS] Store disconnect warning: %s", exc)
    NetworkAuditLedger.set_store(None)
    OperatorToolAuditLedger.set_store(None)
    NetworkAuditLedger.set_local_store(None)
    OperatorToolAuditLedger.set_local_store(None)
    configure_consolidation_event_bus(None)
    
    logger.info(">>> [AZARK OS] Shutting down Runtime gracefully.")

def create_app() -> FastAPI:
    app = FastAPI(
        title="AZARK OS Core API",
        description="Unified Event-Driven AI Operating System Runtime",
        version="2.0.0",
        lifespan=lifespan
    )

    # Handle CORS preflight requests from Next.js dashboard (single explicit allowlist, no wildcard)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(get_allowed_origins()),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # DNS-rebinding guard (registered last so it runs outermost, before CORS):
    # only loopback / explicitly configured Host and Origin values are served.
    app.add_middleware(DNSRebindingGuardMiddleware)

    app.include_router(ws_router, tags=["Trace Streaming"])
    app.include_router(instruct_router, prefix="/api/v1", tags=["Agent Operations"])
    app.include_router(security_router)
    app.include_router(overview_router)
    app.include_router(cognitive_router)
    app.include_router(dag_router)
    app.include_router(memory_router)
    app.include_router(evolution_router)
    app.include_router(perception_router)
    app.include_router(acie_router)
    app.include_router(permissions_router)
    app.include_router(nomad_router)
    app.include_router(tools_router)
    app.include_router(operator_router)
    app.include_router(atlas_router)
    app.include_router(openai_compat_router)
    app.include_router(mcp_router)
    app.include_router(shell_router)
    app.include_router(codebase_graph_router)
    app.include_router(skills_router)
    app.include_router(voice_router)
    app.include_router(autonomous_router)
    app.include_router(hardware_router)
    app.include_router(distillation_router)
    app.include_router(distillation_lifecycle_router)
    app.include_router(kiwix_router)
    app.include_router(playbooks_router)
    app.include_router(system_router)
    app.include_router(redesign_router)

    @app.get(
        "/api/v1/status",
        tags=["System"],
        dependencies=[Depends(require_role(Role.READ))],
    )
    async def get_system_status():
        return {
            "status": "online",
            "runtime": "Nexus Canonical",
            "active_components": app.state.active_components
        }

    return app

app = create_app()
