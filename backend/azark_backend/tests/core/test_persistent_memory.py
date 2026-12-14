import os
import pytest

from core.events.local_broker import LocalEventBroker
from core.memory.episodic import PostgresEpisodicMemory
from core.memory.fallbacks import InMemoryGraphMemory, InMemorySemanticMemory
from core.memory.manager import MemoryManager
from core.memory.schemas import EpisodicRecord

TEST_PG_DSN = os.getenv(
    "POSTGRES_URL",
    "postgresql://azark_user:dev_secret_password_2026@localhost:15432/azark_db",
)
TEST_AGENT_ID = "pytest-persistent-agent"


@pytest.mark.asyncio
async def test_persistent_memory_write_and_read():
    """Validates real PostgreSQL episodic persistence through MemoryManager."""
    episodic = PostgresEpisodicMemory(dsn=TEST_PG_DSN)
    manager = MemoryManager(
        episodic_db=episodic,
        semantic_db=InMemorySemanticMemory(),
        graph_db=InMemoryGraphMemory(),
        event_broker=LocalEventBroker(),
    )
    await episodic.connect()
    await episodic.init_db()

    try:
        async with episodic.pool.acquire() as conn:
            await conn.execute("DELETE FROM episodic_memory WHERE agent_id = $1;", TEST_AGENT_ID)

        rec1 = EpisodicRecord(
            agent_id=TEST_AGENT_ID,
            session_id="trading_session_01",
            event_type="user_message",
            content="How is the market performance?",
            importance_score=0.5,
        )
        rec2 = EpisodicRecord(
            agent_id=TEST_AGENT_ID,
            session_id="trading_session_01",
            event_type="ai_response",
            content="The stock market is stable.",
            importance_score=0.7,
        )
        await episodic.store_event(rec1)
        await episodic.store_event(rec2)

        result = await manager.retrieve_hybrid_context(
            agent_id=TEST_AGENT_ID,
            query_vector=[0.0] * 3,
            query_text="market performance",
        )
        contents = [r.content for r in result.episodic_records]
        assert "How is the market performance?" in contents
        assert "The stock market is stable." in contents
    finally:
        async with episodic.pool.acquire() as conn:
            await conn.execute("DELETE FROM episodic_memory WHERE agent_id = $1;", TEST_AGENT_ID)
        await episodic.disconnect()
