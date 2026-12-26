"""Cross-platform offline regression tests for Wave 2A GA stabilization fixes.

Covers:
1. /v1 history windowing always preserving the latest user prompt plus its
   trailing tool chain, trimming oldest intermediate turns first, and
   capping oversized <tool_response> payloads head+tail with a marker.
2. Token-budgeted SkillRouter progressive disclosure into
   /v1/chat/completions (fail-open on empty catalog / no relevance).
3. AZARK Code PTY layout/resize contract + AZARK Code launcher branding
   (binary invocation unchanged) and the azark-shell-tui Dockerfile guard.
4. `azark down` tolerating unloaded optional systemd units while still
   stopping loaded core units and Docker containers.
5. 24x7 worker Postgres DSN resolution (.env / AZARK_POSTGRES_DSN /
   DATABASE_URL / POSTGRES_* parts) with atomic_json fallback.
6. Optional gemma3:4b Persian chat routing with safe fallback when absent.
7. Mission verification accepting captured workspace observation evidence
   (incl. backfill from successful read-only steps) without weakening gates.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1 import openai_compat_router, voice_router
from api.v1.openai_compat_router import (
    ChatMessage,
    _budgeted_skill_disclosure,
    _cap_tool_response_text,
    _estimate_tokens,
    _messages_to_prompt,
    _skill_disclosure_max_tokens,
)
from core.llm.fusion_router import select_employee_model
from core.llm.providers import ollama as ollama_mod
from core.llm.providers.contracts import InferenceRequest, InferenceResponse
from core.operator.durable_queue import (
    AtomicJsonMissionStore,
    PostgresMissionStore,
    create_durable_store,
    postgres_enabled_from_env,
    resolve_postgres_dsn,
)
from core.operator.journal import OperatorTaskJournal
from core.operator.models import (
    ObservationSnapshot,
    OperatorTaskRecord,
    OperatorTaskState,
    ValidatedTaskPlan,
)
from core.operator.orchestrator import RoadMapOperator
from core.security.policy_gate import (
    PendingApprovalStore,
    PolicyGate,
    TrustedExecutionRegistry,
)
from core.skills.loader import SkillRegistry
from core.tools.registry import ToolRegistry

REPO_ROOT = Path(__file__).resolve().parents[4]
BACKEND_DIR = Path(__file__).resolve().parents[2]
CLI_PATH = BACKEND_DIR / "azark_cli.py"
WORKER_SCRIPT_PATH = BACKEND_DIR / "scripts" / "run_24x7_worker.py"
FAKE_DSN = "postgresql://wave2a:secret@localhost:15432/azark_wave2a"


def _load_cli():
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    spec = importlib.util.spec_from_file_location("azark_cli_ga_wave2a_test", CLI_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load_worker_script():
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    spec = importlib.util.spec_from_file_location(
        "run_24x7_worker_ga_wave2a_test", WORKER_SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _proc(stdout: str = "", returncode: int = 0, stderr: str = ""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def _recording_runner(handler):
    calls: List[List[str]] = []

    def run(argv, timeout=10):
        argv = list(argv)
        calls.append(argv)
        return handler(argv)

    run.calls = calls  # type: ignore[attr-defined]
    return run


# -- 1. History windowing: latest user prompt + trailing tool chain ----------


def _tool_call_assistant() -> ChatMessage:
    return ChatMessage(
        role="assistant",
        content="",
        tool_calls=[
            {
                "id": "call-1",
                "type": "function",
                "function": {"name": "read", "arguments": '{"path": "auth.py"}'},
            }
        ],
    )


def test_latest_user_preserved_with_long_trailing_tool_chain() -> None:
    messages: List[ChatMessage] = [ChatMessage(role="user", content="hi")]
    for i in range(7):
        messages.append(ChatMessage(role="assistant", content=f"step UNIQUE-MID-{i}"))
        messages.append(ChatMessage(role="tool", content=f"result-{i}", name="read"))
    messages.append(
        ChatMessage(role="user", content="LATEST-USER-OBJECTIVE fix the login bug in auth.py")
    )
    for i in range(6):
        messages.append(_tool_call_assistant())
        messages.append(
            ChatMessage(role="tool", content=f"TRAILING-TOOL-{i} output", name="read")
        )

    _, prompt, _ = _messages_to_prompt(messages, profile="fast")

    # The live bug dropped this turn and kept only "hi" + the last tool reply.
    assert "LATEST-USER-OBJECTIVE fix the login bug in auth.py" in prompt
    assert "TRAILING-TOOL-5 output" in prompt
    assert prompt.count("User:") == 1


def test_oldest_intermediate_turns_trimmed_first_anchor_kept() -> None:
    messages: List[ChatMessage] = [ChatMessage(role="user", content="hi anchor objective")]
    for i in range(9):
        messages.append(ChatMessage(role="assistant", content=f"mid UNIQUE-MID-{i}"))
    messages.append(ChatMessage(role="user", content="LATEST-MODERATE objective"))
    messages.append(ChatMessage(role="tool", content="moderate tool output", name="read"))
    messages.append(ChatMessage(role="assistant", content="done"))

    _, prompt, _ = _messages_to_prompt(messages, profile="fast")

    assert "hi anchor objective" in prompt
    assert "LATEST-MODERATE objective" in prompt
    assert "UNIQUE-MID-0" not in prompt  # oldest intermediate trimmed first
    assert "UNIQUE-MID-8" in prompt


def test_tool_response_cap_preserves_head_tail_with_marker() -> None:
    text = "HEADMARKER " + ("x" * 3000) + " MIDMARKER " + ("y" * 3000) + " TAILMARKER"

    capped = _cap_tool_response_text(text, 2200)
    assert len(capped) <= 2200
    assert "HEADMARKER" in capped
    assert "TAILMARKER" in capped
    assert "MIDMARKER" not in capped
    assert "truncated" in capped

    _, prompt, _ = _messages_to_prompt(
        [ChatMessage(role="tool", content=text, name="read")],
        profile="fast",
    )
    assert "HEADMARKER" in prompt
    assert "TAILMARKER" in prompt
    assert "MIDMARKER" not in prompt
    assert "tool_response truncated" in prompt

    assert _cap_tool_response_text("short", 2200) == "short"


# -- 2. Budgeted SkillRouter progressive disclosure --------------------------


def _write_skill(
    root: Path,
    name: str,
    triggers: List[str],
    body: str,
    *,
    priority: int = 80,
) -> None:
    skill_dir = root / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    trigger_list = ", ".join(triggers)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        f"name: {name}\n"
        f"description: Playbook for {name}\n"
        "tiers: [agent]\n"
        "domains: [general]\n"
        f"triggers: [{trigger_list}]\n"
        f"priority: {priority}\n"
        "max_tokens: 250\n"
        "source: ga-wave2a-test\n"
        "---\n"
        f"{body}\n",
        encoding="utf-8",
    )


def test_skill_disclosure_matches_latest_user_within_budget(tmp_path: Path) -> None:
    _write_skill(
        tmp_path,
        "debugging_playbook",
        ["bug", "traceback"],
        "Reproduce first, isolate the root cause, then apply the smallest fix.",
    )
    registry = SkillRegistry([tmp_path])
    nexus = SimpleNamespace(skill_registry=registry)

    block = _budgeted_skill_disclosure(
        "fix the bug traceback in login", nexus=nexus
    )
    assert "debugging_playbook" in block
    assert _estimate_tokens(block) <= 400


def test_skill_disclosure_empty_catalog_and_no_match_are_fail_open(
    tmp_path: Path,
) -> None:
    assert _budgeted_skill_disclosure("fix the bug", nexus=SimpleNamespace(skill_registry=SkillRegistry([]))) == ""

    _write_skill(tmp_path, "debugging_playbook", ["bug", "traceback"], "Body.")
    registry = SkillRegistry([tmp_path])
    nexus = SimpleNamespace(skill_registry=registry)
    assert _budgeted_skill_disclosure("zzzqqq unrelated words", nexus=nexus) == ""
    assert _budgeted_skill_disclosure("", nexus=nexus) == ""
    # A nexus without skill attributes must never raise (fail-open).
    assert isinstance(_budgeted_skill_disclosure("bug", nexus=object()), str)


def test_skill_disclosure_top3_and_hard_token_cap(tmp_path: Path) -> None:
    for idx in range(5):
        _write_skill(
            tmp_path,
            f"bug_skill_{idx}",
            ["bug"],
            f"Guidance for skill {idx} about fixing bugs safely.",
            priority=90 - idx,
        )
    registry = SkillRegistry([tmp_path])
    block = _budgeted_skill_disclosure(
        "bug fix please", nexus=SimpleNamespace(skill_registry=registry)
    )
    assert block.count("### SKILL:") <= 3
    assert _estimate_tokens(block) <= 400

    long_root = tmp_path / "long"
    _write_skill(long_root, "verbose_skill", ["bug"], "word " * 3000)
    long_block = _budgeted_skill_disclosure(
        "bug",
        nexus=SimpleNamespace(skill_registry=SkillRegistry([long_root])),
    )
    assert "verbose_skill" in long_block
    assert "truncated" in long_block
    assert _estimate_tokens(long_block) <= 450


def test_skill_disclosure_budget_env_clamped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZARK_SKILL_DISCLOSURE_MAX_TOKENS", "99999")
    assert _skill_disclosure_max_tokens() == 450
    monkeypatch.setenv("AZARK_SKILL_DISCLOSURE_MAX_TOKENS", "10")
    assert _skill_disclosure_max_tokens() == 100
    monkeypatch.delenv("AZARK_SKILL_DISCLOSURE_MAX_TOKENS", raising=False)
    assert _skill_disclosure_max_tokens() == 400


def test_chat_completions_injects_skills_and_fails_open_on_empty_catalog(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _write_skill(
        tmp_path,
        "debugging_playbook",
        ["bug", "traceback"],
        "Reproduce first, isolate the root cause, then apply the smallest fix.",
    )

    captured: Dict[str, Any] = {}

    class _RecordingProvider:
        host = "http://127.0.0.1:11434"
        model = "azark-4b-artemis-textonly:latest"

        async def generate_unified(self, request: InferenceRequest) -> InferenceResponse:
            captured["system_prompt"] = request.system_prompt or ""
            captured["prompt"] = request.prompt
            return InferenceResponse(
                text="done",
                model=request.model,
                provider="ollama",
                status="ok",
            )

    async def _noop_record(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(openai_compat_router, "_record_v1_outcome", _noop_record)
    provider = _RecordingProvider()
    monkeypatch.setattr(
        openai_compat_router,
        "_resolve_provider_for_model",
        lambda *_args, **_kwargs: (provider, "azark-fast", "fast", {}),
    )

    test_api_key = "wave2a-operator-key-0123456789"
    monkeypatch.setenv("AZARK_API_KEY", test_api_key)
    auth_headers = {"X-AZARK-API-KEY": test_api_key}

    def run_case(registry: SkillRegistry) -> Any:
        app = FastAPI()
        app.state.nexus = SimpleNamespace(skill_registry=registry)
        app.include_router(openai_compat_router.router)
        client = TestClient(app)
        return client.post(
            "/v1/chat/completions",
            headers=auth_headers,
            json={
                "model": "azark-fast",
                "stream": False,
                "messages": [{"role": "user", "content": "fix the bug traceback"}],
            },
        )

    resp = run_case(SkillRegistry([tmp_path]))
    assert resp.status_code == 200, resp.text
    assert "### SKILL: debugging_playbook" in captured["system_prompt"]

    resp_empty = run_case(SkillRegistry([]))
    assert resp_empty.status_code == 200, resp_empty.text
    assert "### SKILL:" not in captured["system_prompt"]


# -- 3. PTY layout/resize + AZARK Code branding contracts --------------------


def test_shell_workbench_pty_fit_and_resize_contract() -> None:
    source = (
        REPO_ROOT / "frontend" / "azark_frontend" / "components" / "shell" / "ShellWorkbench.tsx"
    ).read_text(encoding="utf-8")

    # Bottom-clipping fix: ResizeObserver + window resize + rAF refits.
    assert "ResizeObserver" in source
    assert 'addEventListener("resize"' in source
    assert "scheduleSendResize" in source
    assert "requestAnimationFrame" in source
    # Valid resize frames forwarded to shell_manager.resize() server-side.
    assert 'type: "resize"' in source
    # min-h-0/flex-1/overflow-hidden chain + reserved bottom space; the
    # unpadded inner host is the box FitAddon measures.
    assert "min-h-0 flex-1 overflow-hidden" in source
    assert "pb-3" in source
    assert "h-full w-full min-h-0 overflow-hidden" in source
    assert "flex h-full min-h-0 flex-col" in source
    # AZARK Code branding, no upstream branding in user-facing strings.
    assert "AZARK Code Terminal" in source
    assert "AZARK Code (Standby)" in source
    assert "Start AZARK Code" in source
    assert not re.search(r"opencode", source, flags=re.IGNORECASE)


def test_launcher_and_tui_branding_contracts_binary_unchanged() -> None:
    launcher = (REPO_ROOT / "scripts" / "azark-opencode.sh").read_text(encoding="utf-8")
    assert "AZARK Code — AZARK OS local terminal" in launcher
    assert "AZARK Code (%s)" in launcher  # window title
    # Underlying CLI invocation and config wiring stay functional.
    assert "exec opencode" in launcher
    assert "OPENCODE_CONFIG=" in launcher
    assert "azark-shell-tui:v1" in launcher

    dockerfile = (
        REPO_ROOT / "infrastructure" / "opencode-shell" / "Dockerfile.tui"
    ).read_text(encoding="utf-8")
    assert "COPY azark-logo.ts /src/packages/tui/src/logo.ts" in dockerfile
    assert 'grep -q "AZARK" /src/packages/tui/src/logo.ts' in dockerfile

    logo = (
        REPO_ROOT / "infrastructure" / "opencode-shell" / "azark-logo.ts"
    ).read_text(encoding="utf-8")
    assert "AZARK Code" in logo
    assert "█▀▀█" in logo  # AZARK glyphs

    shell_router = (
        BACKEND_DIR / "api" / "v1" / "shell_router.py"
    ).read_text(encoding="utf-8")
    assert "TIOCSWINSZ" in shell_router
    assert "def resize" in shell_router


# -- 4. `azark down` tolerance for unloaded optional units -------------------


def test_pure_down_command_generation_unchanged() -> None:
    cli = _load_cli()
    assert cli.lifecycle_commands("down") == [
        cli.build_systemctl_argv("stop", cli.SYSTEMD_ALL_UNITS)
    ]
    assert "azark-ollama.service" in cli.OPTIONAL_SYSTEMD_UNITS
    assert "azark-backend.service" not in cli.OPTIONAL_SYSTEMD_UNITS


def test_down_tolerates_missing_optional_ollama_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    cli = _load_cli()

    def handler(argv: List[str]):
        if argv[:2] == ["systemctl", "--user"] and "show" in argv:
            unit = argv[3]
            if unit == "azark-ollama.service":
                return _proc("not-found\n")
            return _proc("loaded\n")
        if argv[:2] == ["systemctl", "--user"] and len(argv) > 2 and argv[2] == "stop":
            if len(argv) > 4:
                # Bulk stop fails when one unit is not loaded (live bug).
                return _proc(
                    "",
                    1,
                    "Failed to stop azark-ollama.service: Unit azark-ollama.service not loaded.",
                )
            return _proc("")
        if argv[:2] == ["docker", "stop"]:
            return _proc("")
        return _proc("")

    runner = _recording_runner(handler)
    monkeypatch.setattr(cli, "_run_process", runner)
    monkeypatch.setattr(cli, "detect_systemd_user", lambda: True)

    code = cli.lifecycle_down(include_docker=True)
    assert code == 0

    stop_calls = [
        c for c in runner.calls if c[:2] == ["systemctl", "--user"] and "stop" in c
    ]
    # Core units were still stopped individually after the bulk failure.
    assert any("azark-backend.service" in c for c in stop_calls)
    assert any("azark-worker.service" in c for c in stop_calls)
    assert any("azark-frontend.service" in c for c in stop_calls)
    # Docker stop was attempted too (previously aborted by the bulk failure).
    assert ["docker", "stop", *cli.AZARK_DOCKER_CONTAINERS] in runner.calls


def test_stop_helper_skips_not_found_units() -> None:
    cli = _load_cli()

    def handler(argv: List[str]):
        if "show" in argv:
            return _proc("not-found\n" if argv[3] == "azark-kiwix.service" else "loaded\n")
        return _proc("")

    runner = _recording_runner(handler)
    detail = cli.stop_systemd_units_tolerating_missing(
        ["azark-backend.service", "azark-kiwix.service"], runner=runner
    )
    assert detail["stopped"] == ["azark-backend.service"]
    assert detail["skipped_missing"] == ["azark-kiwix.service"]
    assert detail["failed"] == []


# -- 5. Worker Postgres DSN resolution ---------------------------------------


def test_resolve_postgres_dsn_priority_and_parts() -> None:
    assert (
        resolve_postgres_dsn(
            {"AZARK_POSTGRES_DSN": FAKE_DSN, "DATABASE_URL": "postgresql://other/db"}
        )
        == FAKE_DSN
    )
    assert resolve_postgres_dsn({"DATABASE_URL": FAKE_DSN}) == FAKE_DSN
    assert resolve_postgres_dsn({"POSTGRES_URL": FAKE_DSN}) == FAKE_DSN
    parts_dsn = resolve_postgres_dsn(
        {
            "POSTGRES_HOST": "127.0.0.1",
            "POSTGRES_PORT": "15432",
            "POSTGRES_USER": "azark",
            "POSTGRES_PASSWORD": "pw-test",
            "POSTGRES_DB": "azarkdb",
        }
    )
    assert parts_dsn == "postgresql://azark:pw-test@127.0.0.1:15432/azarkdb"
    assert resolve_postgres_dsn({}) == ""


def test_postgres_enabled_opt_in_semantics() -> None:
    assert postgres_enabled_from_env({"AZARK_DURABLE_STORE": "postgres"}) is True
    assert (
        postgres_enabled_from_env(
            {"AZARK_DURABLE_STORE": "atomic_json", "AZARK_POSTGRES_DSN": FAKE_DSN}
        )
        is False
    )
    assert postgres_enabled_from_env({"AZARK_POSTGRES_DSN": FAKE_DSN}) is True
    assert postgres_enabled_from_env({"DATABASE_URL": FAKE_DSN}) is False
    assert postgres_enabled_from_env({}) is False


def test_create_durable_store_selects_postgres_from_dsn(tmp_path: Path) -> None:
    store = create_durable_store(None, env={"AZARK_POSTGRES_DSN": FAKE_DSN})
    assert isinstance(store, PostgresMissionStore)
    assert store.dsn == FAKE_DSN

    parts_store = create_durable_store(
        None,
        env={
            "AZARK_DURABLE_STORE": "postgres",
            "POSTGRES_HOST": "127.0.0.1",
            "POSTGRES_PORT": "15432",
            "POSTGRES_USER": "azark",
            "POSTGRES_PASSWORD": "pw-test",
            "POSTGRES_DB": "azarkdb",
        },
    )
    assert isinstance(parts_store, PostgresMissionStore)
    assert "127.0.0.1:15432" in parts_store.dsn

    json_store = create_durable_store(tmp_path / "queue.json", env={})
    assert isinstance(json_store, AtomicJsonMissionStore)


def test_worker_script_loads_dotenv_and_builds_postgres_worker(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    script = _load_worker_script()
    env_file = tmp_path / "backend.env"
    env_file.write_text(
        "# wave2a fixture (no real secrets)\n"
        f"AZARK_POSTGRES_DSN={FAKE_DSN}\n"
        "AZARK_DURABLE_STORE=postgres\n",
        encoding="utf-8",
    )
    saved_env = dict(os.environ)
    try:
        for key in (
            "AZARK_POSTGRES_DSN",
            "DATABASE_URL",
            "AZARK_DATABASE_URL",
            "POSTGRES_URL",
            "AZARK_POSTGRES_URL",
            "AZARK_DURABLE_STORE",
            "POSTGRES_HOST",
            "POSTGRES_DB",
            "POSTGRES_USER",
        ):
            monkeypatch.delenv(key, raising=False)

        loaded = script._load_backend_dotenv(env_file)
        assert "AZARK_POSTGRES_DSN" in loaded
        assert os.environ["AZARK_POSTGRES_DSN"] == FAKE_DSN
        assert resolve_postgres_dsn() == FAKE_DSN

        worker = script._build_worker(
            argparse.Namespace(queue=None, poll_seconds=0.5, observer_seconds=5.0)
        )
        assert worker.store_backend == "postgres"
        assert isinstance(worker.store, PostgresMissionStore)
        assert worker.store.dsn == FAKE_DSN
    finally:
        os.environ.clear()
        os.environ.update(saved_env)


def test_worker_systemd_unit_pins_postgres_store() -> None:
    unit = (REPO_ROOT / "deploy" / "systemd" / "azark-worker.service").read_text(
        encoding="utf-8"
    )
    assert "Environment=AZARK_DURABLE_STORE=postgres" in unit
    assert "run_24x7_worker.py --enable" in unit


# -- 6. Optional gemma3:4b Persian routing -----------------------------------


def _ollama_tags(*names: str) -> List[Dict[str, Any]]:
    return [{"name": name, "size": 1000} for name in names]


def test_persian_chat_model_selection_fallback_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AZARK_PERSIAN_CHAT_MODEL", raising=False)
    artemis = "azark-4b-artemis-textonly:latest"

    assert (
        ollama_mod.select_available_persian_chat_model(
            _ollama_tags("gemma3:4b", artemis)
        )
        == "gemma3:4b"
    )
    # gemma absent -> Artemis first, then scribe.
    assert (
        ollama_mod.select_available_persian_chat_model(
            _ollama_tags(artemis, "azark-scribe:v7")
        )
        == artemis
    )
    assert (
        ollama_mod.select_available_persian_chat_model(
            _ollama_tags("azark-scribe:v7", "qwen3:1.7b")
        )
        == "azark-scribe:v7"
    )
    # Nothing detected installed -> safe Artemis default, never blind gemma.
    assert ollama_mod.select_available_persian_chat_model([]) == artemis

    monkeypatch.setenv("AZARK_PERSIAN_CHAT_MODEL", "custom-fa:4b")
    assert (
        ollama_mod.select_available_persian_chat_model(
            _ollama_tags("custom-fa:4b", artemis)
        )
        == "custom-fa:4b"
    )
    assert (
        ollama_mod.select_available_persian_chat_model(_ollama_tags(artemis))
        == artemis
    )
    assert ollama_mod.configured_persian_chat_model() == "custom-fa:4b"


def test_select_employee_model_persian_gemma_only_when_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AZARK_PERSIAN_CHAT_MODEL", raising=False)
    assert (
        select_employee_model("persian_chat", {"gemma3:4b", "azark-scribe:v7"})
        == "gemma3:4b"
    )
    assert (
        select_employee_model("persian_chat", {"azark-scribe:v7", "qwen3:1.7b"})
        == "azark-scribe:v7"
    )
    # Tool-calling domains never route to the Persian chat model.
    assert (
        select_employee_model("tool_json", {"gemma3:4b", "azark-operator:v8"})
        == "azark-operator:v8"
    )


@pytest.mark.asyncio
async def test_resolve_persian_chat_model_falls_back_when_gemma_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AZARK_PERSIAN_CHAT_MODEL", raising=False)
    installed = ["azark-4b-artemis-textonly:latest", "azark-scribe:v7"]

    class _StubResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> Dict[str, Any]:
            return {"models": [{"name": m, "size": 1024} for m in installed]}

    class _StubAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_StubAsyncClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, _url: str) -> _StubResponse:
            return _StubResponse()

    monkeypatch.setattr(ollama_mod.httpx, "AsyncClient", _StubAsyncClient)
    assert (
        await ollama_mod.resolve_available_persian_chat_model("http://127.0.0.1:11434")
        == "azark-4b-artemis-textonly:latest"
    )
    assert (
        await ollama_mod.resolve_ollama_request_model(
            "http://127.0.0.1:11434",
            "azark-fast",
            "azark-4b-artemis-textonly:latest",
            persian_chat=True,
        )
        == "azark-4b-artemis-textonly:latest"
    )


def test_looks_like_persian_text() -> None:
    assert ollama_mod.looks_like_persian_text("\u0633\u0644\u0627\u0645") is True
    assert ollama_mod.looks_like_persian_text("hello there") is False
    assert ollama_mod.looks_like_persian_text("") is False


# -- 7. Mission verification observation evidence ----------------------------


def _build_finalize_operator(tmp_path: Path) -> RoadMapOperator:
    db_file = str(tmp_path / "wave2a_policy.sqlite3")
    registry = TrustedExecutionRegistry(storage_path=db_file)
    store = PendingApprovalStore(storage_path=db_file)
    return RoadMapOperator(
        tool_registry=ToolRegistry(),
        policy_gate=PolicyGate(registry=registry, store=store),
        journal=OperatorTaskJournal(),
        enable_system_one_harness=False,
    )


@pytest.mark.asyncio
async def test_verification_passes_with_workspace_only_observation(
    tmp_path: Path,
) -> None:
    operator = _build_finalize_operator(tmp_path)
    record = OperatorTaskRecord(
        task_id="task-wave2a-ws-only",
        session_id="sess-wave2a",
        instruction="List workspace files",
        state=OperatorTaskState.VERIFYING,
        observation=ObservationSnapshot(
            git_status={},
            workspace_listing={
                "entries": [{"name": "README.md", "type": "file", "size_bytes": 12}]
            },
        ),
        step_execution_output={
            "workspace_list_files": {
                "success": True,
                "evidence": "listed",
                "data": {"entries": [{"name": "README.md", "type": "file"}]},
            }
        },
        validated_plan=ValidatedTaskPlan(summary="Workspace inspected."),
    )
    finalized = await operator._finalize_with_verification(record)
    assert finalized.state == OperatorTaskState.COMPLETED
    assert finalized.verification is not None
    assert finalized.verification.verified is True
    assert any("Workspace listing verified" in e for e in finalized.verification.evidence)


@pytest.mark.asyncio
async def test_verification_backfills_observation_from_successful_step(
    tmp_path: Path,
) -> None:
    operator = _build_finalize_operator(tmp_path)
    record = OperatorTaskRecord(
        task_id="task-wave2a-backfill",
        session_id="sess-wave2a",
        instruction="List workspace files",
        state=OperatorTaskState.VERIFYING,
        observation=None,
        step_execution_output={
            "workspace_list_files": {
                "success": True,
                "evidence": "listed",
                "data": {"entries": [{"name": "app.py", "type": "file"}]},
            }
        },
        validated_plan=ValidatedTaskPlan(summary="Workspace inspected."),
    )
    finalized = await operator._finalize_with_verification(record)
    assert finalized.state == OperatorTaskState.COMPLETED
    assert finalized.observation is not None
    assert finalized.observation.workspace_listing.get("entries") == [
        {"name": "app.py", "type": "file"}
    ]


@pytest.mark.asyncio
async def test_verification_still_fails_without_observation_or_on_failed_step(
    tmp_path: Path,
) -> None:
    operator = _build_finalize_operator(tmp_path)

    no_evidence = OperatorTaskRecord(
        task_id="task-wave2a-none",
        session_id="sess-wave2a",
        instruction="Inspect repository",
        state=OperatorTaskState.VERIFYING,
        observation=None,
        step_execution_output=None,
        validated_plan=ValidatedTaskPlan(summary="Nothing executed."),
    )
    finalized_none = await operator._finalize_with_verification(no_evidence)
    assert finalized_none.state == OperatorTaskState.FAILED
    assert finalized_none.verification is not None
    assert finalized_none.verification.verified is False

    failed_step = OperatorTaskRecord(
        task_id="task-wave2a-failed-step",
        session_id="sess-wave2a",
        instruction="List workspace files",
        state=OperatorTaskState.VERIFYING,
        observation=ObservationSnapshot(
            git_status={},
            workspace_listing={"entries": [{"name": "README.md", "type": "file"}]},
        ),
        step_execution_output={
            "workspace_list_files": {
                "success": False,
                "evidence": "",
                "data": {"entries": [{"name": "README.md", "type": "file"}]},
            }
        },
        validated_plan=ValidatedTaskPlan(summary="Workspace inspected."),
    )
    finalized_failed = await operator._finalize_with_verification(failed_step)
    assert finalized_failed.state == OperatorTaskState.FAILED
    assert finalized_failed.verification is not None
    assert finalized_failed.verification.verified is False


# -- 8. 24x7 worker async startup recovery with PostgresMissionStore --------


@pytest.mark.asyncio
async def test_run_24x7_worker_async_startup_recovers_postgres_store_without_sync_loop_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json
    import warnings
    from core.operator.mission_runner import MissionSpec
    from core.operator.mission_worker import (
        STATE_QUEUED,
        STATE_RUNNING,
        MissionWorker,
        WorkerTaskRecord,
    )

    crashed_task = WorkerTaskRecord(
        id="wq-crash-recovery-1",
        state=STATE_RUNNING,
        spec=MissionSpec(
            goal="Verify async startup recovery.",
            target_file="core/operator/example.py",
            pytest_targets=[],
        ),
    )

    class _FakeAsyncConn:
        def __init__(self) -> None:
            self.queue_payload: Dict[str, Any] = {
                "paused": False,
                "heartbeat_at": None,
                "last_observer_tick_at": None,
                "observer_cycles": 0,
                "last_observer_error": "",
            }
            self.tasks: Dict[str, Dict[str, Any]] = {
                crashed_task.id: crashed_task.model_dump(mode="json")
            }
            self.executed_sql: List[str] = []

        async def fetchrow(self, sql: str, *params: Any) -> Any:
            if "azark_mission_queue_state" in sql:
                return {"payload": json.dumps(self.queue_payload)}
            return None

        async def fetch(self, sql: str, *params: Any) -> List[Dict[str, Any]]:
            if "azark_missions" in sql:
                return [
                    {"task_id": tid, "record_payload": json.dumps(payload)}
                    for tid, payload in self.tasks.items()
                ]
            if "azark_mission_checkpoints" in sql:
                return []
            return []

        async def execute(self, sql: str, *params: Any) -> str:
            self.executed_sql.append(sql)
            if "INSERT INTO azark_mission_queue_state" in sql:
                self.queue_payload = json.loads(params[0])
            elif "INSERT INTO azark_missions" in sql:
                task_id = params[0]
                payload = json.loads(params[4])
                self.tasks[task_id] = payload
            return "OK"

    class _AcquireCtx:
        def __init__(self, conn: _FakeAsyncConn) -> None:
            self._conn = conn

        async def __aenter__(self) -> _FakeAsyncConn:
            return self._conn

        async def __aexit__(self, *_args: Any) -> None:
            return None

    class _FakePool:
        def __init__(self, conn: _FakeAsyncConn) -> None:
            self._conn = conn
            self.closed = False

        def acquire(self) -> _AcquireCtx:
            return _AcquireCtx(self._conn)

        async def close(self) -> None:
            self.closed = True

    conn = _FakeAsyncConn()
    pool = _FakePool(conn)
    store = PostgresMissionStore(dsn=FAKE_DSN, pool=pool)
    worker = MissionWorker(durable_store=store, poll_seconds=0.05, observer_interval_seconds=300.0)

    script = _load_worker_script()
    monkeypatch.setattr(script, "_build_worker", lambda _args: worker)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)
        # Sync API inside a running event loop must still fail loudly without
        # leaking an unawaited coroutine warning.
        with pytest.raises(RuntimeError, match="running event loop"):
            worker.load_state()

        exit_code = await script._run(
            argparse.Namespace(
                queue=None,
                poll_seconds=0.05,
                observer_seconds=300.0,
                enable=False,
                once=False,
                status=True,
            )
        )

    unawaited = [w for w in caught if "was never awaited" in str(w.message)]
    assert unawaited == [], f"Unexpected unawaited coroutine warnings: {unawaited}"
    assert exit_code == 0
    assert conn.tasks[crashed_task.id]["state"] == STATE_QUEUED
    assert pool.closed is False  # caller-owned pool is not closed by _run

    stdout = capsys.readouterr().out
    json_blob = stdout[stdout.index("{") :]
    payload = json.loads(json_blob)
    assert payload["store_backend"] == "postgres"
    assert payload["counts"][STATE_QUEUED] == 1
    assert payload["counts"][STATE_RUNNING] == 0

    # When pool starts as None, _run connects before recovery and disconnects on exit.
    lazy_store = PostgresMissionStore(dsn=FAKE_DSN)
    disconnected = {"called": False}

    async def _fake_connect() -> bool:
        lazy_store.pool = pool
        return True

    async def _fake_disconnect() -> None:
        disconnected["called"] = True
        lazy_store.pool = None

    monkeypatch.setattr(lazy_store, "connect", _fake_connect)
    monkeypatch.setattr(lazy_store, "disconnect", _fake_disconnect)
    lazy_worker = MissionWorker(durable_store=lazy_store, poll_seconds=0.05, observer_interval_seconds=300.0)
    monkeypatch.setattr(script, "_build_worker", lambda _args: lazy_worker)

    with warnings.catch_warnings(record=True) as caught2:
        warnings.simplefilter("always", RuntimeWarning)
        exit_code2 = await script._run(
            argparse.Namespace(
                queue=None,
                poll_seconds=0.05,
                observer_seconds=300.0,
                enable=False,
                once=False,
                status=True,
            )
        )

    assert [w for w in caught2 if "was never awaited" in str(w.message)] == []
    assert exit_code2 == 0
    assert disconnected["called"] is True

    # If Postgres cannot connect at startup, _run fails closed with exit code 1.
    dead_store = PostgresMissionStore(dsn=FAKE_DSN)

    async def _fail_connect() -> bool:
        return False

    monkeypatch.setattr(dead_store, "connect", _fail_connect)
    dead_worker = MissionWorker(durable_store=dead_store, poll_seconds=0.05, observer_interval_seconds=300.0)
    monkeypatch.setattr(script, "_build_worker", lambda _args: dead_worker)
    assert (
        await script._run(
            argparse.Namespace(
                queue=None,
                poll_seconds=0.05,
                observer_seconds=300.0,
                enable=False,
                once=False,
                status=True,
            )
        )
        == 1
    )


# -- 8. Lazy voice autostart (ensure / transcribe / speak, fail-closed) ------


def _install_voice_seams(monkeypatch: pytest.MonkeyPatch) -> Dict[str, Any]:
    """Test-only seams: snapshot probe + docker-start stub (never in prod)."""
    state: Dict[str, Any] = {"healthy": False, "starts": 0}

    monkeypatch.setenv("AZARK_VOICE_AUTOSTART", "1")
    monkeypatch.setenv("AZARK_VOICE_WAKE_POLL_SECONDS", "0.01")
    monkeypatch.setenv("AZARK_VOICE_WAKE_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("AZARK_NETWORK_ISOLATED", "0")
    monkeypatch.setenv("AZARK_NETWORK_PROFILE", "local")

    async def _snapshot(_base_url: str):
        if state["healthy"]:
            return True, [voice_router.DEFAULT_STT_MODEL, voice_router.DEFAULT_TTS_EN_MODEL], None
        return False, [], "connection refused"

    async def _start():
        state["starts"] += 1
        state["healthy"] = True
        return True, ""

    monkeypatch.setattr(voice_router, "_fetch_speaches_snapshot", _snapshot)
    monkeypatch.setattr(voice_router, "_start_speaches_container", _start)
    return state


def _voice_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    test_api_key = "wave2a-voice-key-0123456789"
    monkeypatch.setenv("AZARK_API_KEY", test_api_key)
    app = FastAPI()
    app.include_router(voice_router.router)
    return TestClient(app)


def test_voice_autostart_env_gate_parsing() -> None:
    assert voice_router._voice_autostart_enabled({}) is True  # default enabled
    assert voice_router._voice_autostart_enabled({"AZARK_VOICE_AUTOSTART": "1"}) is True
    assert voice_router._voice_autostart_enabled({"AZARK_VOICE_AUTOSTART": "true"}) is True
    assert voice_router._voice_autostart_enabled({"AZARK_VOICE_AUTOSTART": "0"}) is False
    assert voice_router._voice_autostart_enabled({"AZARK_VOICE_AUTOSTART": "false"}) is False
    assert voice_router._voice_autostart_enabled({"AZARK_VOICE_AUTOSTART": "off"}) is False


def test_voice_ensure_wakes_container_once_and_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_voice_seams(monkeypatch)
    client = _voice_client(monkeypatch)
    headers = {"X-AZARK-API-KEY": "wave2a-voice-key-0123456789"}

    resp = client.post("/api/v1/voice/ensure", headers=headers)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["voice_wake"]["started"] is True
    assert payload["voice_wake"]["healthy"] is True
    assert payload["stt_ready"] is True
    assert payload["ready"] is True
    assert payload["voice_autostart_enabled"] is True
    assert payload["on_demand_standby"] is False
    assert state["starts"] == 1

    resp2 = client.post("/api/v1/voice/ensure", headers=headers)
    assert resp2.status_code == 200, resp2.text
    assert resp2.json()["voice_wake"]["started"] is False
    assert state["starts"] == 1  # already healthy: no second docker start


def test_voice_status_truthful_standby_when_down(monkeypatch: pytest.MonkeyPatch) -> None:
    state = _install_voice_seams(monkeypatch)
    client = _voice_client(monkeypatch)
    headers = {"X-AZARK-API-KEY": "wave2a-voice-key-0123456789"}

    down = client.get("/api/v1/voice/status", headers=headers)
    assert down.status_code == 200, down.text
    down_payload = down.json()
    assert down_payload["ready"] is False
    assert down_payload["stt_ready"] is False
    assert down_payload["speaches_healthy"] is False
    assert down_payload["voice_autostart_enabled"] is True
    assert down_payload["on_demand_standby"] is True

    state["healthy"] = True
    up = client.get("/api/v1/voice/status", headers=headers)
    up_payload = up.json()
    assert up_payload["ready"] is True
    assert up_payload["stt_ready"] is True
    assert up_payload["on_demand_standby"] is False


def test_voice_ensure_fail_closed_when_disabled_isolated_or_no_docker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_voice_seams(monkeypatch)
    client = _voice_client(monkeypatch)
    headers = {"X-AZARK-API-KEY": "wave2a-voice-key-0123456789"}

    # Disabled via AZARK_VOICE_AUTOSTART=0: docker must never be invoked.
    monkeypatch.setenv("AZARK_VOICE_AUTOSTART", "0")
    resp = client.post("/api/v1/voice/ensure", headers=headers)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["voice_wake"]["attempted"] is False
    assert payload["voice_wake"]["skipped_reason"] == "autostart_disabled"
    assert payload["voice_autostart_enabled"] is False
    assert payload["on_demand_standby"] is False
    assert state["starts"] == 0

    # Network isolated: docker must never be invoked either.
    monkeypatch.setenv("AZARK_VOICE_AUTOSTART", "1")
    monkeypatch.setenv("AZARK_NETWORK_ISOLATED", "1")
    resp_iso = client.post("/api/v1/voice/ensure", headers=headers)
    assert resp_iso.json()["voice_wake"]["skipped_reason"] == "network_isolated"
    assert state["starts"] == 0
    monkeypatch.setenv("AZARK_NETWORK_ISOLATED", "0")

    # Docker binary unavailable: clean actionable skip, no start attempt.
    monkeypatch.setattr(voice_router.shutil, "which", lambda _name: None)
    resp_no_docker = client.post("/api/v1/voice/ensure", headers=headers)
    payload_nd = resp_no_docker.json()
    assert payload_nd["voice_wake"]["skipped_reason"] == "docker_unavailable"
    assert "azark_speaches" in (payload_nd["voice_wake"]["detail"] or "")
    assert state["starts"] == 0


def test_voice_ensure_wake_timeout_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    state = _install_voice_seams(monkeypatch)
    monkeypatch.setenv("AZARK_VOICE_WAKE_TIMEOUT_SECONDS", "0.3")

    async def _start_but_never_healthy():
        state["starts"] += 1
        return True, ""

    monkeypatch.setattr(voice_router, "_start_speaches_container", _start_but_never_healthy)
    client = _voice_client(monkeypatch)
    headers = {"X-AZARK-API-KEY": "wave2a-voice-key-0123456789"}

    resp = client.post("/api/v1/voice/ensure", headers=headers)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["voice_wake"]["attempted"] is True
    assert payload["voice_wake"]["started"] is True
    assert payload["voice_wake"]["healthy"] is False
    assert payload["voice_wake"]["skipped_reason"] == "wake_timeout"
    assert "did not become ready" in (payload["voice_wake"]["detail"] or "")
    assert state["starts"] == 1


@pytest.mark.asyncio
async def test_concurrent_voice_ensure_serializes_to_single_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_voice_seams(monkeypatch)
    base_url = "http://127.0.0.1:18000"

    async def _slow_start():
        state["starts"] += 1
        await asyncio.sleep(0.05)
        state["healthy"] = True
        return True, ""

    monkeypatch.setattr(voice_router, "_start_speaches_container", _slow_start)
    results = await asyncio.gather(
        voice_router._ensure_speaches_running(base_url, isolated=False),
        voice_router._ensure_speaches_running(base_url, isolated=False),
        voice_router._ensure_speaches_running(base_url, isolated=False),
    )
    assert state["starts"] == 1
    assert all(r["healthy"] is True for r in results)


class _VoiceStubResponse:
    def __init__(self, json_data: Dict[str, Any] | None = None, content: bytes = b"") -> None:
        self.status_code = 200
        self._json_data = json_data or {}
        self.content = content
        self.text = ""

    def json(self) -> Dict[str, Any]:
        return self._json_data


def _install_voice_http_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    class _StubAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_StubAsyncClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, **_kwargs: Any) -> _VoiceStubResponse:
            if url.endswith("/v1/audio/transcriptions"):
                return _VoiceStubResponse({"text": "hello voice", "language": "en"})
            return _VoiceStubResponse(content=b"RIFF-fake-wav-bytes")

    monkeypatch.setattr(voice_router.httpx, "AsyncClient", _StubAsyncClient)


def test_transcribe_lazily_wakes_speaches(monkeypatch: pytest.MonkeyPatch) -> None:
    state = _install_voice_seams(monkeypatch)
    _install_voice_http_stub(monkeypatch)
    client = _voice_client(monkeypatch)
    headers = {"X-AZARK-API-KEY": "wave2a-voice-key-0123456789"}

    resp = client.post(
        "/api/v1/voice/transcribe",
        headers=headers,
        files={"file": ("recording.webm", b"fake-audio-bytes", "audio/webm")},
        data={"language": "en"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["text"] == "hello voice"
    assert state["starts"] == 1  # woke on first transcribe


def test_speak_local_path_lazily_wakes_speaches(monkeypatch: pytest.MonkeyPatch) -> None:
    state = _install_voice_seams(monkeypatch)
    _install_voice_http_stub(monkeypatch)
    client = _voice_client(monkeypatch)
    headers = {"X-AZARK-API-KEY": "wave2a-voice-key-0123456789"}

    resp = client.post(
        "/api/v1/voice/speak",
        headers=headers,
        json={"text": "Hello there", "language": "en", "provider": "local"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.content == b"RIFF-fake-wav-bytes"
    assert resp.headers.get("x-azark-voice-provider") == "speaches"
    assert state["starts"] == 1  # woke on first local synthesize


# -- 9. `azark down` stops azark_speaches tolerantly; `up --with-voice` -------


def test_down_stops_speaches_tolerating_missing_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli = _load_cli()
    assert "azark_speaches" in cli.AZARK_DOCKER_CONTAINERS

    def handler(argv: List[str]):
        if argv[:2] == ["systemctl", "--user"] and "show" in argv:
            return _proc("loaded\n")
        if argv[:2] == ["systemctl", "--user"] and "stop" in argv:
            return _proc("")
        if argv[:2] == ["docker", "stop"]:
            if len(argv) > 3:
                return _proc("", 1, "Error response from daemon: No such container: azark_speaches")
            if argv[2] == "azark_speaches":
                return _proc("", 1, "Error response from daemon: No such container: azark_speaches")
            return _proc("")
        return _proc("")

    runner = _recording_runner(handler)
    monkeypatch.setattr(cli, "_run_process", runner)
    monkeypatch.setattr(cli, "detect_systemd_user", lambda: True)

    assert cli.lifecycle_down(include_docker=True) == 0
    assert ["docker", "stop", *cli.AZARK_DOCKER_CONTAINERS] in runner.calls
    assert ["docker", "stop", "azark_speaches"] in runner.calls
    assert ["docker", "stop", "azark_postgres"] in runner.calls


def test_with_voice_flag_parsing_and_systemd_up(monkeypatch: pytest.MonkeyPatch) -> None:
    cli = _load_cli()
    assert cli.parse_up_args(["--with-voice"])["with_voice"] is True
    assert cli.parse_up_args([])["with_voice"] is False

    def handler(argv: List[str]):
        return _proc("")

    runner = _recording_runner(handler)
    monkeypatch.setattr(cli, "_run_process", runner)
    monkeypatch.setattr(cli, "detect_systemd_user", lambda: True)

    assert cli.lifecycle_up(with_voice=True, no_wait=True) == 0
    assert ["docker", "start", "azark_speaches"] in runner.calls

    runner.calls.clear()
    assert cli.lifecycle_up(no_wait=True) == 0
    assert ["docker", "start", "azark_speaches"] not in runner.calls


# -- 10. Worker .env ${VAR} interpolation -------------------------------------


def _clear_worker_env(monkeypatch: pytest.MonkeyPatch, keys: List[str]) -> None:
    for key in keys:
        monkeypatch.delenv(key, raising=False)


def test_worker_dotenv_interpolates_postgres_url_password(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    script = _load_worker_script()
    env_file = tmp_path / "worker.env"
    env_file.write_text(
        "POSTGRES_PASSWORD=s3cret-test\n"
        "POSTGRES_URL=postgresql://azark:${POSTGRES_PASSWORD}@127.0.0.1:15432/azarkdb\n"
        'QUOTED_URL="postgresql://azark:${POSTGRES_PASSWORD}@127.0.0.1:15432/azarkdb"\n'
        "SINGLE_URL='postgresql://azark:${POSTGRES_PASSWORD}@127.0.0.1:15432/azarkdb'\n",
        encoding="utf-8",
    )
    keys = ["POSTGRES_PASSWORD", "POSTGRES_URL", "QUOTED_URL", "SINGLE_URL"]
    saved_env = dict(os.environ)
    try:
        _clear_worker_env(monkeypatch, keys)
        loaded = script._load_backend_dotenv(env_file)
        assert "POSTGRES_URL" in loaded
        assert os.environ["POSTGRES_URL"] == (
            "postgresql://azark:s3cret-test@127.0.0.1:15432/azarkdb"
        )
        assert "${POSTGRES_PASSWORD}" not in os.environ["POSTGRES_URL"]
        assert os.environ["QUOTED_URL"] == os.environ["POSTGRES_URL"]
        # Single-quoted values stay literal (dotenv semantics).
        assert os.environ["SINGLE_URL"] == (
            "postgresql://azark:${POSTGRES_PASSWORD}@127.0.0.1:15432/azarkdb"
        )
        assert resolve_postgres_dsn(
            {"POSTGRES_URL": os.environ["POSTGRES_URL"]}
        ).endswith("/azarkdb")
    finally:
        os.environ.clear()
        os.environ.update(saved_env)


def test_worker_dotenv_interpolation_env_wins_forward_ref_and_cycle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    script = _load_worker_script()
    env_file = tmp_path / "worker2.env"
    env_file.write_text(
        "FROM_ENV=${EXT_WAVE2A_VAR}\n"
        "BARE_REF=$EXT_WAVE2A_VAR-suffix\n"
        "FORWARD=${LATER_WAVE2A_VAR}\n"
        "LATER_WAVE2A_VAR=late-value\n"
        "WITH_DEFAULT=${MISSING_WAVE2A_VAR:-fallback-value}\n"
        "CYCLE_A=${CYCLE_B}\n"
        "CYCLE_B=${CYCLE_A}\n"
        "export EXPORTED_WAVE2A=exported-value\n",
        encoding="utf-8",
    )
    keys = [
        "EXT_WAVE2A_VAR", "FROM_ENV", "BARE_REF", "FORWARD", "LATER_WAVE2A_VAR",
        "WITH_DEFAULT", "CYCLE_A", "CYCLE_B", "EXPORTED_WAVE2A",
    ]
    saved_env = dict(os.environ)
    try:
        _clear_worker_env(monkeypatch, keys)
        monkeypatch.setenv("EXT_WAVE2A_VAR", "from-process-env")
        loaded = script._load_backend_dotenv(env_file)
        assert set(loaded) >= {"FROM_ENV", "FORWARD", "WITH_DEFAULT"}
        assert os.environ["FROM_ENV"] == "from-process-env"
        assert os.environ["BARE_REF"] == "from-process-env-suffix"
        assert os.environ["FORWARD"] == "late-value"
        assert os.environ["WITH_DEFAULT"] == "fallback-value"
        assert os.environ["EXPORTED_WAVE2A"] == "exported-value"
        # Cycles terminate deterministically instead of recursing forever.
        assert os.environ["CYCLE_A"] == ""
        assert os.environ["CYCLE_B"] == ""
    finally:
        os.environ.clear()
        os.environ.update(saved_env)


# -- 11. Frontend voice standby/wake contracts --------------------------------


def test_frontend_voice_standby_and_wake_contract() -> None:
    frontend = REPO_ROOT / "frontend" / "azark_frontend"
    brain = (frontend / "components" / "chat" / "AzarkBrainStage.tsx").read_text(
        encoding="utf-8"
    )
    copy_module = (frontend / "lib" / "ui" / "chatCopy.ts").read_text(encoding="utf-8")
    voice_api = (frontend / "services" / "voiceApi.ts").read_text(encoding="utf-8")
    bff_route = (frontend / "app" / "api" / "voice" / "ensure" / "route.ts").read_text(
        encoding="utf-8"
    )

    # Honest copy lives in the dedicated copy module, not the component.
    assert "Voice Standby (Auto-wake)" in copy_module
    assert "Waking voice engine..." in copy_module
    assert "Voice Ready" in copy_module
    assert "getVoiceStatusCopy" in copy_module

    # Brain stage: standby vs ready from stt_ready, wake on Speak/record.
    assert "getVoiceStatusCopy" in brain
    assert "ensureVoiceEngine" in brain
    assert "voice_autostart_enabled" in brain
    assert "stt_ready" in brain
    assert "isWakingVoice" in brain
    assert "Speak (Space)" in brain
    assert "voiceCopy.standbyAutoWake" in brain
    assert "voiceCopy.waking" in brain

    # Service + BFF wiring to the serialized backend ensure endpoint.
    assert "/api/voice/ensure" in voice_api
    assert "voice_autostart_enabled" in voice_api
    assert "/api/v1/voice/ensure" in bff_route
