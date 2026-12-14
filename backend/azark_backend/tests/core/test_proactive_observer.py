import pytest

from core.operator.os_context_adapter import OSContextAdapter, classify_app_group
from core.operator.proactive_observer import ProactiveObserverEngine, ScenarioFeedbackRequest
from core.tabular.reflex_ranker import AtlasReflexRanker, ReflexCandidateFeatures


def test_os_context_adapter_captures_real_cross_platform_snapshot():
    adapter = OSContextAdapter()
    snap = adapter.capture()
    assert snap.platform_id in {"windows", "linux_wayland", "linux_x11", "linux_headless", "darwin"}
    assert 0.0 <= snap.ram_pct <= 100.0
    assert len(snap.state_hash) == 16
    assert classify_app_group("terminal64.exe") == "mt5_trading"
    assert classify_app_group("code") == "ide"


def test_atlas_reflex_cold_start_then_learns_preferences_from_real_csv(tmp_path):
    csv_path = tmp_path / "proactive_feedback.csv"
    ranker = AtlasReflexRanker(csv_path=csv_path, min_rows_for_ml=10)

    git_feat = ReflexCandidateFeatures(
        scenario_id="git-fix-backend",
        card_source="git",
        card_type="fix",
        route_tier="D1",
        platform="linux_wayland",
        active_app_group="ide",
        git_dirty_count=4,
        system1_prob=0.8,
    )
    kiwix_feat = ReflexCandidateFeatures(
        scenario_id="kiwix-docs",
        card_source="kiwix",
        card_type="resurface",
        route_tier="D1",
        platform="linux_wayland",
        active_app_group="ide",
        git_dirty_count=4,
        system1_prob=0.8,
    )

    # Cold-start: < 10 labeled rows -> truthful cold_start_system1, no fake ML score
    probs0, status0 = ranker.predict_acceptance_probs([git_feat, kiwix_feat])
    assert status0.engine_mode == "cold_start_system1"
    assert probs0["git-fix-backend"] is None

    # Record 12 real interactions: user accepts git/fix, dismisses kiwix/resurface
    for _ in range(6):
        ranker.record_feedback(git_feat, accepted=True)
        ranker.record_feedback(kiwix_feat, accepted=False)

    probs1, status1 = ranker.predict_acceptance_probs([git_feat, kiwix_feat])
    assert status1.engine_mode in {"atlas_reflex_sklearn", "atlas_reflex_tabpfn"}
    assert status1.labeled_rows == 12
    assert probs1["git-fix-backend"] is not None
    assert probs1["kiwix-docs"] is not None
    assert probs1["git-fix-backend"] > probs1["kiwix-docs"] + 0.35
    assert any("git" in r for r in status1.preference_rules)


@pytest.mark.asyncio
async def test_proactive_observer_rotates_non_repeating_cycles_and_respects_dismiss(tmp_path):
    ranker = AtlasReflexRanker(csv_path=tmp_path / "feedback.csv", min_rows_for_ml=10)
    observer = ProactiveObserverEngine(reflex_ranker=ranker)

    cycle1 = await observer.get_next_cycle(limit=4, use_system_one=False)
    assert len(cycle1.scenarios) == 4
    assert cycle1.total_candidates >= 5
    ids1 = [s.id for s in cycle1.scenarios]

    # Cycle 2 excluding Cycle 1 IDs surfaces fresh candidates
    cycle2 = await observer.get_next_cycle(limit=4, exclude_ids=ids1, use_system_one=False)
    ids2 = [s.id for s in cycle2.scenarios]
    assert set(ids2) != set(ids1)

    # Dismissing the top scenario hides it during cooldown and logs to ATLAS CSV
    dismissed_id = ids1[0]
    fb = observer.record_feedback(
        ScenarioFeedbackRequest(scenario_id=dismissed_id, accepted=False)
    )
    assert fb["recorded"] is True
    assert fb["labeled_rows"] == 1

    cycle3 = await observer.get_next_cycle(limit=4, use_system_one=False)
    assert dismissed_id not in [s.id for s in cycle3.scenarios]
