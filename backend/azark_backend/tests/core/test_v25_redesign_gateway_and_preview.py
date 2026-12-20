"""Offline v2.5 tests for the redesign gateway routing, preview lifecycle, and apply.

Uses real disposable ``git init`` repositories under ``tmp_path`` only. The
local model is replaced by injectable seams (LLM function or fake gateway), and
preview processes are replaced by a fake launcher, so the suite is fully
offline and never starts Next.js or Ollama. Verifies fail-closed apply,
preview auto-stop on apply/rollback, and additive run serialization.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import subprocess
import urllib.request
from pathlib import Path
from typing import Self

import core.redesign.live_adapter as live_adapter_module
import pytest
from api.v1.redesign_router import router as redesign_router
from core.redesign.live_adapter import (
    LiveWorktreeRedesignAdapter,
    _apply_search_replace,
    _goal_aware_excerpt,
)
from core.redesign.models import RedesignTaskSpec
from core.redesign.preview_manager import PreviewManager
from fastapi import FastAPI
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[4]
SLICE_REL = "components/overview"
FILE_REL = f"{SLICE_REL}/OverviewCard.tsx"
WORKSPACE_REL = f"frontend/azark_frontend/{FILE_REL}"
EDGE_MODEL = "azark-4b-artemis-textonly:latest"

VIEWER_KEY = "viewer-key-for-v25-test-01"
OPERATOR_KEY = "operator-key-for-v25-test-01"
ADMIN_KEY = "admin-key-for-v25-test-01"
ADMIN_ID = "v25-owner"

ORIGINAL_TSX = (
    "export interface OverviewCardProps {\n"
    "  status: string;\n"
    "  title: string;\n"
    "}\n\n"
    "export function useOverviewCard(status: string) {\n"
    "  return status.trim();\n"
    "}\n\n"
    "export function OverviewCard(props: OverviewCardProps) {\n"
    "  return props.title + props.status;\n"
    "}\n"
)
ORIGINAL_CSS = ".overview-card { display: block; color: oklch(0.2 0.02 260); }\n"
SUCCESS_OLD = "return props.title + props.status;"
SUCCESS_NEW = 'return props.title + " | " + props.status;'


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "-b", "main", str(repo)],
        check=True,
        capture_output=True,
        text=True,
    )
    _git(repo, "config", "user.email", "test@local")
    _git(repo, "config", "user.name", "AZARK Test")
    (repo / "DESIGN.md").write_text(
        (REPO_ROOT / "DESIGN.md").read_text(encoding="utf-8"), encoding="utf-8"
    )
    frontend = repo / "frontend" / "azark_frontend"
    slice_dir = frontend / SLICE_REL
    slice_dir.mkdir(parents=True)
    (frontend / "AGENTS.md").write_text("# Frontend Agent Guidance\n", encoding="utf-8")
    (slice_dir / "OverviewCard.tsx").write_text(ORIGINAL_TSX, encoding="utf-8")
    (slice_dir / "overview.css").write_text(ORIGINAL_CSS, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "chore: seed v25 fixture")
    return repo


def _main_file(repo: Path) -> str:
    return _git(repo, "show", f"main:{WORKSPACE_REL}").stdout


def _task(goal: str = "Polish overview hierarchy") -> RedesignTaskSpec:
    return RedesignTaskSpec(
        domain_slice=SLICE_REL,
        proposal=goal,
        design=goal,
        tasks=[goal],
    )


def _success_llm_edit() -> dict:
    def llm_edit(_payload: dict) -> dict:
        return {
            "summary": "Separate title and status with an explicit separator.",
            "edits": [
                {
                    "path": FILE_REL,
                    "search": SUCCESS_OLD,
                    "replace": SUCCESS_NEW,
                    "rationale": "Mocked v2.5 edit.",
                }
            ],
        }

    return llm_edit


def _adapter(
    repo: Path,
    tmp_path: Path,
    *,
    llm_edit_fn=None,
    llm_gateway=None,
    ollama_base_url: str | None = None,
    preview_manager: PreviewManager | None = None,
    dry_run: bool = True,
    model_profile: str = "auto",
) -> LiveWorktreeRedesignAdapter:
    return LiveWorktreeRedesignAdapter(
        repo,
        worktree_root=tmp_path / "worktrees",
        llm_edit_fn=llm_edit_fn,
        llm_gateway=llm_gateway,
        ollama_base_url=ollama_base_url,
        preview_manager=preview_manager,
        edge_model=EDGE_MODEL,
        dry_run=dry_run,
        model_profile=model_profile,  # type: ignore[arg-type]
    )


class _FakeProcess:
    def __init__(self, pid: int = 4242) -> None:
        self.pid = pid
        self._returncode: int | None = None
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self._returncode

    def wait(self, timeout: float | None = None) -> int:
        self._returncode = 0
        return 0

    def terminate(self) -> None:
        self.terminated = True
        self._returncode = -15

    def kill(self) -> None:
        self.killed = True
        self._returncode = -9


class _FakeLauncher:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []
        self.process = _FakeProcess()

    def __call__(self, command: list[str], **kwargs: object) -> _FakeProcess:
        self.calls.append({"command": list(command), "cwd": kwargs.get("cwd")})
        return self.process


class _FakeGateway:
    def __init__(
        self, profile: str = "fast", model_name: str = "fake-gateway-model"
    ) -> None:
        self.profile = profile
        self.model_name = model_name
        self.calls: list[dict[str, object]] = []

    async def generate(
        self,
        prompt: str,
        system_prompt: str | None = None,
        options: dict | None = None,
        gpu_priority: object = None,
    ) -> str:
        self.calls.append(
            {
                "prompt": prompt,
                "options": options,
                "gpu_priority": gpu_priority,
            }
        )
        return json.dumps(
            {
                "summary": "Gateway edit.",
                "edits": [
                    {
                        "path": FILE_REL,
                        "search": SUCCESS_OLD,
                        "replace": SUCCESS_NEW,
                        "rationale": "Gateway seam.",
                    }
                ],
            }
        )


class _FlakyGateway:
    """Async gateway failing attempt 1, succeeding attempt 2, on one loop."""

    def __init__(self) -> None:
        self.profile = "fast"
        self.model_name = "fake-flaky-gateway-model"
        self.calls: list[dict[str, object]] = []
        self.loop_ids: list[int] = []

    async def generate(
        self,
        prompt: str,
        system_prompt: str | None = None,
        options: dict | None = None,
        gpu_priority: object = None,
    ) -> str:
        self.loop_ids.append(id(asyncio.get_running_loop()))
        self.calls.append({"prompt": prompt})
        # A pending task left behind on failure must not poison retry 2.
        asyncio.create_task(asyncio.sleep(0))
        if len(self.calls) == 1:
            raise RuntimeError("simulated gateway failure on attempt 1")
        return json.dumps(
            {
                "summary": "Flaky gateway recovered.",
                "edits": [
                    {
                        "path": FILE_REL,
                        "search": SUCCESS_OLD,
                        "replace": SUCCESS_NEW,
                        "rationale": "Second attempt.",
                    }
                ],
            }
        )


class _FakeOllamaResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False


class _NullGovernor:
    def sync_acquire(self, *args: object, **kwargs: object):
        return contextlib.nullcontext()


@pytest.fixture
def configured_auth(monkeypatch: pytest.MonkeyPatch):
    for name, value in {
        "AZARK_VIEWER_KEY": VIEWER_KEY,
        "AZARK_API_KEY": OPERATOR_KEY,
        "AZARK_ADMIN_KEY": ADMIN_KEY,
        "EDGE_AUTH_TOKEN": "edge-token-for-v25-test-01",
        "AZARK_VIEWER_PRINCIPAL_ID": "v25-viewer",
        "AZARK_OPERATOR_PRINCIPAL_ID": "v25-operator",
        "AZARK_ADMIN_PRINCIPAL_ID": ADMIN_ID,
    }.items():
        monkeypatch.setenv(name, value)
    return monkeypatch


def _client_with(adapter: LiveWorktreeRedesignAdapter) -> TestClient:
    app = FastAPI()
    app.state.frontend_redesign_orchestrator = adapter
    app.include_router(redesign_router)
    return TestClient(app, raise_server_exceptions=False)


def test_preview_manager_start_stop_with_fake_launcher(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    frontend = tmp_path / "preview-frontend"
    frontend.mkdir()
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    launcher = _FakeLauncher()
    manager = PreviewManager(repo, port=3100, process_launcher=launcher)
    monkeypatch.setattr(manager, "_prepare_frontend", lambda _path: frontend)

    snapshot = manager.start_preview("run-1", worktree)
    assert snapshot["active"] is True
    assert snapshot["url"] == "http://127.0.0.1:3100"
    assert snapshot["port"] == 3100
    assert snapshot["pid"] == 4242
    assert snapshot["run_id"] == "run-1"
    assert launcher.calls[0]["command"][:2] == ["npx", "next"]
    assert "dev" in launcher.calls[0]["command"]
    assert "3100" in launcher.calls[0]["command"]
    assert launcher.calls[0]["cwd"] == str(frontend)

    stopped = manager.stop_preview("run-1")
    assert stopped["active"] is False
    assert stopped["status"] == "STOPPED"
    assert launcher.process.terminated is True

    with pytest.raises(ValueError):
        PreviewManager(repo, port=3000, process_launcher=launcher)
    with pytest.raises(ValueError):
        PreviewManager(repo, port=70000, process_launcher=launcher)


def test_goal_aware_excerpt_windows_around_goal_and_respects_budget() -> None:
    lines = [f"const value{index} = {index};" for index in range(1, 201)]
    lines[150] = "export function StatusPill() { return <span>status</span>; }"
    excerpt = _goal_aware_excerpt("\n".join(lines), "StatusPill status", 1200)
    assert len(excerpt) <= 1200
    assert "StatusPill" in excerpt
    assert "const value1;" not in excerpt


def test_gateway_is_used_when_no_injected_edit_or_ollama_seam(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    gateway = _FakeGateway()
    adapter = _adapter(repo, tmp_path, llm_gateway=gateway)
    run = adapter.run(_task(), dry_run=False)
    assert run.status.value == "PENDING_OWNER_APPROVAL"
    assert run.discovery["mode"] == "live_edit"
    assert run.discovery["model_used"] == "fake-gateway-model"
    assert gateway.calls, "gateway generate() should have been called"
    assert gateway.calls[0]["gpu_priority"] is not None
    assert Path(run.worktree_path, WORKSPACE_REL).read_text(
        encoding="utf-8"
    ) == ORIGINAL_TSX.replace(SUCCESS_OLD, SUCCESS_NEW)
    assert _main_file(repo) == ORIGINAL_TSX


def test_gateway_profile_mismatch_fails_closed(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    gateway = _FakeGateway(profile="deep")
    adapter = _adapter(repo, tmp_path, llm_gateway=gateway)
    run = adapter.run(_task(), dry_run=False)
    assert run.status.value == "BLOCKED"
    assert "profile" in (run.failure_reason or "").lower()
    assert _main_file(repo) == ORIGINAL_TSX


def test_apply_approved_run_merges_stops_preview_and_records_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _make_repo(tmp_path)
    frontend = tmp_path / "preview-frontend"
    frontend.mkdir()
    launcher = _FakeLauncher()
    manager = PreviewManager(repo, port=3101, process_launcher=launcher)
    monkeypatch.setattr(manager, "_prepare_frontend", lambda _path: frontend)
    adapter = _adapter(
        repo,
        tmp_path,
        llm_edit_fn=_success_llm_edit(),
        preview_manager=manager,
    )

    run = adapter.run(_task(), dry_run=False)
    assert run.status.value == "PENDING_OWNER_APPROVAL"
    adapter.approve(run.run_id, owner_id=ADMIN_ID, reason="reviewed")
    preview_run = adapter.start_preview(run.run_id)
    assert preview_run.discovery["preview_server"]["active"] is True

    applied = adapter.apply_approved_run(
        run.run_id,
        owner_id=ADMIN_ID,
        reason="owner applied the redesign",
    )
    assert applied.status.value == "APPROVED"
    assert applied.discovery["apply_result"]["applied"] is True
    assert applied.discovery["apply_result"]["merged"] is True
    assert applied.discovery["apply_result"]["mergeCommit"]
    assert _main_file(repo) == ORIGINAL_TSX.replace(SUCCESS_OLD, SUCCESS_NEW)
    assert manager.snapshot(run.run_id)["active"] is False
    assert launcher.process.terminated is True
    assert not Path(applied.worktree_path or "").exists()
    assert _git(repo, "branch", "--list", f"redesign/{run.run_id}").stdout.strip() == ""


def test_apply_rejects_pending_run_without_touching_main(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    adapter = _adapter(repo, tmp_path, llm_edit_fn=_success_llm_edit())
    run = adapter.run(_task(), dry_run=False)
    with pytest.raises(PermissionError):
        adapter.apply_approved_run(run.run_id, owner_id=ADMIN_ID, reason="too soon")
    assert _main_file(repo) == ORIGINAL_TSX
    assert adapter.get_run(run.run_id).status.value == "PENDING_OWNER_APPROVAL"


def test_apply_fails_closed_when_diff_changed_after_approval(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    adapter = _adapter(repo, tmp_path, llm_edit_fn=_success_llm_edit())
    run = adapter.run(_task(), dry_run=False)
    adapter.approve(run.run_id, owner_id=ADMIN_ID, reason="ok")
    worktree_file = Path(run.worktree_path) / WORKSPACE_REL
    worktree_file.write_text(
        worktree_file.read_text(encoding="utf-8") + "\n// tampered\n", encoding="utf-8"
    )
    with pytest.raises(PermissionError):
        adapter.apply_approved_run(run.run_id, owner_id=ADMIN_ID, reason="tampered")
    assert _main_file(repo) == ORIGINAL_TSX
    assert adapter.get_run(run.run_id).status.value == "APPROVED"


def test_router_preview_and_apply_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    configured_auth,
) -> None:
    repo = _make_repo(tmp_path)
    frontend = tmp_path / "preview-frontend"
    frontend.mkdir()
    launcher = _FakeLauncher()
    manager = PreviewManager(repo, port=3102, process_launcher=launcher)
    monkeypatch.setattr(manager, "_prepare_frontend", lambda _path: frontend)
    adapter = _adapter(
        repo,
        tmp_path,
        llm_edit_fn=_success_llm_edit(),
        preview_manager=manager,
    )
    client = _client_with(adapter)

    started = client.post(
        "/api/v1/redesign/runs",
        headers={"X-AZARK-API-KEY": ADMIN_KEY},
        json={
            "target_slice": SLICE_REL,
            "goal": "Polish overview hierarchy",
            "dry_run": False,
        },
    )
    assert started.status_code == 201, started.text
    run_id = started.json()["run_id"]

    approved = client.post(
        f"/api/v1/redesign/runs/{run_id}/approve",
        headers={"X-AZARK-API-KEY": ADMIN_KEY},
        json={"confirm": True, "reason": "approved"},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "APPROVED_READY_FOR_MERGE"

    preview = client.post(
        f"/api/v1/redesign/runs/{run_id}/preview-start",
        headers={"X-AZARK-API-KEY": ADMIN_KEY},
        json={"confirm": True, "reason": "preview"},
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["preview_server"]["active"] is True

    rejected = client.post(
        f"/api/v1/redesign/runs/{run_id}/apply",
        headers={"X-AZARK-API-KEY": ADMIN_KEY},
        json={"confirm": False, "reason": "nope"},
    )
    assert rejected.status_code == 400

    applied = client.post(
        f"/api/v1/redesign/runs/{run_id}/apply",
        headers={"X-AZARK-API-KEY": ADMIN_KEY},
        json={"confirm": True, "reason": "ship it"},
    )
    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert body["status"] == "APPLIED"
    assert body["apply_result"]["applied"] is True
    assert body["apply_result"]["mergeCommit"]
    assert body["preview_server"]["active"] is False
    assert launcher.process.terminated is True
    assert _main_file(repo) == ORIGINAL_TSX.replace(SUCCESS_OLD, SUCCESS_NEW)


def test_router_apply_requires_confirmation_and_owner(
    tmp_path: Path,
    configured_auth,
) -> None:
    repo = _make_repo(tmp_path)
    adapter = _adapter(repo, tmp_path, llm_edit_fn=_success_llm_edit())
    client = _client_with(adapter)
    started = client.post(
        "/api/v1/redesign/runs",
        headers={"X-AZARK-API-KEY": ADMIN_KEY},
        json={
            "target_slice": SLICE_REL,
            "goal": "Polish overview hierarchy",
            "dry_run": False,
        },
    )
    assert started.status_code == 201, started.text
    run_id = started.json()["run_id"]
    missing = client.post(
        f"/api/v1/redesign/runs/{run_id}/apply",
        headers={"X-AZARK-API-KEY": ADMIN_KEY},
        json={"confirm": False, "reason": "nope"},
    )
    assert missing.status_code == 400
    unapproved = client.post(
        f"/api/v1/redesign/runs/{run_id}/apply",
        headers={"X-AZARK-API-KEY": ADMIN_KEY},
        json={"confirm": True, "reason": "not approved yet"},
    )
    assert unapproved.status_code == 403
    assert _main_file(repo) == ORIGINAL_TSX


def test_goal_aware_excerpt_prioritizes_jsx_return_over_imports() -> None:
    lines = [
        'import { Status } from "./status-pill";',
        'import { Button } from "./button-status";',
    ]
    lines.extend(f"const filler{index} = {index};" for index in range(200))
    lines.extend(
        [
            "export function OverviewCard() {",
            "  return (",
            '    <section className="overview-card">',
            '      <span className="status-pill">Status</span>',
            '      <button type="button" className="status-action">Action</button>',
            "    </section>",
            "  );",
            "}",
        ]
    )
    excerpt = _goal_aware_excerpt("\n".join(lines), "status pill button", 900)
    assert len(excerpt) <= 900
    assert "return (" in excerpt
    assert "status-pill" in excerpt
    assert "<button" in excerpt
    assert "import { Status }" not in excerpt


def test_apply_search_replace_zero_and_multiple_messages_are_distinct() -> None:
    new_content, failure = _apply_search_replace(
        ORIGINAL_TSX, "string", "text", FILE_REL
    )
    assert new_content is None
    assert failure == (
        f"Search snippet matched 3 times in {FILE_REL}. "
        "Include 2-3 surrounding lines so it matches uniquely."
    )
    new_zero, failure_zero = _apply_search_replace(
        ORIGINAL_TSX, "this snippet never exists", "x", FILE_REL
    )
    assert new_zero is None
    assert failure_zero == (
        f"Search snippet not found verbatim (0 matches) in {FILE_REL}. "
        "Copy exact lines from the provided excerpt."
    )
    assert failure != failure_zero


def test_apply_search_replace_normalized_crlf_and_trailing_whitespace() -> None:
    content = 'const a = 1;\r\n  <div className="old">   \r\nconst b = 2;\r\n'
    new_content, failure = _apply_search_replace(
        content,
        '  <div className="old">\n',
        '  <div className="new">\n',
        "example.tsx",
    )
    assert failure is None
    assert new_content == (
        'const a = 1;\r\n  <div className="new">\r\nconst b = 2;\r\n'
    )

    indented = 'function f() {\n    <div className="old">  \n}\n'
    new_indented, failure_indented = _apply_search_replace(
        indented,
        '    <div className="old">\n',
        '<div className="new">\n',
        "example.tsx",
    )
    assert failure_indented is None
    assert new_indented is not None
    assert '    <div className="new">\n' in new_indented

    multi = "  <span>hi</span>  \n  <span>hi</span>\t\n"
    new_multi, failure_multi = _apply_search_replace(
        multi,
        "  <span>hi</span>\n",
        "  <span>bye</span>\n",
        "example.tsx",
    )
    assert new_multi is None
    assert failure_multi == (
        "Search snippet matched 2 times in example.tsx. "
        "Include 2-3 surrounding lines so it matches uniquely."
    )


@pytest.mark.parametrize("requested,resolved", [("fast", "fast"), ("auto", "fast")])
def test_runtime_fast_and_auto_route_to_ollama_not_airllm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    requested: str,
    resolved: str,
) -> None:
    from core.llm import gpu_arbiter

    repo = _make_repo(tmp_path)
    factory_calls: list[str] = []

    def fake_factory(profile: str) -> _FakeGateway:
        factory_calls.append(profile)
        return _FakeGateway(profile="deep", model_name="must-not-be-used")

    monkeypatch.setattr(
        live_adapter_module, "_default_gateway_for_profile", fake_factory
    )
    monkeypatch.setattr(gpu_arbiter, "get_gpu_governor", lambda: _NullGovernor())
    captured: dict[str, object] = {}

    def fake_urlopen(request: object, timeout: float | None = None):
        captured["url"] = getattr(request, "full_url", "")
        captured["body"] = json.loads(request.data.decode("utf-8"))  # type: ignore[union-attr]
        mocked = {
            "summary": "Offline Ollama seam edit.",
            "edits": [
                {
                    "path": FILE_REL,
                    "search": SUCCESS_OLD,
                    "replace": SUCCESS_NEW,
                    "rationale": "Runtime fast/auto seam.",
                }
            ],
        }
        return _FakeOllamaResponse(
            json.dumps({"response": json.dumps(mocked)}).encode("utf-8")
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    adapter = _adapter(repo, tmp_path, model_profile=requested)
    run = adapter.run(_task(), dry_run=False)

    assert run.status.value == "PENDING_OWNER_APPROVAL"
    assert factory_calls == []
    assert run.discovery["model_used"] == EDGE_MODEL
    assert run.discovery["model_profile"] == resolved
    assert run.discovery["requested_model_profile"] == requested
    assert run.discovery["resolved_model_profile"] == resolved
    body = captured["body"]
    assert isinstance(body, dict)
    assert body["model"] == EDGE_MODEL
    assert "/api/generate" in str(captured["url"])
    assert _main_file(repo) == ORIGINAL_TSX


def test_runtime_deep_routes_to_airllm_gateway_not_ollama(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _make_repo(tmp_path)
    factory_calls: list[str] = []
    fake_gateway = _FakeGateway(profile="deep", model_name="fake-deep-model")

    def fake_factory(profile: str) -> _FakeGateway:
        factory_calls.append(profile)
        return fake_gateway

    monkeypatch.setattr(
        live_adapter_module, "_default_gateway_for_profile", fake_factory
    )
    ollama_calls: list[object] = []

    def fake_urlopen(request: object, timeout: float | None = None):
        ollama_calls.append(request)
        raise AssertionError("Ollama seam must not be used for deep profile.")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    adapter = _adapter(repo, tmp_path)
    run = adapter.run(_task(), dry_run=False, model_profile="deep")

    assert run.status.value == "PENDING_OWNER_APPROVAL"
    assert factory_calls == ["deep"]
    assert fake_gateway.calls
    assert ollama_calls == []
    assert run.discovery["model_used"] == "fake-deep-model"
    assert run.discovery["model_profile"] == "deep"
    assert run.discovery["requested_model_profile"] == "deep"
    assert Path(run.worktree_path, WORKSPACE_REL).read_text(
        encoding="utf-8"
    ) == ORIGINAL_TSX.replace(SUCCESS_OLD, SUCCESS_NEW)
    assert _main_file(repo) == ORIGINAL_TSX


def test_injected_deep_gateway_is_honored_without_default_factory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _make_repo(tmp_path)
    gateway = _FakeGateway(profile="deep", model_name="injected-deep-model")
    factory_calls: list[str] = []

    def fake_factory(profile: str) -> _FakeGateway:
        factory_calls.append(profile)
        return _FakeGateway(profile=profile, model_name="must-not-be-used")

    monkeypatch.setattr(
        live_adapter_module, "_default_gateway_for_profile", fake_factory
    )
    adapter = _adapter(repo, tmp_path, llm_gateway=gateway)
    run = adapter.run(_task(), dry_run=False, model_profile="deep")

    assert run.status.value == "PENDING_OWNER_APPROVAL"
    assert factory_calls == []
    assert gateway.calls
    assert run.discovery["model_used"] == "injected-deep-model"
    assert run.discovery["model_profile"] == "deep"


def test_async_gateway_retries_share_one_persistent_loop(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    gateway = _FlakyGateway()
    adapter = _adapter(repo, tmp_path, llm_gateway=gateway)
    run = adapter.run(_task(), dry_run=False)

    assert run.status.value == "PENDING_OWNER_APPROVAL"
    assert run.discovery["mode"] == "live_edit"
    assert run.discovery["model_used"] == "fake-flaky-gateway-model"
    assert run.discovery["iterations_used_attempts"] == 2
    assert len(gateway.calls) == 2
    assert len(gateway.loop_ids) == 2
    assert len(set(gateway.loop_ids)) == 1
    assert "Event loop is closed" not in (run.failure_reason or "")


def test_empty_edits_retry_with_feedback_then_succeeds(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    payloads: list[dict] = []

    def llm_edit(payload: dict) -> dict:
        payloads.append(dict(payload))
        if len(payloads) == 1:
            return {"summary": "No change proposed.", "edits": []}
        return {
            "summary": "Second attempt edit.",
            "edits": [
                {
                    "path": FILE_REL,
                    "search": SUCCESS_OLD,
                    "replace": SUCCESS_NEW,
                    "rationale": "Retry.",
                }
            ],
        }

    adapter = _adapter(repo, tmp_path, llm_edit_fn=llm_edit)
    run = adapter.run(_task(), dry_run=False)

    assert run.status.value == "PENDING_OWNER_APPROVAL"
    assert len(payloads) == 2
    assert "no edits" in (payloads[1].get("previous_failure_reason") or "")
    assert run.discovery["iterations_used_attempts"] == 2


def test_noop_edit_retry_with_feedback_then_succeeds(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    payloads: list[dict] = []

    def llm_edit(payload: dict) -> dict:
        payloads.append(dict(payload))
        if len(payloads) == 1:
            return {
                "summary": "No-op attempt.",
                "edits": [
                    {
                        "path": FILE_REL,
                        "search": SUCCESS_OLD,
                        "replace": SUCCESS_OLD,
                        "rationale": "No-op.",
                    }
                ],
            }
        return {
            "summary": "Real edit on retry.",
            "edits": [
                {
                    "path": FILE_REL,
                    "search": SUCCESS_OLD,
                    "replace": SUCCESS_NEW,
                    "rationale": "Retry.",
                }
            ],
        }

    adapter = _adapter(repo, tmp_path, llm_edit_fn=llm_edit)
    run = adapter.run(_task(), dry_run=False)

    assert run.status.value == "PENDING_OWNER_APPROVAL"
    assert len(payloads) == 2
    assert payloads[1].get("previous_failure_reason") == (
        "replace is identical to search; provide a real visual/className change."
    )
    assert Path(run.worktree_path, WORKSPACE_REL).read_text(
        encoding="utf-8"
    ) == ORIGINAL_TSX.replace(SUCCESS_OLD, SUCCESS_NEW)


def test_multi_match_search_blocks_with_distinct_message(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)

    def llm_edit(_payload: dict) -> dict:
        return {
            "summary": "Ambiguous snippet.",
            "edits": [
                {
                    "path": FILE_REL,
                    "search": "string",
                    "replace": "text",
                    "rationale": "Matches three times.",
                }
            ],
        }

    adapter = _adapter(repo, tmp_path, llm_edit_fn=llm_edit)
    run = adapter.run(_task(), dry_run=False)

    assert run.status.value == "BLOCKED"
    assert (run.failure_reason or "") == (
        f"Search snippet matched 3 times in {FILE_REL}. "
        "Include 2-3 surrounding lines so it matches uniquely."
    )
    assert (
        Path(run.worktree_path, WORKSPACE_REL).read_text(encoding="utf-8")
        == ORIGINAL_TSX
    )
    assert _main_file(repo) == ORIGINAL_TSX


def test_trailing_whitespace_search_applies_and_preserves_indentation(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)

    def llm_edit(_payload: dict) -> dict:
        return {
            "summary": "Trailing-space tolerant edit.",
            "edits": [
                {
                    "path": FILE_REL,
                    "search": SUCCESS_OLD + "   ",
                    "replace": SUCCESS_NEW,
                    "rationale": "Normalized match.",
                }
            ],
        }

    adapter = _adapter(repo, tmp_path, llm_edit_fn=llm_edit)
    run = adapter.run(_task(), dry_run=False)

    assert run.status.value == "PENDING_OWNER_APPROVAL"
    worktree_text = Path(run.worktree_path, WORKSPACE_REL).read_text(encoding="utf-8")
    assert worktree_text == ORIGINAL_TSX.replace(SUCCESS_OLD, SUCCESS_NEW)
    assert f"  {SUCCESS_NEW}" in worktree_text
    assert _main_file(repo) == ORIGINAL_TSX


def test_per_file_excerpt_budget_exceeds_legacy_4000(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    large_rel = f"{SLICE_REL}/LargePanel.tsx"
    large_lines = [
        "export interface LargePanelProps {",
        "  label: string;",
        "}",
        "export function LargePanel(props: LargePanelProps) {",
    ]
    large_lines.extend(
        f"  const statusValue{index} = props.label; // status pill colour"
        for index in range(110)
    )
    large_lines.extend(
        [
            "  return (",
            '    <section className="status-pill">{props.label}</section>',
            "  );",
            "}",
        ]
    )
    large_text = "\n".join(large_lines) + "\n"
    assert 4000 < len(large_text) < 9000
    large_path = repo / "frontend" / "azark_frontend" / large_rel
    large_path.write_text(large_text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "chore: seed large panel fixture")

    captured: dict[str, str] = {}

    def llm_edit(payload: dict) -> dict:
        captured.update(
            {item["path"]: item["content"] for item in payload.get("files") or []}
        )
        return {
            "summary": "Edit the small card; large file is context only.",
            "edits": [
                {
                    "path": FILE_REL,
                    "search": SUCCESS_OLD,
                    "replace": SUCCESS_NEW,
                    "rationale": "Budget probe.",
                }
            ],
        }

    adapter = _adapter(repo, tmp_path, llm_edit_fn=llm_edit)
    run = adapter.run(_task(), dry_run=False)

    assert run.status.value == "PENDING_OWNER_APPROVAL"
    assert len(captured[large_rel]) > 4000
    assert len(captured[large_rel]) <= 9000
    assert "status-pill" in captured[large_rel]
