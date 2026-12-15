"""
AZARK OS - Operational Codebase Knowledge Graph Router (/api/v1/codebase/*).
Provides low-latency graph queries, live source inspection, workspace-bounded
file editing, and on-demand repository re-indexing via codebase-memory-mcp.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import tempfile
from collections import Counter, defaultdict, deque
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Set, Tuple
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from uuid import uuid4

from core.security.api_auth import AuthPrincipal, Role, require_role
from core.security.execution_context import TrustedExecutionContext, TrustedExecutionRegistry
from core.security.founder_gate import manifest_hash
from core.security.policy_gate import ExecutionProfile, PendingApprovalStore, PolicyGate

logger = logging.getLogger("AZARK.API.CODEBASE_GRAPH")
router = APIRouter(prefix="/api/v1/codebase", tags=["Codebase Graph"])

READ_AUTH = require_role(Role.READ)
OPERATOR_AUTH = require_role(Role.OPERATOR)

# High-signal architectural labels shown by default before drilling into methods/functions
ARCHITECTURE_LABELS: frozenset[str] = frozenset(
    {
        "Project",
        "Branch",
        "Package",
        "Folder",
        "Module",
        "File",
        "Class",
        "Interface",
        "Route",
        "Type",
        "EnvVar",
        "DiagramElement",
    }
)

BLOCKED_PATH_PARTS: frozenset[str] = frozenset({".git", ".ssh", ".gnupg"})
BLOCKED_EXTENSIONS: frozenset[str] = frozenset(
    {".pem", ".key", ".p12", ".pfx", ".keystore", ".jks"}
)


class CodebaseEditRequest(BaseModel):
    file_path: str = Field(..., min_length=1, max_length=512)
    content: str = Field(..., max_length=1_500_000)
    project: Optional[str] = Field(default=None, max_length=160)
    approval_grant_id: Optional[UUID] = None
    founder_approval: Optional[Dict[str, Any]] = None


class CodebaseReindexRequest(BaseModel):
    project: Optional[str] = Field(default=None, max_length=160)
    mode: Literal["incremental", "full"] = "incremental"


_GRAPH_DB_REQUIRED_TABLES: frozenset[str] = frozenset({"projects", "nodes", "edges"})


def _is_graph_db(db_path: Path) -> bool:
    """True only when the SQLite file actually holds a codebase graph schema.

    The shared cache directory also holds unrelated databases (``activity.db``,
    ``_config.db``) whose mtime can be newest; picking one by mtime alone made
    every graph query fail with ``no such table: projects`` (HTTP 500).
    """
    try:
        conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True, timeout=2.0)
        try:
            tables = {
                str(row[0])
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    return _GRAPH_DB_REQUIRED_TABLES.issubset(tables)


def _resolve_graph_db_path(project_hint: Optional[str] = None) -> Optional[Path]:
    """Resolves the local codebase-memory-mcp SQLite database path safely.

    Only schema-valid graph databases are considered (newest first); an
    explicit ``AZARK_CODEBASE_MEMORY_DB`` that is missing or schema-invalid
    falls through to the validated cache scan instead of hard-failing.
    """
    explicit = os.getenv("AZARK_CODEBASE_MEMORY_DB", "").strip()
    if explicit:
        p = Path(explicit).expanduser()
        if p.is_file() and _is_graph_db(p):
            return p

    cache_dir = Path.home() / ".cache" / "codebase-memory-mcp"
    if not cache_dir.is_dir():
        return None

    candidates: List[Path] = []
    if project_hint:
        hinted = cache_dir / f"{project_hint}.db"
        if hinted.is_file():
            candidates.append(hinted)
    candidates.extend(
        sorted(cache_dir.glob("*.db"), key=lambda item: item.stat().st_mtime, reverse=True)
    )
    seen: Set[Path] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        if _is_graph_db(candidate):
            return candidate
    return None


def _open_readonly_sqlite(db_path: Path) -> sqlite3.Connection:
    """Opens the codebase-memory SQLite file in URI read-only mode to avoid write-lock conflicts."""
    conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True, timeout=2.0)
    conn.row_factory = sqlite3.Row
    return conn


def _clean_file_path(raw_value: Any) -> str:
    if raw_value is None:
        return ""
    text = str(raw_value).strip()
    return "" if text in {"", "{}"} else text


def _pick_project_row(conn: sqlite3.Connection, requested_project: Optional[str]) -> Optional[sqlite3.Row]:
    rows = conn.execute(
        "SELECT name, indexed_at, root_path FROM projects WHERE name NOT LIKE '%::missed' ORDER BY indexed_at DESC"
    ).fetchall()
    if not rows:
        return None
    if requested_project:
        for row in rows:
            if row["name"] == requested_project:
                return row
    # Prefer the project indexed from THIS checkout (stale databases indexed
    # from a previous workspace root must not shadow the active repository).
    repo_root = Path(__file__).resolve().parents[4]
    for row in rows:
        raw_root = str(row["root_path"] or "").strip()
        if raw_root and Path(raw_root).expanduser().resolve() == repo_root:
            return row
    return rows[0]


def _db_project_root(
    project_hint: Optional[str] = None, db_path: Optional[Path] = None
) -> Optional[Path]:
    """Returns the DB-recorded root for the hinted project, or None (never raises)."""
    resolved_db = db_path or _resolve_graph_db_path(project_hint)
    if not resolved_db or not resolved_db.is_file():
        return None
    try:
        conn = _open_readonly_sqlite(resolved_db)
        try:
            row = _pick_project_row(conn, project_hint)
            if row and row["root_path"]:
                candidate = Path(str(row["root_path"])).expanduser()
                if candidate.is_dir():
                    return candidate.resolve()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return None


def _resolve_workspace_root(project_hint: Optional[str] = None, db_path: Optional[Path] = None) -> Path:
    """Resolves the active repository root without trusting a stale DB root.

    Precedence: ``AZARK_WORKSPACE_ROOT`` env, then the DB root for an
    explicitly hinted project, then this checkout's own repo root
    (``Path(__file__).resolve().parents[4]`` — correct by construction for
    the running code), then any DB-recorded root as a last resort.
    """
    env_ws = os.getenv("AZARK_WORKSPACE_ROOT", "").strip()
    if env_ws:
        return Path(env_ws).expanduser().resolve()

    if project_hint:
        hinted_root = _db_project_root(project_hint, db_path)
        if hinted_root is not None:
            return hinted_root

    repo_root = Path(__file__).resolve().parents[4]
    if repo_root.is_dir():
        return repo_root

    db_root = _db_project_root(project_hint, db_path)
    if db_root is not None:
        return db_root

    return repo_root


def _resolve_safe_workspace_file(rel_or_abs: str, workspace_root: Path) -> Path:
    """Validates that a target file stays inside workspace_root and never touches secrets."""
    raw = rel_or_abs.strip()
    if not raw or raw in {"{}", "."}:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid file path.")

    workspace_root = workspace_root.resolve()
    candidate = Path(raw)
    target = (workspace_root / candidate).resolve() if not candidate.is_absolute() else candidate.resolve()

    if not target.is_relative_to(workspace_root):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Path escapes the authorized workspace boundary.",
        )

    rel_parts = target.relative_to(workspace_root).parts
    if any(part in BLOCKED_PATH_PARTS for part in rel_parts):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access to protected repository internals is blocked.",
        )

    lower_name = target.name.lower()
    if lower_name == ".env" or (lower_name.startswith(".env.") and lower_name != ".env.example"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Direct access to secret environment files is blocked.",
        )
    if target.suffix.lower() in BLOCKED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Direct access to private key files is blocked.",
        )

    return target


def _collect_local_neighborhood(
    edges: List[Tuple[int, int, int, str]],
    focus_id: int,
    hops: int,
) -> Set[int]:
    """Runs bounded BFS over the undirected projection of edges to build an Obsidian-style local graph."""
    adjacency: Dict[int, List[int]] = defaultdict(list)
    for _eid, src, dst, _etype in edges:
        adjacency[src].append(dst)
        adjacency[dst].append(src)

    visited: Set[int] = {focus_id}
    queue: deque[Tuple[int, int]] = deque([(focus_id, 0)])
    while queue:
        current, depth = queue.popleft()
        if depth >= hops:
            continue
        for neighbor in adjacency.get(current, ()):
            if neighbor not in visited:
                visited.add(neighbor)
                queue.append((neighbor, depth + 1))
    return visited


def _unavailable_graph_payload(project: Optional[str], mode: str) -> Dict[str, Any]:
    """Graceful empty-graph payload used when no valid graph DB can be read (never HTTP 500)."""
    return {
        "db_available": False,
        "project": project or "",
        "indexed_at": None,
        "root_path": "",
        "mode": mode,
        "stats": {
            "total_nodes": 0,
            "total_edges": 0,
            "returned_nodes": 0,
            "returned_edges": 0,
            "label_counts": {},
            "edge_type_counts": {},
        },
        "nodes": [],
        "edges": [],
    }


def load_codebase_graph(
    *,
    db_path: Optional[Path] = None,
    project: Optional[str] = None,
    mode: Literal["architecture", "full"] = "architecture",
    labels: Optional[List[str]] = None,
    search: Optional[str] = None,
    focus_id: Optional[int] = None,
    hops: int = 1,
    max_nodes: int = 5500,
    max_edges: int = 25000,
) -> Dict[str, Any]:
    """Reads and filters the codebase graph directly from SQLite."""
    resolved_db = db_path or _resolve_graph_db_path(project)
    if resolved_db is None or not resolved_db.is_file():
        return _unavailable_graph_payload(project, mode)

    try:
        conn = _open_readonly_sqlite(resolved_db)
    except sqlite3.Error:
        return _unavailable_graph_payload(project, mode)
    try:
        proj_row = _pick_project_row(conn, project)
        if proj_row is None:
            return {
                "db_available": True,
                "project": "",
                "indexed_at": None,
                "root_path": "",
                "mode": mode,
                "stats": {
                    "total_nodes": 0,
                    "total_edges": 0,
                    "returned_nodes": 0,
                    "returned_edges": 0,
                    "label_counts": {},
                    "edge_type_counts": {},
                },
                "nodes": [],
                "edges": [],
            }

        proj_name = str(proj_row["name"])
        raw_nodes = conn.execute(
            """
            SELECT id, label, name, qualified_name, file_path, start_line, end_line
            FROM nodes
            WHERE project = ?
            """,
            (proj_name,),
        ).fetchall()
        raw_edges = conn.execute(
            """
            SELECT id, source_id, target_id, type
            FROM edges
            WHERE project = ?
            """,
            (proj_name,),
        ).fetchall()
    except sqlite3.Error:
        return _unavailable_graph_payload(project, mode)
    finally:
        conn.close()

    total_nodes = len(raw_nodes)
    total_edges = len(raw_edges)
    label_counts = Counter(str(r["label"] or "Unknown") for r in raw_nodes)
    edge_type_counts = Counter(str(r["type"] or "RELATED") for r in raw_edges)

    edge_tuples: List[Tuple[int, int, int, str]] = [
        (int(e["id"]), int(e["source_id"]), int(e["target_id"]), str(e["type"] or "RELATED"))
        for e in raw_edges
    ]

    focus_ids: Optional[Set[int]] = None
    if focus_id is not None:
        focus_ids = _collect_local_neighborhood(edge_tuples, focus_id, hops=max(1, min(hops, 2)))

    allowed_labels: Optional[Set[str]] = None
    if labels:
        allowed_labels = {lbl.strip() for lbl in labels if lbl.strip()}
    elif focus_ids is None and mode == "architecture":
        allowed_labels = set(ARCHITECTURE_LABELS)

    search_needle = (search or "").strip().lower()

    selected_rows: List[sqlite3.Row] = []
    for row in raw_nodes:
        nid = int(row["id"])
        lbl = str(row["label"] or "Unknown")
        if focus_ids is not None and nid not in focus_ids:
            continue
        if allowed_labels is not None and lbl not in allowed_labels:
            continue
        if search_needle:
            haystack = " ".join(
                (
                    str(row["name"] or ""),
                    str(row["qualified_name"] or ""),
                    _clean_file_path(row["file_path"]),
                    lbl,
                )
            ).lower()
            if search_needle not in haystack:
                continue
        selected_rows.append(row)

    if len(selected_rows) > max_nodes:
        selected_rows.sort(
            key=lambda r: (0 if (focus_id is not None and int(r["id"]) == focus_id) else 1, int(r["id"]))
        )
        selected_rows = selected_rows[:max_nodes]

    kept_ids: Set[int] = {int(r["id"]) for r in selected_rows}
    filtered_edges: List[Dict[str, Any]] = []
    degree_map: Counter[int] = Counter()

    for eid, src, dst, etype in edge_tuples:
        if src in kept_ids and dst in kept_ids and src != dst:
            filtered_edges.append(
                {
                    "id": eid,
                    "source": src,
                    "target": dst,
                    "type": etype,
                }
            )
            degree_map[src] += 1
            degree_map[dst] += 1
            if len(filtered_edges) >= max_edges:
                break

    nodes_payload: List[Dict[str, Any]] = [
        {
            "id": int(r["id"]),
            "label": str(r["label"] or "Unknown"),
            "name": str(r["name"] or ""),
            "qualified_name": str(r["qualified_name"] or ""),
            "file_path": _clean_file_path(r["file_path"]),
            "start_line": int(r["start_line"] or 0),
            "end_line": int(r["end_line"] or 0),
            "degree": int(degree_map.get(int(r["id"]), 0)),
        }
        for r in selected_rows
    ]

    return {
        "db_available": True,
        "project": proj_name,
        "indexed_at": proj_row["indexed_at"],
        "root_path": str(proj_row["root_path"] or ""),
        "mode": "local" if focus_id is not None else mode,
        "stats": {
            "total_nodes": total_nodes,
            "total_edges": total_edges,
            "returned_nodes": len(nodes_payload),
            "returned_edges": len(filtered_edges),
            "label_counts": dict(label_counts.most_common()),
            "edge_type_counts": dict(edge_type_counts.most_common()),
        },
        "nodes": nodes_payload,
        "edges": filtered_edges,
    }


@router.get("/graph")
async def get_codebase_graph(
    mode: Literal["architecture", "full"] = Query(default="architecture"),
    labels: Optional[str] = Query(default=None, description="Comma-separated node labels"),
    search: Optional[str] = Query(default=None, max_length=160),
    focus_id: Optional[int] = Query(default=None, ge=1),
    hops: int = Query(default=1, ge=1, le=2),
    project: Optional[str] = Query(default=None, max_length=160),
    max_nodes: int = Query(default=5500, ge=100, le=10000),
    max_edges: int = Query(default=25000, ge=100, le=30000),
    _principal: AuthPrincipal = Depends(READ_AUTH),
) -> Dict[str, Any]:
    """Returns the indexed codebase knowledge graph for Sigma.js visualization."""
    parsed_labels = [x.strip() for x in labels.split(",") if x.strip()] if labels else None
    return load_codebase_graph(
        project=project,
        mode=mode,
        labels=parsed_labels,
        search=search,
        focus_id=focus_id,
        hops=hops,
        max_nodes=max_nodes,
        max_edges=max_edges,
    )


@router.get("/snippet")
async def get_codebase_snippet(
    file_path: str = Query(..., min_length=1, max_length=512),
    start_line: int = Query(default=1, ge=0),
    end_line: int = Query(default=0, ge=0),
    full_file: bool = Query(default=False),
    project: Optional[str] = Query(default=None, max_length=160),
    _principal: AuthPrincipal = Depends(READ_AUTH),
) -> Dict[str, Any]:
    """Returns the live source file content (or focused symbol slice) for a graph node."""
    workspace_root = _resolve_workspace_root(project)
    target = _resolve_safe_workspace_file(file_path, workspace_root)
    if not target.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source file not found.")

    try:
        raw_text = target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc

    lines = raw_text.splitlines()
    total_lines = len(lines)

    if full_file or total_lines <= 600:
        return {
            "file_path": str(target.relative_to(workspace_root)),
            "total_lines": total_lines,
            "start_line": 1,
            "end_line": total_lines,
            "truncated": False,
            "editable": len(raw_text) <= 1_500_000,
            "content": raw_text,
        }

    s_idx = max(1, start_line - 15) if start_line > 0 else 1
    e_idx = min(total_lines, (end_line + 25) if end_line >= s_idx else (s_idx + 220))
    sliced = "\n".join(lines[s_idx - 1 : e_idx])
    return {
        "file_path": str(target.relative_to(workspace_root)),
        "total_lines": total_lines,
        "start_line": s_idx,
        "end_line": e_idx,
        "truncated": True,
        "editable": False,
        "content": sliced,
    }


@router.post("/edit")
async def edit_codebase_file(
    body: CodebaseEditRequest,
    request: Request,
    principal: AuthPrincipal = Depends(OPERATOR_AUTH),
) -> Dict[str, Any]:
    """Atomically writes updated source content through PolicyGate & single-use TrustedExecutionContext."""
    workspace_root = _resolve_workspace_root(body.project)
    relative_path = body.file_path.strip().replace("\n", "").replace("\r", "")[:512]

    def audit(status_value: str, grant_id: Optional[UUID]) -> None:
        logger.info(
            "Codebase edit audit path=%s actor=%s role=%s grant_id=%s status=%s",
            relative_path,
            principal.actor,
            principal.role.name,
            str(grant_id) if grant_id else "missing",
            status_value,
        )

    try:
        target = _resolve_safe_workspace_file(body.file_path, workspace_root)
    except HTTPException:
        audit("blocked", body.approval_grant_id)
        raise
    relative_path = target.relative_to(workspace_root).as_posix()
    if not target.parent.is_dir():
        audit("blocked", body.approval_grant_id)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Parent directory does not exist.")

    nexus = getattr(request.app.state, "nexus", None)
    gate = getattr(request.app.state, "policy_gate", None)
    if gate is None:
        gate = getattr(nexus, "policy_gate", None) if nexus is not None else None
    if gate is None:
        gate = PolicyGate(registry=TrustedExecutionRegistry(), store=PendingApprovalStore())

    grant_id = body.approval_grant_id
    if grant_id is None or not isinstance(gate.registry, TrustedExecutionRegistry):
        audit("blocked", grant_id)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="A valid single-use codebase edit grant is required.",
        )

    profile = (
        ExecutionProfile.INTERACTIVE_ADMIN
        if principal.role >= Role.ADMIN
        else ExecutionProfile.OPERATOR_REALTIME
    )
    task_id = f"codebase-edit:{principal.actor}:{principal.role.name}"
    edit_args = {
        "file_path": relative_path,
        "content": body.content,
        "actor": principal.actor,
        "role": principal.role.name,
        "operation": "codebase_edit",
    }
    policy_ctx = gate.evaluate_role_capability_trust(
        profile=profile,
        tool_name="write_file",
        arguments={"file_path": relative_path},
        workspace_root=str(workspace_root),
        task_id=task_id,
        action_id=f"edit-{uuid4().hex[:12]}",
    )
    if policy_ctx is None:
        audit("blocked", grant_id)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"PolicyGate[{profile.value}] denied codebase file mutation for '{body.file_path}'.",
        )

    gate.registry.revoke_grant(policy_ctx.approval_grant_id, "Temporary codebase policy preflight grant")
    grant = gate.registry.get_grant(grant_id)
    if (
        grant is None
        or grant.tool_name != "write_file"
        or grant.task_id != task_id
        or grant.target_path != relative_path
    ):
        audit("blocked", grant_id)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The supplied grant is not bound to this codebase edit.",
        )
    trust_ctx = TrustedExecutionContext(
        task_id=grant.task_id,
        action_id=grant.action_id,
        tool_name=grant.tool_name,
        action_fingerprint=grant.action_fingerprint,
        target_path=grant.target_path,
        founder_approval=body.founder_approval,
        approval_grant_id=grant.grant_id,
        registry=gate.registry,
    )

    tmp_name: Optional[str] = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".azark_edit_", dir=str(target.parent))
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(body.content)
        if _resolve_safe_workspace_file(body.file_path, workspace_root) != target:
            audit("blocked", grant_id)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="The target path changed before the edit could be applied.",
            )
        auth_ok, auth_err = trust_ctx.verify_authorization(
            "write_file",
            edit_args,
            target_path=relative_path,
            founder_target_scope=relative_path,
            founder_manifest_hash=manifest_hash(body.content),
        )
        if not auth_ok:
            audit("blocked", grant_id)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"TrustedExecutionContext grant consumption failed: {auth_err}",
            )
        os.replace(tmp_name, target)
        tmp_name = None
    except HTTPException:
        if tmp_name and os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    except Exception as exc:
        if tmp_name and os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc

    audit("saved", trust_ctx.approval_grant_id)
    return {
        "status": "saved",
        "file_path": str(target.relative_to(workspace_root)),
        "bytes_written": len(body.content.encode("utf-8")),
        "total_lines": len(body.content.splitlines()),
        "grant_id": str(trust_ctx.approval_grant_id),
    }


def _resolve_mcp_adapter(nexus: Any) -> Any:
    """Resolve the mounted MCP protocol adapter across NexusGateway storage layouts."""
    if nexus is None:
        return None
    for direct_attr in ("mcp_adapter", "mcp_protocol"):
        direct = getattr(nexus, direct_attr, None)
        if direct is not None:
            return direct
    for map_attr in ("adapters", "_adapters", "isolated_adapters", "mounted_adapters"):
        mapping = getattr(nexus, map_attr, None)
        if isinstance(mapping, dict) and mapping.get("mcp_protocol") is not None:
            return mapping["mcp_protocol"]
    for reg_attr in ("adapter_catalog", "adapter_registry", "registry", "nexus_adapters"):
        reg = getattr(nexus, reg_attr, None)
        if reg is None:
            continue
        getter = getattr(reg, "get", None)
        if callable(getter):
            found = getter("mcp_protocol")
            if found is not None:
                return found
        inner = getattr(reg, "_adapters", None) or getattr(reg, "adapters", None)
        if isinstance(inner, dict) and inner.get("mcp_protocol") is not None:
            return inner["mcp_protocol"]
    return None


@router.post("/reindex")
async def reindex_codebase_graph(
    body: CodebaseReindexRequest,
    request: Request,
    _principal: AuthPrincipal = Depends(OPERATOR_AUTH),
) -> Dict[str, Any]:
    """Triggers live repository re-indexing via the registered codebase_memory_ro MCP server."""
    nexus = getattr(request.app.state, "nexus", None)
    mcp_adapter = _resolve_mcp_adapter(nexus)
    if mcp_adapter is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="MCP runtime adapter is not initialized.",
        )

    workspace_root = _resolve_workspace_root(body.project)
    try:
        exec_res = await mcp_adapter.execute(
            "call_tool",
            {
                "server_id": "codebase_memory_ro",
                "tool_name": "index_repository",
                "arguments": {"repo_path": str(workspace_root), "mode": body.mode},
            },
        )
        if hasattr(exec_res, "success") and not exec_res.success:
            raise RuntimeError(getattr(exec_res, "error", None) or "index_repository execution failed")
        result = getattr(exec_res, "output", getattr(exec_res, "data", exec_res))
    except Exception as exc:
        logger.warning("Codebase re-index failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Codebase re-index failed: {exc}",
        ) from exc

    return {
        "status": "reindexed",
        "repo_path": str(workspace_root),
        "mode": body.mode,
        "result": result,
    }
