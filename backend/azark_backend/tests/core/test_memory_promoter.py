import pytest
from pathlib import Path
from core.memory.promoter import ControlledMemoryPromoter


class _FakeQdrantClient:
    def __init__(self):
        self.upserted = []
        self.deleted = []

    async def upsert(self, collection_name: str, points):
        self.upserted.extend(points)

    async def delete(self, collection_name: str, points_selector):
        self.deleted.extend(points_selector.points)


class _FakeKB:
    def __init__(self):
        self.collection_name = "test_collection"
        self.client = _FakeQdrantClient()

    async def _get_client(self):
        return self.client

    async def initialize(self, vector_size=768):
        return {}

    async def initialize(self, vector_size=768):
        return {}

    async def get_embedding(self, text: str):
        return [0.1] * 768


@pytest.mark.asyncio
async def test_controlled_memory_promotion_and_rollback(tmp_path: Path):
    kb = _FakeKB()
    ledger = tmp_path / "ledger.json"
    promoter = ControlledMemoryPromoter(kb=kb, ledger_path=ledger)

    rec = await promoter.promote(
        subject="AZARK Dual-Boot & Offline Architecture",
        content="Fedora 45 hosts Qdrant, Kiwix 8090, and RoadMapOperator with PolicyGate.",
        source_type="architecture_decision",
        source_ref="docs/architecture/AZARK.md",
        sensitivity="internal",
    )
    assert rec.status == "ACTIVE"
    assert len(kb.client.upserted) == 1
    assert len(promoter.list_promotions()) == 1

    rolled = await promoter.rollback(rec.promotion_id, reason="Superseded by v2")
    assert rolled.status == "ROLLED_BACK"
    assert rolled.rollback_reason == "Superseded by v2"
    assert rec.qdrant_point_id in kb.client.deleted
    assert len(promoter.list_promotions(include_rolled_back=False)) == 0


@pytest.mark.asyncio
async def test_rollback_propagates_stale_state_to_neo4j(tmp_path):
    from core.memory.graph import Neo4jGraphMemory
    from core.memory.graph_sync import GraphMemorySync
    from core.memory.promoter import ControlledMemoryPromoter

    class _FakeResult:
        async def data(self):
            return [{"affected_steps": 2}]

    class _FakeSession:
        def __init__(self, queries):
            self.queries = queries

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def run(self, query, parameters=None):
            self.queries.append((query.strip(), dict(parameters or {})))
            return _FakeResult()

    class _FakeDriver:
        def __init__(self):
            self.queries = []

        def session(self):
            return _FakeSession(self.queries)

        async def verify_connectivity(self):
            return True

    neo = Neo4jGraphMemory(uri="bolt://localhost:7687", user="neo4j", password="secret")
    driver = _FakeDriver()
    neo.driver = driver
    sync = GraphMemorySync(graph_memory=neo)

    promoter = ControlledMemoryPromoter(
        ledger_path=tmp_path / "ledger.json",
        graph_sync=sync,
    )
    rec = await promoter.promote(
        subject="Architecture Decision",
        content="Use isolated Nexus adapters",
        target_tier="KNOWLEDGE_GRAPH",
    )
    rolled = await promoter.rollback(rec.promotion_id, reason="Superseded by v2")
    assert rolled.status == "ROLLED_BACK"
    stale_queries = [
        (q, p) for q, p in driver.queries if "SET d.status = 'STALE'" in q
    ]
    assert len(stale_queries) == 1
    assert stale_queries[0][1]["promotion_id"] == rec.promotion_id
    assert stale_queries[0][1]["reason"] == "Superseded by v2"
