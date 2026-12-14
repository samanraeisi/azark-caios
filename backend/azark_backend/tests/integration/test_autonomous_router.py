"""Integration tests for AUTONOMOUS_SANDBOX Control Plane REST + WebSocket API."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.autonomous_router import READ_AUTH, WRITE_AUTH, router as autonomous_router
from core.operator.autonomous_manager import (
    AutonomousRunManager,
    GpuThermalSnapshot,
    get_autonomous_manager,
)


def _init_temp_git_repo(tmp_path: Path) -> Path:
    def _git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True)

    _git("init", "-b", "main")
    _git("config", "user.email", "azark@local")
    _git("config", "user.name", "AZARK Sandbox")
    (tmp_path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git("add", "app.py")
    _git("commit", "-m", "initial commit")
    return tmp_path


def _build_test_client(manager: AutonomousRunManager) -> TestClient:
    app = FastAPI()
    app.include_router(autonomous_router)
    app.dependency_overrides[READ_AUTH] = lambda: object()
    app.dependency_overrides[WRITE_AUTH] = lambda: object()
    app.dependency_overrides[get_autonomous_manager] = lambda: manager
    return TestClient(app)


def test_autonomous_router_rejects_main_branch_and_runs_isolated_lifecycle(tmp_path: Path):
    repo = _init_temp_git_repo(tmp_path)
    nominal_gpu = lambda _w, _p: GpuThermalSnapshot(
        temp_c=61.0, vram_used_mb=1400, vram_total_mb=4096, utilization_pct=35, thermal_state="NOMINAL"
    )
    manager = AutonomousRunManager(repo_root=repo, gpu_reader=nominal_gpu)
    client = _build_test_client(manager)

    # 1) Fail-closed rejection of main branch
    bad = client.post(
        "/api/v1/autonomous/runs",
        json={
            "prompt": "Attempt unsafe run on main",
            "duration_minutes": 10,
            "isolation": {"branch_name": "main", "use_git_worktree": True},
        },
    )
    assert bad.status_code == 400

    # 2) Launch isolated run on azark/nightly-* worktree
    start = client.post(
        "/api/v1/autonomous/runs",
        json={
            "prompt": "Audit autonomous sandbox control plane",
            "duration_minutes": 15,
            "max_cycles": 3,
            "cycle_interval_sec": 0.05,
            "isolation": {"branch_name": "azark/nightly-test-lifecycle", "use_git_worktree": True},
        },
    )
    assert start.status_code == 201
    run = start.json()["run"]
    run_id = run["run_id"]
    worktree_dir = Path(run["worktree_path"])
    assert worktree_dir.exists()
    assert run["branch"] == "azark/nightly-test-lifecycle"

    # 3) Pause -> add real commit inside isolated worktree -> list commits + diff -> atomic rollback
    paused = client.post(f"/api/v1/autonomous/runs/{run_id}/pause", json={"reason": "test_inspect"})
    assert paused.status_code == 200
    assert paused.json()["run"]["status"] == "PAUSED_OWNER"

    (worktree_dir / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(worktree_dir), "add", "app.py"], check=True)
    subprocess.run(["git", "-C", str(worktree_dir), "commit", "-m", "feat: update value"], check=True)

    commits_res = client.get(f"/api/v1/autonomous/runs/{run_id}/commits?include_diff=true")
    assert commits_res.status_code == 200
    commits_data = commits_res.json()
    assert len(commits_data["commits"]) == 1
    assert "VALUE = 2" in (commits_data["diff"] or "")

    rb = client.post(
        f"/api/v1/autonomous/runs/{run_id}/rollback",
        json={"target_commit": "base", "reason": "owner_manual"},
    )
    assert rb.status_code == 200
    assert rb.json()["run"]["rollback_count"] == 1
    assert (worktree_dir / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"

    # 4) Verify sequenced event backlog via GET and cleanup worktree on stop
    detail = client.get(f"/api/v1/autonomous/runs/{run_id}?after_seq=0")
    assert detail.status_code == 200
    event_types = [e["event_type"] for e in detail.json()["events"]]
    assert "sandbox.run.started" in event_types
    assert "sandbox.rollback.executed" in event_types

    stopped = client.post(f"/api/v1/autonomous/runs/{run_id}/stop", json={"cleanup_worktree": True})
    assert stopped.status_code == 200
    assert stopped.json()["run"]["status"] == "STOPPED"
    assert not worktree_dir.exists()


def test_autonomous_router_thermal_circuit_breaker(tmp_path: Path):
    repo = _init_temp_git_repo(tmp_path)
    hot_gpu = lambda _w, _p: GpuThermalSnapshot(
        temp_c=85.5, vram_used_mb=3600, vram_total_mb=4096, utilization_pct=99, thermal_state="CRITICAL_PAUSE"
    )
    manager = AutonomousRunManager(repo_root=repo, gpu_reader=hot_gpu)
    client = _build_test_client(manager)

    start = client.post(
        "/api/v1/autonomous/runs",
        json={
            "prompt": "Thermal pause verification",
            "duration_minutes": 10,
            "max_cycles": 2,
            "cycle_interval_sec": 0.05,
            "isolation": {"branch_name": "azark/bench-thermal-guard", "use_git_worktree": True},
        },
    )
    assert start.status_code == 201
    run_id = start.json()["run"]["run_id"]

    time.sleep(0.2)
    snap = client.get(f"/api/v1/autonomous/runs/{run_id}").json()["run"]
    assert snap["status"] == "PAUSED_THERMAL"
    assert snap["current_cycle"] == 0

    client.post(f"/api/v1/autonomous/runs/{run_id}/stop", json={"cleanup_worktree": True})
