"""
AZARK OS — Automated Tests for Nomad Read-Only API Router (AG10-03).
"""

import pytest
from httpx import ASGITransport, AsyncClient
from api.server import app
from tests.conftest import TEST_VIEWER_KEY

VIEWER_HEADERS = {"X-AZARK-API-KEY": TEST_VIEWER_KEY}


@pytest.mark.asyncio
async def test_nomad_status_endpoint():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/nomad/status", headers=VIEWER_HEADERS)
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert "vault" in data
        assert "qdrant" in data["vault"]
        assert "kiwix" in data["vault"]
        assert "embedding_engine" in data["vault"]


@pytest.mark.asyncio
async def test_nomad_books_endpoint():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/nomad/books", headers=VIEWER_HEADERS)
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert data["count"] >= 3
        titles = [b["title"] for b in data["books"]]
        assert any("Bash" in t for t in titles)


@pytest.mark.asyncio
async def test_nomad_search_endpoint_success():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/nomad/search?q=bash&limit=3", headers=VIEWER_HEADERS)
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert data["query"] == "bash"
        assert data["total_matches"] >= 1
        assert len(data["document_results"]) >= 1


@pytest.mark.asyncio
async def test_nomad_search_validation_empty_query():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/nomad/search?q=", headers=VIEWER_HEADERS)
        assert resp.status_code == 422
