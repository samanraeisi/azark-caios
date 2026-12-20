"""Bi-temporal facts with pluggable Neo4j and deterministic in-memory backends."""

from __future__ import annotations

import inspect
import json
import logging
import os
import sqlite3
import threading
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any, Optional, Protocol
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger("AZARK.Memory.BiTemporalGraph")


def _neo4j_value_to_native(value: Any) -> Any:
    """Convert Neo4j temporal values recursively into Python-native UTC values."""
    if isinstance(value, Mapping):
        return {
            key: _neo4j_value_to_native(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_neo4j_value_to_native(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_neo4j_value_to_native(item) for item in value)

    to_native = getattr(value, "to_native", None)
    if callable(to_native):
        native = to_native()
        if native is not value:
            return _neo4j_value_to_native(native)

    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    if isinstance(value, date):
        return datetime.combine(value, time.min, tzinfo=UTC)
    if isinstance(value, time):
        anchored = datetime.combine(date(1970, 1, 1), value)
        if anchored.tzinfo is None:
            return anchored.replace(tzinfo=UTC)
        return anchored.astimezone(UTC)
    return value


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
    """Deterministic backend for tests and offline operation (not persistent)."""

    backend_mode = "in_memory"
    is_persistent = False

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

    INVALIDATE = """
    MATCH (old:MemoryFact {
      subject: $subject, predicate: $predicate, project_scope: $project_scope
    })
    WHERE old.trust_tier = 'OWNER_VERIFIED'
      AND old.invalid_at IS NULL
      AND old.valid_from < $valid_from
    SET old.invalid_at = $valid_from, old.expired_at = $created_at
    RETURN properties(old) AS fact
    """
    INSERT = """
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
    """Neo4j adapter requiring only an ``execute_query``-compatible driver.

    Executes real parameterized bi-temporal Cypher: OWNER_VERIFIED inserts
    first invalidate contradicting current facts (history is preserved,
    never deleted), then create the new fact node. Queries reconstruct
    current state or any point-in-time view from the stored timelines.
    """

    backend_mode = "neo4j"
    is_persistent = True

    def __init__(self, driver: Neo4jDriver, *, owns_driver: bool = False):
        self.driver = driver
        self._owns_driver = bool(owns_driver)
        self._closed = False

    def connect(self) -> bool:
        """Verify reachability when the driver supports it; never raises."""
        if self._closed:
            return False
        try:
            verify = getattr(self.driver, "verify_connectivity", None)
            if callable(verify):
                result = verify()
                if inspect.isawaitable(result):
                    result.close()  # async drivers are incompatible with this sync API
                    return False
            return True
        except Exception as exc:
            logger.warning("Neo4j connectivity check failed: %s", exc)
            return False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._owns_driver:
            close_fn = getattr(self.driver, "close", None)
            if callable(close_fn):
                try:
                    result = close_fn()
                    if inspect.isawaitable(result):
                        result.close()
                except Exception:
                    pass

    def _execute(self, query: str, parameters: dict[str, Any]) -> list[Any]:
        if self._closed:
            raise RuntimeError("Neo4jFactBackend is closed.")
        result = self.driver.execute_query(query, parameters)
        records = result[0] if isinstance(result, tuple) else result
        return list(records or [])

    @staticmethod
    def _fact(record: Any) -> BiTemporalFact:
        if hasattr(record, "get"):
            values = record.get("fact", record)
        else:
            values = record["fact"]
        if hasattr(values, "items"):
            values = dict(values.items())  # type: ignore[union-attr]
        return BiTemporalFact.model_validate(_neo4j_value_to_native(values))

    def insert_fact(self, fact: BiTemporalFact) -> BiTemporalFact:
        if fact.trust_tier == "OWNER_VERIFIED":
            self._execute(
                CypherQueryBuilder.INVALIDATE,
                {
                    "subject": fact.subject,
                    "predicate": fact.predicate,
                    "project_scope": fact.project_scope,
                    "valid_from": fact.valid_from,
                    "created_at": fact.created_at,
                },
            )
        self._execute(
            CypherQueryBuilder.INSERT,
            {"fact": fact.model_dump(mode="python")},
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
                "as_of": as_of,
                "system_as_of": system_as_of,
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


def _dt_key(value: datetime) -> str:
    """Normalized UTC ISO key for lexical temporal comparisons in SQLite."""
    if value.tzinfo is not None:
        value = value.astimezone(UTC)
    return value.isoformat()


class SQLiteFactBackend:
    """Durable local bi-temporal store backed by stdlib sqlite3 (WAL mode).

    The database path is always explicit (or from ``AZARK_BITEMPORAL_SQLITE_PATH``
    via the factory), so offline tests use a temporary directory and never
    touch any per-user default location implicitly.
    """

    backend_mode = "sqlite"
    is_persistent = True

    _SCHEMA = """
    CREATE TABLE IF NOT EXISTS bi_temporal_facts (
        fact_id TEXT PRIMARY KEY,
        subject TEXT NOT NULL,
        predicate TEXT NOT NULL,
        object_value TEXT NOT NULL,
        project_scope TEXT NOT NULL,
        owner_id TEXT NOT NULL,
        trust_tier TEXT NOT NULL,
        data_class TEXT NOT NULL,
        source_origin TEXT NOT NULL,
        valid_from TEXT NOT NULL,
        invalid_at TEXT,
        created_at TEXT NOT NULL,
        expired_at TEXT,
        payload TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_btf_scope_subject
        ON bi_temporal_facts(project_scope, subject);
    """

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path).expanduser()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = sqlite3.connect(
            str(self.db_path), check_same_thread=False
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.executescript(self._SCHEMA)
            self._conn.commit()

    def _connection(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("SQLiteFactBackend is closed.")
        return self._conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def insert_fact(self, fact: BiTemporalFact) -> BiTemporalFact:
        payload = fact.model_dump(mode="json")
        with self._lock:
            conn = self._connection()
            with conn:
                if fact.trust_tier == "OWNER_VERIFIED":
                    rows = conn.execute(
                        """
                        SELECT fact_id, payload FROM bi_temporal_facts
                        WHERE subject = ? AND predicate = ? AND project_scope = ?
                          AND trust_tier = 'OWNER_VERIFIED'
                          AND invalid_at IS NULL AND valid_from < ?
                        """,
                        (
                            fact.subject,
                            fact.predicate,
                            fact.project_scope,
                            _dt_key(fact.valid_from),
                        ),
                    ).fetchall()
                    for row in rows:
                        updated = json.loads(row["payload"])
                        updated["invalid_at"] = payload["valid_from"]
                        updated["expired_at"] = payload["created_at"]
                        conn.execute(
                            "UPDATE bi_temporal_facts SET invalid_at = ?, expired_at = ?, payload = ? WHERE fact_id = ?",
                            (
                                _dt_key(fact.valid_from),
                                _dt_key(fact.created_at),
                                json.dumps(updated, sort_keys=True),
                                row["fact_id"],
                            ),
                        )
                conn.execute(
                    """
                    INSERT INTO bi_temporal_facts (
                        fact_id, subject, predicate, object_value, project_scope,
                        owner_id, trust_tier, data_class, source_origin,
                        valid_from, invalid_at, created_at, expired_at, payload
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        fact.fact_id,
                        fact.subject,
                        fact.predicate,
                        fact.object_value,
                        fact.project_scope,
                        fact.owner_id,
                        fact.trust_tier,
                        fact.data_class,
                        fact.source_origin,
                        _dt_key(fact.valid_from),
                        _dt_key(fact.invalid_at) if fact.invalid_at else None,
                        _dt_key(fact.created_at),
                        _dt_key(fact.expired_at) if fact.expired_at else None,
                        json.dumps(payload, sort_keys=True),
                    ),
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
        with self._lock:
            rows = self._connection().execute(
                """
                SELECT payload FROM bi_temporal_facts
                WHERE project_scope = ?
                  AND (? IS NULL OR subject = ?)
                  AND valid_from <= ?
                  AND (invalid_at IS NULL OR ? < invalid_at)
                  AND created_at <= ?
                  AND (expired_at IS NULL OR ? < expired_at)
                ORDER BY valid_from ASC, created_at ASC, fact_id ASC
                """,
                (
                    project_scope,
                    subject,
                    subject,
                    _dt_key(as_of),
                    _dt_key(as_of),
                    _dt_key(system_as_of),
                    _dt_key(system_as_of),
                ),
            ).fetchall()
        return [BiTemporalFact.model_validate(json.loads(row["payload"])) for row in rows]

    def all_facts(self, project_scope: str) -> list[BiTemporalFact]:
        with self._lock:
            rows = self._connection().execute(
                """
                SELECT payload FROM bi_temporal_facts
                WHERE project_scope = ?
                ORDER BY valid_from ASC, created_at ASC, fact_id ASC
                """,
                (project_scope,),
            ).fetchall()
        return [BiTemporalFact.model_validate(json.loads(row["payload"])) for row in rows]


class BiTemporalGraphStore:
    """Bi-temporal API defaulting to an in-memory store unless a backend is supplied."""

    def __init__(self, backend: FactBackend | None = None):
        self.backend: FactBackend = backend or InMemoryFactBackend()

    @property
    def backend_mode(self) -> str:
        """Truthful backend mode: ``neo4j`` | ``sqlite`` | ``in_memory``."""
        mode = getattr(self.backend, "backend_mode", None)
        if isinstance(mode, str) and mode:
            return mode
        if isinstance(self.backend, Neo4jFactBackend):
            return "neo4j"
        if isinstance(self.backend, SQLiteFactBackend):
            return "sqlite"
        return "in_memory"

    @property
    def is_persistent(self) -> bool:
        """True only for durable backends (Neo4j/SQLite), never for memory."""
        flag = getattr(self.backend, "is_persistent", None)
        if isinstance(flag, bool):
            return flag
        return self.backend_mode in {"neo4j", "sqlite"}

    # Backward-friendly alias matching the status contract wording.
    @property
    def persistent(self) -> bool:
        return self.is_persistent

    def close(self) -> None:
        close_fn = getattr(self.backend, "close", None)
        if callable(close_fn):
            close_fn()

    def __enter__(self) -> "BiTemporalGraphStore":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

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


def default_sqlite_fact_path() -> Path:
    """Portable durable-local default (repo data dir; never a per-user home)."""
    return Path(__file__).resolve().parents[2] / "azark_data" / "bitemporal_facts.sqlite3"


def _env_value(env: Mapping[str, str], *names: str) -> str:
    for name in names:
        value = str(env.get(name) or "").strip()
        if value:
            return value
    return ""


def _build_neo4j_driver(
    *,
    env: Mapping[str, str],
    uri: Optional[str] = None,
    user: Optional[str] = None,
    password: Optional[str] = None,
) -> Any:
    """Build a sync Neo4j driver from explicit args/env; RuntimeError if unavailable."""
    resolved_uri = uri or _env_value(env, "AZARK_NEO4J_URI", "NEO4J_URI")
    if not resolved_uri:
        raise RuntimeError(
            "Neo4j backend requires a URI (AZARK_NEO4J_URI or NEO4J_URI); refusing to pretend."
        )
    resolved_user = (
        user
        or _env_value(env, "AZARK_NEO4J_USER", "NEO4J_USER", "NEO4J_USERNAME")
        or "neo4j"
    )
    resolved_password = (
        password
        or _env_value(env, "AZARK_NEO4J_PASSWORD", "NEO4J_PASSWORD")
        or ""
    )
    try:
        from neo4j import GraphDatabase  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("Neo4j backend requested but the neo4j driver package is unavailable.") from exc
    return GraphDatabase.driver(resolved_uri, auth=(resolved_user, resolved_password))


def create_bitemporal_store(
    mode: Optional[str] = None,
    *,
    neo4j_driver: Any = None,
    neo4j_uri: Optional[str] = None,
    neo4j_user: Optional[str] = None,
    neo4j_password: Optional[str] = None,
    sqlite_path: Optional[str | Path] = None,
    env: Optional[Mapping[str, str]] = None,
) -> BiTemporalGraphStore:
    """Explicit factory driven by ``AZARK_BITEMPORAL_BACKEND``.

    Modes: ``neo4j`` (fail-closed when driver/URI/connectivity is missing),
    ``sqlite`` (durable local file), ``memory`` (explicit in-memory), and
    ``auto`` (Neo4j when configured+reachable, else SQLite when
    ``AZARK_BITEMPORAL_SQLITE_PATH``/``sqlite_path`` is set, else honest
    in-memory with ``persistent=False``).
    """
    source: Mapping[str, str] = os.environ if env is None else env
    resolved = (mode or _env_value(source, "AZARK_BITEMPORAL_BACKEND") or "auto").strip().lower()
    if resolved not in {"auto", "neo4j", "sqlite", "memory"}:
        raise ValueError(
            f"Unknown bi-temporal backend mode {resolved!r}; expected auto|neo4j|sqlite|memory."
        )

    if resolved == "memory":
        return BiTemporalGraphStore(InMemoryFactBackend())

    if resolved == "sqlite":
        path = (
            Path(sqlite_path).expanduser()
            if sqlite_path is not None
            else (
                Path(_env_value(source, "AZARK_BITEMPORAL_SQLITE_PATH")).expanduser()
                if _env_value(source, "AZARK_BITEMPORAL_SQLITE_PATH")
                else default_sqlite_fact_path()
            )
        )
        return BiTemporalGraphStore(SQLiteFactBackend(path))

    # neo4j (explicit) shares the reachability path with auto-selection.
    def _try_neo4j() -> Optional[BiTemporalGraphStore]:
        driver = neo4j_driver
        owns = False
        if driver is None:
            driver = _build_neo4j_driver(
                env=source, uri=neo4j_uri, user=neo4j_user, password=neo4j_password
            )
            owns = True
        backend = Neo4jFactBackend(driver, owns_driver=owns)
        if not backend.connect():
            backend.close()
            return None
        return BiTemporalGraphStore(backend)

    if resolved == "neo4j":
        store = None
        try:
            store = _try_neo4j()
        except RuntimeError:
            raise
        except Exception as exc:
            raise RuntimeError(f"Neo4j backend requested but unavailable: {exc}") from exc
        if store is None:
            raise RuntimeError(
                "Neo4j backend requested but no reachable Neo4j driver/URI is configured; "
                "refusing to silently substitute another backend."
            )
        return store

    # auto: Neo4j only when configured (driver injected or URI env/explicit)
    # and reachable; then SQLite when a path is opted in; else honest memory.
    neo4j_configured = neo4j_driver is not None or bool(
        neo4j_uri or _env_value(source, "AZARK_NEO4J_URI", "NEO4J_URI")
    )
    if neo4j_configured:
        try:
            neo4j_store = _try_neo4j()
        except Exception as exc:
            logger.warning("Auto bi-temporal: Neo4j unavailable (%s); falling back.", exc)
            neo4j_store = None
        if neo4j_store is not None:
            return neo4j_store

    sqlite_env_path = _env_value(source, "AZARK_BITEMPORAL_SQLITE_PATH")
    if sqlite_path is not None or sqlite_env_path:
        path = (
            Path(sqlite_path).expanduser()
            if sqlite_path is not None
            else Path(sqlite_env_path).expanduser()
        )
        return BiTemporalGraphStore(SQLiteFactBackend(path))

    return BiTemporalGraphStore(InMemoryFactBackend())


__all__ = [
    "BiTemporalFact",
    "BiTemporalGraphStore",
    "CypherQueryBuilder",
    "FactBackend",
    "InMemoryFactBackend",
    "Neo4jDriver",
    "Neo4jFactBackend",
    "SQLiteFactBackend",
    "create_bitemporal_store",
    "default_sqlite_fact_path",
]
