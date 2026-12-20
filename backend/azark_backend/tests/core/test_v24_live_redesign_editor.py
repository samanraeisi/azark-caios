"""Offline v2.4 tests for the live local-model redesign editor.

Uses a real disposable ``git init`` repository inside ``tmp_path`` only. The
local model is replaced by an injectable ``llm_edit_fn`` seam returning strict
JSON edits, so the suite never starts services or calls live Ollama. Verifies:

* empty goal defaults and succeeds over HTTP with 201 (no 422),
* ``dry_run=False`` applies a real TSX edit strictly inside the isolated
  worktree and reports an accurate real unified diff / stats / changed files,
* edits escaping the slice or breaking a locked Props/hook contract fail
  closed (``BLOCKED``, ``props_contracts_preserved=False``) and never corrupt
  files or the main branch,
* unmatched search snippets retry and block cleanly without partial writes,
* atomic rollback removes the worktree and temporary branch while leaving
  ``main`` byte-for-byte clean,
* the screenshot seam is opt-in and honestly reports ``static_diff_only``
  with null image URLs when disabled/unavailable,
* ``dry_run=True`` still produces a deterministic blueprint without a model
  call.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import subprocess
import urllib.request
from pathlib import Path
from typing import Self

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.redesign_router import DEFAULT_REDESIGN_GOAL
from api.v1.redesign_router import router as redesign_router
from core.redesign.live_adapter import LiveWorktreeRedesignAdapter
from core.redesign.models import RedesignTaskSpec

REPO_ROOT = Path(__file__).resolve().parents[4]
SLICE_REL = "components/overview"
FILE_REL = f"{SLICE_REL}/OverviewCard.tsx"
WORKSPACE_REL = f"frontend/azark_frontend/{FILE_REL}"
EDGE_MODEL = "azark-4b-artemis-textonly:latest"
EXPECTED_DEFAULT_GOAL = (
    "Refine visual hierarchy, OKLCH design tokens, spacing, and WCAG 2.2 AA "
    "contrast while preserving all Props and Hook contracts."
)

VIEWER_KEY = "viewer-key-for-redesign-test-01"
OPERATOR_KEY = "operator-key-for-redesign-test-01"
ADMIN_KEY = "admin-key-for-redesign-test-01"
EDGE_KEY = "edge-token-for-redesign-test-01"
ADMIN_ID = "redesign-owner"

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
    _git(repo, "commit", "-m", "chore: seed redesign fixture")
    return repo


def _adapter(
    repo: Path,
    tmp_path: Path,
    *,
    llm_edit_fn=None,
    screenshot_capture_fn=None,
    ollama_base_url: str | None = None,
    dry_run: bool = True,
) -> LiveWorktreeRedesignAdapter:
    return LiveWorktreeRedesignAdapter(
        repo,
        worktree_root=tmp_path / "worktrees",
        llm_edit_fn=llm_edit_fn,
        screenshot_capture_fn=screenshot_capture_fn,
        ollama_base_url=ollama_base_url,
        edge_model=EDGE_MODEL,
        dry_run=dry_run,
    )


def _task(goal: str = "Polish overview hierarchy") -> RedesignTaskSpec:
    return RedesignTaskSpec(
        domain_slice=SLICE_REL,
        proposal=goal,
        design=goal,
        tasks=[goal],
    )


def _worktree_file(run) -> Path:
    return Path(str(run.worktree_path)) / "frontend" / "azark_frontend" / FILE_REL


def _success_llm_edit():
    def llm_edit(_payload: dict) -> dict:
        return {
            "summary": "Separate title and status with an explicit separator.",
            "edits": [
                {
                    "path": FILE_REL,
                    "search": SUCCESS_OLD,
                    "replace": SUCCESS_NEW,
                    "rationale": "Improve visual separation.",
                }
            ],
        }

    return llm_edit


def _escape_llm_edit(escape_path: str):
    def llm_edit(_payload: dict) -> dict:
        return {
            "summary": "Attempt to edit outside the target slice.",
            "edits": [
                {
                    "path": escape_path,
                    "search": "export function OverviewCard",
                    "replace": "export function OverviewCard",
                    "rationale": "Out of slice.",
                }
            ],
        }

    return llm_edit


def _broken_props_llm_edit():
    def llm_edit(_payload: dict) -> dict:
        return {
            "summary": "Deliberately breaks the locked Props contract.",
            "edits": [
                {
                    "path": FILE_REL,
                    "search": "  title: string;",
                    "replace": "  title: number;",
                    "rationale": "Contract break.",
                }
            ],
        }

    return llm_edit


def _broken_hook_llm_edit():
    def llm_edit(_payload: dict) -> dict:
        return {
            "summary": "Deliberately changes a locked hook signature.",
            "edits": [
                {
                    "path": FILE_REL,
                    "search": "export function useOverviewCard(status: string) {",
                    "replace": "export function useOverviewCard(status: string, prefix?: string) {",
                    "rationale": "Hook contract break.",
                }
            ],
        }

    return llm_edit


def _unmatched_llm_edit():
    def llm_edit(_payload: dict) -> dict:
        return {
            "summary": "Unmatched search snippet.",
            "edits": [
                {
                    "path": FILE_REL,
                    "search": "this snippet never exists in the fixture",
                    "replace": "x",
                    "rationale": "Unmatched.",
                }
            ],
        }

    return llm_edit


def _full_diff(worktree: Path) -> str:
    return _git(worktree, "diff", "--no-color").stdout


def _changed_files(worktree: Path) -> list[str]:
    return [
        line.strip()
        for line in _git(worktree, "diff", "--name-only").stdout.splitlines()
        if line.strip()
    ]


def _numstat(worktree: Path) -> dict[str, int]:
    files = insertions = deletions = 0
    for line in _git(worktree, "diff", "--numstat").stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        files += 1
        if parts[0].isdigit():
            insertions += int(parts[0])
        if parts[1].isdigit():
            deletions += int(parts[1])
    return {"files": files, "insertions": insertions, "deletions": deletions}


def _main_status(repo: Path) -> str:
    return _git(repo, "status", "--porcelain").stdout


def _branches(repo: Path) -> str:
    return _git(repo, "branch", "--list").stdout


def _main_file(repo: Path) -> str:
    return _git(repo, "show", f"main:frontend/azark_frontend/{FILE_REL}").stdout


@pytest.fixture
def configured_auth(monkeypatch: pytest.MonkeyPatch):
    for name, value in {
        "AZARK_VIEWER_KEY": VIEWER_KEY,
        "AZARK_API_KEY": OPERATOR_KEY,
        "AZARK_ADMIN_KEY": ADMIN_KEY,
        "EDGE_AUTH_TOKEN": EDGE_KEY,
        "AZARK_VIEWER_PRINCIPAL_ID": "redesign-viewer",
        "AZARK_OPERATOR_PRINCIPAL_ID": "redesign-operator",
        "AZARK_ADMIN_PRINCIPAL_ID": ADMIN_ID,
    }.items():
        monkeypatch.setenv(name, value)
    return monkeypatch


def _client_with(adapter: LiveWorktreeRedesignAdapter) -> TestClient:
    app = FastAPI()
    app.state.frontend_redesign_orchestrator = adapter
    app.include_router(redesign_router)
    return TestClient(app, raise_server_exceptions=False)


def _default_client(tmp_path: Path, repo: Path) -> TestClient:
    app = FastAPI()
    app.include_router(redesign_router)
    return TestClient(app, raise_server_exceptions=False)


def test_empty_goal_succeeds_with_201(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    configured_auth,
) -> None:
    repo = _make_repo(tmp_path)
    monkeypatch.setenv("AZARK_REPO_ROOT", str(repo))
    monkeypatch.setenv("AZARK_REDESIGN_WORKTREE_ROOT", str(tmp_path / "worktrees"))
    client = _default_client(tmp_path, repo)

    assert DEFAULT_REDESIGN_GOAL == EXPECTED_DEFAULT_GOAL
    for payload in (
        {"target_slice": SLICE_REL, "dry_run": True},
        {"target_slice": SLICE_REL, "goal": "   ", "dry_run": True},
    ):
        response = client.post(
            "/api/v1/redesign/runs",
            headers={"X-AZARK-API-KEY": OPERATOR_KEY},
            json=payload,
        )
        assert response.status_code == 201, response.text
        record = response.json()
        assert record["status"] == "PENDING_OWNER_APPROVAL"
        review = record["hitl_review"]
        assert review is not None
        assert review["mode"] == "dry_run"
        assert review["props_contracts_preserved"] is True
        assert review["raw_tool_params"]["goal"] == DEFAULT_REDESIGN_GOAL
        assert _main_status(repo) == ""
        assert _main_file(repo) == ORIGINAL_TSX


def test_live_edit_over_http_reports_additive_hitl_fields(
    tmp_path: Path,
    configured_auth,
) -> None:
    repo = _make_repo(tmp_path)
    adapter = _adapter(repo, tmp_path, llm_edit_fn=_success_llm_edit(), dry_run=True)
    client = _client_with(adapter)

    response = client.post(
        "/api/v1/redesign/runs",
        headers={"X-AZARK-API-KEY": ADMIN_KEY},
        json={
            "target_slice": SLICE_REL,
            "goal": "Polish overview hierarchy",
            "dry_run": False,
        },
    )
    assert response.status_code == 201, response.text
    record = response.json()
    review = record["hitl_review"]
    assert review["mode"] == "live_edit"
    assert review["model_used"] == EDGE_MODEL
    assert review["props_contracts_preserved"] is True
    assert review["changed_files"] == [WORKSPACE_REL]
    assert review["diff_preview"].startswith("diff --git")
    assert f"+++ b/{WORKSPACE_REL}" in review["diff_preview"]
    assert review["diff_stats"]["files"] == 1
    assert set(review["diff_stats"]) == {"files", "insertions", "deletions"}
    assert review["before_after_preview"]["capture_mode"] == "static_diff_only"
    assert review["before_after_preview"]["before_image_url"] is None
    assert review["before_after_preview"]["after_image_url"] is None

    run = adapter.get_run(record["run_id"])
    assert review["diff_hash"] == run.diff_sha256
    assert review["diff_preview"] == _full_diff(Path(str(run.worktree_path)))
    assert review["diff_stats"] == _numstat(Path(str(run.worktree_path)))
    assert _worktree_file(run).read_text(encoding="utf-8") == ORIGINAL_TSX.replace(
        SUCCESS_OLD, SUCCESS_NEW
    )
    assert _main_file(repo) == ORIGINAL_TSX
    assert _main_status(repo) == ""
    assert f"redesign/{run.run_id}" in _branches(repo)


def test_live_edit_adapter_diff_hash_and_stats_are_exact(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    adapter = _adapter(repo, tmp_path, llm_edit_fn=_success_llm_edit(), dry_run=True)

    run = adapter.run(_task(), dry_run=False)

    assert run.status.value == "PENDING_OWNER_APPROVAL"
    assert run.discovery["mode"] == "live_edit"
    assert run.discovery["model_used"] == EDGE_MODEL
    assert run.discovery["props_contracts_preserved"] is True
    assert run.discovery["changed_files"] == [WORKSPACE_REL]
    assert run.discovery["diff_stats"] == _numstat(Path(str(run.worktree_path)))
    assert run.discovery["diff_preview"] == _full_diff(Path(str(run.worktree_path)))
    assert (
        run.diff_sha256
        == hashlib.sha256(run.discovery["diff_preview"].encode("utf-8")).hexdigest()
    )
    assert (
        run.diff_sha256
        == hashlib.sha256(
            _full_diff(Path(str(run.worktree_path))).encode("utf-8")
        ).hexdigest()
    )
    assert _worktree_file(run).read_text(encoding="utf-8") == ORIGINAL_TSX.replace(
        SUCCESS_OLD, SUCCESS_NEW
    )
    assert _main_file(repo) == ORIGINAL_TSX
    assert _main_status(repo) == ""
    assert f"redesign/{run.run_id}" in _branches(repo)


@pytest.mark.parametrize(
    "escape_path",
    [
        "components/settings/SettingsCard.tsx",
        "components/overview/api/routes.ts",
        "../escape.tsx",
    ],
)
def test_live_edit_outside_slice_fails_closed(
    tmp_path: Path,
    escape_path: str,
) -> None:
    repo = _make_repo(tmp_path)
    adapter = _adapter(
        repo,
        tmp_path,
        llm_edit_fn=_escape_llm_edit(escape_path),
        dry_run=True,
    )

    run = adapter.run(_task(), dry_run=False)

    assert run.status.value == "BLOCKED"
    assert run.discovery["props_contracts_preserved"] is False
    reason = run.failure_reason or ""
    assert (
        "outside the target slice" in reason
        or "protected auth/BFF" in reason
        or "escapes the target slice" in reason
    )
    assert _main_file(repo) == ORIGINAL_TSX
    assert _main_status(repo) == ""
    assert _worktree_file(run).read_text(encoding="utf-8") == ORIGINAL_TSX


def test_live_edit_broken_props_fails_closed_and_reverts(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    adapter = _adapter(
        repo, tmp_path, llm_edit_fn=_broken_props_llm_edit(), dry_run=True
    )

    run = adapter.run(_task(), dry_run=False)

    assert run.status.value == "BLOCKED"
    assert run.discovery["props_contracts_preserved"] is False
    assert "Locked Props" in (run.failure_reason or "")
    assert _worktree_file(run).read_text(encoding="utf-8") == ORIGINAL_TSX
    assert _main_file(repo) == ORIGINAL_TSX
    assert _main_status(repo) == ""


def test_live_edit_broken_hook_signature_fails_closed_and_reverts(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    adapter = _adapter(
        repo, tmp_path, llm_edit_fn=_broken_hook_llm_edit(), dry_run=True
    )

    run = adapter.run(_task(), dry_run=False)

    assert run.status.value == "BLOCKED"
    assert run.discovery["props_contracts_preserved"] is False
    assert "Locked Props" in (run.failure_reason or "")
    assert _worktree_file(run).read_text(encoding="utf-8") == ORIGINAL_TSX
    assert _main_file(repo) == ORIGINAL_TSX
    assert _main_status(repo) == ""


def test_live_edit_unmatched_search_never_corrupts_and_blocks(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    adapter = _adapter(repo, tmp_path, llm_edit_fn=_unmatched_llm_edit(), dry_run=True)

    run = adapter.run(_task(), dry_run=False)

    assert run.status.value == "BLOCKED"
    assert run.discovery["props_contracts_preserved"] is False
    assert (run.failure_reason or "") == (
        f"Search snippet not found verbatim (0 matches) in {FILE_REL}. "
        "Copy exact lines from the provided excerpt."
    )
    assert _worktree_file(run).read_text(encoding="utf-8") == ORIGINAL_TSX
    assert _main_file(repo) == ORIGINAL_TSX
    assert _main_status(repo) == ""


def test_atomic_rollback_removes_worktree_and_branch_keeping_main_clean(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    adapter = _adapter(repo, tmp_path, llm_edit_fn=_success_llm_edit(), dry_run=True)

    run = adapter.run(_task(), dry_run=False)
    assert run.status.value == "PENDING_OWNER_APPROVAL"
    worktree_path = Path(str(run.worktree_path))
    assert _worktree_file(run).read_text(encoding="utf-8") == ORIGINAL_TSX.replace(
        SUCCESS_OLD, SUCCESS_NEW
    )

    rolled = adapter.reject_and_rollback(run.run_id, owner_id="owner-1")

    assert rolled.status.value == "ROLLED_BACK"
    assert not worktree_path.exists()
    assert f"redesign/{run.run_id}" not in _branches(repo)
    assert str(worktree_path) not in _git(repo, "worktree", "list").stdout
    assert _main_file(repo) == ORIGINAL_TSX
    assert _main_status(repo) == ""


def test_screenshot_seam_is_opt_in_and_reports_static_diff_only_otherwise(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _make_repo(tmp_path)
    calls: list[tuple[Path, Path]] = []

    def capture(worktree: Path, slice_dir: Path) -> dict:
        calls.append((worktree, slice_dir))
        return {
            "before_image_url": "data:image/png;base64,BEFORE",
            "after_image_url": "data:image/png;base64,AFTER",
        }

    adapter = _adapter(
        repo,
        tmp_path,
        llm_edit_fn=_success_llm_edit(),
        screenshot_capture_fn=capture,
        dry_run=True,
    )

    monkeypatch.setenv("AZARK_REDESIGN_CAPTURE_SCREENSHOTS", "1")
    enabled = adapter.run(_task(), dry_run=False)
    assert enabled.discovery["capture_mode"] == "screenshot"
    assert enabled.discovery["before_image_url"] == "data:image/png;base64,BEFORE"
    assert enabled.discovery["after_image_url"] == "data:image/png;base64,AFTER"
    assert len(calls) == 1

    monkeypatch.delenv("AZARK_REDESIGN_CAPTURE_SCREENSHOTS", raising=False)
    disabled = adapter.run(_task("Second goal"), dry_run=False)
    assert disabled.discovery["capture_mode"] == "static_diff_only"
    assert disabled.discovery["before_image_url"] is None
    assert disabled.discovery["after_image_url"] is None


def test_dry_run_still_blueprints_without_model_call(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    calls: list[dict] = []

    def llm_edit(_payload: dict) -> dict:
        calls.append(_payload)
        raise AssertionError("Dry-run must not call the local model.")

    adapter = _adapter(
        repo,
        tmp_path,
        llm_edit_fn=llm_edit,
        dry_run=True,
    )

    run = adapter.run(_task(), dry_run=True)

    assert calls == []
    assert run.discovery["mode"] == "dry_run"
    assert run.discovery["props_contracts_preserved"] is True
    assert run.discovery["changed_files"] == [
        f"frontend/azark_frontend/{SLICE_REL}/.azark-redesign-blueprint.md"
    ]
    assert run.discovery["diff_preview"].startswith("diff --git")
    assert run.discovery["capture_mode"] == "static_diff_only"
    blueprint = (
        Path(str(run.worktree_path))
        / "frontend"
        / "azark_frontend"
        / SLICE_REL
        / ".azark-redesign-blueprint.md"
    )
    assert blueprint.is_file()
    assert _main_file(repo) == ORIGINAL_TSX
    assert _main_status(repo) == ""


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


def test_default_ollama_edit_seam_is_used_offline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from core.llm import gpu_arbiter

    repo = _make_repo(tmp_path)
    captured: dict[str, object] = {}

    def fake_urlopen(
        request: object, timeout: float | None = None
    ) -> _FakeOllamaResponse:
        captured["url"] = getattr(request, "full_url", "")
        captured["body"] = json.loads(request.data.decode("utf-8"))  # type: ignore[union-attr]
        mocked = {
            "summary": "Offline mocked local-model edit.",
            "edits": [
                {
                    "path": FILE_REL,
                    "search": SUCCESS_OLD,
                    "replace": SUCCESS_NEW,
                    "rationale": "Mocked Ollama response.",
                }
            ],
        }
        return _FakeOllamaResponse(
            json.dumps({"response": json.dumps(mocked)}).encode("utf-8")
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(gpu_arbiter, "get_gpu_governor", lambda: _NullGovernor())

    adapter = _adapter(
        repo,
        tmp_path,
        ollama_base_url="http://127.0.0.1:11434",
        dry_run=True,
    )
    run = adapter.run(_task(), dry_run=False)

    assert run.status.value == "PENDING_OWNER_APPROVAL"
    assert run.discovery["mode"] == "live_edit"
    assert run.discovery["model_used"] == EDGE_MODEL
    assert run.discovery["props_contracts_preserved"] is True
    body = captured["body"]
    assert isinstance(body, dict)
    assert body["model"] == EDGE_MODEL
    assert body["format"] == "json"
    assert body["think"] is False
    assert body["stream"] is False
    assert "options" in body
    assert "/api/generate" in str(captured["url"])
    assert _main_file(repo) == ORIGINAL_TSX
    assert _main_status(repo) == ""
