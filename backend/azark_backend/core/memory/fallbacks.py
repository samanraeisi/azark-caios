from __future__ import annotations

import logging
import math
import uuid
from collections import deque
from typing import Any, Dict, List, Optional, Sequence

from core.memory.schemas import (
    EpisodicRecord,
    GraphPathResult,
    NodeRecord,
    RelationshipRecord,
    SemanticRecord,
)

logger = logging.getLogger("InMemoryFallbacks")


def _vector_cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(float(x) * float(y) for x, y in zip(a, b))
    na = math.sqrt(sum(float(x) * float(x) for x in a))
    nb = math.sqrt(sum(float(y) * float(y) for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


class InMemoryEpisodicMemory:
    """In-process episodic event store used when PostgreSQL is not attached."""

    def __init__(self):
        self.records: List[EpisodicRecord] = []
        logger.info("Initialized InMemoryEpisodicMemory (local in-process mode)")

    async def connect(self) -> None:
        return None

    async def init_db(self) -> None:
        return None

    async def disconnect(self) -> None:
        return None

    async def store_event(self, record: EpisodicRecord) -> None:
        self.records.append(record)

    async def get_recent_timeline(self, agent_id: str, limit: int = 5) -> List[EpisodicRecord]:
        agent_recs = [r for r in self.records if r.agent_id == agent_id]
        agent_recs.sort(key=lambda x: getattr(x, "created_at", 0), reverse=True)
        return agent_recs[: max(1, int(limit))]

    async def get_recent_timeline_for_tenant(self, tenant_id: str, limit: int = 10) -> List[EpisodicRecord]:
        tenant_recs = [record for record in self.records if record.tenant_id == tenant_id]
        tenant_recs.sort(key=lambda record: record.created_at, reverse=True)
        return tenant_recs[: max(1, int(limit))]


class InMemorySemanticMemory:
    """In-process vector store computing real cosine similarity over upserted SemanticRecords."""

    def __init__(self):
        self._collections: Dict[str, List[SemanticRecord]] = {}
        logger.info("Initialized InMemorySemanticMemory (real cosine vector search)")

    async def init_collection(self, collection_name: str, vector_size: int = 1536) -> None:
        self._collections.setdefault(collection_name, [])

    async def disconnect(self) -> None:
        return None

    async def upsert_memory(
        self,
        collection_name: str,
        agent_id: str,
        vector: List[float],
        payload: Dict[str, Any],
    ) -> str:
        rec = SemanticRecord(
            id=uuid.uuid4(),
            agent_id=agent_id,
            vector=[float(v) for v in vector],
            payload=dict(payload or {}),
            salience_score=0.0,
        )
        self._collections.setdefault(collection_name, []).append(rec)
        return str(rec.id)

    async def search_similar(
        self,
        collection_name: str = "",
        query_vector: Optional[List[float]] = None,
        agent_id: str = "azark-dev-01",
        limit: int = 1,
        score_threshold: float = 0.0,
        **kwargs: Any,
    ) -> List[SemanticRecord]:
        items = self._collections.get(collection_name, [])
        if not items:
            return []

        q_vec = list(query_vector or [])
        scored: List[SemanticRecord] = []
        for rec in items:
            if agent_id and rec.agent_id != agent_id:
                continue
            sim = _vector_cosine(q_vec, rec.vector) if q_vec and rec.vector else 0.0
            if sim < score_threshold:
                continue
            scored.append(
                rec.model_copy(update={"salience_score": round(float(sim), 6)})
            )

        scored.sort(key=lambda r: r.salience_score, reverse=True)
        return scored[: max(1, int(limit))]


class InMemoryGraphMemory:
    """In-process directed property graph supporting node/edge upserts and BFS subgraph extraction."""

    def __init__(self):
        self._nodes: Dict[str, NodeRecord] = {}
        self._relationships: List[RelationshipRecord] = []
        logger.info("Initialized InMemoryGraphMemory (real in-process property graph)")

    async def connect(self) -> None:
        return None

    async def init_schema(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def upsert_node(self, node: NodeRecord) -> None:
        self._nodes[node.id] = node

    async def upsert_relationship(self, rel: RelationshipRecord) -> None:
        for idx, existing in enumerate(self._relationships):
            if (
                existing.source_id == rel.source_id
                and existing.target_id == rel.target_id
                and existing.relation_type == rel.relation_type
            ):
                self._relationships[idx] = rel
                return
        self._relationships.append(rel)

    async def get_entity_subgraph(
        self,
        entity_id: str,
        depth: int = 2,
        limit: int = 20,
    ) -> Optional[GraphPathResult]:
        if entity_id not in self._nodes:
            return None

        visited_nodes: Dict[str, NodeRecord] = {entity_id: self._nodes[entity_id]}
        collected_rels: List[RelationshipRecord] = []
        seen_rels = set()
        queue: deque[tuple[str, int]] = deque([(entity_id, 0)])

        while queue and len(visited_nodes) < max(1, int(limit)):
            curr_id, curr_depth = queue.popleft()
            if curr_depth >= max(0, int(depth)):
                continue
            for rel in self._relationships:
                neighbor = None
                if rel.source_id == curr_id:
                    neighbor = rel.target_id
                elif rel.target_id == curr_id:
                    neighbor = rel.source_id
                if neighbor is None:
                    continue
                rel_key = (rel.source_id, rel.target_id, rel.relation_type)
                if rel_key not in seen_rels:
                    seen_rels.add(rel_key)
                    collected_rels.append(rel)
                if neighbor in self._nodes and neighbor not in visited_nodes:
                    visited_nodes[neighbor] = self._nodes[neighbor]
                    queue.append((neighbor, curr_depth + 1))

        return GraphPathResult(
            nodes=list(visited_nodes.values()),
            relationships=collected_rels,
        )
