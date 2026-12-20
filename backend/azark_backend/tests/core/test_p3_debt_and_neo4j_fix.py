"""Regression coverage for Neo4j temporal decoding and Section 5 contracts."""

from __future__ import annotations

import ast
import inspect
from datetime import UTC, date, datetime, time, timedelta, timezone
from pathlib import Path
from textwrap import dedent
from types import SimpleNamespace

import pytest
from core.learning import schemas
from core.learning.ci_feedback import PersistentLearningRepository, record_ci_outcome
from core.learning.compound import CompoundEngine
from core.learning.schemas import LearningArtifact, LearningState, LearningType
from core.memory.bitemporal_graph import BiTemporalGraphStore, Neo4jFactBackend
from core.operator.mission_runner import AutonomousMissionRunner


def _fact_properties(**overrides):
    values = {
        "fact_id": "neo4j-native-temporal",
        "subject": "subject",
        "predicate": "predicate",
        "object_value": "value",
        "valid_from": datetime(2024, 1, 2, tzinfo=UTC),
        "invalid_at": None,
        "created_at": datetime(2025, 6, 7, tzinfo=UTC),
        "expired_at": None,
        "source_origin": "unit-test",
        "trust_tier": "UNTRUSTED_EXTERNAL",
        "owner_id": "owner",
        "project_scope": "project",
        "data_class": "D1",
    }
    return {**values, **overrides}


def _query_single_fact(properties: dict) -> list:
    driver = SimpleNamespace(
        execute_query=lambda _query, _parameters: ([{"fact": properties}], None, None)
    )
    store = BiTemporalGraphStore(Neo4jFactBackend(driver))
    return store.query_facts(
        project_scope="project",
        as_of=datetime(2026, 1, 1, tzinfo=UTC),
        system_as_of=datetime(2026, 1, 1, tzinfo=UTC),
        subject="subject",
    )


@pytest.mark.parametrize(
    ("native_datetime", "expected"),
    [
        (
            datetime(2025, 6, 7, 8, 9, 10, tzinfo=timezone(timedelta(hours=3, minutes=30))),
            datetime(2025, 6, 7, 4, 39, 10, tzinfo=UTC),
        ),
        (
            datetime(2025, 6, 7, 8, 9, 10),
            datetime(2025, 6, 7, 8, 9, 10, tzinfo=UTC),
        ),
    ],
)
def test_neo4j_datetime_to_native_is_normalized_by_public_query(
    native_datetime: datetime,
    expected: datetime,
) -> None:
    values = _fact_properties(
        valid_from=SimpleNamespace(to_native=lambda: native_datetime),
        created_at=SimpleNamespace(to_native=lambda: native_datetime),
    )

    facts = _query_single_fact(values)

    assert len(facts) == 1
    assert facts[0].valid_from == expected
    assert facts[0].created_at == expected
    assert facts[0].valid_from.tzinfo is UTC


def test_neo4j_date_and_time_values_become_python_datetimes() -> None:
    values = _fact_properties(
        valid_from=SimpleNamespace(to_native=lambda: date(2024, 1, 2)),
        invalid_at=SimpleNamespace(to_native=lambda: time(3, 4, 5)),
        created_at=SimpleNamespace(
            to_native=lambda: datetime(2025, 6, 7, 8, 9, 10, tzinfo=UTC)
        ),
        expired_at=SimpleNamespace(to_native=lambda: date(2026, 1, 1)),
    )

    facts = _query_single_fact(values)

    assert len(facts) == 1
    fact = facts[0]
    assert fact.valid_from == datetime(2024, 1, 2, tzinfo=UTC)
    assert fact.invalid_at == datetime(1970, 1, 1, 3, 4, 5, tzinfo=UTC)
    assert fact.created_at == datetime(2025, 6, 7, 8, 9, 10, tzinfo=UTC)
    assert fact.expired_at == datetime(2026, 1, 1, tzinfo=UTC)
    assert all(
        isinstance(value, datetime) and value.tzinfo is UTC
        for value in (fact.valid_from, fact.invalid_at, fact.created_at, fact.expired_at)
    )


def test_learning_schema_has_one_canonical_definition_per_public_type() -> None:
    source = Path(schemas.__file__).read_text(encoding="utf-8")
    parsed = ast.parse(source)
    definitions = [
        node.name
        for node in ast.walk(parsed)
        if isinstance(node, ast.ClassDef)
        and node.name in {"LearningType", "LearningState", "LearningArtifact"}
    ]

    assert definitions.count("LearningType") == 1
    assert definitions.count("LearningState") == 1
    assert definitions.count("LearningArtifact") == 1


@pytest.mark.asyncio
async def test_ci_feedback_repository_matches_compound_engine_contract(
    tmp_path: Path,
) -> None:
    store_path = tmp_path / "learning.json"
    repository = PersistentLearningRepository(store_path)
    result = record_ci_outcome(
        exit_code=0,
        pytest_log_path=str(tmp_path / "missing-test-log"),
        branch="test-branch",
        duration_sec="1.0",
        suites_count=1,
        passed_count=1,
        store_path=store_path,
    )
    assert isinstance(result, LearningArtifact)
    assert result.type is LearningType.RULE
    assert result.validation_status is LearningState.PENDING_VALIDATION
    assert await repository.get_active_knowledge(LearningType.RULE) == []

    active = repository.approve_artifact(
        result.id,
        expected_version=result.version,
        reviewer="owner",
        reason="Verified in regression test.",
    )
    engine = CompoundEngine(repository)

    loaded = await engine._load_active_artifacts()

    assert loaded == [active]
    assert loaded[0].validation_status is LearningState.ACTIVE


def test_mission_runner_commit_context_keeps_fail_closed_founder_chain() -> None:
    source = dedent(inspect.getsource(AutonomousMissionRunner._execute_mission_unlocked))
    parsed = ast.parse(source)
    names = {node.id for node in ast.walk(parsed) if isinstance(node, ast.Name)}
    attributes = {
        node.attr for node in ast.walk(parsed) if isinstance(node, ast.Attribute)
    }

    assert "commit_ctx" in names
    assert "verify_chained_commit_grant" in attributes
    assert "verify_and_consume" in attributes
    assert "approval_grant_id" in attributes
    assert "registry" in attributes
