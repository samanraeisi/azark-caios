from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional


def security_state_path(path: Optional[str] = None) -> str:
    configured = path or os.environ.get("AZARK_SECURITY_STATE_DB")
    if configured:
        return configured
    return str(Path(__file__).resolve().parents[2] / ".azark_security_state" / "state.sqlite3")


class SQLiteSecurityState:
    def __init__(self, path: Optional[str] = None) -> None:
        self.path = security_state_path(path)
        self._lock = threading.RLock()
        if self.path != ":memory:":
            db_path = Path(self.path).expanduser().resolve()
            db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.path = str(db_path)
        existed = self.path == ":memory:" or Path(self.path).exists()
        self._connection = sqlite3.connect(
            self.path,
            timeout=30,
            isolation_level=None,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA busy_timeout = 30000")
        if self.path != ":memory:":
            self._connection.execute("PRAGMA journal_mode = WAL")
            self._connection.execute("PRAGMA synchronous = FULL")
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS approval_requests (
                request_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                status TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                payload TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_approval_requests_status_expiry
                ON approval_requests(status, expires_at);
            CREATE TABLE IF NOT EXISTS approval_transitions (
                transition_id INTEGER PRIMARY KEY AUTOINCREMENT,
                request_id TEXT NOT NULL,
                status TEXT NOT NULL,
                changed_at TEXT NOT NULL,
                decided_by TEXT,
                reason TEXT,
                grant_id TEXT,
                payload TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_approval_transitions_request
                ON approval_transitions(request_id, transition_id);
            CREATE TRIGGER IF NOT EXISTS prevent_approval_transition_update
                BEFORE UPDATE ON approval_transitions
                BEGIN
                    SELECT RAISE(ABORT, 'Approval transitions are append-only.');
                END;
            CREATE TRIGGER IF NOT EXISTS prevent_approval_transition_delete
                BEFORE DELETE ON approval_transitions
                BEGIN
                    SELECT RAISE(ABORT, 'Approval transitions are append-only.');
                END;
            CREATE TABLE IF NOT EXISTS trusted_execution_grants (
                grant_id TEXT PRIMARY KEY,
                agent_id TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                consumed INTEGER NOT NULL DEFAULT 0,
                payload TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_trusted_grants_agent_expiry
                ON trusted_execution_grants(agent_id, expires_at);
            CREATE TABLE IF NOT EXISTS consumed_nonces (
                namespace TEXT NOT NULL,
                nonce TEXT NOT NULL,
                consumed_at TEXT NOT NULL,
                PRIMARY KEY(namespace, nonce)
            );
            CREATE TABLE IF NOT EXISTS tool_audit_events (
                event_id TEXT PRIMARY KEY,
                occurred_at TEXT NOT NULL,
                task_id TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                outcome TEXT NOT NULL,
                risk_level TEXT NOT NULL,
                payload TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_tool_audit_events_time
                ON tool_audit_events(occurred_at);
            CREATE TRIGGER IF NOT EXISTS prevent_tool_audit_update
                BEFORE UPDATE ON tool_audit_events
                BEGIN
                    SELECT RAISE(ABORT, 'Tool audit events are append-only.');
                END;
            CREATE TRIGGER IF NOT EXISTS prevent_tool_audit_delete
                BEFORE DELETE ON tool_audit_events
                BEGIN
                    SELECT RAISE(ABORT, 'Tool audit events are append-only.');
                END;
            CREATE TABLE IF NOT EXISTS network_audit_events (
                event_id TEXT PRIMARY KEY,
                occurred_at TEXT NOT NULL,
                session_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                profile TEXT NOT NULL,
                payload TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_network_audit_events_time
                ON network_audit_events(occurred_at);
            CREATE TRIGGER IF NOT EXISTS prevent_network_audit_update
                BEFORE UPDATE ON network_audit_events
                BEGIN
                    SELECT RAISE(ABORT, 'Network audit events are append-only.');
                END;
            CREATE TRIGGER IF NOT EXISTS prevent_network_audit_delete
                BEFORE DELETE ON network_audit_events
                BEGIN
                    SELECT RAISE(ABORT, 'Network audit events are append-only.');
                END;
            """
        )
        if not existed and self.path != ":memory:":
            os.chmod(self.path, 0o600)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield self._connection
                self._connection.commit()
            except BaseException:
                self._connection.rollback()
                raise

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            yield self._connection

    def close(self) -> None:
        with self._lock:
            self._connection.close()
