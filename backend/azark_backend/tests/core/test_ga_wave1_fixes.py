"""Cross-platform offline regression tests for Wave 1 GA runtime & UX fixes.

Covers:
1. Ollama alias resolution (`azark-auto`, `azark-tiny`, `qwen3-1.7b`, `qwen3-0.6b`)
   always maps to an installed colon-formatted Ollama tag (never virtual aliases
   or deleted `qwen3.5:2b`).
2. `/v1/chat/completions` streaming with `azark-auto` passes a valid colon-formatted
   tag to Ollama-shaped providers, labels errors with `ollama` (not `AirLLM`),
   and injects strict Persian-only / English-only LANGUAGE LOCK directives.
3. `RoadMapOperator._finalize_with_verification` keeps grounded retrieval excerpts
   in structured `record.understanding` metadata without appending raw
   `Related project-memory documents` dumps to `record.final_response`.
4. `ResourceGovernor.evaluate_tabular_budget` is Linux zram-aware (high zram swap
   with >= 4 GiB available RAM allowed; high zram or disk swap with tight RAM
   blocked fail-closed).
5. `BrowserUseAdapter` initializes cleanly with `llm is None` when `ChatGoogle`
   is unavailable (no `TypeError: 'NoneType' object is not callable`).
6. `deploy/systemd/azark-ollama.service` carries the 4 GB VRAM profile with no
   auto-enable `[Install]` section; `azark-frontend.service` includes
   `SuccessExitStatus=143`.
7. `azark_cli.wait_for_readiness()` stops polling `/health` & `/api/v1/health`
   after both return 404 and switches to `/api/v1/overview`.
8. `azark_cli.ensure_ollama_on_demand()` prefers `azark-ollama.service` and
   skips starting any unit when port 11434 is already reachable.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1 import openai_compat_router
from core.llm.providers import ollama as ollama_mod
from core.llm.providers.contracts import InferenceRequest, InferenceResponse
from core.operator.journal import OperatorTaskJournal
from core.operator.models import (
    KnowledgeUnderstanding,
    ObservationSnapshot,
    OperatorTaskRecord,
    OperatorTaskState,
    ValidatedTaskPlan,
)
from core.operator.orchestrator import RoadMapOperator
from core.resource_manager.governor import HardwareSnapshot, ResourceGovernor
from core.security.policy_gate import (
    PendingApprovalStore,
    PolicyGate,
    TrustedExecutionRegistry,
)
from core.tools.registry import ToolRegistry
from nexus.infrastructure.adapters import browser_use_adapter

REPO_ROOT = Path(__file__).resolve().parents[4]
BACKEND_DIR = Path(__file__).resolve().parents[2]
CLI_PATH = BACKEND_DIR / "azark_cli.py"
OLLAMA_UNIT_PATH = REPO_ROOT / "deploy" / "systemd" / "azark-ollama.service"
FRONTEND_UNIT_PATH = REPO_ROOT / "deploy" / "systemd" / "azark-frontend.service"


def _load_cli():
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    spec = importlib.util.spec_from_file_location("azark_cli_ga_wave1_test", CLI_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "requested",
    ["azark-auto", "azark-tiny", "qwen3-1.7b", "qwen3-0.6b", "azark-fast"],
)
async def test_resolve_ollama_request_model_maps_virtual_aliases_to_installed_tag(
    monkeypatch: pytest.MonkeyPatch,
    requested: str,
) -> None:
    installed = ["azark-4b-artemis-textonly:latest", "qwen3:1.7b"]

    class _FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> Dict[str, Any]:
            return {"models": [{"name": m, "size": 1024} for m in installed]}

    class _FakeAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_FakeAsyncClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, _url: str) -> _FakeResponse:
            return _FakeResponse()

    monkeypatch.setattr(ollama_mod.httpx, "AsyncClient", _FakeAsyncClient)
    resolved = await ollama_mod.resolve_ollama_request_model(
        "http://127.0.0.1:11434",
        requested,
        "azark-4b-artemis-textonly:latest",
    )
    assert resolved in installed
    assert ":" in resolved
    assert resolved != "qwen3.5:2b"


def test_openai_compat_streaming_azark_auto_and_language_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: Dict[str, Any] = {}

    class _RecordingOllamaShapedProvider:
        host = "http://127.0.0.1:11434"
        model = "azark-4b-artemis-textonly:latest"

        async def stream_unified(self, request: InferenceRequest):
            captured["model"] = request.model
            captured["system_prompt"] = request.system_prompt or ""
            yield "پاسخ فارسی آماده است."

        async def generate_unified(self, request: InferenceRequest) -> InferenceResponse:
            captured["model"] = request.model
            captured["system_prompt"] = request.system_prompt or ""
            return InferenceResponse(
                text="",
                model=request.model,
                provider="ollama",
                status="error",
                error="",
            )

    class _StubNexus:
        pass

    test_api_key = "wave1-operator-key-0123456789"
    monkeypatch.setenv("AZARK_API_KEY", test_api_key)
    auth_headers = {"X-AZARK-API-KEY": test_api_key}

    app = FastAPI()
    app.state.nexus = _StubNexus()
    app.include_router(openai_compat_router.router)

    provider = _RecordingOllamaShapedProvider()
    monkeypatch.setattr(
        openai_compat_router,
        "_resolve_provider_for_model",
        lambda *_args, **_kwargs: (provider, "azark-auto", "auto", {}),
    )

    async def _noop_record(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(openai_compat_router, "_record_v1_outcome", _noop_record)

    client = TestClient(app)

    # 1) Persian streaming call with azark-auto resolves real tag & injects Persian lock.
    resp_fa = client.post(
        "/v1/chat/completions",
        headers=auth_headers,
        json={
            "model": "azark-auto",
            "stream": True,
            "messages": [{"role": "user", "content": "وضعیت سیستم رو خلاصه بگو"}],
        },
    )
    assert resp_fa.status_code == 200
    assert captured["model"] == "azark-4b-artemis-textonly:latest"
    assert "LANGUAGE LOCK (STRICT)" in captured["system_prompt"]
    assert "solely in Persian" in captured["system_prompt"]

    # 2) English streaming call injects English lock.
    resp_en = client.post(
        "/v1/chat/completions",
        headers=auth_headers,
        json={
            "model": "azark-auto",
            "stream": True,
            "messages": [{"role": "user", "content": "Summarize system status"}],
        },
    )
    assert resp_en.status_code == 200
    assert "LANGUAGE LOCK (STRICT)" in captured["system_prompt"]
    assert "solely in clear English" in captured["system_prompt"]

    # 3) Error path reports provider label "ollama", never "AirLLM".
    resp_err = client.post(
        "/v1/chat/completions",
        headers=auth_headers,
        json={
            "model": "azark-auto",
            "stream": False,
            "messages": [{"role": "user", "content": "Trigger empty error"}],
        },
    )
    assert resp_err.status_code == 502
    detail = json.loads(resp_err.text)["detail"]
    assert "ollama" in detail.lower()
    assert "airllm" not in detail.lower()


@pytest.mark.asyncio
async def test_orchestrator_keeps_grounded_citations_out_of_final_response(
    tmp_path: Path,
) -> None:
    db_file = str(tmp_path / "wave1_policy.sqlite3")
    registry = TrustedExecutionRegistry(storage_path=db_file)
    store = PendingApprovalStore(storage_path=db_file)
    journal = OperatorTaskJournal()
    operator = RoadMapOperator(
        tool_registry=ToolRegistry(),
        policy_gate=PolicyGate(registry=registry, store=store),
        journal=journal,
        enable_system_one_harness=False,
    )
    record = OperatorTaskRecord(
        task_id="task-grounding-sep",
        session_id="sess-1",
        instruction="وضعیت سیستم را خلاصه بگو",
        state=OperatorTaskState.VERIFYING,
        observation=ObservationSnapshot(
            git_status={"branch": "main", "head_commit": "abc1234", "status_lines": []}
        ),
        understanding=KnowledgeUnderstanding(
            retrieval_status="grounded",
            model_used="azark-4b-artemis-textonly:latest",
            synthesis="[qdrant_personal | docs/architecture/foo.md GET /api/v1/operator/boost/status]",
            sources=[{"source": "qdrant_personal", "path": "docs/architecture/foo.md"}],
        ),
        validated_plan=ValidatedTaskPlan(summary="خلاصه وضعیت سیستم آماده است."),
    )
    finalized = await operator._finalize_with_verification(record)
    assert finalized.state == OperatorTaskState.COMPLETED
    assert "Related project-memory documents" not in (finalized.final_response or "")
    assert "GET /api/v1/operator/boost/status" not in (finalized.final_response or "")
    assert finalized.understanding is not None
    assert finalized.understanding.sources == [
        {"source": "qdrant_personal", "path": "docs/architecture/foo.md"}
    ]


@pytest.mark.parametrize(
    ("zram_mib", "disk_swap_mib", "ram_avail_mib", "expected_allowed"),
    [
        (4329, 0, 6144, True),      # Fedora zram with 6 GiB free RAM -> allowed
        (7000, 0, 2500, False),     # High zram swap + tight RAM -> blocked
        (0, 5000, 3500, False),     # High disk swap + tight RAM -> blocked
        (0, 5000, 6144, True),      # High swap but plenty of free RAM -> allowed
    ],
)
def test_tabular_budget_zram_aware(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    zram_mib: int,
    disk_swap_mib: int,
    ram_avail_mib: int,
    expected_allowed: bool,
) -> None:
    governor = ResourceGovernor(lock_file_path=str(tmp_path / "gpu.lock"))
    monkeypatch.setattr(
        governor,
        "get_hardware_snapshot",
        lambda: HardwareSnapshot(
            vram_used_mib=100,
            vram_free_mib=3800,
            ram_available_mib=ram_avail_mib,
            swap_used_mib=zram_mib + disk_swap_mib,
            gpu_lease_locked=False,
            zram_swap_used_mib=zram_mib,
            disk_swap_used_mib=disk_swap_mib,
        ),
    )
    decision = governor.evaluate_tabular_budget()
    assert decision.allowed is expected_allowed


def test_browser_use_adapter_handles_missing_chat_google(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(browser_use_adapter, "ChatGoogle", None)
    monkeypatch.setattr(browser_use_adapter, "find_system_browser", lambda: None)

    class _StubVault:
        def get_secret(self, _key: str) -> str:
            return "configured-canary"

    monkeypatch.setattr(browser_use_adapter, "SecretVault", _StubVault)
    adapter = browser_use_adapter.BrowserUseAdapter()
    assert adapter.llm is None


def test_systemd_user_unit_templates_contracts() -> None:
    ollama_unit = OLLAMA_UNIT_PATH.read_text(encoding="utf-8")
    for expected in (
        "OLLAMA_HOST=127.0.0.1:11434",
        "OLLAMA_FLASH_ATTENTION=1",
        "OLLAMA_KV_CACHE_TYPE=q8_0",
        "OLLAMA_CONTEXT_LENGTH=8192",
        "OLLAMA_NUM_PARALLEL=1",
        "OLLAMA_MAX_LOADED_MODELS=1",
        "OLLAMA_KEEP_ALIVE=30m",
        "OLLAMA_MODELS=%h/.ollama/models",
        "SuccessExitStatus=143",
    ):
        assert expected in ollama_unit
    assert "WantedBy=" not in ollama_unit
    assert "[Install]" not in ollama_unit

    frontend_unit = FRONTEND_UNIT_PATH.read_text(encoding="utf-8")
    assert "SuccessExitStatus=143" in frontend_unit


def test_wait_for_readiness_stops_hammering_health_after_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli = _load_cli()
    monkeypatch.setenv("AZARK_CLI_ALLOW_READINESS_WAIT", "1")
    monkeypatch.setattr(cli, "_docker_container_health", lambda _name: "healthy")

    calls: List[str] = []
    frontend_checks = {"count": 0}

    def fake_probe(url: str, timeout: float = 2.0, headers=None, ok_codes=(200,)):
        calls.append(url)
        if url.endswith("/health") or url.endswith("/api/v1/health"):
            return (False, 404, "HTTP 404")
        if url.endswith("/api/v1/overview"):
            return (True, 401, "HTTP 401")
        if url.endswith(":3000/"):
            frontend_checks["count"] += 1
            return (frontend_checks["count"] >= 2, 200 if frontend_checks["count"] >= 2 else 0, "ok")
        return (True, 200, "ok")

    monkeypatch.setattr(cli, "_probe_http", fake_probe)
    payload = cli.wait_for_readiness(
        {"docker_containers": [], "frontend": True},
        timeout_s=2.0,
        poll_s=0.01,
    )
    assert payload["ready"] is True
    assert payload["backend"] is True
    assert payload["backend_endpoint"] == "/api/v1/overview"
    assert sum(1 for u in calls if u == "http://127.0.0.1:8000/health") == 1
    assert sum(1 for u in calls if u == "http://127.0.0.1:8000/api/v1/health") == 1
    assert sum(1 for u in calls if u == "http://127.0.0.1:8000/api/v1/overview") == 2


def test_ensure_ollama_on_demand_prefers_user_unit_and_skips_when_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli = _load_cli()
    commands: List[List[str]] = []

    monkeypatch.setattr(cli, "detect_systemd_user", lambda: True)
    monkeypatch.setattr(cli.shutil, "which", lambda _name: "/usr/bin/systemctl")

    def fake_safe_run(argv, timeout=10):
        commands.append(list(argv))
        return subprocess.CompletedProcess(list(argv), 0, stdout="", stderr="")

    monkeypatch.setattr(cli, "_safe_run", fake_safe_run)

    # Already reachable -> never calls systemctl.
    monkeypatch.setattr(cli, "_is_port_open", lambda _host, _port: True)
    res_open = cli.ensure_ollama_on_demand()
    assert res_open == {"reachable": True, "started": False}
    assert commands == []

    # Closed -> starts azark-ollama.service (not system ollama.service).
    monkeypatch.setattr(cli, "_is_port_open", lambda _host, _port: False)
    res_start = cli.ensure_ollama_on_demand()
    assert res_start == {"reachable": True, "started": True, "unit": "azark-ollama.service"}
    assert commands == [["systemctl", "--user", "start", "azark-ollama.service"]]
