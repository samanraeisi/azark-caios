from __future__ import annotations

# Credential-shaped values in this test module are DUMMY/TEST fixtures only.

import asyncio
import json
import logging
import threading
import time
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from httpx import ASGITransport, AsyncClient

from core.knowledge.kiwix_client import (
    KiwixClient,
    KiwixHostViolationError,
    _validate_loopback_url,
    create_kiwix_client,
)
from api.server import app

logging.basicConfig(level=logging.DEBUG)

VIEWER_KEY = "trainer-test-viewer-key-2026"
OPERATOR_KEY = "trainer-test-operator-key-2026"  # DUMMY/TEST fixture
ADMIN_KEY = "trainer-test-administrator-key-2026"
VIEWER_HEADERS = {"X-AZARK-API-KEY": VIEWER_KEY}


class KiwixTestHandler(SimpleHTTPRequestHandler):
    """Local HTTP handler serving deterministic Kiwix catalog and search data."""

    last_search_params = {}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(Path(__file__).parent / "fixtures"), **kwargs)

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/catalog"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            response = {
                "entries": [
                    {
                        "name": "wiki_en_all",
                        "title": "Wikipedia English",
                        "language": "en",
                        "article_count": 6000000,
                        "size": 90000000000,
                        "path": "/data/wiki_en_all.zim",
                    },
                    {
                        "name": "wiki_fa_all",
                        "title": "Wikipedia Persian",
                        "language": "fa",
                        "article_count": 800000,
                        "size": 12000000000,
                        "path": "/data/wiki_fa_all.zim",
                    },
                ]
            }
            self.wfile.write(json.dumps(response).encode("utf-8"))
        elif self.path.startswith("/search"):
            type(self).last_search_params = parse_qs(urlsplit(self.path).query)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            response = {
                "hits": [
                    {
                        "title": "Python (programming language)",
                        "path": "/wiki_en_all/A/Python_(programming_language)",
                        "book": "wiki_en_all",
                        "snippet": "Python is a high-level, interpreted programming language...",
                    },
                    {
                        "title": "Asyncio",
                        "path": "/wiki_en_all/A/Asyncio",
                        "book": "wiki_en_all",
                        "snippet": "Asyncio is a library to write concurrent code using async/await...",
                    },
                ]
            }
            self.wfile.write(json.dumps(response).encode("utf-8"))
        elif self.path.startswith("/wiki_en_all/"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            html = """
            <html><body>
            <h1>Python (programming language)</h1>
            <p>Python is a high-level, interpreted programming language created by Guido van Rossum.</p>
            <p>It emphasizes code readability with significant indentation.</p>
            </body></html>
            """
            self.wfile.write(html.encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()


class KiwixAtomXmlHandler(SimpleHTTPRequestHandler):
    """Local HTTP handler serving Atom XML catalog (kiwix-serve format)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/catalog"):
            self.send_response(200)
            self.send_header("Content-Type", "application/atom+xml")
            self.end_headers()
            atom_xml = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opds="http://opds-spec.org/2010/catalog">
  <title>Kiwix Library</title>
  <updated>2024-01-15T10:00:00Z</updated>
  <id>urn:uuid:kiwix-catalog</id>
  <entry>
    <title>Wikipedia English</title>
    <id>wiki_en_all</id>
    <name>wiki_en_all</name>
    <language>eng</language>
    <articleCount>287000</articleCount>
    <size>45000000000</size>
    <link type="text/html" href="/content/wiki_en_all" />
  </entry>
  <entry>
    <title>Wikipedia Persian</title>
    <id>wiki_fa_all</id>
    <name>wiki_fa_all</name>
    <language>fas</language>
    <articleCount>45000</articleCount>
    <size>8000000000</size>
    <link type="text/html" href="/content/wiki_fa_all" />
  </entry>
</feed>"""
            self.wfile.write(atom_xml.encode("utf-8"))
        elif self.path.startswith("/search"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            response = {"hits": []}
            self.wfile.write(json.dumps(response).encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()


class KiwixHtmlSearchHandler(SimpleHTTPRequestHandler):
    """Local HTTP handler serving HTML search results (kiwix-serve format)."""

    last_search_params = {}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/catalog"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            response = {"entries": []}
            self.wfile.write(json.dumps(response).encode("utf-8"))
        elif self.path.startswith("/search"):
            type(self).last_search_params = parse_qs(urlsplit(self.path).query)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            html = """<!DOCTYPE html>
<html>
<head><title>Kiwix Search Results</title></head>
<body>
<div class="results">
  <ul>
    <li>
      <a href="/wiki_en_all/A/Python_(programming_language)">Python (programming language)</a>
      <cite>Python is a high-level, interpreted programming language...</cite>
      <div class="book-title">from Wikipedia English</div>
    </li>
    <li>
      <a href="/wiki_en_all/A/Asyncio">Asyncio</a>
      <cite>Asyncio is a library to write concurrent code using async/await...</cite>
      <div class="book-title">from Wikipedia English</div>
    </li>
    <li>
      <a href="/wiki_fa_all/A/دانشنامه_فارسی">دانشنامه فارسی</a>
      <cite>دانشنامه آزاد به زبان فارسی...</cite>
      <div class="book-title">from Wikipedia Persian</div>
    </li>
  </ul>
</div>
</body>
</html>"""
            self.wfile.write(html.encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()


@pytest.fixture(scope="session")
def kiwix_http_server():
    """Starts a local Kiwix-compatible HTTP server on an ephemeral loopback port."""
    server = HTTPServer(("127.0.0.1", 0), KiwixTestHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.05)
    yield server
    server.shutdown()
    thread.join(timeout=1.0)


@pytest.fixture(scope="session")
def kiwix_atom_xml_server():
    """Starts a local Kiwix server serving Atom XML catalog."""
    server = HTTPServer(("127.0.0.1", 0), KiwixAtomXmlHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.05)
    yield server
    server.shutdown()
    thread.join(timeout=1.0)


@pytest.fixture(scope="session")
def kiwix_html_search_server():
    """Starts a local Kiwix server serving HTML search results."""
    server = HTTPServer(("127.0.0.1", 0), KiwixHtmlSearchHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.05)
    yield server
    server.shutdown()
    thread.join(timeout=1.0)


@pytest.fixture(autouse=True)
def configure_api_auth(monkeypatch):
    monkeypatch.setenv("AZARK_VIEWER_KEY", VIEWER_KEY)
    monkeypatch.setenv("AZARK_API_KEY", OPERATOR_KEY)
    monkeypatch.setenv("AZARK_ADMIN_KEY", ADMIN_KEY)
    monkeypatch.setenv("EDGE_AUTH_TOKEN", "trainer-test-edge-token-2026")


def test_validate_loopback_url_accepts_localhost():
    """Validates that loopback URLs are accepted."""
    assert _validate_loopback_url("http://127.0.0.1:8090") == "http://127.0.0.1:8090"
    assert _validate_loopback_url("http://localhost:8090") == "http://localhost:8090"
    assert _validate_loopback_url("http://[::1]:8090") == "http://[::1]:8090"
    assert _validate_loopback_url("https://127.0.0.1:8443") == "https://127.0.0.1:8443"


def test_validate_loopback_url_rejects_non_loopback():
    """Validates that non-loopback URLs are rejected."""
    with pytest.raises(KiwixHostViolationError):
        _validate_loopback_url("http://192.168.1.100:8090")
    with pytest.raises(KiwixHostViolationError):
        _validate_loopback_url("http://example.com:8090")
    with pytest.raises(KiwixHostViolationError):
        _validate_loopback_url("http://10.0.0.1:8090")
    with pytest.raises(KiwixHostViolationError):
        _validate_loopback_url("https://evil.com:8090")


def test_validate_loopback_url_rejects_invalid_scheme():
    """Validates that non-HTTP schemes are rejected."""
    with pytest.raises(KiwixHostViolationError):
        _validate_loopback_url("ftp://127.0.0.1:8090")
    with pytest.raises(KiwixHostViolationError):
        _validate_loopback_url("ws://127.0.0.1:8090")


@pytest.mark.asyncio
async def test_kiwix_client_health_success(kiwix_http_server):
    """Tests successful Kiwix health check against real HTTP server."""
    base_url = f"http://127.0.0.1:{kiwix_http_server.server_port}"
    client = KiwixClient(base_url=base_url, timeout=5.0)
    health = await client.health()
    assert health.available is True
    assert health.base_url == base_url
    assert len(health.books) == 2
    assert health.books[0].name == "wiki_en_all"
    assert health.books[1].name == "wiki_fa_all"
    assert health.error is None


@pytest.mark.asyncio
async def test_kiwix_client_health_fail_closed():
    """Tests that health check fails closed when Kiwix is unreachable."""
    client = KiwixClient(base_url="http://127.0.0.1:9999", timeout=1.0)
    health = await client.health()
    assert health.available is False
    assert health.base_url == "http://127.0.0.1:9999"
    assert health.books == []
    assert health.error is not None


@pytest.mark.asyncio
async def test_kiwix_client_search_success(kiwix_http_server):
    """Tests successful Kiwix search against real HTTP server."""
    client = KiwixClient(
        base_url=f"http://127.0.0.1:{kiwix_http_server.server_port}",
        timeout=5.0,
    )
    results = await client.search(query="Python", limit=5)
    assert len(results) == 2
    assert results[0].title == "Python (programming language)"
    assert results[0].book == "wiki_en_all"
    assert "Python" in results[0].snippet
    assert KiwixTestHandler.last_search_params["books.filter.lang"] == ["eng"]


@pytest.mark.asyncio
async def test_kiwix_client_search_with_book_filter(kiwix_http_server):
    """Tests Kiwix search with book filter."""
    client = KiwixClient(
        base_url=f"http://127.0.0.1:{kiwix_http_server.server_port}",
        timeout=5.0,
    )
    results = await client.search(query="Python", book="wiki_en_all", limit=5)
    assert len(results) == 2
    assert all(r.book == "wiki_en_all" for r in results)
    assert KiwixTestHandler.last_search_params["books.name"] == ["wiki_en_all"]
    assert "books.filter.lang" not in KiwixTestHandler.last_search_params


@pytest.mark.asyncio
async def test_kiwix_client_search_persian_language_filter(kiwix_http_server):
    """Tests Persian search uses Kiwix's Farsi language filter."""
    client = KiwixClient(
        base_url=f"http://127.0.0.1:{kiwix_http_server.server_port}",
        timeout=5.0,
    )
    results = await client.search(query="دانشنامه فارسی", limit=2)
    assert len(results) == 2
    assert KiwixTestHandler.last_search_params["books.filter.lang"] == ["fas"]


@pytest.mark.asyncio
async def test_kiwix_client_search_include_excerpt(kiwix_http_server):
    """Tests Kiwix search with excerpt inclusion."""
    client = KiwixClient(
        base_url=f"http://127.0.0.1:{kiwix_http_server.server_port}",
        timeout=5.0,
        max_excerpt_chars=500,
    )
    results = await client.search(query="Python", limit=2, include_excerpt=True)
    assert len(results) == 2
    assert results[0].excerpt is not None
    assert "Python" in results[0].excerpt
    assert len(results[0].excerpt) <= 500


@pytest.mark.asyncio
async def test_kiwix_client_search_empty_query():
    """Tests that empty query returns empty results."""
    client = KiwixClient(base_url="http://127.0.0.1:8090", timeout=5.0)
    results = await client.search(query="", limit=5)
    assert results == []


@pytest.mark.asyncio
async def test_kiwix_client_search_fail_closed():
    """Tests that search fails closed when Kiwix is unreachable."""
    client = KiwixClient(base_url="http://127.0.0.1:9999", timeout=1.0)
    results = await client.search(query="Python", limit=5)
    assert results == []


@pytest.mark.asyncio
async def test_kiwix_router_status_requires_auth():
    """Tests that /api/v1/knowledge/kiwix/status requires authentication."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/knowledge/kiwix/status")
        assert resp.status_code == 401


@pytest.mark.asyncio
async def test_kiwix_router_status_with_viewer(kiwix_http_server):
    """Tests that /api/v1/knowledge/kiwix/status works with viewer role."""
    transport = ASGITransport(app=app)
    app.state.kiwix_client = KiwixClient(
        base_url=f"http://127.0.0.1:{kiwix_http_server.server_port}"
    )
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/knowledge/kiwix/status", headers=VIEWER_HEADERS)
        assert resp.status_code == 200
        data = resp.json()
        assert data["available"] is True
        assert len(data["books"]) == 2


@pytest.mark.asyncio
async def test_kiwix_router_search_requires_auth():
    """Tests that /api/v1/knowledge/kiwix/search requires authentication."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/knowledge/kiwix/search?q=Python")
        assert resp.status_code == 401


@pytest.mark.asyncio
async def test_kiwix_router_search_fail_closed_401(monkeypatch):
    """Tests that search endpoint returns 401 without auth (fail-closed)."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/knowledge/kiwix/search?q=Python")
        assert resp.status_code == 401


@pytest.mark.asyncio
async def test_kiwix_router_search_with_viewer(kiwix_http_server):
    """Tests that /api/v1/knowledge/kiwix/search works with viewer role."""
    transport = ASGITransport(app=app)
    app.state.kiwix_client = KiwixClient(
        base_url=f"http://127.0.0.1:{kiwix_http_server.server_port}"
    )
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(
            "/api/v1/knowledge/kiwix/search?q=Python&include_excerpt=true",
            headers=VIEWER_HEADERS,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 2
        assert data[0]["title"] == "Python (programming language)"
        assert "Python" in data[0]["excerpt"]


def test_create_kiwix_client_factory():
    """Tests the factory function creates a valid client."""
    client = create_kiwix_client(base_url="http://127.0.0.1:8090", timeout=10.0, max_excerpt_chars=1000)
    assert isinstance(client, KiwixClient)
    assert client.base_url == "http://127.0.0.1:8090"
    assert client.timeout == 10.0
    assert client.max_excerpt_chars == 1000


def test_kiwix_client_loopback_enforcement_on_creation():
    """Tests that KiwixClient enforces loopback-only on creation."""
    with pytest.raises(KiwixHostViolationError):
        KiwixClient(base_url="http://192.168.1.100:8090")
    with pytest.raises(KiwixHostViolationError):
        create_kiwix_client(base_url="http://example.com:8090")


@pytest.mark.asyncio
async def test_kiwix_client_health_atom_xml_catalog(kiwix_atom_xml_server):
    """Tests Kiwix health check parses Atom XML catalog (kiwix-serve format)."""
    base_url = f"http://127.0.0.1:{kiwix_atom_xml_server.server_port}"
    client = KiwixClient(base_url=base_url, timeout=5.0)
    health = await client.health()
    assert health.available is True
    assert health.base_url == base_url
    assert len(health.books) == 2
    assert health.books[0].name == "wiki_en_all"
    assert health.books[0].title == "Wikipedia English"
    assert health.books[0].language == "eng"
    assert health.books[0].article_count == 287000
    assert health.books[0].size_bytes == 45000000000
    assert health.books[0].zim_path == "/content/wiki_en_all"
    assert health.books[1].name == "wiki_fa_all"
    assert health.books[1].title == "Wikipedia Persian"
    assert health.books[1].language == "fas"
    assert health.books[1].article_count == 45000
    assert health.books[1].size_bytes == 8000000000
    assert health.books[1].zim_path == "/content/wiki_fa_all"
    assert health.error is None


@pytest.mark.asyncio
async def test_kiwix_client_search_html_results(kiwix_html_search_server):
    """Tests Kiwix search parses HTML results (kiwix-serve format)."""
    client = KiwixClient(
        base_url=f"http://127.0.0.1:{kiwix_html_search_server.server_port}",
        timeout=5.0,
    )
    results = await client.search(query="Python", limit=5)
    assert len(results) == 3
    assert results[0].title == "Python (programming language)"
    assert results[0].path == "/wiki_en_all/A/Python_(programming_language)"
    assert results[0].book == "Wikipedia English"
    assert "Python" in results[0].snippet
    assert results[1].title == "Asyncio"
    assert results[1].path == "/wiki_en_all/A/Asyncio"
    assert results[1].book == "Wikipedia English"
    assert "Asyncio" in results[1].snippet
    assert results[2].title == "دانشنامه فارسی"
    assert results[2].path == "/wiki_fa_all/A/دانشنامه_فارسی"
    assert results[2].book == "Wikipedia Persian"
    assert "دانشنامه" in results[2].snippet
    assert KiwixHtmlSearchHandler.last_search_params["pattern"] == ["Python"]
    assert KiwixHtmlSearchHandler.last_search_params["books.filter.lang"] == ["eng"]


@pytest.mark.asyncio
async def test_kiwix_client_search_html_results_persian_filter(kiwix_html_search_server):
    """Tests Kiwix search HTML with Persian language filter."""
    client = KiwixClient(
        base_url=f"http://127.0.0.1:{kiwix_html_search_server.server_port}",
        timeout=5.0,
    )
    results = await client.search(query="دانشنامه فارسی", limit=5)
    assert len(results) == 3
    assert results[2].title == "دانشنامه فارسی"
    assert KiwixHtmlSearchHandler.last_search_params["books.filter.lang"] == ["fas"]
