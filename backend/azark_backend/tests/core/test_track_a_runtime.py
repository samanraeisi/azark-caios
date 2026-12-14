from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from core.llm.providers.airllm_provider import _default_runtime_python
from core.operator.autonomous_manager import (
    AutonomousRunManager,
    GuardrailConfig,
    StartAutonomousRunRequest,
)
from core.operator.mcp_toolset_bridge import load_mcp_server_configs


def _make_executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_airllm_python_resolves_repository_then_sibling_fallback(tmp_path, monkeypatch):
    repo_root = tmp_path / "AZARK-core"
    local_python = _make_executable(repo_root / "runtime/airllm/.venv/bin/python")
    sibling_python = _make_executable(tmp_path / "AZARK/runtime/airllm/.venv/bin/python")
    monkeypatch.delenv("AZARK_AIRLLM_PYTHON", raising=False)

    assert _default_runtime_python(repo_root) == str(local_python.resolve())
    local_python.unlink()
    assert _default_runtime_python(repo_root) == str(sibling_python.resolve())


def test_airllm_python_preserves_a_virtual_environment_symlink(tmp_path, monkeypatch):
    repo_root = tmp_path / "AZARK-core"
    target_python = _make_executable(tmp_path / "system-python")
    venv_python = repo_root / "runtime/airllm/.venv/bin/python"
    venv_python.parent.mkdir(parents=True)
    venv_python.symlink_to(target_python)
    monkeypatch.delenv("AZARK_AIRLLM_PYTHON", raising=False)

    resolved = _default_runtime_python(repo_root)
    assert resolved == os.path.abspath(venv_python)
    assert Path(resolved).is_symlink()
    assert Path(resolved).resolve() == target_python.resolve()


def test_airllm_python_honors_configured_path_and_reports_missing_candidates(tmp_path, monkeypatch):
    repo_root = tmp_path / "AZARK-core"
    configured_python = _make_executable(tmp_path / "custom-python")
    monkeypatch.setenv("AZARK_AIRLLM_PYTHON", str(configured_python))

    assert _default_runtime_python(repo_root) == str(configured_python.resolve())

    configured_python.unlink()
    with pytest.raises(FileNotFoundError, match="AZARK_AIRLLM_PYTHON") as error:
        _default_runtime_python(repo_root)
    assert str(repo_root / "runtime/airllm/.venv/bin/python") in str(error.value)
    assert str(tmp_path / "AZARK/runtime/airllm/.venv/bin/python") in str(error.value)


def test_worktree_links_existing_frontend_node_modules(tmp_path):
    repo_root = tmp_path / "main"
    worktree_path = tmp_path / "worktree"
    source = repo_root / "frontend/azark_frontend/node_modules"
    target = worktree_path / "frontend/azark_frontend/node_modules"
    source.mkdir(parents=True)
    target.parent.mkdir(parents=True)

    assert AutonomousRunManager._link_frontend_node_modules(repo_root, worktree_path)
    assert target.is_symlink()
    assert target.resolve() == source.resolve()
    assert not AutonomousRunManager._link_frontend_node_modules(repo_root, worktree_path)


def test_autonomous_candidate_scope_excludes_security_and_control_plane_sources():
    assert AutonomousRunManager._is_iteration_target_allowed(
        "backend/azark_backend/core/memory/episodic.py"
    )
    for path in (
        "frontend/azark_frontend/app/page.tsx",
        "backend/azark_backend/api/v1/auth_router.py",
        "backend/azark_backend/core/security/policy_gate.py",
        "backend/azark_backend/core/operator/autonomous_manager.py",
        "backend/azark_backend/core/skills/registry.py",
        "backend/azark_backend/tests/core/test_memory_engine.py",
        "../outside.py",
    ):
        assert not AutonomousRunManager._is_iteration_target_allowed(path)


def test_mcp_config_is_valid_and_bridge_fails_closed_for_unconfigured_hosts(monkeypatch):
    config_path = Path(__file__).resolve().parents[2] / "core/mcp/mcp_servers.json"
    workspace_root = Path(__file__).resolve().parents[2]
    monkeypatch.setenv("AZARK_WORKSPACE_ROOT", str(workspace_root))
    config = json.loads(config_path.read_text(encoding="utf-8"))
    assert isinstance(config.get("servers"), list)

    # Wave 2/3 intentionally enabled serena_ro and playwright_ro as
    # read-only servers; ast_grep_ro remains disabled.
    expected_enabled = {"serena_ro": True, "ast_grep_ro": False, "playwright_ro": True}
    for server_id, enabled in expected_enabled.items():
        server = next(item for item in config["servers"] if item["server_id"] == server_id)
        assert server["enabled"] is enabled
        assert server["read_only"] is True
        assert server["allowed_tools"]
        assert server["cwd"] == "${AZARK_WORKSPACE_ROOT}"

    for key in (
        "AZARK_SERENA_BIN",
        "AZARK_AST_GREP_MCP_PYTHON",
        "AZARK_AST_GREP_MCP_MAIN",
        "AZARK_MCP_NODE_ROOT",
    ):
        monkeypatch.delenv(key, raising=False)
    loaded = load_mcp_server_configs(config_path, only_read_only_servers=True)
    loaded_ids = {server["server_id"] for server in loaded}
    assert not {"serena_ro", "ast_grep_ro", "playwright_ro"} & loaded_ids
    assert all(server["read_only"] is True for server in loaded)
    assert all(
        os.path.commonpath([server["cwd"], str(workspace_root)]) == str(workspace_root)
        for server in loaded
    )


@pytest.mark.asyncio
async def test_shift_heartbeat_and_consecutive_failure_circuit_breaker(tmp_path):
    repo = tmp_path / "repository"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@local"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "AZARK Test"],
        check=True,
        capture_output=True,
    )
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "initial"],
        check=True,
        capture_output=True,
    )

    manager = AutonomousRunManager(repo_root=repo)
    request = StartAutonomousRunRequest(
        prompt="Run a bounded maintenance shift",
        duration_minutes=180,
        max_duration_minutes=180,
        max_cycles=8,
        guardrails=GuardrailConfig(max_consecutive_failures=2),
    )
    snapshot = await manager.start_run(request)
    await manager.pause_run(snapshot.run_id, reason="heartbeat_regression_test")
    record = manager._get_record(snapshot.run_id)

    assert snapshot.max_duration_minutes == 180
    heartbeat = manager.get_run(snapshot.run_id).heartbeat
    assert heartbeat.cycle_index == 0
    assert heartbeat.model_phase == "idle"
    assert heartbeat.artifacts_delta == 0
    assert heartbeat.commits_delta == 0
    assert manager._register_cycle_failure(record) is False
    assert manager._register_cycle_failure(record) is True
    assert record.consecutive_failures == 2
    await manager.stop_run(snapshot.run_id, cleanup_worktree=True)
