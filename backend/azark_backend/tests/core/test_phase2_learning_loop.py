"""Cross-platform offline tests for ``scripts/verify_phase2_learning_loop.py``.

Validates report schema, recursive redaction (including bilingual PII canaries),
full isolated 7-stage Cognitive Learning Loop execution, temp directory
cleanup, and fail-closed rejection invariants on both Ubuntu and Windows CI.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT_PATH = REPO_ROOT / "scripts" / "verify_phase2_learning_loop.py"
BACKEND_DIR = REPO_ROOT / "backend" / "azark_backend"


def _load_module():
    spec = importlib.util.spec_from_file_location("verify_phase2_learning_loop", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def phase2():
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    return _load_module()


def test_redact_strips_sensitive_keys_and_bilingual_canaries(phase2) -> None:
    payload = {
        "private_key": "raw-private-key-material",
        "signature": "raw-ed25519-sig",
        "note": (
            f"{phase2.PII_CANARIES['persian_national_id']} "
            f"{phase2.PII_CANARIES['persian_bank_card']} "
            f"{phase2.PII_CANARIES['iranian_mobile']} "
            f"{phase2.PII_CANARIES['english_email']} "
            f"{phase2.PII_CANARIES['secret_assignment']}"
        ),
        "count": 3,
        "passed": True,
    }
    redacted = phase2.redact(payload)
    assert redacted["private_key"] == "<redacted>"
    assert redacted["signature"] == "<redacted>"
    serialized = json.dumps(redacted, ensure_ascii=False)
    for needle in phase2.PII_RAW_SUBSTRINGS:
        assert needle not in serialized
    assert redacted["count"] == 3
    assert redacted["passed"] is True


def test_report_schema_and_overall_fail_closed(phase2) -> None:
    stages = [
        phase2.StageResult(phase2.STAGE_EXECUTION, phase2.PASS, 10, {"ok": True}),
    ]
    passed = phase2.build_report(stages, "t0", "t1")
    assert passed["tool"] == "verify_phase2_learning_loop"
    assert passed["overall"] == phase2.PASS
    for stage in passed["stages"]:
        assert set(stage) == {"name", "status", "elapsed_ms", "evidence", "error"}

    # Empty stage list fails closed.
    assert phase2.compute_overall([]) == phase2.FAIL

    stages.append(phase2.StageResult(phase2.STAGE_OWNER_REVIEW, phase2.FAIL, 2, {}))
    failed = phase2.build_report(stages, "t0", "t1")
    assert failed["overall"] == phase2.FAIL


def test_full_isolated_phase2_learning_loop_and_cleanup(phase2, tmp_path: Path) -> None:
    output_file = tmp_path / "reports" / "phase2_report.json"
    rc = phase2.main(["--json", "--output", output_file.as_posix()])
    assert rc == 0
    assert output_file.is_file()
    report = json.loads(output_file.read_text(encoding="utf-8"))
    assert report["overall"] == phase2.PASS
    assert [s["name"] for s in report["stages"]] == [
        phase2.STAGE_EXECUTION,
        phase2.STAGE_REFLECTION,
        phase2.STAGE_TRAJECTORY_MEMORY,
        phase2.STAGE_QUALITY_GATE,
        phase2.STAGE_PROPOSAL,
        phase2.STAGE_OWNER_REVIEW,
        phase2.STAGE_REPLAY_ROLLBACK,
    ]
    by_name = {s["name"]: s for s in report["stages"]}
    assert by_name[phase2.STAGE_EXECUTION]["evidence"]["observed_delta"] >= phase2.MIN_IMPROVEMENT
    assert by_name[phase2.STAGE_TRAJECTORY_MEMORY]["evidence"]["pii_canary_leaks"] == 0
    assert by_name[phase2.STAGE_TRAJECTORY_MEMORY]["evidence"]["poisoned_trajectory_quarantined"] is True
    assert by_name[phase2.STAGE_TRAJECTORY_MEMORY]["evidence"]["amemguard_quarantined_poison"] is True
    assert by_name[phase2.STAGE_QUALITY_GATE]["evidence"]["low_quality_rejected"] is True
    assert by_name[phase2.STAGE_QUALITY_GATE]["evidence"]["insufficient_improvement_rejected"] is True
    assert by_name[phase2.STAGE_PROPOSAL]["evidence"]["proposal_status"] == "VERIFIED"
    assert by_name[phase2.STAGE_PROPOSAL]["evidence"]["pre_approval_routed_count"] == 0
    assert by_name[phase2.STAGE_OWNER_REVIEW]["evidence"]["boolean_promotion_denied"] is True
    assert by_name[phase2.STAGE_OWNER_REVIEW]["evidence"]["tampered_signature_denied"] is True
    assert by_name[phase2.STAGE_OWNER_REVIEW]["evidence"]["replay_promotion_denied"] is True
    assert by_name[phase2.STAGE_OWNER_REVIEW]["evidence"]["promoted_status"] == "PROMOTED"
    replay_ev = by_name[phase2.STAGE_REPLAY_ROLLBACK]["evidence"]
    assert replay_ev["post_score"] > replay_ev["baseline_score"]
    assert replay_ev["improvement_delta"] >= phase2.MIN_IMPROVEMENT
    assert replay_ev["revoked_status"] == "REVOKED"
    assert replay_ev["revoke_replay_denied"] is True
    assert replay_ev["post_revoke_routed_count"] == 0
    assert replay_ev["reverted_matches_baseline"] is True

    # Zero bilingual PII canaries anywhere in the emitted JSON report.
    raw_report = output_file.read_text(encoding="utf-8")
    for needle in phase2.PII_RAW_SUBSTRINGS:
        assert needle not in raw_report


def test_run_phase2_loop_stops_fail_closed_and_cleans_tmp(phase2, monkeypatch) -> None:
    seen_tmp: list[Path] = []

    def failing_stage(ctx):
        seen_tmp.append(ctx.tmp_root)
        return phase2.StageResult(phase2.STAGE_EXECUTION, phase2.FAIL, 1, {}, "forced failure")

    monkeypatch.setattr(phase2, "stage_task_execution", failing_stage)
    report = phase2.run_phase2_loop()
    assert report["overall"] == phase2.FAIL
    assert len(report["stages"]) == 1
    assert seen_tmp and not seen_tmp[0].exists()
