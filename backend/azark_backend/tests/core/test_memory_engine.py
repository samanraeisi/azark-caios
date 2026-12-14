import asyncio
import os
from typing import AsyncGenerator
import pytest
import pytest_asyncio

from core.memory.schemas import EpisodicRecord
from core.memory.episodic import PostgresEpisodicMemory
from core.memory.semantic import QdrantSemanticMemory

TEST_PG_DSN = os.getenv(
    "POSTGRES_URL",
    "postgresql://azark_user:dev_secret_password_2026@localhost:15432/azark_db",
)
TEST_QDRANT_HOST = os.getenv("QDRANT_HOST", "localhost")
TEST_QDRANT_PORT = int(os.getenv("QDRANT_PORT", "16333"))
TEST_AGENT_ID = "pytest-agent-alpha"


@pytest_asyncio.fixture
async def episodic_db() -> AsyncGenerator[PostgresEpisodicMemory, None]:
    """Provides a live PostgreSQL episodic memory instance with scoped row cleanup."""
    db = PostgresEpisodicMemory(dsn=TEST_PG_DSN)
    await db.connect()
    await db.init_db()

    async with db.pool.acquire() as conn:
        await conn.execute("DELETE FROM episodic_memory WHERE agent_id = $1;", TEST_AGENT_ID)

    yield db

    async with db.pool.acquire() as conn:
        await conn.execute("DELETE FROM episodic_memory WHERE agent_id = $1;", TEST_AGENT_ID)
    await db.disconnect()


@pytest_asyncio.fixture
async def semantic_db() -> AsyncGenerator[QdrantSemanticMemory, None]:
    """Provides a live Qdrant semantic memory instance on an isolated test collection."""
    db = QdrantSemanticMemory(host=TEST_QDRANT_HOST, port=TEST_QDRANT_PORT)
    test_collection = "test_agent_memory"

    try:
        await db.client.delete_collection(test_collection)
    except Exception:
        pass

    await db.init_collection(collection_name=test_collection, vector_size=3)

    yield db

    await db.client.delete_collection(test_collection)
    await db.disconnect()


@pytest.mark.asyncio
async def test_episodic_timeline_storage(episodic_db: PostgresEpisodicMemory):
    """Validates insertion and chronological ordering of episodic memories on live PostgreSQL."""
    record_1 = EpisodicRecord(
        agent_id=TEST_AGENT_ID,
        session_id="session-1",
        event_type="thought",
        content="Analyzing market volume.",
        importance_score=0.6,
        metadata={"indicator": "RSI"},
    )
    await asyncio.sleep(0.05)
    record_2 = EpisodicRecord(
        agent_id=TEST_AGENT_ID,
        session_id="session-1",
        event_type="action",
        content="Executing trade command.",
        importance_score=0.9,
        metadata={"order_type": "LIMIT"},
    )

    await episodic_db.store_event(record_1)
    await episodic_db.store_event(record_2)

    timeline = await episodic_db.get_recent_timeline(agent_id=TEST_AGENT_ID, limit=10)
    assert len(timeline) == 2
    assert timeline[0].id == record_2.id
    assert timeline[1].id == record_1.id
    assert timeline[0].importance_score == pytest.approx(0.9)


@pytest.mark.asyncio
async def test_episodic_nonblocking_write_from_worker_thread(episodic_db: PostgresEpisodicMemory):
    """Persists a worker-thread lesson on the event loop that owns the PostgreSQL pool."""
    record = EpisodicRecord(
        agent_id=TEST_AGENT_ID,
        session_id="autonomous-worker-thread",
        event_type="autonomous.cycle.committed",
        content="A verified isolated-worktree change was committed.",
        importance_score=0.75,
        metadata={"goal": "worker-thread persistence", "verdict": "committed"},
    )

    scheduled = await asyncio.to_thread(episodic_db.store_event_nonblocking, record)
    assert scheduled is True

    async def record_is_visible() -> bool:
        timeline = await episodic_db.get_recent_timeline(agent_id=TEST_AGENT_ID, limit=20)
        return any(item.id == record.id for item in timeline)

    async with asyncio.timeout(5):
        while not await record_is_visible():
            await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_semantic_vector_upsert_and_search(semantic_db: QdrantSemanticMemory):
    """Validates vector upsertion, metadata injection, and agent-isolated search on live Qdrant."""
    test_collection = "test_agent_memory"
    test_agent = "agent-beta"

    await semantic_db.upsert_memory(
        collection_name=test_collection,
        agent_id=test_agent,
        vector=[0.1, 0.2, 0.3],
        payload={"concept": "risk_management"},
    )

    results = await semantic_db.search_similar(
        collection_name=test_collection,
        query_vector=[0.1, 0.2, 0.29],
        agent_id=test_agent,
        limit=1,
        score_threshold=0.8,
    )

    assert len(results) == 1
    retrieved_memory = results[0]
    assert retrieved_memory.agent_id == test_agent
    assert retrieved_memory.payload["concept"] == "risk_management"
    assert "timestamp" in retrieved_memory.payload
    assert retrieved_memory.salience_score > 0.8
