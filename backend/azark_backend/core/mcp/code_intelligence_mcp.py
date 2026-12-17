"""
AZARK OS — Read-only Code Intelligence MCP Registrations for McpNexusAdapter.
Wires offline, isolated STDIO servers:
  1. codebase_memory_ro (DeusData/codebase-memory-mcp): Tree-sitter + SQLite call/impact graph
  2. ast_grep_ro (ast-grep/ast-grep-mcp): Structural AST pattern & YAML rule search
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
import shutil
from typing import List, Optional

from nexus.infrastructure.adapters.mcp_adapter import (
    McpNexusAdapter,
    McpServerRegistration,
)

from core.mcp.tool_pinning import ToolPinStore

logger = logging.getLogger("AZARK.MCP.CodeIntelligence")
_UNRESOLVED_VARIABLE = re.compile(r"\$(?:\{[^}]+\}|[A-Za-z_][A-Za-z0-9_]*)")

# 14 non-destructive tools (excludes delete_project, manage_adr, ingest_traces)
CODEBASE_MEMORY_RO_TOOLS: List[str] = [
    "index_repository",
    "search_graph",
    "query_graph",
    "trace_path",
    "get_code_snippet",
    "get_file_outline",
    "get_graph_schema",
    "compare_graphs",
    "get_architecture",
    "search_code",
    "list_projects",
    "index_status",
    "check_index_coverage",
    "detect_changes",
]

CODEBASE_MEMORY_EXCLUDED_TOOLS = frozenset({"delete_project", "manage_adr", "ingest_traces"})

AST_GREP_RO_TOOLS: List[str] = [
    "dump_syntax_tree",
    "test_match_code_rule",
    "find_code",
    "find_code_by_rule",
]


def _default_workspace_root(workspace_root: Optional[str] = None) -> str:
    if workspace_root:
        return str(Path(workspace_root).expanduser().resolve())
    env_ws = os.getenv("AZARK_WORKSPACE_ROOT")
    if env_ws:
        return str(Path(env_ws).expanduser().resolve())
    return str(Path(__file__).resolve().parents[4])


def _resolve_codebase_memory_bin(explicit_bin: Optional[str] = None) -> Optional[Path]:
    candidates = [
        explicit_bin,
        os.getenv("AZARK_CODEBASE_MEMORY_BIN"),
        str(Path.home() / ".local" / "bin" / "codebase-memory-mcp"),
        shutil.which("codebase-memory-mcp"),
    ]
    for raw in candidates:
        if not raw:
            continue
        p = Path(raw).expanduser()
        if p.exists() and os.access(p, os.X_OK):
            return p.resolve()
    return None


def _resolve_ast_grep_paths(
    *,
    python_executable: Optional[str] = None,
    main_script: Optional[str] = None,
    ast_grep_bin: Optional[str] = None,
) -> Optional[tuple[Path, Path, Path]]:
    home = Path.home()
    py_candidates = [
        python_executable,
        os.getenv("AZARK_AST_GREP_MCP_PYTHON"),
        str(home / ".venvs" / "ast-grep-mcp" / "bin" / "python"),
    ]
    main_candidates = [
        main_script,
        os.getenv("AZARK_AST_GREP_MCP_MAIN"),
        str(home / ".local" / "share" / "azark-mcp" / "ast-grep-mcp" / "main.py"),
    ]
    sg_candidates = [
        ast_grep_bin,
        os.getenv("AZARK_AST_GREP_BIN"),
        str(home / ".venvs" / "ast-grep-mcp" / "bin" / "ast-grep"),
        shutil.which("ast-grep"),
    ]

    py_path = next((Path(c).expanduser() for c in py_candidates if c and Path(c).expanduser().exists()), None)
    main_path = next((Path(c).expanduser() for c in main_candidates if c and Path(c).expanduser().is_file()), None)
    sg_path = next(
        (Path(c).expanduser() for c in sg_candidates if c and Path(c).expanduser().exists() and os.access(Path(c).expanduser(), os.X_OK)),
        None,
    )
    if not (py_path and main_path and sg_path):
        return None
    return py_path, main_path.resolve(), sg_path.resolve()


def build_codebase_memory_mcp_registration(
    *,
    server_id: str = "codebase_memory_ro",
    workspace_root: Optional[str] = None,
    binary_path: Optional[str] = None,
    enabled: bool = True,
) -> Optional[McpServerRegistration]:
    """Builds a read-only STDIO McpServerRegistration for codebase-memory-mcp if installed."""
    bin_path = _resolve_codebase_memory_bin(binary_path)
    if bin_path is None:
        return None
    cwd = _default_workspace_root(workspace_root)
    return McpServerRegistration(
        server_id=server_id,
        transport="stdio",
        endpoint_or_cmd=str(bin_path),
        command=[str(bin_path)],
        cwd=cwd,
        allowed_tools=list(CODEBASE_MEMORY_RO_TOOLS),
        read_only=True,
        enabled=enabled,
        allow_localhost=True,
        timeout_seconds=120.0,
        max_output_bytes=262_144,
        protocol_mode="auto",
        source_repo="DeusData/codebase-memory-mcp",
    )


def build_ast_grep_mcp_registration(
    *,
    server_id: str = "ast_grep_ro",
    workspace_root: Optional[str] = None,
    python_executable: Optional[str] = None,
    main_script: Optional[str] = None,
    ast_grep_bin: Optional[str] = None,
    enabled: bool = True,
) -> Optional[McpServerRegistration]:
    """Builds a read-only STDIO McpServerRegistration for ast-grep-mcp if installed."""
    resolved = _resolve_ast_grep_paths(
        python_executable=python_executable,
        main_script=main_script,
        ast_grep_bin=ast_grep_bin,
    )
    if resolved is None:
        return None
    py_path, main_path, sg_path = resolved
    cwd = _default_workspace_root(workspace_root)
    return McpServerRegistration(
        server_id=server_id,
        transport="stdio",
        endpoint_or_cmd=f"{py_path} {main_path}",
        command=[str(py_path), str(main_path)],
        cwd=cwd,
        allowed_tools=list(AST_GREP_RO_TOOLS),
        extra_env={"AST_GREP_PATH": str(sg_path)},
        read_only=True,
        enabled=enabled,
        allow_localhost=True,
        timeout_seconds=45.0,
        max_output_bytes=131_072,
        protocol_mode="auto",
        source_repo="ast-grep/ast-grep-mcp",
    )


def register_code_intelligence_mcps(
    adapter: McpNexusAdapter,
    *,
    workspace_root: Optional[str] = None,
    pin_store: Optional[ToolPinStore] = None,
) -> List[str]:
    """Registers installed code-intelligence MCP servers onto McpNexusAdapter.

    When ``pin_store`` is supplied it is attached to the adapter as
    ``tool_pin_store`` and forwarded to declarative registration, where any
    declared ``tool_definitions`` are SHA-256-pinned/verified fail-closed
    before the server is registered.
    """
    if pin_store is not None:
        adapter.tool_pin_store = pin_store  # type: ignore[attr-defined]
    registered: List[str] = []
    for builder in (build_codebase_memory_mcp_registration, build_ast_grep_mcp_registration):
        spec = builder(workspace_root=workspace_root)
        if spec is not None:
            adapter.register_server(spec)
            registered.append(spec.server_id)
            logger.info(
                "Registered code-intelligence MCP server '%s' (%d tools, read_only=%s)",
                spec.server_id,
                len(spec.allowed_tools),
                spec.read_only,
            )
    registered.extend(
        register_declarative_mcps(adapter, workspace_root=workspace_root, pin_store=pin_store)
    )
    return registered


def _expand_path_vars(val: str, workspace_root: str) -> Optional[str]:
    expanded = val.replace("${AZARK_WORKSPACE_ROOT}", workspace_root).replace("${HOME}", str(Path.home()))
    expanded = os.path.expanduser(os.path.expandvars(expanded))
    if _UNRESOLVED_VARIABLE.search(expanded):
        return None
    return expanded


def register_declarative_mcps(
    adapter: McpNexusAdapter,
    *,
    config_path: Optional[str] = None,
    workspace_root: Optional[str] = None,
    pin_store: Optional[ToolPinStore] = None,
) -> List[str]:
    """
    Loads additional plug-and-play MCP server definitions from core/mcp/mcp_servers.json
    (or AZARK_MCP_SERVERS_CONFIG) and registers them directly onto McpNexusAdapter.

    When ``pin_store`` is supplied it is attached to the adapter as
    ``tool_pin_store``; a server entry may also declare ``tool_definitions``
    (name/description/inputSchema), which are pinned (TOFU) or verified
    fail-closed BEFORE registration — a drifted definition raises
    ``ToolPinMismatchError`` and the server is not registered.
    """
    if pin_store is not None:
        adapter.tool_pin_store = pin_store  # type: ignore[attr-defined]
    import json

    ws = _default_workspace_root(workspace_root)
    cfg_file = Path(
        config_path
        or os.getenv("AZARK_MCP_SERVERS_CONFIG")
        or str(Path(__file__).resolve().parent / "mcp_servers.json")
    ).expanduser()
    if not cfg_file.is_file():
        return []

    raw = json.loads(cfg_file.read_text(encoding="utf-8"))
    entries = raw.get("servers", []) if isinstance(raw, dict) else []
    registered: List[str] = []

    for item in entries:
        if not isinstance(item, dict) or not item.get("enabled", True):
            continue
        server_id = str(item.get("server_id") or "").strip()
        raw_allowed = item.get("allowed_tools")
        if (
            not server_id
            or not isinstance(raw_allowed, list)
            or not raw_allowed
            or any(not isinstance(tool, str) or not tool.strip() or tool.strip() == "*" for tool in raw_allowed)
        ):
            logger.warning("Skipping declarative MCP server without an exact tool allowlist.")
            continue
        cmd_values = [
            _expand_path_vars(str(command), ws)
            for command in (item.get("command") or [])
        ]
        if any(command is None for command in cmd_values):
            logger.warning("Skipping MCP server '%s' because a command variable is unresolved.", server_id)
            continue
        cmd = [str(command) for command in cmd_values]
        cwd = _expand_path_vars(str(item["cwd"]), ws) if item.get("cwd") else ws
        if cwd is None:
            logger.warning("Skipping MCP server '%s' because its working directory is unresolved.", server_id)
            continue
        expanded_env = {
            str(k): _expand_path_vars(str(v), ws)
            for k, v in (item.get("extra_env") or {}).items()
        }
        if any(value is None for value in expanded_env.values()):
            logger.warning("Skipping MCP server '%s' because an environment variable is unresolved.", server_id)
            continue
        extra_env = {key: str(value) for key, value in expanded_env.items()}
        endpoint = _expand_path_vars(
            str(item.get("endpoint_or_cmd") or " ".join(cmd)),
            ws,
        )
        if endpoint is None:
            logger.warning("Skipping MCP server '%s' because its endpoint is unresolved.", server_id)
            continue
        spec = McpServerRegistration(
            server_id=server_id,
            transport=str(item.get("transport") or "stdio"),
            endpoint_or_cmd=endpoint,
            command=cmd,
            cwd=cwd,
            allowed_tools=[tool.strip() for tool in raw_allowed],
            read_only=bool(item.get("read_only", True)),
            enabled=True,
            extra_env=extra_env,
            env_secret_keys=dict(item.get("env_secret_keys") or {}),
            allowed_hosts=list(item.get("allowed_hosts") or []),
            allow_localhost=bool(item.get("allow_localhost", True)),
            timeout_seconds=float(item.get("timeout_seconds", 45.0)),
            max_output_bytes=int(item.get("max_output_bytes", 131_072)),
            protocol_mode=str(item.get("protocol_mode") or "auto"),
            source_repo=item.get("source_repo"),
        )
        if pin_store is not None and item.get("tool_definitions") is not None:
            definitions = item["tool_definitions"]
            if not isinstance(definitions, list) or not all(
                isinstance(d, dict) for d in definitions
            ):
                raise ValueError(
                    f"MCP server '{server_id}' tool_definitions must be a list of "
                    "definition objects for hash pinning."
                )
            # Fail-closed: ToolPinMismatchError propagates and this server
            # is never registered with a drifted (rug-pulled) definition.
            pin_store.verify_tools(server_id, definitions)
        adapter.register_server(spec)
        tracked = getattr(adapter, '_declarative_server_ids', None)
        if not isinstance(tracked, set):
            tracked = set()
            setattr(adapter, '_declarative_server_ids', tracked)
        tracked.add(spec.server_id)
        registered.append(spec.server_id)
        logger.info("Registered declarative MCP server '%s' from %s", spec.server_id, cfg_file.name)

    return registered


def reload_declarative_mcps(
    adapter: McpNexusAdapter,
    *,
    config_path: Optional[str] = None,
    workspace_root: Optional[str] = None,
    pin_store: Optional[ToolPinStore] = None,
) -> dict[str, List[str]]:
    """
    Hot-reloads declarative MCP servers from core/mcp/mcp_servers.json without
    restarting the backend or touching built-in servers.
    """
    prev_ids = set(getattr(adapter, "_declarative_server_ids", set()) or set())
    servers_map = getattr(adapter, "_servers", {})
    for old_id in list(prev_ids):
        servers_map.pop(old_id, None)
    setattr(adapter, "_declarative_server_ids", set())

    loaded = register_declarative_mcps(
        adapter,
        config_path=config_path,
        workspace_root=workspace_root,
        pin_store=pin_store,
    )
    loaded_set = set(loaded)
    removed = sorted(prev_ids - loaded_set)
    added = sorted(loaded_set - prev_ids)
    kept = sorted(loaded_set & prev_ids)
    return {
        "loaded": loaded,
        "added": added,
        "updated": kept,
        "removed": removed,
    }
