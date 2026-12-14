"""
Phase 6 Memory/Context Optimization, Evaluation & Reliability Regression Suite:
Verifies all 4 acceptance criteria from Section 8 (Phase 6) of the Roadmap:
1. One canonical memory authority remains (UnifiedContextResolver over AZARK Memory,
   Nomad, Kiwix, and Code Knowledge).
2. Every retrieved item carries source/provenance, timestamp, sensitivity, and confidence
   metadata with progressive loading (L0 / L1 / L2).
3. Memory updates are attributable to task_id/agent_id and reversible via rollback.
4. Regression coverage for retrieval relevance, stale facts, conflicting memories,
   offline search, and restart recovery.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.memory.context_resolver import ContextDepth, UnifiedContextResolver
from core.memory.promoter import ControlledMemoryPromoter
from core.operator.journal import OperatorTaskJournal
from core.operator.models import OperatorTaskRecord, OperatorTaskState


@pytest.mark.asyncio
async def test_p6_criterion_1_and_2_canonical_resolver_provenance_and_progressive_loading(tmp_path: Path):
    kb = MagicMock()
    kb.query = AsyncMock(
        return_value=[
            {
                "source": "docs/architecture/policy.md",
                "section_path": "PolicyGate Authority",
                "score": 0.91,
                "confidence": 0.93,
                "timestamp": "2026-11-19T08:00:00+00:00",
                "sensitivity": "internal",
                "text": "PolicyGate remains the sole deterministic authority for tool authorization across all agents.",
            }
        ]
    )

    nomad = MagicMock()
    nomad.search = AsyncMock(
        return_value=[
            {
                "source_id": "nomad:fedora-cuda-note",
                "title": "Fedora CUDA Baseline",
                "score": 0.85,
                "confidence": 0.87,
                "timestamp": "2026-11-19T08:05:00+00:00",
                "sensitivity": "public_reference",
                "excerpt": "Verify nvidia-smi and single AirLLM GPU worker before running multi-step tasks.",
            }
        ]
    )

    promoter = ControlledMemoryPromoter(kb=kb, ledger_path=tmp_path / "ledger.json")
    resolver = UnifiedContextResolver(
        kb=kb,
        promoter=promoter,
        nomad_client=nomad,
    )

    pkg_l0 = await resolver.resolve(
        "PolicyGate Fedora CUDA",
        depth=ContextDepth.L0,
        include_kiwix=False,
        include_code=False,
        include_graph=False,
    )
    pkg_l2 = await resolver.resolve(
        "PolicyGate Fedora CUDA",
        depth=ContextDepth.L2,
        include_kiwix=False,
        include_code=False,
        include_graph=False,
    )

    assert pkg_l0.retrieval_status == "grounded"
    assert len(pkg_l0.items) == 2

    # Every retrieved item carries full provenance metadata
    for item in pkg_l0.items:
        assert item.source_tier in {"qdrant_personal", "nomad_knowledge"}
        assert item.source_id
        assert item.timestamp
        assert item.sensitivity in {"internal", "public_reference"}
        assert 0.0 < item.confidence <= 1.0

    # Progressive loading: L0 summary is strictly more compact than L2 expanded context
    assert len(pkg_l0.l0_summary) < len(pkg_l2.l2_context_block)
    assert pkg_l0.estimated_tokens < pkg_l2.estimated_tokens


@pytest.mark.asyncio
async def test_p6_criterion_3_attributable_and_reversible_memory_promotion(tmp_path: Path):
    kb = MagicMock()
    kb.query = AsyncMock(return_value=[])
    promoter = ControlledMemoryPromoter(kb=kb, ledger_path=tmp_path / "promo_ledger.json")
    resolver = UnifiedContextResolver(kb=kb, promoter=promoter)

    # 1. Promote memory attributed to a specific task_id and agent_id
    rec = await promoter.promote(
        subject="AirLLM Queue Bound",
        content="Maximum waiting queue size on RTX 2050 baseline is 5 jobs.",
        target_tier="EPISODIC_FACT",
        source_type="operator_verified",
        source_ref="op-task-991",
        sensitivity="internal",
        promoted_by="code_builder_agent",
        task_id="op-task-991",
        agent_id="code_builder_agent",
    )
    assert rec.task_id == "op-task-991"
    assert rec.agent_id == "code_builder_agent"
    assert rec.status == "ACTIVE"

    # 2. Active promoted memory is retrieved offline via UnifiedContextResolver
    grounded = await resolver.resolve(
        "AirLLM Queue Bound",
        include_kiwix=False,
        include_code=False,
        include_graph=False,
        include_nomad=False,
    )
    assert grounded.retrieval_status == "grounded"
    assert any(rec.promotion_id in it.source_id for it in grounded.items)

    # 3. Rollback reverses the promotion and excludes it from subsequent retrieval
    rolled = await promoter.rollback(rec.promotion_id, reason="Superseded by benchmark v2")
    assert rolled.status == "ROLLED_BACK"

    after_rollback = await resolver.resolve(
        "AirLLM Queue Bound",
        include_kiwix=False,
        include_code=False,
        include_graph=False,
        include_nomad=False,
    )
    assert not any(rec.promotion_id in it.source_id for it in after_rollback.items)


@pytest.mark.asyncio
async def test_p6_criterion_4_stale_facts_conflicting_memories_and_restart_recovery(tmp_path: Path):
    kb = MagicMock()
    kb.query = AsyncMock(
        return_value=[
            # Stale fact that must be filtered out
            {
                "source": "legacy_note",
                "section_path": "Legacy Runtime",
                "score": 0.95,
                "confidence": 0.95,
                "timestamp": "2026-01-01T00:00:00+00:00",
                "is_stale": True,
                "text": "Use Ollama on port 11434.",
            },
            # Two conflicting memories on the same subject ("GPU Worker Limit"): newer one must win
            {
                "source": "doc_old",
                "section_path": "GPU Worker Limit",
                "score": 0.85,
                "confidence": 0.85,
                "timestamp": "2026-05-01T10:00:00+00:00",
                "text": "Allow 2 concurrent GPU workers.",
            },
            {
                "source": "doc_new",
                "section_path": "GPU Worker Limit",
                "score": 0.90,
                "confidence": 0.92,
                "timestamp": "2026-11-19T09:00:00+00:00",
                "text": "Enforce strictly 1 active GPU worker at a time on RTX 2050.",
            },
        ]
    )

    promoter = ControlledMemoryPromoter(kb=kb, ledger_path=tmp_path / "conflict_ledger.json")
    resolver = UnifiedContextResolver(kb=kb, promoter=promoter)

    pkg = await resolver.resolve(
        "GPU Worker Limit",
        include_kiwix=False,
        include_code=False,
        include_graph=False,
        include_nomad=False,
    )
    assert pkg.stale_filtered_count == 1
    assert len(pkg.conflicts_detected) == 1
    assert len(pkg.items) == 1
    assert pkg.items[0].source_id == "doc_new"
    assert "strictly 1 active GPU worker" in pkg.items[0].excerpt

    # Verify service restart recovery marks interrupted tasks explicitly in OperatorTaskJournal
    journal = OperatorTaskJournal()
    rec = OperatorTaskRecord(
        session_id="sess-restart",
        instruction="Inspect repository status",
        state=OperatorTaskState.VERIFYING,
    )
    await journal.save(rec)
    recovered_count = await journal.recover_after_restart()
    assert recovered_count == 1
    updated_rec = await journal.get_task(rec.task_id)
    assert updated_rec is not None
    assert updated_rec.state == OperatorTaskState.INTERRUPTED
