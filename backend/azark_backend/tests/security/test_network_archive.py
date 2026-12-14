from tests.conftest import TEST_ADMIN_KEY, TEST_VIEWER_KEY
"""
AZARK OS — SENTINEL-ARCHIVE Storage & Query Verification Suite (AG06-04).
Validates:
- PostgresNetworkAuditStore connection lifecycle and schema isolation.
- Structured schema serialization and insertion logic.
- Hybrid buffering behavior and graceful offline handling.
- Event filtering by task, profile, and limit.
"""

from datetime import datetime, timezone
from uuid import uuid4
import pytest

from core.security.egress import (
    NetworkProfile,
    NetworkPolicyAuditEvent,
    NetworkAuditLedger,
    PostgresNetworkAuditStore,
)


def test_audit_event_serialization_and_fields():
    """Verifies that NetworkPolicyAuditEvent correctly serializes all archive fields."""
    event = NetworkPolicyAuditEvent(
        session_id="sess-arc-1",
        task_id="task-arc-1",
        requested_profile=NetworkProfile.OPEN_BRIDGE,
        authorized_profile=NetworkProfile.OPEN_BRIDGE,
        effective_network_mode="bridge",
        decision_source="system_default",
        reason="Default execution",
        is_unrestricted=True,
        injected_destinations_count=0,
        masked_env_keys=["USER", "TOKEN"],
    )
    dump = event.model_dump()
    assert dump["session_id"] == "sess-arc-1"
    assert dump["is_unrestricted"] is True
    assert dump["masked_env_keys"] == ["USER", "TOKEN"]
    assert "event_id" in dump
    assert "timestamp" in dump


def test_audit_ledger_filtering_capabilities():
    """Verifies that NetworkAuditLedger accurately filters by profile and task_id."""
    NetworkAuditLedger.clear()

    e1 = NetworkPolicyAuditEvent(
        session_id="s1",
        task_id="t1",
        requested_profile=NetworkProfile.OPEN_BRIDGE,
        authorized_profile=NetworkProfile.OPEN_BRIDGE,
        effective_network_mode="bridge",
        decision_source="system_default",
    )
    e2 = NetworkPolicyAuditEvent(
        session_id="s2",
        task_id="t2",
        requested_profile=NetworkProfile.SENTINEL_EGRESS,
        authorized_profile=NetworkProfile.SENTINEL_EGRESS,
        effective_network_mode="bridge",
        decision_source="task_request",
    )
    NetworkAuditLedger.record(e1)
    NetworkAuditLedger.record(e2)

    all_events = NetworkAuditLedger.get_recent_events(limit=10)
    assert len(all_events) == 2

    filtered_egress = NetworkAuditLedger.get_recent_events(profile="sentinel_egress")
    assert len(filtered_egress) == 1
    assert filtered_egress[0]["task_id"] == "t2"

    filtered_task = NetworkAuditLedger.get_recent_events(task_id="t1")
    assert len(filtered_task) == 1
    assert filtered_task[0]["authorized_profile"] == "open_bridge"


@pytest.mark.asyncio
async def test_postgres_store_handles_unreachable_db_gracefully():
    """Confirms PostgresNetworkAuditStore fails closed without crashing runtime when DB is down."""
    store = PostgresNetworkAuditStore(dsn="postgresql://invalid_user:invalid_pass@127.0.0.1:9999/invalid_db")
    # connect should catch connection errors and keep pool None
    await store.connect()
    assert store.pool is None

    # Storing an event should return False rather than raising an uncaught exception
    fake_event = {
        "event_id": uuid4(),
        "timestamp": datetime.now(timezone.utc),
        "session_id": "s-offline",
        "task_id": "t-offline",
        "requested_profile": "open_bridge",
        "authorized_profile": "open_bridge",
        "effective_network_mode": "bridge",
        "decision_source": "system_default",
    }
    success = await store.store_event(fake_event)
    assert success is False

    results = await store.query_events()
    assert results == []

    await store.disconnect()


def test_api_network_status_filtering_and_owner_audit_trail():
    """Validates query param filtering on status API and automatic audit recording on override."""
    from fastapi.testclient import TestClient
    from api.server import app
    from core.security.egress import NetworkAuditLedger

    NetworkAuditLedger.clear()
    
    # Context manager triggers FastAPI lifespan (DB init)
    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {TEST_ADMIN_KEY}"}

        post_res = client.post("/api/nexus/security/network/override", json={"override_profile": "sentinel_egress"}, headers=headers)
        assert post_res.status_code == 200
        data = post_res.json()
        assert data["active_owner_override"] == "sentinel_egress"

        events = NetworkAuditLedger.get_recent_events(limit=10)
        assert len(events) >= 1
        assert events[0]["decision_source"] == "owner_override"

        get_res = client.get("/api/nexus/security/network/status?profile=sentinel_egress", headers={"X-AZARK-API-KEY": TEST_VIEWER_KEY})
        assert get_res.status_code == 200
        filtered_events = get_res.json()["recent_audit_events"]
        assert len(filtered_events) >= 1

        client.post("/api/nexus/security/network/override", json={"clear_override": True}, headers=headers)


@pytest.mark.asyncio
async def test_audit_ledger_persistent_retrieval_after_memory_wipe():
    """Validates that get_recent_events_async retrieves records from PostgreSQL when in-memory buffer is wiped."""
    import os
    from core.security.egress.store import PostgresNetworkAuditStore

    dsn = os.getenv("POSTGRES_URL", "postgresql://azark_user:dev_secret_password_2026@localhost:15432/azark_db")
    store = PostgresNetworkAuditStore(dsn)
    await store.connect()
    if not store.pool:
        pytest.skip("PostgreSQL azark_postgres container unreachable")

    NetworkAuditLedger.set_store(store)
    NetworkAuditLedger.clear()

    test_task = f"task-verify-wipe-{uuid4().hex[:6]}"
    event = NetworkPolicyAuditEvent(
        session_id="sess-wipe-test",
        task_id=test_task,
        requested_profile=NetworkProfile.SENTINEL_EGRESS,
        authorized_profile=NetworkProfile.SENTINEL_EGRESS,
        effective_network_mode="bridge",
        decision_source="owner_override",
        reason="Testing persistent retrieval after in-memory purge",
    )
    await store.store_event(event.model_dump())

    # Wipe memory buffer to simulate process restart
    NetworkAuditLedger.clear()
    assert len(NetworkAuditLedger.get_recent_events()) == 0

    # Async path must recover data directly from PostgreSQL
    recovered = await NetworkAuditLedger.get_recent_events_async(limit=10, task_id=test_task)
    assert len(recovered) >= 1
    assert recovered[0]["task_id"] == test_task
    assert recovered[0]["authorized_profile"] == "sentinel_egress"

    await store.disconnect()


@pytest.mark.asyncio
async def test_worker_thread_network_audit_persists_on_postgres_owner_loop():
    import asyncio
    import os

    from core.security.egress.store import PostgresNetworkAuditStore

    dsn = os.getenv(
        "POSTGRES_URL",
        "postgresql://azark_user:dev_secret_password_2026@localhost:15432/azark_db",
    )
    store = PostgresNetworkAuditStore(dsn)
    await store.connect()
    if store.pool is None:
        pytest.skip("PostgreSQL instance on localhost:15432 is not reachable.")

    previous_store = NetworkAuditLedger._store
    task_id = f"network-worker-loop-{uuid4().hex}"
    event = NetworkPolicyAuditEvent(
        session_id="worker-loop-regression",
        task_id=task_id,
        requested_profile=NetworkProfile.OPEN_BRIDGE,
        authorized_profile=NetworkProfile.OPEN_BRIDGE,
        effective_network_mode="bridge",
        decision_source="system_default",
        reason="Cross-thread network audit persistence regression.",
    )
    try:
        assert store.owning_loop is asyncio.get_running_loop()
        NetworkAuditLedger.set_store(store)
        await asyncio.to_thread(NetworkAuditLedger.record, event)

        persisted = []
        for _ in range(30):
            persisted = await store.query_events(limit=10, task_id=task_id)
            if any(row["event_id"] == str(event.event_id) for row in persisted):
                break
            await asyncio.sleep(0.05)

        assert any(row["event_id"] == str(event.event_id) for row in persisted)
    finally:
        NetworkAuditLedger.set_store(previous_store)
        await store.disconnect()
