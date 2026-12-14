from __future__ import annotations

import asyncio
import json

import pytest

from core.distillation.store import DistillationStore
from core.llm.fusion_judge import LocalFusionJudge
from core.llm.fusion_router import (
    LocalFusionRouter,
    ROLE_MODEL_MAP,
    DEFAULT_EMPLOYEE_FALLBACK,
    DEFAULT_OLLAMA_FALLBACK,
    _resolve_available_employee_tags,
    select_employee_model,
)


async def _thermal_ready():
    return True


def test_deterministic_judge_scores_each_domain_without_model_calls():
    judge = LocalFusionJudge(critique_enabled=False)
    persian = "این پاسخ فارسی برای بررسی کیفیت و ارزیابی درست خروجی است."
    valid_tool_json = '{"tool":"workspace_list","arguments":{}}'
    valid_python = "def add(left: int, right: int) -> int:\n    return left + right\n"

    async def evaluate_all():
        return (
            await judge.evaluate("persian_chat", persian),
            await judge.evaluate("tool_json", valid_tool_json),
            await judge.evaluate("code_debug", valid_python),
            await judge.evaluate("tool_json", "thinkhidden{"),
            await judge.evaluate("tool_json", "not json"),
            await judge.evaluate("persian_chat", "Mostly English with one فارسی word."),
            await judge.evaluate("code_debug", "def unfinished(:\n    pass"),
        )

    persian_result, json_result, code_result, leak_result, invalid_json, impure_persian, invalid_code = (
        asyncio.run(evaluate_all())
    )

    assert 1 <= persian_result.score <= 5 and persian_result.passed
    assert 1 <= json_result.score <= 5 and json_result.checks["valid_json"]
    assert 1 <= code_result.score <= 5 and code_result.checks["valid_python_syntax"]
    assert leak_result.score == 1 and not leak_result.passed
    assert invalid_json.score == 2 and not invalid_json.checks["valid_json"]
    assert impure_persian.score == 2 and impure_persian.fa_ratio < 0.70
    assert invalid_code.score == 2 and not invalid_code.checks["valid_python_syntax"]


@pytest.mark.asyncio
async def test_single_cascade_and_serialized_critique_routing_and_trace_harvest(tmp_path):
    calls: list[str] = []

    async def fast_provider(_prompt: str, **_kwargs: object) -> str:
        calls.append("fast")
        return '{"tool":"workspace_list","arguments":{}}'

    async def teacher_provider(_prompt: str, **_kwargs: object) -> str:
        calls.append("teacher")
        return '{"tool":"workspace_list","arguments":{"api_key":"sk-test-secret"}}'

    async def critique_provider(_prompt: str, **_kwargs: object) -> str:
        calls.append("critique")
        return json.dumps({"score": 2, "critique": "The draft needs a revision."})

    store = DistillationStore(
        sqlite_path=tmp_path / "traces.sqlite3",
        export_dir=tmp_path / "exports",
    )
    await store.connect()
    deterministic_judge = LocalFusionJudge(
        critique_enabled=False,
        thermal_guard=_thermal_ready,
    )
    single_router = LocalFusionRouter(
        fast_provider=fast_provider,
        teacher_provider=teacher_provider,
        judge=deterministic_judge,
        thermal_guard=_thermal_ready,
        fast_model="azark-4b-artemis-textonly:latest",
        available_employee_models={"azark-4b-artemis-textonly:latest"},
    )
    single = await single_router.route("Return a tool call.", domain="tool_json")
    assert single.strategy == "Single"
    assert single.model == "azark-4b-artemis-textonly:latest"
    assert calls == ["fast"]

    accepted_cascade = await single_router.route(
        "Return a valid tool call.",
        domain="tool_json",
        effort="high",
    )
    assert accepted_cascade.strategy == "Cascade"
    assert accepted_cascade.score == 4
    assert not accepted_cascade.escalated
    assert calls == ["fast", "fast"]

    async def weak_fast_provider(_prompt: str, **_kwargs: object) -> str:
        calls.append("weak_fast")
        return '{"tool":"workspace_list","arguments":{},"api_key":"weak-secret","reason":"thinkhidden{}"}'

    cascade_router = LocalFusionRouter(
        fast_provider=weak_fast_provider,
        teacher_provider=teacher_provider,
        judge=deterministic_judge,
        thermal_guard=_thermal_ready,
        distillation_store=store,
    )
    cascade = await cascade_router.route(
        "Return a tool call with api_key=prompt-secret.",
        domain="tool_json",
        effort="high",
        metadata={"source": "test"},
    )
    assert cascade.strategy == "Cascade"
    assert cascade.escalated and cascade.status == "completed"
    assert cascade.trace_id is not None
    assert calls[-2:] == ["weak_fast", "teacher"]
    traces = await store.query_traces(limit=5, accepted_only=False)
    assert len(traces) == 1
    assert traces[0].accepted
    assert "prompt-secret" not in traces[0].prompt
    assert "sk-test-secret" not in traces[0].response
    assert traces[0].metadata["fusion_escalation"]["weak_draft_score"] == 1
    assert "weak-secret" not in traces[0].metadata["fusion_escalation"]["weak_draft"]

    critique_judge = LocalFusionJudge(
        critique_provider=critique_provider,
        thermal_guard=_thermal_ready,
    )
    max_router = LocalFusionRouter(
        fast_provider=fast_provider,
        teacher_provider=teacher_provider,
        judge=critique_judge,
        thermal_guard=_thermal_ready,
        enable_teacher_revision=True,
    )
    maximum = await max_router.route("Return a tool call.", domain="tool_json", effort="max")
    assert maximum.strategy == "SerializedCritique"
    assert maximum.escalated and maximum.model == "qwen3.8-27B"
    assert calls[-3:] == ["fast", "critique", "teacher"]
    await store.disconnect()


def test_role_model_map_contains_expected_domains():
    """Tests that ROLE_MODEL_MAP maps all required domains to specialized employees."""
    assert "persian_chat" in ROLE_MODEL_MAP
    assert "tool_json" in ROLE_MODEL_MAP
    assert "code_debug" in ROLE_MODEL_MAP
    assert "security_guard" in ROLE_MODEL_MAP
    assert ROLE_MODEL_MAP["persian_chat"] == "azark-scribe:v3"
    assert ROLE_MODEL_MAP["tool_json"] == "azark-operator:v3"
    assert ROLE_MODEL_MAP["code_debug"] == "azark-engineer:v3"
    assert ROLE_MODEL_MAP["security_guard"] == "azark-engineer:v3"


def test_select_employee_model_prefers_specialized_when_available():
    """Tests that select_employee_model picks the specialized model when installed."""
    available = {"azark-scribe:v3", "azark-operator:v3", "azark-engineer:v3", "azark-core:v1", "qwen3:1.7b"}
    assert select_employee_model("persian_chat", available) == "azark-scribe:v3"
    assert select_employee_model("tool_json", available) == "azark-operator:v3"
    assert select_employee_model("code_debug", available) == "azark-engineer:v3"
    assert select_employee_model("security_guard", available) == "azark-engineer:v3"
    assert select_employee_model("unknown_domain", available) == DEFAULT_EMPLOYEE_FALLBACK


def test_select_employee_model_falls_back_to_default_employee():
    """Tests fallback to DEFAULT_EMPLOYEE_FALLBACK when specialized not installed."""
    available = {DEFAULT_EMPLOYEE_FALLBACK, DEFAULT_OLLAMA_FALLBACK}
    assert select_employee_model("persian_chat", available) == DEFAULT_EMPLOYEE_FALLBACK
    assert select_employee_model("tool_json", available) == DEFAULT_EMPLOYEE_FALLBACK


def test_select_employee_model_falls_back_to_ollama_default():
    """Tests fallback to DEFAULT_OLLAMA_FALLBACK when only base models installed."""
    available = {DEFAULT_OLLAMA_FALLBACK}
    assert select_employee_model("persian_chat", available) == DEFAULT_OLLAMA_FALLBACK
    assert select_employee_model("tool_json", available) == DEFAULT_OLLAMA_FALLBACK


def test_select_employee_model_returns_preferred_when_none_installed():
    """Tests that preferred model is returned even when none are installed (caller validates)."""
    available = set()
    assert select_employee_model("persian_chat", available) == "azark-scribe:v3"
    assert select_employee_model("tool_json", available) == "azark-operator:v3"


@pytest.mark.asyncio
async def test_resolve_available_employee_tags_with_injected_models():
    """Tests _resolve_available_employee_tags with injected available_models for deterministic tests."""
    injected = ["azark-scribe:v3", "azark-operator:v3", "qwen3:1.7b"]
    tags = await _resolve_available_employee_tags(available_models=injected)
    assert tags == set(injected)

    injected_callable = lambda: ["azark-engineer:v3", "azark-core:v1"]
    tags = await _resolve_available_employee_tags(available_models=injected_callable)
    assert tags == {"azark-engineer:v3", "azark-core:v1"}


@pytest.mark.asyncio
async def test_local_fusion_router_uses_employee_model_for_domain(tmp_path):
    """Tests that LocalFusionRouter resolves and uses the correct employee model per domain."""
    calls: list[tuple[str, str]] = []  # (model, domain)

    async def tracking_provider(_prompt: str, **kwargs: object) -> str:
        model = kwargs.get("model", "unknown")
        calls.append((model, ""))
        return '{"tool":"workspace_list","arguments":{}}'

    store = DistillationStore(
        sqlite_path=tmp_path / "traces.sqlite3",
        export_dir=tmp_path / "exports",
    )
    await store.connect()

    deterministic_judge = LocalFusionJudge(
        critique_enabled=False,
        thermal_guard=_thermal_ready,
    )

    # Inject available models for deterministic test
    available_models = {"azark-scribe:v3", "azark-operator:v3", "azark-engineer:v3", "azark-core:v1"}

    router = LocalFusionRouter(
        fast_provider=tracking_provider,
        teacher_provider=tracking_provider,
        judge=deterministic_judge,
        thermal_guard=_thermal_ready,
        distillation_store=store,
        available_employee_models=available_models,
    )

    # Test persian_chat -> azark-scribe:v3
    await router.route("Test persian", domain="persian_chat", effort="standard")
    assert calls[-1][0] == "azark-scribe:v3"

    # Test tool_json -> azark-operator:v3
    await router.route("Test tool", domain="tool_json", effort="standard")
    assert calls[-1][0] == "azark-operator:v3"

    # Test code_debug -> azark-engineer:v3
    await router.route("Test code", domain="code_debug", effort="standard")
    assert calls[-1][0] == "azark-engineer:v3"

    await store.disconnect()


@pytest.mark.asyncio
async def test_local_fusion_router_fallback_chain(tmp_path):
    """Tests that LocalFusionRouter falls back correctly when specialized models unavailable."""
    calls: list[str] = []

    async def tracking_provider(_prompt: str, **kwargs: object) -> str:
        calls.append(kwargs.get("model", "unknown"))
        return '{"tool":"workspace_list","arguments":{}}'

    store = DistillationStore(
        sqlite_path=tmp_path / "traces.sqlite3",
        export_dir=tmp_path / "exports",
    )
    await store.connect()

    deterministic_judge = LocalFusionJudge(
        critique_enabled=False,
        thermal_guard=_thermal_ready,
    )

    # Only DEFAULT_EMPLOYEE_FALLBACK available
    available_models = {DEFAULT_EMPLOYEE_FALLBACK}

    router = LocalFusionRouter(
        fast_provider=tracking_provider,
        teacher_provider=tracking_provider,
        judge=deterministic_judge,
        thermal_guard=_thermal_ready,
        distillation_store=store,
        available_employee_models=available_models,
    )

    await router.route("Test", domain="persian_chat", effort="standard")
    assert calls[-1] == DEFAULT_EMPLOYEE_FALLBACK

    await router.route("Test", domain="tool_json", effort="standard")
    assert calls[-1] == DEFAULT_EMPLOYEE_FALLBACK

    # Only DEFAULT_OLLAMA_FALLBACK available
    calls.clear()
    available_models = {DEFAULT_OLLAMA_FALLBACK}
    router = LocalFusionRouter(
        fast_provider=tracking_provider,
        teacher_provider=tracking_provider,
        judge=deterministic_judge,
        thermal_guard=_thermal_ready,
        distillation_store=store,
        available_employee_models=available_models,
    )

    await router.route("Test", domain="persian_chat", effort="standard")
    assert calls[-1] == DEFAULT_OLLAMA_FALLBACK

    await store.disconnect()


def test_domain_directives_contain_expected_content():
    """Tests that DOMAIN_DIRECTIVES contains appropriate directives for each domain."""
    from core.llm.fusion_router import DOMAIN_DIRECTIVES

    assert "tool_json" in DOMAIN_DIRECTIVES
    assert "persian_chat" in DOMAIN_DIRECTIVES
    assert "code_debug" in DOMAIN_DIRECTIVES

    # Tool JSON directive should emphasize raw JSON only, no XML/markdown
    tool_directive = DOMAIN_DIRECTIVES["tool_json"]
    assert "JSON" in tool_directive
    assert "tool" in tool_directive.lower()
    assert "arguments" in tool_directive
    assert "Benign" in tool_directive or "benign" in tool_directive.lower()

    # Persian directive should include AZARK identity grounding
    persian_directive = DOMAIN_DIRECTIVES["persian_chat"]
    assert "AZARK" in persian_directive or "آزارک" in persian_directive
    assert "شناسه" in persian_directive or "identity" in persian_directive.lower()

    # Code directive should include structured format
    code_directive = DOMAIN_DIRECTIVES["code_debug"]
    assert "Root Cause" in code_directive
    assert "Fix" in code_directive
    assert "Verification" in code_directive


def test_augment_system_prompt_adds_directive_when_empty():
    """Tests that _augment_system_prompt adds domain directive when system prompt is empty."""
    from core.llm.fusion_router import DOMAIN_DIRECTIVES, _augment_system_prompt

    # Empty system prompt should get directive
    result = _augment_system_prompt("tool_json", "")
    assert result == DOMAIN_DIRECTIVES["tool_json"]

    result = _augment_system_prompt("persian_chat", "")
    assert result == DOMAIN_DIRECTIVES["persian_chat"]

    result = _augment_system_prompt("code_debug", "")
    assert result == DOMAIN_DIRECTIVES["code_debug"]


def test_augment_system_prompt_appends_directive_to_existing():
    """Tests that _augment_system_prompt appends directive to existing system prompt."""
    from core.llm.fusion_router import DOMAIN_DIRECTIVES, _augment_system_prompt

    existing = "You are a helpful assistant."
    result = _augment_system_prompt("tool_json", existing)
    assert result.startswith(existing)
    assert DOMAIN_DIRECTIVES["tool_json"] in result


def test_augment_system_prompt_does_not_duplicate_directive():
    """Tests that _augment_system_prompt does not duplicate directive if already present."""
    from core.llm.fusion_router import DOMAIN_DIRECTIVES, _augment_system_prompt

    directive = DOMAIN_DIRECTIVES["tool_json"]
    existing = f"Custom prompt.\n\n{directive}"
    result = _augment_system_prompt("tool_json", existing)
    # Should return unchanged (no duplication)
    assert result == existing
    assert result.count(directive) == 1


@pytest.mark.asyncio
async def test_local_fusion_router_injects_persian_identity_directive(tmp_path):
    """Tests that LocalFusionRouter injects AZARK identity directive for persian_chat domain."""
    captured_system_prompts: list[str] = []

    async def tracking_provider(_prompt: str, **kwargs: object) -> str:
        system_prompt = kwargs.get("system_prompt", "")
        captured_system_prompts.append(str(system_prompt))
        return "پاسخ فارسی معتبر برای آزمون است که به اندازه کافی طولانی باشد."

    store = DistillationStore(
        sqlite_path=tmp_path / "traces.sqlite3",
        export_dir=tmp_path / "exports",
    )
    await store.connect()

    deterministic_judge = LocalFusionJudge(
        critique_enabled=False,
        thermal_guard=_thermal_ready,
    )

    available_models = {"azark-scribe:v3", "azark-operator:v3", "azark-engineer:v3", "azark-core:v1"}

    router = LocalFusionRouter(
        fast_provider=tracking_provider,
        teacher_provider=tracking_provider,
        judge=deterministic_judge,
        thermal_guard=_thermal_ready,
        distillation_store=store,
        available_employee_models=available_models,
    )

    # Route without system prompt - should inject identity directive
    await router.route("تو کی هستی؟", domain="persian_chat", effort="standard")
    assert len(captured_system_prompts) == 1
    assert "آزارک" in captured_system_prompts[0] or "AZARK" in captured_system_prompts[0]
    assert "شناسه" in captured_system_prompts[0] or "نساز" in captured_system_prompts[0]

    await store.disconnect()


@pytest.mark.asyncio
async def test_local_fusion_router_injects_tool_json_directive(tmp_path):
    """Tests that LocalFusionRouter injects strict JSON directive for tool_json domain."""
    captured_system_prompts: list[str] = []

    async def tracking_provider(_prompt: str, **kwargs: object) -> str:
        system_prompt = kwargs.get("system_prompt", "")
        captured_system_prompts.append(str(system_prompt))
        return '{"tool":"workspace_list","arguments":{}}'

    store = DistillationStore(
        sqlite_path=tmp_path / "traces.sqlite3",
        export_dir=tmp_path / "exports",
    )
    await store.connect()

    deterministic_judge = LocalFusionJudge(
        critique_enabled=False,
        thermal_guard=_thermal_ready,
    )

    available_models = {"azark-scribe:v3", "azark-operator:v3", "azark-engineer:v3", "azark-core:v1"}

    router = LocalFusionRouter(
        fast_provider=tracking_provider,
        teacher_provider=tracking_provider,
        judge=deterministic_judge,
        thermal_guard=_thermal_ready,
        distillation_store=store,
        available_employee_models=available_models,
    )

    # Route without system prompt - should inject tool JSON directive
    await router.route("List files", domain="tool_json", effort="standard")
    assert len(captured_system_prompts) == 1
    assert "JSON" in captured_system_prompts[0]
    assert "tool" in captured_system_prompts[0].lower()
    assert "arguments" in captured_system_prompts[0]
    # Should mention benign operations are permitted
    assert "Benign" in captured_system_prompts[0] or "benign" in captured_system_prompts[0].lower()

    await store.disconnect()

