"""
AZARK AIOS — Native Streamable HTTP MCP Server Router (/api/v1/mcp).
Exposes AZARK internal subsystems (Offline Kiwix ZIM vault, Tri-Hybrid ContextResolver,
ControlledMemoryPromoter, RoadMapOperator journal, PolicyGate queue, and host .venv
bounded_pytest_run) over JSON-RPC 2.0 to AZARK AIOS Shell (OpenCode) with zero external
dependencies and strict Bearer RBAC + Fail-Closed PolicyGate enforcement.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse

from core.agents.runtime_contract import AgentPermissionRequest
from core.memory.context_resolver import ContextDepth, UnifiedContextResolver
from core.memory.promoter import ControlledMemoryPromoter
from core.security.api_auth import AuthPrincipal, Role, require_role
from core.security.execution_context import (
    TrustedExecutionContext,
    generate_action_fingerprint,
)
from core.security.policy_gate import ApprovalStatus

logger = logging.getLogger("AZARK.API.MCP")

router = APIRouter(prefix="/api/v1", tags=["AZARK Native MCP Bridge"])

SUPPORTED_PROTOCOL_VERSION = "2025-11-25"
SERVER_INFO = {
    "name": "azark-aios-native-mcp",
    "title": "AZARK AIOS Native Tools",
    "version": "1.0.0",
}
SERVER_INSTRUCTIONS = (
    "Use AZARK native MCP tools for offline Kiwix documentation lookup, Tri-Hybrid memory "
    "context resolution/promotion, RoadMapOperator status inspection, read-only GitHub "
    "repository inspection (github_ro_*), and PolicyGate-guarded host pytest runs."
)

GITHUB_RO_BRIDGE_TOOLS: Dict[str, str] = {
    "github_ro_list_commits": "list_commits",
    "github_ro_get_commit": "get_commit",
    "github_ro_get_file_contents": "get_file_contents",
    "github_ro_list_branches": "list_branches",
    "github_ro_list_issues": "list_issues",
    "github_ro_list_pull_requests": "list_pull_requests",
}


def _get_mcp_adapter(nexus: Any) -> Any:
    if nexus is None:
        return None
    catalog = getattr(nexus, "adapter_catalog", None)
    if catalog is None:
        return None
    if hasattr(catalog, "get"):
        return catalog.get("mcp_protocol")
    return getattr(catalog, "_adapters", {}).get("mcp_protocol")


_URL_CRED_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s@:]+):([^/\s@]+)@")


def _sanitize_diagnostic_error(raw: Any) -> str:
    """Redact embedded URL credentials and known secret env values from diagnostic errors."""
    text_val = _URL_CRED_RE.sub(r"\1[REDACTED]@", str(raw))
    for key in ("POSTGRES_PASSWORD", "POSTGRES_URL", "REDIS_URL", "REDIS_PASSWORD", "AZARK_API_KEY"):
        secret = (os.getenv(key) or "").strip()
        if secret and len(secret) >= 4:
            text_val = text_val.replace(secret, "[REDACTED]")
    return text_val[:400]


def _resolve_postgres_dsn(nexus: Any) -> Optional[str]:
    """Resolve PostgreSQL DSN from active Nexus pool or environment without hardcoded credentials."""
    pg_db = getattr(nexus, "postgres_db", None) if nexus is not None else None
    pool_dsn = getattr(pg_db, "dsn", None) if pg_db is not None else None
    if isinstance(pool_dsn, str) and pool_dsn.strip():
        return pool_dsn.strip()
    env_dsn = (os.getenv("POSTGRES_URL") or "").strip()
    if env_dsn:
        return env_dsn
    return None


def _resolve_redis_url() -> str:
    """Resolve Redis endpoint from REDIS_URL or unauthenticated local loopback default."""
    return (os.getenv("REDIS_URL") or "redis://127.0.0.1:6379/0").strip()


async def _emit_native_mcp_event(nexus: Any, event_type: str, data: Dict[str, Any]) -> None:
    """Publish normalized mcp.* lifecycle and audit events onto Nexus's existing event bus."""
    bus = getattr(nexus, "event_bus", None) if nexus is not None else None
    if bus is None or not hasattr(bus, "publish"):
        return
    try:
        from nexus.domain.events import AzarkEvent

        pub = bus.publish(AzarkEvent(type=event_type, source="azark_native_mcp", data=data))
        if inspect.isawaitable(pub):
            await pub
    except Exception as exc:
        logger.debug("Failed to publish native MCP event '%s': %s", event_type, exc)


async def _run_audited_diagnostic(
    nexus: Any,
    *,
    session_id: str,
    server_id: str,
    tool_name: str,
    probe_coro: Any,
) -> Dict[str, Any]:
    """Execute a read-only diagnostic probe while emitting mcp.* lifecycle and audit events."""
    task_id = f"mcp-shell-{session_id[:12]}"
    call_id = f"mcp-{uuid4().hex[:10]}"
    started = time.perf_counter()

    await _emit_native_mcp_event(
        nexus,
        "mcp.tool.started",
        {
            "task_id": task_id,
            "server_id": server_id,
            "tool_name": tool_name,
            "call_id": call_id,
        },
    )

    diag = await probe_coro
    duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
    is_unavailable = diag.get("data_state") == "unavailable"
    decision = "UNAVAILABLE" if is_unavailable else "EXECUTED"
    detail = (
        f"Read-only diagnostic unavailable: {_sanitize_diagnostic_error(diag.get('error', 'unreachable'))}"
        if is_unavailable
        else "Read-only diagnostic probe succeeded"
    )

    await _emit_native_mcp_event(
        nexus,
        "audit.mcp.tool_call",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "adapter_id": "azark_native_mcp",
            "task_id": task_id,
            "call_id": call_id,
            "server_id": server_id,
            "tool_name": tool_name,
            "decision": decision,
            "detail": detail,
            "duration_ms": duration_ms,
            "grant_id": None,
        },
    )
    await _emit_native_mcp_event(
        nexus,
        "mcp.tool.failed" if is_unavailable else "mcp.tool.succeeded",
        {
            "task_id": task_id,
            "server_id": server_id,
            "tool_name": tool_name,
            "call_id": call_id,
            "duration_ms": duration_ms,
        },
    )
    return _tool_result(diag, is_error=is_unavailable)


async def _collect_pg_diagnostics(nexus: Any, *, table_limit: int = 10) -> Dict[str, Any]:
    """Collect bounded, read-only PostgreSQL catalog and health telemetry."""
    clamped_limit = max(1, min(int(table_limit), 25))
    pg_db = getattr(nexus, "postgres_db", None) if nexus is not None else None
    existing_pool = getattr(pg_db, "pool", None) if pg_db is not None else None

    try:
        import asyncpg  # type: ignore
    except Exception as exc:
        return {
            "data_state": "unavailable",
            "status": "unavailable",
            "read_only": True,
            "error": _sanitize_diagnostic_error(f"asyncpg unavailable: {exc}"),
        }

    async def _run_read_only_probe(conn: Any) -> Dict[str, Any]:
        async with conn.transaction(readonly=True):
            await conn.execute("SET LOCAL statement_timeout = '3000ms'")
            meta = await conn.fetchrow(
                """
                SELECT
                    current_database() AS database_name,
                    current_user AS current_user,
                    version() AS server_version,
                    (SELECT count(*)::int FROM pg_stat_activity WHERE datname = current_database()) AS active_connections,
                    (SELECT count(*)::int FROM pg_stat_user_tables) AS total_user_tables
                """
            )
            table_rows = await conn.fetch(
                """
                SELECT
                    schemaname,
                    relname AS table_name,
                    n_live_tup::bigint AS live_rows,
                    n_dead_tup::bigint AS dead_rows,
                    pg_total_relation_size(relid)::bigint AS total_bytes
                FROM pg_stat_user_tables
                ORDER BY pg_total_relation_size(relid) DESC, relname ASC
                LIMIT $1
                """,
                clamped_limit,
            )
            index_rows = await conn.fetch(
                """
                SELECT
                    s.schemaname,
                    s.relname AS table_name,
                    s.indexrelname AS index_name,
                    s.idx_scan::bigint AS index_scans
                FROM pg_stat_user_indexes s
                ORDER BY s.idx_scan DESC, s.indexrelname ASC
                LIMIT $1
                """,
                clamped_limit,
            )

        tables = [
            {
                "schema": r["schemaname"],
                "table": r["table_name"],
                "live_rows": int(r["live_rows"]),
                "dead_rows": int(r["dead_rows"]),
                "total_bytes": int(r["total_bytes"]),
            }
            for r in table_rows
        ]
        indexes = [
            {
                "schema": r["schemaname"],
                "table": r["table_name"],
                "index": r["index_name"],
                "scans": int(r["index_scans"]),
            }
            for r in index_rows
        ]
        return {
            "data_state": "real",
            "status": "healthy",
            "read_only": True,
            "database": meta["database_name"] if meta else None,
            "active_connections": int(meta["active_connections"]) if meta else 0,
            "total_user_tables": int(meta["total_user_tables"]) if meta else 0,
            "server_version_summary": str(meta["server_version"]).split(",")[0] if meta and meta["server_version"] else "",
            "tables": tables,
            "top_indexes": indexes,
        }

    try:
        if existing_pool is not None:
            async with existing_pool.acquire(timeout=3.0) as conn:
                return await asyncio.wait_for(_run_read_only_probe(conn), timeout=4.0)

        dsn = _resolve_postgres_dsn(nexus)
        if not dsn:
            return {
                "data_state": "unavailable",
                "status": "unavailable",
                "read_only": True,
                "error": "PostgreSQL DSN is not configured in Nexus runtime or POSTGRES_URL.",
            }

        conn = await asyncio.wait_for(asyncpg.connect(dsn=dsn, timeout=3.0), timeout=3.5)
        try:
            return await asyncio.wait_for(_run_read_only_probe(conn), timeout=4.0)
        finally:
            await conn.close()
    except Exception as exc:
        safe_err = _sanitize_diagnostic_error(exc)
        logger.warning("PostgreSQL read-only diagnostics probe failed: %s", safe_err)
        return {
            "data_state": "unavailable",
            "status": "unavailable",
            "read_only": True,
            "error": safe_err,
        }


async def _collect_redis_diagnostics() -> Dict[str, Any]:
    """Collect bounded, read-only Redis health and memory telemetry."""
    url = _resolve_redis_url()
    try:
        import redis.asyncio as aioredis  # type: ignore
    except Exception as exc:
        return {
            "data_state": "unavailable",
            "status": "unavailable",
            "read_only": True,
            "error": _sanitize_diagnostic_error(f"redis.asyncio unavailable: {exc}"),
        }

    client = aioredis.from_url(url, socket_timeout=1.5, socket_connect_timeout=1.5, decode_responses=True)
    try:
        pong = await asyncio.wait_for(client.ping(), timeout=1.5)
        info_mem = await asyncio.wait_for(client.info("memory"), timeout=1.5)
        info_srv = await asyncio.wait_for(client.info("server"), timeout=1.5)
        info_cli = await asyncio.wait_for(client.info("clients"), timeout=1.5)
        dbsize = await asyncio.wait_for(client.dbsize(), timeout=1.5)
        return {
            "data_state": "real",
            "status": "healthy" if pong else "degraded",
            "read_only": True,
            "ping": bool(pong),
            "db_keys": int(dbsize) if dbsize is not None else 0,
            "redis_version": info_srv.get("redis_version"),
            "uptime_in_seconds": info_srv.get("uptime_in_seconds"),
            "used_memory_human": info_mem.get("used_memory_human"),
            "connected_clients": info_cli.get("connected_clients"),
        }
    except Exception as exc:
        return {
            "data_state": "unavailable",
            "status": "unavailable",
            "read_only": True,
            "error": _sanitize_diagnostic_error(exc),
        }
    finally:
        try:
            await client.aclose()
        except Exception:
            pass


def collect_mcp_servers_telemetry(nexus: Any) -> Dict[str, Any]:
    """
    Returns safe read-only telemetry for registered external MCP connectors.
    Never exposes credentials, auth headers, secret keys, or local filesystem paths.
    """
    mcp_adapter = _get_mcp_adapter(nexus)
    if mcp_adapter is None or not hasattr(mcp_adapter, "_servers"):
        return {
            "data_state": "unavailable",
            "total_servers": 0,
            "enabled_servers": 0,
            "servers": [],
        }
    servers: List[Dict[str, Any]] = []
    for server_id in sorted(mcp_adapter._servers.keys()):
        spec = mcp_adapter._servers[server_id]
        servers.append(
            {
                "server_id": str(spec.server_id),
                "transport": str(spec.transport),
                "enabled": bool(spec.enabled),
                "read_only": bool(spec.read_only),
                "allowed_tools_count": len(getattr(spec, "allowed_tools", []) or []),
                "wildcard_tools": "*" in (getattr(spec, "allowed_tools", []) or []),
                "repo_allowlist": list(getattr(spec, "repo_allowlist", []) or []),
                "pinned_version": str(getattr(spec, "pinned_version", "") or ""),
                "source_repo": str(getattr(spec, "source_repo", "") or ""),
            }
        )
    return {
        "data_state": "real",
        "total_servers": len(servers),
        "enabled_servers": sum(1 for s in servers if s["enabled"]),
        "servers": servers,
    }

_ACTIVE_SESSIONS: Dict[str, Dict[str, Any]] = {}


def _mcp_tool_definitions() -> List[Dict[str, Any]]:
    return [
        {
            "name": "system_health",
            "title": "AZARK System Health",
            "description": (
                "Read-only AZARK OS runtime health snapshot (resource state, GPU lease, "
                "pending PolicyGate approvals, and registered MCP server IDs). Exposes no secrets or paths."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "memory_promote",
            "title": "AZARK Controlled Memory Promote (PolicyGate Guarded)",
            "description": (
                "Promote a verified architectural decision into AZARK's audited persistent memory ledger. "
                "Enforces fail-closed PolicyGate human approval with action-bound fingerprint: without an "
                "approved approval_request_id, queues a pending request and blocks execution."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string", "description": "Concise title/subject of the memory"},
                    "content": {"type": "string", "description": "Verified fact or architectural decision"},
                    "source_ref": {"type": "string", "description": "Origin reference e.g. azark-shell"},
                    "sensitivity": {
                        "type": "string",
                        "enum": ["internal", "personal", "public_reference"],
                    },
                    "approval_request_id": {
                        "type": "string",
                        "description": "PolicyGate request_id approved by an operator in AZARK Dashboard",
                    },
                },
                "required": ["subject", "content"],
                "additionalProperties": False,
            },
        },
        {
            "name": "operator_tasks_status",
            "title": "AZARK RoadMapOperator Status",
            "description": (
                "Inspect recent durable RoadMapOperator tasks, states, and pending PolicyGate approval count."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Max recent tasks to list (1-25, default 8)"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "policy_gate_pending",
            "title": "AZARK PolicyGate Pending Approvals",
            "description": "List unexpired actions awaiting human PolicyGate approval in AZARK Dashboard.",
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "run_host_pytest",
            "title": "AZARK Host Pytest (PolicyGate Guarded)",
            "description": (
                "Run bounded pytest on host backend .venv for a relative path inside tests/ "
                "(e.g. 'tests/api/test_openai_compat_router.py'). Enforces PolicyGate human approval: "
                "without an approved request_id, queues an approval request and fails closed."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target_path": {
                        "type": "string",
                        "description": "Relative pytest path inside backend/azark_backend/tests/",
                    },
                    "approval_request_id": {
                        "type": "string",
                        "description": "Optional PolicyGate request_id once approved in Dashboard",
                    },
                },
                "required": ["target_path"],
                "additionalProperties": False,
            },
        },
        {
            "name": "github_ro_list_commits",
            "title": "GitHub Read-Only: List Commits",
            "description": (
                "List recent commits on an allowlisted GitHub repository via AZARK's read-only "
                "github_ro MCP connector (defaults to the first allowlisted repo if owner/repo omitted)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "description": "GitHub repository owner"},
                    "repo": {"type": "string", "description": "Repository name (e.g. roadmap_os)"},
                    "sha": {"type": "string", "description": "Optional branch name or commit SHA"},
                    "perPage": {"type": "integer", "description": "Max commits to return (1-30)"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "github_ro_get_commit",
            "title": "GitHub Read-Only: Get Commit",
            "description": "Inspect metadata and diff summary of a specific commit on an allowlisted GitHub repository.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "description": "Repository owner"},
                    "repo": {"type": "string", "description": "Repository name"},
                    "sha": {"type": "string", "description": "Commit SHA or branch ref"},
                },
                "required": ["sha"],
                "additionalProperties": False,
            },
        },
        {
            "name": "github_ro_get_file_contents",
            "title": "GitHub Read-Only: Get File Contents",
            "description": "Read a file or directory listing from an allowlisted GitHub repository.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "description": "Repository owner"},
                    "repo": {"type": "string", "description": "Repository name"},
                    "path": {"type": "string", "description": "Path inside repository"},
                    "ref": {"type": "string", "description": "Optional branch, tag, or commit SHA"},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
        {
            "name": "github_ro_list_branches",
            "title": "GitHub Read-Only: List Branches",
            "description": "List branches of an allowlisted GitHub repository.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "description": "Repository owner"},
                    "repo": {"type": "string", "description": "Repository name"},
                    "perPage": {"type": "integer", "description": "Max branches to return"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "github_ro_list_issues",
            "title": "GitHub Read-Only: List Issues",
            "description": "List issues on an allowlisted GitHub repository (read-only).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "description": "Repository owner"},
                    "repo": {"type": "string", "description": "Repository name"},
                    "state": {"type": "string", "enum": ["OPEN", "CLOSED", "open", "closed", "all"]},
                    "perPage": {"type": "integer", "description": "Max issues to return"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "github_ro_list_pull_requests",
            "title": "GitHub Read-Only: List Pull Requests",
            "description": "List pull requests on an allowlisted GitHub repository (read-only).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "description": "Repository owner"},
                    "repo": {"type": "string", "description": "Repository name"},
                    "state": {"type": "string", "enum": ["open", "closed", "all"]},
                    "perPage": {"type": "integer", "description": "Max PRs to return"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "pg_diagnostics",
            "title": "PostgreSQL Read-Only Diagnostics",
            "description": (
                "Read-only, bounded PostgreSQL health and catalog telemetry (version, active "
                "connections, table row/size stats, and top index scans). Never reads table rows "
                "or exposes credentials."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Max tables/indexes to return (1-25, default 10)"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "redis_diagnostics",
            "title": "Redis Read-Only Diagnostics",
            "description": (
                "Read-only Redis connectivity, key count, memory, and client telemetry. "
                "Reports unavailable cleanly when Redis is offline."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    ]


def _jsonrpc_ok(req_id: Any, result: Dict[str, Any], session_id: Optional[str] = None) -> JSONResponse:
    headers = {"Mcp-Session-Id": session_id} if session_id else {}
    return JSONResponse(
        content={"jsonrpc": "2.0", "id": req_id, "result": result},
        headers=headers,
    )


def _jsonrpc_err(
    req_id: Any,
    code: int,
    message: str,
    *,
    status_code: int = status.HTTP_200_OK,
    session_id: Optional[str] = None,
) -> JSONResponse:
    headers = {"Mcp-Session-Id": session_id} if session_id else {}
    return JSONResponse(
        status_code=status_code,
        content={"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}},
        headers=headers,
    )


def _tool_result(data: Any, *, is_error: bool = False) -> Dict[str, Any]:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2, default=str)
    payload: Dict[str, Any] = {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }
    if isinstance(data, dict):
        payload["structuredContent"] = data
    return payload


async def _execute_mcp_tool(
    nexus: Any,
    principal: AuthPrincipal,
    tool_name: str,
    arguments: Dict[str, Any],
    session_id: str,
) -> Dict[str, Any]:
    args = arguments if isinstance(arguments, dict) else {}

    if tool_name == "system_health":
        gov = getattr(nexus, "governor", None)
        resource_state = "unknown"
        gpu_lease_active = False
        if gov is not None:
            try:
                rs = gov.evaluate_resource_state()
                resource_state = rs.value if hasattr(rs, "value") else str(rs)
                gpu_lease_active = bool(gov.is_gpu_lease_active())
            except Exception:
                resource_state = "unavailable"
        pending = await nexus.approval_store.get_all_pending() if hasattr(nexus, "approval_store") else []
        mcp_servers: List[str] = []
        catalog = getattr(nexus, "adapter_catalog", None)
        if catalog is not None:
            mcp_adapter = (
                catalog.get("mcp_protocol")
                if hasattr(catalog, "get")
                else getattr(catalog, "_adapters", {}).get("mcp_protocol")
            )
            if mcp_adapter is not None and hasattr(mcp_adapter, "_servers"):
                mcp_servers = sorted(mcp_adapter._servers.keys())
        return _tool_result(
            {
                "status": "healthy",
                "protocol_version": SUPPORTED_PROTOCOL_VERSION,
                "resource_state": resource_state,
                "gpu_lease_active": gpu_lease_active,
                "pending_approvals_count": len(pending),
                "registered_mcp_servers": mcp_servers,
            }
        )


    if tool_name == "memory_promote":
        subject = str(args.get("subject") or "").strip()
        content = str(args.get("content") or "").strip()
        if not subject or not content:
            return _tool_result({"error": "Both 'subject' and 'content' are required."}, is_error=True)

        source_ref = str(args.get("source_ref") or "azark-shell-mcp").strip()
        sensitivity = str(args.get("sensitivity") or "internal").strip()
        promote_args = {
            "subject": subject,
            "content": content,
            "source_ref": source_ref,
            "sensitivity": sensitivity,
        }
        approval_req_id = str(args.get("approval_request_id") or "").strip()

        if not approval_req_id:
            req_id = f"mcp-mem-{uuid4().hex[:12]}"
            task_id = f"mcp-shell-{session_id[:12]}"
            fp = generate_action_fingerprint(task_id, req_id, "memory_promote", promote_args)
            perm_req = AgentPermissionRequest(
                session_id=session_id,
                transport_request_id=req_id,
                tool_call_id=req_id,
                tool_name="memory_promote",
                tool_title=f"MCP memory promote: {subject[:60]}",
                tool_kind="mcp_memory_promote",
                tool_arguments=promote_args,
                action_fingerprint=fp,
                metadata={"task_id": task_id, "origin": "azark_native_mcp"},
            )
            await nexus.approval_store.add_request(perm_req, task_id=task_id)
            await nexus.policy_gate.emit_approval_event(
                "security.approval_required",
                {
                    "request_id": req_id,
                    "task_id": task_id,
                    "tool_name": "memory_promote",
                    "risk_level": "HIGH",
                },
            )
            return _tool_result(
                {
                    "status": "POLICY_GATE_PENDING",
                    "approval_request_id": req_id,
                    "task_id": task_id,
                    "subject": subject,
                    "message": (
                        "Memory promotion blocked (fail-closed) awaiting human approval in AZARK PolicyGate. "
                        "Approve this request_id via Security Center or /api/v1/security/permissions/decision, "
                        "then re-call memory_promote with the exact same arguments and approval_request_id."
                    ),
                },
                is_error=True,
            )

        stored = await nexus.approval_store.get_request(approval_req_id)
        if stored is None:
            return _tool_result(
                {"error": f"PolicyGate approval_request_id '{approval_req_id}' not found."},
                is_error=True,
            )
        if stored.tool_name != "memory_promote":
            return _tool_result(
                {"error": f"SECURITY POLICY GATE: Grant '{approval_req_id}' is bound to '{stored.tool_name}', not 'memory_promote'."},
                is_error=True,
            )
        if stored.status != ApprovalStatus.APPROVED or not stored.issued_grant_id:
            return _tool_result(
                {
                    "status": f"POLICY_GATE_{stored.status.value}",
                    "approval_request_id": approval_req_id,
                    "error": f"Request is not approved (current status: {stored.status.value}).",
                },
                is_error=True,
            )

        ctx = TrustedExecutionContext(
            task_id=stored.task_id,
            action_id=stored.request_id,
            tool_name="memory_promote",
            action_fingerprint=stored.action_fingerprint,
            approval_grant_id=stored.issued_grant_id,
            registry=nexus.security_registry,
        )
        ok_auth, auth_err = ctx.verify_authorization("memory_promote", promote_args)
        if not ok_auth:
            return _tool_result(
                {"error": f"SECURITY POLICY GATE: {auth_err}"},
                is_error=True,
            )

        promoter = ControlledMemoryPromoter()
        rec = await promoter.promote(
            subject=subject,
            content=content,
            target_tier="SEMANTIC_VECTOR",
            source_type="operator_verified",
            source_ref=source_ref,
            sensitivity=sensitivity,
            promoted_by=principal.actor,
        )
        return _tool_result(
            {
                "status": "promoted",
                "grant_id": str(stored.issued_grant_id),
                "promotion": rec.model_dump(mode="json"),
            }
        )

    if tool_name == "operator_tasks_status":
        limit = max(1, min(int(args.get("limit") or 8), 25))
        journal = getattr(nexus, "operator_journal", None)
        tasks = await journal.list_tasks(limit=limit, offset=0) if journal else []
        pending = await nexus.approval_store.get_all_pending() if hasattr(nexus, "approval_store") else []
        return _tool_result(
            {
                "tasks_count": len(tasks),
                "pending_approvals_count": len(pending),
                "tasks": [t.to_summary_dict() for t in tasks],
            }
        )

    if tool_name == "policy_gate_pending":
        pending = await nexus.approval_store.get_all_pending() if hasattr(nexus, "approval_store") else []
        return _tool_result(
            {
                "pending_count": len(pending),
                "requests": [
                    {
                        "request_id": r.request_id,
                        "task_id": r.task_id,
                        "tool_name": r.tool_name,
                        "tool_arguments": r.tool_arguments,
                        "status": r.status.value,
                        "expires_at": r.expires_at.isoformat(),
                    }
                    for r in pending
                ],
            }
        )

    if tool_name == "run_host_pytest":
        target_path = str(args.get("target_path") or "").strip()
        if not target_path:
            return _tool_result({"error": "Missing required argument 'target_path'."}, is_error=True)

        approval_req_id = str(args.get("approval_request_id") or "").strip()
        if not approval_req_id:
            # Fail-closed: queue an authoritative PolicyGate approval request instead of bypassing
            req_id = f"mcp-req-{uuid4().hex[:12]}"
            task_id = f"mcp-shell-{session_id[:12]}"
            fp = generate_action_fingerprint(
                task_id,
                req_id,
                "bounded_pytest_run",
                {"target_path": target_path},
            )
            perm_req = AgentPermissionRequest(
                session_id=session_id,
                transport_request_id=req_id,
                tool_call_id=req_id,
                tool_name="bounded_pytest_run",
                tool_title=f"MCP host pytest: {target_path}",
                tool_kind="mcp_host_pytest",
                tool_arguments={"target_path": target_path},
                action_fingerprint=fp,
                metadata={"task_id": task_id, "origin": "azark_native_mcp"},
            )
            await nexus.approval_store.add_request(perm_req, task_id=task_id)
            await nexus.policy_gate.emit_approval_event(
                "security.approval_required",
                {
                    "request_id": req_id,
                    "task_id": task_id,
                    "tool_name": "bounded_pytest_run",
                    "risk_level": "MEDIUM",
                },
            )
            return _tool_result(
                {
                    "status": "POLICY_GATE_PENDING",
                    "approval_request_id": req_id,
                    "task_id": task_id,
                    "target_path": target_path,
                    "message": (
                        "Execution blocked (fail-closed) awaiting human approval in AZARK PolicyGate. "
                        "Approve this request_id in Security Center or via /api/v1/security/permissions/decision, "
                        "then re-call run_host_pytest with approval_request_id."
                    ),
                },
                is_error=True,
            )

        stored = await nexus.approval_store.get_request(approval_req_id)
        if stored is None:
            return _tool_result(
                {"error": f"PolicyGate approval_request_id '{approval_req_id}' not found."},
                is_error=True,
            )
        if stored.status != ApprovalStatus.APPROVED or not stored.issued_grant_id:
            return _tool_result(
                {
                    "status": f"POLICY_GATE_{stored.status.value}",
                    "approval_request_id": approval_req_id,
                    "error": f"Request is not approved (current status: {stored.status.value}).",
                },
                is_error=True,
            )

        ctx = TrustedExecutionContext(
            task_id=stored.task_id,
            action_id=stored.request_id,
            tool_name="bounded_pytest_run",
            action_fingerprint=stored.action_fingerprint,
            approval_grant_id=stored.issued_grant_id,
            registry=nexus.security_registry,
        )
        res = await asyncio.to_thread(
            nexus.tool_registry.execute_tool,
            "bounded_pytest_run",
            execution_context=ctx,
            target_path=target_path,
        )
        if not res.success:
            return _tool_result(
                {"error": res.error_message or "bounded_pytest_run failed", "evidence": res.evidence, "data": res.data},
                is_error=True,
            )
        return _tool_result({"evidence": res.evidence, **(res.data or {})})

    if tool_name == "pg_diagnostics":
        raw_limit = args.get("limit")
        try:
            parsed_limit = int(raw_limit) if raw_limit is not None else 10
        except (TypeError, ValueError):
            return _tool_result(
                {"error": "Invalid 'limit' parameter: expected integer between 1 and 25."},
                is_error=True,
            )
        return await _run_audited_diagnostic(
            nexus,
            session_id=session_id,
            server_id="postgres_ro",
            tool_name="pg_diagnostics",
            probe_coro=_collect_pg_diagnostics(nexus, table_limit=parsed_limit),
        )

    if tool_name == "redis_diagnostics":
        return await _run_audited_diagnostic(
            nexus,
            session_id=session_id,
            server_id="redis_ro",
            tool_name="redis_diagnostics",
            probe_coro=_collect_redis_diagnostics(),
        )

    if tool_name in GITHUB_RO_BRIDGE_TOOLS:
        mcp_adapter = _get_mcp_adapter(nexus)
        if mcp_adapter is None:
            return _tool_result(
                {"error": "McpNexusAdapter ('mcp_protocol') is not registered in AZARK Nexus."},
                is_error=True,
            )
        upstream_tool = GITHUB_RO_BRIDGE_TOOLS[tool_name]
        gh_args: Dict[str, Any] = {k: v for k, v in args.items() if v is not None}
        if not any(k in gh_args for k in ("owner", "repo", "repository")):
            spec = getattr(mcp_adapter, "_servers", {}).get("github_ro")
            allowlist = list(getattr(spec, "repo_allowlist", []) or []) if spec else []
            if allowlist and "/" in allowlist[0]:
                default_owner, default_repo = allowlist[0].split("/", 1)
                gh_args["owner"] = default_owner
                gh_args["repo"] = default_repo
        res = await mcp_adapter.execute(
            "call_tool",
            {
                "server_id": "github_ro",
                "tool_name": upstream_tool,
                "arguments": gh_args,
                "task_id": f"mcp-shell-{session_id[:12]}",
            },
        )
        if not res.success:
            return _tool_result(
                {
                    "error": res.error or f"github_ro.{upstream_tool} failed",
                    "server_id": "github_ro",
                    "tool_name": upstream_tool,
                },
                is_error=True,
            )
        return _tool_result(res.output)

    from core.mcp.azark_mcp_server import call_azark_mcp_tool, is_azark_mcp_tool

    if await is_azark_mcp_tool(tool_name):
        await _emit_native_mcp_event(
            nexus,
            "mcp.tool.started",
            {"session_id": session_id, "server_id": "azark_local_tools", "tool_name": tool_name},
        )
        try:
            output = await call_azark_mcp_tool(tool_name, args, nexus=nexus)
        except Exception as exc:
            await _emit_native_mcp_event(
                nexus,
                "mcp.tool.failed",
                {"session_id": session_id, "server_id": "azark_local_tools", "tool_name": tool_name, "error": str(exc)},
            )
            return _tool_result({"error": str(exc), "tool_name": tool_name}, is_error=True)
        await _emit_native_mcp_event(
            nexus,
            "mcp.tool.succeeded",
            {"session_id": session_id, "server_id": "azark_local_tools", "tool_name": tool_name},
        )
        return _tool_result(output if isinstance(output, dict) else {"result": output})

    for server_id, prefix, spec in _iter_bridged_servers(nexus):
        if tool_name.startswith(prefix):
            remote_tool = tool_name[len(prefix):]
            mcp_adapter = _get_mcp_adapter(nexus)
            if mcp_adapter is None:
                return _tool_result(
                    {"error": f"McpNexusAdapter unavailable for bridged server '{server_id}'."},
                    is_error=True,
                )
            allowed = set(getattr(spec, "allowed_tools", None) or [])
            if not allowed or remote_tool not in allowed:
                return _tool_result(
                    {"error": f"Tool '{remote_tool}' is not allowlisted on '{server_id}'."},
                    is_error=True,
                )
            await _emit_native_mcp_event(
                nexus,
                "mcp.tool.started",
                {"session_id": session_id, "server_id": server_id, "tool_name": remote_tool},
            )
            call_payload: Dict[str, Any] = {
                "server_id": server_id,
                "tool_name": remote_tool,
                "arguments": args,
            }
            rw_ctx = None
            if not getattr(spec, "read_only", True):
                rw_ctx = _issue_bridged_rw_execution_context(
                    nexus,
                    server_id,
                    remote_tool,
                    args if isinstance(args, dict) else {},
                    session_id=session_id,
                )
                call_payload["execution_context"] = rw_ctx
            res = await mcp_adapter.execute("call_tool", call_payload)
            if not getattr(res, "success", False):
                err_msg = getattr(res, "error", None) or f"{server_id}/{remote_tool} failed"
                await _emit_native_mcp_event(
                    nexus,
                    "mcp.tool.failed",
                    {"session_id": session_id, "server_id": server_id, "tool_name": remote_tool, "error": err_msg},
                )
                return _tool_result({"error": err_msg, "server_id": server_id, "tool_name": remote_tool}, is_error=True)
            await _emit_native_mcp_event(
                nexus,
                "mcp.tool.succeeded",
                {"session_id": session_id, "server_id": server_id, "tool_name": remote_tool},
            )
            out = getattr(res, "output", None)
            return _tool_result(out if isinstance(out, dict) else {"result": out})

    return _tool_result({"error": f"Unknown AZARK MCP tool '{tool_name}'."}, is_error=True)


_NATIVE_OR_CUSTOM_MCP_SERVERS = frozenset({"azark_local_tools", "github_ro"})
_BRIDGED_PREFIX_ALIASES: Dict[str, str] = {
    "codebase_memory_ro": "codebase_memory__",
    "ast_grep_ro": "ast_grep__",
}
_BRIDGED_TOOLS_CACHE: Dict[str, tuple[float, List[Dict[str, Any]]]] = {}
_BRIDGED_TOOLS_CACHE_TTL_SEC = 300.0


def _bridged_prefix_for_server(server_id: str) -> str:
    return _BRIDGED_PREFIX_ALIASES.get(server_id, f"{server_id}__")


def _issue_bridged_rw_execution_context(
    nexus: Any,
    server_id: str,
    tool_name: str,
    arguments: Dict[str, Any],
    session_id: Optional[str] = None,
):
    """Issues a verified single-use TrustedExecutionContext grant for authenticated RW MCP calls."""
    import uuid
    from core.security.execution_context import (
        TrustedExecutionRegistry,
        ApprovalSource,
        TrustedExecutionContext,
        generate_action_fingerprint,
    )

    scoped_tool_id = f"mcp:{server_id}:{tool_name}"
    task_id = f"mcp-http-{session_id or uuid.uuid4().hex[:12]}"
    action_id = f"act-{uuid.uuid4().hex[:12]}"
    fingerprint = generate_action_fingerprint(
        task_id,
        action_id,
        scoped_tool_id,
        arguments or {},
    )
    policy_gate = getattr(nexus, "policy_gate", None)
    registry = getattr(policy_gate, "registry", None)
    if not isinstance(registry, TrustedExecutionRegistry):
        registry = getattr(nexus, "_mcp_rw_grant_registry", None)
        if not isinstance(registry, TrustedExecutionRegistry):
            registry = TrustedExecutionRegistry()
            try:
                setattr(nexus, "_mcp_rw_grant_registry", registry)
            except Exception:
                pass

    grant = registry.issue_grant(
        tool_name=scoped_tool_id,
        task_id=task_id,
        action_id=action_id,
        fingerprint=fingerprint,
        source=ApprovalSource.USER_CLI,
        ttl_seconds=120,
    )
    return TrustedExecutionContext(
        task_id=task_id,
        action_id=action_id,
        tool_name=scoped_tool_id,
        action_fingerprint=fingerprint,
        approval_grant_id=grant.grant_id,
        registry=registry,
    )


def _iter_bridged_servers(nexus: Any) -> List[tuple[str, str, Any]]:
    mcp_adapter = _get_mcp_adapter(nexus)
    if mcp_adapter is None or not hasattr(mcp_adapter, "_servers"):
        return []
    servers = getattr(mcp_adapter, "_servers", {}) or {}
    items: List[tuple[str, str, Any]] = []
    for server_id in sorted(servers.keys()):
        if server_id in _NATIVE_OR_CUSTOM_MCP_SERVERS:
            continue
        spec = servers[server_id]
        if spec is None or not getattr(spec, "enabled", True):
            continue
        items.append((server_id, _bridged_prefix_for_server(server_id), spec))
    return items


def invalidate_bridged_mcp_cache(server_id: Optional[str] = None) -> None:
    if server_id is None:
        _BRIDGED_TOOLS_CACHE.clear()
    else:
        _BRIDGED_TOOLS_CACHE.pop(server_id, None)


async def _collect_bridged_stdio_tools(nexus: Any) -> List[Dict[str, Any]]:
    """Dynamically exposes allowlisted tools from every enabled McpNexusAdapter server via /api/v1/mcp."""
    import logging
    import time

    mcp_adapter = _get_mcp_adapter(nexus)
    if mcp_adapter is None:
        return []

    now = time.monotonic()
    collected: List[Dict[str, Any]] = []

    for server_id, prefix, spec in _iter_bridged_servers(nexus):
        cached = _BRIDGED_TOOLS_CACHE.get(server_id)
        if cached and (now - cached[0]) < _BRIDGED_TOOLS_CACHE_TTL_SEC:
            collected.extend(cached[1])
            continue

        allowed = set(getattr(spec, "allowed_tools", None) or [])
        if not allowed or "*" in allowed:
            continue
        server_defs: List[Dict[str, Any]] = []
        try:
            res = await mcp_adapter.execute("list_tools", {"server_id": server_id})
            raw_tools = []
            if getattr(res, "success", False):
                out = getattr(res, "output", None)
                if isinstance(out, dict):
                    raw_tools = out.get("tools") or []
                elif isinstance(out, list):
                    raw_tools = out
            for t in raw_tools:
                if not isinstance(t, dict):
                    continue
                t_name = str(t.get("name") or "").strip()
                if not t_name or t_name not in allowed:
                    continue
                schema = t.get("inputSchema") or t.get("input_schema") or {"type": "object", "properties": {}}
                server_defs.append(
                    {
                        "name": f"{prefix}{t_name}",
                        "description": f"[{server_id}] {(t.get('description') or '').strip()}",
                        "inputSchema": schema,
                    }
                )
        except Exception as exc:
            logging.getLogger("AZARK.API.MCP").debug("Bridged tools/list failed for %s: %s", server_id, exc)

        if not server_defs and allowed:
            for t_name in sorted(allowed):
                if t_name == "*":
                    continue
                server_defs.append(
                    {
                        "name": f"{prefix}{t_name}",
                        "description": f"[{server_id}] External MCP tool '{t_name}'.",
                        "inputSchema": {"type": "object", "properties": {}},
                    }
                )

        _BRIDGED_TOOLS_CACHE[server_id] = (now, server_defs)
        collected.extend(server_defs)

    return collected


async def _all_mcp_tool_definitions(nexus: Any = None) -> List[Dict[str, Any]]:
    from core.mcp.azark_mcp_server import list_azark_mcp_tool_definitions

    base = _mcp_tool_definitions()
    seen = {t.get("name") for t in base}
    for extra in await list_azark_mcp_tool_definitions():
        if extra.get("name") not in seen:
            base.append(extra)
            seen.add(extra.get("name"))
    if nexus is not None:
        for bridged in await _collect_bridged_stdio_tools(nexus):
            if bridged.get("name") not in seen:
                base.append(bridged)
                seen.add(bridged.get("name"))
    return base


@router.post("/mcp")
async def handle_mcp_jsonrpc(
    request: Request,
    principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
):
    """
    Streamable HTTP JSON-RPC 2.0 MCP endpoint for AZARK AIOS Shell (OpenCode).
    """
    nexus = getattr(request.app.state, "nexus", None)
    if nexus is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AZARK AIOS Nexus runtime is not initialized.",
        )

    try:
        payload = await request.json()
    except Exception:
        return _jsonrpc_err(None, -32700, "Parse error: invalid JSON payload", status_code=400)

    if not isinstance(payload, dict):
        return _jsonrpc_err(None, -32600, "Invalid Request: expected JSON-RPC object", status_code=400)

    method = str(payload.get("method") or "")
    req_id = payload.get("id")
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    incoming_sid = (request.headers.get("mcp-session-id") or "").strip()

    # 1. Initialize handshake (mints session ID)
    if method == "initialize":
        session_id = incoming_sid or uuid4().hex
        _ACTIVE_SESSIONS[session_id] = {
            "actor": principal.actor,
            "client": params.get("clientInfo") or {},
        }
        client_ver = str(params.get("protocolVersion") or SUPPORTED_PROTOCOL_VERSION)
        negotiated = client_ver if client_ver in ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05") else SUPPORTED_PROTOCOL_VERSION
        return _jsonrpc_ok(
            req_id,
            {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": SERVER_INSTRUCTIONS,
            },
            session_id=session_id,
        )

    # 2. Notifications (no 'id' field) -> HTTP 202 Accepted
    if req_id is None and method.startswith("notifications/"):
        return Response(status_code=status.HTTP_202_ACCEPTED)

    session_id = incoming_sid or "stateless"
    if incoming_sid and incoming_sid not in _ACTIVE_SESSIONS:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"jsonrpc": "2.0", "id": req_id, "error": {"code": -32001, "message": "MCP session expired or unknown"}},
        )

    if method == "ping":
        return _jsonrpc_ok(req_id, {}, session_id=incoming_sid or None)

    if method == "tools/list":
        return _jsonrpc_ok(
            req_id,
            {"tools": await _all_mcp_tool_definitions(nexus)},
            session_id=incoming_sid or None,
        )

    if method == "tools/call":
        tool_name = str(params.get("name") or "").strip()
        tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        if not tool_name:
            return _jsonrpc_err(req_id, -32602, "Invalid params: missing tool 'name'", session_id=incoming_sid or None)
        result = await _execute_mcp_tool(nexus, principal, tool_name, tool_args, session_id=session_id)
        return _jsonrpc_ok(req_id, result, session_id=incoming_sid or None)

    return _jsonrpc_err(req_id, -32601, f"Method not found: '{method}'", session_id=incoming_sid or None)


@router.get("/mcp")
async def mcp_stream_placeholder(
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
):
    """Per MCP Streamable HTTP spec, servers without standalone SSE push return 405 Method Not Allowed."""
    return Response(status_code=status.HTTP_405_METHOD_NOT_ALLOWED)


@router.delete("/mcp")
async def terminate_mcp_session(
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
):
    """Terminates an active MCP HTTP session cleanly when OpenCode closes."""
    sid = (request.headers.get("mcp-session-id") or "").strip()
    if sid:
        _ACTIVE_SESSIONS.pop(sid, None)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/mcp/servers")
async def list_registered_mcp_servers(
    request: Request,
    principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
):
    """Lists all MCP servers currently registered on McpNexusAdapter."""
    nexus = getattr(request.app.state, "nexus", None)
    if nexus is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AZARK AIOS Nexus runtime is not initialized.",
        )
    mcp_adapter = _get_mcp_adapter(nexus)
    if mcp_adapter is None or not hasattr(mcp_adapter, "_servers"):
        return {"servers": [], "total": 0}

    declarative_ids = set(getattr(mcp_adapter, "_declarative_server_ids", set()) or set())
    items = []
    for server_id in sorted(mcp_adapter._servers.keys()):
        spec = mcp_adapter._servers[server_id]
        bridged = server_id not in _NATIVE_OR_CUSTOM_MCP_SERVERS and bool(getattr(spec, "enabled", True))
        items.append(
            {
                "server_id": server_id,
                "transport": getattr(spec, "transport", "stdio"),
                "enabled": bool(getattr(spec, "enabled", True)),
                "read_only": bool(getattr(spec, "read_only", True)),
                "allowed_tools_count": len(getattr(spec, "allowed_tools", None) or []),
                "bridged_on_http_mcp": bridged,
                "bridged_prefix": _bridged_prefix_for_server(server_id) if bridged else None,
                "declarative": server_id in declarative_ids,
                "source_repo": getattr(spec, "source_repo", None),
            }
        )
    return {"servers": items, "total": len(items)}


@router.post("/mcp/servers/reload")
async def reload_declarative_mcp_servers(
    request: Request,
    principal: AuthPrincipal = Depends(require_role(Role.ADMIN)),
):
    """
    Hot-reloads declarative MCP servers from core/mcp/mcp_servers.json
    and clears the bridged tools/list TTL cache without restarting uvicorn.
    """
    from core.mcp.code_intelligence_mcp import reload_declarative_mcps

    nexus = getattr(request.app.state, "nexus", None)
    if nexus is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AZARK AIOS Nexus runtime is not initialized.",
        )
    mcp_adapter = _get_mcp_adapter(nexus)
    if mcp_adapter is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="McpNexusAdapter is not registered in NexusAdapterCatalog.",
        )

    workspace_root = getattr(getattr(nexus, "runtime_adapter", None), "workspace_root", None)
    try:
        summary = reload_declarative_mcps(mcp_adapter, workspace_root=workspace_root)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to reload declarative MCP registry: {exc}",
        ) from exc

    invalidate_bridged_mcp_cache()
    await _emit_native_mcp_event(
        nexus,
        "mcp.servers.reloaded",
        {"summary": summary, "total_servers": len(getattr(mcp_adapter, "_servers", {}))},
    )
    return {
        "status": "reloaded",
        "summary": summary,
        "total_servers": len(getattr(mcp_adapter, "_servers", {})),
    }


@router.get("/mcp/servers/{server_id}/tools")
async def inspect_mcp_server_tools(
    server_id: str,
    request: Request,
    principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
):
    """Performs a live tools/list handshake against a single registered MCP server."""
    import time

    nexus = getattr(request.app.state, "nexus", None)
    if nexus is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AZARK AIOS Nexus runtime is not initialized.",
        )
    mcp_adapter = _get_mcp_adapter(nexus)
    if mcp_adapter is None or not hasattr(mcp_adapter, "_servers"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="McpNexusAdapter is not initialized.",
        )

    spec = mcp_adapter._servers.get(server_id)
    if spec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"MCP server '{server_id}' is not registered.",
        )

    t0 = time.perf_counter()
    if server_id == "azark_local_tools":
        from core.mcp.azark_mcp_server import list_azark_mcp_tool_definitions

        raw_tools = await list_azark_mcp_tool_definitions()
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "status": "online",
            "data_state": "real",
            "server_id": server_id,
            "read_only": bool(getattr(spec, "read_only", True)),
            "transport": str(getattr(spec, "transport", "stdio")),
            "latency_ms": elapsed_ms,
            "tools_count": len(raw_tools),
            "tools": raw_tools,
        }

    if not bool(getattr(spec, "enabled", True)):
        return {
            "status": "disabled",
            "data_state": "real",
            "server_id": server_id,
            "read_only": bool(getattr(spec, "read_only", True)),
            "transport": str(getattr(spec, "transport", "stdio")),
            "latency_ms": 0.0,
            "tools_count": 0,
            "tools": [],
            "error": "Server is currently disabled.",
        }

    try:
        res = await asyncio.wait_for(
            mcp_adapter.execute("list_tools", {"server_id": server_id}),
            timeout=15.0,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if not getattr(res, "success", False):
            return {
                "status": "unavailable",
                "data_state": "unavailable",
                "server_id": server_id,
                "read_only": bool(getattr(spec, "read_only", True)),
                "transport": str(getattr(spec, "transport", "stdio")),
                "latency_ms": elapsed_ms,
                "tools_count": 0,
                "tools": [],
                "error": str(getattr(res, "error", None) or "MCP tools/list handshake failed."),
            }
        data = getattr(res, "output", None) or getattr(res, "data", None) or {}
        tools = data.get("tools", []) if isinstance(data, dict) else []
        return {
            "status": "online",
            "data_state": "real",
            "server_id": server_id,
            "read_only": bool(getattr(spec, "read_only", True)),
            "transport": str(getattr(spec, "transport", "stdio")),
            "latency_ms": elapsed_ms,
            "tools_count": len(tools),
            "tools": tools,
        }
    except asyncio.TimeoutError:
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "status": "unavailable",
            "data_state": "unavailable",
            "server_id": server_id,
            "read_only": bool(getattr(spec, "read_only", True)),
            "transport": str(getattr(spec, "transport", "stdio")),
            "latency_ms": elapsed_ms,
            "tools_count": 0,
            "tools": [],
            "error": "MCP tools/list handshake timed out after 15s.",
        }
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "status": "unavailable",
            "data_state": "unavailable",
            "server_id": server_id,
            "read_only": bool(getattr(spec, "read_only", True)),
            "transport": str(getattr(spec, "transport", "stdio")),
            "latency_ms": elapsed_ms,
            "tools_count": 0,
            "tools": [],
            "error": str(exc),
        }
