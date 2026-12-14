"""Tests for 3-profile PolicyGate capability matrix, Rust hwctl bridge, and mission patcher."""

from __future__ import annotations

from pathlib import Path

from core.hardware.hwctl_bridge import get_hwctl_client
from core.operator.mission_runner import apply_search_replace_blocks, extract_python_block
from core.security.execution_context import TrustedExecutionRegistry
from core.security.policy_gate import ExecutionProfile, PendingApprovalStore, PolicyGate


def _make_gate() -> PolicyGate:
    return PolicyGate(registry=TrustedExecutionRegistry(), store=PendingApprovalStore())


def test_policy_gate_three_tier_capability_matrix(tmp_path: Path):
    gate = _make_gate()
    matrix = gate.get_capability_matrix()
    assert set(matrix.keys()) == {
        "AUTONOMOUS_SANDBOX",
        "OPERATOR_REALTIME",
        "INTERACTIVE_ADMIN",
    }

    # 1) AUTONOMOUS_SANDBOX allows safe evict_vram on isolated branch, blocks cpu_governor
    ok_auto = gate.evaluate_role_capability_trust(
        profile=ExecutionProfile.AUTONOMOUS_SANDBOX,
        tool_name="hardware_control",
        arguments={"action": "evict_vram"},
        workspace_root=str(tmp_path),
        task_id="t-auto",
        action_id="a1",
        current_branch="azark/mission-test",
        gpu_temp_override_c=58.0,
    )
    assert ok_auto is not None

    denied_auto = gate.evaluate_role_capability_trust(
        profile=ExecutionProfile.AUTONOMOUS_SANDBOX,
        tool_name="hardware_control",
        arguments={"action": "cpu_governor", "value": "performance"},
        workspace_root=str(tmp_path),
        task_id="t-auto",
        action_id="a2",
        current_branch="azark/mission-test",
        gpu_temp_override_c=58.0,
    )
    assert denied_auto is None

    # 2) OPERATOR_REALTIME allows amd_dpm and workspace edits on main, blocks drop_caches & .env
    ok_op = gate.evaluate_role_capability_trust(
        profile=ExecutionProfile.OPERATOR_REALTIME,
        tool_name="hardware_control",
        arguments={"action": "amd_dpm", "value": "high"},
        workspace_root=str(tmp_path),
        task_id="t-op",
        action_id="a3",
        current_branch="main",
        gpu_temp_override_c=62.0,
    )
    assert ok_op is not None

    denied_op_hw = gate.evaluate_role_capability_trust(
        profile=ExecutionProfile.OPERATOR_REALTIME,
        tool_name="hardware_control",
        arguments={"action": "drop_caches", "value": "3"},
        workspace_root=str(tmp_path),
        task_id="t-op",
        action_id="a4",
        current_branch="main",
        gpu_temp_override_c=62.0,
    )
    assert denied_op_hw is None

    # 3) INTERACTIVE_ADMIN unlocks full hardware ceiling while still blocking catastrophic disk wipes
    ok_admin = gate.evaluate_role_capability_trust(
        profile=ExecutionProfile.INTERACTIVE_ADMIN,
        tool_name="hardware_control",
        arguments={"action": "nvidia_power_limit", "value": "45"},
        workspace_root=str(tmp_path),
        task_id="t-adm",
        action_id="a5",
        current_branch="main",
        gpu_temp_override_c=62.0,
    )
    assert ok_admin is not None

    blocked_wipe = gate.evaluate_role_capability_trust(
        profile=ExecutionProfile.INTERACTIVE_ADMIN,
        tool_name="terminal_exec",
        arguments={"command": "rm -rf / --no-preserve-root"},
        workspace_root=str(tmp_path),
        task_id="t-adm",
        action_id="a6",
        current_branch="main",
        gpu_temp_override_c=62.0,
    )
    assert blocked_wipe is None


def test_rust_hwctl_bridge_live_snapshot():
    client = get_hwctl_client()
    assert client.available is True
    snap = client.snapshot()
    assert snap is not None
    assert snap["engine"] == "azark-hwctl-rust"
    assert snap["nvidia"]["available"] is True
    assert snap["amd_igpu"]["available"] is True
    assert snap["zram"]["available"] is True
    assert snap["cpu"]["cores"] >= 1


def test_mission_runner_search_replace_and_unclosed_fence():
    orig = "def add(a: int, b: int) -> int:\n    return a + b\n"
    patch_out = (
        "<<<<<<< SEARCH\n"
        "def add(a: int, b: int) -> int:\n"
        "    return a + b\n"
        "=======\n"
        "def add(a: int, b: int) -> int:\n"
        '    """Returns the sum of two integers."""\n'
        "    return a + b\n"
        ">>>>>>> REPLACE\n"
    )
    patched, cnt, err = apply_search_replace_blocks(orig, patch_out)
    assert err == ""
    assert cnt == 1
    assert patched is not None and "Returns the sum" in patched

    # Unclosed opening fence must never leave ```python in target file
    unclosed = "```python\nx = 42\nprint(x)\n"
    cleaned = extract_python_block(unclosed)
    assert not cleaned.startswith("```")
    assert "x = 42" in cleaned

def test_mission_runner_indentation_shifted_patch():
    """Verifies that uniformly shifted SEARCH/REPLACE blocks match and re-indent cleanly."""
    orig = (
        "class Holder:\n"
        "    def run(self):\n"
        "        return 1\n"
        "def top_level_probe() -> dict:\n"
        "    return {'ok': True}\n"
    )
    # Model mistakenly indents top-level function by 4 spaces in both SEARCH and REPLACE
    shifted_patch = (
        "<<<<<<< SEARCH\n"
        "    def top_level_probe() -> dict:\n"
        "        return {'ok': True}\n"
        "=======\n"
        "    def top_level_probe() -> dict:\n"
        "        # Guarded top-level probe\n"
        "        return {'ok': True, 'guarded': True}\n"
        ">>>>>>> REPLACE\n"
    )
    patched, cnt, err = apply_search_replace_blocks(orig, shifted_patch)
    assert err == ""
    assert cnt == 1
    assert patched is not None
    assert "\ndef top_level_probe() -> dict:\n    # Guarded top-level probe\n" in patched
