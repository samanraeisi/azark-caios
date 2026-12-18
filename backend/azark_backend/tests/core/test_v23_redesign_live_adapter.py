"""Offline tests for the live-worktree redesign adapter (audit v2.3).

Uses a real disposable ``git init`` repository inside ``tmp_path`` only:
verifies real worktree/branch creation without touching ``main``, slice
discovery + SkillRouter compilation + deterministic diff hash + HITL packet,
atomic rollback, and fail-closed unavailable/missing-slice behavior.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from api.v1.redesign_router import router as redesign_router
from core.redesign.live_adapter import (
    LiveAdapterUnavailableError,
    LiveWorktreeRedesignAdapter,
)
from core.redesign.models import RedesignTaskSpec
from fastapi import FastAPI
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[4]
VIEWER_KEY = "viewer-key-for-redesign-test-01"
OPERATOR_KEY = "operator-key-for-redesign-test-01"
ADMIN_KEY = "admin-key-for-redesign-test-01"
EDGE_KEY = "edge-token-for-redesign-test-01"
ADMIN_ID = "redesign-owner"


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
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True, text=True)
    _git(repo, "config", "user.email", "test@local")
    _git(repo, "config", "user.name", "AZARK Test")
    (repo / "DESIGN.md").write_text(
        (REPO_ROOT / "DESIGN.md").read_text(encoding="utf-8"), encoding="utf-8"
    )
    frontend = repo / "frontend" / "azark_frontend"
    slice_dir = frontend / "components" / "overview"
    slice_dir.mkdir(parents=True)
    (frontend / "AGENTS.md").write_text("# Frontend Agent Guidance\n", encoding="utf-8")
    (slice_dir / "OverviewCard.tsx").write_text(
        "export interface OverviewCardProps {\n"
        "  status: string;\n"
        "  title: string;\n"
        "}\n\n"
        "export function OverviewCard(props: OverviewCardProps) {\n"
        "  return props.title + props.status;\n"
        "}\n",
        encoding="utf-8",
    )
    (slice_dir / "overview.css").write_text(".overview-card { display: block; }\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "chore: seed redesign fixture")
    return repo


def _adapter(repo: Path, tmp_path: Path) -> LiveWorktreeRedesignAdapter:
    return LiveWorktreeRedesignAdapter(repo, worktree_root=tmp_path / "worktrees")


def _task(goal: str = "Polish overview hierarchy", slice_: str = "components/overview") -> RedesignTaskSpec:
    return RedesignTaskSpec(
        domain_slice=slice_,
        proposal=goal,
        design=goal,
        tasks=[goal],
    )


def _branches(repo: Path) -> str:
    return _git(repo, "branch", "--list").stdout


def _main_status(repo: Path) -> str:
    return _git(repo, "status", "--porcelain").stdout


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


def test_live_adapter_creates_real_worktree_branch_and_hitl_packet(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    adapter = _adapter(repo, tmp_path)

    run = adapter.run(_task())

    assert str(run.status) == "RedesignRunStatus.PENDING_OWNER_APPROVAL" or run.status.value == "PENDING_OWNER_APPROVAL"
    assert run.worktree_path is not None
    worktree_path = Path(run.worktree_path)
    assert worktree_path.is_dir()
    branch = f"redesign/{run.run_id}"
    assert branch in _branches(repo)
    assert _git(repo, "branch", "--show-current").stdout.strip() == "main"
    assert _main_status(repo) == ""

    # Real discovery + skill compilation + deterministic contract hashes.
    assert run.discovery["file_count"] >= 2
    assert any(name.endswith("OverviewCard.tsx") for name in run.discovery["tsx_files"])
    assert run.discovery["design_md_present"] is True
    assert run.discovery["agents_md_present"] is True
    assert run.discovery["props_contracts"]
    assert len(run.locked_props_sha256) == 64
    assert set(run.compiled_skills) == {"discovery", "logic_isolation", "implementation", "audit"}
    assert all(0 < len(names) <= 3 for names in run.compiled_skills.values())
    assert "frontend-slice-discovery" in run.compiled_skills["discovery"]
    assert "frontend-slice-redesign" in run.compiled_skills["implementation"]

    # Blueprint artifact + deterministic diff hash inside the worktree only.
    blueprint = worktree_path / "frontend" / "azark_frontend" / "components" / "overview" / ".azark-redesign-blueprint.md"
    assert blueprint.is_file()
    assert len(run.diff_sha256) == 64

    packet = run.review_packet
    assert packet is not None
    assert packet.status == "PENDING_OWNER_APPROVAL"
    assert packet.raw_code_diff_sha256 == run.diff_sha256
    assert packet.atomic_rollback_handle == run.run_id
    event_types = [event.type for event in run.events]
    assert "STEP_STARTED" in event_types
    assert "TOOL_CALL_START" in event_types
    assert "STATE_DELTA" in event_types
    assert event_types[-1] == "STATE_DELTA"  # HITL gate delta is last persisted state change
    assert "HITL_REVIEW_READY" in event_types

    # Determinism: a fresh run over identical inputs yields identical hashes.
    second = adapter.run(_task())
    assert second.diff_sha256 == run.diff_sha256
    assert second.locked_props_sha256 == run.locked_props_sha256
    adapter.reject_and_rollback(second.run_id, owner_id="owner-1")


def test_live_adapter_rollback_and_approval_are_real_and_atomic(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    adapter = _adapter(repo, tmp_path)

    run = adapter.run(_task())
    worktree_path = Path(str(run.worktree_path))
    rolled = adapter.reject_and_rollback(run.run_id, owner_id="owner-1")
    assert rolled.status.value == "ROLLED_BACK"
    assert not worktree_path.exists()
    assert f"redesign/{run.run_id}" not in _branches(repo)
    assert _main_status(repo) == ""

    second = adapter.run(_task("Second redesign goal"))
    approved = adapter.approve(second.run_id, owner_id="owner-1", reason="reviewed")
    assert approved.status.value == "APPROVED"
    # Approval preserves the verified branch for explicit owner merge.
    assert f"redesign/{second.run_id}" in _branches(repo)
    assert Path(str(second.worktree_path)).is_dir()
    assert _main_status(repo) == ""

    aborted = adapter.abort_and_rollback(second.run_id, owner_id="owner-1")
    assert aborted.status.value == "ABORTED"
    assert not Path(str(second.worktree_path)).exists()
    assert f"redesign/{second.run_id}" not in _branches(repo)
    assert _main_status(repo) == ""


def test_live_adapter_missing_slice_and_traversal_fail_closed(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    adapter = _adapter(repo, tmp_path)

    with pytest.raises(ValueError):
        adapter.run(_task(slice_="components/missing"))
    with pytest.raises(ValueError):
        adapter.run(_task(slice_="../outside"))
    with pytest.raises(ValueError):
        adapter.run(_task(slice_="/absolute/path"))

    assert "redesign/" not in _branches(repo)
    assert _main_status(repo) == ""


def test_live_adapter_unavailable_repo_and_git_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "not-a-repo"
    empty.mkdir()
    with pytest.raises(LiveAdapterUnavailableError):
        LiveWorktreeRedesignAdapter(empty, worktree_root=tmp_path / "worktrees")

    repo = _make_repo(tmp_path / "second")
    real_which = shutil.which
    monkeypatch.setattr(
        shutil, "which", lambda name: None if name == "git" else real_which(name)
    )
    with pytest.raises(LiveAdapterUnavailableError):
        LiveWorktreeRedesignAdapter(repo, worktree_root=tmp_path / "worktrees")


def _live_client(tmp_path: Path, repo: Path) -> tuple[TestClient, Path]:
    app = FastAPI()
    app.state.frontend_redesign_orchestrator = _adapter(repo, tmp_path)
    app.include_router(redesign_router)
    return TestClient(app, raise_server_exceptions=False), repo


def test_router_default_live_adapter_full_http_lifecycle(
    tmp_path: Path, configured_auth
) -> None:
    repo = _make_repo(tmp_path)
    # No task_builder override: the router default live builder must be used.
    client, _repo = _live_client(tmp_path, repo)

    created = client.post(
        "/api/v1/redesign/runs",
        headers={"X-AZARK-API-KEY": OPERATOR_KEY},
        json={
            "target_slice": "components/overview",
            "goal": "Polish overview hierarchy",
            "dry_run": True,
        },
    )
    assert created.status_code == 201, created.text
    record = created.json()
    run_id = record["run_id"]
    assert record["status"] == "PENDING_OWNER_APPROVAL"
    assert record["hitl_review"]["worktree_branch"] == f"redesign/{run_id}"
    assert len(record["hitl_review"]["diff_hash"]) == 64
    assert record["hitl_review"]["props_contracts_preserved"] is True
    assert record["hitl_review"]["can_rollback"] is True
    assert record["hitl_review"]["raw_tool_params"]["target_slice"] == "components/overview"
    assert f"redesign/{run_id}" in _branches(repo)
    assert _main_status(repo) == ""

    events = client.get(
        f"/api/v1/redesign/runs/{run_id}/events",
        headers={"X-AZARK-API-KEY": VIEWER_KEY},
    )
    assert events.status_code == 200
    assert "STEP_STARTED" in events.text
    assert "HITL_REVIEW_READY" in events.text

    approved = client.post(
        f"/api/v1/redesign/runs/{run_id}/approve",
        headers={"X-AZARK-API-KEY": ADMIN_KEY},
        json={"confirm": True, "reason": "Owner reviewed the live worktree packet"},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "APPROVED_READY_FOR_MERGE"
    assert f"redesign/{run_id}" in _branches(repo)  # preserved, never auto-merged

    rolled = client.post(
        f"/api/v1/redesign/runs/{run_id}/rollback",
        headers={"X-AZARK-API-KEY": ADMIN_KEY},
    )
    assert rolled.status_code == 200
    assert rolled.json()["status"] == "ROLLED_BACK"
    assert f"redesign/{run_id}" not in _branches(repo)
    assert _main_status(repo) == ""
    assert not list((tmp_path / "worktrees").glob("*"))


def test_router_missing_slice_400_and_unavailable_repo_503(
    tmp_path: Path, configured_auth, monkeypatch
) -> None:
    repo = _make_repo(tmp_path)
    client, _repo = _live_client(tmp_path, repo)
    missing = client.post(
        "/api/v1/redesign/runs",
        headers={"X-AZARK-API-KEY": OPERATOR_KEY},
        json={
            "target_slice": "components/missing",
            "goal": "Improve a missing slice",
            "dry_run": True,
        },
    )
    assert missing.status_code == 400
    assert "redesign/" not in _branches(repo)

    # No injected orchestrator + non-git AZARK_REPO_ROOT -> truthful 503.
    unavailable_app = FastAPI()
    unavailable_app.include_router(redesign_router)
    monkeypatch.setenv("AZARK_REPO_ROOT", str(tmp_path / "definitely-not-a-repo"))
    unavailable = TestClient(unavailable_app, raise_server_exceptions=False)
    resp = unavailable.post(
        "/api/v1/redesign/runs",
        headers={"X-AZARK-API-KEY": OPERATOR_KEY},
        json={
            "target_slice": "components/overview",
            "goal": "Improve overview hierarchy",
            "dry_run": True,
        },
    )
    assert resp.status_code == 503
