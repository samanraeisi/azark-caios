"""Offline persistence tests for bi-temporal memory backends (audit P2 #4.5).

Proves SQLite restart survival with point-in-time reconstruction, real
parameterized Cypher execution against a mock Neo4j driver, fail-closed
explicit Neo4j factory selection, and truthful V2DefenseRuntime status.
No live Neo4j/Docker/network is touched.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List

import pytest

from core.memory.bitemporal_graph import (
    BiTemporalFact,
    BiTemporalGraphStore,
    InMemoryFactBackend,
    Neo4jFactBackend,
    SQLiteFactBackend,
    create_bitemporal_store,
)
from core.runtime.v2_wiring import V2DefenseRuntime
from core.skills.loader import SkillRegistry

T0 = datetime(2026, 1, 1, tzinfo=UTC)
T1 = T0 + timedelta(days=10)


def _fact(
    object_value: str,
    *,
    valid_from: datetime,
    created_at: datetime | None = None,
    subject: str = "service",
    predicate: str = "database",
    project_scope: str = "architecture",
) -> BiTemporalFact:
    return BiTemporalFact(
        subject=subject,
        predicate=predicate,
        object_value=object_value,
        valid_from=valid_from,
        created_at=created_at or valid_from,
        source_origin="owner",
        trust_tier="OWNER_VERIFIED",
        owner_id="owner-1",
        project_scope=project_scope,
    )


# -- SQLite restart round-trip ----------------------------------------------------


def test_sqlite_backend_survives_restart_with_temporal_reconstruction(tmp_path: Path) -> None:
    db_path = tmp_path / "bitemporal_facts.sqlite3"
    store = BiTemporalGraphStore(SQLiteFactBackend(db_path))
    assert store.backend_mode == "sqlite"
    assert store.is_persistent is True

    store.insert_fact(_fact("postgres", valid_from=T0))
    store.insert_fact(_fact("neo4j", valid_from=T1))
    store.close()

    # Brand-new store instance on the same file (simulated process restart).
    reopened = BiTemporalGraphStore(SQLiteFactBackend(db_path))
    try:
        assert reopened.backend_mode == "sqlite"
        assert reopened.is_persistent is True

        current = reopened.query_facts(
            project_scope="architecture",
            as_of=T1 + timedelta(days=1),
            system_as_of=T1 + timedelta(days=1),
        )
        assert [fact.object_value for fact in current] == ["neo4j"]

        historic = reopened.query_facts(
            project_scope="architecture",
            as_of=T0 + timedelta(days=1),
            system_as_of=T0 + timedelta(days=5),
        )
        assert [fact.object_value for fact in historic] == ["postgres"]

        history = reopened.all_facts(project_scope="architecture")
        assert len(history) == 2
        assert history[0].object_value == "postgres"
        assert history[0].invalid_at == T1
        assert history[0].expired_at == T1
        assert history[1].object_value == "neo4j"
        assert history[1].invalid_at is None
    finally:
        reopened.close()


def test_sqlite_factory_modes_and_auto_memory_fallback(tmp_path: Path) -> None:
    sqlite_store = create_bitemporal_store("sqlite", sqlite_path=tmp_path / "factory.sqlite3")
    try:
        assert sqlite_store.backend_mode == "sqlite"
        assert sqlite_store.is_persistent is True
        sqlite_store.insert_fact(_fact("postgres", valid_from=T0))
    finally:
        sqlite_store.close()

    auto_sqlite = create_bitemporal_store(
        env={"AZARK_BITEMPORAL_SQLITE_PATH": str(tmp_path / "auto.sqlite3")}
    )
    try:
        assert auto_sqlite.backend_mode == "sqlite"
        assert auto_sqlite.is_persistent is True
    finally:
        auto_sqlite.close()

    memory_store = create_bitemporal_store("memory")
    assert memory_store.backend_mode == "in_memory"
    assert memory_store.is_persistent is False
    assert isinstance(memory_store.backend, InMemoryFactBackend)

    auto_memory = create_bitemporal_store(env={})
    assert auto_memory.backend_mode == "in_memory"
    assert auto_memory.is_persistent is False


# -- Neo4j mock driver: real parameterized Cypher ----------------------------------


class _FakeNeo4jDriver:
    """In-memory graph simulating the Cypher statements the backend emits."""

    def __init__(self) -> None:
        self.facts: List[Dict[str, Any]] = []
        self.calls: List[tuple[str, Dict[str, Any]]] = []

    def verify_connectivity(self) -> None:
        return None

    def execute_query(self, query: str, parameters: Dict[str, Any]):
        self.calls.append((query, dict(parameters)))
        if "SET old.invalid_at" in query:
            matched = []
            for fact in self.facts:
                if (
                    fact["subject"] == parameters["subject"]
                    and fact["predicate"] == parameters["predicate"]
                    and fact["project_scope"] == parameters["project_scope"]
                    and fact["trust_tier"] == "OWNER_VERIFIED"
                    and fact.get("invalid_at") is None
                    and fact["valid_from"] < parameters["valid_from"]
                ):
                    fact["invalid_at"] = parameters["valid_from"]
                    fact["expired_at"] = parameters["created_at"]
                    matched.append({"fact": dict(fact)})
            return matched
        if "CREATE (new:MemoryFact)" in query:
            stored = dict(parameters["fact"])
            self.facts.append(stored)
            return [{"fact": dict(stored)}]
        if "$as_of" in query:
            rows = []
            for fact in self.facts:
                if fact["project_scope"] != parameters["project_scope"]:
                    continue
                if parameters.get("subject") is not None and fact["subject"] != parameters["subject"]:
                    continue
                if not (fact["valid_from"] <= parameters["as_of"]):
                    continue
                if fact.get("invalid_at") is not None and not (parameters["as_of"] < fact["invalid_at"]):
                    continue
                if not (fact["created_at"] <= parameters["system_as_of"]):
                    continue
                if fact.get("expired_at") is not None and not (
                    parameters["system_as_of"] < fact["expired_at"]
                ):
                    continue
                rows.append({"fact": dict(fact)})
            return rows
        return [
            {"fact": dict(fact)}
            for fact in self.facts
            if fact["project_scope"] == parameters.get("project_scope")
        ]


def test_neo4j_backend_executes_parameterized_cypher_and_survives_reinstantiation() -> None:
    driver = _FakeNeo4jDriver()
    store = BiTemporalGraphStore(Neo4jFactBackend(driver))
    assert store.backend_mode == "neo4j"
    assert store.is_persistent is True

    store.insert_fact(_fact("postgres", valid_from=T0))
    store.insert_fact(_fact("neo4j", valid_from=T1))

    queries = [query for query, _params in driver.calls]
    assert any("SET old.invalid_at" in query for query in queries)
    assert any("CREATE (new:MemoryFact)" in query for query in queries)
    # Values travel as parameters, never interpolated into Cypher text.
    assert all("postgres" not in query and "neo4j" not in query for query in queries)

    # Brand-new backend instance against the same mock graph state.
    reopened = BiTemporalGraphStore(Neo4jFactBackend(driver))
    current = reopened.query_facts(
        project_scope="architecture",
        as_of=T1 + timedelta(days=1),
        system_as_of=T1 + timedelta(days=1),
    )
    assert [fact.object_value for fact in current] == ["neo4j"]

    historic = reopened.query_facts(
        project_scope="architecture",
        as_of=T0 + timedelta(days=1),
        system_as_of=T0 + timedelta(days=5),
    )
    assert [fact.object_value for fact in historic] == ["postgres"]

    history = reopened.all_facts(project_scope="architecture")
    assert len(history) == 2
    assert history[0].invalid_at == T1
    assert any("$as_of" in query for query, _params in driver.calls)


class _BrokenNeo4jDriver:
    def verify_connectivity(self):
        raise ConnectionError("unreachable")


def test_neo4j_mode_fails_closed_without_config_or_reachability() -> None:
    # No URI/driver configured at all.
    with pytest.raises(RuntimeError):
        create_bitemporal_store("neo4j", env={})

    # Driver present but unreachable.
    with pytest.raises(RuntimeError):
        create_bitemporal_store("neo4j", neo4j_driver=_BrokenNeo4jDriver(), env={})

    # Unknown mode is rejected, never silently downgraded.
    with pytest.raises(ValueError):
        create_bitemporal_store("bogus-mode", env={})


def test_neo4j_factory_uses_injected_driver() -> None:
    driver = _FakeNeo4jDriver()
    store = create_bitemporal_store("neo4j", neo4j_driver=driver, env={})
    assert store.backend_mode == "neo4j"
    assert store.is_persistent is True
    store.insert_fact(_fact("postgres", valid_from=T0))
    assert [fact.object_value for fact in store.all_facts(project_scope="architecture")] == ["postgres"]


# -- V2DefenseRuntime truthful status -----------------------------------------------


def _runtime(tmp_path: Path, **kwargs) -> V2DefenseRuntime:
    kwargs.setdefault("workspace", tmp_path)
    kwargs.setdefault("tool_pins_path", tmp_path / "mcp_tool_pins.json")
    kwargs.setdefault("skill_registry", SkillRegistry([]))
    kwargs.setdefault("env", {})
    return V2DefenseRuntime(**kwargs)


def test_runtime_reports_in_memory_when_no_persistent_backend(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    living = runtime.defense_status()["defenses"]["living_memory"]
    assert living["bitemporal_enabled"] is True
    assert living["amemguard_enabled"] is True
    assert living["retrieval_acl_enabled"] is True
    assert living["backend_mode"] == "in_memory"
    assert living["persistent"] is False


def test_runtime_reports_sqlite_persistence_truthfully(tmp_path: Path) -> None:
    db_path = tmp_path / "runtime_facts.sqlite3"
    runtime = _runtime(
        tmp_path, bitemporal_mode="sqlite", bitemporal_sqlite_path=db_path
    )
    try:
        living = runtime.defense_status()["defenses"]["living_memory"]
        assert living["backend_mode"] == "sqlite"
        assert living["persistent"] is True
        assert living["bitemporal_enabled"] is True
    finally:
        runtime.bitemporal_store.close()


def test_runtime_reports_neo4j_persistence_truthfully(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, neo4j_driver=_FakeNeo4jDriver())
    living = runtime.defense_status()["defenses"]["living_memory"]
    assert living["backend_mode"] == "neo4j"
    assert living["persistent"] is True
    assert living["bitemporal_enabled"] is True
