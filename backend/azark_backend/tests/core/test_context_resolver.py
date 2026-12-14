import pytest
from core.memory.context_resolver import ContextDepth, UnifiedContextResolver


class _StubKB:
    async def query(self, query: str, limit: int = 4):
        return [
            {
                "source": "data/nomad_docs/AZARK_PERSONAL_ARCHITECTURE_CHARTER.md",
                "section": "Core Architectural Invariants",
                "score": 0.89,
                "content": "PolicyGate deterministically authorizes execution while Qdrant stores curated project architecture docs.",
            }
        ]


@pytest.mark.asyncio
async def test_unified_context_resolver_l0_l1_l2_and_provenance():
    resolver = UnifiedContextResolver(kb=_StubKB())
    pkg = await resolver.resolve(
        "How does PolicyGate and RoadMapOperator work in AZARK OS?",
        depth=ContextDepth.L1,
        include_kiwix=False,
        include_code=True,
    )
    assert pkg.retrieval_status == "grounded"
    assert pkg.depth == ContextDepth.L1
    assert any(item.source_tier == "qdrant_personal" for item in pkg.items)
    assert any(item.source_tier == "code_ast" for item in pkg.items)
    assert "PolicyGate" in pkg.l1_context_block
    assert len(pkg.l2_context_block) >= len(pkg.l1_context_block)
    assert pkg.estimated_tokens > 0
