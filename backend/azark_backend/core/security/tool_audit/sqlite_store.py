from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from core.security.durable_state import SQLiteSecurityState
from core.security.redaction import redact_sensitive_data

logger = logging.getLogger("AZARK.Security.SQLiteToolAuditStore")


class SQLiteToolAuditStore:
    """Durable local SQLite store for redacted tool-execution audit events."""

    def __init__(self, path: Optional[str] = None) -> None:
        self._state = SQLiteSecurityState(path)

    async def connect(self) -> None:
        return None

    async def disconnect(self) -> None:
        self._state.close()

    def store_event_sync(self, event_data: Dict[str, Any]) -> bool:
        event = redact_sensitive_data(event_data)
        try:
            with self._state.transaction() as connection:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO tool_audit_events
                        (event_id, occurred_at, task_id, tool_name, outcome, risk_level, payload)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(event["event_id"]),
                        str(event["timestamp"]),
                        str(event.get("task_id", "unscoped")),
                        str(event["tool_name"]),
                        str(event["outcome"]),
                        str(event["risk_level"]),
                        json.dumps(event, sort_keys=True, default=str),
                    ),
                )
            return True
        except Exception:
            logger.exception("Could not persist tool audit event %s.", event_data.get("event_id"))
            return False

    async def store_event(self, event_data: Dict[str, Any]) -> bool:
        return self.store_event_sync(event_data)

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
        conditions: List[str] = []
        parameters: List[Any] = []
        if task_id:
            conditions.append("task_id = ?")
            parameters.append(task_id)
        if tool_name:
            conditions.append("tool_name = ?")
            parameters.append(tool_name)
        if outcome:
            conditions.append("outcome = ?")
            parameters.append(outcome)
        if risk_level:
            conditions.append("risk_level = ?")
            parameters.append(risk_level)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        with self._state.read() as connection:
            rows = connection.execute(
                f"""
                SELECT payload FROM tool_audit_events
                {where}
                ORDER BY occurred_at DESC LIMIT ? OFFSET ?
                """,
                (*parameters, max(1, min(limit, 500)), max(0, offset)),
            ).fetchall()
        return [json.loads(row["payload"]) for row in rows]
