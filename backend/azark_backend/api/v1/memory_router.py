"""
AZARK OS - Tri-Hybrid Memory Management & Telemetry Router (AG09-03).
Exposes truthful live runtime telemetry and persistence operations for
Semantic (Qdrant), Knowledge Graph (Neo4j), Episodic (PostgreSQL), and /dev/shm IPC.
"""
import asyncio
import inspect
import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from core.memory.bitemporal import BiTemporalMemoryStore, RetrievalACL
from core.memory.schemas import EpisodicRecord
from core.security.api_auth import AuthPrincipal, Role, get_runtime_tenant_id, require_role
from core.security.redaction import redact_sensitive_data, redact_string

logger = logging.getLogger("AZARK.API.Memory")

router = APIRouter(prefix="/api/v1/memory", tags=["Tri-Hybrid Memory"])

QDRANT_BASE_URL = os.getenv("QDRANT_URL", "http://127.0.0.1:16333").rstrip("/")
DEFAULT_SEMANTIC_COLLECTIONS = ("azark_agent_memory", "azark_offline_knowledge")


class MemoryInjectRequest(BaseModel):
    type: str = Field(..., description="SEMANTIC_VECTOR | KNOWLEDGE_GRAPH | EPISODIC_FACT")
    subject: str = Field(..., min_length=2)
    content: str = Field(..., min_length=2)
    agent_id: Optional[str] = Field(default=None, min_length=1, max_length=128)
    importance_score: float = Field(default=0.0, ge=0.0, le=1.0)
    sensitivity: Literal["public_reference", "internal", "personal", "restricted"] = "internal"
    metadata: Dict[str, Any] = Field(default_factory=dict)


class MemoryQueryRequest(BaseModel):
    query: str
    limit: int = 10
    memory_type: Optional[str] = None
    include_audit: bool = False


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


_SENSITIVITY_DATA_CLASS = {
    "public_reference": "D0",
    "internal": "D1",
    "personal": "D2",
    "restricted": "D3",
}
_ACL_PROVENANCE_KEYS = {
    "tenant_id",
    "project_scope",
    "agent_id",
    "principal_id",
    "sensitivity",
    "data_class",
    "trust_tier",
    "status",
    "expired_at",
}


def _acl_data_class(item: Dict[str, Any]) -> str:
    raw_class = str(item.get("data_class") or "").strip().upper()
    if raw_class in {"D0", "D1", "D2", "D3"}:
        return raw_class
    return _SENSITIVITY_DATA_CLASS.get(
        str(item.get("sensitivity") or "").strip().lower(), "D3"
    )


def _acl_trust_tier(item: Dict[str, Any]) -> str:
    raw = str(item.get("trust_tier") or "").strip().upper()
    return raw if raw in {"OWNER_VERIFIED", "EXTERNAL_UNTRUSTED"} else "EXTERNAL_UNTRUSTED"


def _acl_status(item: Dict[str, Any]) -> str:
    raw = item.get("status")
    if raw is None:
        return "active"
    normalized = str(raw).strip().lower()
    return normalized if normalized in {"active", "quarantined", "deleted"} else "quarantined"


def _normalize_scoped_agent(value: Any, owner_id: str) -> str:
    agent_id = str(value or "").strip()
    prefix = f"{owner_id}:" if owner_id else ""
    if prefix and agent_id.startswith(prefix):
        return agent_id[len(prefix) :]
    return agent_id


def _acl_record_from_item(item: Dict[str, Any], record_id: str):
    """Convert a retrieved result dict into a canonical ACL MemoryRecord.

    Provenance comes from the per-source properties attached when the item
    was fetched (tenant/project/agent/trust/class/status). Missing agent or
    owner provenance yields empty strings that can never match the caller
    context, so unverifiable items are blocked fail-closed.
    """
    from core.memory.retrieval_acl import MemoryRecord

    owner_id = str(item.get("tenant_id") or "")
    expired_at = None
    raw_expired = item.get("expired_at")
    if raw_expired:
        try:
            expired_at = datetime.fromisoformat(str(raw_expired))
        except ValueError:
            expired_at = datetime(1970, 1, 1, tzinfo=timezone.utc)
    return MemoryRecord(
        record_id=record_id,
        content=str(item.get("content") or ""),
        owner_id=owner_id,
        project_scope=str(item.get("project_scope") or owner_id),
        agent_id=_normalize_scoped_agent(
            item.get("agent_id") or item.get("principal_id"), owner_id
        ),
        source_origin=str(item.get("store") or "retrieved"),
        trust_tier=_acl_trust_tier(item),  # type: ignore[arg-type]
        data_class=_acl_data_class(item),  # type: ignore[arg-type]
        subject=str(item.get("subject") or ""),
        status=_acl_status(item),  # type: ignore[arg-type]
        expired_at=expired_at,
    )


def _apply_canonical_retrieval_gate(
    results: List[Dict[str, Any]],
    *,
    tenant_id: str,
    caller_agent: str,
    limit: int,
) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Funnel every retrieved item through RetrievalACL + A-MemGuard.

    Fail-closed: any gate error admits nothing. Returns the admitted items
    (provenance keys stripped, original shape preserved) plus non-leaking
    audit counts (counts/codes only, never record content).
    """
    try:
        from core.memory.retrieval_acl import (
            MemoryAccessContext,
            RetrievalACL,
        )

        effective_limit = max(1, min(int(limit or 0), 50))
        owner_scope = str(tenant_id or "local")
        records = []
        items_by_record_id: Dict[str, Dict[str, Any]] = {}
        seen_ids: set = set()
        for idx, item in enumerate(results):
            base_id = str(item.get("id") or f"mem-{idx}")
            record_id = base_id if base_id not in seen_ids else f"{base_id}-{idx}"
            seen_ids.add(record_id)
            records.append(_acl_record_from_item(item, record_id))
            items_by_record_id[record_id] = item

        acl = RetrievalACL(hard_top_k_ceiling=max(5, effective_limit))
        context = MemoryAccessContext(
            owner_id=owner_scope,
            project_scope=owner_scope,
            agent_id=_normalize_scoped_agent(caller_agent, owner_scope) or "local",
            allowed_trust_tiers=("OWNER_VERIFIED", "EXTERNAL_UNTRUSTED"),
            max_data_class="D2",
            top_k=effective_limit,
        )
        verdict = acl.retrieve_with_verdict(records, context)
        admitted = [
            {
                key: value
                for key, value in items_by_record_id[rec.record_id].items()
                if key not in _ACL_PROVENANCE_KEYS
            }
            for rec in verdict.admitted_records
        ]
        audit = {
            "candidate_count": len(results),
            "admitted_count": len(admitted),
            "blocked_count": max(
                0, len(results) - len(admitted) - len(verdict.quarantined_records)
            ),
            "quarantined_count": len(verdict.quarantined_records),
            "consensus_score": float(verdict.consensus_score),
            "attack_indicators": list(verdict.attack_indicators),
        }
        return admitted, audit
    except Exception as exc:  # fail closed: never fall back to ungated results
        logger.warning("Canonical retrieval gate failed closed: %s", exc)
        return [], {
            "candidate_count": len(results),
            "admitted_count": 0,
            "blocked_count": len(results),
            "quarantined_count": 0,
            "error": type(exc).__name__,
        }


async def _fetch_qdrant_live(limit: int = 8, tenant_id: str = "local") -> Dict[str, Any]:
    """Query live Qdrant REST API for real vector counts and recent points."""
    total_points = 0
    items: List[Dict[str, Any]] = []
    online = False
    active_collection = DEFAULT_SEMANTIC_COLLECTIONS[0]

    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            col_resp = await client.get(f"{QDRANT_BASE_URL}/collections")
            if col_resp.status_code != 200:
                return {"online": False, "count": 0, "collection": active_collection, "items": []}

            online = True
            collections = [
                c.get("name")
                for c in col_resp.json().get("result", {}).get("collections", [])
                if isinstance(c, dict) and c.get("name")
            ]
            ordered = [c for c in DEFAULT_SEMANTIC_COLLECTIONS if c in collections] + [
                c for c in collections if c not in DEFAULT_SEMANTIC_COLLECTIONS
            ]
            if ordered:
                active_collection = ordered[0]

            tenant_filter = {
                "must": [
                    {
                        "key": "tenant_id",
                        "match": {"value": tenant_id},
                    }
                ]
            }
            for col_name in ordered[:3]:
                count_resp = await client.post(
                    f"{QDRANT_BASE_URL}/collections/{col_name}/points/count",
                    json={"filter": tenant_filter, "exact": True},
                )
                if count_resp.status_code == 200:
                    pts = count_resp.json().get("result", {}).get("count")
                    if isinstance(pts, int):
                        total_points += pts

                if len(items) < limit:
                    scroll_resp = await client.post(
                        f"{QDRANT_BASE_URL}/collections/{col_name}/points/scroll",
                        json={
                            "limit": max(1, limit - len(items)),
                            "with_payload": True,
                            "with_vector": False,
                            "filter": tenant_filter,
                        },
                    )
                    if scroll_resp.status_code == 200:
                        points = scroll_resp.json().get("result", {}).get("points", [])
                        for pt in points:
                            payload = pt.get("payload") or {}
                            subject = redact_string(str(
                                payload.get("subject")
                                or payload.get("title")
                                or payload.get("source")
                                or payload.get("file_path")
                                or f"Vector {str(pt.get('id', ''))[:8]}"
                            ))
                            content = redact_string(str(
                                payload.get("content")
                                or payload.get("text")
                                or payload.get("excerpt")
                                or payload
                            )[:600])
                            updated = str(
                                payload.get("promoted_at")
                                or payload.get("updated_at")
                                or payload.get("created_at")
                                or _iso_now()
                            )
                            items.append(
                                {
                                    "id": f"qdrant-{str(pt.get('id', ''))[:10]}",
                                    "type": "SEMANTIC_VECTOR",
                                    "store": f"Qdrant ({col_name})",
                                    "subject": subject,
                                    "content": content,
                                    "similarity": 1.0,
                                    "updatedAt": updated,
                                }
                            )
    except Exception as exc:
        logger.debug("Qdrant live overview probe degraded: %s", exc)

    return {
        "online": online,
        "count": total_points,
        "collection": active_collection,
        "items": items,
    }


async def _fetch_neo4j_live(mem_mgr: Any, limit: int = 6, tenant_id: str = "local") -> Dict[str, Any]:
    """Query live Neo4j graph store for real entity counts and recent nodes."""
    if not mem_mgr or not hasattr(mem_mgr, "graph") or not hasattr(mem_mgr.graph, "execute_read"):
        return {"online": False, "count": 0, "items": []}

    try:
        cnt_rows = await mem_mgr.graph.execute_read(
            "MATCH (n) WHERE coalesce(n.tenant_id, 'local') = $tenant_id RETURN count(n) AS cnt",
            {"tenant_id": tenant_id},
        )
        total_nodes = int(cnt_rows[0].get("cnt", 0)) if cnt_rows else 0

        rows = await mem_mgr.graph.execute_read(
            """
            MATCH (n)
            WHERE coalesce(n.tenant_id, 'local') = $tenant_id
            RETURN
              labels(n) AS labels,
              coalesce(n.id, elementId(n)) AS nid,
              coalesce(n.name, n.title, n.subject, n.tool_name, n.id, 'Node') AS subject,
              coalesce(n.content, n.description, n.summary, n.instruction, n.status, '') AS content,
              coalesce(n.updated_at, n.created_at, '') AS updated_at
            LIMIT $lim
            """,
            {"lim": limit, "tenant_id": tenant_id},
        )
        items: List[Dict[str, Any]] = []
        for row in rows:
            labels = row.get("labels") or []
            label_tag = ":".join(str(x) for x in labels) if labels else "Node"
            nid = str(row.get("nid") or uuid.uuid4().hex[:8])
            subject = redact_string(str(row.get("subject") or nid))
            content = redact_string(str(row.get("content") or f"({label_tag} id={nid})")[:600])
            updated = str(row.get("updated_at") or _iso_now())
            items.append(
                {
                    "id": f"neo4j-{nid[:12]}",
                    "type": "KNOWLEDGE_GRAPH",
                    "store": f"Neo4j ({label_tag})",
                    "subject": subject,
                    "content": content,
                    "similarity": 1.0,
                    "updatedAt": updated,
                }
            )
        return {"online": True, "count": total_nodes, "items": items}
    except Exception as exc:
        logger.debug("Neo4j live overview probe degraded: %s", exc)
        return {"online": False, "count": 0, "items": []}


async def _fetch_episodic_live(mem_mgr: Any, limit: int = 6, tenant_id: str = "local") -> Dict[str, Any]:
    """Query live PostgreSQL episodic timeline for real persisted events."""
    if (
        not mem_mgr
        or not hasattr(mem_mgr, "episodic")
        or not hasattr(mem_mgr.episodic, "get_recent_timeline_for_tenant")
    ):
        return {"online": False, "count": 0, "items": []}

    try:
        records = await mem_mgr.episodic.get_recent_timeline_for_tenant(tenant_id=tenant_id, limit=limit)
        items: List[Dict[str, Any]] = []
        for idx, rec in enumerate(records or []):
            rec_id = getattr(rec, "id", None) or f"epi-{idx}"
            ev_type = str(getattr(rec, "event_type", "episodic_event"))
            content = redact_string(str(getattr(rec, "content", ""))[:600])
            created = getattr(rec, "created_at", None)
            ts = created.isoformat() if hasattr(created, "isoformat") else str(created or _iso_now())
            meta = getattr(rec, "metadata", None) or {}
            subject = redact_string(str(meta.get("subject") or ev_type))
            rec_tenant = str(getattr(rec, "tenant_id", "") or meta.get("tenant_id") or tenant_id)
            items.append(
                {
                    "id": f"pg-{str(rec_id)[:10]}",
                    "type": "EPISODIC_FACT",
                    "store": "PostgreSQL Episodic",
                    "subject": subject,
                    "content": content,
                    "similarity": float(getattr(rec, "importance_score", 0.0) or 0.0),
                    "updatedAt": ts,
                    # Canonical ACL provenance (stripped from /query responses;
                    # retained on overview items as additive metadata).
                    "tenant_id": rec_tenant,
                    "project_scope": str(meta.get("project_scope") or rec_tenant),
                    "agent_id": str(getattr(rec, "agent_id", "") or ""),
                    "principal_id": str(meta.get("principal_id") or ""),
                    "sensitivity": str(getattr(rec, "sensitivity", "") or meta.get("sensitivity") or ""),
                    "trust_tier": "OWNER_VERIFIED",
                    "status": str(meta.get("status") or "active"),
                    "expired_at": str(meta.get("expired_at") or ""),
                }
            )
        return {"online": True, "count": len(items), "items": items}
    except Exception as exc:
        logger.debug("PostgreSQL episodic live probe degraded: %s", exc)
        return {"online": False, "count": 0, "items": []}


@router.get("/overview")
async def get_memory_overview(
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Returns truthful live telemetry and records from Qdrant, Neo4j, PostgreSQL, and /dev/shm."""
    nexus = getattr(request.app.state, "nexus", None)
    mem_mgr = getattr(nexus, "memory_manager", None) if nexus else None
    tenant_id = _principal.tenant_id or get_runtime_tenant_id()

    qdrant_res, neo4j_res, episodic_res = await asyncio.gather(
        _fetch_qdrant_live(limit=8, tenant_id=tenant_id),
        _fetch_neo4j_live(mem_mgr, limit=6, tenant_id=tenant_id),
        _fetch_episodic_live(mem_mgr, limit=6, tenant_id=tenant_id),
    )

    semantic_mode = "qdrant_cluster" if qdrant_res["online"] else "offline"
    graph_mode = "neo4j_cluster" if neo4j_res["online"] else "offline"
    episodic_mode = "postgresql_persistent" if episodic_res["online"] else "offline"

    shm_available = os.path.exists("/dev/shm")
    shm_status = "HEALTHY" if shm_available else "DEGRADED"

    recent_memories = qdrant_res["items"] + neo4j_res["items"] + episodic_res["items"]

    return {
        "status": "online" if (qdrant_res["online"] or neo4j_res["online"] or episodic_res["online"]) else "degraded",
        "timestamp": _iso_now(),
        "subsystems": {
            "semantic": {
                "mode": semantic_mode,
                "collection": qdrant_res["collection"],
                "vector_count": qdrant_res["count"],
                "status": "HEALTHY" if qdrant_res["online"] else "DEGRADED",
            },
            "graph": {
                "mode": graph_mode,
                "nodes_count": neo4j_res["count"],
                "status": "HEALTHY" if neo4j_res["online"] else "DEGRADED",
            },
            "episodic": {
                "mode": episodic_mode,
                "records_count": episodic_res["count"],
                "status": "HEALTHY" if episodic_res["online"] else "DEGRADED",
            },
            "shm_bridge": {
                "path": "/dev/shm",
                "status": shm_status,
                "zero_copy_ipc": shm_available,
            },
        },
        "recent_memories": recent_memories,
    }


@router.post("/inject")
async def inject_knowledge_node(
    payload: MemoryInjectRequest,
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """Persists a new knowledge node directly into Qdrant, Neo4j, or PostgreSQL."""
    valid_types = {"SEMANTIC_VECTOR", "KNOWLEDGE_GRAPH", "EPISODIC_FACT"}
    if payload.type not in valid_types:
        raise HTTPException(status_code=400, detail=f"Invalid memory type. Must be one of {valid_types}")
    if payload.type == "SEMANTIC_VECTOR" and payload.sensitivity not in {"public_reference", "internal"}:
        raise HTTPException(
            status_code=403,
            detail="This sensitivity level is not eligible for persistent memory promotion.",
        )

    nexus = getattr(request.app.state, "nexus", None)
    mem_mgr = getattr(nexus, "memory_manager", None) if nexus else None
    now_iso = _iso_now()
    node_id = f"mem-{uuid.uuid4().hex[:8]}"
    tenant_id = _principal.tenant_id or get_runtime_tenant_id()
    principal_id = _principal.principal_id or _principal.actor
    agent_id = f"{tenant_id}:{payload.agent_id or principal_id}"
    safe_subject = redact_string(payload.subject.strip())
    safe_content = redact_string(payload.content.strip())
    safe_metadata = redact_sensitive_data(payload.metadata)
    safe_metadata.update(
        {
            "tenant_id": tenant_id,
            "principal_id": principal_id,
            "sensitivity": payload.sensitivity,
        }
    )

    if payload.type == "SEMANTIC_VECTOR":
        from core.memory.promoter import ControlledMemoryPromoter

        try:
            promoter = ControlledMemoryPromoter()
            rec = await promoter.promote(
                subject=safe_subject,
                content=safe_content,
                target_tier="SEMANTIC_VECTOR",
                source_type="memory_explorer_inject",
                source_ref=agent_id,
                sensitivity=payload.sensitivity,
                promoted_by=principal_id,
                agent_id=agent_id,
                tenant_id=tenant_id,
            )
            node_id = rec.promotion_id
            store_label = "Qdrant (Persistent)"
        except Exception as exc:
            logger.warning("Memory vector promotion failed: %s", redact_string(str(exc)))
            raise HTTPException(status_code=503, detail="Failed to persist vector to Qdrant.") from exc

    elif payload.type == "KNOWLEDGE_GRAPH":
        if not mem_mgr or not hasattr(mem_mgr, "graph") or not hasattr(mem_mgr.graph, "execute_write"):
            raise HTTPException(status_code=503, detail="Neo4j Graph Memory subsystem is not connected.")
        try:
            await mem_mgr.graph.execute_write(
                """
                MERGE (e:Entity {id: $id})
                SET e.name = $subject,
                    e.content = $content,
                    e.agent_id = $agent_id,
                    e.tenant_id = $tenant_id,
                    e.principal_id = $principal_id,
                    e.sensitivity = $sensitivity,
                    e.source = 'memory_explorer',
                    e.updated_at = $ts
                """,
                {
                    "id": node_id,
                    "subject": safe_subject,
                    "content": safe_content,
                    "agent_id": agent_id,
                    "tenant_id": tenant_id,
                    "principal_id": principal_id,
                    "sensitivity": payload.sensitivity,
                    "ts": now_iso,
                },
            )
            store_label = "Neo4j (Entity)"
        except Exception as exc:
            logger.warning("Memory graph injection failed: %s", redact_string(str(exc)))
            raise HTTPException(status_code=503, detail="Failed to persist node to Neo4j.") from exc

    else:
        if not mem_mgr or not hasattr(mem_mgr, "episodic") or not hasattr(mem_mgr.episodic, "store_event"):
            raise HTTPException(status_code=503, detail="PostgreSQL Episodic Memory subsystem is not connected.")
        try:
            ep_record = EpisodicRecord(
                agent_id=agent_id,
                session_id=node_id,
                tenant_id=tenant_id,
                event_type="manual_knowledge_entry",
                content=f"{safe_subject}: {safe_content}",
                importance_score=payload.importance_score,
                sensitivity=payload.sensitivity,
                created_at=datetime.now(timezone.utc),
                metadata={
                    **safe_metadata,
                    "subject": safe_subject,
                    "source": "memory_explorer",
                },
            )
            await mem_mgr.episodic.store_event(ep_record)
            store_label = "PostgreSQL Episodic"
        except Exception as exc:
            logger.warning("Memory episodic injection failed: %s", redact_string(str(exc)))
            raise HTTPException(status_code=503, detail="Failed to persist event to PostgreSQL.") from exc

    new_item = {
        "id": node_id,
        "type": payload.type,
        "store": store_label,
        "subject": safe_subject,
        "content": safe_content,
        "similarity": payload.importance_score,
        "updatedAt": now_iso,
    }

    if nexus and hasattr(nexus, "event_bus") and hasattr(nexus.event_bus, "publish"):
        try:
            class MemoryInjectedEvent:
                type = "memory.node_injected"
                source = "memory_manager"
                time = datetime.now(timezone.utc)
                data = {"id": new_item["id"], "type": payload.type, "subject": safe_subject}

            pub_res = nexus.event_bus.publish(MemoryInjectedEvent())
            if inspect.isawaitable(pub_res):
                try:
                    loop = asyncio.get_running_loop()
                    loop.create_task(pub_res)
                except RuntimeError:
                    pass
        except Exception as exc:
            logger.debug("EventBus memory emission skipped: %s", exc)

    return {"status": "consolidated", "memory_item": new_item}


@router.post("/query")
async def query_memory(
    payload: MemoryQueryRequest,
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Performs real hybrid retrieval across Qdrant/ContextResolver, Neo4j, and PostgreSQL."""
    from core.memory.context_resolver import ContextDepth, UnifiedContextResolver

    nexus = getattr(request.app.state, "nexus", None)
    mem_mgr = getattr(nexus, "memory_manager", None) if nexus else None
    tenant_id = _principal.tenant_id or get_runtime_tenant_id()
    results: List[Dict[str, Any]] = []
    q = payload.query.strip()
    if not q:
        return {"query": payload.query, "count": 0, "results": []}

    # 1. Semantic & unified context search
    if payload.memory_type in (None, "SEMANTIC_VECTOR"):
        try:
            resolver = UnifiedContextResolver()
            pkg = await resolver.resolve(
                query=q,
                depth=ContextDepth.L1,
                limit=payload.limit,
                include_kiwix=True,
                include_code=True,
            )
            _caller_agent = str(_principal.principal_id or _principal.actor or "local")
            for idx, it in enumerate(pkg.items):
                # Provenance by resolver tier: tenant-personal/promoted items
                # are the tenant's own curated memory; public/external
                # sources are untrusted and screened by A-MemGuard.
                _trust = (
                    "OWNER_VERIFIED"
                    if it.source_tier in {"qdrant_personal", "promoted_memory"}
                    else "EXTERNAL_UNTRUSTED"
                )
                results.append(
                    {
                        "id": f"ctx-{idx}-{str(it.source_id)[:12]}",
                        "type": "SEMANTIC_VECTOR",
                        "store": f"{it.source_tier}",
                        "subject": redact_string(str(it.title or it.source_id)),
                        "content": redact_string(str(it.excerpt)[:600]),
                        "similarity": float(it.score),
                        "updatedAt": _iso_now(),
                        "tenant_id": tenant_id,
                        "project_scope": tenant_id,
                        "agent_id": _caller_agent,
                        "sensitivity": str(getattr(it, "sensitivity", "") or "internal"),
                        "trust_tier": _trust,
                        "status": "quarantined" if getattr(it, "is_stale", False) else "active",
                    }
                )
        except Exception as exc:
            logger.debug("UnifiedContextResolver query skipped: %s", exc)

    # 2. Neo4j graph keyword match
    if payload.memory_type in (None, "KNOWLEDGE_GRAPH") and mem_mgr and hasattr(mem_mgr, "graph"):
        try:
            rows = await mem_mgr.graph.execute_read(
                """
                MATCH (n)
                WHERE coalesce(n.tenant_id, 'local') = $tenant_id
                  AND (toLower(coalesce(n.name, n.title, n.subject, n.id, '')) CONTAINS toLower($q)
                   OR toLower(coalesce(n.content, n.description, n.summary, '')) CONTAINS toLower($q)
                  )
                RETURN
                  labels(n) AS labels,
                  coalesce(n.id, elementId(n)) AS nid,
                  coalesce(n.name, n.title, n.subject, n.id, 'Node') AS subject,
                  coalesce(n.content, n.description, n.summary, '') AS content,
                  coalesce(n.updated_at, n.created_at, '') AS updated_at,
                  coalesce(n.tenant_id, 'local') AS tenant_id,
                  coalesce(n.project_scope, coalesce(n.tenant_id, 'local')) AS project_scope,
                  coalesce(n.agent_id, '') AS agent_id,
                  coalesce(n.principal_id, '') AS principal_id,
                  coalesce(n.sensitivity, 'internal') AS sensitivity,
                  coalesce(n.status, 'active') AS status,
                  coalesce(n.trust_tier, '') AS trust_tier
                LIMIT $lim
                """,
                {"q": q, "lim": payload.limit, "tenant_id": tenant_id},
            )
            for row in rows:
                labels = ":".join(str(x) for x in (row.get("labels") or [])) or "Node"
                _principal_id = str(row.get("principal_id") or "")
                _trust_raw = str(row.get("trust_tier") or "").strip().upper()
                _trust = (
                    _trust_raw
                    if _trust_raw in {"OWNER_VERIFIED", "EXTERNAL_UNTRUSTED"}
                    else ("OWNER_VERIFIED" if _principal_id else "EXTERNAL_UNTRUSTED")
                )
                results.append(
                    {
                        "id": f"neo4j-{str(row.get('nid', ''))[:12]}",
                        "type": "KNOWLEDGE_GRAPH",
                        "store": f"Neo4j ({labels})",
                        "subject": redact_string(str(row.get("subject") or "Node")),
                        "content": redact_string(str(row.get("content") or "")[:600]),
                        "similarity": 0.9,
                        "updatedAt": str(row.get("updated_at") or _iso_now()),
                        "tenant_id": str(row.get("tenant_id") or "local"),
                        "project_scope": str(row.get("project_scope") or row.get("tenant_id") or "local"),
                        "agent_id": str(row.get("agent_id") or ""),
                        "principal_id": _principal_id,
                        "sensitivity": str(row.get("sensitivity") or "internal"),
                        "trust_tier": _trust,
                        "status": str(row.get("status") or "active"),
                    }
                )
        except Exception as exc:
            logger.debug("Neo4j memory query skipped: %s", exc)

    # 3. PostgreSQL episodic timeline filter
    if payload.memory_type in (None, "EPISODIC_FACT") and mem_mgr and hasattr(mem_mgr, "episodic"):
        try:
            ep_res = await _fetch_episodic_live(mem_mgr, limit=25, tenant_id=tenant_id)
            ql = q.lower()
            for item in ep_res["items"]:
                if ql in item["subject"].lower() or ql in item["content"].lower():
                    results.append(item)
        except Exception as exc:
            logger.debug("Episodic memory query skipped: %s", exc)

    # Funnel every retrieved item (resolver, Neo4j, episodic) through the
    # canonical RetrievalACL + A-MemGuard gate using each item's real
    # provenance. Cross-owner/cross-project, quarantined, expired, and
    # poisoned records are stripped fail-closed; there is no ungated
    # fallback path.
    _caller_agent = str(_principal.principal_id or _principal.actor or "local")
    admitted, audit = _apply_canonical_retrieval_gate(
        results,
        tenant_id=tenant_id,
        caller_agent=_caller_agent,
        limit=payload.limit,
    )
    trimmed = admitted[: max(1, min(int(payload.limit or 0), 50))]

    response: Dict[str, Any] = {
        "query": payload.query,
        "count": len(trimmed),
        "results": trimmed,
    }
    # Non-leaking audit counts (counts/codes only) are exposed when a caller
    # explicitly requests them or when the gate actually filtered items.
    if payload.include_audit or audit.get("blocked_count") or audit.get("quarantined_count"):
        response["audit"] = audit
    return response


class ContextResolveRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500)
    depth: str = Field(default="L1", description="L0 | L1 | L2")
    limit: int = Field(default=4, ge=1, le=10)
    include_kiwix: bool = Field(default=True)
    include_code: bool = Field(default=True)


@router.post("/resolve-context")
async def resolve_progressive_context(
    payload: ContextResolveRequest,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Resolves progressive L0/L1/L2 context with Provenance across Qdrant, Kiwix, and Code AST."""
    from core.memory.context_resolver import ContextDepth, UnifiedContextResolver

    try:
        depth_enum = ContextDepth(payload.depth.upper())
    except ValueError:
        depth_enum = ContextDepth.L1

    resolver = UnifiedContextResolver()
    pkg = await resolver.resolve(
        query=payload.query,
        depth=depth_enum,
        limit=payload.limit,
        include_kiwix=payload.include_kiwix,
        include_code=payload.include_code,
    )
    return pkg.model_dump(mode="json")


class MemoryPromoteRequest(BaseModel):
    subject: str = Field(..., min_length=2, max_length=200)
    content: str = Field(..., min_length=4, max_length=4000)
    target_tier: str = Field(default="SEMANTIC_VECTOR")
    source_type: str = Field(default="operator_verified")
    source_ref: str = Field(default="command_center")
    sensitivity: Literal["public_reference", "internal", "personal", "restricted"] = "internal"


class MemoryRollbackRequest(BaseModel):
    reason: str = Field(default="Rolled back from Memory Explorer")


@router.get("/promotions")
async def list_memory_promotions(
    include_rolled_back: bool = True,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Lists audited memory promotions and their rollback status."""
    from core.memory.promoter import ControlledMemoryPromoter

    promoter = ControlledMemoryPromoter()
    tenant_id = _principal.tenant_id or get_runtime_tenant_id()
    items = promoter.list_promotions(
        include_rolled_back=include_rolled_back,
        tenant_id=tenant_id,
    )
    return {
        "count": len(items),
        "promotions": [it.model_dump(mode="json") for it in items],
    }


@router.post("/promotions")
async def promote_memory_entry(
    payload: MemoryPromoteRequest,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """Explicitly promotes curated knowledge into persistent Qdrant memory with audit ledger."""
    from core.memory.promoter import ControlledMemoryPromoter

    if payload.sensitivity not in {"public_reference", "internal"}:
        raise HTTPException(
            status_code=403,
            detail="This sensitivity level is not eligible for persistent memory promotion.",
        )
    tenant_id = _principal.tenant_id or get_runtime_tenant_id()
    principal_id = _principal.principal_id or _principal.actor
    promoter = ControlledMemoryPromoter()
    rec = await promoter.promote(
        subject=payload.subject,
        content=payload.content,
        target_tier=payload.target_tier,
        source_type=payload.source_type,
        source_ref=payload.source_ref,
        sensitivity=payload.sensitivity,
        promoted_by=principal_id,
        tenant_id=tenant_id,
    )
    return {
        "status": "promoted",
        "promotion": rec.model_dump(mode="json"),
    }


@router.post("/promotions/{promotion_id}/rollback")
async def rollback_memory_promotion(
    promotion_id: str,
    payload: MemoryRollbackRequest,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """Reverts a promoted knowledge node and deletes its vector from Qdrant."""
    from core.memory.promoter import ControlledMemoryPromoter

    promoter = ControlledMemoryPromoter()
    try:
        tenant_id = _principal.tenant_id or get_runtime_tenant_id()
        rec = await promoter.rollback(
            promotion_id=promotion_id,
            reason=payload.reason,
            tenant_id=tenant_id,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {
        "status": "rolled_back",
        "promotion": rec.model_dump(mode="json"),
    }


# ---------------------------------------------------------------------------
# Phase 3 Bi-Temporal Live Memory Endpoints (strictly additive)
# ---------------------------------------------------------------------------

ENV_BITEMPORAL_MEMORY_SQLITE_PATH = "AZARK_BITEMPORAL_MEMORY_SQLITE_PATH"
_DEFAULT_BITEMPORAL_MEMORY_DB = (
    Path(__file__).resolve().parents[2] / "azark_data" / "bitemporal_memory.sqlite3"
)

_bitemporal_store_lock = threading.RLock()
_bitemporal_store: Optional[BiTemporalMemoryStore] = None
_bitemporal_store_owned: bool = False


def _resolve_bitemporal_db_path() -> Optional[Path]:
    """Resolve the configured SQLite path for bi-temporal memory, or None for in-memory."""
    raw = os.getenv(ENV_BITEMPORAL_MEMORY_SQLITE_PATH, "").strip()
    if raw:
        if raw.lower() in {":memory:", "memory"}:
            return None
        return Path(raw).expanduser()
    return _DEFAULT_BITEMPORAL_MEMORY_DB


def get_bitemporal_memory_store() -> BiTemporalMemoryStore:
    """Return the active thread-safe BiTemporalMemoryStore, lazily initializing on first use."""
    global _bitemporal_store, _bitemporal_store_owned
    with _bitemporal_store_lock:
        if _bitemporal_store is None:
            db_path = _resolve_bitemporal_db_path()
            _bitemporal_store = BiTemporalMemoryStore(db_path=db_path)
            _bitemporal_store_owned = True
        return _bitemporal_store


def set_bitemporal_memory_store(store: BiTemporalMemoryStore) -> None:
    """Override the runtime BiTemporalMemoryStore (intended for startup wiring or tests)."""
    global _bitemporal_store, _bitemporal_store_owned
    if not isinstance(store, BiTemporalMemoryStore):
        raise TypeError("store must be a BiTemporalMemoryStore instance.")
    with _bitemporal_store_lock:
        previous = _bitemporal_store
        previous_owned = _bitemporal_store_owned
        _bitemporal_store = store
        _bitemporal_store_owned = False
        if previous is not None and previous_owned and previous is not store:
            previous.close()


def reset_bitemporal_memory_store() -> None:
    """Clear the active BiTemporalMemoryStore reference, closing it if module-owned."""
    global _bitemporal_store, _bitemporal_store_owned
    with _bitemporal_store_lock:
        previous = _bitemporal_store
        previous_owned = _bitemporal_store_owned
        _bitemporal_store = None
        _bitemporal_store_owned = False
        if previous is not None and previous_owned:
            previous.close()


class BiTemporalIngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fact_key: str = Field(..., min_length=1, max_length=512)
    content: str
    valid_from: datetime
    valid_to: Optional[datetime] = None
    ingested_at: Optional[datetime] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
    source_ref: str = ""
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    acl: RetrievalACL
    record_id: Optional[str] = Field(default=None, min_length=1, max_length=128)


class BiTemporalRetractRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fact_key: str = Field(..., min_length=1, max_length=512)
    as_of: Optional[datetime] = None
    reason: str = ""
    actor: str = ""
    retracted_at: Optional[datetime] = None
    scope_filter: Optional[str] = None


class BiTemporalQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    valid_at: datetime
    known_at: datetime
    caller_principal: str
    caller_clearance: str
    purpose: str
    scope_filter: Optional[str] = None
    fact_key: Optional[str] = None
    owner_clearance: bool = False


@router.post("/bitemporal/ingest")
async def ingest_bitemporal_fact(
    payload: BiTemporalIngestRequest,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """Append a bi-temporal fact with mandatory RetrievalACL envelope."""
    store = get_bitemporal_memory_store()
    try:
        record = store.ingest(
            payload.fact_key,
            payload.content,
            acl=payload.acl,
            valid_from=payload.valid_from,
            valid_to=payload.valid_to,
            ingested_at=payload.ingested_at,
            metadata=payload.metadata,
            source_ref=payload.source_ref,
            confidence=payload.confidence,
            record_id=payload.record_id,
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="Bi-temporal memory store is unavailable.") from exc

    return {
        "status": "ingested",
        "record": record.model_dump(mode="json"),
    }


@router.post("/bitemporal/retract")
async def retract_bitemporal_fact(
    payload: BiTemporalRetractRequest,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """Non-destructively retract active bi-temporal validity windows for fact_key."""
    store = get_bitemporal_memory_store()
    actor = payload.actor.strip() or (_principal.principal_id or _principal.actor)
    try:
        records = store.retract(
            payload.fact_key,
            as_of=payload.as_of,
            reason=payload.reason,
            actor=actor,
            retracted_at=payload.retracted_at,
            scope_filter=payload.scope_filter,
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="Bi-temporal memory store is unavailable.") from exc

    return {
        "status": "retracted" if records else "no_matching_records",
        "count": len(records),
        "records": [rec.model_dump(mode="json") for rec in records],
    }


@router.post("/bitemporal/query")
async def query_bitemporal_memory(
    payload: BiTemporalQueryRequest,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Point-in-time bi-temporal query with fail-closed RetrievalACL audit counts."""
    store = get_bitemporal_memory_store()
    try:
        decision = store.query_at(
            valid_at=payload.valid_at,
            known_at=payload.known_at,
            caller_principal=payload.caller_principal,
            caller_clearance=payload.caller_clearance,
            purpose=payload.purpose,
            scope_filter=payload.scope_filter,
            fact_key=payload.fact_key,
            owner_clearance=payload.owner_clearance,
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="Bi-temporal memory store is unavailable.") from exc

    return decision.model_dump(mode="json")


@router.get("/bitemporal/history/{fact_key}")
async def get_bitemporal_history(
    fact_key: str,
    caller_principal: str = Query(...),
    caller_clearance: str = Query(...),
    purpose: str = Query(...),
    scope_filter: Optional[str] = Query(default=None),
    owner_clearance: bool = Query(default=False),
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Return the chronological version chain for fact_key, strictly ACL-filtered."""
    store = get_bitemporal_memory_store()
    try:
        chain = store.history(
            fact_key,
            caller_principal=caller_principal,
            caller_clearance=caller_clearance,
            purpose=purpose,
            scope_filter=scope_filter,
            owner_clearance=owner_clearance,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="Bi-temporal memory store is unavailable.") from exc

    return {
        "fact_key": fact_key,
        "count": len(chain),
        "records": [rec.model_dump(mode="json") for rec in chain],
    }


@router.get("/bitemporal/status")
async def get_bitemporal_status(
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Return bi-temporal store readiness, storage mode, and aggregate counts without content."""
    store = get_bitemporal_memory_store()
    with store._lock:
        ready = store.backend_mode in {"memory", "json"} or (
            store.backend_mode == "sqlite" and store._conn is not None
        )
        total_records = len(store._entries)
        distinct_fact_keys = len(
            {entry.fact_key for entry in store._entries.values() if entry.fact_key}
        )
        retracted_records = sum(
            1
            for entry in store._entries.values()
            if entry.record is not None and entry.record.retracted
        )
        malformed_records = sum(
            1 for entry in store._entries.values() if entry.malformed or entry.record is None
        )
        total_slices = len(store._slices)
        active_slices = sum(1 for slc in store._slices if slc.invalidated_at is None)

    return {
        "ready": ready,
        "status": "online" if ready else "offline",
        "backend_mode": store.backend_mode,
        "is_persistent": store.is_persistent,
        "counts": {
            "records": total_records,
            "retracted_records": retracted_records,
            "malformed_records": malformed_records,
            "distinct_fact_keys": distinct_fact_keys,
            "slices": total_slices,
            "active_slices": active_slices,
        },
        "timestamp": _iso_now(),
    }
