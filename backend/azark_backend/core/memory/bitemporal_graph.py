"""Bi-temporal facts with pluggable Neo4j and deterministic in-memory backends."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


class BiTemporalFact(BaseModel):
    """A fact with event-validity and system-ingestion timelines."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    fact_id: str = Field(default_factory=lambda: str(uuid4()))
    subject: str = Field(min_length=1)
    predicate: str = Field(min_length=1)
    object_value: str = Field(min_length=1)
    valid_from: datetime
    invalid_at: datetime | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    expired_at: datetime | None = None
    source_origin: str = Field(min_length=1)
    trust_tier: str = Field(min_length=1)
    owner_id: str = Field(min_length=1)
    project_scope: str = Field(min_length=1)
    data_class: str = Field(default="D1")


class FactBackend(Protocol):
    """Storage interface implemented by the in-memory and Neo4j adapters."""

    def insert_fact(self, fact: BiTemporalFact) -> BiTemporalFact: ...

    def query_facts(
        self,
        *,
        project_scope: str,
        as_of: datetime,
        system_as_of: datetime,
        subject: str | None = None,
    ) -> list[BiTemporalFact]: ...

    def all_facts(self, project_scope: str) -> list[BiTemporalFact]: ...


class InMemoryFactBackend:
    """Deterministic backend for tests and offline operation."""

    def __init__(self):
        self._facts: list[BiTemporalFact] = []

    def insert_fact(self, fact: BiTemporalFact) -> BiTemporalFact:
        if fact.trust_tier == "OWNER_VERIFIED":
            updated: list[BiTemporalFact] = []
            for old in self._facts:
                if (
                    old.subject == fact.subject
                    and old.predicate == fact.predicate
                    and old.project_scope == fact.project_scope
                    and old.trust_tier == "OWNER_VERIFIED"
                    and old.invalid_at is None
                    and old.valid_from < fact.valid_from
                ):
                    old = old.model_copy(
                        update={"invalid_at": fact.valid_from, "expired_at": fact.created_at}
                    )
                updated.append(old)
            self._facts = updated
        self._facts.append(fact)
        return fact

    def query_facts(
        self,
        *,
        project_scope: str,
        as_of: datetime,
        system_as_of: datetime,
        subject: str | None = None,
    ) -> list[BiTemporalFact]:
        return [
            fact
            for fact in self._facts
            if fact.project_scope == project_scope
            and (subject is None or fact.subject == subject)
            and fact.valid_from <= as_of
            and (fact.invalid_at is None or as_of < fact.invalid_at)
            and fact.created_at <= system_as_of
            and (fact.expired_at is None or system_as_of < fact.expired_at)
        ]

    def all_facts(self, project_scope: str) -> list[BiTemporalFact]:
        return [fact for fact in self._facts if fact.project_scope == project_scope]


class Neo4jDriver(Protocol):
    """Minimal protocol accepted by the Neo4j adapter."""

    def execute_query(self, query: str, parameters: dict[str, Any]) -> Any: ...


class CypherQueryBuilder:
    """Parameter-only Cypher statements; fact values are never interpolated."""

    INSERT = """
    OPTIONAL MATCH (old:MemoryFact {
      subject: $subject, predicate: $predicate, project_scope: $project_scope
    })
    WHERE $trust_tier = 'OWNER_VERIFIED'
      AND old.trust_tier = 'OWNER_VERIFIED'
      AND old.invalid_at IS NULL
      AND old.valid_from < $valid_from
    SET old.invalid_at = $valid_from, old.expired_at = $created_at
    WITH 1 AS ignored
    CREATE (new:MemoryFact)
    SET new = $fact
    RETURN properties(new) AS fact
    """
    QUERY = """
    MATCH (fact:MemoryFact {project_scope: $project_scope})
    WHERE fact.valid_from <= $as_of
      AND (fact.invalid_at IS NULL OR $as_of < fact.invalid_at)
      AND fact.created_at <= $system_as_of
      AND (fact.expired_at IS NULL OR $system_as_of < fact.expired_at)
      AND ($subject IS NULL OR fact.subject = $subject)
    RETURN properties(fact) AS fact
    """
    ALL = """
    MATCH (fact:MemoryFact {project_scope: $project_scope})
    RETURN properties(fact) AS fact
    """


class Neo4jFactBackend:
    """Neo4j adapter requiring only an ``execute_query``-compatible driver."""

    def __init__(self, driver: Neo4jDriver):
        self.driver = driver

    def _execute(self, query: str, parameters: dict[str, Any]) -> list[Any]:
        result = self.driver.execute_query(query, parameters)
        records = result[0] if isinstance(result, tuple) else result
        return list(records)

    @staticmethod
    def _fact(record: Any) -> BiTemporalFact:
        values = record.get("fact", record) if hasattr(record, "get") else record["fact"]
        return BiTemporalFact.model_validate(values)

    def insert_fact(self, fact: BiTemporalFact) -> BiTemporalFact:
        self._execute(
            CypherQueryBuilder.INSERT,
            {
                "subject": fact.subject,
                "predicate": fact.predicate,
                "project_scope": fact.project_scope,
                "trust_tier": fact.trust_tier,
                "valid_from": fact.valid_from.isoformat(),
                "created_at": fact.created_at.isoformat(),
                "fact": fact.model_dump(mode="json"),
            },
        )
        return fact

    def query_facts(
        self,
        *,
        project_scope: str,
        as_of: datetime,
        system_as_of: datetime,
        subject: str | None = None,
    ) -> list[BiTemporalFact]:
        rows = self._execute(
            CypherQueryBuilder.QUERY,
            {
                "project_scope": project_scope,
                "as_of": as_of.isoformat(),
                "system_as_of": system_as_of.isoformat(),
                "subject": subject,
            },
        )
        return [self._fact(row) for row in rows]

    def all_facts(self, project_scope: str) -> list[BiTemporalFact]:
        return [
            self._fact(row)
            for row in self._execute(
                CypherQueryBuilder.ALL, {"project_scope": project_scope}
            )
        ]


class BiTemporalGraphStore:
    """Bi-temporal API defaulting to an in-memory store unless a backend is supplied."""

    def __init__(self, backend: FactBackend | None = None):
        self.backend: FactBackend = backend or InMemoryFactBackend()

    def insert_fact(self, fact: BiTemporalFact) -> BiTemporalFact:
        return self.backend.insert_fact(fact)

    def query_facts(
        self,
        *,
        project_scope: str,
        as_of: datetime | None = None,
        system_as_of: datetime | None = None,
        subject: str | None = None,
    ) -> list[BiTemporalFact]:
        if not project_scope:
            raise ValueError("project_scope is required for memory retrieval.")
        event_time = as_of or datetime.now(UTC)
        system_time = system_as_of or event_time
        return self.backend.query_facts(
            project_scope=project_scope,
            as_of=event_time,
            system_as_of=system_time,
            subject=subject,
        )

    def all_facts(self, *, project_scope: str) -> list[BiTemporalFact]:
        if not project_scope:
            raise ValueError("project_scope is required for memory retrieval.")
        return self.backend.all_facts(project_scope)

    def hub_specificity_damping(self, degree: int) -> float:
        return 1.0 / max(1, degree)

    def personalized_page_rank(
        self,
        seeds: Sequence[str],
        *,
        project_scope: str,
        max_hops: int = 2,
        max_entities: int = 128,
        iterations: int = 8,
        damping: float = 0.5,
    ) -> dict[str, float]:
        """Bounded, scope-limited PPR with hub-damped entity scores."""
        if not project_scope or not seeds:
            return {}
        hops = max(1, min(2, max_hops))
        bound = max(1, min(128, max_entities))
        facts = self.backend.all_facts(project_scope)
        adjacency: dict[str, set[str]] = {}
        for fact in facts:
            adjacency.setdefault(fact.subject, set()).add(fact.object_value)
        seed_set = set(seeds)
        nodes = set(seed_set)
        frontier = set(seed_set)
        for _ in range(hops):
            following = {
                neighbor
                for node in frontier
                for neighbor in adjacency.get(node, ())
                if neighbor not in nodes
            }
            room = max(0, bound - len(nodes))
            following = set(sorted(following)[:room])
            nodes.update(following)
            frontier = following
            if not frontier:
                break

        scores = {node: (1.0 / len(seed_set) if node in seed_set else 0.0) for node in nodes}
        for _ in range(max(1, min(iterations, 32))):
            updated = {node: (1.0 - damping) / len(seed_set) if node in seed_set else 0.0 for node in nodes}
            for node, score in scores.items():
                neighbors = adjacency.get(node, set()) & nodes
                if neighbors:
                    share = damping * score / len(neighbors)
                    for neighbor in neighbors:
                        updated[neighbor] = updated.get(neighbor, 0.0) + share
                elif node in seed_set:
                    updated[node] += damping * score
            scores = updated

        degrees: dict[str, int] = {}
        for links in adjacency.values():
            for linked in links:
                degrees[linked] = degrees.get(linked, 0) + 1
        return {
            node: score * self.hub_specificity_damping(degrees.get(node, 0))
            for node, score in scores.items()
        }


__all__ = [
    "BiTemporalFact",
    "BiTemporalGraphStore",
    "CypherQueryBuilder",
    "FactBackend",
    "InMemoryFactBackend",
    "Neo4jDriver",
    "Neo4jFactBackend",
]
