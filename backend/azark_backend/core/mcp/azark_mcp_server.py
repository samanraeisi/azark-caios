"""
AZARK OS — Decorator-driven MCP Tool Server (official Python MCP SDK v2.x).
Replaces hand-written JSON Schemas with @mcp.tool() type-inferred tools and
provides a ready-to-use McpServerRegistration helper for McpNexusAdapter.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
import inspect
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from mcp.server.mcpserver import MCPServer

from nexus.infrastructure.adapters.mcp_adapter import (
    McpNexusAdapter,
    McpServerRegistration,
)

mcp = MCPServer(
    "azark-os-tools",
    instructions="Unified read-only AZARK OS tool server for shell history and workspace inspection.",
)

_CURRENT_NEXUS: ContextVar[Any] = ContextVar("azark_mcp_current_nexus", default=None)

_DEFAULT_WORKSPACE = Path(os.getenv("AZARK_WORKSPACE_ROOT", str(Path(__file__).resolve().parents[3]))).resolve()


def _resolve_workspace_root(workspace_dir: Optional[str] = None) -> Path:
    if workspace_dir:
        return Path(workspace_dir).resolve()
    env_ws = os.getenv("AZARK_WORKSPACE_ROOT")
    if env_ws:
        return Path(env_ws).resolve()
    return _DEFAULT_WORKSPACE


def _safe_join(root: Path, relative_path: str) -> Path:
    target = (root / relative_path).resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"Path '{relative_path}' escapes workspace root '{root}'.")
    return target


@mcp.tool()
def get_shell_history(
    project_dir: Optional[str] = None,
    limit_sessions: int = 3,
    limit_messages: int = 6,
) -> Dict[str, Any]:
    """Read recent persisted OpenCode shell sessions and messages from opencode.db."""
    import nexus.application.hermes.core as hermes_core

    target_cls = next(
        obj
        for _, obj in inspect.getmembers(hermes_core, inspect.isclass)
        if hasattr(obj, "get_shell_history_context")
    )
    engine = target_cls.__new__(target_cls)
    return engine.get_shell_history_context(
        project_dir=str(_resolve_workspace_root(project_dir)),
        limit_sessions=max(1, min(limit_sessions, 10)),
        limit_messages=max(1, min(limit_messages, 25)),
    )


@mcp.tool()
def inspect_workspace_file(
    relative_path: str,
    start_line: int = 1,
    max_lines: int = 120,
) -> str:
    """Safely read a slice of a text file inside the active AZARK workspace."""
    root = _resolve_workspace_root()
    target = _safe_join(root, relative_path)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {relative_path}")
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    start_idx = max(0, start_line - 1)
    end_idx = start_idx + max(1, min(max_lines, 400))
    return "\n".join(lines[start_idx:end_idx])


@mcp.tool()
def list_workspace_files(
    relative_dir: str = ".",
    max_entries: int = 60,
) -> List[str]:
    """List files and directories inside a relative directory within the active AZARK workspace."""
    root = _resolve_workspace_root()
    target = _safe_join(root, relative_dir)
    if not target.is_dir():
        raise NotADirectoryError(f"Not a directory: {relative_dir}")
    entries: List[str] = []
    for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        if child.name in {".git", ".venv", "node_modules", "__pycache__"}:
            continue
        suffix = "/" if child.is_dir() else ""
        entries.append(f"{child.relative_to(root)}{suffix}")
        if len(entries) >= max(1, min(max_entries, 200)):
            break
    return entries




@mcp.tool()
async def kiwix_search(
    query: str,
    archive_filter: Optional[str] = None,
    limit: int = 6,
) -> Dict[str, Any]:
    """Search AZARK's local offline Kiwix ZIM library (FastAPI, Python, PostgreSQL, Docker, Redis, React, Next.js, TypeScript, PyTorch, NumPy, Git, Bash, Wikipedia)."""
    q = (query or "").strip()
    if not q:
        raise ValueError("Missing required argument 'query'.")
    clamped_limit = max(1, min(int(limit), 15))
    tool_kwargs: Dict[str, Any] = {"query": q, "limit": clamped_limit}
    if archive_filter and archive_filter.strip():
        tool_kwargs["archive_filter"] = archive_filter.strip()

    nexus = _CURRENT_NEXUS.get()
    tool_registry = getattr(nexus, "tool_registry", None) if nexus is not None else None
    if tool_registry is not None:
        res = await asyncio.to_thread(tool_registry.execute_tool, "kiwix_search", **tool_kwargs)
        if not res.success:
            raise RuntimeError(res.error_message or "kiwix_search failed")
        return {"evidence": res.evidence, **(res.data or {})}

    # Standalone STDIO fallback via KiwixNexusAdapter
    from nexus.infrastructure.adapters.kiwix_adapter import KiwixNexusAdapter

    adapter = KiwixNexusAdapter()
    adapter_res = await adapter.execute("search", tool_kwargs)
    if not adapter_res.success:
        raise RuntimeError(adapter_res.error or "kiwix_search failed")
    output = adapter_res.output
    return output if isinstance(output, dict) else {"results": output}


@mcp.tool()
async def memory_resolve_context(
    query: str,
    depth: Literal["L0", "L1", "L2"] = "L1",
    limit: int = 4,
) -> Dict[str, Any]:
    """Resolve progressive L0/L1/L2 grounded context across Qdrant semantic memory, ControlledMemoryPromoter, Neo4j graph, Code AST, and Kiwix."""
    from nexus.application.context_resolver import ContextDepth, UnifiedContextResolver

    q = (query or "").strip()
    if not q:
        raise ValueError("Missing required argument 'query'.")
    depth_raw = str(depth or "L1").upper()
    try:
        parsed_depth = ContextDepth(depth_raw)
    except ValueError:
        parsed_depth = ContextDepth.L1
    clamped_limit = max(1, min(int(limit or 4), 10))

    nexus = _CURRENT_NEXUS.get()
    resolver = (
        getattr(getattr(nexus, "operator", None), "context_resolver", None)
        if nexus is not None
        else None
    ) or UnifiedContextResolver()
    pkg = await resolver.resolve(query=q, depth=parsed_depth, limit=clamped_limit)
    return pkg.model_dump(mode="json")


_REGISTERED_TOOL_NAMES = [
    "get_shell_history",
    "inspect_workspace_file",
    "list_workspace_files",
    "kiwix_search",
    "memory_resolve_context",
]


def build_azark_local_mcp_registration(
    *,
    server_id: str = "azark_local_tools",
    python_executable: Optional[str] = None,
    backend_cwd: Optional[str] = None,
    enabled: bool = True,
) -> McpServerRegistration:
    """Builds a standard McpServerRegistration (STDIO) for McpNexusAdapter."""
    py_exe = python_executable or sys.executable
    cwd = backend_cwd or str(Path(__file__).resolve().parents[2])
    return McpServerRegistration(
        server_id=server_id,
        transport="stdio",
        endpoint_or_cmd=f"{py_exe} -m core.mcp.azark_mcp_server",
        command=[py_exe, "-m", "core.mcp.azark_mcp_server"],
        cwd=cwd,
        allowed_tools=list(_REGISTERED_TOOL_NAMES),
        read_only=True,
        enabled=enabled,
        allow_localhost=True,
        protocol_mode="auto",
        source_repo="local/azark_mcp_server",
    )


def register_azark_local_mcp(
    adapter: McpNexusAdapter,
    *,
    server_id: str = "azark_local_tools",
    python_executable: Optional[str] = None,
    enabled: bool = True,
) -> McpServerRegistration:
    """Registers the decorator-driven AZARK MCPServer directly onto McpNexusAdapter."""
    spec = build_azark_local_mcp_registration(
        server_id=server_id,
        python_executable=python_executable,
        enabled=enabled,
    )
    adapter.register_server(spec)
    return spec




async def list_azark_mcp_tool_definitions(
    *,
    pin_store: Any = None,
    server_name: str = "azark_local_tools",
) -> List[Dict[str, Any]]:
    """Return OpenAI/MCP JSON-RPC tool definitions auto-generated from @mcp.tool().

    When a ``ToolPinStore`` is supplied, every definition is verified against
    its SHA-256 pin (TOFU on first sight) and a drifted definition raises
    ``ToolPinMismatchError`` fail-closed instead of being returned.
    """
    tools = await mcp.list_tools()
    defs: List[Dict[str, Any]] = []
    for t in tools:
        schema = (
            getattr(t, "inputSchema", None)
            or getattr(t, "input_schema", None)
            or {"type": "object", "properties": {}}
        )
        defs.append(
            {
                "name": t.name,
                "description": (t.description or "").strip(),
                "inputSchema": schema,
            }
        )
    if pin_store is not None:
        pin_store.verify_tools(server_name, defs)
    return defs


async def is_azark_mcp_tool(tool_name: str) -> bool:
    tools = await mcp.list_tools()
    return any(t.name == tool_name for t in tools)


async def call_azark_mcp_tool(
    tool_name: str,
    arguments: Optional[Dict[str, Any]] = None,
    *,
    nexus: Any = None,
) -> Any:
    """Invoke a @mcp.tool() registered on MCPServer and normalize the result to JSON-safe data."""
    import json

    token = _CURRENT_NEXUS.set(nexus)
    try:
        raw = await mcp.call_tool(tool_name, arguments or {})
    finally:
        _CURRENT_NEXUS.reset(token)
    # mcp v2.x call_tool may return (content_blocks, structured_dict) or CallToolResult or list
    if isinstance(raw, tuple) and len(raw) == 2:
        blocks, structured = raw
        if structured is not None:
            return structured
        raw = blocks
    if hasattr(raw, "structuredContent") and getattr(raw, "structuredContent") is not None:
        return getattr(raw, "structuredContent")
    if hasattr(raw, "content"):
        raw = getattr(raw, "content")

    if isinstance(raw, list):
        texts = [getattr(b, "text", str(b)) for b in raw]
        if len(texts) == 1:
            try:
                return json.loads(texts[0])
            except Exception:
                return {"result": texts[0]}
        return {"results": texts}
    return raw


if __name__ == "__main__":
    mcp.run(transport="stdio")
