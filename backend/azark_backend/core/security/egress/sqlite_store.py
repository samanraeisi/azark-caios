from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from core.security.durable_state import SQLiteSecurityState
from core.security.redaction import redact_sensitive_data

logger = logging.getLogger("AZARK.Security.SQLiteNetworkAuditStore")


def _value(value: Any) -> str:
    return str(value.value if hasattr(value, "value") else value)


class SQLiteNetworkAuditStore:
    """Durable local SQLite store for redacted network-policy audit events."""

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
                    INSERT OR IGNORE INTO network_audit_events
                        (event_id, occurred_at, session_id, task_id, profile, payload)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(event["event_id"]),
                        str(event["timestamp"]),
                        str(event.get("session_id", "unscoped")),
                        str(event.get("task_id", "unscoped")),
                        _value(event.get("authorized_profile", "")),
                        json.dumps(event, sort_keys=True, default=str),
                    ),
                )
            return True
        except Exception:
            logger.exception("Could not persist network audit event %s.", event_data.get("event_id"))
            return False

    async def store_event(self, event_data: Dict[str, Any]) -> bool:
        return self.store_event_sync(event_data)

    async def query_events(
        self,
        limit: int = 50,
        offset: int = 0,
        profile: Optional[str] = None,
        task_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        conditions: List[str] = []
        parameters: List[Any] = []
        if profile:
            conditions.append("LOWER(profile) = LOWER(?)")
            parameters.append(profile.split(".")[-1])
        if task_id:
            conditions.append("task_id = ?")
            parameters.append(task_id)
        if session_id:
            conditions.append("session_id = ?")
            parameters.append(session_id)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        with self._state.read() as connection:
            rows = connection.execute(
                f"""
                SELECT payload FROM network_audit_events
                {where}
                ORDER BY occurred_at DESC LIMIT ? OFFSET ?
                """,
                (*parameters, max(1, min(limit, 500)), max(0, offset)),
            ).fetchall()
        return [json.loads(row["payload"]) for row in rows]
