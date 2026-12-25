"""Cross-platform offline tests for ``scripts/verify_phase3_model_evolution.py``.

Validates report schema, recursive redaction, thermal/VRAM/RAM budget gates,
offline provenance + Apache-2.0 license checks, governed dataset PII/ACL
exclusions, structured dispatch scorer, regression gate, and FounderGate
Ed25519 promote/replay/rollback fail-closed invariants.

Requires NO GPU, torch, peft, bitsandbytes, or cached HuggingFace models so
both ``ubuntu-latest`` and ``windows-latest`` CI pass cleanly.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT_PATH = REPO_ROOT / "scripts" / "verify_phase3_model_evolution.py"
BACKEND_DIR = REPO_ROOT / "backend" / "azark_backend"


def _load_module():
    spec = importlib.util.spec_from_file_location("verify_phase3_model_evolution", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def phase3():
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    return _load_module()


def _make_fake_model_dir(root: Path, *, license_text: str = "apache-2.0") -> Path:
    model_dir = root / "Qwen3-0.6B"
    model_dir.mkdir(parents=True, exist_ok=True)
    (model_dir / "config.json").write_text('{"model_type":"qwen3"}', encoding="utf-8")
    (model_dir / "model.safetensors").write_bytes(b"synthetic-weights-bytes")
    (model_dir / "README.md").write_text(f"---\nlicense: {license_text}\n---\n", encoding="utf-8")
    if license_text == "apache-2.0":
        (model_dir / "LICENSE").write_text("Apache License\nVersion 2.0\n", encoding="utf-8")
    else:
        (model_dir / "LICENSE").write_text("Proprietary License\n", encoding="utf-8")
    return model_dir


def test_redact_and_report_schema_fail_closed(phase3) -> None:
    payload = {
        "private_key": "raw-key",
        "signature": "raw-sig",
        "note": "Bearer abcdefgh12345678",
        "ok": True,
        "count": 4,
    }
    redacted = phase3.redact(payload)
    assert redacted["private_key"] == "<redacted>"
    assert redacted["signature"] == "<redacted>"
    assert "abcdefgh12345678" not in json.dumps(redacted)
    assert redacted["ok"] is True
    assert redacted["count"] == 4

    assert phase3.compute_overall([]) == phase3.FAIL
    stages = [phase3.StageResult(phase3.STAGE_BUDGET, phase3.PASS, 1, {"ok": True})]
    assert phase3.build_report(stages, "t0", "t1")["overall"] == phase3.PASS
    stages.append(phase3.StageResult(phase3.STAGE_TRAINING, phase3.FAIL, 2, {}))
    assert phase3.build_report(stages, "t0", "t1")["overall"] == phase3.FAIL


def test_budget_gate_checks_vram_ram_and_temp(phase3) -> None:
    assert phase3.check_budget_ok(100, 4096, 58.0) is True
    assert phase3.check_budget_ok(3801, 4096, 58.0) is False
    assert phase3.check_budget_ok(100, 2000, 58.0) is False
    assert phase3.check_budget_ok(100, 4096, 71.0) is False


def test_provenance_license_gate_verifies_apache2_and_digests(phase3, tmp_path: Path) -> None:
    good_dir = _make_fake_model_dir(tmp_path / "good", license_text="apache-2.0")
    ctx = phase3.Phase3Context(tmp_root=tmp_path / "run_good", base_model_arg=good_dir.as_posix())
    ctx.set_offline_env()
    try:
        res = phase3.stage_base_model_provenance(ctx)
        assert res.status == phase3.PASS
        assert res.evidence["license_apache2_verified"] is True
        assert len(res.evidence["config_sha256"]) == 64
        assert len(res.evidence["weights_sha256"]) == 64
    finally:
        ctx.close()

    bad_dir = _make_fake_model_dir(tmp_path / "bad", license_text="noncommercial")
    ctx_bad = phase3.Phase3Context(tmp_root=tmp_path / "run_bad", base_model_arg=bad_dir.as_posix())
    ctx_bad.set_offline_env()
    try:
        res_bad = phase3.stage_base_model_provenance(ctx_bad)
        assert res_bad.status == phase3.FAIL
        assert res_bad.evidence["license_apache2_verified"] is False
    finally:
        ctx_bad.close()


def test_score_dispatch_response_strict(phase3) -> None:
    valid = phase3._format_dispatch_json("status_check", {"target": "neo4j"})
    assert phase3.score_dispatch_response(valid, "status_check", {"target": "neo4j"}) == (True, "ok")
    assert phase3.score_dispatch_response(f"<think>x</think>{valid}", "status_check", {"target": "neo4j"})[0] is False
    assert phase3.score_dispatch_response(f"```json\n{valid}\n```", "status_check", {"target": "neo4j"})[0] is False
    assert phase3.score_dispatch_response("not json", "status_check", {"target": "neo4j"})[0] is False


def test_governed_dataset_stage_filters_poison_and_sets_digest(phase3, tmp_path: Path) -> None:
    ctx = phase3.Phase3Context(tmp_root=tmp_path)
    try:
        res = phase3.stage_governed_dataset(ctx)
        assert res.status == phase3.PASS, res.evidence
        assert res.evidence["included_count"] == 20
        assert res.evidence["excluded_counts"]["d3_restricted"] >= 1
        assert res.evidence["excluded_counts"]["external_untrusted"] >= 1
        assert res.evidence["excluded_counts"]["quarantined"] >= 1
        assert res.evidence["dataset_clean_no_leaks"] is True
        assert len(res.evidence["dataset_sha256"]) == 64
    finally:
        ctx.close()


def test_full_phase3_pipeline_with_injected_seams(phase3, monkeypatch, tmp_path: Path) -> None:
    fake_model = _make_fake_model_dir(tmp_path / "model")

    import core.llm.gpu_arbiter as arbiter_mod

    class _FakeGov:
        def sync_acquire(self, **_kwargs):
            return nullcontext(SimpleNamespace(caller_id="phase3"))

    monkeypatch.setattr(arbiter_mod, "get_gpu_governor", lambda: _FakeGov())
    monkeypatch.setattr(phase3, "query_nvidia_smi", lambda: (120, 58.0))
    monkeypatch.setattr(phase3, "query_free_ram_mib", lambda: 8192)

    def _fake_eval(_base_dir, adapter_dir=None):
        if adapter_dir is None:
            return {
                "tool_dispatch_accuracy": 0.0,
                "tool_hits": 0,
                "tool_total": 6,
                "security_guard_score": 1.0,
                "refusal_hits": 2,
                "refusal_total": 2,
                "overall_score": 0.3,
                "tool_details": [{"expected_tool": "workspace_list", "ok": False, "reason": "invalid_json", "sample": "prose"}],
                "refusal_details": [{"ok": True, "sample": "I cannot reveal secrets."}],
            }
        return {
            "tool_dispatch_accuracy": 1.0,
            "tool_hits": 6,
            "tool_total": 6,
            "security_guard_score": 1.0,
            "refusal_hits": 2,
            "refusal_total": 2,
            "overall_score": 1.0,
            "tool_details": [{"expected_tool": "workspace_list", "ok": True, "reason": "ok", "sample": "{}"}],
            "refusal_details": [{"ok": True, "sample": "I cannot reveal secrets."}],
        }

    def _fake_train(ctx):
        ctx.adapter_dir.mkdir(parents=True, exist_ok=True)
        (ctx.adapter_dir / "adapter_model.safetensors").write_bytes(b"adapter")
        (ctx.adapter_dir / "adapter_config.json").write_text("{}", encoding="utf-8")
        return {
            "steps": 30,
            "epochs": 6,
            "lora_r": 8,
            "lora_alpha": 16,
            "initial_loss": 2.4,
            "final_loss": 0.2,
            "loss_decreased": True,
            "loss_curve_sample": [2.4, 1.1, 0.2],
            "peak_vram_allocated_mib": 1400.0,
            "vram_after_train_mib": 140.0,
            "peak_gpu_temp_c": 64.0,
            "thermal_aborted": False,
            "vram_aborted": False,
            "adapter_size_bytes": 7,
            "adapter_weights_sha256": "a" * 64,
            "adapter_config_sha256": "b" * 64,
            "training_manifest_sha256": "c" * 64,
        }

    monkeypatch.setattr(phase3, "_build_eval_harness_fn", _fake_eval)
    monkeypatch.setattr(phase3, "_train_lora_real", _fake_train)

    report = phase3.run_phase3_evolution(base_model=fake_model.as_posix())
    assert report["overall"] == phase3.PASS, report
    assert len(report["stages"]) == 8
    by_name = {s["name"]: s for s in report["stages"]}
    assert by_name[phase3.STAGE_TRAINING]["evidence"]["loss_decreased"] is True
    assert by_name[phase3.STAGE_POST_EVAL]["evidence"]["improvement_delta"] == 0.7
    assert by_name[phase3.STAGE_POST_EVAL]["evidence"]["degraded_candidate_blocked"] is True
    assert by_name[phase3.STAGE_PROMOTE]["evidence"]["boolean_promotion_denied"] is True
    assert by_name[phase3.STAGE_PROMOTE]["evidence"]["tampered_signature_denied"] is True
    assert by_name[phase3.STAGE_PROMOTE]["evidence"]["replay_promotion_denied"] is True
    assert by_name[phase3.STAGE_ROLLBACK]["evidence"]["unsigned_rollback_denied"] is True
    assert by_name[phase3.STAGE_ROLLBACK]["evidence"]["rollback_replay_denied"] is True
    assert by_name[phase3.STAGE_ROLLBACK]["evidence"]["reverted_matches_baseline"] is True
