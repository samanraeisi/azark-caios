from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
from concurrent.futures import Future
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

import asyncpg

from .schemas import DistillationDomain, DistillationTrace

logger = logging.getLogger("AZARK.Distillation.Store")

_REPO_ROOT = Path(__file__).resolve().parents[4]
_TRACE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS distillation_traces (
    trace_id UUID PRIMARY KEY,
    domain VARCHAR(32) NOT NULL,
    prompt TEXT NOT NULL,
    response TEXT NOT NULL,
    accepted BOOLEAN NOT NULL,
    quality_score DOUBLE PRECISION NOT NULL,
    rejection_reason TEXT,
    teacher_model VARCHAR(128) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    metadata JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_distillation_domain_created
    ON distillation_traces(domain, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_distillation_accepted_quality
    ON distillation_traces(accepted, quality_score DESC);
"""

_SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS distillation_traces (
    trace_id TEXT PRIMARY KEY,
    domain TEXT NOT NULL,
    prompt TEXT NOT NULL,
    response TEXT NOT NULL,
    accepted INTEGER NOT NULL,
    quality_score REAL NOT NULL,
    rejection_reason TEXT,
    teacher_model TEXT NOT NULL,
    created_at TEXT NOT NULL,
    metadata TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_distillation_domain_created
    ON distillation_traces(domain, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_distillation_accepted_quality
    ON distillation_traces(accepted, quality_score DESC);
"""


def _domain_value(value: DistillationDomain | str) -> str:
    return value.value if isinstance(value, DistillationDomain) else str(value)


def _domain_values(
    domain: Optional[str | DistillationDomain | list[str | DistillationDomain]],
) -> Optional[list[str]]:
    if domain is None:
        return None
    requested = domain if isinstance(domain, list) else [domain]
    values: list[str] = []
    for item in requested:
        for value in _domain_value(item).split(","):
            cleaned = value.strip()
            if not cleaned or cleaned == "all":
                if cleaned == "all":
                    return None
                continue
            try:
                values.append(DistillationDomain(cleaned).value)
            except ValueError as exc:
                raise ValueError(f"Unsupported distillation domain: {cleaned}") from exc
    if not values:
        raise ValueError("At least one distillation domain must be specified.")
    return list(dict.fromkeys(values))


_SYNTHETIC_TEST_PROMPTS = {
    "Diagnose a test failure in core/memory/manager.py.",
    "Explain why small focused tests matter.",
}


_APPROVED_OWNER_REVIEW_STATUSES = frozenset({"approved", "approved_for_training"})


def _is_owner_approved_trace(trace: DistillationTrace) -> bool:
    raw_status = trace.metadata.get("owner_review_status", "pending_owner_review")
    return str(raw_status or "pending_owner_review").strip().lower() in _APPROVED_OWNER_REVIEW_STATUSES


def _assert_outside_repository(path: Path) -> Path:
    expanded = path.expanduser().absolute()
    resolved = expanded.resolve()
    if resolved.is_relative_to(_REPO_ROOT):
        raise ValueError(f"Distillation persistence paths must remain outside the repository: {resolved}")
    return resolved


class DistillationStore:
    """Durable trace storage using asyncpg or a local SQLite fallback."""

    def __init__(
        self,
        dsn: Optional[str] = None,
        *,
        sqlite_path: Optional[Path] = None,
        export_dir: Optional[Path] = None,
    ) -> None:
        self.dsn = dsn
        self.sqlite_path = _assert_outside_repository(
            sqlite_path or Path.home() / ".local/share/azark-core/distillation/traces.sqlite3"
        )
        self.export_dir = _assert_outside_repository(
            export_dir or Path.home() / ".local/share/azark-core/distillation/exports"
        )
        self.pool: Optional[asyncpg.Pool] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._latest_export_path: Optional[str] = None

    @property
    def backend(self) -> str:
        return "postgres" if self.dsn else "sqlite"

    @property
    def owning_loop(self) -> Optional[asyncio.AbstractEventLoop]:
        loop = self._loop
        if loop is not None and loop.is_running() and not loop.is_closed():
            return loop
        return None

    @property
    def latest_export_path(self) -> Optional[str]:
        return self._latest_export_path

    async def connect(self) -> None:
        self._loop = asyncio.get_running_loop()
        try:
            if self.dsn:
                self.pool = await asyncpg.create_pool(dsn=self.dsn, min_size=1, max_size=5)
                async with self.pool.acquire() as connection:
                    await connection.execute(_TRACE_TABLE_SQL)
            else:
                await asyncio.to_thread(self._initialize_sqlite)
            self._find_latest_export()
        except Exception:
            self._loop = None
            if self.pool is not None:
                await self.pool.close()
                self.pool = None
            raise

    async def disconnect(self) -> None:
        pool, self.pool = self.pool, None
        try:
            if pool is not None:
                await pool.close()
        finally:
            self._loop = None

    def _initialize_sqlite(self) -> None:
        self.sqlite_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with sqlite3.connect(self.sqlite_path, timeout=10.0) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(_SQLITE_SCHEMA)
        os.chmod(self.sqlite_path, 0o600)

    async def store_trace(self, trace: DistillationTrace) -> bool:
        if self.dsn:
            if self.pool is None:
                raise RuntimeError("Distillation PostgreSQL pool is not connected.")
            if self.owning_loop is not asyncio.get_running_loop():
                raise RuntimeError("PostgreSQL distillation writes must run on the pool's owning loop.")
            query = """
            INSERT INTO distillation_traces (
                trace_id, domain, prompt, response, accepted, quality_score,
                rejection_reason, teacher_model, created_at, metadata
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10::jsonb)
            ON CONFLICT (trace_id) DO NOTHING
            """
            async with self.pool.acquire() as connection:
                result = await connection.execute(
                    query,
                    trace.trace_id,
                    _domain_value(trace.domain),
                    trace.prompt,
                    trace.response,
                    trace.accepted,
                    trace.quality_score,
                    trace.rejection_reason,
                    trace.teacher_model,
                    trace.created_at,
                    json.dumps(trace.metadata, ensure_ascii=False, default=str),
                )
            return result.endswith(" 1")
        if self._loop is None:
            raise RuntimeError("Distillation SQLite store is not connected.")
        return await asyncio.to_thread(self._store_sqlite, trace)

    def store_trace_nonblocking(self, trace: DistillationTrace) -> bool:
        owner_loop = self.owning_loop
        if owner_loop is None:
            logger.error("Cannot schedule distillation persistence without its owning loop.")
            return False
        coroutine = self.store_trace(trace)
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        if current_loop is owner_loop:
            task = owner_loop.create_task(coroutine)
            task.add_done_callback(self._log_write_result)
            return True
        try:
            future = asyncio.run_coroutine_threadsafe(coroutine, owner_loop)
        except RuntimeError:
            coroutine.close()
            logger.exception("Could not dispatch distillation persistence to its owning loop.")
            return False
        future.add_done_callback(self._log_write_result)
        return True

    def _store_sqlite(self, trace: DistillationTrace) -> bool:
        with sqlite3.connect(self.sqlite_path, timeout=10.0) as connection:
            connection.execute(
                """
                INSERT INTO distillation_traces (
                    trace_id, domain, prompt, response, accepted, quality_score,
                    rejection_reason, teacher_model, created_at, metadata
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trace_id) DO NOTHING
                """,
                (
                    str(trace.trace_id),
                    _domain_value(trace.domain),
                    trace.prompt,
                    trace.response,
                    int(trace.accepted),
                    trace.quality_score,
                    trace.rejection_reason,
                    trace.teacher_model,
                    trace.created_at.isoformat(),
                    json.dumps(trace.metadata, ensure_ascii=False, default=str),
                ),
            )
            return connection.total_changes == 1

    @staticmethod
    def _log_write_result(task: Future | asyncio.Task) -> None:
        try:
            task.result()
        except Exception:
            logger.exception("Scheduled distillation trace write failed.")

    async def query_traces(
        self,
        *,
        limit: int = 20,
        accepted_only: bool = True,
        domain: Optional[str | DistillationDomain | list[str | DistillationDomain]] = None,
        min_quality: Optional[float] = None,
    ) -> List[DistillationTrace]:
        bounded_limit = max(1, min(limit, 500))
        domains = _domain_values(domain)
        if self.dsn:
            if self.pool is None:
                raise RuntimeError("Distillation PostgreSQL pool is not connected.")
            if self.owning_loop is not asyncio.get_running_loop():
                raise RuntimeError("PostgreSQL distillation queries must run on the pool's owning loop.")
            conditions: List[str] = []
            params: List[Any] = []
            if accepted_only:
                conditions.append("accepted = TRUE")
            if domains:
                params.append(domains)
                conditions.append(f"domain = ANY(${len(params)}::varchar[])")
            if min_quality is not None:
                params.append(min_quality)
                conditions.append(f"quality_score >= ${len(params)}")
            params.append(bounded_limit)
            where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
            query = f"""
                SELECT trace_id, domain, prompt, response, accepted, quality_score,
                       rejection_reason, teacher_model, created_at, metadata
                FROM distillation_traces {where}
                ORDER BY created_at DESC LIMIT ${len(params)}
            """
            async with self.pool.acquire() as connection:
                rows = await connection.fetch(query, *params)
            return [self._trace_from_row(dict(row)) for row in rows]
        if self._loop is None:
            raise RuntimeError("Distillation SQLite store is not connected.")
        return await asyncio.to_thread(
            self._query_sqlite,
            bounded_limit,
            accepted_only,
            domains,
            min_quality,
        )

    def _query_sqlite(
        self,
        limit: int,
        accepted_only: bool,
        domains: Optional[list[str]],
        min_quality: Optional[float],
    ) -> List[DistillationTrace]:
        conditions: List[str] = []
        params: List[Any] = []
        if accepted_only:
            conditions.append("accepted = 1")
        if domains:
            conditions.append(f"domain IN ({', '.join('?' for _ in domains)})")
            params.extend(domains)
        if min_quality is not None:
            conditions.append("quality_score >= ?")
            params.append(min_quality)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        with sqlite3.connect(self.sqlite_path, timeout=10.0) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                f"""
                SELECT trace_id, domain, prompt, response, accepted, quality_score,
                       rejection_reason, teacher_model, created_at, metadata
                FROM distillation_traces {where}
                ORDER BY created_at DESC LIMIT ?
                """,
                (*params, limit),
            ).fetchall()
        return [self._trace_from_row(dict(row)) for row in rows]

    async def get_statistics(self) -> Dict[str, Any]:
        if self.dsn:
            if self.pool is None:
                raise RuntimeError("Distillation PostgreSQL pool is not connected.")
            if self.owning_loop is not asyncio.get_running_loop():
                raise RuntimeError("PostgreSQL distillation queries must run on the pool's owning loop.")
            async with self.pool.acquire() as connection:
                rows = await connection.fetch(
                    """
                    SELECT domain, COUNT(*) AS total,
                           COUNT(*) FILTER (WHERE accepted) AS accepted,
                           COUNT(*) FILTER (WHERE NOT accepted) AS rejected
                    FROM distillation_traces GROUP BY domain
                    """
                )
            totals = {domain.value: 0 for domain in DistillationDomain}
            total = accepted = rejected = 0
            for row in rows:
                key = str(row["domain"])
                totals[key] = int(row["total"])
                total += int(row["total"])
                accepted += int(row["accepted"])
                rejected += int(row["rejected"])
        else:
            if self._loop is None:
                raise RuntimeError("Distillation SQLite store is not connected.")
            total, accepted, rejected, totals = await asyncio.to_thread(self._statistics_sqlite)
        return {
            "total_traces": total,
            "accepted_traces": accepted,
            "rejected_traces": rejected,
            "by_domain": totals,
            "latest_export_path": self._latest_export_path,
        }

    def _statistics_sqlite(self) -> tuple[int, int, int, Dict[str, int]]:
        totals = {domain.value: 0 for domain in DistillationDomain}
        with sqlite3.connect(self.sqlite_path, timeout=10.0) as connection:
            rows = connection.execute(
                """
                SELECT domain, COUNT(*), SUM(CASE WHEN accepted = 1 THEN 1 ELSE 0 END),
                       SUM(CASE WHEN accepted = 0 THEN 1 ELSE 0 END)
                FROM distillation_traces GROUP BY domain
                """
            ).fetchall()
        total = accepted = rejected = 0
        for domain, domain_total, domain_accepted, domain_rejected in rows:
            totals[str(domain)] = int(domain_total)
            total += int(domain_total)
            accepted += int(domain_accepted or 0)
            rejected += int(domain_rejected or 0)
        return total, accepted, rejected, totals

    async def export_chatml_jsonl(
        self,
        *,
        domain: str | DistillationDomain | list[str | DistillationDomain] = "all",
        min_quality: float = 0.0,
        include_unreviewed: bool = False,
    ) -> tuple[Path, int]:
        traces = await self.query_traces(
            limit=500,
            accepted_only=True,
            domain=domain,
            min_quality=min_quality,
        )
        if not traces:
            raise ValueError("No accepted distillation traces are available to export.")
        unique_traces: Dict[tuple[str, str, str], DistillationTrace] = {}
        for trace in traces:
            if not include_unreviewed and not _is_owner_approved_trace(trace):
                continue
            identity = (_domain_value(trace.domain), trace.prompt, trace.response)
            selected = unique_traces.get(identity)
            if selected is None or trace.quality_score > selected.quality_score:
                unique_traces[identity] = trace
        export_traces = sorted(unique_traces.values(), key=lambda trace: trace.created_at)
        if not export_traces:
            raise ValueError(
                "No owner-approved accepted distillation traces are available to export."
            )

        self.export_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        export_path = self.export_dir / (
            f"chatml-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:8]}.jsonl"
        )
        descriptor = os.open(export_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                for trace in export_traces:
                    output.write(
                        json.dumps(
                            {
                                "messages": [
                                    {"role": "user", "content": trace.prompt},
                                    {"role": "assistant", "content": trace.response},
                                ],
                                "metadata": {
                                    "trace_id": str(trace.trace_id),
                                    "domain": _domain_value(trace.domain),
                                    "quality_score": trace.quality_score,
                                    "teacher_model": trace.teacher_model,
                                    "owner_review_status": trace.metadata.get(
                                        "owner_review_status",
                                        "pending_owner_review",
                                    ),
                                },
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
        except Exception:
            export_path.unlink(missing_ok=True)
            raise
        self._latest_export_path = str(export_path)
        return export_path, len(export_traces)

    async def purge_synthetic_test_traces(self) -> int:
        if self.dsn:
            if self.pool is None:
                raise RuntimeError("Distillation PostgreSQL pool is not connected.")
            if self.owning_loop is not asyncio.get_running_loop():
                raise RuntimeError("PostgreSQL distillation writes must run on the pool's owning loop.")
            async with self.pool.acquire() as connection:
                async with connection.transaction():
                    rows = await connection.fetch(
                        "SELECT trace_id, prompt, metadata FROM distillation_traces"
                    )
                    trace_ids = [
                        row["trace_id"]
                        for row in rows
                        if self._is_synthetic_test_trace(row["prompt"], row["metadata"])
                    ]
                    if not trace_ids:
                        return 0
                    result = await connection.execute(
                        "DELETE FROM distillation_traces WHERE trace_id = ANY($1::uuid[])",
                        trace_ids,
                    )
            return int(result.rsplit(" ", 1)[-1])
        if self._loop is None:
            raise RuntimeError("Distillation SQLite store is not connected.")
        return await asyncio.to_thread(self._purge_synthetic_test_traces_sqlite)

    def _purge_synthetic_test_traces_sqlite(self) -> int:
        with sqlite3.connect(self.sqlite_path, timeout=10.0) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT trace_id, prompt, metadata FROM distillation_traces"
            ).fetchall()
            trace_ids = [
                row["trace_id"]
                for row in rows
                if self._is_synthetic_test_trace(row["prompt"], row["metadata"])
            ]
            if not trace_ids:
                return 0
            placeholders = ", ".join("?" for _ in trace_ids)
            cursor = connection.execute(
                f"DELETE FROM distillation_traces WHERE trace_id IN ({placeholders})",
                trace_ids,
            )
            return cursor.rowcount

    @staticmethod
    def _is_synthetic_test_trace(prompt: str, raw_metadata: Any) -> bool:
        if prompt in _SYNTHETIC_TEST_PROMPTS:
            return True
        if isinstance(raw_metadata, str):
            try:
                metadata = json.loads(raw_metadata)
            except json.JSONDecodeError:
                return False
        else:
            metadata = raw_metadata
        return isinstance(metadata, dict) and metadata.get("source") == "pytest"

    def _find_latest_export(self) -> None:
        if not self.export_dir.is_dir():
            self._latest_export_path = None
            return
        exports = list(self.export_dir.glob("chatml-*.jsonl"))
        latest = max(exports, key=lambda path: path.stat().st_mtime, default=None)
        self._latest_export_path = str(latest) if latest else None

    @staticmethod
    def _trace_from_row(row: Dict[str, Any]) -> DistillationTrace:
        raw_metadata = row["metadata"]
        if isinstance(raw_metadata, str):
            metadata = json.loads(raw_metadata)
        else:
            metadata = raw_metadata or {}
        raw_created_at = row["created_at"]
        if isinstance(raw_created_at, str):
            raw_created_at = datetime.fromisoformat(raw_created_at)
        if raw_created_at.tzinfo is None:
            raw_created_at = raw_created_at.replace(tzinfo=timezone.utc)
        return DistillationTrace(
            trace_id=UUID(str(row["trace_id"])),
            domain=str(row["domain"]),
            prompt=str(row["prompt"]),
            response=str(row["response"]),
            accepted=bool(row["accepted"]),
            quality_score=float(row["quality_score"]),
            rejection_reason=row["rejection_reason"],
            teacher_model=str(row["teacher_model"]),
            created_at=raw_created_at,
            metadata=metadata,
        )
