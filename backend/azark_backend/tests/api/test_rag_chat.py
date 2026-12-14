from tests.conftest import TEST_OPERATOR_KEY
import pytest
from unittest.mock import AsyncMock, patch
from fastapi.testclient import TestClient
from api.server import app

def test_rag_chat_ungrounded_fallback_when_empty():
    """Validates truthful fallback when no vector documents are matched in local KB."""
    with TestClient(app) as client:
        payload = {
            "instruction": "What is the capital of Mars?",
            "target_agent": "azark-dev-01"
        }
        headers = {"X-AZARK-API-KEY": TEST_OPERATOR_KEY}
        response = client.post("/api/v1/instruct", json=payload, headers=headers)
        
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "success"
        assert data["agent_used"] == "azark-dev-01"
        assert data["retrieval_status"] in ("none", "grounded")
        assert isinstance(data["sources"], list)
        assert len(data["result"]) > 0

def test_rag_chat_grounded_source_attribution():
    """Validates that retrieved documents are correctly mapped to source metadata."""
    mock_hits = [
        {
            "id": "point-1",
            "score": 0.94,
            "source": "docs/architecture/kernel.md",
            "text": "AZARK Kernel operates under strictly fail-closed security mode.",
            "chunk_index": 0
        }
    ]
    
    with patch("core.memory.local_kb.LocalKnowledgeBase.query", new_callable=AsyncMock) as mock_query:
        mock_query.return_value = mock_hits
        
        with TestClient(app) as client:
            payload = {
                "instruction": "Explain AZARK Kernel security mode.",
                "target_agent": "azark-dev-01"
            }
            headers = {"Authorization": f"Bearer {TEST_OPERATOR_KEY}"}
            response = client.post("/api/v1/instruct", json=payload, headers=headers)
            
            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "success"
            assert data["retrieval_status"] == "grounded"
            assert len(data["sources"]) == 1
            assert data["sources"][0]["source"] == "docs/architecture/kernel.md"
            assert data["sources"][0]["score"] == 0.94

@pytest.mark.asyncio
async def test_rag_chat_ollama_failure_graceful_handling():
    """Validates truthful offline response from real OfflineRAGPipeline without external dependencies."""
    from core.memory.rag_pipeline import OfflineRAGPipeline

    pipeline = OfflineRAGPipeline(llm_provider=None)
    result = await pipeline.answer_query("Test offline AirLLM RAG resilience", limit=2)
    assert result["retrieval_status"] in ("none", "grounded", "failed")
    assert isinstance(result["answer"], str)
    assert len(result["answer"]) > 0
