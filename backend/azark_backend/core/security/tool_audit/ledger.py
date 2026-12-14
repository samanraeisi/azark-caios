"""
Central Operator Tool Execution Audit Ledger (AZK-R7).
Combines bounded in-memory buffering, durable PostgreSQL storage, and real-time WebSocket streaming.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

from core.security.tool_audit.models import ToolExecutionAuditEvent, sanitize_tool_arguments
from core.security.redaction import redact_sensitive_data

logger = logging.getLogger("AZARK.Security.ToolAuditLedger")


class OperatorToolAuditLedger:
    """
    Authoritative audit ledger recording every tool boundary crossing across AZARK OS.
    """

    _events: List[ToolExecutionAuditEvent] = []
    _max_entries: int = 1000
    _store: Any = None
    _local_store: Any = None

    @classmethod
    def set_store(cls, store: Any) -> None:
        """Attaches a durable storage backend such as PostgresToolAuditStore."""
        cls._store = store

    @classmethod
    def set_local_store(cls, store: Any) -> None:
        """Attaches the synchronous local durability layer used alongside remote storage."""
        cls._local_store = store

    @classmethod
    def clear_memory(cls) -> None:
        """Clears the in-memory ring buffer (intended for isolated test suites)."""
        cls._events.clear()

    @classmethod
    def record(cls, event: ToolExecutionAuditEvent) -> None:
        """
        Synchronously appends the audit event to the bounded memory buffer and schedules
        durable database persistence and WebSocket telemetry broadcast.
        """
        event_data = event.model_dump(mode="json")
        event_data["sanitized_args"] = sanitize_tool_arguments(event_data.get("sanitized_args", {}))
        event_data["evidence_summary"] = redact_sensitive_data(event_data.get("evidence_summary"))
        event_data["error_message"] = redact_sensitive_data(event_data.get("error_message"))
        event = ToolExecutionAuditEvent.model_validate(event_data)
        cls._events.append(event)
        if len(cls._events) > cls._max_entries:
            del cls._events[: len(cls._events) - cls._max_entries]

        data = event.model_dump()
        if cls._local_store and cls._local_store is not cls._store:
            if not cls._local_store.store_event_sync(data):
                logger.error("Local durable tool audit storage rejected event %s.", event.event_id)
        if cls._store:
            if hasattr(cls._store, "store_event_sync"):
                if not cls._store.store_event_sync(data):
                    logger.error("Durable tool audit storage rejected event %s.", event.event_id)
            else:
                cls._schedule_persistence(data, str(event.event_id))

        try:
            from core.communication.ws_manager import ws_manager

            json_payload = redact_sensitive_data(event.model_dump(mode="json"))
            envelope = {
                "eventId": str(json_payload.get("event_id")),
                "eventType": "security.tool.audit_event",
                "schemaVersion": "1.0",
                "classification": "SECURITY_AUDIT",
                "occurredAt": json_payload.get("timestamp"),
                "source": "security.tool_audit",
                "payload": json_payload,
            }
            ws_manager.broadcast_sync(envelope)
        except Exception as exc:
            logger.debug(f"WebSocket tool audit telemetry skipped: {exc}")

    @staticmethod
    def _log_persistence_result(task: Any, event_id: Optional[str] = None) -> None:
        try:
            if task.result() is False:
                logger.error("Durable tool audit storage rejected event %s.", event_id or "unknown")
        except Exception:
            logger.exception("Durable tool audit persistence failed for event %s.", event_id or "unknown")

    @classmethod
    def _schedule_persistence(cls, data: Dict[str, Any], event_id: str) -> None:
        store = cls._store
        if store is None:
            return

        coroutine = store.store_event(data)
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None

        owner_loop = getattr(store, "owning_loop", None)
        owner_is_active = (
            owner_loop is not None and owner_loop.is_running() and not owner_loop.is_closed()
        )
        if owner_is_active and owner_loop is not current_loop:
            try:
                future = asyncio.run_coroutine_threadsafe(coroutine, owner_loop)
            except RuntimeError:
                coroutine.close()
                logger.exception(
                    "Could not dispatch durable tool audit event %s to its owning loop.",
                    event_id,
                )
                return
            future.add_done_callback(
                lambda completed: cls._log_persistence_result(completed, event_id)
            )
            return

        if current_loop is not None:
            task = current_loop.create_task(coroutine)
            task.add_done_callback(
                lambda completed: cls._log_persistence_result(completed, event_id)
            )
            return

        try:
            persisted = asyncio.run(coroutine)
            if persisted is False:
                logger.error("Durable tool audit storage rejected event %s.", event_id)
        except Exception:
            logger.exception("Durable tool audit persistence failed for event %s.", event_id)

    @classmethod
    def get_recent_events(
        cls,
        *,
        limit: int = 50,
        offset: int = 0,
        task_id: Optional[str] = None,
        tool_name: Optional[str] = None,
        outcome: Optional[str] = None,
        risk_level: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Returns filtered audit records from the in-memory buffer in reverse chronological order."""
        filtered = list(cls._events)
        if task_id:
            filtered = [e for e in filtered if e.task_id == task_id]
        if tool_name:
            filtered = [e for e in filtered if e.tool_name == tool_name]
        if outcome:
            filtered = [e for e in filtered if e.outcome.value == outcome]
        if risk_level:
            filtered = [e for e in filtered if e.risk_level == risk_level]

        reversed_items = list(reversed(filtered))
        sliced = reversed_items[offset : offset + max(1, min(limit, 500))]
        return [e.model_dump(mode="json") for e in sliced]

    @classmethod
    async def get_recent_events_async(
        cls,
        *,
        limit: int = 50,
        offset: int = 0,
        task_id: Optional[str] = None,
        tool_name: Optional[str] = None,
        outcome: Optional[str] = None,
        risk_level: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Queries durable PostgreSQL storage when connected, falling back automatically
        to the in-memory ring buffer if persistent storage is offline.
        """
        if cls._store:
            try:
                stored_events = await cls._store.query_events(
                    limit=limit,
                    offset=offset,
                    task_id=task_id,
                    tool_name=tool_name,
                    outcome=outcome,
                    risk_level=risk_level,
                )
                if stored_events:
                    return stored_events
            except Exception as exc:
                logger.warning("Failed to query tool audit events from durable storage: %s", exc)

        if cls._local_store and cls._local_store is not cls._store:
            try:
                local_events = await cls._local_store.query_events(
                    limit=limit,
                    offset=offset,
                    task_id=task_id,
                    tool_name=tool_name,
                    outcome=outcome,
                    risk_level=risk_level,
                )
                if local_events:
                    return local_events
            except Exception as exc:
                logger.warning("Failed to query local tool audit events: %s", exc)

        return cls.get_recent_events(
            limit=limit,
            offset=offset,
            task_id=task_id,
            tool_name=tool_name,
            outcome=outcome,
            risk_level=risk_level,
        )
