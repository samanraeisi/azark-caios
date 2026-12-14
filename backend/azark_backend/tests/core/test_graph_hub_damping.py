"""Unit tests for Part 2: Neo4j Hub Damping, STALE filtering, token budgeting & 1024-dim defaults."""

import pytest

from core.memory.graph_sync import GraphMemorySync
from core.memory.local_kb import LocalKnowledgeBase
from core.memory.nomad_client import NomadVaultClient


class _FakeGraph:
    def __init__(self, rows):
        self.driver = object()
        self._rows = rows

    async def init_schema(self):
        return None

    async def execute_read(self, query, params=None):
        return list(self._rows)


@pytest.mark.asyncio
async def test_hub_damping_ranks_focused_node_above_hub_and_excludes_stale():
    rows = [
        {
            "entity_id": "core/llm/router.py",
            "entity_kind": "File",
            "relation": "IMPACTS",
            "neighbor_id": "hub-node",
            "neighbor_label": "Step",
            "neighbor_title": "Generic Mega Hub",
            "neighbor_status": "ACTIVE",
            "neighbor_degree": 80,
        },
        {
            "entity_id": "core/llm/router.py",
            "entity_kind": "File",
            "relation": "IMPACTS",
            "neighbor_id": "stale-node",
            "neighbor_label": "Decision",
            "neighbor_title": "Rolled Back Decision",
            "neighbor_status": "STALE",
            "neighbor_degree": 1,
        },
        {
            "entity_id": "core/llm/router.py",
            "entity_kind": "File",
            "relation": "IMPACTS",
            "neighbor_id": "focused-node",
            "neighbor_label": "Step",
            "neighbor_title": "Add D2.5 9B cascade",
            "neighbor_status": "COMPLETED",
            "neighbor_degree": 2,
        },
    ]
    sync = GraphMemorySync(graph_memory=_FakeGraph(rows))
    hits = await sync.resolve_related_subgraph(["core/llm/router.py"], limit=4, max_tokens=500)

    ids = [h.neighbor_id for h in hits]
    assert "stale-node" not in ids
    assert ids == ["focused-node", "hub-node"]
    assert hits[0].score > hits[1].score


@pytest.mark.asyncio
async def test_subgraph_token_budget_caps_returned_hits():
    rows = [
        {
            "entity_id": "core/memory/local_kb.py",
            "entity_kind": "File",
            "relation": "IMPACTS",
            "neighbor_id": f"step-{i}",
            "neighbor_label": "Step",
            "neighbor_title": "X" * 160,
            "neighbor_status": "ACTIVE",
            "neighbor_degree": 1,
        }
        for i in range(6)
    ]
    sync = GraphMemorySync(graph_memory=_FakeGraph(rows))
    hits = await sync.resolve_related_subgraph(["core/memory/local_kb.py"], limit=6, max_tokens=60)
    assert len(hits) == 1


def test_part2_unified_1024_embedding_and_neo4j_17687_defaults(monkeypatch):
    monkeypatch.delenv("AZARK_EMBED_MODEL", raising=False)
    monkeypatch.delenv("AZARK_EMBED_DIM", raising=False)
    monkeypatch.delenv("AZARK_NEO4J_URI", raising=False)
    monkeypatch.delenv("NEO4J_URI", raising=False)

    kb = LocalKnowledgeBase()
    assert kb.embed_model == "qwen3-embedding:0.6b"
    assert kb.vector_size == 1024

    nomad = NomadVaultClient()
    assert nomad.embed_model == "qwen3-embedding:0.6b"

    gs = GraphMemorySync()
    assert ":17687" in gs.graph.uri
