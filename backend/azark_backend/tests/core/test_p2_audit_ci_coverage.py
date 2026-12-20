"""P2 audit regression tests for GitHub Actions offline CI coverage.

Verifies that `.github/workflows/ci.yml` remains structurally valid across
Ubuntu and Windows backend jobs and the frontend check job, enforces strict
OSS hygiene scanning, includes all verified offline Phase 3-6, P1 audit,
durability, and defense suites, and only explicitly lists test files that
exist on disk.
"""

from __future__ import annotations

import ast
import textwrap
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
CI_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "ci.yml"

REQUIRED_OFFLINE_GROUPS = (
    # Phase 3: Bi-temporal memory & nightly evolution engines and wiring
    "backend/azark_backend/tests/core/test_p3_bitemporal_memory.py",
    "backend/azark_backend/tests/core/test_p3_bitemporal_wiring.py",
    "backend/azark_backend/tests/core/test_p3_nightly_evolution.py",
    "backend/azark_backend/tests/core/test_p3_nightly_evolution_wiring.py",
    "backend/azark_backend/tests/core/test_p3_p4_runtime_integration.py",
    # Phase 4: Hardened sandbox & IFC engines and wiring
    "backend/azark_backend/tests/core/test_p4_hardened_sandbox.py",
    "backend/azark_backend/tests/core/test_p4_ifc_wiring.py",
    "backend/azark_backend/tests/core/test_p4_information_flow.py",
    "backend/azark_backend/tests/core/test_p4_sandbox_wiring.py",
    # Phase 5: Perception guard, integration, sensors, and screen capture
    "backend/azark_backend/tests/core/test_p5_perception_guard.py",
    "backend/azark_backend/tests/core/test_p5_perception_integration.py",
    "backend/azark_backend/tests/core/test_p5_perception_sensors.py",
    "backend/azark_backend/tests/core/test_p5_screen_capture.py",
    # Phase 6: worker boundary, trajectory learning, skill crystallization
    "backend/azark_backend/tests/core/test_p6_acie_worker_adapter.py",
    "backend/azark_backend/tests/core/test_p6_acie_trajectory_learning.py",
    "backend/azark_backend/tests/core/test_p6_acie_skill_crystallizer.py",
    "backend/azark_backend/tests/core/test_p6_acie_integration.py",
    # P1 audit remediations
    "backend/azark_backend/tests/core/test_p1_audit_durability.py",
    "backend/azark_backend/tests/core/test_p1_audit_founder_promotion.py",
    "backend/azark_backend/tests/core/test_p1_audit_memory_sandbox.py",
    # P2 audit CI coverage guard
    "backend/azark_backend/tests/core/test_p2_audit_ci_coverage.py",
    # v1.2 / v1.5 / v2.0 / v2.2 defense, durability, IFC, Flowsh, A-MemGuard,
    # Edge 4B, GPU governor, sandbox, and anti-mock suites
    "backend/azark_backend/tests/core/test_24x7_mission_worker.py",
    "backend/azark_backend/tests/core/test_no_production_mocks.py",
    "backend/azark_backend/tests/core/test_v12_durable_loop.py",
    "backend/azark_backend/tests/core/test_v15_learning_skill_compiler.py",
    "backend/azark_backend/tests/core/test_v15_nightly_evolution.py",
    "backend/azark_backend/tests/core/test_v20_live_wiring.py",
    "backend/azark_backend/tests/core/test_v20_distillation_4b.py",
    "backend/azark_backend/tests/core/test_v20_edge_4b_routing.py",
    "backend/azark_backend/tests/core/test_v22_unified_gpu_governor.py",
    "backend/azark_backend/tests/security/test_agent_sandbox.py",
    "backend/azark_backend/tests/security/test_v12_founder_sandbox.py",
    "backend/azark_backend/tests/security/test_v12_privacy_gate.py",
    "backend/azark_backend/tests/security/test_v15_living_memory.py",
    "backend/azark_backend/tests/security/test_v20_ifc_policy_gate.py",
    "backend/azark_backend/tests/security/test_v20_flowsh_shell_ifc.py",
    "backend/azark_backend/tests/security/test_v20_amemguard.py",
    "backend/azark_backend/tests/security/test_v22_bitemporal_persistence.py",
)


def _load_workflow() -> dict:
    raw = CI_WORKFLOW_PATH.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    assert isinstance(data, dict), "ci.yml must parse to a YAML mapping"
    return data


def _extract_inline_test_lists(run_script: str) -> dict[str, list[str]]:
    """Extract `required` and `optional` string lists from the inline CI python step."""
    lines = run_script.splitlines()
    start = next(
        idx for idx, line in enumerate(lines) if "python - <<'PY'" in line
    ) + 1
    end = next(
        idx for idx in range(start, len(lines)) if lines[idx].strip() == "PY"
    )
    python_source = textwrap.dedent("\n".join(lines[start:end]))
    tree = ast.parse(python_source)

    lists: dict[str, list[str]] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in {"required", "optional"}
            and isinstance(node.value, ast.List)
        ):
            values = [
                elt.value
                for elt in node.value.elts
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            ]
            lists[node.targets[0].id] = values
    return lists


def test_ci_workflow_structure_and_platforms() -> None:
    workflow = _load_workflow()
    # PyYAML (YAML 1.1) parses `on:` as boolean True.
    triggers = workflow.get("on") or workflow.get(True)
    assert isinstance(triggers, dict)
    assert "push" in triggers
    assert "pull_request" in triggers
    assert workflow.get("permissions", {}).get("contents") == "read"

    jobs = workflow.get("jobs")
    assert isinstance(jobs, dict)
    assert "backend-cross-platform" in jobs
    assert "frontend-check" in jobs

    backend_job = jobs["backend-cross-platform"]
    matrix_os = backend_job["strategy"]["matrix"]["os"]
    assert "ubuntu-latest" in matrix_os
    assert "windows-latest" in matrix_os

    frontend_job = jobs["frontend-check"]
    assert frontend_job.get("runs-on") == "ubuntu-latest"
    frontend_steps_text = "\n".join(str(step.get("run", "")) for step in frontend_job["steps"])
    assert "npm run typecheck" in frontend_steps_text
    assert "npm test" in frontend_steps_text
    assert "npm run build" in frontend_steps_text


def test_ci_workflow_covers_all_offline_defense_and_phase3_to_5_suites() -> None:
    workflow = _load_workflow()
    backend_steps = workflow["jobs"]["backend-cross-platform"]["steps"]

    install_step = next(
        step for step in backend_steps if step.get("name") == "Install minimal test dependencies"
    )
    assert "pillow" in install_step["run"].lower()

    run_step = next(
        step for step in backend_steps if step.get("name") == "Run offline backend and voice tests"
    )
    lists = _extract_inline_test_lists(run_step["run"])
    required = lists.get("required", [])
    assert required, "ci.yml must explicitly define a non-empty `required` offline suite list"

    missing_from_ci = [path for path in REQUIRED_OFFLINE_GROUPS if path not in required]
    assert not missing_from_ci, f"Offline suites missing from ci.yml required list: {missing_from_ci}"

    assert 'glob("test_p2_audit_*.py")' in run_step["run"], (
        "ci.yml should safely auto-include committed test_p2_audit_*.py suites"
    )


def test_ci_workflow_enforces_strict_oss_hygiene() -> None:
    workflow = _load_workflow()
    backend_steps = workflow["jobs"]["backend-cross-platform"]["steps"]
    hygiene_steps = [
        step for step in backend_steps if "check_oss_hygiene.py" in str(step.get("run", ""))
    ]
    assert hygiene_steps, "ci.yml must run scripts/check_oss_hygiene.py"
    run_cmd = str(hygiene_steps[0]["run"])
    assert "--strict" in run_cmd
    assert "skipping" not in run_cmd.lower()
    assert (REPO_ROOT / "scripts" / "check_oss_hygiene.py").is_file()


def test_all_explicitly_listed_ci_test_files_exist() -> None:
    workflow = _load_workflow()
    backend_steps = workflow["jobs"]["backend-cross-platform"]["steps"]
    run_step = next(
        step for step in backend_steps if step.get("name") == "Run offline backend and voice tests"
    )
    lists = _extract_inline_test_lists(run_step["run"])
    all_explicit = lists.get("required", []) + lists.get("optional", [])
    assert all_explicit, "Expected explicit test file paths in ci.yml"

    missing_on_disk = [path for path in all_explicit if not (REPO_ROOT / path).is_file()]
    assert not missing_on_disk, f"Test paths listed in ci.yml do not exist: {missing_on_disk}"
