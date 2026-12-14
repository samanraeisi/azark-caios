"""
AZARK OS — Neo4j Structural Graph Synchronizer & Subgraph Resolver (Roadmap Phase 7).
Synchronizes RoadMapOperator task DAGs, specialized agent assignments, and impacted code entities
into Neo4j, and provides bounded 1-hop subgraph provenance for UnifiedContextResolver.
Degrades gracefully without blocking execution if Neo4j is offline or unconfigured.
"""

from __future__ import annotations

import logging
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from core.memory.graph import Neo4jGraphMemory

logger = logging.getLogger("AZARK.Memory.GraphSync")

_ENV_PATH = Path(__file__).resolve().parents[2] / ".env"
if _ENV_PATH.exists():
    for _line in _ENV_PATH.read_text(encoding="utf-8").splitlines():
        _stripped = _line.strip()
        if _stripped and not _stripped.startswith("#") and "=" in _stripped:
            _k, _, _v = _stripped.partition("=")
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))


class GraphEntityRef(BaseModel):
    """Represents a file path, module, or AST symbol impacted by an operator step."""

    entity_id: str
    kind: str = "file"  # file | symbol | service | decision
    path_or_symbol: Optional[str] = None


class GraphStepSyncInput(BaseModel):
    """Input payload describing a single execution step within a task DAG."""

    step_id: str
    title: str
    tool_name: str = "noop"
    agent_id: str = "architect_agent"
    status: str = "PENDING"
    dependencies: List[str] = Field(default_factory=list)
    impacted_entities: List[GraphEntityRef] = Field(default_factory=list)
    patch_sha256: Optional[str] = None


class GraphTaskSyncInput(BaseModel):
    """Input payload describing a complete RoadMapOperator task graph."""

    task_id: str
    goal: str
    state: str = "PLANNING"
    steps: List[GraphStepSyncInput] = Field(default_factory=list)


class GraphSubgraphHit(BaseModel):
    """Structured 1-hop structural relationship retrieved from Neo4j."""

    entity_id: str
    entity_kind: str = "Entity"
    relation: str
    neighbor_id: str
    neighbor_label: str
    neighbor_title: str
    neighbor_status: str = "UNKNOWN"
    score: float = 0.82


class GraphMemorySync:
    """
    Coordinates structural graph writes and 1-hop context queries over Neo4jGraphMemory.
    Guarantees fail-safe degradation when Neo4j is unreachable.
    """

    def __init__(
        self,
        graph_memory: Optional[Neo4jGraphMemory] = None,
        uri: Optional[str] = None,
        user: Optional[str] = None,
        password: Optional[str] = None,
    ):
        resolved_uri = (
            uri
            or os.getenv("AZARK_NEO4J_URI")
            or os.getenv("NEO4J_URI")
            or "bolt://127.0.0.1:17687"
        )
        resolved_user = user or os.getenv("AZARK_NEO4J_USER") or os.getenv("NEO4J_USER") or "neo4j"
        resolved_password = (
            password
            or os.getenv("AZARK_NEO4J_PASSWORD")
            or os.getenv("NEO4J_PASSWORD")
            or ""
        )

        self._owns_memory = graph_memory is None
        self.graph = graph_memory or Neo4jGraphMemory(
            uri=resolved_uri,
            user=resolved_user,
            password=resolved_password,
        )
        self._schema_ready = False

    async def _ensure_ready(self) -> bool:
        """Lazily connects and verifies Neo4j constraints; returns False on connection failure."""
        try:
            if self.graph.driver is None:
                await self.graph.connect()
            if not self._schema_ready:
                await self.graph.init_schema()
                self._schema_ready = True
            return True
        except Exception as exc:
            logger.debug(f"Neo4j unavailable for GraphMemorySync (graceful degradation): {exc}")
            return False

    async def close(self) -> None:
        if self._owns_memory and self.graph.driver is not None:
            await self.graph.close()
            self._schema_ready = False

    async def sync_task_dag(self, task: GraphTaskSyncInput) -> Dict[str, Any]:
        """
        Upserts a Task, its Steps, dependency edges, Agent assignments, and impacted Entities.
        """
        if not await self._ensure_ready():
            return {"synced": False, "task_id": task.task_id, "reason": "neo4j_unavailable"}

        now_iso = datetime.now(timezone.utc).isoformat()
        entities_synced = 0

        try:
            await self.graph.execute_write(
                """
                MERGE (t:Task {id: $task_id})
                SET t.goal = $goal,
                    t.state = $state,
                    t.updated_at = $updated_at
                """,
                {
                    "task_id": task.task_id,
                    "goal": task.goal,
                    "state": task.state,
                    "updated_at": now_iso,
                },
            )

            for step in task.steps:
                await self.graph.execute_write(
                    """
                    MERGE (s:Step {id: $step_id})
                    SET s.title = $title,
                        s.tool_name = $tool_name,
                        s.status = $status,
                        s.patch_sha256 = $patch_sha256,
                        s.updated_at = $updated_at
                    WITH s
                    MATCH (t:Task {id: $task_id})
                    MERGE (t)-[:HAS_STEP]->(s)
                    WITH s
                    MERGE (a:Agent {id: $agent_id})
                    ON CREATE SET a.status = 'ACTIVE'
                    MERGE (a)-[:EXECUTED]->(s)
                    """,
                    {
                        "task_id": task.task_id,
                        "step_id": step.step_id,
                        "title": step.title,
                        "tool_name": step.tool_name,
                        "status": step.status,
                        "patch_sha256": step.patch_sha256,
                        "agent_id": step.agent_id,
                        "updated_at": now_iso,
                    },
                )

                for dep_id in step.dependencies:
                    await self.graph.execute_write(
                        """
                        MERGE (dep:Step {id: $dep_id})
                        MERGE (s:Step {id: $step_id})
                        MERGE (s)-[:DEPENDS_ON]->(dep)
                        """,
                        {"step_id": step.step_id, "dep_id": dep_id},
                    )

                for ent in step.impacted_entities:
                    entities_synced += 1
                    await self.graph.execute_write(
                        """
                        MERGE (e:Entity {id: $entity_id})
                        SET e.kind = $kind,
                            e.path_or_symbol = $path_or_symbol,
                            e.updated_at = $updated_at
                        WITH e
                        MATCH (s:Step {id: $step_id})
                        MERGE (s)-[:IMPACTS]->(e)
                        """,
                        {
                            "step_id": step.step_id,
                            "entity_id": ent.entity_id,
                            "kind": ent.kind,
                            "path_or_symbol": ent.path_or_symbol or ent.entity_id,
                            "updated_at": now_iso,
                        },
                    )

            return {
                "synced": True,
                "task_id": task.task_id,
                "steps_count": len(task.steps),
                "entities_count": entities_synced,
            }
        except Exception as exc:
            logger.warning(f"Failed to sync task DAG '{task.task_id}' to Neo4j: {exc}")
            return {"synced": False, "task_id": task.task_id, "reason": str(exc)}

    async def update_step_status(
        self,
        step_id: str,
        status: str,
        patch_sha256: Optional[str] = None,
    ) -> bool:
        """Updates execution status and optional patch fingerprint on a Step node."""
        if not await self._ensure_ready():
            return False

        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            await self.graph.execute_write(
                """
                MERGE (s:Step {id: $step_id})
                SET s.status = $status,
                    s.patch_sha256 = COALESCE($patch_sha256, s.patch_sha256),
                    s.updated_at = $updated_at
                """,
                {
                    "step_id": step_id,
                    "status": status,
                    "patch_sha256": patch_sha256,
                    "updated_at": now_iso,
                },
            )
            return True
        except Exception as exc:
            logger.warning(f"Failed to update Step '{step_id}' status in Neo4j: {exc}")
            return False

    async def mark_decision_stale(self, promotion_id: str, reason: str) -> int:
        """Marks a Decision node and directly dependent Steps as STALE on rollback."""
        if not await self._ensure_ready():
            return 0

        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            rows = await self.graph.execute_write(
                """
                MATCH (d:Decision {id: $promotion_id})
                SET d.status = 'STALE',
                    d.stale_reason = $reason,
                    d.updated_at = $updated_at
                WITH d
                OPTIONAL MATCH (s:Step)-[:RELIES_ON]->(d)
                SET s.status = 'STALE'
                RETURN count(s) AS affected_steps
                """,
                {
                    "promotion_id": promotion_id,
                    "reason": reason,
                    "updated_at": now_iso,
                },
            )
            if rows and isinstance(rows[0].get("affected_steps"), int):
                return int(rows[0]["affected_steps"])
            return 0
        except Exception as exc:
            logger.warning(f"Failed to mark Decision '{promotion_id}' stale in Neo4j: {exc}")
            return 0

    @staticmethod
    def _hub_damped_score(degree: int, base_score: float = 0.84) -> float:
        """Applies logarithmic hub damping so high-degree generic nodes do not flood planner context."""
        deg = max(1, int(degree or 1))
        if deg <= 1:
            return round(base_score, 4)
        damped = base_score / (1.0 + 0.35 * math.log1p(deg - 1))
        return round(max(0.25, damped), 4)

    async def resolve_related_subgraph(
        self,
        seed_entities: List[str],
        limit: int = 4,
        max_tokens: int = 800,
        exclude_stale: bool = True,
    ) -> List[GraphSubgraphHit]:
        """
        Executes a bounded, Hub-Damped 1-hop neighborhood lookup around candidate files, symbols, or tasks.
        Filters STALE nodes by default and enforces a strict token budget for UnifiedContextResolver.
        """
        cleaned_seeds = [s.strip().lower() for s in seed_entities if s and s.strip()]
        if not cleaned_seeds:
            return []

        if not await self._ensure_ready():
            return []

        safe_limit = max(1, min(limit, 10))
        candidate_limit = min(safe_limit * 3, 30)

        try:
            rows = await self.graph.execute_read(
                """
                MATCH (e:Entity)
                WHERE toLower(e.id) IN $seeds
                   OR toLower(COALESCE(e.path_or_symbol, '')) IN $seeds
                MATCH (neighbor)-[r]-(e)
                WHERE ($exclude_stale = false OR COALESCE(neighbor.status, neighbor.state, 'ACTIVE') <> 'STALE')
                RETURN e.id AS entity_id,
                       COALESCE(e.kind, 'Entity') AS entity_kind,
                       type(r) AS relation,
                       COALESCE(neighbor.id, 'unknown') AS neighbor_id,
                       head(labels(neighbor)) AS neighbor_label,
                       COALESCE(neighbor.title, neighbor.goal, neighbor.id, '') AS neighbor_title,
                       COALESCE(neighbor.status, neighbor.state, 'ACTIVE') AS neighbor_status,
                       COUNT { (neighbor)--() } AS neighbor_degree
                LIMIT $limit
                """,
                {
                    "seeds": cleaned_seeds[:12],
                    "limit": candidate_limit,
                    "exclude_stale": exclude_stale,
                },
            )

            scored_hits: List[GraphSubgraphHit] = []
            for row in rows:
                status = str(row.get("neighbor_status", "ACTIVE"))
                if exclude_stale and status.upper() == "STALE":
                    continue
                deg = int(row.get("neighbor_degree", 1) or 1)
                scored_hits.append(
                    GraphSubgraphHit(
                        entity_id=str(row.get("entity_id", "")),
                        entity_kind=str(row.get("entity_kind", "Entity")),
                        relation=str(row.get("relation", "RELATED_TO")),
                        neighbor_id=str(row.get("neighbor_id", "")),
                        neighbor_label=str(row.get("neighbor_label", "Node")),
                        neighbor_title=str(row.get("neighbor_title", "")),
                        neighbor_status=status,
                        score=self._hub_damped_score(deg),
                    )
                )

            scored_hits.sort(key=lambda h: h.score, reverse=True)

            budgeted: List[GraphSubgraphHit] = []
            used_tokens = 0
            for hit in scored_hits:
                triple_str = (
                    f"{hit.neighbor_label}:{hit.neighbor_id} ({hit.neighbor_title}) "
                    f"-[{hit.relation}]-> {hit.entity_kind}:{hit.entity_id}"
                )
                est_tokens = max(8, len(triple_str) // 4)
                if budgeted and (used_tokens + est_tokens) > max_tokens:
                    break
                budgeted.append(hit)
                used_tokens += est_tokens
                if len(budgeted) >= safe_limit:
                    break

            return budgeted
        except Exception as exc:
            logger.debug(f"Subgraph resolution degraded gracefully: {exc}")
            return []
