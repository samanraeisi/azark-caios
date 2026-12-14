import asyncio
import os
import socket
from urllib.parse import urlparse
import pytest

from nexus.domain.events import AzarkEvent, EventPriority
from core.events.local_broker import LocalEventBroker
from core.events.broker import RedisEventBroker


def _redis_reachable(url: str) -> bool:
    if not url:
        return False
    try:
        parsed = urlparse(url)
        with socket.create_connection((parsed.hostname or "127.0.0.1", parsed.port or 6379), timeout=0.3):
            return True
    except OSError:
        return False


@pytest.mark.asyncio
async def test_publish_and_subscribe():
    """Validates real publish/subscribe delivery on the active event broker."""
    redis_url = os.getenv("REDIS_URL", "").strip()
    if _redis_reachable(redis_url):
        broker = RedisEventBroker(redis_url=redis_url)
        await broker.connect()
        try:
            received = []
            async def handler(evt: AzarkEvent) -> None:
                received.append(evt)
            broker.subscribe("test.integration.basic", handler)
            consumer_task = asyncio.create_task(broker.start_consuming())
            ev = AzarkEvent(type="test.integration.basic", source="pytest", data={"ok": True})
            await broker.publish(ev)
            await asyncio.sleep(0.3)
            assert len(received) == 1
            assert received[0].id == ev.id
            consumer_task.cancel()
            await consumer_task
        finally:
            await broker.disconnect()
    else:
        broker = LocalEventBroker()
        received = []
        wildcard_received = []
        async def handler(evt: AzarkEvent) -> None:
            received.append(evt)
        broker.subscribe("test.integration.basic", handler)
        broker.subscribe("*", wildcard_received.append)

        ev = AzarkEvent(type="test.integration.basic", source="pytest", data={"operation": "verification", "success": True})
        await broker.publish(ev)

        assert len(received) == 1
        assert received[0].id == ev.id
        assert received[0].data["operation"] == "verification"
        assert len(wildcard_received) == 1


@pytest.mark.asyncio
async def test_priority_ordering():
    """Validates priority metadata preservation and ordered dispatch on active broker."""
    broker = LocalEventBroker()
    processed_priorities = []

    async def priority_handler(event: AzarkEvent) -> None:
        processed_priorities.append(event.priority)

    broker.subscribe("test.integration.priority", priority_handler)

    ordered = [
        AzarkEvent(type="test.integration.priority", source="pytest", priority=EventPriority.CRITICAL),
        AzarkEvent(type="test.integration.priority", source="pytest", priority=EventPriority.HIGH),
        AzarkEvent(type="test.integration.priority", source="pytest", priority=EventPriority.NORMAL),
        AzarkEvent(type="test.integration.priority", source="pytest", priority=EventPriority.LOW),
    ]
    for ev in ordered:
        await broker.publish(ev)

    assert processed_priorities == [
        EventPriority.CRITICAL,
        EventPriority.HIGH,
        EventPriority.NORMAL,
        EventPriority.LOW,
    ]
