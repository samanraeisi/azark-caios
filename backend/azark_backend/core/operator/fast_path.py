"""Strictly read-only, deterministic Operator responses for common inspections."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Dict, List


_MUTATING_VERB = re.compile(
    r"\b(?:create|creates|created|creating|update|updates|updated|updating|"
    r"delete|deletes|deleted|deleting|commit|commits|committed|committing|"
    r"push|pushes|pushed|pushing|write|writes|writing|wrote|written|"
    r"edit|edits|edited|editing|run|runs|ran|running|exec|execute|executes|"
    r"executed|executing|restart|restarts|restarted|restarting|kill|kills|"
    r"killed|killing|drop|drops|dropped|dropping|insert|inserts|inserted|"
    r"inserting|deploy|deploys|deployed|deploying|modify|modifies|modified|"
    r"modifying)\b",
    re.IGNORECASE,
)

_INTENTS = {
    "list mcp servers": "mcp_servers",
    "mcp status": "mcp_servers",
    "show active mcp servers": "mcp_servers",
    "list skills": "skills",
    "skills count": "skills",
    "show skills catalog": "skills",
    "list quick commands": "quick_commands",
    "show quick commands": "quick_commands",
    "operator help": "quick_commands",
    "system status": "system_status",
    "health check": "system_status",
    "operator status": "system_status",
}


@dataclass(frozen=True)
class FastPathResult:
    output: str
    intent: str
    read_only: bool
    fast_path: bool
    latency_ms: float


def _normalize_instruction(instruction: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", instruction.lower()))


def _get_enabled_mcp_servers() -> List[Dict[str, Any]]:
    from core.operator.mcp_toolset_bridge import load_mcp_server_configs

    return load_mcp_server_configs()


def _get_loaded_skills():
    from core.skills.loader import get_default_skill_registry

    return get_default_skill_registry().list_skills()


def _render_mcp_servers() -> str:
    servers = _get_enabled_mcp_servers()
    if not servers:
        return "No enabled MCP servers are registered."
    lines = ["| Server | Read-only | Allowed tools |", "|---|---:|---:|"]
    for server in servers:
        lines.append(
            f"| {server['server_id']} | "
            f"{'yes' if server.get('read_only') is True else 'no'} | "
            f"{len(server.get('allowed_tools', []))} |"
        )
    return "## Enabled MCP servers\n\n" + "\n".join(lines)


def _render_skills() -> str:
    skills = _get_loaded_skills()
    if not skills:
        return "Loaded skills: **0**."
    lines = [f"- **{skill.name}** — {', '.join(skill.domains)}" for skill in skills]
    return f"## Loaded skills: {len(skills)}\n\n" + "\n".join(lines)


def _render_quick_commands() -> str:
    # Keep this catalog sourced from the Operator API's English catalog.
    from api.v1.operator_router import _QUICK_COMMANDS

    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for command in _QUICK_COMMANDS:
        grouped.setdefault(command["category"], []).append(command)

    lines = [f"## Quick Commands: {len(_QUICK_COMMANDS)}"]
    for category, commands in grouped.items():
        lines.append(f"\n### {category}")
        lines.extend(
            f"- {command['title']} ({command['mode']})"
            for command in commands
        )
    return "\n".join(lines)


def _render_system_status() -> str:
    servers = _get_enabled_mcp_servers()
    skills = _get_loaded_skills()
    return (
        "## Operator status\n"
        "- FastAPI mode: active\n"
        f"- Enabled MCP servers: {len(servers)}\n"
        f"- Loaded skills: {len(skills)}\n"
        "- PolicyGate: Fail-Closed"
    )


def _render_intent(intent: str) -> str:
    if intent == "mcp_servers":
        return _render_mcp_servers()
    if intent == "skills":
        return _render_skills()
    if intent == "quick_commands":
        return _render_quick_commands()
    if intent == "system_status":
        return _render_system_status()
    raise ValueError(f"Unsupported Fast-Path intent: {intent}")


def try_fast_path(instruction: str) -> FastPathResult | None:
    """Resolve exact, deterministic inspection commands without invoking an LLM."""
    started = time.perf_counter()
    if not isinstance(instruction, str) or _MUTATING_VERB.search(instruction):
        return None

    intent = _INTENTS.get(_normalize_instruction(instruction))
    if intent is None:
        return None

    output = _render_intent(intent)
    return FastPathResult(
        output=output,
        intent=intent,
        read_only=True,
        fast_path=True,
        latency_ms=(time.perf_counter() - started) * 1000,
    )


def get_fast_path_summary() -> Dict[str, Any]:
    """Return read-only Fast-Path capabilities and current registry counts."""
    return {
        "enabled": True,
        "read_only": True,
        "llm_invoked": False,
        "gpu_invoked": False,
        "mcp_servers": len(_get_enabled_mcp_servers()),
        "skills": len(_get_loaded_skills()),
        "intents": sorted(set(_INTENTS.values())),
    }
