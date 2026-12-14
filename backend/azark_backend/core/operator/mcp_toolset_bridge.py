"""
Policy-aware MCP toolset bridge for PydanticOperatorPlanner (AZARK OS).
Supports both the canonical AZARK `mcp_servers.json` schema (`servers` list with
`server_id`, list `command`, `extra_env`, `cwd`, `read_only`) and legacy
`mcpServers` map schemas, with fail-closed read-only filtering by default.
"""

from __future__ import annotations

import copy
import dataclasses
import inspect
import json
import logging
import os
import re
import shlex
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

try:  # Output redaction is a hard fail-closed layer on every tool result.
    from core.security.output_redactor import redact_payload, redact_text
except Exception:  # pragma: no cover - alternate package layout fallback
    from ..security.output_redactor import redact_payload, redact_text  # type: ignore

try:
    from pydantic_ai.toolsets.wrapper import WrapperToolset as _BaseWrapperToolset
except Exception:  # pragma: no cover - pydantic-ai unavailable in some envs
    _BaseWrapperToolset = None  # type: ignore[assignment]

logger = logging.getLogger("AZARK.Operator.MCPBridge")
_UNRESOLVED_VARIABLE = re.compile(r"\$(?:\{[^}]+\}|[A-Za-z_][A-Za-z0-9_]*)")

_MUTATING_PREFIXES = (
    "write_",
    "create_",
    "update_",
    "edit_",
    "patch_",
    "delete_",
    "remove_",
    "rm_",
    "exec_",
    "run_",
    "shell_",
    "apply_",
    "kill_",
    "drop_",
    "truncate_",
    "move_",
    "set_",
    "insert_",
    "upsert_",
    "commit_",
    "push_",
    "checkout_",
)

_MUTATING_KEYWORDS = (
    "write",
    "delete",
    "remove",
    "patch",
    "apply_patch",
    "execute_command",
    "run_command",
    "run_shell",
    "start_process",
    "terminal",
    "modify",
    "mutate",
)

_MUTATING_TOKENS = frozenset(
    {
        "add",
        "apply",
        "checkout",
        "commit",
        "create",
        "delete",
        "dispatch",
        "drop",
        "edit",
        "evaluations",
        "execute",
        "executions",
        "exec",
        "insert",
        "interact",
        "kill",
        "manage",
        "merge",
        "move",
        "patch",
        "push",
        "remove",
        "reset",
        "rm",
        "run",
        "set",
        "shell",
        "store",
        "terminate",
        "test",
        "truncate",
        "update",
        "upsert",
        "versions",
        "write",
    }
)


# ---------------------------------------------------------------------------
# Output-redaction hook: every MCP tool result is scrubbed before it can
# enter LLM context. This is layered on top of (never instead of) the
# fail-closed PolicyGate / read-only isolation logic below.
# ---------------------------------------------------------------------------


def redact_mcp_tool_result(result: Any) -> Any:
    """Redact secrets/OTPs from a single MCP tool execution result."""
    if isinstance(result, str):
        return redact_text(result)
    redacted = redact_payload(result)
    if redacted is not result or result is None or isinstance(
        result, (str, bytes, bytearray, dict, list, tuple, set, frozenset, bool, int, float)
    ):
        return redacted
    # Fallback for slot-based / opaque result objects exposing textual attrs.
    for attr in ("return_value", "content", "text", "data", "structured_content", "structuredContent"):
        if hasattr(result, attr):
            try:
                clone = copy.copy(result)
                setattr(clone, attr, redact_payload(getattr(result, attr)))
                return clone
            except Exception:
                continue
    return redacted


# Aliases kept for callers/tests that use shorter historical names.
redact_tool_result = redact_mcp_tool_result
_redact_tool_result = redact_mcp_tool_result
_redact_mcp_result = redact_mcp_tool_result


async def _redacting_process_tool_call(ctx: Any, call_tool_func: Any, name: str, tool_args: dict[str, Any]) -> Any:
    """Pydantic-AI ``process_tool_call`` hook: redact whatever the tool returns."""
    result = call_tool_func(name, tool_args)
    if inspect.isawaitable(result):
        result = await result
    return redact_mcp_tool_result(result)


redacting_process_tool_call = _redacting_process_tool_call
process_tool_call_with_redaction = _redacting_process_tool_call


async def _invoke_call_tool(wrapped: Any, name: str, tool_args: dict[str, Any], ctx: Any, tool: Any) -> Any:
    """Call the wrapped toolset honouring both real and lightweight signatures."""
    method = wrapped.call_tool
    args: tuple[Any, ...] = (name, tool_args, ctx, tool)
    try:
        params = list(inspect.signature(method).parameters.values())
        positional = [
            p
            for p in params
            if p.kind
            in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        has_varargs = any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in params)
        if not has_varargs and params:
            args = tuple(args[: len(positional)])
    except (TypeError, ValueError):
        pass  # builtins/mocks without signatures: try the canonical form
    try:
        result = method(*args)
    except TypeError:
        # Narrower fake signatures commonly use (name, arguments) kwargs.
        try:
            result = method(name, tool_args)
        except TypeError:
            result = method(name=name, tool_args=tool_args, ctx=ctx, tool=tool)
    if inspect.isawaitable(result):
        result = await result
    return result


def _delegate_attr(wrapped: Any, name: str) -> Any:
    if name == "wrapped" or name.startswith("__"):
        raise AttributeError(name)
    return getattr(wrapped, name)


if _BaseWrapperToolset is not None:

    @dataclasses.dataclass
    class _RedactingToolset(_BaseWrapperToolset):  # type: ignore[valid-type, misc]
        """Wrapper toolset that redacts every ``call_tool`` result."""

        async def call_tool(self, name: str, tool_args: dict[str, Any], ctx: Any, tool: Any) -> Any:
            result = await _invoke_call_tool(self.wrapped, name, tool_args, ctx, tool)
            return redact_mcp_tool_result(result)

        async def direct_call_tool(  # type: ignore[override]
            self, name: str, args: dict[str, Any], *, metadata: Any = None, use_task: bool = False
        ) -> Any:
            method = getattr(self.wrapped, "direct_call_tool", None)
            if method is None:
                raise AttributeError("wrapped toolset has no direct_call_tool")
            try:
                result = method(name, args, metadata=metadata, use_task=use_task)
            except TypeError:
                result = method(name, args)
            if inspect.isawaitable(result):
                result = await result
            return redact_mcp_tool_result(result)

        @property
        def label(self) -> str:
            try:
                return f"RedactingToolset({self.wrapped.label})"
            except Exception:
                return "RedactingToolset"

        @property
        def id(self) -> Any:
            try:
                return self.wrapped.id
            except Exception:
                return None

        def __getattr__(self, name: str) -> Any:
            return _delegate_attr(self.wrapped, name)

else:  # pragma: no cover - exercised only without pydantic-ai installed

    class _RedactingToolset:  # type: ignore[no-redef]
        """Duck-typed fallback wrapper used when pydantic-ai is unavailable."""

        def __init__(self, wrapped: Any):
            self.wrapped = wrapped

        async def call_tool(self, name: str, tool_args: dict[str, Any], ctx: Any, tool: Any) -> Any:
            result = await _invoke_call_tool(self.wrapped, name, tool_args, ctx, tool)
            return redact_mcp_tool_result(result)

        async def direct_call_tool(
            self, name: str, args: dict[str, Any], *, metadata: Any = None, use_task: bool = False
        ) -> Any:
            method = getattr(self.wrapped, "direct_call_tool", None)
            if method is None:
                raise AttributeError("wrapped toolset has no direct_call_tool")
            try:
                result = method(name, args, metadata=metadata, use_task=use_task)
            except TypeError:
                result = method(name, args)
            if inspect.isawaitable(result):
                result = await result
            return redact_mcp_tool_result(result)

        async def for_run(self, ctx: Any) -> Any:
            new_wrapped = await self.wrapped.for_run(ctx)
            return self if new_wrapped is self.wrapped else type(self)(new_wrapped)

        async def for_run_step(self, ctx: Any) -> Any:
            new_wrapped = await self.wrapped.for_run_step(ctx)
            return self if new_wrapped is self.wrapped else type(self)(new_wrapped)

        async def __aenter__(self) -> Any:
            await self.wrapped.__aenter__()
            return self

        async def __aexit__(self, *args: Any) -> Any:
            return await self.wrapped.__aexit__(*args)

        def __getattr__(self, name: str) -> Any:
            return _delegate_attr(self.wrapped, name)


RedactingToolset = _RedactingToolset


def _wrap_toolset_with_redaction(toolset: Any) -> Any:
    """Wrap a (filtered) toolset so its results are always redacted first."""
    if isinstance(toolset, _RedactingToolset):
        return toolset
    try:
        return _RedactingToolset(toolset)
    except Exception as exc:
        # Fail closed: never hand out an unredacted toolset.
        logger.warning("Could not wrap MCP toolset with output redaction: %s", exc)
        raise RuntimeError("MCP toolset output-redaction wrapping failed") from exc


wrap_toolset_with_redaction = _wrap_toolset_with_redaction


def _build_mcp_toolset(mcp_toolset_cls: Any, transport: Any, timeout_val: float) -> Any:
    """Construct an MCPToolset, preferring the process_tool_call redaction hook."""
    attempts: List[Dict[str, Any]] = [
        {"timeout": timeout_val, "process_tool_call": _redacting_process_tool_call},
        {"timeout": timeout_val},
        {"process_tool_call": _redacting_process_tool_call},
        {},
    ]
    last_exc: Optional[TypeError] = None
    for kwargs in attempts:
        try:
            return mcp_toolset_cls(transport, **kwargs)
        except TypeError as exc:
            last_exc = exc
            continue
    if last_exc is not None:
        raise last_exc
    raise TypeError("MCPToolset construction failed")  # pragma: no cover


def is_read_only_mcp_tool_name(tool_name: str) -> bool:
    """Fail-closed check: returns True only if the MCP tool name looks strictly read-only."""
    name = (tool_name or "").strip().lower()
    if not name:
        return False
    if any(name.startswith(prefix) for prefix in _MUTATING_PREFIXES):
        return False
    if any(kw in name for kw in _MUTATING_KEYWORDS):
        return False
    tokens = {token for token in re.split(r"[^a-z0-9]+", name) if token}
    if tokens & _MUTATING_TOKENS:
        return False
    return True


def _resolve_workspace_root() -> str:
    env_root = os.getenv("AZARK_WORKSPACE_ROOT", "").strip()
    if env_root:
        return env_root
    return str(Path(__file__).resolve().parents[4])


def _expand_placeholders(value: str, workspace_root: str) -> Optional[str]:
    expanded = value.replace("${AZARK_WORKSPACE_ROOT}", workspace_root)
    expanded = os.path.expanduser(os.path.expandvars(expanded))
    if _UNRESOLVED_VARIABLE.search(expanded):
        return None
    return expanded


def resolve_windows_entrypoint(
    command: str,
    args: Sequence[str],
    *,
    os_name: Optional[str] = None,
) -> tuple[str, List[str]]:
    """Swap a ``.sh`` entrypoint for its sibling ``.cmd`` wrapper on Windows.

    Used only when ``os.name == "nt"`` (or an explicit ``os_name="nt"`` in
    tests): a direct ``.sh`` command, or a ``bash <script>.sh`` pair, is
    rewritten to the sibling ``.cmd`` file when that file exists on disk,
    forwarding any remaining args. On every non-Windows platform the
    command/args are returned unchanged, leaving Linux execution 100%
    unchanged. This helper never touches PolicyGate approval checks,
    output-redaction hooks, or read-only isolation.
    """
    resolved_args = [str(arg) for arg in (args or [])]
    effective_os = os.name if os_name is None else os_name
    cmd_str = str(command or "").strip()
    if effective_os != "nt":
        return cmd_str, resolved_args
    if cmd_str.lower().endswith(".sh"):
        candidate = Path(cmd_str).with_suffix(".cmd")
        if candidate.is_file():
            return str(candidate), resolved_args
        return cmd_str, resolved_args
    if cmd_str.lower() in {"bash", "sh", "bash.exe", "sh.exe"} and resolved_args:
        first = resolved_args[0]
        if first.lower().endswith(".sh"):
            candidate = Path(first).with_suffix(".cmd")
            if candidate.is_file():
                return str(candidate), resolved_args[1:]
    return cmd_str, resolved_args


_resolve_windows_entrypoint = resolve_windows_entrypoint
resolve_platform_entrypoint = resolve_windows_entrypoint


def _normalize_server_entry(raw_cfg: Dict[str, Any], fallback_name: str = "") -> Optional[Dict[str, Any]]:
    if raw_cfg.get("enabled", True) is False:
        return None

    server_id = str(raw_cfg.get("server_id") or raw_cfg.get("name") or fallback_name).strip()
    if not server_id:
        return None

    raw_allowed = raw_cfg.get("allowed_tools")
    if (
        not isinstance(raw_allowed, list)
        or not raw_allowed
        or any(not isinstance(tool, str) or not tool.strip() or tool.strip() == "*" for tool in raw_allowed)
    ):
        logger.warning("MCP server '%s' disabled because it has no exact tool allowlist.", server_id)
        return None
    allowed_tools = [tool.strip() for tool in raw_allowed]

    workspace_root = _resolve_workspace_root()
    raw_cmd = raw_cfg.get("command")
    raw_args = raw_cfg.get("args")

    cmd_exe = ""
    cmd_args: List[str] = []

    if isinstance(raw_cmd, list) and raw_cmd:
        expanded = [_expand_placeholders(str(part), workspace_root) for part in raw_cmd if str(part).strip()]
        if any(part is None for part in expanded):
            logger.warning("MCP server '%s' disabled because a command variable is unresolved.", server_id)
            return None
        if expanded:
            cmd_exe = str(expanded[0])
            cmd_args = [str(part) for part in expanded[1:]]
    elif isinstance(raw_cmd, str) and raw_cmd.strip():
        expanded_command = _expand_placeholders(raw_cmd.strip(), workspace_root)
        if expanded_command is None:
            logger.warning("MCP server '%s' disabled because a command variable is unresolved.", server_id)
            return None
        parts = shlex.split(expanded_command)
        if parts:
            cmd_exe = parts[0]
            cmd_args = parts[1:]

    if isinstance(raw_args, list) and raw_args:
        expanded_args = [_expand_placeholders(str(a), workspace_root) for a in raw_args]
        if any(arg is None for arg in expanded_args):
            logger.warning("MCP server '%s' disabled because an argument variable is unresolved.", server_id)
            return None
        cmd_args.extend(str(arg) for arg in expanded_args)

    if not cmd_exe:
        endpoint = str(raw_cfg.get("endpoint_or_cmd") or "").strip()
        if endpoint:
            expanded_endpoint = _expand_placeholders(endpoint, workspace_root)
            if expanded_endpoint is None:
                logger.warning("MCP server '%s' disabled because its endpoint variable is unresolved.", server_id)
                return None
            cmd_exe = expanded_endpoint

    if not cmd_exe:
        return None

    env_map: Dict[str, str] = {}
    for env_key in ("env", "extra_env"):
        raw_env = raw_cfg.get(env_key)
        if isinstance(raw_env, dict):
            for k, v in raw_env.items():
                if v is not None:
                    expanded_value = _expand_placeholders(str(v), workspace_root)
                    if expanded_value is None:
                        logger.warning("MCP server '%s' disabled because an environment variable is unresolved.", server_id)
                        return None
                    env_map[str(k)] = expanded_value

    raw_cwd = raw_cfg.get("cwd")
    cwd = _expand_placeholders(str(raw_cwd), workspace_root) if raw_cwd else workspace_root
    if cwd is None:
        logger.warning("MCP server '%s' disabled because its working directory is unresolved.", server_id)
        return None

    # Windows only: swap .sh -> sibling .cmd when present (no-op on Linux).
    cmd_exe, cmd_args = resolve_windows_entrypoint(cmd_exe, cmd_args)

    return {
        "name": server_id,
        "server_id": server_id,
        "transport": str(raw_cfg.get("transport") or "stdio").strip().lower(),
        "command": cmd_exe,
        "args": cmd_args,
        "cwd": cwd,
        "env": env_map,
        "read_only": bool(raw_cfg.get("read_only", True)),
        "allowed_tools": allowed_tools,
        "timeout": float(raw_cfg.get("timeout", 15.0)),
        "enabled": True,
    }


def load_mcp_server_configs(
    config_path: Optional[Path] = None,
    only_read_only_servers: bool = False,
) -> List[Dict[str, Any]]:
    """Loads and normalizes MCP server definitions from AZARK's mcp_servers.json."""
    default_path = Path(__file__).resolve().parents[1] / "mcp" / "mcp_servers.json"
    target = Path(config_path) if config_path else default_path
    if not target.exists() or not target.is_file():
        return []

    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Failed to parse MCP config '%s': %s", target, exc)
        return []

    normalized: List[Dict[str, Any]] = []
    if isinstance(raw, dict):
        if isinstance(raw.get("servers"), list):
            for item in raw["servers"]:
                if isinstance(item, dict):
                    entry = _normalize_server_entry(item)
                    if entry:
                        normalized.append(entry)
        elif isinstance(raw.get("mcpServers"), dict):
            for name, cfg in raw["mcpServers"].items():
                if isinstance(cfg, dict):
                    entry = _normalize_server_entry(cfg, fallback_name=str(name))
                    if entry:
                        normalized.append(entry)
        elif isinstance(raw.get("mcpServers"), list):
            for item in raw["mcpServers"]:
                if isinstance(item, dict):
                    entry = _normalize_server_entry(item)
                    if entry:
                        normalized.append(entry)
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                entry = _normalize_server_entry(item)
                if entry:
                    normalized.append(entry)

    if only_read_only_servers:
        normalized = [c for c in normalized if c.get("read_only") is True]

    return normalized


def build_readonly_mcp_toolsets(
    server_configs: Optional[Sequence[Dict[str, Any]]] = None,
    allowed_servers: Optional[Iterable[str]] = None,
    default_timeout: float = 15.0,
    only_read_only_servers: bool = False,
) -> List[Any]:
    """
    Builds PydanticAI MCPToolset instances wrapped in a fail-closed read-only tool filter.
    Servers declared with ``read_only: false`` are always excluded, even when configs
    are passed explicitly, so mutating Wave 1 servers can never leak into a read-only
    operator toolset without PolicyGate. Remaining read-only servers are additionally
    filtered per-tool via ``is_read_only_mcp_tool_name`` as defense in depth.
    """
    configs = (
        list(server_configs)
        if server_configs is not None
        else load_mcp_server_configs(only_read_only_servers=only_read_only_servers)
    )
    if not configs:
        return []

    allowed_set = {s.strip() for s in allowed_servers if s and s.strip()} if allowed_servers else None

    try:
        from pydantic_ai.mcp import MCPToolset, StdioTransport
    except Exception as exc:
        logger.debug("PydanticAI MCPToolset unavailable in current environment: %s", exc)
        return []

    toolsets: List[Any] = []
    for cfg in configs:
        server_name = str(cfg.get("server_id") or cfg.get("name") or "").strip()
        if not server_name:
            continue
        if allowed_set is not None and server_name not in allowed_set:
            continue
        if cfg.get("read_only") is not True:
            continue
        if cfg.get("transport", "stdio") != "stdio":
            continue

        command = str(cfg.get("command") or "").strip()
        if not command:
            continue
        allowed_tools = {str(name).strip() for name in cfg.get("allowed_tools", []) if str(name).strip()}
        if not allowed_tools:
            logger.warning("Skipping MCP server '%s' because its exact tool allowlist is empty.", server_name)
            continue
        args = [str(a) for a in (cfg.get("args") or [])]
        # Windows only: swap .sh -> sibling .cmd when present (no-op on Linux).
        command, args = resolve_windows_entrypoint(command, args)

        merged_env = dict(os.environ)
        for k, v in (cfg.get("env") or {}).items():
            if v is not None:
                merged_env[str(k)] = str(v)

        timeout_val = float(cfg.get("timeout", default_timeout))

        try:
            transport = StdioTransport(command=command, args=args, env=merged_env)
            toolset = _build_mcp_toolset(MCPToolset, transport, timeout_val)
            filtered = toolset.filtered(
                lambda _ctx, tool_def: (
                    getattr(tool_def, "name", "") in allowed_tools
                    and is_read_only_mcp_tool_name(getattr(tool_def, "name", ""))
                )
            )
            toolsets.append(_wrap_toolset_with_redaction(filtered))
        except Exception as exc:
            logger.warning("Skipping MCP server '%s' due to setup error: %s", server_name, exc)

    return toolsets
