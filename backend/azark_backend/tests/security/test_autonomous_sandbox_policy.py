"""Security & resilience tests for Part 3: AUTONOMOUS_SANDBOX PolicyGate & Atomic Rollback."""

import hashlib
import subprocess
from pathlib import Path

from core.operator.nightly_sandbox import AutonomousNightlyController
from core.security.execution_context import TrustedExecutionRegistry
from core.security.policy_gate import PendingApprovalStore, PolicyGate


def _make_gate() -> PolicyGate:
    return PolicyGate(registry=TrustedExecutionRegistry(), store=PendingApprovalStore())


def test_autonomous_sandbox_blocks_main_branch(tmp_path: Path):
    gate = _make_gate()
    ctx = gate.evaluate_autonomous_sandbox_trust(
        tool_name="sandbox_apply_patch",
        arguments={"file_path": "module.py"},
        workspace_root=str(tmp_path),
        task_id="nightly-1",
        action_id="act-1",
        current_branch="main",
        gpu_temp_override_c=58.0,
    )
    assert ctx is None


def test_autonomous_sandbox_allows_isolated_branch_and_blocks_traversal_and_secrets(tmp_path: Path):
    gate = _make_gate()
    (tmp_path / "safe.py").write_text("x = 1\n", encoding="utf-8")

    ok_ctx = gate.evaluate_autonomous_sandbox_trust(
        tool_name="sandbox_apply_patch",
        arguments={"file_path": "safe.py"},
        workspace_root=str(tmp_path),
        task_id="nightly-2",
        action_id="act-2",
        current_branch="azark/nightly-20261125",
        gpu_temp_override_c=61.0,
    )
    assert ok_ctx is not None
    assert ok_ctx.tool_name == "sandbox_apply_patch"

    # Path traversal blocked
    escape_ctx = gate.evaluate_autonomous_sandbox_trust(
        tool_name="sandbox_apply_patch",
        arguments={"file_path": "../outside.py"},
        workspace_root=str(tmp_path),
        task_id="nightly-2",
        action_id="act-3",
        current_branch="azark/nightly-20261125",
        gpu_temp_override_c=61.0,
    )
    assert escape_ctx is None

    # .env secret modification blocked
    env_ctx = gate.evaluate_autonomous_sandbox_trust(
        tool_name="write_file",
        arguments={"file_path": ".env"},
        workspace_root=str(tmp_path),
        task_id="nightly-2",
        action_id="act-4",
        current_branch="azark/nightly-20261125",
        gpu_temp_override_c=61.0,
    )
    assert env_ctx is None

    # Destructive command pattern blocked
    bad_cmd = gate.evaluate_autonomous_sandbox_trust(
        tool_name="sandbox_apply_patch",
        arguments={"file_path": "safe.py", "note": "run git push --force"},
        workspace_root=str(tmp_path),
        task_id="nightly-2",
        action_id="act-5",
        current_branch="azark/nightly-20261125",
        gpu_temp_override_c=61.0,
    )
    assert bad_cmd is None


def test_autonomous_sandbox_thermal_circuit_breaker(tmp_path: Path):
    gate = _make_gate()
    hot_ctx = gate.evaluate_autonomous_sandbox_trust(
        tool_name="bounded_pytest",
        arguments={},
        workspace_root=str(tmp_path),
        task_id="nightly-3",
        action_id="act-6",
        current_branch="azark/nightly-20261125",
        gpu_temp_override_c=84.5,
    )
    assert hot_ctx is None


def test_nightly_controller_commit_and_atomic_rollback_in_isolated_git_repo(tmp_path: Path):
    def _git(*args: str):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True)

    _git("init", "-b", "main")
    _git("config", "user.email", "azark@local")
    _git("config", "user.name", "AZARK Nightly")

    mod = tmp_path / "calc.py"
    tst = tmp_path / "test_calc.py"
    mod.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    tst.write_text("from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n", encoding="utf-8")
    _git("add", "calc.py", "test_calc.py")
    _git("commit", "-m", "init")

    ctrl = AutonomousNightlyController(repo_root=tmp_path)

    # 1) Refuses commit on main
    blocked = ctrl.finalize_cycle(
        changed_files=["calc.py"],
        pytest_targets=["test_calc.py"],
        commit_message="should block",
        gpu_temp_override_c=55.0,
    )
    assert blocked.status == "blocked"

    # 2) Switch to isolated branch and commit valid improvement
    _git("checkout", "-b", "azark/nightly-test")
    mod.write_text("def add(a: int, b: int) -> int:\n    \"\"\"Adds two ints.\"\"\"\n    return a + b\n", encoding="utf-8")
    good = ctrl.finalize_cycle(
        changed_files=["calc.py"],
        pytest_targets=["test_calc.py"],
        commit_message="feat(nightly): add docstring",
        gpu_temp_override_c=58.0,
    )
    assert good.status == "committed"
    assert good.verification_passed is True
    assert good.commit_sha

    clean_hash = hashlib.sha256(mod.read_bytes()).hexdigest()

    # 3) Inject breaking bug -> must fail gate and atomically roll back to exact clean hash
    mod.write_text("def add(a: int, b: int) -> int:\n    return a - b\n", encoding="utf-8")
    bad = ctrl.finalize_cycle(
        changed_files=["calc.py"],
        pytest_targets=["test_calc.py"],
        commit_message="bad patch",
        gpu_temp_override_c=58.0,
    )
    assert bad.status == "rolled_back"
    assert bad.verification_passed is False
    assert "rolled back" in bad.lesson_recorded.lower()
    assert hashlib.sha256(mod.read_bytes()).hexdigest() == clean_hash
