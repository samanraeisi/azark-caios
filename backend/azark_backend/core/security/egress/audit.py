"""
AZARK OS — SENTINEL-ARCHIVE Network Policy Audit Ledger (AG06-04).
Provides unified access to in-memory buffering and durable PostgreSQL event storage.
"""

from __future__ import annotations
import asyncio
from concurrent.futures import Future
from datetime import datetime, timezone
import logging
import os
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4
from pydantic import BaseModel, Field

from core.security.egress.types import NetworkProfile
from core.security.redaction import redact_sensitive_data

logger = logging.getLogger("AZARK.Security.AuditLedger")


class NetworkPolicyAuditEvent(BaseModel):
    """Immutable audit record emitted when a network policy is evaluated or enforced."""
    event_id: UUID = Field(default_factory=uuid4)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    session_id: str
    task_id: str
    requested_profile: NetworkProfile
    authorized_profile: NetworkProfile
    effective_network_mode: str
    decision_source: str  # system_default | owner_override | task_request | security_escalation
    reason: Optional[str] = None
    is_unrestricted: bool = False
    injected_destinations_count: int = 0
    masked_env_keys: List[str] = Field(default_factory=list)


class NetworkAuditLedger:
    """
    Local-first audit ledger with optional asynchronous PostgreSQL replication.
    """

    _events: List[NetworkPolicyAuditEvent] = []
    _max_entries: int = 500
    _store: Any = None
    _local_store: Any = None

    @classmethod
    def set_store(cls, store: Any) -> None:
        """Injects a persistent store (e.g. PostgresNetworkAuditStore)."""
        cls._store = store

    @classmethod
    def set_local_store(cls, store: Any) -> None:
        """Attaches the synchronous local durability layer used alongside remote storage."""
        cls._local_store = store

    @classmethod
    def record(cls, event: NetworkPolicyAuditEvent) -> None:
        event = NetworkPolicyAuditEvent.model_validate(
            redact_sensitive_data(event.model_dump(mode="json"))
        )
        cls._events.append(event)
        data = event.model_dump()
        if cls._local_store and cls._local_store is not cls._store:
            if not cls._local_store.store_event_sync(data):
                logger.error("Local durable network audit storage rejected event %s.", event.event_id)
        if cls._store:
            if hasattr(cls._store, "store_event_sync"):
                if not cls._store.store_event_sync(data):
                    logger.error("Durable network audit storage rejected event %s.", event.event_id)
            else:
                cls._schedule_persistence(data, str(event.event_id))

        # SENTINEL-TELEMETRY-STREAM: Broadcast event via WebSocketManager
        try:
            from core.communication.ws_manager import ws_manager
            json_payload = event.model_dump(mode="json")
            envelope = {
                "eventId": str(json_payload.get("event_id")),
                "eventType": "security.sentinel.audit_event",
                "schemaVersion": "1.0",
                "classification": "SECURITY_AUDIT",
                "occurredAt": json_payload.get("timestamp"),
                "source": "sentinel.network_audit",
                "payload": redact_sensitive_data(json_payload),
            }
            ws_manager.broadcast_sync(envelope)
        except Exception as e:
            logger.debug(f"WebSocket telemetry skipped: {e}")

    @staticmethod
    def _log_persistence_result(task: Any, event_id: Optional[str] = None) -> None:
        try:
            if task.result() is False:
                logger.error("Durable network audit storage rejected event %s.", event_id or "unknown")
        except Exception:
            logger.exception("Durable network audit persistence failed for event %s.", event_id or "unknown")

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
                future: Future[Any] = asyncio.run_coroutine_threadsafe(coroutine, owner_loop)
            except RuntimeError:
                coroutine.close()
                logger.exception(
                    "Could not dispatch durable network audit event %s to its owning loop.",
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
                logger.error("Durable network audit storage rejected event %s.", event_id)
        except Exception:
            logger.exception("Durable network audit persistence failed for event %s.", event_id)

    @classmethod
    def get_recent_events(
        cls,
        limit: int = 50,
        profile: Optional[str] = None,
        task_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Returns recent audit events, with immediate memory retrieval and
        filtering capabilities for fast API and dashboard consumption.
        """
        filtered = list(cls._events)
        if profile:
            filtered = [e for e in filtered if e.authorized_profile.value == profile]
        if task_id:
            filtered = [e for e in filtered if e.task_id == task_id]

        return [e.model_dump(mode="json") for e in reversed(filtered[-limit:])]


    @classmethod
    async def get_recent_events_async(
        cls,
        limit: int = 50,
        profile: Optional[str] = None,
        task_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Returns recent audit events, prioritizing durable PostgreSQL storage
        when connected, with automatic fallback to in-memory buffer.
        """
        if cls._store:
            try:
                db_events = await cls._store.query_events(
                    limit=limit,
                    profile=profile,
                    task_id=task_id,
                )
                if db_events:
                    return db_events
            except Exception as e:
                logger.warning(f"Failed to query audit events from persistent store: {e}")

        if cls._local_store and cls._local_store is not cls._store:
            try:
                local_events = await cls._local_store.query_events(
                    limit=limit,
                    profile=profile,
                    task_id=task_id,
                )
                if local_events:
                    return local_events
            except Exception as exc:
                logger.warning("Failed to query local network audit events: %s", exc)

        return cls.get_recent_events(limit=limit, profile=profile, task_id=task_id)

    @classmethod
    def clear(cls) -> None:
        """Clears in-memory audit events."""
        cls._events.clear()
