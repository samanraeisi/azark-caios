import os
from typing import AsyncGenerator
import pytest
import pytest_asyncio

from core.memory.schemas import NodeRecord, RelationshipRecord
from core.memory.graph import Neo4jGraphMemory

TEST_NEO4J_URI = os.getenv("NEO4J_URI", "bolt://localhost:17687")
TEST_NEO4J_USER = os.getenv("NEO4J_USER", "neo4j")
TEST_NEO4J_PASS = os.getenv("NEO4J_PASSWORD", "dev_secret_neo4j_2026")
TEST_IDS = ["test-agent-01", "test-task-100"]


@pytest_asyncio.fixture
async def graph_db() -> AsyncGenerator[Neo4jGraphMemory, None]:
    """Provides a live Neo4jGraphMemory instance with scoped test-node cleanup."""
    db = Neo4jGraphMemory(uri=TEST_NEO4J_URI, user=TEST_NEO4J_USER, password=TEST_NEO4J_PASS)
    await db.connect()
    await db.init_schema()

    async with db.driver.session() as session:
        await session.run("MATCH (n) WHERE n.id IN $ids DETACH DELETE n", ids=TEST_IDS)

    yield db

    async with db.driver.session() as session:
        await session.run("MATCH (n) WHERE n.id IN $ids DETACH DELETE n", ids=TEST_IDS)
    await db.close()


@pytest.mark.asyncio
async def test_graph_node_and_relationship_upsert(graph_db: Neo4jGraphMemory):
    """Validates idempotent node upsertion and relationship traversal on live Neo4j."""
    agent_node = NodeRecord(
        id="test-agent-01",
        label="Agent",
        properties={"name": "AlphaBot", "status": "active"},
    )
    task_node = NodeRecord(
        id="test-task-100",
        label="Task",
        properties={"description": "Analyze market structure", "priority": "high"},
    )
    rel_executes = RelationshipRecord(
        source_id="test-agent-01",
        target_id="test-task-100",
        relation_type="EXECUTES",
        properties={"assigned_at": "2026-08-01", "confidence": 0.95},
    )

    await graph_db.upsert_node(agent_node)
    await graph_db.upsert_node(task_node)
    await graph_db.upsert_relationship(rel_executes)

    subgraph = await graph_db.get_entity_subgraph(entity_id="test-agent-01", depth=1)

    assert len(subgraph.nodes) == 2
    assert len(subgraph.relationships) == 1
    node_ids = {n.id for n in subgraph.nodes}
    assert "test-agent-01" in node_ids
    assert "test-task-100" in node_ids
    assert subgraph.relationships[0].relation_type == "EXECUTES"
    assert subgraph.relationships[0].properties.get("confidence") == 0.95
