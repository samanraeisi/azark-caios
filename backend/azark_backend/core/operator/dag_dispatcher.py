"""
AZARK OS — Multi-Agent Topological Wave DAG Dispatcher (Roadmap Phase 9).
Partitions ValidatedTaskPlan steps into dependency-ordered waves, routes each step
to its specialized domain agent, executes independent read-only steps concurrently,
enforces fail-closed PolicyGate pauses, and synchronizes live node states to Neo4j.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from uuid import uuid4

from pydantic import BaseModel, Field

from core.agents.specialized_roster import route_step_to_agent
from core.memory.graph_sync import (
    GraphEntityRef,
    GraphMemorySync,
    GraphStepSyncInput,
    GraphTaskSyncInput,
)
from core.operator.models import ValidatedActionStep, ValidatedTaskPlan
from core.tools.registry import ToolRegistry

logger = logging.getLogger("AZARK.Operator.DagDispatcher")


class DispatchedDagNode(BaseModel):
    """Runtime representation of a single DAG step bound to a specialized agent."""

    id: str
    name: str
    action: str
    agent_id: str
    risk_level: str = "LOW"
    requires_human_approval: bool = False
    wave_index: int = 0
    dependencies: List[str] = Field(default_factory=list)
    status: str = "PENDING"
    impacted_entities: List[str] = Field(default_factory=list)


class ActiveDagPlanSnapshot(BaseModel):
    """Live DAG snapshot consumable by /api/v1/dag/active and TaskGraphConsole."""

    plan_id: str
    task_id: str
    version: int = 1
    goal: str
    status: str = "EXECUTING"
    created_at: str
    updated_at: str
    steps: List[DispatchedDagNode] = Field(default_factory=list)


_LATEST_DAG_SNAPSHOT: Optional[ActiveDagPlanSnapshot] = None


def set_latest_dag_snapshot(snapshot: ActiveDagPlanSnapshot) -> None:
    """Updates the process-wide latest live DAG snapshot for telemetry consumers."""
    global _LATEST_DAG_SNAPSHOT
    _LATEST_DAG_SNAPSHOT = snapshot


def get_latest_dag_snapshot() -> Optional[ActiveDagPlanSnapshot]:
    """Returns the most recent live DAG execution snapshot if available."""
    return _LATEST_DAG_SNAPSHOT


def extract_step_entities(step: ValidatedActionStep) -> List[GraphEntityRef]:
    """Extracts candidate file paths or technical symbols from step arguments for Neo4j linking."""
    refs: List[GraphEntityRef] = []
    seen: set[str] = set()
    args = step.arguments if isinstance(step.arguments, dict) else {}

    for key in ("file_path", "target_path", "subpath"):
        val = args.get(key)
        if isinstance(val, str) and val.strip() and val.strip() not in seen:
            clean = val.strip()
            seen.add(clean)
            refs.append(GraphEntityRef(entity_id=clean, kind="file", path_or_symbol=clean))

    query_val = args.get("query")
    if isinstance(query_val, str) and query_val.strip() and len(query_val.strip()) <= 80:
        clean_q = query_val.strip()
        if clean_q not in seen:
            seen.add(clean_q)
            refs.append(GraphEntityRef(entity_id=clean_q, kind="symbol", path_or_symbol=clean_q))

    return refs


def build_dag_snapshot(
    *,
    task_id: str,
    goal: str,
    plan: ValidatedTaskPlan,
    existing_outputs: Optional[Dict[str, Any]] = None,
) -> ActiveDagPlanSnapshot:
    """
    Constructs a dependency-linked multi-agent DAG snapshot from a ValidatedTaskPlan.
    - Read-only diagnostic steps without prior write dependencies form Wave 0.
    - Patch application depends on patch proposal when both exist.
    - Verification steps (bounded_pytest_run) depend on preceding patch/write steps.
    """
    now_iso = datetime.now(timezone.utc).isoformat()
    outputs = existing_outputs or {}

    propose_ids: List[str] = [
        s.step_id for s in plan.approved_steps if s.tool_name == "sandbox_propose_patch"
    ]
    mutation_ids: List[str] = [
        s.step_id
        for s in plan.approved_steps
        if s.tool_name in {"sandbox_propose_patch", "sandbox_apply_patch"}
    ]

    raw_nodes: List[DispatchedDagNode] = []
    for step in plan.approved_steps:
        deps: List[str] = []
        if step.tool_name == "sandbox_apply_patch" and propose_ids:
            deps.extend([pid for pid in propose_ids if pid != step.step_id])
        elif step.tool_name == "bounded_pytest_run" and mutation_ids:
            deps.extend([mid for mid in mutation_ids if mid != step.step_id])

        prior_out = outputs.get(step.tool_name)
        initial_status = "PENDING"
        if isinstance(prior_out, dict):
            initial_status = "COMPLETED" if prior_out.get("success") else "FAILED"

        entities = extract_step_entities(step)
        raw_nodes.append(
            DispatchedDagNode(
                id=step.step_id,
                name=step.tool_name,
                action=step.rationale or f"Execute {step.tool_name}",
                agent_id=route_step_to_agent(step.tool_name, step.risk_level),
                risk_level=step.risk_level,
                requires_human_approval=step.requires_human_approval,
                dependencies=deps,
                status=initial_status,
                impacted_entities=[e.entity_id for e in entities],
            )
        )

    waves = compute_execution_waves(raw_nodes)
    for w_idx, wave in enumerate(waves):
        for node in wave:
            node.wave_index = w_idx

    return ActiveDagPlanSnapshot(
        plan_id=f"dag-{task_id}",
        task_id=task_id,
        version=1,
        goal=goal,
        status="EXECUTING",
        created_at=now_iso,
        updated_at=now_iso,
        steps=raw_nodes,
    )


def compute_execution_waves(nodes: List[DispatchedDagNode]) -> List[List[DispatchedDagNode]]:
    """
    Partitions DAG nodes into topological waves so independent steps run concurrently.
    Includes cycle-safe fallback ordering if malformed edges are encountered.
    """
    if not nodes:
        return []

    by_id = {n.id: n for n in nodes}
    remaining = {n.id for n in nodes}
    completed: set[str] = set()
    waves: List[List[DispatchedDagNode]] = []

    while remaining:
        ready = [
            by_id[nid]
            for nid in [n.id for n in nodes if n.id in remaining]
            if all(dep not in by_id or dep in completed for dep in by_id[nid].dependencies)
        ]
        if not ready:
            # Cycle-safe deterministic fallback: drain remaining in original order
            ready = [by_id[nid] for nid in [n.id for n in nodes if n.id in remaining]]

        waves.append(ready)
        for node in ready:
            remaining.remove(node.id)
            completed.add(node.id)

    return waves


class MultiAgentDagDispatcher:
    """
    Executes topological waves across specialized agent assignments with concurrent
    read-only step execution, Neo4j graph persistence, and fail-closed PolicyGate pauses.
    """

    def __init__(
        self,
        tool_registry: ToolRegistry,
        graph_sync: Optional[GraphMemorySync] = None,
    ):
        self.tool_registry = tool_registry
        self.graph_sync = graph_sync or GraphMemorySync()

    @staticmethod
    def _broadcast_node_update(task_id: str, node: DispatchedDagNode) -> None:
        try:
            from core.communication.ws_manager import ws_manager

            ws_manager.broadcast_sync(
                {
                    "eventId": str(uuid4()),
                    "eventType": "operator.dag.node_updated",
                    "schemaVersion": "1.0",
                    "occurredAt": datetime.now(timezone.utc).isoformat(),
                    "source": "operator.dag_dispatcher",
                    "payload": {
                        "task_id": task_id,
                        "step_id": node.id,
                        "tool_name": node.name,
                        "agent_id": node.agent_id,
                        "wave_index": node.wave_index,
                        "status": node.status,
                    },
                }
            )
        except Exception:
            pass

    async def sync_snapshot_to_neo4j(
        self,
        snapshot: ActiveDagPlanSnapshot,
        plan: ValidatedTaskPlan,
    ) -> Dict[str, Any]:
        """Persists the full multi-agent DAG topology into Neo4j."""
        step_lookup = {s.step_id: s for s in plan.approved_steps}
        graph_steps: List[GraphStepSyncInput] = []

        for node in snapshot.steps:
            raw_step = step_lookup.get(node.id)
            entities = extract_step_entities(raw_step) if raw_step else []
            graph_steps.append(
                GraphStepSyncInput(
                    step_id=node.id,
                    title=node.action,
                    tool_name=node.name,
                    agent_id=node.agent_id,
                    status=node.status,
                    dependencies=list(node.dependencies),
                    impacted_entities=entities,
                )
            )

        return await self.graph_sync.sync_task_dag(
            GraphTaskSyncInput(
                task_id=snapshot.task_id,
                goal=snapshot.goal,
                state=snapshot.status,
                steps=graph_steps,
            )
        )

    async def dispatch_plan(
        self,
        *,
        task_id: str,
        goal: str,
        plan: ValidatedTaskPlan,
        step_outputs: Dict[str, Any],
        progress_cb: Optional[Callable[[str, str], None]] = None,
    ) -> Tuple[ActiveDagPlanSnapshot, Optional[ValidatedActionStep], Optional[str]]:
        """
        Executes topological waves until completion, failure, or PolicyGate pause.
        Returns: (updated_snapshot, paused_step_or_None, failure_reason_or_None)
        """
        snapshot = build_dag_snapshot(
            task_id=task_id,
            goal=goal,
            plan=plan,
            existing_outputs=step_outputs,
        )
        set_latest_dag_snapshot(snapshot)
        await self.sync_snapshot_to_neo4j(snapshot, plan)

        step_by_id = {s.step_id: s for s in plan.approved_steps}
        waves_by_idx: Dict[int, List[DispatchedDagNode]] = {}
        for node in snapshot.steps:
            waves_by_idx.setdefault(node.wave_index, []).append(node)
        waves = [waves_by_idx[idx] for idx in sorted(waves_by_idx)]

        for wave in waves:
            # 1. Check fail-closed PolicyGate boundary before executing any approval-gated step
            for node in wave:
                if node.status == "COMPLETED":
                    continue
                step = step_by_id[node.id]
                if step.requires_human_approval:
                    if step.tool_name == "sandbox_apply_patch":
                        prop_out = step_outputs.get("sandbox_propose_patch") or {}
                        prop_data = prop_out.get("data") if isinstance(prop_out, dict) else None
                        if isinstance(prop_data, dict) and prop_data.get("patch_sha256"):
                            step.arguments["expected_patch_sha256"] = prop_data["patch_sha256"]
                            if prop_data.get("file_path"):
                                step.arguments.setdefault("file_path", prop_data["file_path"])

                    node.status = "PAUSED_FOR_APPROVAL"
                    snapshot.status = "PAUSED_FOR_APPROVAL"
                    snapshot.updated_at = datetime.now(timezone.utc).isoformat()
                    set_latest_dag_snapshot(snapshot)
                    await self.graph_sync.update_step_status(node.id, "PAUSED_FOR_APPROVAL")
                    self._broadcast_node_update(task_id, node)
                    return snapshot, step, None

            # 2. Execute all non-approval steps in the current wave concurrently
            pending_in_wave = [n for n in wave if n.status != "COMPLETED"]
            if not pending_in_wave:
                continue

            for node in pending_in_wave:
                node.status = "EXECUTING"
                self._broadcast_node_update(task_id, node)
                if progress_cb:
                    progress_cb(
                        "TOOL",
                        f"[{node.agent_id}] Executing wave {node.wave_index}: {node.name}",
                    )
            snapshot.updated_at = datetime.now(timezone.utc).isoformat()
            set_latest_dag_snapshot(snapshot)

            async def _run_single(n: DispatchedDagNode):
                st = step_by_id[n.id]
                res = await asyncio.to_thread(
                    self.tool_registry.execute_tool,
                    st.tool_name,
                    **st.arguments,
                )
                return n, st, res

            results = await asyncio.gather(*[_run_single(n) for n in pending_in_wave])

            graph_updates = []
            first_failure: Optional[str] = None
            for node, step, res in results:
                step_outputs[step.tool_name] = {
                    "success": res.success,
                    "evidence": res.evidence,
                    "data": res.data,
                    "error_message": res.error_message,
                    "agent_id": node.agent_id,
                    "wave_index": node.wave_index,
                }
                patch_sha = (
                    res.data.get("patch_sha256")
                    if isinstance(res.data, dict)
                    else None
                )
                if res.success:
                    node.status = "COMPLETED"
                    graph_updates.append(
                        self.graph_sync.update_step_status(
                            node.id,
                            "COMPLETED",
                            patch_sha256=patch_sha,
                        )
                    )
                    self._broadcast_node_update(task_id, node)
                else:
                    node.status = "FAILED"
                    graph_updates.append(self.graph_sync.update_step_status(node.id, "FAILED"))
                    self._broadcast_node_update(task_id, node)
                    if first_failure is None:
                        first_failure = res.error_message or f"Step '{step.tool_name}' failed."

            if graph_updates:
                await asyncio.gather(*graph_updates)

            if first_failure is not None:
                snapshot.status = "FAILED"
                snapshot.updated_at = datetime.now(timezone.utc).isoformat()
                set_latest_dag_snapshot(snapshot)
                return snapshot, None, first_failure

        snapshot.status = "COMPLETED"
        snapshot.updated_at = datetime.now(timezone.utc).isoformat()
        set_latest_dag_snapshot(snapshot)
        return snapshot, None, None
