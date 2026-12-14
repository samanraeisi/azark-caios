import asyncio
import json
import logging
from concurrent.futures import Future
from typing import List, Optional

import asyncpg

from .schemas import EpisodicRecord

logger = logging.getLogger(__name__)


class PostgresEpisodicMemory:
    """
    Manages asynchronous connections and queries to PostgreSQL for storing
    and retrieving the exact chronological timeline of agent experiences.
    """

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
        """Initializes the asyncpg connection pool."""
        self._loop = asyncio.get_running_loop()
        try:
            self.pool = await asyncpg.create_pool(dsn=self.dsn, min_size=2, max_size=10)
            logger.info("Connected to PostgreSQL Episodic Memory pool successfully.")
        except Exception as e:
            self._loop = None
            logger.critical(f"Failed to connect to PostgreSQL: {str(e)}")
            raise

    async def disconnect(self) -> None:
        """Safely closes the connection pool."""
        pool, self.pool = self.pool, None
        try:
            if pool:
                await pool.close()
                logger.info("Disconnected from PostgreSQL Episodic Memory.")
        finally:
            self._loop = None

    async def init_db(self) -> None:
        """
        Creates the required tables and indexes if they do not exist.
        Optimized with indexes on agent_id and created_at for fast timeline retrieval.
        """
        if not self.pool:
            raise RuntimeError("Database pool is not initialized. Call connect() first.")

        schema_query = """
        CREATE TABLE IF NOT EXISTS episodic_memory (
            id UUID PRIMARY KEY,
            agent_id VARCHAR(255) NOT NULL,
            session_id VARCHAR(255) NOT NULL,
            event_type VARCHAR(255) NOT NULL,
            content TEXT NOT NULL,
            importance_score DOUBLE PRECISION NOT NULL,
            created_at TIMESTAMPTZ NOT NULL,
            metadata JSONB NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_episodic_agent_id ON episodic_memory(agent_id);
        CREATE INDEX IF NOT EXISTS idx_episodic_created_at ON episodic_memory(created_at DESC);
        """
        async with self.pool.acquire() as conn:
            await conn.execute(schema_query)
        logger.info("PostgreSQL Episodic memory schema verified and initialized.")

    async def store_event(self, record: EpisodicRecord) -> None:
        """Inserts a new episodic memory record into the database."""
        if not self.pool:
            raise RuntimeError("Database pool is not initialized.")
        owner_loop = self.owning_loop
        current_loop = asyncio.get_running_loop()
        if owner_loop is not None and current_loop is not owner_loop:
            raise RuntimeError(
                "Episodic memory writes must run on the PostgreSQL pool's owning loop; "
                "use store_event_nonblocking() across threads."
            )

        metadata = {
            **record.metadata,
            "tenant_id": record.tenant_id,
            "sensitivity": record.sensitivity,
        }
        insert_query = """
        INSERT INTO episodic_memory
        (id, agent_id, session_id, event_type, content, importance_score, created_at, metadata)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        """
        async with self.pool.acquire() as conn:
            await conn.execute(
                insert_query,
                record.id,
                record.agent_id,
                record.session_id,
                record.event_type,
                record.content,
                record.importance_score,
                record.created_at,
                json.dumps(metadata)
            )

    def store_event_nonblocking(self, record: EpisodicRecord) -> bool:
        """Schedules a durable write on the event loop that owns the asyncpg pool."""
        owner_loop = self.owning_loop
        if self.pool is None or owner_loop is None:
            logger.error("Cannot schedule episodic memory write without an active owning loop.")
            return False

        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None

        coroutine = self.store_event(record)
        if current_loop is owner_loop:
            task = owner_loop.create_task(coroutine)
            task.add_done_callback(self._log_scheduled_write_result)
            return True

        try:
            future = asyncio.run_coroutine_threadsafe(coroutine, owner_loop)
        except RuntimeError:
            coroutine.close()
            logger.exception("Could not dispatch episodic memory write to its owning loop.")
            return False
        future.add_done_callback(self._log_scheduled_write_result)
        return True

    @staticmethod
    def _log_scheduled_write_result(task: Future | asyncio.Task) -> None:
        try:
            task.result()
        except Exception:
            logger.exception("Scheduled episodic memory write failed.")

    async def get_recent_timeline(self, agent_id: str, limit: int = 10) -> List[EpisodicRecord]:
        """Retrieves the most recent events for a specific agent."""
        if not self.pool:
            raise RuntimeError("Database pool is not initialized.")

        select_query = """
        SELECT id, agent_id, session_id, event_type, content, importance_score, created_at, metadata
        FROM episodic_memory
        WHERE agent_id = $1
        ORDER BY created_at DESC
        LIMIT $2
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(select_query, agent_id, limit)

        records = []
        for row in rows:
            metadata = json.loads(row["metadata"])
            records.append(
                EpisodicRecord(
                    id=row["id"],
                    agent_id=row["agent_id"],
                    session_id=row["session_id"],
                    event_type=row["event_type"],
                    content=row["content"],
                    importance_score=row["importance_score"],
                    tenant_id=metadata.get("tenant_id", "local"),
                    sensitivity=metadata.get("sensitivity", "internal"),
                    created_at=row["created_at"],
                    metadata=metadata,
                )
            )
        return records

    async def get_recent_timeline_for_tenant(self, tenant_id: str, limit: int = 10) -> List[EpisodicRecord]:
        """Retrieves recent episodic events within one configured tenant scope."""
        if not self.pool:
            raise RuntimeError("Database pool is not initialized.")

        query = """
        SELECT id, agent_id, session_id, event_type, content, importance_score, created_at, metadata
        FROM episodic_memory
        WHERE COALESCE(metadata->>'tenant_id', 'local') = $1
        ORDER BY created_at DESC
        LIMIT $2
        """
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(query, tenant_id, limit)

        records = []
        for row in rows:
            metadata = json.loads(row["metadata"])
            records.append(
                EpisodicRecord(
                    id=row["id"],
                    agent_id=row["agent_id"],
                    session_id=row["session_id"],
                    tenant_id=metadata.get("tenant_id", "local"),
                    event_type=row["event_type"],
                    content=row["content"],
                    importance_score=row["importance_score"],
                    sensitivity=metadata.get("sensitivity", "internal"),
                    created_at=row["created_at"],
                    metadata=metadata,
                )
            )
        return records