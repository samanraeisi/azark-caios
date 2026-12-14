"""
Append-only PostgreSQL persistence store for AZARK OS tool execution audit logs (AZK-R7).
"""

from __future__ import annotations

import json
import logging
import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

import asyncpg

logger = logging.getLogger("AZARK.Security.ToolAuditStore")

TOOL_AUDIT_SCHEMA_QUERY = """
CREATE EXTENSION IF NOT EXISTS "pgcrypto";

CREATE TABLE IF NOT EXISTS operator_tool_audit_events (
    event_id UUID PRIMARY KEY,
    timestamp TIMESTAMPTZ NOT NULL,
    task_id VARCHAR(255) NOT NULL,
    action_id VARCHAR(255) NOT NULL,
    tool_name VARCHAR(255) NOT NULL,
    risk_level VARCHAR(32) NOT NULL,
    outcome VARCHAR(64) NOT NULL,
    requires_human_approval BOOLEAN NOT NULL DEFAULT FALSE,
    approval_grant_id VARCHAR(255),
    action_fingerprint VARCHAR(128),
    latency_ms DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    sanitized_args JSONB NOT NULL DEFAULT '{}'::jsonb,
    evidence_summary TEXT,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX IF NOT EXISTS idx_tool_audit_timestamp
    ON operator_tool_audit_events(timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_tool_audit_task_id
    ON operator_tool_audit_events(task_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_tool_audit_tool_name
    ON operator_tool_audit_events(tool_name, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_tool_audit_outcome
    ON operator_tool_audit_events(outcome, timestamp DESC);

CREATE OR REPLACE FUNCTION enforce_operator_tool_audit_immutability()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'SECURITY ALERT: Modification or deletion of operator tool audit logs is strictly prohibited.';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_prevent_tool_audit_tampering ON operator_tool_audit_events;
CREATE TRIGGER trg_prevent_tool_audit_tampering
BEFORE UPDATE OR DELETE ON operator_tool_audit_events
FOR EACH ROW EXECUTE FUNCTION enforce_operator_tool_audit_immutability();
"""


class PostgresToolAuditStore:
    """Durable, tamper-resistant PostgreSQL backend for operator tool audit records."""

    def __init__(self, dsn: str):
        self.dsn = dsn
        self.pool: Optional[asyncpg.Pool] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    @property
    def owning_loop(self) -> Optional[asyncio.AbstractEventLoop]:
        loop = self._loop
        if loop is not None and loop.is_running() and not loop.is_closed():
            return loop
        return None

    async def connect(self) -> None:
        """Initializes connection pool and ensures append-only table and triggers exist."""
        self._loop = asyncio.get_running_loop()
        try:
            self.pool = await asyncpg.create_pool(dsn=self.dsn, min_size=1, max_size=5)
            async with self.pool.acquire() as conn:
                await conn.execute(TOOL_AUDIT_SCHEMA_QUERY)
            logger.info("Connected to PostgreSQL Tool Audit store and verified immutable schema.")
        except Exception as exc:
            logger.warning(f"Could not connect to PostgreSQL Tool Audit store: {exc}")
            self.pool = None
            self._loop = None

    async def disconnect(self) -> None:
        """Closes the underlying PostgreSQL connection pool."""
        pool, self.pool = self.pool, None
        try:
            if pool:
                await pool.close()
        finally:
            self._loop = None

    async def store_event(self, event_data: Dict[str, Any]) -> bool:
        """Inserts a single immutable tool audit record into PostgreSQL."""
        if not self.pool:
            return False

        raw_ts = event_data.get("timestamp")
        if isinstance(raw_ts, str):
            parsed_ts = datetime.fromisoformat(raw_ts)
        elif isinstance(raw_ts, datetime):
            parsed_ts = raw_ts
        else:
            parsed_ts = datetime.now(timezone.utc)

        outcome_val = event_data.get("outcome", "FAILED_EXECUTION")
        if hasattr(outcome_val, "value"):
            outcome_val = outcome_val.value

        query = """
        INSERT INTO operator_tool_audit_events (
            event_id, timestamp, task_id, action_id, tool_name,
            risk_level, outcome, requires_human_approval,
            approval_grant_id, action_fingerprint, latency_ms,
            sanitized_args, evidence_summary, error_message
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12::jsonb, $13, $14)
        ON CONFLICT (event_id) DO NOTHING;
        """
        try:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    query,
                    UUID(str(event_data["event_id"])),
                    parsed_ts,
                    str(event_data.get("task_id", "unscoped")),
                    str(event_data.get("action_id", "unscoped")),
                    str(event_data["tool_name"]),
                    str(event_data["risk_level"]),
                    str(outcome_val),
                    bool(event_data.get("requires_human_approval", False)),
                    event_data.get("approval_grant_id"),
                    event_data.get("action_fingerprint"),
                    float(event_data.get("latency_ms", 0.0)),
                    json.dumps(event_data.get("sanitized_args", {}), default=str),
                    event_data.get("evidence_summary"),
                    event_data.get("error_message"),
                )
            return True
        except Exception as exc:
            logger.error(f"Failed to persist tool audit record: {exc}")
            return False

    async def query_events(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        task_id: Optional[str] = None,
        tool_name: Optional[str] = None,
        outcome: Optional[str] = None,
        risk_level: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Queries immutable tool audit records with optional structured filters."""
        if not self.pool:
            return []

        conditions: List[str] = []
        params: List[Any] = []

        if task_id:
            params.append(task_id)
            conditions.append(f"task_id = ${len(params)}")
        if tool_name:
            params.append(tool_name)
            conditions.append(f"tool_name = ${len(params)}")
        if outcome:
            params.append(outcome)
            conditions.append(f"outcome = ${len(params)}")
        if risk_level:
            params.append(risk_level)
            conditions.append(f"risk_level = ${len(params)}")

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        params.append(max(1, min(limit, 500)))
        limit_idx = len(params)
        params.append(max(0, offset))
        offset_idx = len(params)

        query = f"""
        SELECT
            event_id, timestamp, task_id, action_id, tool_name,
            risk_level, outcome, requires_human_approval,
            approval_grant_id, action_fingerprint, latency_ms,
            sanitized_args, evidence_summary, error_message
        FROM operator_tool_audit_events
        {where_clause}
        ORDER BY timestamp DESC
        LIMIT ${limit_idx} OFFSET ${offset_idx};
        """

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(query, *params)

        results: List[Dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["event_id"] = str(item["event_id"])
            if isinstance(item.get("timestamp"), datetime):
                item["timestamp"] = item["timestamp"].isoformat()
            raw_args = item.get("sanitized_args")
            if isinstance(raw_args, str):
                try:
                    item["sanitized_args"] = json.loads(raw_args)
                except Exception:
                    item["sanitized_args"] = {}
            results.append(item)
        return results
