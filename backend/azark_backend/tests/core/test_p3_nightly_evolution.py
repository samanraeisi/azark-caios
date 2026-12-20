"""Offline Phase-3 tests for the nightly evolution consolidation engine.

100% offline: traces are fabricated in-memory, consolidation is an
injectable fake seam, stores live in ``tmp_path`` or in memory, and no
live skill/playbook file is ever installed by a nightly cycle.  Approval
only flips stored proposal status after SHA-256 verification.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from core.evolution import (
    EpisodicTrace,
    EvolutionProposal,
    NightlyCycleReport,
    NightlyEvolutionPipeline,
)
from core.evolution.evaluator import EvolutionEvalGate
from core.evolution.models import ProposalTamperError
from core.evolution.pipeline import FileProposalStore, InMemoryProposalStore
from pydantic import ValidationError


def _trace(
    trace_id: str,
    *,
    domain: str = "redesign",
    intent: str = "polish hierarchy",
    outcome: str = "success",
    lessons: list[str] | None = None,
    sensitivity: str = "PUBLIC",
) -> EpisodicTrace:
    return EpisodicTrace(
        trace_id=trace_id,
        domain=domain,
        intent=intent,
        outcome=outcome,  # type: ignore[arg-type]
        tool_calls=[{"name": "inspect_slice"}],
        latency_ms=12.5,
        tokens_used=120,
        lessons=list(lessons or ["Use OKLCH design tokens consistently."]),
        sensitivity=sensitivity,  # type: ignore[arg-type]
    )


def _candidate(
    proposal_id: str = "prop-1",
    *,
    evidence: list[str] | None = None,
    **overrides: object,
) -> dict:
    data: dict = {
        "proposal_id": proposal_id,
        "kind": "memory_consolidation",
        "title": "Prefer design-token hierarchy",
        "summary": "Consolidate traces showing token-based hierarchy works.",
        "diff_payload": {"lessons": ["Use OKLCH design tokens consistently."]},
        "evidence_trace_ids": list(evidence or ["t1"]),
        "risk_tier": 2,
    }
    data.update(overrides)
    return data


def _pipe_with_pending(tmp_path: Path | None = None, **pipeline_kwargs: object):
    traces = [_trace("t1")]
    pipe = NightlyEvolutionPipeline(
        trace_source=traces,
        consolidator_fn=lambda _traces: [_candidate("prop-pending")],
        **pipeline_kwargs,  # type: ignore[arg-type]
    )
    report = pipe.run_cycle("cycle-pending")
    assert report.proposals_created == 1
    pending = pipe.pending_proposals()
    assert len(pending) == 1
    return pipe, pending[0]


# --------------------------------------------------------------------- models


def test_models_normalize_and_validate() -> None:
    trace = _trace("t-low", sensitivity="secret", outcome="FAILURE")
    assert trace.sensitivity == "SECRET"
    assert trace.is_secret is True
    assert trace.outcome == "failure"

    with pytest.raises(ValidationError):
        _trace("t-bad", outcome="exploded")

    left = EvolutionProposal(**_candidate("prop-hash"))
    right = EvolutionProposal(**_candidate("prop-hash"))
    assert left.compute_content_sha256() == right.compute_content_sha256()
    changed = EvolutionProposal(
        **_candidate("prop-hash", diff_payload={"lessons": ["different"]})
    )
    assert changed.compute_content_sha256() != left.compute_content_sha256()
    # Lifecycle status is excluded from the reviewed-content hash.
    approved_view = left.model_copy(deep=True)
    approved_view.status = "APPROVED"
    assert approved_view.compute_content_sha256() == left.compute_content_sha256()

    report = NightlyCycleReport(cycle_id="c-models")
    assert report.status == "RUNNING"
    assert report.proposals_created == 0
    assert report.budget_exhausted is False


def test_legacy_v15_evolution_proposal_still_importable() -> None:
    # The Phase-3 model must coexist with the legacy v1.5 proposal class.
    from core.evolution.models import EvolutionProposal as P3Proposal
    from core.evolution.nightly_pipeline import EvolutionProposal as LegacyProposal
    from core.evolution.nightly_pipeline import NightlyPipeline

    assert LegacyProposal is not P3Proposal
    assert hasattr(NightlyPipeline, "run")


# ------------------------------------------------------------------------ gate


def test_eval_gate_passes_at_or_above_threshold() -> None:
    gate = EvolutionEvalGate(
        [{"name": "a", "score": 1.0}, {"name": "b", "passed": True}],
        baseline_rate=0.99,
    )
    proposal = EvolutionProposal(**_candidate("prop-gate-pass"))
    report = gate.evaluate(proposal, [_trace("t1")])
    assert report.passed is True
    assert report.pass_rate == 1.0
    assert report.baseline_rate == 0.99
    assert report.regressions == []


def test_eval_gate_blocks_below_97_percent_and_below_baseline() -> None:
    gate = EvolutionEvalGate(
        [
            {"name": "hierarchy", "score": 0.90},
            {"name": "contrast", "score": 0.95},
        ]
    )
    proposal = EvolutionProposal(**_candidate("prop-gate-low"))
    report = gate.evaluate(proposal, [_trace("t1")])
    assert report.passed is False
    assert report.pass_rate == pytest.approx(0.925)
    assert report.pass_rate < 0.97
    assert any("pass_rate_below_min" in item for item in report.regressions)

    paired = EvolutionEvalGate(
        [{"name": "hierarchy", "candidate_score": 0.96, "baseline_score": 0.99}]
    )
    paired_report = paired.evaluate(proposal, [_trace("t1")])
    assert paired_report.passed is False
    assert paired_report.baseline_rate == pytest.approx(0.99)
    assert any(
        "benchmark_regression:hierarchy" in item for item in paired_report.regressions
    )


def test_eval_gate_blocks_secret_traces_and_pii_markers() -> None:
    gate = EvolutionEvalGate()
    secret_trace = _trace("t-secret", sensitivity="SECRET", lessons=["hidden lesson"])
    secret_proposal = EvolutionProposal(
        **_candidate("prop-secret", evidence=["t-secret"])
    )
    secret_report = gate.evaluate(secret_proposal, [secret_trace])
    assert secret_report.passed is False
    assert "secret_source_trace_present" in secret_report.regressions
    assert "proposal_references_secret_trace" in secret_report.regressions

    pii_proposal = EvolutionProposal(
        **_candidate(
            "prop-pii",
            summary="Contact owner@example.com about the hierarchy change.",
        )
    )
    pii_report = gate.evaluate(pii_proposal, [_trace("t1")])
    assert pii_report.passed is False
    assert "pii_marker_detected" in pii_report.regressions

    secret_marker = EvolutionProposal(
        **_candidate(
            "prop-marker",
            diff_payload={"lessons": ["api_key=sk-live-1234567890"]},
        )
    )
    marker_report = gate.evaluate(secret_marker, [_trace("t1")])
    assert marker_report.passed is False
    assert "secret_marker_detected" in marker_report.regressions


# -------------------------------------------------------------- pipeline flows


def test_end_to_end_cycle_parks_pending_and_never_mutates_live_files(
    tmp_path: Path,
) -> None:
    live_dir = tmp_path / "live-catalog"
    live_dir.mkdir()
    live_skill = live_dir / "SKILL.md"
    live_skill.write_text(
        "# Live skill (must never be touched nightly)\n", encoding="utf-8"
    )

    traces = [
        _trace("t1", lessons=["Use OKLCH tokens."]),
        _trace("t2", lessons=["Preserve Props contracts."]),
        _trace(
            "t3",
            domain="docs",
            intent="clarify review",
            lessons=["State the hierarchy change explicitly."],
        ),
    ]
    pipe = NightlyEvolutionPipeline(trace_source=traces)
    report = pipe.run_cycle("cycle-e2e")

    assert report.status == "COMPLETED"
    assert report.traces_scanned == 3
    assert report.traces_skipped_sensitive == 0
    assert report.proposals_created == 2
    assert report.proposals_blocked_by_eval == 0
    assert report.budget_exhausted is False
    assert report.finished_at is not None

    pending = pipe.pending_proposals()
    assert len(pending) == 2
    assert all(item.status == "PENDING_OWNER_APPROVAL" for item in pending)
    assert all(item.content_sha256 for item in pending)
    assert all(item.verify_content_hash() for item in pending)
    assert sorted(item.evidence_trace_ids for item in pending) == [
        ["t1", "t2"],
        ["t3"],
    ]
    assert live_skill.read_text(encoding="utf-8") == (
        "# Live skill (must never be touched nightly)\n"
    )

    # Even explicit approval only marks the stored proposal; live stays put.
    first = pending[0]
    approved = pipe.approve_proposal(
        first.proposal_id,
        owner_id="owner-1",
        reason="reviewed the consolidated lessons",
        expected_sha256=first.content_sha256,
    )
    assert approved.status == "APPROVED"
    assert approved.reviewed_by == "owner-1"
    assert live_skill.read_text(encoding="utf-8") == (
        "# Live skill (must never be touched nightly)\n"
    )
    assert [p.name for p in live_dir.iterdir()] == ["SKILL.md"]


def test_secret_traces_excluded_fail_closed_before_consolidation() -> None:
    received: list[list[str]] = []

    def consolidator(traces: list[EpisodicTrace]) -> list[dict]:
        received.append([trace.trace_id for trace in traces])
        return [_candidate("prop-after-secret-filter")]

    traces = [
        _trace("t1"),
        _trace("t-secret", sensitivity="SECRET", lessons=["never consolidate this"]),
    ]
    pipe = NightlyEvolutionPipeline(trace_source=traces, consolidator_fn=consolidator)
    report = pipe.run_cycle("cycle-secret-filter")

    assert received == [["t1"]]
    assert report.traces_scanned == 2
    assert report.traces_skipped_sensitive == 1
    assert report.proposals_created == 1
    pending = pipe.pending_proposals()
    # Candidate evidence was repaired to the filtered set by the pipeline.
    assert pending[0].evidence_trace_ids == ["t1"]


def test_eval_gate_blocks_regressing_proposal_in_pipeline() -> None:
    gate = EvolutionEvalGate(
        [{"name": "a", "score": 0.90}, {"name": "b", "score": 0.95}]
    )
    pipe = NightlyEvolutionPipeline(
        trace_source=[_trace("t1")],
        consolidator_fn=lambda _traces: [_candidate("prop-regresses")],
        eval_gate=gate,
    )
    report = pipe.run_cycle("cycle-blocked")

    assert report.proposals_created == 0
    assert report.proposals_blocked_by_eval >= 1
    assert pipe.pending_proposals() == []
    assert pipe.list_proposals() == []


def test_safety_marker_proposal_blocked_in_pipeline() -> None:
    pipe = NightlyEvolutionPipeline(
        trace_source=[_trace("t1")],
        consolidator_fn=lambda _traces: [
            _candidate(
                "prop-unsafe",
                diff_payload={"lessons": ["password=hunter2-is-a-marker"]},
            )
        ],
    )
    report = pipe.run_cycle("cycle-safety-blocked")
    assert report.proposals_created == 0
    assert report.proposals_blocked_by_eval >= 1
    assert pipe.list_proposals() == []


def test_trace_budget_cap_halts_cleanly() -> None:
    traces = [_trace(f"t{index}") for index in range(1, 5)]
    pipe = NightlyEvolutionPipeline(trace_source=traces, max_traces_per_cycle=2)
    report = pipe.run_cycle("cycle-trace-budget")

    assert report.budget_exhausted is True
    assert report.status == "BUDGET_EXHAUSTED"
    assert report.traces_scanned == 2
    pending = pipe.pending_proposals()
    assert pending
    assert pending[0].evidence_trace_ids == ["t1", "t2"]


def test_proposal_budget_cap_halts_cleanly() -> None:
    def consolidator(_traces: list[EpisodicTrace]) -> list[dict]:
        return [_candidate(f"prop-cap-{index}") for index in range(4)]

    pipe = NightlyEvolutionPipeline(
        trace_source=[_trace("t1")],
        consolidator_fn=consolidator,
        max_proposals_per_cycle=2,
    )
    report = pipe.run_cycle("cycle-proposal-budget")

    assert report.budget_exhausted is True
    assert report.status == "BUDGET_EXHAUSTED"
    assert report.proposals_created == 2
    assert [item.proposal_id for item in pipe.pending_proposals()] == [
        "prop-cap-0",
        "prop-cap-1",
    ]


def test_zero_runtime_budget_halts_before_consolidation() -> None:
    calls: list[int] = []

    def consolidator(_traces: list[EpisodicTrace]) -> list[dict]:
        calls.append(1)
        return [_candidate("prop-never")]

    pipe = NightlyEvolutionPipeline(
        trace_source=[_trace("t1")],
        consolidator_fn=consolidator,
        max_runtime_seconds=0,
    )
    report = pipe.run_cycle("cycle-runtime-budget")

    assert report.budget_exhausted is True
    assert report.status == "BUDGET_EXHAUSTED"
    assert report.traces_scanned == 0
    assert report.proposals_created == 0
    assert calls == []


def test_idempotent_rerun_same_cycle_does_not_duplicate() -> None:
    calls: list[int] = []

    def consolidator(_traces: list[EpisodicTrace]) -> list[dict]:
        calls.append(1)
        return [_candidate("prop-once")]

    pipe = NightlyEvolutionPipeline(
        trace_source=[_trace("t1")], consolidator_fn=consolidator
    )
    first = pipe.run_cycle("cycle-idempotent")
    second = pipe.run_cycle("cycle-idempotent")

    assert first.proposals_created == 1
    assert second.proposals_created == 0
    assert calls == [1]
    assert len(pipe.pending_proposals()) == 1
    assert pipe.pending_proposals()[0].proposal_id == "prop-once"


def test_idempotency_and_persistence_across_file_store_instances(
    tmp_path: Path,
) -> None:
    store_path = tmp_path / "proposals.json"
    calls: list[int] = []

    def consolidator(_traces: list[EpisodicTrace]) -> list[dict]:
        calls.append(1)
        return [_candidate("prop-file")]

    first_pipe = NightlyEvolutionPipeline(
        trace_source=[_trace("t1")],
        consolidator_fn=consolidator,
        proposal_store=store_path,
    )
    assert first_pipe.run_cycle("cycle-file").proposals_created == 1

    second_pipe = NightlyEvolutionPipeline(
        trace_source=[_trace("t1")],
        consolidator_fn=consolidator,
        proposal_store=FileProposalStore(store_path),
    )
    assert [item.proposal_id for item in second_pipe.pending_proposals()] == [
        "prop-file"
    ]
    rerun = second_pipe.run_cycle("cycle-file")
    assert rerun.proposals_created == 0
    assert calls == [1]
    assert len(second_pipe.pending_proposals()) == 1

    final = second_pipe.pending_proposals()[0]
    approved = second_pipe.approve_proposal(
        final.proposal_id,
        owner_id="owner-file",
        reason="persisted proposal reviewed",
        expected_sha256=final.content_sha256,
    )
    assert approved.status == "APPROVED"
    stored = json.loads(store_path.read_text(encoding="utf-8"))
    assert stored["proposals"]["prop-file"]["status"] == "APPROVED"


def test_tampered_stored_payload_fails_approve_on_sha_mismatch(
    tmp_path: Path,
) -> None:
    store_path = tmp_path / "tamper-store.json"
    pipe = NightlyEvolutionPipeline(
        trace_source=[_trace("t1")],
        consolidator_fn=lambda _traces: [_candidate("prop-tamper")],
        proposal_store=store_path,
    )
    assert pipe.run_cycle("cycle-tamper").proposals_created == 1
    original_hash = pipe.pending_proposals()[0].content_sha256

    data = json.loads(store_path.read_text(encoding="utf-8"))
    data["proposals"]["prop-tamper"]["diff_payload"]["lessons"] = ["usurped lesson"]
    store_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    with pytest.raises(ProposalTamperError):
        pipe.approve_proposal(
            "prop-tamper",
            owner_id="owner-1",
            reason="trying to approve tampered content",
            expected_sha256=original_hash,
        )
    with pytest.raises(ValueError):
        pipe.approve_proposal(
            "prop-tamper",
            owner_id="owner-1",
            reason="internal hash check also fails",
            expected_sha256=original_hash,
        )
    after = json.loads(store_path.read_text(encoding="utf-8"))
    assert after["proposals"]["prop-tamper"]["status"] == "PENDING_OWNER_APPROVAL"


def test_approve_reject_owner_guards_and_hash_checks() -> None:
    pipe, pending = _pipe_with_pending()

    with pytest.raises(ProposalTamperError):
        pipe.approve_proposal(
            pending.proposal_id,
            owner_id="owner-1",
            reason="wrong hash presented",
            expected_sha256="0" * 64,
        )
    assert pipe.get_proposal(pending.proposal_id).status == ("PENDING_OWNER_APPROVAL")

    with pytest.raises(ValueError):
        pipe.approve_proposal(
            pending.proposal_id,
            owner_id="",
            reason="no owner",
            expected_sha256=pending.content_sha256,
        )
    with pytest.raises(ValueError):
        pipe.approve_proposal(
            pending.proposal_id,
            owner_id="owner-1",
            reason="",
            expected_sha256=pending.content_sha256,
        )

    rejected = pipe.reject_proposal(
        pending.proposal_id, owner_id="owner-2", reason="needs rework"
    )
    assert rejected.status == "REJECTED"
    assert rejected.reviewed_by == "owner-2"
    assert rejected.review_reason == "needs rework"

    with pytest.raises(ValueError):
        pipe.approve_proposal(
            pending.proposal_id,
            owner_id="owner-1",
            reason="too late",
            expected_sha256=pending.content_sha256,
        )


def test_approve_without_expected_hash_still_verifies_stored_hash() -> None:
    pipe, pending = _pipe_with_pending()
    approved = pipe.approve_proposal(
        pending.proposal_id, owner_id="owner-1", reason="reviewed offline"
    )
    assert approved.status == "APPROVED"


def test_empty_trace_cycle_completes_with_no_proposals() -> None:
    pipe = NightlyEvolutionPipeline(
        trace_source=[], proposal_store=InMemoryProposalStore()
    )
    report = pipe.run_cycle("cycle-empty")
    assert report.status == "COMPLETED"
    assert report.traces_scanned == 0
    assert report.proposals_created == 0
    assert pipe.list_proposals() == []


def test_callable_trace_source_and_cycle_aliases() -> None:
    pipe = NightlyEvolutionPipeline(
        trace_source=lambda: [_trace("t-callable")],
        consolidator_fn=lambda _traces: [
            _candidate("prop-callable", evidence=["t-callable"])
        ],
    )
    report = pipe.run_nightly_cycle("cycle-callable")
    assert report.proposals_created == 1
    assert pipe.pending_proposals()[0].evidence_trace_ids == ["t-callable"]
