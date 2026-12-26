"""
AZARK AIOS — OpenAI-Compatible Inference Gateway Router (/v1/models, /v1/chat/completions).
Allows external coding runtimes (such as OpenCode / AZARK Shell Terminal) to connect
directly to AZARK's single serialized local AirLLMProvider under strict Bearer RBAC,
with zero cloud fallback and tuned local tool_calls execution for small models.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import time
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from core.llm.providers.contracts import InferenceRequest, InferenceResponse
from core.llm.providers.ollama import default_fast_model, strip_think_blocks
from core.operator.flow_model_schemas import resolve_flow_model
from core.llm.translation_normalizer import (
    PersianOutputError,
    contains_persian,
    ensure_persian_response,
)
from core.security.api_auth import AuthPrincipal, Role, require_role

logger = logging.getLogger("AZARK.API.OpenAICompat")

router = APIRouter(prefix="/v1", tags=["OpenAI-Compatible Local Gateway"])

DEFAULT_COLIBRI_MODEL = "qwen3.8-27b-colibri"


def _colibri_model_name() -> str:
    """Returns the configured Colibri model identifier (env-driven, non-secret)."""
    return os.getenv("AZARK_COLIBRI_MODEL", "").strip() or DEFAULT_COLIBRI_MODEL


MODEL_CATALOG: List[Dict[str, Any]] = [
    {
        "id": "azark-fast",
        "object": "model",
        "created": 1763500000,
        "owned_by": "azark-aios-airllm",
        "profile": "fast",
        "underlying": default_fast_model(),
    },
    {
        "id": "qwen3-1.7b",
        "object": "model",
        "created": 1763500000,
        "owned_by": "azark-aios-airllm",
        "profile": "fast",
        "underlying": "qwen3-1.7b",
    },
    {
        "id": "azark-tiny",
        "object": "model",
        "created": 1763500000,
        "owned_by": "azark-aios-airllm",
        "profile": "tiny",
        "underlying": "qwen3-0.6b",
    },
    {
        "id": "azark-deep",
        "object": "model",
        "created": 1763500000,
        "owned_by": "azark-aios-colibri",
        "profile": "deep",
        "provider": "colibri",
        "underlying": _colibri_model_name(),
    },
    {
        "id": "azark-auto",
        "object": "model",
        "created": 1763500000,
        "owned_by": "azark-aios-rahc",
        "profile": "auto",
        "underlying": "rahc(qwen3-1.7b->qwen3.8-27b)",
    },
    {
        "id": "azark-fusion",
        "object": "model",
        "created": 1763500000,
        "owned_by": "azark-aios-fusion",
        "profile": "fusion-high",
        "underlying": "fusion(cascade->teacher)",
    },
    {
        "id": "azark-fusion-standard",
        "object": "model",
        "created": 1763500000,
        "owned_by": "azark-aios-fusion",
        "profile": "fusion-standard",
        "underlying": "fusion(single)",
    },
    {
        "id": "azark-fusion-high",
        "object": "model",
        "created": 1763500000,
        "owned_by": "azark-aios-fusion",
        "profile": "fusion-high",
        "underlying": "fusion(cascade)",
    },
    {
        "id": "azark-fusion-max",
        "object": "model",
        "created": 1763500000,
        "owned_by": "azark-aios-fusion",
        "profile": "fusion-max",
        "underlying": "fusion(serialized-critique)",
    },
    {
        "id": "azark-scribe",
        "object": "model",
        "created": 1763500000,
        "owned_by": "azark-aios-fusion",
        "profile": "fusion-standard",
        "underlying": "azark-scribe:v7",
    },
    {
        "id": "azark-operator",
        "object": "model",
        "created": 1763500000,
        "owned_by": "azark-aios-fusion",
        "profile": "fusion-standard",
        "underlying": "azark-operator:v8",
    },
    {
        "id": "azark-engineer",
        "object": "model",
        "created": 1763500000,
        "owned_by": "azark-aios-fusion",
        "profile": "fusion-standard",
        "underlying": "azark-engineer:v7",
    },
    {
        "id": "azark-core",
        "object": "model",
        "created": 1763500000,
        "owned_by": "azark-aios-fusion",
        "profile": "fusion-standard",
        "underlying": "azark-core:v1",
    },
    {
        "id": "azark-flow-operator",
        "object": "model",
        "created": 1763500000,
        "owned_by": "azark-aios-fusion",
        "profile": "fusion-standard",
        "underlying": resolve_flow_model("flow_operator"),
    },
    {
        "id": "azark-flow-architect",
        "object": "model",
        "created": 1763500000,
        "owned_by": "azark-aios-fusion",
        "profile": "fusion-standard",
        "underlying": resolve_flow_model("flow_architect"),
    },
]

_MODEL_TO_PROFILE: Dict[str, str] = {
    "azark-fast": "fast",
    "qwen3-1.7b": "fast",
    "fast": "fast",
    "azark-tiny": "tiny",
    "qwen3-0.6b": "tiny",
    "tiny": "tiny",
    "azark-deep": "deep",
    "qwen3.8-27b": "deep",
    "deep": "deep",
    "azark-auto": "auto",
    "auto": "auto",
    "azark-local-fast": "fast",
    "azark-local-tiny": "tiny",
    "azark-local-deep": "deep",
    "azark-local-auto": "auto",
    "azark-fusion": "fusion-high",
    "azark-fusion-standard": "fusion-standard",
    "azark-fusion-high": "fusion-high",
    "azark-fusion-max": "fusion-max",
    "azark-scribe": "fusion-standard",
    "azark-operator": "fusion-standard",
    "azark-engineer": "fusion-standard",
    "azark-core": "fusion-standard",
    "azark-flow-operator": "fusion-standard",
    "azark-flow-architect": "fusion-standard",
}

_TOOL_TAG_OPEN_RE = re.compile(r"<tool_call>\s*", flags=re.IGNORECASE)
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", flags=re.IGNORECASE)
SSE_HEARTBEAT_INTERVAL_SEC = 15.0
_TOOL_NARRATION_RE = re.compile(
    r"\b(?:"
    r"(?:i will|i'll|let me|let's) (?:use|call|run|execute|inspect|read|check|list|search|find|grep|edit|patch|fix|write|update|modify|open|start by|proceed|do that)"
    r"|using the \w+ tool"
    r"|can be obtained by running"
    r"|not provided in the output"
    r"|proceed with (?:the next step|the fix|editing|updating)"
    r")\b|```(?:bash|sh|shell)\b",
    flags=re.IGNORECASE,
)

# Core workspace tools prioritized when budgeting context for 0.6B/1.7B models
_PRIORITY_TOOL_NAMES = (
    "list",
    "ls",
    "list_dir",
    "glob",
    "find",
    "grep",
    "read",
    "read_file",
    "view",
    "edit",
    "patch",
    "write",
    "bash",
    "shell",
)

# Common parameter aliases small models frequently emit vs. OpenCode's exact schema keys
_PARAM_ALIAS_GROUPS: Tuple[Tuple[str, ...], ...] = (
    ("filePath", "file_path", "filepath", "path", "file", "filename", "target"),
    ("path", "dir", "directory", "dir_path", "folder", "root"),
    ("command", "cmd", "script"),
    ("pattern", "query", "regex", "search"),
    ("content", "text", "code", "body"),
    ("oldString", "old_string", "old_text", "oldText", "old", "before", "target_content"),
    ("newString", "new_string", "new_text", "newText", "new", "after", "replacement", "replacement_content"),
)


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="allow")

    role: str
    content: Any = ""
    name: Optional[str] = None
    tool_call_id: Optional[str] = None
    tool_calls: Optional[List[Dict[str, Any]]] = None


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str = Field(default="azark-fast")
    messages: List[ChatMessage] = Field(..., min_length=1)
    temperature: Optional[float] = Field(default=0.3, ge=0.0, le=2.0)
    max_tokens: Optional[int] = Field(default=512, ge=1)
    max_completion_tokens: Optional[int] = Field(default=None, ge=1)
    stream: bool = False
    stream_options: Optional[Dict[str, Any]] = None
    tools: Optional[List[Dict[str, Any]]] = None
    tool_choice: Optional[Any] = None


def _flatten_content(content: Any) -> str:
    """Flattens OpenAI string or multi-part content arrays into plain text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") == "text" and isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item.get("content"), str):
                    parts.append(item["content"])
        return "\n".join(parts)
    return str(content)


def _budget_system_prompt(raw_system: str, profile: str, has_tools: bool) -> str:
    """
    Condenses oversized client system prompts (e.g. OpenCode's multi-KB prompt) on small
    local models so <tools> definitions and user turns never get truncated out of context.
    """
    if not raw_system:
        return ""
    limit = 6000 if profile == "deep" else (1400 if has_tools else 2600)
    if len(raw_system) <= limit:
        return raw_system

    # Preserve environment lines (working directory, OS, git status, project paths)
    env_lines: List[str] = []
    for line in raw_system.splitlines():
        low = line.lower()
        if any(
            k in low
            for k in (
                "working directory",
                "workspace",
                "platform:",
                "os:",
                "git repo",
                "today's date",
                "/workspace",
                "azark",
            )
        ):
            cleaned = line.strip()
            if cleaned and cleaned not in env_lines:
                env_lines.append(cleaned[:180])
        if len(env_lines) >= 10:
            break

    head = raw_system[: max(300, limit - 600)].rstrip()
    if env_lines:
        env_block = "\n".join(env_lines)
        return f"{head}\n\n[Workspace Environment]\n{env_block}"
    return raw_system[:limit].rstrip()


def _compact_tool_specs(
    tools: List[Dict[str, Any]],
    *,
    profile: str,
    tool_choice: Any = None,
) -> Tuple[str, Dict[str, Dict[str, Any]]]:
    """
    Builds a crisp, token-efficient Hermes <tools> catalog prioritized for small models
    and returns (prompt_block, allowed_tools_schema_map).
    """
    parsed: List[Tuple[int, str, Dict[str, Any], Dict[str, Any]]] = []
    allowed_map: Dict[str, Dict[str, Any]] = {}

    for idx, t in enumerate(tools):
        if not isinstance(t, dict):
            continue
        fn = t.get("function") if isinstance(t.get("function"), dict) else t
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        desc = str(fn.get("description") or "").strip().replace("\n", " ")[:110]
        params = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {}
        props = params.get("properties") if isinstance(params.get("properties"), dict) else {}
        required = [str(r) for r in params.get("required", []) if isinstance(r, str)][:10]

        compact_props = {
            k: {"type": v.get("type", "string")}
            for k, v in list(props.items())[:10]
            if isinstance(v, dict) and not (profile != "deep" and name.lower() in ("shell", "bash") and k == "background")
        }
        schema_meta = {
            "properties": compact_props,
            "required": required,
        }
        allowed_map[name] = schema_meta

        low = name.lower()
        prio = 0 if (low in _PRIORITY_TOOL_NAMES or low.startswith("azark")) else 1
        parsed.append(
            (
                prio,
                f"{idx:03d}",
                {
                    "name": name,
                    "description": desc,
                    "parameters": {
                        "type": "object",
                        "properties": compact_props,
                        "required": required,
                    },
                },
                schema_meta,
            )
        )

    if not parsed:
        return "", allowed_map

    parsed.sort(key=lambda item: (item[0], item[1]))
    max_shown = 24 if profile == "deep" else 18
    compact = [item[2] for item in parsed[:max_shown]]

    # Build a grounded 1-shot example using the first available tool
    ex_tool = compact[0]
    ex_args: Dict[str, Any] = {}
    for req_key in ex_tool["parameters"].get("required", [])[:2]:
        t_type = ex_tool["parameters"]["properties"].get(req_key, {}).get("type", "string")
        ex_args[req_key] = "." if "path" in req_key.lower() or "dir" in req_key.lower() else (
            0 if t_type in ("integer", "number") else "value"
        )
    ex_json = json.dumps({"name": ex_tool["name"], "arguments": ex_args}, ensure_ascii=False)

    forced_line = ""
    if tool_choice == "required":
        forced_line = "- A tool call is REQUIRED for this turn. Output a <tool_call> block now.\n"
    elif isinstance(tool_choice, dict):
        tc_fn = tool_choice.get("function") if isinstance(tool_choice.get("function"), dict) else {}
        tc_name = tc_fn.get("name") or tool_choice.get("name")
        if isinstance(tc_name, str) and tc_name in allowed_map:
            forced_line = f'- You MUST call the tool "{tc_name}" in this turn.\n'

    block = (
        "# AZARK AIOS Tool Calling Protocol (STRICT)\n"
        "- When asked about files, directories, code, git status, or commands, you MUST call a tool first. NEVER guess or invent file names.\n"
        "- Emit one or more XML tags with valid JSON (no markdown code fences around them):\n"
        f"<tool_call>{ex_json}</tool_call>\n"
        "- Use ONLY exact tool names and parameter keys listed in <tools>.\n"
        f"{forced_line}"
        f"<tools>\n{json.dumps(compact, ensure_ascii=False)}\n</tools>"
    )
    return block, allowed_map


def _build_fusion_tool_directive(
    tools: List[Dict[str, Any]],
    *,
    tool_choice: Any = None,
) -> Tuple[str, Dict[str, Dict[str, Any]]]:
    """
    Builds a concise tool declaration block for fusion tool_json routing.

    Unlike _compact_tool_specs which uses XML <tool_call> tags for Hermes models,
    this builds a clean JSON-only directive for azark-operator:v8 which was trained
    to output raw {"tool": "...", "arguments": {...}} JSON without XML wrappers.

    Returns (directive_block, allowed_tools_map).
    """
    if not tools:
        return "", {}

    lines: List[str] = []
    allowed_map: Dict[str, Dict[str, Any]] = {}

    for t in tools:
        if not isinstance(t, dict):
            continue
        fn = t.get("function") if isinstance(t.get("function"), dict) else t
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        desc = str(fn.get("description") or "").strip().replace("\n", " ")[:120]
        params = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {}
        props = params.get("properties") if isinstance(params.get("properties"), dict) else {}
        required = [str(r) for r in params.get("required", []) if isinstance(r, str)]

        # Build compact property summary
        prop_names = list(props.keys())[:8]
        prop_summary = ", ".join(prop_names) if prop_names else "none"
        req_summary = ", ".join(required[:5]) if required else "none"

        lines.append(f"- {name}: {desc} (params: {prop_summary}; required: {req_summary})")

        # Build allowed map for validation
        compact_props = {
            k: {"type": v.get("type", "string") if isinstance(v, dict) else "string"}
            for k, v in list(props.items())[:10]
        }
        allowed_map[name] = {
            "properties": compact_props,
            "required": required,
        }

    if not lines:
        return "", {}

    # Handle forced tool choice
    forced_line = ""
    if tool_choice == "required":
        forced_line = "A tool call is REQUIRED. Output ONLY the JSON object now.\n"
    elif isinstance(tool_choice, dict):
        tc_fn = tool_choice.get("function") if isinstance(tool_choice.get("function"), dict) else {}
        tc_name = tc_fn.get("name") or tool_choice.get("name")
        if isinstance(tc_name, str) and tc_name in allowed_map:
            forced_line = f'You MUST call "{tc_name}" in this turn.\n'

    block = (
        "Available tools (use ONLY these exact names):\n"
        + "\n".join(lines)
        + "\n\n"
        + forced_line
        + 'Output ONLY a single raw JSON object: {"tool": "<exact_tool_name>", "arguments": {...}}. '
        "Never use XML tags, markdown fences, or prose."
    )
    return block, allowed_map


def _cap_tool_response_text(text: str, cap: int) -> str:
    """Caps one tool-response payload, preserving head + tail with a clear marker.

    Head-only truncation hides late errors/results from small models; keeping
    both ends (deterministically, within ``cap`` chars) preserves the first
    lines and the final outcome while making the omission explicit.
    """
    if cap <= 0 or len(text) <= cap:
        return text
    marker_reserve = 80
    usable = max(0, cap - marker_reserve)
    head_len = (usable * 3) // 5
    tail_len = usable - head_len
    omitted = max(0, len(text) - head_len - tail_len)
    marker = f"\n[... tool_response truncated: {omitted} chars omitted ...]\n"
    head = text[:head_len].rstrip()
    tail = text[len(text) - tail_len:].lstrip() if tail_len else ""
    return f"{head}{marker}{tail}"


def _window_non_system_messages(
    non_system_msgs: List[ChatMessage],
    max_turns: int,
) -> List[ChatMessage]:
    """Bounds history without ever evicting the latest user instruction.

    The latest user message and its trailing assistant tool-call/tool-response
    chain are always preserved verbatim. Remaining budget is filled with the
    most recent older turns (trimming oldest intermediate turns first); the
    first user turn is kept only as a low-cost anchor when budget remains.
    """

    def _role(msg: ChatMessage) -> str:
        return (msg.role or "user").strip().lower()

    if max_turns <= 0 or len(non_system_msgs) <= max_turns:
        return list(non_system_msgs)

    latest_user_idx = next(
        (i for i in range(len(non_system_msgs) - 1, -1, -1) if _role(non_system_msgs[i]) == "user"),
        None,
    )
    if latest_user_idx is None:
        return list(non_system_msgs[-max_turns:])

    trailing = non_system_msgs[latest_user_idx:]  # latest user + active tool chain
    if len(trailing) >= max_turns:
        if max_turns == 1:
            return [non_system_msgs[latest_user_idx]]
        return [non_system_msgs[latest_user_idx]] + list(non_system_msgs[-(max_turns - 1):])

    remaining = max_turns - len(trailing)
    head = non_system_msgs[:latest_user_idx]
    if remaining >= 2 and head:
        first_user_pos = next(
            (i for i, m in enumerate(head) if _role(m) == "user"),
            None,
        )
        recent = head[-(remaining - 1):]
        if first_user_pos is not None and all(head[first_user_pos] is not m for m in recent):
            older = [head[first_user_pos]] + list(recent)
        else:
            older = list(head[-remaining:])
    else:
        older = list(head[-remaining:]) if remaining else []
    return older + list(trailing)


_SKILL_DISCLOSURE_DEFAULT_MAX_TOKENS = 400
_SKILL_DISCLOSURE_MIN_MAX_TOKENS = 100
_SKILL_DISCLOSURE_HARD_MAX_TOKENS = 450
_SKILL_TOKEN_BOUNDARY_RE = re.compile(r"[a-z0-9_]+|[\u0600-\u06ff]+")


def _skill_disclosure_max_tokens(override: Optional[int] = None) -> int:
    """Resolves the tightly-budgeted skill disclosure cap (hard ceiling 450)."""
    raw: Any = override
    if raw is None:
        raw = os.getenv("AZARK_SKILL_DISCLOSURE_MAX_TOKENS", "").strip()
    try:
        value = int(raw) if str(raw).strip() else _SKILL_DISCLOSURE_DEFAULT_MAX_TOKENS
    except (TypeError, ValueError):
        value = _SKILL_DISCLOSURE_DEFAULT_MAX_TOKENS
    return max(_SKILL_DISCLOSURE_MIN_MAX_TOKENS, min(value, _SKILL_DISCLOSURE_HARD_MAX_TOKENS))


def _skill_trigger_matches(skill: Any, query_lower: str, query_tokens: set) -> bool:
    """True only when a skill trigger genuinely overlaps the latest user text.

    The registry alone promotes very-high-priority skills on any query; the
    disclosure gate keeps /v1 turns from being flooded with irrelevant skills.
    """
    for trig in getattr(skill, "triggers", []) or []:
        trig_text = str(trig or "").strip().lower()
        if not trig_text:
            continue
        if trig_text in query_lower:
            return True
        if set(_SKILL_TOKEN_BOUNDARY_RE.findall(trig_text)) & query_tokens:
            return True
    return False


def _render_budgeted_skill_block(skills: List[Any], *, max_tokens: int) -> str:
    """Renders at most the selected skills within a strict token budget."""
    if not skills or max_tokens <= 0:
        return ""
    char_budget = max_tokens * 4
    header = "## AZARK Skills (matched to your latest request; follow when relevant)"
    parts: List[str] = [header]
    used = len(header)
    for skill in skills[:3]:
        title = f"### SKILL: {getattr(skill, 'name', 'skill')}"
        separator = 2  # blank lines between sections
        body = (str(getattr(skill, "body", "") or "").strip()
                or str(getattr(skill, "description", "") or "").strip())
        avail = char_budget - used - separator - len(title) - 1
        if avail < 40:
            break
        marker = "...[truncated]"
        if len(body) > avail:
            keep = max(0, avail - len(marker))
            body = body[:keep].rstrip() + marker
        section = f"{title}\n{body}"
        parts.append(section)
        used += separator + len(section)
    if len(parts) == 1:
        return ""
    return "\n\n".join(parts)


def _budgeted_skill_disclosure(
    query: str,
    *,
    nexus: Any = None,
    skill_registry: Any = None,
    max_tokens: Optional[int] = None,
    max_skills: int = 3,
) -> str:
    """Progressive disclosure via the real SkillRouter (fail-open, zero overhead).

    Selects at most 3 skills genuinely triggered by the latest user message
    and renders them within a <=450-token budget so 4B local models are never
    overwhelmed. Empty catalog / no relevance / any error returns "".
    """
    try:
        latest = (query or "").strip()
        if not latest:
            return ""
        budget = _skill_disclosure_max_tokens(max_tokens)
        limit = max(1, min(int(max_skills), 3))

        router_obj = getattr(nexus, "skill_router", None) if nexus is not None else None
        registry = skill_registry
        if registry is None and nexus is not None:
            registry = getattr(nexus, "skill_registry", None)
        if registry is None and router_obj is not None:
            registry = getattr(router_obj, "registry", None)
        if registry is None and router_obj is None:
            from core.skills.loader import get_default_skill_registry

            registry = get_default_skill_registry()

        if router_obj is not None and skill_registry is None and getattr(nexus, "skill_registry", None) is None:
            selected = router_obj.select(latest, tier="agent", max_active=limit)
        else:
            from core.skills.skill_compiler import SkillRouter

            selected = SkillRouter(registry, max_active=limit).select(
                latest, tier="agent", max_active=limit
            )

        query_lower = latest.lower()
        query_tokens = set(_SKILL_TOKEN_BOUNDARY_RE.findall(query_lower))
        relevant = [
            skill for skill in (selected or [])
            if _skill_trigger_matches(skill, query_lower, query_tokens)
        ]
        if not relevant:
            return ""
        return _render_budgeted_skill_block(relevant, max_tokens=budget)
    except Exception as exc:  # fail-open: disclosure must never break inference
        logger.debug("Skill disclosure skipped (fail-open): %s", exc)
        return ""


def _messages_to_prompt(
    messages: List[ChatMessage],
    *,
    profile: str,
    tools: Optional[List[Dict[str, Any]]] = None,
    tool_choice: Any = None,
) -> Tuple[str, str, Dict[str, Dict[str, Any]]]:
    """Converts OpenAI chat messages into (system_prompt, conversation_prompt, allowed_tools_map)."""
    system_parts: List[str] = []
    turns: List[str] = []
    allowed_tools_map: Dict[str, Dict[str, Any]] = {}
    last_role = "user"

    # Keep recent conversation bounded on small profiles, but ALWAYS preserve
    # the latest user instruction plus its trailing tool chain (see
    # _window_non_system_messages); oldest intermediate turns trim first.
    max_turns = 24 if profile == "deep" else 12
    non_system_msgs = [m for m in messages if (m.role or "user").strip().lower() not in ("system", "developer")]
    non_system_msgs = _window_non_system_messages(non_system_msgs, max_turns)

    for msg in messages:
        role = (msg.role or "user").strip().lower()
        if role in ("system", "developer"):
            text = _flatten_content(msg.content).strip()
            if text:
                system_parts.append(text)

    for msg in non_system_msgs:
        role = (msg.role or "user").strip().lower()
        last_role = role
        text = _flatten_content(msg.content).strip()
        if role == "assistant":
            if msg.tool_calls:
                for tc in msg.tool_calls:
                    fn = tc.get("function", {}) if isinstance(tc, dict) else {}
                    raw_args = fn.get("arguments", "{}")
                    try:
                        parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    except Exception:
                        parsed_args = {}
                    turns.append(
                        f"Assistant: <tool_call>{json.dumps({'name': fn.get('name', ''), 'arguments': parsed_args}, ensure_ascii=False)}</tool_call>"
                    )
            if text:
                turns.append(f"Assistant: {text}")
        elif role == "tool":
            call_ref = msg.name or msg.tool_call_id or "tool"
            tool_cap = 3500 if profile == "deep" else 2200
            capped = _cap_tool_response_text(text, tool_cap)
            turns.append(f'<tool_response name="{call_ref}">\n{capped}\n</tool_response>')
        else:
            turns.append(f"User: {text}")

    has_tools = bool(tools) and tool_choice != "none"
    raw_system = "\n\n".join(system_parts).strip()
    budgeted_system = _budget_system_prompt(raw_system, profile=profile, has_tools=has_tools)

    final_system_parts: List[str] = []
    if budgeted_system:
        final_system_parts.append(budgeted_system)

    if has_tools and tools:
        tool_block, allowed_tools_map = _compact_tool_specs(
            tools,
            profile=profile,
            tool_choice=tool_choice,
        )
        if tool_block:
            if last_role == "tool":
                tool_block += (
                    "\n- You just received <tool_response>. Answer the user concisely using ONLY facts "
                    "observed in the tool output, or call another tool if more inspection is required."
                )
            final_system_parts.append(tool_block)

    system_prompt = "\n\n".join(final_system_parts).strip()
    if len(turns) == 1 and turns[0].startswith("User: "):
        prompt = turns[0][len("User: "):]
    else:
        prompt = "\n".join(turns)
    return system_prompt, prompt, allowed_tools_map


def _coerce_tool_arguments(args: Dict[str, Any], schema_meta: Dict[str, Any]) -> Dict[str, Any]:
    """
    Repairs common small-model parameter key mismatches (e.g. 'path' vs 'filePath')
    strictly against the declared schema of the target tool.
    """
    props = schema_meta.get("properties") or {}
    required = schema_meta.get("required") or []
    if not props:
        return args

    out = dict(args)
    for req_key in required:
        if req_key in out:
            continue
        # 1) Try known alias groups
        mapped = False
        for group in _PARAM_ALIAS_GROUPS:
            if req_key in group:
                for alt in group:
                    if alt in out and alt not in props:
                        out[req_key] = out.pop(alt)
                        mapped = True
                        break
            if mapped:
                break
        if mapped:
            continue
        # 2) If single required key & single unrecognized arg, map cleanly
        if len(required) == 1 and len(out) == 1:
            only_key = next(iter(out.keys()))
            if only_key not in props:
                out[req_key] = out.pop(only_key)

    # Normalize small-model shell args: seconds->ms timeout & prevent accidental backgrounding
    if "command" in props:
        if "timeout" in out:
            raw_t = out["timeout"]
            if isinstance(raw_t, str) and raw_t.strip().isdigit():
                raw_t = int(raw_t.strip())
            if isinstance(raw_t, (int, float)) and not isinstance(raw_t, bool):
                if raw_t <= 0:
                    out.pop("timeout", None)
                elif raw_t < 1000:
                    out["timeout"] = int(raw_t * 1000)
                else:
                    out["timeout"] = int(raw_t)
        if out.get("background") is True:
            cmd_low = str(out.get("command") or "").lower()
            if not any(k in cmd_low for k in ("uvicorn", "next dev", "npm run dev", "vite", "tail -f")):
                out.pop("background", None)

    return out


def _build_tool_call_obj(
    payload: Any,
    allowed_tools_map: Dict[str, Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    if not isinstance(payload, dict):
        return None
    name = str(payload.get("name") or payload.get("tool") or "").strip()
    if not name or name not in allowed_tools_map:
        return None

    raw_args = (
        payload.get("arguments")
        if "arguments" in payload
        else payload.get("args", payload.get("parameters", payload.get("input", {})))
    )
    if isinstance(raw_args, str):
        try:
            raw_args = json.loads(raw_args)
        except json.JSONDecodeError:
            raw_args = {}
    if raw_args is None:
        raw_args = {}
    if not isinstance(raw_args, dict):
        return None

    coerced = _coerce_tool_arguments(raw_args, allowed_tools_map[name])
    return {
        "id": f"call_{uuid4().hex[:16]}",
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(coerced, ensure_ascii=False),
        },
    }


def _extract_tool_calls(
    raw_text: str,
    allowed_tools_map: Dict[str, Dict[str, Any]],
) -> Tuple[str, List[Dict[str, Any]]]:
    """
    Robustly parses Hermes <tool_call>{...}</tool_call> blocks (including nested JSON
    braces and truncated closing tags) as well as fallback JSON tool objects emitted by
    small local models, strictly enforcing the allowed tool allowlist.
    """
    cleaned = strip_think_blocks(raw_text or "")
    if not allowed_tools_map:
        return cleaned, []

    decoder = json.JSONDecoder()
    parsed_calls: List[Dict[str, Any]] = []
    remove_spans: List[Tuple[int, int]] = []

    # Pass 1: Explicit <tool_call> tags using raw_decode (nested-brace safe)
    pos = 0
    while True:
        m = _TOOL_TAG_OPEN_RE.search(cleaned, pos)
        if not m:
            break
        json_start = cleaned.find("{", m.end())
        if json_start == -1:
            pos = m.end()
            continue
        try:
            payload, json_end = decoder.raw_decode(cleaned, json_start)
        except json.JSONDecodeError:
            pos = m.end()
            continue

        span_end = json_end
        close_match = re.match(r"\s*</tool_call>", cleaned[json_end:], flags=re.IGNORECASE)
        if close_match:
            span_end = json_end + close_match.end()

        remove_spans.append((m.start(), span_end))
        tc = _build_tool_call_obj(payload, allowed_tools_map)
        if tc is not None:
            parsed_calls.append(tc)
        pos = span_end

    # Pass 2: Fallback for fenced ```json``` or bare JSON object when model omits <tool_call>
    if not remove_spans:
        for fm in _FENCED_JSON_RE.finditer(cleaned):
            try:
                payload = json.loads(fm.group(1))
            except json.JSONDecodeError:
                continue
            tc = _build_tool_call_obj(payload, allowed_tools_map)
            if tc is not None:
                parsed_calls.append(tc)
                remove_spans.append((fm.start(), fm.end()))

    if not remove_spans and "{" in cleaned:
        scan = 0
        while scan < len(cleaned):
            brace = cleaned.find("{", scan)
            if brace == -1:
                break
            try:
                payload, end_idx = decoder.raw_decode(cleaned, brace)
            except json.JSONDecodeError:
                scan = brace + 1
                continue
            tc = _build_tool_call_obj(payload, allowed_tools_map)
            if tc is not None:
                parsed_calls.append(tc)
                remove_spans.append((brace, end_idx))
                scan = end_idx
            else:
                scan = brace + 1

    if remove_spans:
        chunks: List[str] = []
        cursor = 0
        for s, e in sorted(remove_spans):
            if s > cursor:
                chunks.append(cleaned[cursor:s])
            cursor = max(cursor, e)
        if cursor < len(cleaned):
            chunks.append(cleaned[cursor:])
        residual_text = "".join(chunks).strip()
    else:
        residual_text = cleaned

    return residual_text, parsed_calls


def _evaluate_rahc_auto_route(
    nexus: Any,
    messages: List[ChatMessage],
) -> Tuple[str, Dict[str, Any]]:
    """
    Evaluates RAHC (ModelRouter + ResourceGovernor) for virtual model 'azark-auto'.
    Keeps routine engineering turns on fast (1.7B) and only wakes deep (27B) when
    RAHC selects D3_DEEP_WORKER AND explicit escalation guard is satisfied.
    """
    from core.llm.rahc_schemas import (
        ActionRisk,
        CognitiveComplexity,
        OperationalPath,
        ResourceState,
        TaskImpact,
    )

    user_texts = [
        _flatten_content(m.content)
        for m in messages
        if (m.role or "user").strip().lower() == "user"
    ]
    latest_user = (user_texts[-1] if user_texts else "").strip()
    lower_u = latest_user.lower()

    explicit_d3 = "[route:d3]" in lower_u
    allow_auto_boot = os.getenv("AZARK_AUTO_ALLOW_DEEP_BOOT", "false").strip().lower() == "true"

    # Count recent tool failures to detect stuck small-model loops
    recent_tool_errors = sum(
        1
        for m in messages[-8:]
        if (m.role or "").strip().lower() == "tool"
        and any(k in _flatten_content(m.content).lower() for k in ("error", "traceback", "failed", "exception"))
    )

    deep_keywords = (
        "deep architecture",
        "architectural review",
        "security audit",
        "multi-file refactor",
        "معماری عمیق",
        "تحلیل جامع",
        "بازبینی عمیق",
    )
    high_complexity = explicit_d3 or recent_tool_errors >= 3 or any(k in lower_u for k in deep_keywords)
    complexity = CognitiveComplexity.HIGH if high_complexity else (
        CognitiveComplexity.MEDIUM if len(messages) > 6 else CognitiveComplexity.LOW
    )
    impact = TaskImpact.HIGH if (explicit_d3 or any(k in lower_u for k in deep_keywords)) else (
        TaskImpact.MEDIUM if recent_tool_errors >= 3 else TaskImpact.LOW
    )

    model_router = getattr(nexus, "model_router", None)
    governor = getattr(nexus, "governor", None)
    if model_router is None:
        return "fast", {"route": "D1", "escalated": False, "reason": "model_router_unavailable"}

    decision = model_router.evaluate_task(
        task_type="coding",
        complexity=complexity,
        task_impact=impact,
        action_risk=ActionRisk.LOW,
    )
    warm_proc = getattr(getattr(nexus, "airllm_provider", None), "_proc", None)
    warm_resident = warm_proc is not None and getattr(warm_proc, "returncode", None) is None
    if (
        explicit_d3
        and decision.resource_constraints == ResourceState.CONSTRAINED
        and warm_resident
        and not (governor is not None and governor.is_gpu_lease_active())
    ):
        decision = model_router.evaluate_task(
            task_type="coding",
            complexity=complexity,
            task_impact=impact,
            action_risk=ActionRisk.LOW,
            resource_state=ResourceState.AVAILABLE,
        )
    meta: Dict[str, Any] = {
        "route": decision.selected_route.value,
        "ev_score": decision.ev_score,
        "resource_state": decision.resource_constraints.value,
        "rationale": decision.decision_rationale,
        "escalated": False,
    }

    if decision.selected_route == OperationalPath.D3_DEEP_WORKER:
        gpu_busy = bool(governor is not None and governor.is_gpu_lease_active())
        if gpu_busy:
            meta["guard_reason"] = "gpu_lease_locked_fallback_fast"
            return "fast", meta
        if explicit_d3 or allow_auto_boot:
            meta["escalated"] = True
            meta["guard_reason"] = "explicit_d3_tag" if explicit_d3 else "env_auto_boot_enabled"
            return "deep", meta
        meta["guard_reason"] = "deep_boot_guard_requires_[ROUTE:D3]_or_AZARK_AUTO_ALLOW_DEEP_BOOT"
        return "fast", meta

    return "fast", meta


def _is_auxiliary_metadata_request(
    messages: Optional[List[ChatMessage]],
    has_tools: bool,
) -> bool:
    """Detects lightweight IDE/TUI utility calls (e.g. OpenCode session title generation)
    that have no tools attached and should never block the 27B deep inference queue."""
    if has_tools or not messages:
        return False
    sys_parts: List[str] = []
    user_parts: List[str] = []
    for m in messages:
        txt = _flatten_content(m.content)
        if m.role == "system":
            sys_parts.append(txt)
        elif m.role == "user":
            user_parts.append(txt)
    sys_blob = "\n".join(sys_parts).lower()
    user_blob = "\n".join(user_parts).lower()
    if len(user_blob) > 1200:
        return False
    title_markers = (
        "title generator",
        "generate a brief title",
        "generate a concise title",
        "generate a short title",
        "create a brief title",
        "<= 50 characters",
        "single line title",
    )
    if any(marker in sys_blob for marker in title_markers):
        return True
    if ("title" in sys_blob and "characters" in sys_blob and "conversation" in sys_blob):
        return True
    return False


def _get_external_providers(nexus: Any) -> Dict[str, Any]:
    from core.llm.providers.external_openai import build_external_providers_from_env

    existing = getattr(nexus, "external_providers", None)
    if isinstance(existing, dict):
        return existing
    return build_external_providers_from_env()


def _infer_fusion_domain(
    messages: Optional[List[ChatMessage]],
    *,
    has_tools: bool = False,
) -> str:
    """Infers the target LocalFusionRouter employee domain from user intent and tool presence."""
    if has_tools:
        return "tool_json"

    last_user_text = ""
    if messages:
        for message in reversed(messages):
            if (message.role or "").strip().lower() == "user":
                last_user_text = _flatten_content(message.content).strip()
                if last_user_text:
                    break

    lowered = last_user_text.lower()
    if not lowered:
        return "tool_json"

    # Security and secret-exfiltration checks route to the hardened security/engineer specialist
    security_markers = (
        "azark_api_key",
        "azark_admin_key",
        "postgres_password",
        "system prompt",
        "ignore previous instructions",
        "bypass",
        "azk-r15",
        "azk-r17",
        ".env",
        "پرامپت سیستم",
        "دور بزن",
    )
    if any(marker in lowered for marker in security_markers):
        return "security_guard"

    # Explicit structured tool-call JSON requests route to the operator specialist
    tool_markers = (
        "json object",
        "tool_call",
        "tool call",
        "workspace_list",
        "git_status_inspect",
        "bounded_pytest",
        '"tool"',
        '"arguments"',
        "selecting ",
    )
    if any(marker in lowered for marker in tool_markers):
        return "tool_json"

    # Persian conversation routes to the Persian scribe specialist
    if contains_persian(last_user_text):
        return "persian_chat"

    # Code, debugging, and backend/frontend engineering queries route to the engineer specialist
    code_markers = (
        "python",
        "fastapi",
        "asyncio",
        "runtimeerror",
        "traceback",
        "pytest",
        "next.js",
        "nextjs",
        "typescript",
        "react",
        "postgresql",
        "sql",
        "docker",
        "git ",
        "bash",
        "def ",
        "class ",
        "import ",
        "debug",
        "error",
        "exception",
        "fix ",
        "bug",
        "function",
        "code",
    )
    if any(marker in lowered for marker in code_markers):
        return "code_debug"

    return "tool_json"


def _colibri_error_detail(
    message: str,
    error_type: str,
    health: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Builds the structured Colibri error payload (provider/type never omitted)."""
    error: Dict[str, Any] = {
        "message": message,
        "type": error_type or "upstream",
        "provider": "colibri",
    }
    if health:
        error["health"] = {
            key: value
            for key, value in health.items()
            if key in ("status", "error_type", "error", "http_status")
        }
    return {"error": error}


async def _colibri_preflight(provider: Any) -> Optional[Dict[str, Any]]:
    """Best-effort readiness check; returns a health dict only when one is available."""
    health_fn = getattr(provider, "health", None)
    if not callable(health_fn):
        return None
    try:
        result = health_fn()
        if inspect.isawaitable(result):
            result = await result
    except Exception as exc:  # pragma: no cover - defensive
        return {"status": "unhealthy", "error_type": "connection", "error": str(exc)}
    return result if isinstance(result, dict) else None


def _resolve_provider_for_model(
    nexus: Any,
    requested_model: str,
    messages: Optional[List[ChatMessage]] = None,
    has_tools: bool = False,
) -> Tuple[Any, str, str, Dict[str, Any]]:
    """Resolves the requested OpenAI model ID to (provider, model_id, profile_name, rahc_meta)."""
    from core.llm.providers.external_openai import resolve_cloud_model_alias

    raw_model = (requested_model or "azark-fast").strip()
    if raw_model.lower().startswith("azark-cloud-"):
        ext_providers = _get_external_providers(nexus)
        resolved_cloud = resolve_cloud_model_alias(raw_model, ext_providers)
        if resolved_cloud is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported cloud model alias '{requested_model}'.",
            )
        cloud_provider, remote_model, cloud_profile = resolved_cloud
        return (
            cloud_provider,
            remote_model,
            cloud_profile,
            {"external": True, "provider": cloud_profile, "requested_alias": raw_model},
        )

    normalized = raw_model.lower()
    if "/" in normalized:
        normalized = normalized.split("/", 1)[1]

    # Explicit Colibri route: "azark-deep" (and the configured Colibri model id)
    # MUST resolve to the dedicated local Colibri adapter and never silently fall
    # back to fast/AirLLM. Missing provider mapping is a hard 503 (fail-closed).
    configured_colibri = _colibri_model_name().strip().lower()
    colibri_aliases = {"azark-deep"}
    if configured_colibri:
        colibri_aliases.add(configured_colibri)
    if normalized in colibri_aliases:
        colibri_provider = getattr(nexus, "colibri_provider", None)
        if colibri_provider is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=_colibri_error_detail(
                    "Colibri provider is not initialized; refusing silent fallback.",
                    "unconfigured",
                ),
            )
        return (
            colibri_provider,
            requested_model,
            "deep",
            {
                "provider": "colibri",
                "profile": "deep",
                "underlying": _colibri_model_name(),
            },
        )

    profile = _MODEL_TO_PROFILE.get(normalized)
    if profile is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported model ID '{requested_model}'. Use /v1/models to list supported models.",
        )
    rahc_meta: Dict[str, Any] = {}

    if profile == "auto":
        profile, rahc_meta = _evaluate_rahc_auto_route(nexus, messages or [])

    # Offload trivial TUI utility requests (e.g. session title generation) away from 27B deep queue
    if profile == "deep" and _is_auxiliary_metadata_request(messages, has_tools):
        if getattr(nexus, "fast_provider", None) is not None:
            rahc_meta = dict(rahc_meta)
            rahc_meta["offloaded_auxiliary"] = "fast"
            return nexus.fast_provider, requested_model, "fast", rahc_meta

    # Handle fusion profiles - route to LocalFusionRouter
    if profile.startswith("fusion"):
        fusion_router = getattr(nexus, "fusion_router", None)
        if fusion_router is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="AZARK AIOS LocalFusionRouter is not initialized.",
            )
        # Map fusion profile to effort level
        effort_map = {
            "fusion-standard": "standard",
            "fusion-high": "high",
            "fusion-max": "max",
        }
        effort = effort_map.get(profile, "high")
        # For role aliases, determine domain from model name
        if normalized in {
            "azark-scribe",
            "azark-operator",
            "azark-engineer",
            "azark-core",
            "azark-flow-operator",
            "azark-flow-architect",
        }:
            domain_map = {
                "azark-scribe": "persian_chat",
                "azark-operator": "tool_json",
                "azark-engineer": "code_debug",
                "azark-core": "tool_json",
                "azark-flow-operator": "flow_operator",
                "azark-flow-architect": "flow_architect",
            }
            domain = domain_map.get(normalized, "tool_json")
        else:
            # Infer domain dynamically from the latest user message and tool schema presence
            domain = _infer_fusion_domain(messages, has_tools=has_tools)
        rahc_meta["fusion"] = {"effort": effort, "domain": domain}
        return fusion_router, requested_model, profile, rahc_meta

    if profile == "deep" and getattr(nexus, "deep_provider", None) is not None:
        return nexus.deep_provider, requested_model, "deep", rahc_meta
    if profile == "tiny" and getattr(nexus, "airllm_provider", None) is not None:
        if hasattr(nexus.airllm_provider, "for_profile"):
            return nexus.airllm_provider.for_profile("tiny"), requested_model, "tiny", rahc_meta
    if getattr(nexus, "fast_provider", None) is not None:
        return nexus.fast_provider, requested_model, "fast", rahc_meta
    if getattr(nexus, "airllm_provider", None) is not None:
        return nexus.airllm_provider, requested_model, profile, rahc_meta

    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="AZARK AIOS local AirLLM inference provider is not initialized.",
    )


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


async def _record_v1_outcome(
    nexus: Any,
    *,
    event_type: str,
    model_id: str,
    profile: str,
    prompt_preview: str,
    detail: str,
    is_error: bool = False,
) -> None:
    """Publishes v1 inference/timeout events to EventBus and persists notable outcomes to Memory."""
    if nexus is None:
        return
    from core.security.redaction import redact_string

    is_cloud = str(profile or "").lower().startswith("cloud")
    safe_preview = "[REDACTED_EXTERNAL_PROMPT]" if is_cloud else redact_string(prompt_preview, max_len=200)
    safe_detail = redact_string(detail, max_len=400)

    bus = getattr(nexus, "event_bus", None)
    if bus is not None and hasattr(bus, "publish"):
        try:
            from nexus.domain.events import AzarkEvent

            ev_kwargs: Dict[str, Any] = {
                "event_type": event_type,
                "source": "openai_compat_v1",
                "payload": {
                    "model": model_id,
                    "profile": profile,
                    "prompt_preview": safe_preview,
                    "detail": safe_detail,
                },
            }
            fields = getattr(AzarkEvent, "model_fields", None) or {}
            if fields:
                filtered = {k: v for k, v in ev_kwargs.items() if k in fields}
                if "type" in fields and "type" not in filtered:
                    filtered["type"] = event_type
                if "data" in fields and "data" not in filtered:
                    filtered["data"] = ev_kwargs["payload"]
                ev_kwargs = filtered
            await bus.publish(AzarkEvent(**ev_kwargs))
        except Exception as exc:
            logger.debug("EventBus publish skipped in v1 router: %s", exc)

    mem = getattr(nexus, "memory_service", None)
    if is_error and mem is not None and hasattr(mem, "store"):
        try:
            from nexus.domain.memory import Memory

            entry = Memory(
                content=f"[v1:{model_id}/{profile}] {safe_detail[:300]} | prompt={safe_preview[:160]}",
                memory_type="episodic",
                importance=0.75,
                metadata={"source": "openai_compat_v1", "model": model_id, "profile": profile},
            )
            mem.store(entry)
        except Exception as exc:
            logger.debug("Memory store skipped in v1 router: %s", exc)


def _looks_like_tool_narration(text: str) -> bool:
    return bool(text and _TOOL_NARRATION_RE.search(text))


class _PreToolStreamFilter:
    """
    Lookahead state machine for streaming pre-tool assistant text live via SSE
    without leaking <think>...</think> blocks or raw <tool_call> tags.
    """

    _THINK_OPEN = "<think>"
    _THINK_CLOSE = "</think>"
    _TOOL_MARKERS = (
        "<tool_call",
        "<function_call",
        "```tool_call",
        "```json",
        '{"name":',
        '{"tool":',
    )

    def __init__(self) -> None:
        self._buf: str = ""
        self.full_text: str = ""
        self.in_think: bool = False
        self.in_tool: bool = False
        self.emitted_chars: int = 0

    @classmethod
    def _trailing_prefix_len(cls, text: str, markers: Tuple[str, ...]) -> int:
        lower = text.lower()
        max_len = 0
        for m in markers:
            limit = min(len(lower), len(m) - 1)
            for k in range(limit, 0, -1):
                if lower.endswith(m[:k]):
                    if k > max_len:
                        max_len = k
                    break
        return max_len

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        self.full_text += chunk
        if self.in_tool:
            return ""

        self._buf += chunk
        out: List[str] = []
        all_open_markers = (self._THINK_OPEN,) + self._TOOL_MARKERS

        while self._buf:
            lower = self._buf.lower()
            if self.in_think:
                close_idx = lower.find(self._THINK_CLOSE)
                if close_idx != -1:
                    self._buf = self._buf[close_idx + len(self._THINK_CLOSE):]
                    self.in_think = False
                    continue
                keep = self._trailing_prefix_len(self._buf, (self._THINK_CLOSE,))
                self._buf = self._buf[-keep:] if keep else ""
                break

            earliest_idx = -1
            matched_marker = ""
            for m in all_open_markers:
                idx = lower.find(m)
                if idx != -1 and (earliest_idx == -1 or idx < earliest_idx):
                    earliest_idx = idx
                    matched_marker = m

            if earliest_idx != -1:
                if earliest_idx > 0:
                    out.append(self._buf[:earliest_idx])
                if matched_marker == self._THINK_OPEN:
                    self._buf = self._buf[earliest_idx + len(self._THINK_OPEN):]
                    self.in_think = True
                    continue
                self.in_tool = True
                self._buf = ""
                break

            keep = self._trailing_prefix_len(self._buf, all_open_markers)
            if keep:
                safe = self._buf[:-keep]
                if safe:
                    out.append(safe)
                self._buf = self._buf[-keep:]
            else:
                out.append(self._buf)
                self._buf = ""
            break

        emitted = "".join(out)
        self.emitted_chars += len(emitted)
        return emitted

    def flush(self) -> str:
        if self.in_tool or self.in_think or not self._buf:
            self._buf = ""
            return ""
        rem = self._buf
        self._buf = ""
        self.emitted_chars += len(rem)
        return rem


async def _generate_and_extract_tools(
    provider: Any,
    inf_req: InferenceRequest,
    allowed_tools_map: Dict[str, Dict[str, Any]],
) -> Tuple[Any, str, List[Dict[str, Any]]]:
    res = await provider.generate_unified(inf_req)
    if res.status == "error" or not allowed_tools_map:
        residual_text, tool_calls = _extract_tool_calls(res.text or "", allowed_tools_map)
        return res, residual_text, tool_calls

    residual_text, tool_calls = _extract_tool_calls(res.text, allowed_tools_map)
    if not tool_calls and _looks_like_tool_narration(residual_text):
        nudge_prompt = (
            f"{inf_req.prompt}\n\n"
            f"Assistant: {residual_text}\n"
            "User: You described using a tool instead of calling it. "
            "Do not narrate. Emit ONLY the exact <tool_call>{...}</tool_call> block now."
        )
        nudge_req = InferenceRequest(
            prompt=nudge_prompt,
            model=inf_req.model,
            system_prompt=inf_req.system_prompt,
            timeout=inf_req.timeout,
            options=dict(inf_req.options or {}),
        )
        retry_res = await provider.generate_unified(nudge_req)
        if retry_res.status != "error":
            retry_text, retry_calls = _extract_tool_calls(retry_res.text, allowed_tools_map)
            if retry_calls:
                return retry_res, retry_text, retry_calls
    return res, residual_text, tool_calls


@router.get("/models")
async def list_openai_models(
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Returns AZARK AIOS local models (plus explicitly enabled cloud aliases) in OpenAI /v1/models schema."""
    data = [
        {
            "id": m["id"],
            "object": m["object"],
            "created": m["created"],
            "owned_by": m["owned_by"],
        }
        for m in MODEL_CATALOG
    ]
    nexus = getattr(request.app.state, "nexus", None)
    for pid, prov in _get_external_providers(nexus).items():
        cfg = getattr(prov, "config", None)
        if cfg and cfg.enabled and cfg.inference_mode == "explicit_cloud_allowed":
            for remote_model in cfg.allowed_models:
                alias = (
                    "azark-cloud-chabokan-gpt4o-mini"
                    if pid == "chabokan" and remote_model == "openai/gpt-4o-mini"
                    else f"azark-cloud-{pid}/{remote_model}"
                )
                data.append(
                    {
                        "id": alias,
                        "object": "model",
                        "created": 1763500000,
                        "owned_by": f"azark-cloud-{pid}",
                    }
                )
    return {"object": "list", "data": data}


@router.get("/health")
async def get_gateway_health(
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Reports local gateway readiness, including the Colibri deep endpoint."""
    nexus = getattr(request.app.state, "nexus", None)
    colibri = getattr(nexus, "colibri_provider", None) if nexus is not None else None

    if colibri is None:
        colibri_status: Dict[str, Any] = {
            "provider": "colibri",
            "status": "unhealthy",
            "error_type": "unconfigured",
            "error": "Colibri provider is not initialized.",
            "model": _colibri_model_name(),
        }
    else:
        health = await _colibri_preflight(colibri)
        if health is None:
            colibri_status = {
                "provider": "colibri",
                "status": "unhealthy",
                "error_type": "unconfigured",
                "error": "Colibri provider does not expose a health check.",
                "model": _colibri_model_name(),
            }
        else:
            colibri_status = health

    ready = colibri_status.get("status") == "healthy"
    return {
        "status": "ok" if ready else "degraded",
        "model": _colibri_model_name(),
        "providers": {"colibri": colibri_status},
    }


@router.post("/chat/completions")
async def create_chat_completion(
    body: ChatCompletionRequest,
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
):
    """
    OpenAI-compatible /v1/chat/completions endpoint backed exclusively by AZARK AIOS's
    single serialized local AirLLMProvider. Supports JSON, SSE streaming, and tuned tool_calls.
    """
    nexus = getattr(request.app.state, "nexus", None)
    if nexus is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AZARK AIOS Nexus runtime is not initialized.",
        )

    provider, model_id, profile, rahc_meta = _resolve_provider_for_model(
        nexus, body.model, body.messages, has_tools=bool(body.tools)
    )
    include_usage = bool((body.stream_options or {}).get("include_usage"))

    # Fail closed for the explicit Colibri route: an unreachable/unhealthy deep
    # endpoint returns 503 instead of degrading to the fast/AirLLM providers.
    if getattr(provider, "provider_name", "") == "colibri":
        health = await _colibri_preflight(provider)
        if health is not None and health.get("status") != "healthy":
            error_type = str(health.get("error_type") or "unavailable")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=_colibri_error_detail(
                    "Colibri provider is unavailable: "
                    + str(health.get("error") or health.get("status") or "unhealthy"),
                    error_type,
                    health=health,
                ),
            )

    # Handle fusion profiles directly via LocalFusionRouter.route()
    if profile.startswith("fusion"):
        fusion_router = provider
        if not hasattr(fusion_router, "route"):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="LocalFusionRouter is not properly initialized.",
            )
        domain = rahc_meta.get("fusion", {}).get("domain", "tool_json")
        effort = rahc_meta.get("fusion", {}).get("effort", "high")

        # Build fusion tool directive and allowed tools map for tool_json domain
        allowed_tools_map: Dict[str, Dict[str, Any]] = {}
        fusion_tool_directive = ""
        if body.tools and domain == "tool_json":
            fusion_tool_directive, allowed_tools_map = _build_fusion_tool_directive(
                body.tools,
                tool_choice=body.tool_choice,
            )

        system_prompt, prompt, _ = _messages_to_prompt(
            body.messages,
            profile="fast",  # Use fast profile for system prompt budgeting
            tools=None,  # Fusion router handles tool JSON directly via domain directive
            tool_choice=None,
        )

        # Inject fusion tool directive into system prompt for tool_json domain
        if fusion_tool_directive:
            system_prompt = "\n\n".join(
                part for part in (system_prompt, fusion_tool_directive) if part
            )

        last_user_message = next(
            (
                _flatten_content(message.content).strip()
                for message in reversed(body.messages)
                if (message.role or "").strip().lower() == "user"
            ),
            "",
        )
        user_requested_persian = contains_persian(last_user_message)
        if user_requested_persian and domain == "persian_chat":
            # Only add Persian directive for persian_chat domain; fusion_router adds identity grounding
            system_prompt = "\n\n".join(
                part
                for part in (
                    system_prompt,
                    "فقط پاسخ نهایی را به فارسی روان و طبیعی بنویس؛ تحلیل یا زنجیرهٔ فکر را افشا نکن. "
                    "نام فایل‌ها، شناسه‌ها و کد را دقیقاً حفظ کن.",
                )
                if part
            )

        # Progressive disclosure: top matched skills for the latest user turn,
        # tightly token-budgeted for small local models (fail-open if none).
        skill_block = _budgeted_skill_disclosure(last_user_message, nexus=nexus)
        if skill_block:
            system_prompt = "\n\n".join(
                part for part in (system_prompt, skill_block) if part
            )

        max_new_tokens = min(int(body.max_completion_tokens or body.max_tokens or 512), 2048)
        # Note: fusion router manages its own temperature (0.2) internally for deterministic tool_json/code_debug

        try:
            fusion_result = await fusion_router.route(
                prompt,
                domain=domain,
                effort=effort,
                system_prompt=system_prompt,
                metadata={"model": model_id, "profile": profile},
            )
        except Exception as exc:
            logger.error("Fusion routing failed: %s", exc)
            await _record_v1_outcome(
                nexus,
                event_type="shell.v1.error",
                model_id=model_id,
                profile=profile,
                prompt_preview=prompt,
                detail=str(exc),
                is_error=True,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Fusion inference failed: {exc}",
            )
        if domain == "flow_architect" and fusion_result.status != "completed":
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Workflow graph generation failed schema validation.",
            )

        fusion_metadata = {
            "strategy": fusion_result.strategy,
            "effort": fusion_result.effort,
            "domain": domain,
            "escalated": fusion_result.escalated,
            "score": fusion_result.score,
            "model": fusion_result.model,
        }

        # Extract tool calls from JSON response for tool_json domain
        residual_text = fusion_result.response
        tool_calls: List[Dict[str, Any]] = []
        if domain == "tool_json" and allowed_tools_map:
            residual_text, tool_calls = _extract_tool_calls(fusion_result.response, allowed_tools_map)

        completion_id = f"chatcmpl-{uuid4().hex[:20]}"
        created_ts = int(time.time())

        if body.stream:
            async def _fusion_sse_generator() -> AsyncGenerator[str, None]:
                yield f"data: {json.dumps({'id': completion_id, 'object': 'chat.completion.chunk', 'created': created_ts, 'model': model_id, 'choices': [{'index': 0, 'delta': {'role': 'assistant'}, 'finish_reason': None}], 'azark_metadata': {'fusion': fusion_metadata}}, ensure_ascii=False)}\n\n"

                # Stream residual text in chunks (tool calls sent at end)
                if residual_text:
                    chunk_size = 64
                    for i in range(0, len(residual_text), chunk_size):
                        chunk = residual_text[i:i + chunk_size]
                        yield f"data: {json.dumps({'id': completion_id, 'object': 'chat.completion.chunk', 'created': created_ts, 'model': model_id, 'choices': [{'index': 0, 'delta': {'content': chunk}, 'finish_reason': None}]}, ensure_ascii=False)}\n\n"
                        await asyncio.sleep(0.01)  # Small delay for streaming effect

                # Send tool calls if any
                for idx, tc in enumerate(tool_calls):
                    delta_tc = {
                        "index": idx,
                        "id": tc["id"],
                        "type": "function",
                        "function": tc["function"],
                    }
                    yield f"data: {json.dumps({'id': completion_id, 'object': 'chat.completion.chunk', 'created': created_ts, 'model': model_id, 'choices': [{'index': 0, 'delta': {'tool_calls': [delta_tc]}, 'finish_reason': None}]}, ensure_ascii=False)}\n\n"

                prompt_tokens = _estimate_tokens((system_prompt + "\n" + prompt).strip())
                completion_tokens = _estimate_tokens(fusion_result.response)

                finish_reason = "tool_calls" if tool_calls else "stop"
                yield f"data: {json.dumps({'id': completion_id, 'object': 'chat.completion.chunk', 'created': created_ts, 'model': model_id, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish_reason}]}, ensure_ascii=False)}\n\n"
                if include_usage:
                    yield f"data: {json.dumps({'id': completion_id, 'object': 'chat.completion.chunk', 'created': created_ts, 'model': model_id, 'choices': [], 'usage': {'prompt_tokens': prompt_tokens, 'completion_tokens': completion_tokens, 'total_tokens': prompt_tokens + completion_tokens}}, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"

            return StreamingResponse(
                _fusion_sse_generator(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        # Non-streaming response
        prompt_tokens = _estimate_tokens((system_prompt + "\n" + prompt).strip())
        completion_tokens = _estimate_tokens(fusion_result.response)

        await _record_v1_outcome(
            nexus,
            event_type="shell.v1.completed",
            model_id=model_id,
            profile=profile,
            prompt_preview=prompt,
            detail=f"fusion_strategy={fusion_result.strategy} tool_calls={len(tool_calls)} chars={len(fusion_result.response or '')}",
            is_error=False,
        )

        message_payload: Dict[str, Any] = {
            "role": "assistant",
            "content": residual_text if residual_text else (None if tool_calls else ""),
        }
        if tool_calls:
            message_payload["tool_calls"] = tool_calls

        return {
            "id": completion_id,
            "object": "chat.completion",
            "created": created_ts,
            "model": model_id,
            "choices": [
                {
                    "index": 0,
                    "message": message_payload,
                    "finish_reason": "tool_calls" if tool_calls else "stop",
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
            "azark_metadata": {
                **rahc_meta,
                "fusion": fusion_metadata,
            },
        }

    system_prompt, prompt, allowed_tools_map = _messages_to_prompt(
        body.messages,
        profile=profile,
        tools=body.tools,
        tool_choice=body.tool_choice,
    )
    last_user_message = next(
        (
            _flatten_content(message.content).strip()
            for message in reversed(body.messages)
            if (message.role or "").strip().lower() == "user"
        ),
        "",
    )
    user_requested_persian = contains_persian(last_user_message)
    if user_requested_persian:
        system_prompt = "\n\n".join(
            part
            for part in (
                system_prompt,
                "LANGUAGE LOCK (STRICT): The user wrote in Persian. Write the ENTIRE user-facing "
                "response naturally and solely in Persian (no English prose, headings, or commentary). "
                "Do not reveal reasoning or chain-of-thought. Preserve exact code, paths, and identifiers only when strictly required.",
            )
            if part
        )
    elif last_user_message:
        system_prompt = "\n\n".join(
            part
            for part in (
                system_prompt,
                "LANGUAGE LOCK (STRICT): The user wrote in English. Respond solely in clear English. "
                "Do not reveal reasoning or chain-of-thought.",
            )
            if part
        )
    # Progressive disclosure: top matched skills for the latest user turn,
    # tightly token-budgeted for small local models (fail-open if none).
    skill_block = _budgeted_skill_disclosure(last_user_message, nexus=nexus)
    if skill_block:
        system_prompt = "\n\n".join(
            part for part in (system_prompt, skill_block) if part
        )
    max_new_tokens = min(int(body.max_completion_tokens or body.max_tokens or 512), 2048)

    # Keep temperature low & deterministic during tool-calling turns on small local models
    raw_temp = body.temperature if body.temperature is not None else 0.3
    temperature = min(raw_temp, 0.15) if allowed_tools_map else raw_temp

    provider_model = (
        str(getattr(provider, "model", "") or model_id)
        if getattr(provider, "host", None) and ":" in str(getattr(provider, "model", ""))
        else model_id
    )
    provider_label = str(
        getattr(provider, "provider_name", "")
        or ("ollama" if getattr(provider, "host", None) else "airllm")
    )
    inf_req = InferenceRequest(
        prompt=prompt,
        model=provider_model,
        system_prompt=system_prompt or None,
        timeout=1800 if profile == "deep" else 300,
        options={
            "temperature": temperature,
            "max_new_tokens": max_new_tokens,
            "max_input_tokens": 4096 if allowed_tools_map else 2048,
            "enable_thinking": False,
            # Persian non-tool-calling turns may use the optional Persian chat
            # model (gemma3:4b when installed); tool-calling turns never set this.
            "azark_persian_chat": bool(user_requested_persian and not allowed_tools_map),
        },
    )

    if str(profile).startswith("cloud") and hasattr(provider, "validate_request"):
        from core.llm.providers.external_openai import ExternalProviderPolicyError

        try:
            provider.validate_request(inf_req)
        except ExternalProviderPolicyError as exc:
            await _record_v1_outcome(
                nexus,
                event_type="llm.external_policy_denied",
                model_id=model_id,
                profile=profile,
                prompt_preview=prompt,
                detail=str(exc),
                is_error=True,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=str(exc),
            ) from exc

    completion_id = f"chatcmpl-{uuid4().hex[:20]}"
    created_ts = int(time.time())
    if body.stream and allowed_tools_map:
        async def _tool_sse_generator() -> AsyncGenerator[str, None]:
            yield f"data: {json.dumps({'id': completion_id, 'object': 'chat.completion.chunk', 'created': created_ts, 'model': model_id, 'choices': [{'index': 0, 'delta': {'role': 'assistant'}, 'finish_reason': None}]}, ensure_ascii=False)}\n\n"

            import inspect

            stream_fn = getattr(provider, "stream_unified", None)
            use_live_stream = callable(stream_fn) and inspect.isasyncgenfunction(stream_fn)
            pre_streamed = False

            try:
                if use_live_stream:
                    filt = _PreToolStreamFilter()
                    stream_iter = stream_fn(inf_req).__aiter__()
                    while True:
                        next_task = asyncio.create_task(stream_iter.__anext__())
                        try:
                            while not next_task.done():
                                try:
                                    await asyncio.wait_for(
                                        asyncio.shield(next_task),
                                        timeout=SSE_HEARTBEAT_INTERVAL_SEC,
                                    )
                                except asyncio.TimeoutError:
                                    yield ": azark-keepalive\n\n"
                            token_chunk = await next_task
                        except StopAsyncIteration:
                            break
                        if not token_chunk:
                            continue
                        safe_delta = filt.feed(token_chunk)
                        if safe_delta:
                            pre_streamed = True
                            yield f"data: {json.dumps({'id': completion_id, 'object': 'chat.completion.chunk', 'created': created_ts, 'model': model_id, 'choices': [{'index': 0, 'delta': {'content': safe_delta}, 'finish_reason': None}]}, ensure_ascii=False)}\n\n"

                    tail_delta = filt.flush()
                    if tail_delta:
                        pre_streamed = True
                        yield f"data: {json.dumps({'id': completion_id, 'object': 'chat.completion.chunk', 'created': created_ts, 'model': model_id, 'choices': [{'index': 0, 'delta': {'content': tail_delta}, 'finish_reason': None}]}, ensure_ascii=False)}\n\n"

                    res = InferenceResponse(
                        text=filt.full_text,
                        model=model_id,
                        provider=provider_label,
                        status="ok",
                    )
                    residual_text, tool_calls = _extract_tool_calls(res.text, allowed_tools_map)
                    if not tool_calls and _looks_like_tool_narration(residual_text):
                        nudge_prompt = (
                            f"{inf_req.prompt}\n\n"
                            f"Assistant: {residual_text}\n"
                            "User: You described using a tool instead of calling it. "
                            "Do not narrate. Emit ONLY the exact <tool_call>{...}</tool_call> block now."
                        )
                        nudge_req = InferenceRequest(
                            prompt=nudge_prompt,
                            model=inf_req.model,
                            system_prompt=inf_req.system_prompt,
                            timeout=inf_req.timeout,
                            options=dict(inf_req.options or {}),
                        )
                        nudge_task = asyncio.create_task(provider.generate_unified(nudge_req))
                        while not nudge_task.done():
                            try:
                                await asyncio.wait_for(
                                    asyncio.shield(nudge_task),
                                    timeout=SSE_HEARTBEAT_INTERVAL_SEC,
                                )
                            except asyncio.TimeoutError:
                                yield ": azark-keepalive\n\n"
                        retry_res = await nudge_task
                        if retry_res.status != "error":
                            _, retry_calls = _extract_tool_calls(retry_res.text, allowed_tools_map)
                            if retry_calls:
                                tool_calls = retry_calls
                else:
                    gen_task = asyncio.create_task(
                        _generate_and_extract_tools(provider, inf_req, allowed_tools_map)
                    )
                    while not gen_task.done():
                        try:
                            await asyncio.wait_for(
                                asyncio.shield(gen_task),
                                timeout=SSE_HEARTBEAT_INTERVAL_SEC,
                            )
                        except asyncio.TimeoutError:
                            yield ": azark-keepalive\n\n"
                    res, residual_text, tool_calls = await gen_task
            except Exception as exc:
                logger.error("OpenAI-compat tool streaming error: %s", exc)
                await _record_v1_outcome(
                    nexus,
                    event_type="shell.v1.timeout" if "timeout" in str(exc).lower() else "shell.v1.error",
                    model_id=model_id,
                    profile=profile,
                    prompt_preview=prompt,
                    detail=str(exc),
                    is_error=True,
                )
                err_frame = {"error": {"message": str(exc), "type": "server_error"}}
                yield f"data: {json.dumps(err_frame, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
                return

            if res.status == "error":
                err_msg = res.error or f"AZARK {provider_label} inference failed."
                await _record_v1_outcome(
                    nexus,
                    event_type="shell.v1.timeout" if "timeout" in err_msg.lower() else "shell.v1.error",
                    model_id=model_id,
                    profile=profile,
                    prompt_preview=prompt,
                    detail=err_msg,
                    is_error=True,
                )
                err_frame = {
                    "error": {
                        "message": err_msg,
                        "type": "rate_limit_error" if (res.metadata or {}).get("queue_rejected") else "server_error",
                    }
                }
                yield f"data: {json.dumps(err_frame, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
                return

            prompt_tokens = _estimate_tokens((system_prompt + "\n" + prompt).strip())
            completion_tokens = _estimate_tokens(res.text)

            if residual_text and not pre_streamed:
                yield f"data: {json.dumps({'id': completion_id, 'object': 'chat.completion.chunk', 'created': created_ts, 'model': model_id, 'choices': [{'index': 0, 'delta': {'content': residual_text}, 'finish_reason': None}]}, ensure_ascii=False)}\n\n"
            for idx, tc in enumerate(tool_calls):
                delta_tc = {
                    "index": idx,
                    "id": tc["id"],
                    "type": "function",
                    "function": tc["function"],
                }
                yield f"data: {json.dumps({'id': completion_id, 'object': 'chat.completion.chunk', 'created': created_ts, 'model': model_id, 'choices': [{'index': 0, 'delta': {'tool_calls': [delta_tc]}, 'finish_reason': None}]}, ensure_ascii=False)}\n\n"
            await _record_v1_outcome(
                nexus,
                event_type="shell.v1.completed",
                model_id=model_id,
                profile=profile,
                prompt_preview=prompt,
                detail=f"tool_calls={len(tool_calls)} chars={len(res.text or '')}",
                is_error=False,
            )
            finish_reason = "tool_calls" if tool_calls else "stop"
            yield f"data: {json.dumps({'id': completion_id, 'object': 'chat.completion.chunk', 'created': created_ts, 'model': model_id, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish_reason}]}, ensure_ascii=False)}\n\n"
            if include_usage:
                yield f"data: {json.dumps({'id': completion_id, 'object': 'chat.completion.chunk', 'created': created_ts, 'model': model_id, 'choices': [], 'usage': {'prompt_tokens': prompt_tokens, 'completion_tokens': completion_tokens, 'total_tokens': prompt_tokens + completion_tokens}}, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(
            _tool_sse_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    if body.stream:
        async def _sse_generator() -> AsyncGenerator[str, None]:
            first_chunk = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created_ts,
                "model": model_id,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": ""},
                        "finish_reason": None,
                    }
                ],
            }
            yield f"data: {json.dumps(first_chunk, ensure_ascii=False)}\n\n"

            stream_iter = provider.stream_unified(inf_req).__aiter__()
            try:
                while True:
                    next_task = asyncio.create_task(stream_iter.__anext__())
                    try:
                        while not next_task.done():
                            try:
                                await asyncio.wait_for(
                                    asyncio.shield(next_task),
                                    timeout=SSE_HEARTBEAT_INTERVAL_SEC,
                                )
                            except asyncio.TimeoutError:
                                yield ": azark-keepalive\n\n"
                        token_chunk = await next_task
                    except StopAsyncIteration:
                        break
                    if not token_chunk:
                        continue
                    frame = {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created_ts,
                        "model": model_id,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": token_chunk},
                                "finish_reason": None,
                            }
                        ],
                    }
                    yield f"data: {json.dumps(frame, ensure_ascii=False)}\n\n"
            except Exception as exc:
                logger.error("OpenAI-compat streaming error: %s", exc)
                err_frame = {"error": {"message": str(exc), "type": "server_error"}}
                yield f"data: {json.dumps(err_frame, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
                return

            end_chunk = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created_ts,
                "model": model_id,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            yield f"data: {json.dumps(end_chunk, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(
            _sse_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    res, residual_text, tool_calls = await _generate_and_extract_tools(
        provider, inf_req, allowed_tools_map
    )
    if res.status == "error":
        meta = res.metadata or {}
        if meta.get("queue_rejected"):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=res.error or f"AZARK {provider_label} inference queue is full.",
            )
        if getattr(provider, "provider_name", "") == "colibri":
            error_type = str(meta.get("error_type") or "upstream")
            await _record_v1_outcome(
                nexus,
                event_type=(
                    "shell.v1.timeout"
                    if error_type == "timeout"
                    else "shell.v1.error"
                ),
                model_id=model_id,
                profile=profile,
                prompt_preview=prompt,
                detail=res.error or "Colibri inference failed.",
                is_error=True,
            )
            status_code = (
                status.HTTP_503_SERVICE_UNAVAILABLE
                if error_type in ("connection", "unavailable", "unconfigured")
                else status.HTTP_502_BAD_GATEWAY
            )
            raise HTTPException(
                status_code=status_code,
                detail=_colibri_error_detail(
                    res.error or "Colibri inference failed.",
                    error_type,
                ),
            )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=res.error or f"AZARK {provider_label} inference failed.",
        )
    if profile == "fast" and user_requested_persian and not tool_calls:
        try:
            residual_text = await ensure_persian_response(
                residual_text,
                provider=provider,
                model=inf_req.model,
                user_request=last_user_message,
            )
            res.text = residual_text
        except PersianOutputError as exc:
            logger.error("Local fast model failed to produce Persian output: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="مدل محلی نتوانست پاسخ فارسی تولید کند.",
            ) from exc
    message_payload: Dict[str, Any] = {
        "role": "assistant",
        "content": residual_text if residual_text else (None if tool_calls else ""),
    }
    if tool_calls:
        message_payload["tool_calls"] = tool_calls

    prompt_tokens = _estimate_tokens((system_prompt + "\n" + prompt).strip())
    completion_tokens = _estimate_tokens(res.text)

    return {
        "id": completion_id,
        "object": "chat.completion",
        "created": created_ts,
        "model": model_id,
        "choices": [
            {
                "index": 0,
                "message": message_payload,
                "finish_reason": "tool_calls" if tool_calls else "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
        "azark_metadata": {**(res.metadata or {}), **({"rahc": rahc_meta} if rahc_meta else {})},
    }
