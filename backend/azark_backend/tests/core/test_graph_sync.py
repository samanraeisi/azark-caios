import pytest
from core.memory.graph import Neo4jGraphMemory
from core.memory.graph_sync import (
    GraphEntityRef,
    GraphMemorySync,
    GraphStepSyncInput,
    GraphSubgraphHit,
    GraphTaskSyncInput,
)
from core.memory.context_resolver import ContextDepth, UnifiedContextResolver


class _FakeResult:
    def __init__(self, rows=None):
        self._rows = rows or []

    async def data(self):
        return self._rows


class _FakeSession:
    def __init__(self, recorded_queries, read_rows=None):
        self.recorded_queries = recorded_queries
        self.read_rows = read_rows or []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def run(self, query, parameters=None):
        self.recorded_queries.append((query.strip(), dict(parameters or {})))
        if "RETURN e.id AS entity_id" in query:
            return _FakeResult(self.read_rows)
        if "RETURN count(s) AS affected_steps" in query:
            return _FakeResult([{"affected_steps": 2}])
        return _FakeResult([])


class _FakeDriver:
    def __init__(self, read_rows=None):
        self.recorded_queries = []
        self.read_rows = read_rows or []

    def session(self):
        return _FakeSession(self.recorded_queries, read_rows=self.read_rows)

    async def verify_connectivity(self):
        return True

    async def close(self):
        return None


class _FakeKB:
    async def query(self, query: str, limit: int = 3):
        return []


@pytest.mark.asyncio
async def test_graph_sync_persists_task_steps_dependencies_and_entities():
    neo = Neo4jGraphMemory(uri="bolt://localhost:7687", user="neo4j", password="secret")
    fake_driver = _FakeDriver()
    neo.driver = fake_driver

    sync = GraphMemorySync(graph_memory=neo)
    task = GraphTaskSyncInput(
        task_id="task-701",
        goal="Integrate Neo4j Graph Sync",
        state="EXECUTING",
        steps=[
            GraphStepSyncInput(
                step_id="step-1",
                title="Analyze PolicyGate dependencies",
                tool_name="ast_inspect",
                agent_id="architect_agent",
                status="COMPLETED",
                impacted_entities=[
                    GraphEntityRef(entity_id="core/memory/graph_sync.py", kind="file"),
                    GraphEntityRef(entity_id="PolicyGate", kind="symbol"),
                ],
            ),
            GraphStepSyncInput(
                step_id="step-2",
                title="Apply verified patch",
                tool_name="sandbox_patch",
                agent_id="code_builder_agent",
                status="WAITING_APPROVAL",
                dependencies=["step-1"],
                patch_sha256="abc123def456",
            ),
        ],
    )

    outcome = await sync.sync_task_dag(task)
    assert outcome["synced"] is True
    assert outcome["steps_count"] == 2
    assert outcome["entities_count"] == 2

    all_cypher = "\n".join(q for q, _ in fake_driver.recorded_queries)
    assert "MERGE (t:Task {id: $task_id})" in all_cypher
    assert "MERGE (s:Step {id: $step_id})" in all_cypher
    assert "MERGE (a)-[:EXECUTED]->(s)" in all_cypher
    assert "MERGE (s)-[:DEPENDS_ON]->(dep)" in all_cypher
    assert "MERGE (s)-[:IMPACTS]->(e)" in all_cypher

    stale_count = await sync.mark_decision_stale("prom-999", reason="Rolled back by owner")
    assert stale_count == 2


@pytest.mark.asyncio
async def test_graph_sync_resolves_subgraph_and_integrates_with_context_resolver(tmp_path):
    neo = Neo4jGraphMemory(uri="bolt://localhost:7687", user="neo4j", password="secret")
    fake_driver = _FakeDriver(
        read_rows=[
            {
                "entity_id": "PolicyGate",
                "entity_kind": "symbol",
                "relation": "IMPACTS",
                "neighbor_id": "step-1",
                "neighbor_label": "Step",
                "neighbor_title": "Analyze PolicyGate dependencies",
                "neighbor_status": "COMPLETED",
            }
        ]
    )
    neo.driver = fake_driver

    sync = GraphMemorySync(graph_memory=neo)
    hits = await sync.resolve_related_subgraph(["PolicyGate"], limit=3)
    assert len(hits) == 1
    assert isinstance(hits[0], GraphSubgraphHit)
    assert hits[0].neighbor_id == "step-1"

    resolver = UnifiedContextResolver(
        kb=_FakeKB(),
        repo_root=tmp_path,
        graph_sync=sync,
    )
    pkg = await resolver.resolve(
        "PolicyGate status",
        depth=ContextDepth.L1,
        limit=3,
        include_kiwix=False,
        include_code=False,
    )
    assert pkg.retrieval_status == "grounded"
    assert any(it.source_tier == "neo4j_graph" and it.source_id == "PolicyGate" for it in pkg.items)
    assert "[neo4j_graph | PolicyGate" in pkg.l1_context_block


@pytest.mark.asyncio
async def test_graph_sync_degrades_gracefully_when_neo4j_unreachable():
    neo = Neo4jGraphMemory(uri="bolt://127.0.0.1:59999", user="neo4j", password="invalid")
    sync = GraphMemorySync(graph_memory=neo)

    outcome = await sync.sync_task_dag(
        GraphTaskSyncInput(task_id="task-offline", goal="Offline resilience test")
    )
    assert outcome["synced"] is False
    assert await sync.resolve_related_subgraph(["PolicyGate"]) == []
