from pathlib import Path

import pytest

from core.learning.ci_feedback import PersistentLearningRepository, record_ci_outcome
from core.learning.compound import CompoundEngine
from core.learning.schemas import LearningState, LearningType


@pytest.mark.asyncio
async def test_ci_feedback_is_approved_and_retrieved_by_compound_engine(tmp_path: Path):
    store_path = tmp_path / "learning-artifacts.json"
    failed_log = tmp_path / "failed-pytest.log"
    failed_log.write_text(
        "FAILED tests/test_sample.py::test_example - AssertionError\n",
        encoding="utf-8",
    )
    repository = PersistentLearningRepository(store_path)
    failed = record_ci_outcome(
        exit_code=1,
        pytest_log_path=str(failed_log),
        branch="azark/learning-test",
        duration_sec="1.2",
        suites_count=1,
        passed_count=0,
        store_path=store_path,
    )
    passed = record_ci_outcome(
        exit_code=0,
        pytest_log_path=str(tmp_path / "missing-pytest.log"),
        branch="azark/learning-test",
        duration_sec="2.4",
        suites_count=1,
        passed_count=4,
        store_path=store_path,
    )

    assert failed.type is LearningType.ANTI_PATTERN
    assert passed.type is LearningType.RULE
    assert failed.state is LearningState.PENDING_VALIDATION
    assert passed.source_execution_trace_id == passed.source_execution_trace

    for artifact in (failed, passed):
        repository.approve_artifact(
            artifact.id,
            expected_version=1,
            reviewer="founder",
            reason="CI evidence reviewed.",
        )

    guidelines = await CompoundEngine(repository).generate_dynamic_guidelines()
    assert "STRICT RULES" in guidelines
    assert "Verified stable baseline" in guidelines
    assert "ANTI-PATTERNS" in guidelines
    assert "Regression detected" in guidelines
