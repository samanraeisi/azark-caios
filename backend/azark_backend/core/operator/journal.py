"""
Durable PostgreSQL and in-memory Task Journal for RoadMap Operator Lite MVP (AZK-R8).
Guarantees crash visibility by marking stale inflight tasks as INTERRUPTED on boot
without automatically replaying potentially state-changing operations.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import uuid4

import asyncpg

from core.operator.models import (
    INFLIGHT_OPERATOR_STATES,
    OperatorTaskRecord,
    OperatorTaskState,
)

logger = logging.getLogger("AZARK.Operator.TaskJournal")

TASK_JOURNAL_SCHEMA_QUERY = """
CREATE TABLE IF NOT EXISTS operator_task_journal (
    task_id VARCHAR(128) PRIMARY KEY,
    session_id VARCHAR(255) NOT NULL,
    instruction TEXT NOT NULL,
    engine VARCHAR(64) NOT NULL,
    state VARCHAR(64) NOT NULL,
    pending_approval_id VARCHAR(255),
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    record_payload JSONB NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_op_journal_updated_at
    ON operator_task_journal(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_op_journal_state
    ON operator_task_journal(state, updated_at DESC);
"""


class PostgresTaskJournalStore:
    """Durable PostgreSQL persistence backend for OperatorTaskRecord entries."""

    def __init__(self, dsn: str):
        self.dsn = dsn
        self.pool: Optional[asyncpg.Pool] = None

    async def connect(self) -> None:
        """Initializes connection pool and creates the task journal schema if missing."""
        try:
            self.pool = await asyncpg.create_pool(dsn=self.dsn, min_size=1, max_size=5)
            async with self.pool.acquire() as conn:
                await conn.execute(TASK_JOURNAL_SCHEMA_QUERY)
            logger.info("Connected to PostgreSQL Operator Task Journal store.")
        except Exception as exc:
            logger.warning(f"Could not connect to PostgreSQL Task Journal store: {exc}")
            self.pool = None

    async def disconnect(self) -> None:
        """Closes the underlying PostgreSQL connection pool."""
        if self.pool:
            await self.pool.close()
            self.pool = None

    async def upsert_task(self, record: OperatorTaskRecord) -> bool:
        """Persists or updates an OperatorTaskRecord atomically."""
        if not self.pool:
            return False

        payload_json = json.dumps(record.model_dump(mode="json"), default=str)
        query = """
        INSERT INTO operator_task_journal (
            task_id, session_id, instruction, engine, state,
            pending_approval_id, created_at, updated_at, record_payload
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb)
        ON CONFLICT (task_id) DO UPDATE SET
            state = EXCLUDED.state,
            pending_approval_id = EXCLUDED.pending_approval_id,
            updated_at = EXCLUDED.updated_at,
            record_payload = EXCLUDED.record_payload;
        """
        try:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    query,
                    record.task_id,
                    record.session_id,
                    record.instruction,
                    record.engine,
                    record.state.value,
                    record.pending_approval_id,
                    record.created_at,
                    record.updated_at,
                    payload_json,
                )
            return True
        except Exception as exc:
            logger.error(f"Failed to upsert task '{record.task_id}' in PostgreSQL: {exc}")
            return False

    async def get_task(self, task_id: str) -> Optional[OperatorTaskRecord]:
        """Retrieves a single task record by task_id."""
        if not self.pool:
            return None

        query = "SELECT record_payload FROM operator_task_journal WHERE task_id = $1;"
        try:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow(query, task_id)
            if not row:
                return None
            raw_payload = row["record_payload"]
            if isinstance(raw_payload, str):
                raw_payload = json.loads(raw_payload)
            return OperatorTaskRecord.model_validate(raw_payload)
        except Exception as exc:
            logger.error(f"Failed to read task '{task_id}' from PostgreSQL: {exc}")
            return None

    async def list_tasks(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        state: Optional[str] = None,
    ) -> List[OperatorTaskRecord]:
        """Lists tasks ordered by most recently updated."""
        if not self.pool:
            return []

        params: List[Any] = []
        where_clause = ""
        if state:
            params.append(state)
            where_clause = f"WHERE state = ${len(params)}"

        params.append(max(1, min(limit, 200)))
        limit_idx = len(params)
        params.append(max(0, offset))
        offset_idx = len(params)

        query = f"""
        SELECT record_payload
        FROM operator_task_journal
        {where_clause}
        ORDER BY updated_at DESC
        LIMIT ${limit_idx} OFFSET ${offset_idx};
        """
        try:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch(query, *params)
            records: List[OperatorTaskRecord] = []
            for row in rows:
                raw_payload = row["record_payload"]
                if isinstance(raw_payload, str):
                    raw_payload = json.loads(raw_payload)
                records.append(OperatorTaskRecord.model_validate(raw_payload))
            return records
        except Exception as exc:
            logger.error(f"Failed to list tasks from PostgreSQL: {exc}")
            return []

    async def mark_inflight_interrupted(self) -> int:
        """
        Transitions stale inflight tasks left over from a crash or restart into
        INTERRUPTED state without replaying them.
        """
        if not self.pool:
            return 0

        inflight_values = [s.value for s in INFLIGHT_OPERATOR_STATES]
        select_query = """
        SELECT record_payload
        FROM operator_task_journal
        WHERE state = ANY($1::varchar[]);
        """
        try:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch(select_query, inflight_values)
                updated_count = 0
                for row in rows:
                    raw_payload = row["record_payload"]
                    if isinstance(raw_payload, str):
                        raw_payload = json.loads(raw_payload)
                    rec = OperatorTaskRecord.model_validate(raw_payload)
                    rec.state = OperatorTaskState.INTERRUPTED
                    rec.updated_at = datetime.now(timezone.utc)
                    rec.error_message = (
                        "Task interrupted by backend restart/crash; automatic replay is disabled."
                    )
                    await self.upsert_task(rec)
                    updated_count += 1
            return updated_count
        except Exception as exc:
            logger.error(f"Failed during startup INTERRUPTED sweep: {exc}")
            return 0


class OperatorTaskJournal:
    """
    Hybrid Task Journal combining fast in-memory state tracking, durable PostgreSQL
    persistence, and WebSocket lifecycle broadcasting.
    """

    def __init__(self, store: Optional[PostgresTaskJournalStore] = None, max_memory_entries: int = 500):
        self._tasks: Dict[str, OperatorTaskRecord] = {}
        self._store: Optional[PostgresTaskJournalStore] = store
        self._max_entries = max_memory_entries

    def set_store(self, store: Optional[PostgresTaskJournalStore]) -> None:
        """Attaches or detaches a durable PostgreSQL store."""
        self._store = store

    def clear_memory(self) -> None:
        """Clears the in-memory task cache (for isolated tests)."""
        self._tasks.clear()

    def _broadcast_state_change(self, record: OperatorTaskRecord) -> None:
        try:
            from core.communication.ws_manager import ws_manager

            envelope = {
                "eventId": str(uuid4()),
                "eventType": "operator.task.state_changed",
                "schemaVersion": "1.0",
                "occurredAt": record.updated_at.isoformat(),
                "source": "operator.task_journal",
                "payload": record.to_summary_dict(),
            }
            ws_manager.broadcast_sync(envelope)
        except Exception as exc:
            logger.debug(f"WebSocket operator task telemetry skipped: {exc}")

    async def save(self, record: OperatorTaskRecord, *, broadcast: bool = True) -> OperatorTaskRecord:
        """Saves task state in memory, persists to PostgreSQL if connected, and emits WS event."""
        record.updated_at = datetime.now(timezone.utc)
        self._tasks[record.task_id] = record
        if len(self._tasks) > self._max_entries:
            oldest_key = next(iter(self._tasks))
            self._tasks.pop(oldest_key, None)

        if self._store and getattr(self._store, "pool", None):
            await self._store.upsert_task(record)

        if broadcast:
            self._broadcast_state_change(record)

        return record

    async def get_task(self, task_id: str) -> Optional[OperatorTaskRecord]:
        """Fetches task record from memory or falls back to PostgreSQL."""
        if task_id in self._tasks:
            return self._tasks[task_id]
        if self._store and getattr(self._store, "pool", None):
            rec = await self._store.get_task(task_id)
            if rec is not None:
                self._tasks[task_id] = rec
            return rec
        return None

    async def list_tasks(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        state: Optional[str] = None,
    ) -> List[OperatorTaskRecord]:
        """Lists tasks prioritizing PostgreSQL when active, otherwise in-memory cache."""
        if self._store and getattr(self._store, "pool", None):
            db_records = await self._store.list_tasks(limit=limit, offset=offset, state=state)
            if db_records:
                return db_records

        items = list(self._tasks.values())
        if state:
            items = [t for t in items if t.state.value == state]
        items.sort(key=lambda t: t.updated_at, reverse=True)
        return items[offset : offset + max(1, min(limit, 200))]

    async def recover_after_restart(self) -> int:
        """Marks any stale inflight tasks in memory and PostgreSQL as INTERRUPTED."""
        count = 0
        for rec in list(self._tasks.values()):
            if rec.state in INFLIGHT_OPERATOR_STATES:
                rec.state = OperatorTaskState.INTERRUPTED
                rec.updated_at = datetime.now(timezone.utc)
                rec.error_message = (
                    "Task interrupted by backend restart/crash; automatic replay is disabled."
                )
                count += 1

        if self._store and getattr(self._store, "pool", None):
            db_count = await self._store.mark_inflight_interrupted()
            count = max(count, db_count)

        if count > 0:
            logger.warning(f"OperatorTaskJournal marked {count} stale inflight task(s) as INTERRUPTED.")
        return count
