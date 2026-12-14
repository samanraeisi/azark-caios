"""Risk classification and canonical action fingerprints for approval decisions."""

from __future__ import annotations

import hashlib
import json
import re
from enum import IntEnum
from typing import Any


class RiskTier(IntEnum):
    READ_ONLY = 1
    STANDARD_WRITE = 2
    HIGH_IMPACT = 3
    PERMANENTLY_DENIED = 4


PERMANENTLY_DENIED_TOOLS = frozenset({
    "git_reset",
    "set_config_value",
    "delete_workflow",
    "kill_process",
    "force_terminate",
    "drop_database",
    "get_credentials",
})

HIGH_IMPACT_SERVERS_OR_TOOLS = frozenset({
    "desktop_commander_rw",
    "postgres_rw",
    "neo4j_rw",
    "n8n_update_full_workflow",
    "n8n_executions",
})

_READ_ONLY_TOOL_PREFIXES = (
    "read", "list", "search", "get", "stat", "info", "status", "inspect",
    "describe", "show",
)
_SQL_TEXT_FIELDS = frozenset({"query", "sql", "statement", "command", "script"})
_SQL_DDL = re.compile(r"\b(?:DROP|TRUNCATE|ALTER)\b", re.IGNORECASE)
_DELETE_STATEMENT = re.compile(r"\bDELETE\s+FROM\b([^;]*)(?:;|$)", re.IGNORECASE)


def compute_action_fingerprint(
    server_id: str,
    tool_name: str,
    arguments: dict | None,
) -> str:
    """Hash the canonical server, tool, and argument tuple."""
    canonical_action = {
        "server_id": str(server_id or ""),
        "tool_name": str(tool_name or ""),
        "arguments": arguments if arguments is not None else {},
    }
    canonical_json = json.dumps(
        canonical_action,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def _tool_basename(tool_name: str) -> str:
    return tool_name.lower().rsplit(".", 1)[-1].rsplit(":", 1)[-1]


def _strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, nested in value.items():
            if str(key).lower() in _SQL_TEXT_FIELDS:
                yield from _strings(nested)
            elif isinstance(nested, (dict, list, tuple)):
                yield from _strings(nested)
    elif isinstance(value, (list, tuple)):
        for nested in value:
            yield from _strings(nested)


def _is_high_impact_sql(server_id: str, arguments: dict | None) -> bool:
    if server_id.lower() not in {"postgres_rw", "neo4j_rw"}:
        return False
    for sql in _strings(arguments or {}):
        if _SQL_DDL.search(sql):
            return True
        for match in _DELETE_STATEMENT.finditer(sql):
            if not re.search(r"\bWHERE\b", match.group(1), re.IGNORECASE):
                return True
    return False


def classify_action_risk(
    server_id: str,
    tool_name: str,
    arguments: dict | None = None,
    read_only: bool = False,
) -> tuple[RiskTier, str]:
    """Classify an action conservatively, with permanently denied tools taking precedence."""
    normalized_server = str(server_id or "").lower()
    normalized_tool = _tool_basename(str(tool_name or ""))

    if normalized_tool in PERMANENTLY_DENIED_TOOLS:
        return RiskTier.PERMANENTLY_DENIED, "Tool is permanently denied by security policy."

    if read_only:
        return RiskTier.READ_ONLY, "Action is explicitly marked read-only."

    if normalized_tool in {"n8n_update_full_workflow", "n8n_executions"}:
        return RiskTier.HIGH_IMPACT, "Production workflow activation or execution requires step-up."

    if normalized_server == "desktop_commander_rw":
        if not normalized_tool.startswith(_READ_ONLY_TOOL_PREFIXES):
            return RiskTier.HIGH_IMPACT, "Desktop Commander mutation or execution requires step-up."

    if _is_high_impact_sql(normalized_server, arguments):
        return RiskTier.HIGH_IMPACT, "Destructive SQL operation requires step-up."

    return RiskTier.STANDARD_WRITE, "Standard write action requires operator approval."
