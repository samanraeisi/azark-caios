import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.events.broker import RedisEventBroker
from nexus.domain.events import AzarkEvent

from .schemas import EpisodicRecord, MemoryQueryResult
from .episodic import PostgresEpisodicMemory
from .semantic import QdrantSemanticMemory
from .graph import Neo4jGraphMemory
from core.memory.retrieval_acl import MemoryAccessContext, MemoryRecord, RetrievalACL
from core.security.api_auth import get_runtime_tenant_id
from core.security.redaction import redact_sensitive_data

logger = logging.getLogger(__name__)

_SENSITIVITY_DATA_CLASS = {
    "public_reference": "D0",
    "internal": "D1",
    "personal": "D2",
    "restricted": "D3",
}
_VALID_TRUST_TIERS = {"OWNER_VERIFIED", "EXTERNAL_UNTRUSTED"}
_VALID_DATA_CLASSES = {"D0", "D1", "D2", "D3"}


def _data_class_for_sensitivity(value: Any, default: str = "D3") -> str:
    """Map a legacy sensitivity label to a canonical data class (fail-closed)."""
    normalized = str(value or "").strip().lower()
    if normalized.upper() in _VALID_DATA_CLASSES:
        return normalized.upper()
    return _SENSITIVITY_DATA_CLASS.get(normalized, default)


def _valid_trust_tier(value: Any, default: str) -> str:
    normalized = str(value or "").strip().upper()
    return normalized if normalized in _VALID_TRUST_TIERS else default


def _normalize_scoped_agent_id(value: Any, owner_id: str) -> str:
    """Strip a leading ``tenant:`` scope prefix from stored agent ids."""
    agent_id = str(value or "").strip()
    prefix = f"{owner_id}:" if owner_id else ""
    if prefix and agent_id.startswith(prefix):
        return agent_id[len(prefix) :]
    return agent_id

_MEMORY_SENSITIVITIES = {"public_reference", "internal", "personal", "restricted"}


def build_episodic_record(event: AzarkEvent, tenant_id: Optional[str] = None) -> EpisodicRecord:
    """Builds a redacted episodic record using identifiers carried by the event."""
    event_data: Dict[str, Any] = event.data if isinstance(event.data, dict) else {"payload": event.data}
    safe_data = redact_sensitive_data(event_data)
    tenant_scope = tenant_id or get_runtime_tenant_id()
    agent_id = safe_data.get("agent_id") or safe_data.get("actor_id") or event.source
    session_id = safe_data.get("session_id") or str(event.trace_id)
    sensitivity = safe_data.get("sensitivity", "internal")
    if sensitivity not in _MEMORY_SENSITIVITIES:
        sensitivity = "restricted"

    content_value = safe_data.get("response") or safe_data.get("result") or safe_data
    content = content_value if isinstance(content_value, str) else json.dumps(
        content_value,
        ensure_ascii=False,
        default=str,
        sort_keys=True,
    )
    raw_importance = safe_data.get("importance_score", 0.0)
    try:
        importance = float(raw_importance)
    except (TypeError, ValueError):
        importance = 0.0
    if not 0.0 <= importance <= 1.0:
        importance = 0.0

    return EpisodicRecord(
        agent_id=str(agent_id),
        session_id=str(session_id),
        tenant_id=tenant_scope,
        event_type=str(event.type),
        content=content,
        importance_score=importance,
        sensitivity=sensitivity,
        created_at=event.time,
        metadata={
            "source": event.source,
            "trace_id": str(event.trace_id),
            "tenant_id": tenant_scope,
            "sensitivity": sensitivity,
        },
    )


class MemoryManager:
    """
    The orchestrator for the Cognitive Memory Engine (Tri-Hybrid Architecture).
    Fuses operations between Postgres (Episodic), Qdrant (Semantic), and Neo4j (Graph).
    Automatically captures system events to build a continuous and relational memory stream.
    """

    def __init__(
        self, 
        episodic_db: PostgresEpisodicMemory, 
        semantic_db: QdrantSemanticMemory, 
        graph_db: Neo4jGraphMemory,
        event_broker: RedisEventBroker
    ):
        self.episodic = episodic_db
        self.semantic = semantic_db
        self.graph = graph_db
        self.broker = event_broker
        self.semantic_collection = "azark_agent_memory"
        self._retrieval_acl: Optional[RetrievalACL] = None

    def _get_retrieval_acl(self) -> RetrievalACL:
        """Canonical RetrievalACL + A-MemGuard validator (lazy, default-on)."""
        if self._retrieval_acl is None:
            # Fan-out is bounded per-call by MemoryAccessContext.top_k; the
            # ACL ceiling only needs to admit the fused candidate set.
            self._retrieval_acl = RetrievalACL(hard_top_k_ceiling=512)
        return self._retrieval_acl

    @staticmethod
    def _semantic_acl_record(record: Any, owner_id: str) -> MemoryRecord:
        payload = getattr(record, "payload", None) or {}
        if not isinstance(payload, dict):
            payload = {}
        content = (
            payload.get("content")
            or payload.get("text")
            or payload.get("subject")
            or ""
        )
        return MemoryRecord(
            record_id=str(getattr(record, "id", "") or "semantic-unknown"),
            content=str(content),
            owner_id=str(payload.get("tenant_id") or payload.get("owner_id") or owner_id),
            project_scope=str(payload.get("project_scope") or payload.get("tenant_id") or owner_id),
            agent_id=_normalize_scoped_agent_id(
                getattr(record, "agent_id", "") or payload.get("agent_id"), owner_id
            ),
            source_origin=str(payload.get("source_origin") or payload.get("source") or "semantic"),
            trust_tier=_valid_trust_tier(payload.get("trust_tier"), "OWNER_VERIFIED"),
            data_class=_data_class_for_sensitivity(
                payload.get("sensitivity") or payload.get("data_class"), default="D2"
            ),
            subject=str(payload.get("subject") or ""),
        )

    @staticmethod
    def _episodic_acl_record(record: Any, owner_id: str) -> MemoryRecord:
        metadata = getattr(record, "metadata", None) or {}
        if not isinstance(metadata, dict):
            metadata = {}
        record_owner = str(getattr(record, "tenant_id", "") or metadata.get("tenant_id") or owner_id)
        expired_at = None
        raw_expired = metadata.get("expired_at")
        if raw_expired:
            try:
                expired_at = datetime.fromisoformat(str(raw_expired))
            except ValueError:
                expired_at = datetime(1970, 1, 1, tzinfo=timezone.utc)
        return MemoryRecord(
            record_id=str(getattr(record, "id", "") or "episodic-unknown"),
            content=str(getattr(record, "content", "") or ""),
            owner_id=record_owner,
            project_scope=str(metadata.get("project_scope") or record_owner),
            agent_id=_normalize_scoped_agent_id(getattr(record, "agent_id", ""), record_owner),
            source_origin=str(metadata.get("source") or getattr(record, "event_type", "") or "episodic"),
            trust_tier="OWNER_VERIFIED",
            data_class=_data_class_for_sensitivity(
                getattr(record, "sensitivity", "") or metadata.get("sensitivity")
            ),
            subject=str(metadata.get("subject") or ""),
            expired_at=expired_at,
        )

    @staticmethod
    def _graph_node_acl_record(node: Any) -> MemoryRecord:
        properties = getattr(node, "properties", None) or {}
        if not isinstance(properties, dict):
            properties = {}
        owner = str(properties.get("tenant_id") or properties.get("owner_id") or "")
        principal = str(properties.get("principal_id") or "")
        return MemoryRecord(
            record_id=str(getattr(node, "id", "") or "graph-unknown"),
            content=str(
                properties.get("content")
                or properties.get("name")
                or properties.get("title")
                or ""
            ),
            owner_id=owner,
            project_scope=str(properties.get("project_scope") or owner),
            agent_id=_normalize_scoped_agent_id(
                properties.get("agent_id") or principal, owner
            ),
            source_origin=str(properties.get("source") or "graph"),
            trust_tier=_valid_trust_tier(
                properties.get("trust_tier"),
                "OWNER_VERIFIED" if principal else "EXTERNAL_UNTRUSTED",
            ),
            data_class=_data_class_for_sensitivity(
                properties.get("sensitivity") or properties.get("data_class"),
                default="D3",
            ),
            subject=str(properties.get("name") or properties.get("title") or ""),
        )

    async def initialize_subsystems(self) -> None:
        """
        Connects to the underlying databases, verifies schemas/constraints, 
        and subscribes to the event bus for automated memory tracking.
        """
        # Execute initializations concurrently to accelerate boot time
        await asyncio.gather(
            self.episodic.connect(),
            self.graph.connect()
        )
        
        await asyncio.gather(
            self.episodic.init_db(),
            self.graph.init_schema(),
            self.semantic.init_collection(self.semantic_collection)
        )
        
        # Subscribe to critical lifecycle events generated by the system/agents
        self.broker.subscribe("final_response", self._handle_cognitive_event)
        self.broker.subscribe("task.completed", self._handle_cognitive_event)
        
        logger.info("Tri-Hybrid Memory Engine initialized and event subscriptions are active.")

    async def shutdown(self) -> None:
        """Gracefully disconnects from all storage backends."""
        await asyncio.gather(
            self.episodic.disconnect(),
            self.semantic.disconnect(),
            self.graph.close()
        )
        logger.info("Tri-Hybrid Memory Engine shut down safely.")

    async def _handle_cognitive_event(self, event: AzarkEvent) -> None:
        """
        Asynchronous handler triggered by the Event Bus.
        Transforms raw system events into structured Episodic Memory records.
        """
        try:
            record = build_episodic_record(event)
            await self.episodic.store_event(record)
            logger.info(f"[Memory Engine] Successfully committed event {event.id} ({event.type}) to episodic memory.")
        except Exception as e:
            logger.error(f"[Memory Engine] Failed to commit event {event.id}: {str(e)}")


    async def retrieve_hybrid_context(
        self,
        agent_id: str,
        query_vector: List[float],
        query_text: str,
        focal_entity_id: Optional[str] = None,
        *,
        owner_id: Optional[str] = None,
        project_scope: Optional[str] = None,
        allowed_trust_tiers: Optional[Any] = None,
        max_data_class: str = "D2",
    ) -> MemoryQueryResult:
        """
        Fuses retrieval from Qdrant (Semantic RAG), PostgreSQL (Recent Timeline),
        and Neo4j (Graph-RAG) concurrently to formulate a highly contextual prompt injection object.

        Every fused item (semantic, episodic, and graph nodes) is passed
        through the canonical ``RetrievalACL`` + A-MemGuard gate fail-closed
        before being returned: cross-owner/cross-project/agent items and
        quarantined/poisoned records are stripped. Callers that omit the
        optional scope arguments default strictly to least privilege
        (runtime tenant as owner/project, ``OWNER_VERIFIED`` tier only).
        """
        # Formulate non-blocking tasks for concurrent data retrieval
        semantic_task = asyncio.create_task(
            self.semantic.search_similar(
                collection_name=self.semantic_collection,
                query_vector=query_vector,
                agent_id=agent_id,
                limit=1
            )
        )
        
        episodic_task = asyncio.create_task(
            self.episodic.get_recent_timeline(agent_id=agent_id, limit=5)
        )

        graph_task = None
        if focal_entity_id:
            graph_task = asyncio.create_task(
                self.graph.get_entity_subgraph(entity_id=focal_entity_id, depth=2)
            )

        # Execute base tasks
        semantic_results, episodic_results = await asyncio.gather(semantic_task, episodic_task)
        
        # Resolve graph task if a focal entity was requested
        graph_results = None
        if graph_task:
            graph_results = await graph_task

        best_semantic = semantic_results[0] if semantic_results else None

        # -- Canonical RetrievalACL + A-MemGuard gate (fail-closed) ----------
        try:
            resolved_owner = str(owner_id or get_runtime_tenant_id())
            resolved_project = str(project_scope or resolved_owner)
            caller_agent = _normalize_scoped_agent_id(agent_id, resolved_owner)
            tiers = tuple(
                tier
                for tier in (allowed_trust_tiers or ("OWNER_VERIFIED",))
                if str(tier) in _VALID_TRUST_TIERS
            ) or ("OWNER_VERIFIED",)
            resolved_class = (
                str(max_data_class).upper()
                if str(max_data_class).upper() in _VALID_DATA_CLASSES
                else "D2"
            )

            candidates: List[MemoryRecord] = []
            if best_semantic is not None:
                candidates.append(
                    self._semantic_acl_record(best_semantic, resolved_owner)
                )
            for episodic_record in episodic_results or []:
                candidates.append(
                    self._episodic_acl_record(episodic_record, resolved_owner)
                )
            graph_node_records: Dict[str, Any] = {}
            if graph_results is not None:
                for node in getattr(graph_results, "nodes", []) or []:
                    node_rec = self._graph_node_acl_record(node)
                    candidates.append(node_rec)
                    graph_node_records[node_rec.record_id] = node

            if candidates:
                acl = self._get_retrieval_acl()
                context = MemoryAccessContext(
                    owner_id=resolved_owner,
                    project_scope=resolved_project,
                    agent_id=caller_agent,
                    allowed_trust_tiers=tiers,  # type: ignore[arg-type]
                    max_data_class=resolved_class,  # type: ignore[arg-type]
                    top_k=len(candidates),
                )
                verdict = acl.retrieve_with_verdict(candidates, context)
                admitted_ids = {r.record_id for r in verdict.admitted_records}
            else:
                admitted_ids = set()

            admitted_semantic = (
                best_semantic
                if best_semantic is not None
                and str(getattr(best_semantic, "id", "")) in admitted_ids
                else None
            )
            admitted_episodic = [
                record
                for record in (episodic_results or [])
                if str(getattr(record, "id", "")) in admitted_ids
            ]
            admitted_graph = None
            if graph_results is not None:
                admitted_nodes = [
                    node
                    for node_id, node in graph_node_records.items()
                    if node_id in admitted_ids
                ]
                admitted_node_ids = {str(getattr(n, "id", "")) for n in admitted_nodes}
                admitted_rels = [
                    rel
                    for rel in (getattr(graph_results, "relationships", []) or [])
                    if str(getattr(rel, "source_id", "")) in admitted_node_ids
                    and str(getattr(rel, "target_id", "")) in admitted_node_ids
                ]
                if admitted_nodes:
                    admitted_graph = graph_results.model_copy(
                        update={"nodes": admitted_nodes, "relationships": admitted_rels}
                    )
            salience = (
                admitted_semantic.salience_score if admitted_semantic is not None else 0.0
            )
            return MemoryQueryResult(
                similarity_score=salience,
                semantic_record=admitted_semantic,
                episodic_records=admitted_episodic,
                graph_context=admitted_graph,
            )
        except Exception as exc:  # fail closed: never leak ungated context
            logger.error(
                "Canonical retrieval gate failed; returning empty context (fail-closed): %s",
                exc,
            )
            return MemoryQueryResult(similarity_score=0.0)
# Backward compatibility alias
AzarkMemoryManager = MemoryManager
