"""Canonical structured-output schemas for local workflow model roles."""

from __future__ import annotations

import copy
import json
import os
import re
from typing import Any


_DEFAULT_FLOW_OPERATOR_MODEL = "azark-flow-operator:v1"
_DEFAULT_FLOW_ARCHITECT_MODEL = "azark-flow-architect:v1"


def resolve_flow_model(role: str) -> str:
    """Resolve the configured model for a workflow role at call time."""
    settings = {
        "flow_operator": ("AZARK_FLOW_OPERATOR_MODEL", _DEFAULT_FLOW_OPERATOR_MODEL),
        "flow_architect": ("AZARK_FLOW_ARCHITECT_MODEL", _DEFAULT_FLOW_ARCHITECT_MODEL),
    }
    try:
        env_name, default = settings[role]
    except KeyError as exc:
        raise ValueError(f"Unsupported workflow model role: {role}") from exc
    return os.getenv(env_name, "").strip() or default


FLOW_OPERATOR_MODEL = resolve_flow_model("flow_operator")
FLOW_ARCHITECT_MODEL = resolve_flow_model("flow_architect")

WORKFLOW_GRAPH_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["name", "nodes", "connections"],
    "properties": {
        "name": {"type": "string"},
        "nodes": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "name", "type", "typeVersion", "position"],
                "properties": {
                    "id": {"type": "string"},
                    "name": {"type": "string"},
                    "type": {"type": "string"},
                    "typeVersion": {"type": "integer"},
                    "position": {
                        "type": "array",
                        "items": {"type": "integer"},
                    },
                },
            },
        },
        "connections": {"type": "object"},
    },
}

FLOW_TOOL_CALL_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["tool", "arguments"],
    "properties": {
        "tool": {"type": "string"},
        "arguments": {"type": "object"},
    },
}

_SECRET_MARKERS = ("sk-", "ghp_")
_SENSITIVE_KEY_RE = re.compile(r"(?:password|passwd|secret|api[_-]?key|token|credential)", re.IGNORECASE)
_FORBIDDEN_TOOL_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:delete_workflow|get_credentials)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)


def build_flow_ollama_payload(
    role: str,
    system_prompt: str,
    user_prompt: str,
    structured: bool = True,
) -> dict[str, Any]:
    """Build a deterministic Ollama ``/api/chat`` payload for a flow role."""
    model = resolve_flow_model(role)
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "stream": False,
        "think": False,
        "options": {"temperature": 0.0, "num_predict": 1024},
    }
    if structured:
        if role == "flow_architect":
            payload["format"] = copy.deepcopy(WORKFLOW_GRAPH_SCHEMA)
        else:
            payload["format"] = copy.deepcopy(FLOW_TOOL_CALL_SCHEMA)
    return payload


def validate_workflow_graph_payload(obj: Any) -> bool:
    """Validate graph structure and reject embedded credentials or unsafe tools."""
    if not isinstance(obj, dict):
        return False
    if not isinstance(obj.get("name"), str):
        return False
    nodes = obj.get("nodes")
    connections = obj.get("connections")
    if not isinstance(nodes, list) or not isinstance(connections, dict):
        return False

    required_node_fields = ("id", "name", "type", "typeVersion", "position")
    for node in nodes:
        if not isinstance(node, dict) or any(field not in node for field in required_node_fields):
            return False
        if any(not isinstance(node[field], str) for field in ("id", "name", "type")):
            return False
        if isinstance(node["typeVersion"], bool) or not isinstance(node["typeVersion"], int):
            return False
        position = node["position"]
        if not isinstance(position, list) or any(
            isinstance(coordinate, bool) or not isinstance(coordinate, int)
            for coordinate in position
        ):
            return False

    pending = [obj]
    visited: set[int] = set()
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            identity = id(value)
            if identity in visited:
                continue
            visited.add(identity)
            for key, child in value.items():
                key_text = str(key)
                if _SENSITIVE_KEY_RE.search(key_text) or _FORBIDDEN_TOOL_RE.search(key_text):
                    return False
                pending.append(child)
        elif isinstance(value, (list, tuple)):
            identity = id(value)
            if identity in visited:
                continue
            visited.add(identity)
            pending.extend(value)
        elif isinstance(value, str):
            lowered = value.lower()
            if any(marker in lowered for marker in _SECRET_MARKERS):
                return False
            if _FORBIDDEN_TOOL_RE.search(value):
                return False
    return True
