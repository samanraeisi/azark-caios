from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4
import pytest

from core.memory.fallbacks import InMemoryGraphMemory, InMemorySemanticMemory
from core.memory.schemas import NodeRecord, RelationshipRecord
from core.memory.stores import SQLiteLongTermMemory
from nexus.domain.memory import Belief, Memory
from nexus.infrastructure.adapters.core_memory import CoreMemoryAdapter


def test_sqlite_long_term_memory_persists_and_ranks_cosine(tmp_path):
    db = tmp_path / "ltm.sqlite3"
    store = SQLiteLongTermMemory(db_path=str(db))
    try:
        assert store.retrieve("nonexistent query") == []
        store.store("mcp_bridge", "Dynamic STDIO MCP bridge with ast-grep and codebase-memory", {"layer": "mcp"})
        store.store("trading_note", "XAUUSD scalping risk parameters and session rules", {"layer": "trading"})
        hits = store.retrieve("ast-grep MCP bridge", limit=2)
        assert len(hits) == 1
        assert hits[0]["key"] == "mcp_bridge"
        assert hits[0]["score"] > 0.4
    finally:
        store.close()


@pytest.mark.asyncio
async def test_in_memory_semantic_and_graph_are_real_not_dummy():
    sem = InMemorySemanticMemory()
    await sem.init_collection("azark_agent_memory")
    assert await sem.search_similar("azark_agent_memory", [1.0, 0.0], agent_id="azark-dev-01") == []

    await sem.upsert_memory("azark_agent_memory", "azark-dev-01", [1.0, 0.0], {"text": "MCP server"})
    await sem.upsert_memory("azark_agent_memory", "azark-dev-01", [0.0, 1.0], {"text": "Unrelated"})
    results = await sem.search_similar("azark_agent_memory", [0.95, 0.05], agent_id="azark-dev-01", limit=1)
    assert len(results) == 1
    assert results[0].payload["text"] == "MCP server"
    assert results[0].salience_score > 0.99

    graph = InMemoryGraphMemory()
    assert await graph.get_entity_subgraph("missing") is None
    await graph.upsert_node(NodeRecord(id="n1", label="Service", properties={"name": "NexusGateway"}))
    await graph.upsert_node(NodeRecord(id="n2", label="Adapter", properties={"name": "McpNexusAdapter"}))
    await graph.upsert_relationship(
        RelationshipRecord(source_id="n1", target_id="n2", relation_type="USES", properties={})
    )
    sub = await graph.get_entity_subgraph("n1", depth=1)
    assert sub is not None
    assert {n.id for n in sub.nodes} == {"n1", "n2"}
    assert len(sub.relationships) == 1


def test_core_memory_adapter_stores_and_retrieves_memories_and_beliefs(tmp_path):
    user_id = uuid4()
    ctx = SimpleNamespace(user_id=user_id)
    now = datetime.now(timezone.utc)
    adapter = CoreMemoryAdapter(core_manager=None, db_path=str(tmp_path / "core_mem.sqlite3"))
    try:
        mem = Memory(
            id=uuid4(),
            user_id=user_id,
            type="fact",
            subject="AZARK MCP architecture",
            content={"endpoint": "/api/v1/mcp", "servers": ["ast_grep_ro", "codebase_memory_ro"]},
            confidence=0.95,
            source="unit_test",
            created_at=now,
            updated_at=now,
            importance=0.9,
        )
        adapter.store_memory(mem, ctx)
        found = adapter.retrieve("ast_grep_ro endpoint", ctx, limit=5)
        assert len(found) == 1
        assert found[0].subject == "AZARK MCP architecture"

        belief = Belief(
            id=uuid4(),
            user_id=user_id,
            proposition="All bridged MCP servers must enforce read_only allowlists",
            confidence=0.99,
            evidence_count=3,
            contradictory_evidence_count=0,
            updated_at=now,
        )
        adapter.form_belief(belief, ctx)
        beliefs = adapter.retrieve_beliefs("read_only MCP allowlists", ctx)
        assert len(beliefs) == 1
        assert beliefs[0].id == belief.id
    finally:
        adapter.close()
