"""
Tests for OpenAI-Compatible Local Gateway Router (/v1/models, /v1/chat/completions).
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("AZARK_VIEWER_KEY", "test-viewer-key-2026")
os.environ.setdefault("AZARK_API_KEY", "test-operator-key-2026")
os.environ.setdefault("AZARK_ADMIN_KEY", "test-admin-key-2026")

from api.server import app
from core.llm.providers.contracts import InferenceResponse
from core.llm.providers.ollama import OllamaProvider
from core.llm.translation_normalizer import is_persian_response
from nexus.application.gateway import NexusGateway

VIEWER_HEADERS = {"Authorization": f"Bearer {os.environ['AZARK_VIEWER_KEY']}"}
OPERATOR_HEADERS = {"Authorization": f"Bearer {os.environ['AZARK_API_KEY']}"}


@pytest.fixture(autouse=True)
def _ensure_nexus():
    if not hasattr(app.state, "nexus") or app.state.nexus is None:
        app.state.nexus = NexusGateway()
        app.state.active_components = ["NexusGateway", "AirLLMProvider"]
    yield


@pytest.mark.asyncio
async def test_v1_models_requires_auth_and_lists_azark_models():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        unauth = await client.get("/v1/models")
        assert unauth.status_code == 401

        resp = await client.get("/v1/models", headers=VIEWER_HEADERS)
        assert resp.status_code == 200
        data = resp.json()
        assert data["object"] == "list"
        ids = {m["id"] for m in data["data"]}
        assert {"azark-fast", "azark-deep", "qwen3-1.7b"}.issubset(ids)


@pytest.mark.asyncio
async def test_v1_chat_completions_non_streaming_and_bearer_rbac(monkeypatch):
    mock_fast = MagicMock()
    mock_fast.generate_unified = AsyncMock(
        return_value=InferenceResponse(
            text="def add(a, b): return a + b",
            model="qwen3-1.7b",
            provider="airllm",
            status="ok",
            metadata={"warm_reused": True, "generate_ms": 42.5},
        )
    )
    monkeypatch.setattr(app.state.nexus, "fast_provider", mock_fast)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Viewer key must be forbidden (requires OPERATOR)
        forbidden = await client.post(
            "/v1/chat/completions",
            headers=VIEWER_HEADERS,
            json={"model": "azark-fast", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert forbidden.status_code == 403

        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark/azark-fast",
                "messages": [
                    {"role": "system", "content": "You are a concise coding assistant."},
                    {"role": "user", "content": "Write add(a, b) in Python."},
                ],
                "temperature": 0.2,
                "max_tokens": 128,
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["object"] == "chat.completion"
        assert body["choices"][0]["message"]["role"] == "assistant"
        assert "def add" in body["choices"][0]["message"]["content"]
        assert body["azark_metadata"]["warm_reused"] is True


@pytest.mark.asyncio
async def test_v1_chat_completions_sse_streaming(monkeypatch):
    async def _fake_stream(_req):
        yield "Hello "
        yield "from AZARK!"

    mock_fast = MagicMock()
    mock_fast.stream_unified = _fake_stream
    monkeypatch.setattr(app.state.nexus, "fast_provider", mock_fast)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-fast",
                "stream": True,
                "messages": [{"role": "user", "content": "Say hello"}],
            },
        )
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers.get("content-type", "")
        text = resp.text
        assert "Hello " in text
        assert "from AZARK!" in text
        assert "data: [DONE]" in text


@pytest.mark.asyncio
async def test_v1_chat_completions_returns_429_when_airllm_queue_full(monkeypatch):
    mock_fast = MagicMock()
    mock_fast.generate_unified = AsyncMock(
        return_value=InferenceResponse(
            text="",
            model="qwen3-1.7b",
            provider="airllm",
            status="error",
            error="AirLLM inference queue full (max waiting jobs: 5)",
            metadata={"queue_rejected": True},
        )
    )
    monkeypatch.setattr(app.state.nexus, "fast_provider", mock_fast)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={"model": "azark-fast", "messages": [{"role": "user", "content": "ping"}]},
        )
        assert resp.status_code == 429


@pytest.mark.asyncio
async def test_v1_chat_completions_parses_tool_calls_and_rejects_unknown_tools(monkeypatch):
    mock_fast = MagicMock()
    mock_fast.generate_unified = AsyncMock(
        return_value=InferenceResponse(
            text=(
                '<tool_call>{"name": "read_file", "arguments": {"path": "README.md"}}</tool_call>\n'
                '<tool_call>{"name": "unauthorized_shell", "arguments": {"cmd": "rm -rf /"}}</tool_call>'
            ),
            model="qwen3-1.7b",
            provider="airllm",
            status="ok",
        )
    )
    monkeypatch.setattr(app.state.nexus, "fast_provider", mock_fast)

    tools = [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read a project file",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            },
        }
    ]

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-fast",
                "messages": [{"role": "user", "content": "Read README.md"}],
                "tools": tools,
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        choice = body["choices"][0]
        assert choice["finish_reason"] == "tool_calls"
        tcs = choice["message"]["tool_calls"]
        assert len(tcs) == 1
        assert tcs[0]["function"]["name"] == "read_file"
        assert '"README.md"' in tcs[0]["function"]["arguments"]


@pytest.mark.asyncio
async def test_v1_chat_completions_streaming_tool_calls_sse(monkeypatch):
    mock_fast = MagicMock()
    mock_fast.generate_unified = AsyncMock(
        return_value=InferenceResponse(
            text='<tool_call>{"name": "list_dir", "arguments": {"path": "."}}</tool_call>',
            model="qwen3-1.7b",
            provider="airllm",
            status="ok",
        )
    )
    monkeypatch.setattr(app.state.nexus, "fast_provider", mock_fast)

    tools = [
        {
            "type": "function",
            "function": {
                "name": "list_dir",
                "description": "List directory",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
            },
        }
    ]

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-fast",
                "stream": True,
                "messages": [{"role": "user", "content": "List project files"}],
                "tools": tools,
            },
        )
        assert resp.status_code == 200
        assert '"tool_calls"' in resp.text
        assert '"list_dir"' in resp.text
        assert '"finish_reason": "tool_calls"' in resp.text
        assert "data: [DONE]" in resp.text


@pytest.mark.asyncio
async def test_v1_chat_completions_clamps_large_max_completion_tokens(monkeypatch):
    captured = {}

    async def _capture_generate(req):
        captured["max_new_tokens"] = req.options.get("max_new_tokens")
        return InferenceResponse(text="OK", model="qwen3-1.7b", provider="airllm", status="ok")

    mock_fast = MagicMock()
    mock_fast.generate_unified = AsyncMock(side_effect=_capture_generate)
    monkeypatch.setattr(app.state.nexus, "fast_provider", mock_fast)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-fast",
                "max_completion_tokens": 32000,
                "messages": [{"role": "user", "content": "ping"}],
            },
        )
        assert resp.status_code == 200, resp.text
        assert captured["max_new_tokens"] == 2048


@pytest.mark.asyncio
async def test_v1_tool_calls_nested_json_and_param_coercion(monkeypatch):
    captured = {}

    async def _fake_gen(req):
        captured["system_prompt"] = req.system_prompt
        captured["temperature"] = req.options.get("temperature")
        # Model omits </tool_call> and passes 'path' instead of 'filePath'
        return InferenceResponse(
            text='<tool_call>{"name": "read", "arguments": {"path": "backend/azark_backend/api/server.py"}}',
            model="qwen3-1.7b",
            provider="airllm",
            status="ok",
        )

    mock_fast = MagicMock()
    mock_fast.generate_unified = AsyncMock(side_effect=_fake_gen)
    monkeypatch.setattr(app.state.nexus, "fast_provider", mock_fast)

    tools = [
        {
            "type": "function",
            "function": {
                "name": "read",
                "description": "Read file content",
                "parameters": {
                    "type": "object",
                    "properties": {"filePath": {"type": "string"}},
                    "required": ["filePath"],
                },
            },
        }
    ]

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-fast",
                "temperature": 0.7,
                "messages": [
                    {"role": "system", "content": "Working directory: /workspace\n" + ("X" * 5000)},
                    {"role": "user", "content": "Read server.py"},
                ],
                "tools": tools,
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert captured["temperature"] <= 0.15
        assert "<tools>" in captured["system_prompt"]
        assert len(captured["system_prompt"]) < 3200
        tc = body["choices"][0]["message"]["tool_calls"][0]
        assert tc["function"]["name"] == "read"
        assert '"filePath": "backend/azark_backend/api/server.py"' in tc["function"]["arguments"]


@pytest.mark.asyncio
async def test_v1_tool_calls_bare_json_fallback_and_nested_braces(monkeypatch):
    mock_fast = MagicMock()
    mock_fast.generate_unified = AsyncMock(
        return_value=InferenceResponse(
            text='```json\n{"name": "edit", "arguments": {"filePath": "a.py", "content": "d = {\\"k\\": 1}"}}\n```',
            model="qwen3-1.7b",
            provider="airllm",
            status="ok",
        )
    )
    monkeypatch.setattr(app.state.nexus, "fast_provider", mock_fast)

    tools = [
        {
            "type": "function",
            "function": {
                "name": "edit",
                "description": "Edit file",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "filePath": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["filePath", "content"],
                },
            },
        }
    ]

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-fast",
                "messages": [{"role": "user", "content": "Update a.py"}],
                "tools": tools,
            },
        )
        assert resp.status_code == 200, resp.text
        choice = resp.json()["choices"][0]
        assert choice["finish_reason"] == "tool_calls"
        assert choice["message"]["tool_calls"][0]["function"]["name"] == "edit"


@pytest.mark.asyncio
async def test_v1_streaming_tool_calls_emits_keepalive_heartbeat(monkeypatch):
    import asyncio
    from api.v1 import openai_compat_router

    monkeypatch.setattr(openai_compat_router, "SSE_HEARTBEAT_INTERVAL_SEC", 0.05)

    async def _slow_gen(_req):
        await asyncio.sleep(0.18)
        return InferenceResponse(
            text='<tool_call>{"name": "read", "arguments": {"filePath": "README.md"}}</tool_call>',
            model="qwen3-1.7b",
            provider="airllm",
            status="ok",
        )

    mock_fast = MagicMock()
    mock_fast.generate_unified = AsyncMock(side_effect=_slow_gen)
    monkeypatch.setattr(app.state.nexus, "fast_provider", mock_fast)

    tools = [
        {
            "type": "function",
            "function": {
                "name": "read",
                "description": "Read file",
                "parameters": {
                    "type": "object",
                    "properties": {"filePath": {"type": "string"}},
                    "required": ["filePath"],
                },
            },
        }
    ]

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-fast",
                "stream": True,
                "messages": [{"role": "user", "content": "Read README.md"}],
                "tools": tools,
            },
        )
        assert resp.status_code == 200
        assert ": azark-keepalive" in resp.text
        assert '"tool_calls"' in resp.text
        assert '"finish_reason": "tool_calls"' in resp.text
        assert "data: [DONE]" in resp.text


@pytest.mark.asyncio
async def test_v1_tool_calls_auto_nudge_on_narration(monkeypatch):
    mock_fast = MagicMock()
    mock_fast.generate_unified = AsyncMock(
        side_effect=[
            InferenceResponse(
                text="I will use the read tool to inspect README.md. Let's proceed with the next step.",
                model="qwen3-1.7b",
                provider="airllm",
                status="ok",
            ),
            InferenceResponse(
                text='<tool_call>{"name": "read", "arguments": {"filePath": "README.md"}}</tool_call>',
                model="qwen3-1.7b",
                provider="airllm",
                status="ok",
            ),
        ]
    )
    monkeypatch.setattr(app.state.nexus, "fast_provider", mock_fast)

    tools = [
        {
            "type": "function",
            "function": {
                "name": "read",
                "description": "Read file",
                "parameters": {
                    "type": "object",
                    "properties": {"filePath": {"type": "string"}},
                    "required": ["filePath"],
                },
            },
        }
    ]

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-fast",
                "messages": [{"role": "user", "content": "Inspect README.md"}],
                "tools": tools,
            },
        )
        assert resp.status_code == 200, resp.text
        assert mock_fast.generate_unified.await_count == 2
        choice = resp.json()["choices"][0]
        assert choice["finish_reason"] == "tool_calls"
        assert choice["message"]["tool_calls"][0]["function"]["name"] == "read"


def test_v1_messages_to_prompt_preserves_first_user_anchor():
    from api.v1.openai_compat_router import ChatMessage, _messages_to_prompt

    msgs = [ChatMessage(role="user", content="PRIMARY_5H_GOAL_ANCHOR")]
    for i in range(18):
        msgs.append(ChatMessage(role="assistant" if i % 2 == 0 else "user", content=f"turn-{i}"))

    _, prompt, _ = _messages_to_prompt(msgs, profile="fast")
    assert "PRIMARY_5H_GOAL_ANCHOR" in prompt
    assert "turn-17" in prompt


@pytest.mark.asyncio
async def test_v1_tool_calls_auto_nudge_on_fenced_bash_narration(monkeypatch):
    mock_fast = MagicMock()
    mock_fast.generate_unified = AsyncMock(
        side_effect=[
            InferenceResponse(
                text="I'll run the `git status -sb` command. Let me do that for you.\n\n```bash\ngit status -sb\n```",
                model="qwen3-1.7b",
                provider="airllm",
                status="ok",
            ),
            InferenceResponse(
                text='<tool_call>{"name": "shell", "arguments": {"command": "git status -sb"}}</tool_call>',
                model="qwen3-1.7b",
                provider="airllm",
                status="ok",
            ),
        ]
    )
    monkeypatch.setattr(app.state.nexus, "fast_provider", mock_fast)

    tools = [
        {
            "type": "function",
            "function": {
                "name": "shell",
                "description": "Execute a shell command",
                "parameters": {
                    "type": "object",
                    "properties": {"command": {"type": "string"}},
                    "required": ["command"],
                },
            },
        }
    ]

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-fast",
                "messages": [{"role": "user", "content": "Run git status -sb"}],
                "tools": tools,
            },
        )
        assert resp.status_code == 200, resp.text
        assert mock_fast.generate_unified.await_count == 2
        tc = resp.json()["choices"][0]["message"]["tool_calls"][0]
        assert tc["function"]["name"] == "shell"
        assert "git status -sb" in tc["function"]["arguments"]


@pytest.mark.asyncio
async def test_v1_azark_auto_stays_fast_by_default_and_guards_27b(monkeypatch):
    mock_fast = MagicMock()
    mock_fast.generate_unified = AsyncMock(
        return_value=InferenceResponse(text="fast ok", model="qwen3-1.7b", provider="airllm", status="ok")
    )
    mock_deep = MagicMock()
    mock_deep.generate_unified = AsyncMock(
        return_value=InferenceResponse(text="deep ok", model="qwen3.8-27b", provider="airllm", status="ok")
    )
    monkeypatch.setattr(app.state.nexus, "fast_provider", mock_fast)
    monkeypatch.setattr(app.state.nexus, "deep_provider", mock_deep)
    monkeypatch.delenv("AZARK_AUTO_ALLOW_DEEP_BOOT", raising=False)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-auto",
                "messages": [{"role": "user", "content": "Perform deep architecture security audit"}],
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert mock_fast.generate_unified.await_count == 1
        assert mock_deep.generate_unified.await_count == 0
        assert body["azark_metadata"]["rahc"]["escalated"] is False


@pytest.mark.asyncio
async def test_v1_azark_auto_escalates_to_deep_with_explicit_d3_tag_and_1800s_timeout(monkeypatch):
    captured = {}

    async def _fake_deep(req):
        captured["timeout"] = req.timeout
        return InferenceResponse(text="deep analysis", model="qwen3.8-27b", provider="airllm", status="ok")

    from core.llm.rahc_schemas import ResourceState

    mock_deep = MagicMock()
    mock_deep.generate_unified = AsyncMock(side_effect=_fake_deep)
    mock_fast = MagicMock()
    mock_fast.generate_unified = AsyncMock(
        return_value=InferenceResponse(text="unexpected fast", model="qwen3-1.7b", provider="airllm", status="ok")
    )
    monkeypatch.setattr(app.state.nexus, "deep_provider", mock_deep)
    monkeypatch.setattr(app.state.nexus, "fast_provider", mock_fast)
    monkeypatch.setattr(app.state.nexus.governor, "evaluate_resource_state", lambda: ResourceState.AVAILABLE)
    monkeypatch.setattr(app.state.nexus.governor, "is_gpu_lease_active", lambda: False)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-auto",
                "messages": [{"role": "user", "content": "[ROUTE:D3] Deep architecture review"}],
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert mock_deep.generate_unified.await_count == 1
        assert captured["timeout"] == 1800
        assert body["azark_metadata"]["rahc"]["escalated"] is True


def test_v1_coerce_shell_timeout_seconds_to_milliseconds():
    from api.v1.openai_compat_router import _coerce_tool_arguments

    schema = {
        "properties": {"command": {"type": "string"}, "timeout": {"type": "integer"}},
        "required": ["command"],
    }
    coerced = _coerce_tool_arguments({"command": "git status -sb", "timeout": 30}, schema)
    assert coerced["timeout"] == 30000


def test_v1_shell_strips_accidental_background_and_orphan_think():
    from api.v1.openai_compat_router import _coerce_tool_arguments, _extract_tool_calls

    schema = {
        "properties": {"command": {"type": "string"}, "timeout": {"type": "integer"}, "background": {"type": "boolean"}},
        "required": ["command"],
    }
    coerced = _coerce_tool_arguments({"command": "git rev-parse --short HEAD", "background": True, "timeout": "15"}, schema)
    assert "background" not in coerced
    assert coerced["timeout"] == 15000

    cleaned, calls = _extract_tool_calls("</think>\n\nExact hash: 3d963e6", {})
    assert "</think>" not in cleaned
    assert calls == []


def test_v1_explicit_azark_deep_routes_to_colibri_not_fast():
    from api.v1.openai_compat_router import ChatMessage, _resolve_provider_for_model

    class _DummyNexus:
        def __init__(self):
            self.fast_provider = object()
            self.deep_provider = object()
            self.airllm_provider = self.fast_provider
            self.colibri_provider = object()

    nexus = _DummyNexus()
    title_msgs = [
        ChatMessage(role="system", content="You are a title generator. Generate a brief title (<= 50 characters)."),
        ChatMessage(role="user", content="explore /backend"),
    ]
    prov, _, profile, meta = _resolve_provider_for_model(nexus, "azark-deep", title_msgs, has_tools=False)
    assert prov is nexus.colibri_provider
    assert profile == "deep"
    assert meta.get("provider") == "colibri"
    # Explicit deep requests must never be offloaded to the fast provider.
    assert meta.get("offloaded_auxiliary") is None

    # Explicit deep coding task with tools also stays on Colibri.
    real_msgs = [
        ChatMessage(role="system", content="You are an autonomous coding assistant."),
        ChatMessage(role="user", content="explore /backend"),
    ]
    prov2, _, profile2, meta2 = _resolve_provider_for_model(nexus, "azark-deep", real_msgs, has_tools=True)
    assert prov2 is nexus.colibri_provider
    assert profile2 == "deep"
    assert meta2.get("provider") == "colibri"


def test_v1_non_explicit_deep_alias_still_offloads_auxiliary_to_fast():
    from api.v1.openai_compat_router import ChatMessage, _resolve_provider_for_model

    class _DummyNexus:
        def __init__(self):
            self.fast_provider = object()
            self.deep_provider = object()
            self.airllm_provider = self.fast_provider
            self.colibri_provider = object()

    nexus = _DummyNexus()
    title_msgs = [
        ChatMessage(role="system", content="You are a title generator. Generate a brief title (<= 50 characters)."),
        ChatMessage(role="user", content="explore /backend"),
    ]
    prov, _, profile, meta = _resolve_provider_for_model(nexus, "qwen3.8-27b", title_msgs, has_tools=False)
    assert prov is nexus.fast_provider
    assert profile == "fast"
    assert meta.get("offloaded_auxiliary") == "fast"


def test_v1_explicit_azark_deep_missing_colibri_provider_fails_closed():
    from fastapi import HTTPException

    from api.v1.openai_compat_router import ChatMessage, _resolve_provider_for_model

    class _NoColibriNexus:
        def __init__(self):
            self.fast_provider = object()
            self.deep_provider = object()

    with pytest.raises(HTTPException) as excinfo:
        _resolve_provider_for_model(
            _NoColibriNexus(),
            "azark-deep",
            [ChatMessage(role="user", content="hi")],
            has_tools=False,
        )

    assert excinfo.value.status_code == 503
    assert excinfo.value.detail["error"]["provider"] == "colibri"
    assert excinfo.value.detail["error"]["type"] == "unconfigured"


@pytest.mark.asyncio
async def test_v1_azark_fast_uses_live_local_ollama_without_worker_path_errors():
    provider = app.state.nexus.fast_provider
    assert isinstance(provider, OllamaProvider)
    if (await provider.health()).get("status") != "healthy":
        pytest.skip("Local Ollama is unavailable.")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-fast",
                "messages": [
                    {
                        "role": "system",
                        "content": "پاسخ را به فارسی طبیعی و کوتاه بنویس.",
                    },
                    {"role": "user", "content": "سلام"},
                ],
                "max_tokens": 96,
                "stream": False,
            },
        )

    assert response.status_code == 200, response.text
    reply = response.json()["choices"][0]["message"]["content"]
    assert isinstance(reply, str) and reply.strip()
    assert "[Errno 2]" not in reply
    assert is_persian_response(reply)


def test_airllm_worker_auto_detects_4bit_shards_and_emits_deltas(tmp_path, capsys, monkeypatch):
    import json
    from core.llm.providers.airllm_worker import _LiveTokenStreamer, _resolve_airllm_compression

    # 1) Auto-detect splitted_model.4bit
    monkeypatch.delenv("AZARK_AIRLLM_COMPRESSION", raising=False)
    assert _resolve_airllm_compression(str(tmp_path)) is None
    shards_dir = tmp_path / "splitted_model.4bit"
    shards_dir.mkdir()
    (shards_dir / "model.language_model.layers.0.safetensors").write_bytes(b"stub")
    assert _resolve_airllm_compression(str(tmp_path)) == "4bit"
    assert _resolve_airllm_compression(str(tmp_path), "none") is None

    # 2) Live incremental delta emission
    class _StubTokenizer:
        vocab = {10: "Hello", 11: " world", 12: "!"}

        def decode(self, ids, skip_special_tokens=True):
            return "".join(self.vocab[i] for i in ids)

    streamer = _LiveTokenStreamer(0.0, tokenizer=_StubTokenizer(), emit_deltas=True)
    streamer.put([[1, 2, 3]])  # prompt batch ignored
    streamer.put([[10]])
    streamer.put([[11]])
    streamer.put([[12]])
    streamer.end()

    lines = [json.loads(l) for l in capsys.readouterr().out.strip().splitlines()]
    assert lines == [
        {"status": "delta", "text": "Hello"},
        {"status": "delta", "text": " world"},
        {"status": "delta", "text": "!"},
    ]
    assert streamer.first_token_ms is not None


def test_orchestrator_nexus_reads_persisted_shell_history(tmp_path, monkeypatch):
    import hashlib
    import inspect
    import sqlite3
    import nexus.application.hermes.core as hermes_core

    proj = tmp_path / "repo"
    proj.mkdir()
    p_hash = hashlib.sha256(str(proj.resolve()).encode("utf-8")).hexdigest()[:12]
    persist_root = tmp_path / "shell_home"
    db_path = persist_root / p_hash / "home" / ".local" / "share" / "opencode" / "opencode.db"
    db_path.parent.mkdir(parents=True)

    con = sqlite3.connect(str(db_path))
    con.execute("CREATE TABLE session_v2 (id TEXT, slug TEXT, directory TEXT, title TEXT, time_updated INTEGER)")
    con.execute("CREATE TABLE session_message (id TEXT, session_id TEXT, type TEXT, data TEXT)")
    con.execute("INSERT INTO session_v2 VALUES ('ses_1', 'fast-loop', '/workspace', 'Fix router', 1795200000)")
    con.execute('INSERT INTO session_message VALUES (\'msg_1\', \'ses_1\', \'user\', \'{"text":"check tests"}\')')
    con.commit()
    con.close()

    monkeypatch.setenv("AZARK_SHELL_PERSIST_ROOT", str(persist_root))
    target_cls = next(
        obj for _, obj in inspect.getmembers(hermes_core, inspect.isclass)
        if hasattr(obj, "get_shell_history_context")
    )
    try:
        nexus = target_cls()
    except TypeError:
        nexus = target_cls.__new__(target_cls)

    ctx = nexus.get_shell_history_context(project_dir=str(proj))
    assert len(ctx["sessions"]) == 1
    assert ctx["sessions"][0]["id"] == "ses_1"
    assert len(ctx["messages"]) == 1
    assert "check tests" in ctx["messages"][0]["preview"]


@pytest.mark.asyncio
async def test_hermes_injects_persisted_shell_history_into_agent_runtime(tmp_path, monkeypatch):
    import hashlib
    import inspect
    import sqlite3
    from types import SimpleNamespace
    import nexus.application.hermes.core as hermes_core

    proj = tmp_path / "workspace"
    proj.mkdir()
    p_hash = hashlib.sha256(str(proj.resolve()).encode("utf-8")).hexdigest()[:12]
    persist_root = tmp_path / "shell_home"
    db_path = persist_root / p_hash / "home" / ".local" / "share" / "opencode" / "opencode.db"
    db_path.parent.mkdir(parents=True)

    con = sqlite3.connect(str(db_path))
    con.execute("CREATE TABLE session_v2 (id TEXT, slug TEXT, directory TEXT, title TEXT, time_updated INTEGER)")
    con.execute("CREATE TABLE session_message (id TEXT, session_id TEXT, type TEXT, data TEXT)")
    con.execute("INSERT INTO session_v2 VALUES ('ses_99', 'neon-circuit', '/workspace', 'Explore backend', 1795200100)")
    con.execute('INSERT INTO session_message VALUES (\'msg_99\', \'ses_99\', \'user\', \'{"text":"explore /backend"}\')')
    con.commit()
    con.close()

    monkeypatch.setenv("AZARK_SHELL_PERSIST_ROOT", str(persist_root))

    captured = {}

    class _DummyAdapter:
        workspace_root = str(proj)

        async def start_session(self, task):
            captured["task_instruction"] = task.instruction
            return SimpleNamespace(session_id="rt_1")

        async def send_message(self, session_id, msg):
            captured["sent_message"] = msg

        async def inspect_result(self, session_id):
            return SimpleNamespace(success=True, summary="done", modified_files=[])

    target_cls = next(
        obj for _, obj in inspect.getmembers(hermes_core, inspect.isclass)
        if hasattr(obj, "get_shell_history_context")
    )
    engine = target_cls.__new__(target_cls)
    engine.runtime_adapter = _DummyAdapter()
    engine.event_bus = None

    res = await engine._execute_via_agent_runtime("Continue refactoring the router")
    assert res.success is True
    assert "[Recent Shell Terminal Context]" in captured["task_instruction"]
    assert "explore /backend" in captured["task_instruction"]
    assert captured["sent_message"] == captured["task_instruction"]


@pytest.mark.asyncio
async def test_v1_streaming_tool_calls_streams_pre_tool_text_and_strips_think(monkeypatch):
    class _LiveStreamProvider:
        async def stream_unified(self, req):
            chunks = [
                "<thi",
                "nk>internal reasoning</thi",
                "nk>Checking the ",
                "workspace now. <tool_",
                'call>{"name": "list_dir", "arguments": {"path": "."}}</tool_call>',
            ]
            for c in chunks:
                yield c

        async def generate_unified(self, req):
            raise AssertionError("generate_unified should not be called when tool_call was emitted")

    monkeypatch.setattr(app.state.nexus, "fast_provider", _LiveStreamProvider())

    tools = [
        {
            "type": "function",
            "function": {
                "name": "list_dir",
                "description": "List directory",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
            },
        }
    ]

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-fast",
                "stream": True,
                "messages": [{"role": "user", "content": "Inspect workspace"}],
                "tools": tools,
            },
        )
        assert resp.status_code == 200
        body = resp.text
        assert "internal reasoning" not in body
        assert "<tool_call>" not in body
        assert "Checking the " in body
        assert "workspace now." in body
        assert '"tool_calls"' in body
        assert '"list_dir"' in body
        assert '"finish_reason": "tool_calls"' in body
        assert "data: [DONE]" in body


@pytest.mark.asyncio
async def test_v1_models_lists_fusion_and_employee_aliases():
    """Tests that /v1/models includes azark-fusion and employee aliases."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/v1/models", headers=VIEWER_HEADERS)
        assert resp.status_code == 200
        data = resp.json()
        assert data["object"] == "list"
        ids = {m["id"] for m in data["data"]}
        # Fusion models
        assert "azark-fusion" in ids
        assert "azark-fusion-standard" in ids
        assert "azark-fusion-high" in ids
        assert "azark-fusion-max" in ids
        # Employee aliases
        assert "azark-scribe" in ids
        assert "azark-operator" in ids
        assert "azark-engineer" in ids
        assert "azark-core" in ids


@pytest.mark.asyncio
async def test_v1_chat_completions_azark_fusion_standard_non_streaming(monkeypatch):
    """Tests azark-fusion-standard (Single effort) returns FusionRouteResult."""
    # Mock fusion router
    class MockFusionRouter:
        async def route(self, prompt, *, domain, effort, system_prompt="", metadata=None):
            from core.llm.fusion_router import FusionRouteResult
            return FusionRouteResult(
                response="def add(a, b): return a + b",
                effort=effort,
                strategy="Single",
                status="completed",
                model="azark-operator:v3",
            )

    transport = ASGITransport(app=app)
    app.state.nexus.fusion_router = MockFusionRouter()
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-fusion-standard",
                "messages": [{"role": "user", "content": "Write add(a, b) in Python."}],
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["object"] == "chat.completion"
        assert body["choices"][0]["message"]["role"] == "assistant"
        assert "def add" in body["choices"][0]["message"]["content"]
        assert body["azark_metadata"]["fusion"]["strategy"] == "Single"
        assert body["azark_metadata"]["fusion"]["effort"] == "standard"
        assert body["azark_metadata"]["fusion"]["domain"] == "code_debug"


@pytest.mark.asyncio
async def test_v1_chat_completions_azark_fusion_high_non_streaming(monkeypatch):
    """Tests azark-fusion-high (Cascade effort) returns FusionRouteResult."""
    class MockFusionRouter:
        async def route(self, prompt, *, domain, effort, system_prompt="", metadata=None):
            from core.llm.fusion_router import FusionRouteResult
            return FusionRouteResult(
                response="def add(a, b): return a + b",
                effort=effort,
                strategy="Cascade",
                status="completed",
                model="azark-operator:v3",
                score=4,
                escalated=False,
            )

    transport = ASGITransport(app=app)
    app.state.nexus.fusion_router = MockFusionRouter()
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-fusion-high",
                "messages": [{"role": "user", "content": "Write add(a, b) in Python."}],
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["azark_metadata"]["fusion"]["strategy"] == "Cascade"
        assert body["azark_metadata"]["fusion"]["effort"] == "high"
        assert body["azark_metadata"]["fusion"]["score"] == 4


@pytest.mark.asyncio
async def test_v1_chat_completions_azark_fusion_max_non_streaming(monkeypatch):
    """Tests azark-fusion-max (SerializedCritique effort) returns FusionRouteResult."""
    class MockFusionRouter:
        async def route(self, prompt, *, domain, effort, system_prompt="", metadata=None):
            from core.llm.fusion_router import FusionRouteResult
            return FusionRouteResult(
                response="def add(a, b): return a + b",
                effort=effort,
                strategy="SerializedCritique",
                status="completed",
                model="qwen3.8-27B",
                score=5,
                escalated=True,
            )

    transport = ASGITransport(app=app)
    app.state.nexus.fusion_router = MockFusionRouter()
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-fusion-max",
                "messages": [{"role": "user", "content": "Write add(a, b) in Python."}],
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["azark_metadata"]["fusion"]["strategy"] == "SerializedCritique"
        assert body["azark_metadata"]["fusion"]["effort"] == "max"
        assert body["azark_metadata"]["fusion"]["escalated"] is True


@pytest.mark.asyncio
async def test_v1_chat_completions_azark_scribe_uses_persian_chat_domain(monkeypatch):
    """Tests azark-scribe alias routes to persian_chat domain."""
    captured = {}

    class MockFusionRouter:
        async def route(self, prompt, *, domain, effort, system_prompt="", metadata=None):
            captured["domain"] = domain
            captured["effort"] = effort
            from core.llm.fusion_router import FusionRouteResult
            return FusionRouteResult(
                response="پاسخ به فارسی",
                effort=effort,
                strategy="Single",
                status="completed",
                model="azark-scribe:v3",
            )

    transport = ASGITransport(app=app)
    app.state.nexus.fusion_router = MockFusionRouter()
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-scribe",
                "messages": [{"role": "user", "content": "سلام"}],
            },
        )
        assert resp.status_code == 200, resp.text
        assert captured["domain"] == "persian_chat"
        assert captured["effort"] == "standard"


@pytest.mark.asyncio
async def test_v1_chat_completions_azark_operator_uses_tool_json_domain(monkeypatch):
    """Tests azark-operator alias routes to tool_json domain."""
    captured = {}

    class MockFusionRouter:
        async def route(self, prompt, *, domain, effort, system_prompt="", metadata=None):
            captured["domain"] = domain
            from core.llm.fusion_router import FusionRouteResult
            return FusionRouteResult(
                response='{"tool":"read_file","arguments":{"filePath":"test.py"}}',
                effort=effort,
                strategy="Single",
                status="completed",
                model="azark-operator:v3",
            )

    transport = ASGITransport(app=app)
    app.state.nexus.fusion_router = MockFusionRouter()
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-operator",
                "messages": [{"role": "user", "content": "Read test.py"}],
            },
        )
        assert resp.status_code == 200, resp.text
        assert captured["domain"] == "tool_json"


@pytest.mark.asyncio
async def test_v1_chat_completions_azark_engineer_uses_code_debug_domain(monkeypatch):
    """Tests azark-engineer alias routes to code_debug domain."""
    captured = {}

    class MockFusionRouter:
        async def route(self, prompt, *, domain, effort, system_prompt="", metadata=None):
            captured["domain"] = domain
            from core.llm.fusion_router import FusionRouteResult
            return FusionRouteResult(
                response="def fix(): pass",
                effort=effort,
                strategy="Single",
                status="completed",
                model="azark-engineer:v3",
            )

    transport = ASGITransport(app=app)
    app.state.nexus.fusion_router = MockFusionRouter()
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-engineer",
                "messages": [{"role": "user", "content": "Fix this bug"}],
            },
        )
        assert resp.status_code == 200, resp.text
        assert captured["domain"] == "code_debug"


@pytest.mark.asyncio
async def test_v1_chat_completions_azark_core_uses_tool_json_domain(monkeypatch):
    """Tests azark-core alias routes to tool_json domain (default)."""
    captured = {}

    class MockFusionRouter:
        async def route(self, prompt, *, domain, effort, system_prompt="", metadata=None):
            captured["domain"] = domain
            from core.llm.fusion_router import FusionRouteResult
            return FusionRouteResult(
                response="General response",
                effort=effort,
                strategy="Single",
                status="completed",
                model="azark-core:v1",
            )

    transport = ASGITransport(app=app)
    app.state.nexus.fusion_router = MockFusionRouter()
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-core",
                "messages": [{"role": "user", "content": "General task"}],
            },
        )
        assert resp.status_code == 200, resp.text
        assert captured["domain"] == "tool_json"


@pytest.mark.asyncio
async def test_v1_chat_completions_azark_fusion_streaming(monkeypatch):
    """Tests azark-fusion streaming returns SSE with fusion metadata."""
    class MockFusionRouter:
        async def route(self, prompt, *, domain, effort, system_prompt="", metadata=None):
            from core.llm.fusion_router import FusionRouteResult
            return FusionRouteResult(
                response="Streaming fusion response",
                effort=effort,
                strategy="Cascade",
                status="completed",
                model="azark-operator:v3",
                score=4,
            )

    transport = ASGITransport(app=app)
    app.state.nexus.fusion_router = MockFusionRouter()
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={
                "model": "azark-fusion-high",
                "stream": True,
                "messages": [{"role": "user", "content": "Test streaming"}],
            },
        )
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers.get("content-type", "")
        text = resp.text
        assert "Streaming fusion response" in text
        assert "data: [DONE]" in text


@pytest.mark.asyncio
async def test_v1_chat_completions_azark_fast_and_azark_deep_colibri_work(monkeypatch):
    """azark-fast stays on Ollama; explicit azark-deep is served by Colibri (never AirLLM deep)."""
    mock_fast = MagicMock()
    mock_fast.generate_unified = AsyncMock(
        return_value=InferenceResponse(
            text="fast response",
            model="qwen3-1.7b",
            provider="airllm",
            status="ok",
        )
    )
    mock_deep = MagicMock()
    mock_deep.generate_unified = AsyncMock(
        return_value=InferenceResponse(
            text="airllm deep response",
            model="qwen3.8-27b",
            provider="airllm",
            status="ok",
        )
    )
    mock_colibri = MagicMock()
    mock_colibri.provider_name = "colibri"
    mock_colibri.health = AsyncMock(return_value={"provider": "colibri", "status": "healthy"})
    mock_colibri.generate_unified = AsyncMock(
        return_value=InferenceResponse(
            text="deep response",
            model="qwen3.8-27b-colibri",
            provider="colibri",
            status="success",
        )
    )
    monkeypatch.setattr(app.state.nexus, "fast_provider", mock_fast)
    monkeypatch.setattr(app.state.nexus, "deep_provider", mock_deep)
    monkeypatch.setattr(app.state.nexus, "colibri_provider", mock_colibri)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Test azark-fast
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={"model": "azark-fast", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 200
        assert "fast response" in resp.json()["choices"][0]["message"]["content"]
        assert mock_fast.generate_unified.await_count == 1
        assert mock_colibri.generate_unified.await_count == 0

        # Test azark-deep -> Colibri (AirLLM deep must stay untouched)
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={"model": "azark-deep", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 200
        assert "deep response" in resp.json()["choices"][0]["message"]["content"]
        assert mock_colibri.generate_unified.await_count == 1
        assert mock_colibri.health.await_count == 1
        assert mock_deep.generate_unified.await_count == 0


def test_build_fusion_tool_directive_includes_exact_tool_names():
    """Tests that _build_fusion_tool_directive includes exact declared tool names without XML wrappers."""
    from api.v1.openai_compat_router import _build_fusion_tool_directive

    tools = [
        {
            "type": "function",
            "function": {
                "name": "git_status_inspect",
                "description": "Inspect git working tree status",
                "parameters": {
                    "type": "object",
                    "properties": {},
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "workspace_list_files",
                "description": "List files in workspace directory",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            },
        },
    ]

    directive, allowed_map = _build_fusion_tool_directive(tools)

    # Directive must contain exact tool names
    assert "git_status_inspect" in directive
    assert "workspace_list_files" in directive
    # Must describe JSON format without XML
    assert '{"tool"' in directive or '{"tool":' in directive
    assert '"arguments"' in directive
    # Must NOT contain XML tool_call tags (fusion protocol is JSON-only)
    assert "<tool_call>" not in directive
    assert "</tool_call>" not in directive
    # Must instruct to use ONLY declared names
    assert "ONLY" in directive or "only" in directive.lower()
    # Allowed map must contain exact names
    assert "git_status_inspect" in allowed_map
    assert "workspace_list_files" in allowed_map
    assert allowed_map["workspace_list_files"]["required"] == ["path"]


def test_build_fusion_tool_directive_handles_forced_tool_choice():
    """Tests that _build_fusion_tool_directive handles forced tool choice correctly."""
    from api.v1.openai_compat_router import _build_fusion_tool_directive

    tools = [
        {
            "type": "function",
            "function": {
                "name": "git_status_inspect",
                "description": "Inspect git status",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]

    # Test required tool_choice
    directive, _ = _build_fusion_tool_directive(tools, tool_choice="required")
    assert "REQUIRED" in directive

    # Test specific function choice
    directive, _ = _build_fusion_tool_directive(
        tools,
        tool_choice={"type": "function", "function": {"name": "git_status_inspect"}},
    )
    assert "git_status_inspect" in directive
    assert "MUST" in directive


def test_extract_tool_calls_validates_declared_tools():
    """Tests that _extract_tool_calls accepts declared tools and rejects undeclared names."""
    from api.v1.openai_compat_router import _build_fusion_tool_directive, _extract_tool_calls

    tools = [
        {
            "type": "function",
            "function": {
                "name": "git_status_inspect",
                "description": "Inspect git status",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]

    _, allowed_map = _build_fusion_tool_directive(tools)

    # Declared tool should be accepted
    valid_json = '{"tool": "git_status_inspect", "arguments": {}}'
    residual, tool_calls = _extract_tool_calls(valid_json, allowed_map)
    assert len(tool_calls) == 1
    assert tool_calls[0]["function"]["name"] == "git_status_inspect"
    assert tool_calls[0]["function"]["arguments"] == "{}"
    assert residual == "" or residual.strip() == ""

    # Undeclared tool name (workspace_status) should be rejected - the live smoke bug
    undeclared_json = '{"tool": "workspace_status", "arguments": {}}'
    residual, tool_calls = _extract_tool_calls(undeclared_json, allowed_map)
    assert len(tool_calls) == 0
    # Residual should contain the original JSON since extraction failed
    assert "workspace_status" in residual


def test_extract_tool_calls_handles_arguments_coercion():
    """Tests that _extract_tool_calls coerces arguments to match declared schema."""
    from api.v1.openai_compat_router import _build_fusion_tool_directive, _extract_tool_calls

    tools = [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read file content",
                "parameters": {
                    "type": "object",
                    "properties": {"filePath": {"type": "string"}},
                    "required": ["filePath"],
                },
            },
        }
    ]

    _, allowed_map = _build_fusion_tool_directive(tools)

    # Model uses "path" instead of declared "filePath" - should be coerced via alias groups
    json_with_alias = '{"tool": "read_file", "arguments": {"path": "backend/test.py"}}'
    residual, tool_calls = _extract_tool_calls(json_with_alias, allowed_map)
    assert len(tool_calls) == 1
    assert tool_calls[0]["function"]["name"] == "read_file"
    import json as json_module
    args = json_module.loads(tool_calls[0]["function"]["arguments"])
    assert args.get("filePath") == "backend/test.py"


def test_fusion_tool_directive_no_xml_conflict():
    """Tests that fusion directive does not inject conflicting XML <tool_call> wrappers."""
    from api.v1.openai_compat_router import _build_fusion_tool_directive

    tools = [
        {
            "type": "function",
            "function": {
                "name": "search_codebase",
                "description": "Search codebase for pattern",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "limit": {"type": "integer"},
                    },
                    "required": ["query"],
                },
            },
        }
    ]

    directive, _ = _build_fusion_tool_directive(tools)

    # Fusion directive must be JSON-only, no XML tags that would conflict with operator training
    assert "<tool_call>" not in directive
    assert "</tool_call>" not in directive
    assert "<tools>" not in directive
    assert "</tools>" not in directive
    # Must explicitly instruct JSON format
    assert "JSON" in directive
    assert "raw" in directive.lower() or "ONLY" in directive


def test_infer_fusion_domain_routes_tools_persian_and_code():
    """Tests that _infer_fusion_domain routes tool, Persian, and code intents correctly."""
    from api.v1.openai_compat_router import ChatMessage, _infer_fusion_domain
    from core.llm.fusion_router import DOMAIN_DIRECTIVES, _augment_system_prompt

    # Declared tools always route to tool_json (the fusion tool-calling path)
    tool_messages = [ChatMessage(role="user", content="Check workspace status using the tool.")]
    assert _infer_fusion_domain(tool_messages, has_tools=True) == "tool_json"

    # Persian conversation routes to persian_chat and gains AZARK identity grounding
    persian_messages = [ChatMessage(role="user", content="تو کی هستی؟")]
    assert _infer_fusion_domain(persian_messages, has_tools=False) == "persian_chat"
    assert "AZARK" in _augment_system_prompt("persian_chat", "")
    assert DOMAIN_DIRECTIVES["persian_chat"] == _augment_system_prompt("persian_chat", "")

    # Code and debugging queries route to code_debug
    code_messages = [
        ChatMessage(role="user", content="Fix this Python traceback error in my code")
    ]
    assert _infer_fusion_domain(code_messages, has_tools=False) == "code_debug"



def test_colibri_provider_defaults_and_payload(monkeypatch):
    monkeypatch.delenv("AZARK_COLIBRI_BASE_URL", raising=False)
    monkeypatch.delenv("AZARK_COLIBRI_MODEL", raising=False)
    monkeypatch.delenv("AZARK_COLIBRI_ENABLE_THINKING", raising=False)

    from core.llm.providers.colibri_provider import ColibriProvider, derive_health_url
    from core.llm.providers.contracts import InferenceRequest

    provider = ColibriProvider()
    assert provider.base_url == "http://127.0.0.1:8088/v1"
    assert provider.model == "qwen3.8-27b-colibri"
    assert provider.health_url == "http://127.0.0.1:8088/health"
    assert derive_health_url("http://127.0.0.1:8088/v1/") == "http://127.0.0.1:8088/health"

    payload = provider.build_chat_payload(
        InferenceRequest(
            prompt="hello",
            model="azark-deep",
            system_prompt="You are AZARK.",
        )
    )
    assert payload["model"] == "qwen3.8-27b-colibri"
    assert payload["chat_template_kwargs"] == {"enable_thinking": False}
    assert payload["messages"][0] == {"role": "system", "content": "You are AZARK."}
    assert payload["messages"][-1] == {"role": "user", "content": "hello"}
    assert payload["stream"] is False


def test_colibri_provider_env_overrides(monkeypatch):
    monkeypatch.setenv("AZARK_COLIBRI_BASE_URL", "http://127.0.0.1:9000/v1/")
    monkeypatch.setenv("AZARK_COLIBRI_MODEL", "custom-colibri")
    monkeypatch.setenv("AZARK_COLIBRI_ENABLE_THINKING", "true")

    from core.llm.providers.colibri_provider import ColibriProvider
    from core.llm.providers.contracts import InferenceRequest

    provider = ColibriProvider()
    assert provider.base_url == "http://127.0.0.1:9000/v1"
    assert provider.health_url == "http://127.0.0.1:9000/health"
    assert provider.model == "custom-colibri"
    assert provider.enable_thinking is True

    payload = provider.build_chat_payload(InferenceRequest(prompt="hello", model="azark-deep"))
    assert payload["model"] == "custom-colibri"
    assert payload["chat_template_kwargs"] == {"enable_thinking": True}


@pytest.mark.asyncio
async def test_v1_health_reports_colibri_ready(monkeypatch):
    mock_colibri = MagicMock()
    mock_colibri.provider_name = "colibri"
    mock_colibri.health = AsyncMock(
        return_value={"provider": "colibri", "status": "healthy", "model": "qwen3.8-27b-colibri"}
    )
    monkeypatch.setattr(app.state.nexus, "colibri_provider", mock_colibri)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/v1/health", headers=VIEWER_HEADERS)

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["providers"]["colibri"]["status"] == "healthy"


@pytest.mark.asyncio
async def test_v1_health_reports_colibri_degraded(monkeypatch):
    mock_colibri = MagicMock()
    mock_colibri.provider_name = "colibri"
    mock_colibri.health = AsyncMock(
        return_value={"provider": "colibri", "status": "unhealthy", "error_type": "connection"}
    )
    monkeypatch.setattr(app.state.nexus, "colibri_provider", mock_colibri)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/v1/health", headers=VIEWER_HEADERS)

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["providers"]["colibri"]["status"] == "unhealthy"


@pytest.mark.asyncio
async def test_v1_azark_deep_unhealthy_colibri_returns_503_without_generation(monkeypatch):
    mock_colibri = MagicMock()
    mock_colibri.provider_name = "colibri"
    mock_colibri.health = AsyncMock(
        return_value={
            "provider": "colibri",
            "status": "unhealthy",
            "error_type": "connection",
            "error": "connection refused",
        }
    )
    mock_colibri.generate_unified = AsyncMock()
    monkeypatch.setattr(app.state.nexus, "colibri_provider", mock_colibri)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={"model": "azark-deep", "messages": [{"role": "user", "content": "hi"}]},
        )

    assert resp.status_code == 503
    error = resp.json()["detail"]["error"]
    assert error["provider"] == "colibri"
    assert error["type"] == "connection"
    assert mock_colibri.generate_unified.await_count == 0


@pytest.mark.asyncio
async def test_v1_azark_deep_connection_error_returns_503(monkeypatch):
    mock_colibri = MagicMock()
    mock_colibri.provider_name = "colibri"
    mock_colibri.health = AsyncMock(return_value={"provider": "colibri", "status": "healthy"})
    mock_colibri.generate_unified = AsyncMock(
        return_value=InferenceResponse(
            text="",
            model="qwen3.8-27b-colibri",
            provider="colibri",
            status="error",
            error="connection refused",
            metadata={"error_type": "connection"},
        )
    )
    monkeypatch.setattr(app.state.nexus, "colibri_provider", mock_colibri)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={"model": "azark-deep", "messages": [{"role": "user", "content": "hi"}]},
        )

    assert resp.status_code == 503
    error = resp.json()["detail"]["error"]
    assert error["provider"] == "colibri"
    assert error["type"] == "connection"
    assert mock_colibri.generate_unified.await_count == 1


@pytest.mark.asyncio
async def test_v1_azark_deep_timeout_returns_502(monkeypatch):
    mock_colibri = MagicMock()
    mock_colibri.provider_name = "colibri"
    mock_colibri.health = AsyncMock(return_value={"provider": "colibri", "status": "healthy"})
    mock_colibri.generate_unified = AsyncMock(
        return_value=InferenceResponse(
            text="",
            model="qwen3.8-27b-colibri",
            provider="colibri",
            status="error",
            error="Colibri inference timed out after 300s.",
            metadata={"error_type": "timeout"},
        )
    )
    monkeypatch.setattr(app.state.nexus, "colibri_provider", mock_colibri)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=OPERATOR_HEADERS,
            json={"model": "azark-deep", "messages": [{"role": "user", "content": "hi"}]},
        )

    assert resp.status_code == 502
    error = resp.json()["detail"]["error"]
    assert error["provider"] == "colibri"
    assert error["type"] == "timeout"
    assert mock_colibri.generate_unified.await_count == 1
