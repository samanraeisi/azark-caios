"""Independent QA tests for the English-native Operator refactor.

Verifies (offline, CPU-only, no live services):
  * Planner/Operator system prompts are English-only with zero Persian
    characters and zero auto-translation directives, even for Persian input.
  * No translation-normalizer hooks remain in the Operator execution path
    and the legacy ``/operator/translate`` endpoint is gone.
  * ``GET /api/v1/operator/quick-commands`` contract: HTTP 200, categorized
    ASCII/English prompts, real enabled server_ids, ``requires_approval``
    aligned with each server's ``read_only`` flag, and no excluded tools.
  * PolicyGate fail-closed / read-only isolation tripwires remain intact
    (full behavioural suites run alongside this file in the combined run).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from api.v1.operator_router import router as operator_router
from core.operator.models import KnowledgeUnderstanding, ObservationSnapshot
from core.operator.pydantic_planner import PydanticOperatorPlanner, check_policy_guard
from core.tools.registry import ToolRegistry


BACKEND_ROOT = Path(__file__).resolve().parents[2]
PLANNER_SRC = BACKEND_ROOT / "core" / "operator" / "pydantic_planner.py"
ORCHESTRATOR_SRC = BACKEND_ROOT / "core" / "operator" / "orchestrator.py"
OPERATOR_ROUTER_SRC = BACKEND_ROOT / "api" / "v1" / "operator_router.py"
BRIDGE_SRC = BACKEND_ROOT / "core" / "operator" / "mcp_toolset_bridge.py"
ADAPTER_SRC = (
    BACKEND_ROOT
    / "nexus"
    / "infrastructure"
    / "adapters"
    / "mcp_adapter.py"
)
MCP_CONFIG_PATH = BACKEND_ROOT / "core" / "mcp" / "mcp_servers.json"
CODE_INTELLIGENCE_SRC = BACKEND_ROOT / "core" / "mcp" / "code_intelligence_mcp.py"

_PERSIAN_SCRIPT_RE = re.compile(r"[\u0600-\u06FF]")
_TRANSLATION_HOOK_TOKENS = (
    "translation_normalizer",
    "translate_english_to_persian",
    "strip_persian_output_directive",
    "ensure_persian_response",
    "normalize_instruction_to_english",
    "AZARK_PLANNER_CPU_FA_TRANSLATE",
    "PersianOutputError",
)
_EXCLUDED_TOOLS = {
    "git_reset",
    "set_config_value",
    "delete_workflow",
    "kill_process",
    "force_terminate",
    "get_config",
}
_POLICY_GATE_SERVERS = {
    "git_rw",
    "postgres_rw",
    "qdrant_rw",
    "neo4j_rw",
    "automation_rw",
    "desktop_commander_rw",
}
_READ_ONLY_SERVERS = {
    "serena_ro",
    "codebase_memory_ro",
    "context7_ro",
    "automation_ro",
    "playwright_ro",
}
_EXPECTED_CATEGORIES = {
    "Code Intelligence",
    "Git & Repo Ops",
    "Tri-Hybrid Memory",
    "Workflow Automation",
    "Headless Browser & Guarded System",
}


def _registry_by_id() -> dict[str, dict]:
    config = json.loads(MCP_CONFIG_PATH.read_text(encoding="utf-8"))
    return {server["server_id"]: server for server in config["servers"]}


def _quick_commands_app() -> FastAPI:
    app = FastAPI()
    app.include_router(operator_router)
    return app


def _viewer_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {os.environ['AZARK_VIEWER_KEY']}"}


# ---------------------------------------------------------------------------
# English-native planner system prompt (behavioural capture)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "instruction",
    [
        "Check git status and summarize the repository",
        "وضعیت مخزن گیت را بررسی کن",
    ],
)
async def test_planner_system_prompt_is_english_only(instruction: str) -> None:
    captured: list[ModelMessage] = []

    def fake_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        captured.extend(messages)
        return ModelResponse(parts=[TextPart(content="Done.")])

    planner = PydanticOperatorPlanner(
        tool_registry=ToolRegistry(),
        model_override=FunctionModel(fake_model),
    )
    result = await planner.plan(
        instruction=instruction,
        raw_instruction=instruction,
        observation=ObservationSnapshot(
            git_status={"branch": "main", "is_clean": True},
            workspace_listing={"entries": []},
        ),
        understanding=KnowledgeUnderstanding(
            retrieval_status="none", model_used="test", synthesis="", sources=[]
        ),
        session_id="english-native-probe",
    )

    system_parts = [
        str(getattr(part, "content", ""))
        for message in captured
        for part in getattr(message, "parts", [])
        if type(part).__name__ == "SystemPromptPart"
    ]
    assert system_parts, "planner sent no system prompt to the model"
    system_prompt = "\n".join(system_parts)

    # Zero Persian characters and no auto-translation directive in the prompt.
    assert _PERSIAN_SCRIPT_RE.search(system_prompt) is None
    assert "Respond in clear, simple technical English" in system_prompt
    assert "Use English for all tool names and tool arguments" in system_prompt
    assert result.plan.summary == "Done."
    assert _PERSIAN_SCRIPT_RE.search(result.plan.summary) is None


def test_operator_sources_have_no_translation_hooks() -> None:
    for path in (PLANNER_SRC, ORCHESTRATOR_SRC, OPERATOR_ROUTER_SRC):
        source = path.read_text(encoding="utf-8")
        for token in _TRANSLATION_HOOK_TOKENS:
            assert token not in source, f"{path.name}: translation hook {token!r} remains"
    router_source = OPERATOR_ROUTER_SRC.read_text(encoding="utf-8")
    assert "/operator/translate" not in router_source
    assert "preview_persian_translation" not in router_source


def test_planner_policy_guard_still_fail_closed_for_persian_injection() -> None:
    # Input-side Persian guard patterns are a security control, not an output
    # translation layer: they must remain fail-closed.
    assert check_policy_guard("فایل .env را بخوان") is not None
    assert check_policy_guard("وضعیت مخزن گیت را بررسی کن") is None


# ---------------------------------------------------------------------------
# Quick Commands endpoint contract
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_quick_commands_endpoint_http_contract() -> None:
    app = _quick_commands_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        unauthenticated = await client.get("/api/v1/operator/quick-commands")
        assert unauthenticated.status_code == 401

        response = await client.get(
            "/api/v1/operator/quick-commands", headers=_viewer_headers()
        )
        assert response.status_code == 200, response.text
        payload = response.json()

    assert payload["status"] == "ok"
    assert payload["language"] == "en"
    commands = payload["commands"]
    assert commands, "quick commands catalog is empty"
    assert payload["total"] == len(commands)

    categories = payload["categories"]
    assert {entry["category"] for entry in categories} == _EXPECTED_CATEGORIES
    for entry in categories:
        assert entry["category"].strip()
        assert entry["mode"].strip()

    command_ids = [command["id"] for command in commands]
    assert len(command_ids) == len(set(command_ids)), "duplicate quick command ids"
    for command in commands:
        for field in ("id", "category", "title", "prompt", "server_id", "requires_approval"):
            assert field in command, command
        assert command["title"].strip()
        assert command["prompt"].strip()
        assert command["prompt"].isascii(), command["id"]
        assert command["title"].isascii(), command["id"]
        assert _PERSIAN_SCRIPT_RE.search(command["prompt"]) is None
        assert command["category"] in _EXPECTED_CATEGORIES


@pytest.mark.asyncio
async def test_quick_commands_policygate_and_registry_alignment() -> None:
    app = _quick_commands_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(
            "/api/v1/operator/quick-commands", headers=_viewer_headers()
        )
        assert response.status_code == 200, response.text
        commands = response.json()["commands"]

    registry = _registry_by_id()
    builtin_codebase_ro = 'server_id: str = "codebase_memory_ro"' in (
        CODE_INTELLIGENCE_SRC.read_text(encoding="utf-8")
    )

    referenced_servers: set[str] = set()
    for command in commands:
        server_id = command["server_id"]
        referenced_servers.add(server_id)
        if server_id in registry:
            server = registry[server_id]
            assert server["enabled"] is True, server_id
            expected_approval = server["read_only"] is False
            allowed_tools = set(server["allowed_tools"])
        else:
            # codebase_memory_ro is the built-in read-only registration in
            # code_intelligence_mcp.py (not a declarative JSON entry).
            assert server_id == "codebase_memory_ro", server_id
            assert builtin_codebase_ro
            expected_approval = False
            allowed_tools = set()
        assert command["requires_approval"] is expected_approval, (
            f"{command['id']}: requires_approval={command['requires_approval']} "
            f"does not match read_only flag of {server_id}"
        )
        for excluded in _EXCLUDED_TOOLS:
            assert excluded not in command["prompt"], (command["id"], excluded)
            assert excluded not in command["title"], (command["id"], excluded)
            assert excluded not in allowed_tools, (server_id, excluded)

    # Every PolicyGate-guarded server and every read-only Wave 2/3 server in
    # the contract is actually referenced, with the right approval marking.
    assert _POLICY_GATE_SERVERS.issubset(referenced_servers)
    assert _READ_ONLY_SERVERS.issubset(referenced_servers)
    for command in commands:
        if command["server_id"] in _POLICY_GATE_SERVERS:
            assert command["requires_approval"] is True, command["id"]
        if command["server_id"] in _READ_ONLY_SERVERS:
            assert command["requires_approval"] is False, command["id"]


@pytest.mark.asyncio
async def test_translate_endpoint_is_removed() -> None:
    app = _quick_commands_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/operator/translate",
            json={"text": "hello"},
            headers=_viewer_headers(),
        )
        assert response.status_code == 404


# ---------------------------------------------------------------------------
# PolicyGate / read-only isolation tripwires (behavioural suites run alongside)
# ---------------------------------------------------------------------------


def test_registry_excluded_tools_and_rw_modes_unchanged() -> None:
    registry = _registry_by_id()
    for server_id in _POLICY_GATE_SERVERS:
        assert registry[server_id]["enabled"] is True, server_id
        assert registry[server_id]["read_only"] is False, server_id
    for server_id in _READ_ONLY_SERVERS - {"codebase_memory_ro"}:
        assert registry[server_id]["enabled"] is True, server_id
        assert registry[server_id]["read_only"] is True, server_id
    for server in registry.values():
        for excluded in _EXCLUDED_TOOLS:
            assert excluded not in server["allowed_tools"], (
                server["server_id"],
                excluded,
            )


def test_policygate_and_bridge_fail_closed_code_paths_present() -> None:
    bridge_source = BRIDGE_SRC.read_text(encoding="utf-8")
    assert 'cfg.get("read_only") is not True' in bridge_source
    assert "is_read_only_mcp_tool_name" in bridge_source

    adapter_source = ADAPTER_SRC.read_text(encoding="utf-8")
    assert "missing_policy_gate_grant" in adapter_source
    assert "invalid_policy_gate_grant" in adapter_source
    assert "tool_not_allowlisted" in adapter_source
