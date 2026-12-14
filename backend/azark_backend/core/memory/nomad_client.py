"""
AZARK OS — Project Nomad Read-Only Vault Client (AG10-03).
Provides strictly read-only retrieval interfaces over local Kiwix (Port 8090)
and local Nomad Qdrant vector database (Port 6333) via direct HTTP REST.
"""

import asyncio
import logging
import os
import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional
import httpx
from core.llm.gpu_arbiter import GPUResourceArbiter

logger = logging.getLogger("AZARK.Memory.NomadClient")


class NomadVaultClient:
    """
    Read-only integration client for Project Nomad offline knowledge sources.
    Strictly forbids mutating collections, points, or remote sync operations.
    """

    def __init__(
        self,
        qdrant_url: Optional[str] = None,
        kiwix_url: Optional[str] = None,
        collection_name: Optional[str] = None,
        ollama_url: Optional[str] = None,
        embed_model: Optional[str] = None,
    ):
        resolved_qdrant = (
            qdrant_url
            or os.getenv("AZARK_QDRANT_URL")
            or os.getenv("QDRANT_URL")
            or f"http://{os.getenv('QDRANT_HOST', 'localhost')}:{os.getenv('QDRANT_PORT', '16333')}"
        )
        resolved_kiwix = kiwix_url or os.getenv("KIWIX_URL", "http://127.0.0.1:8090")
        resolved_ollama = ollama_url or os.getenv("AZARK_OLLAMA_URL", "http://127.0.0.1:11434")
        self.qdrant_url = resolved_qdrant.rstrip("/")
        self.kiwix_url = resolved_kiwix.rstrip("/")
        self.collection_name = collection_name or os.getenv("NOMAD_QDRANT_COLLECTION", "azark_offline_knowledge")
        self.ollama_url = resolved_ollama.rstrip("/")
        self.embed_model = embed_model or os.getenv("AZARK_EMBED_MODEL", "qwen3-embedding:0.6b")

    async def get_embedding(self, text: str) -> List[float]:
        """Generates query embedding using local Ollama behind GPUResourceArbiter (cold-load safe 45s timeout)."""
        arbiter = GPUResourceArbiter()
        async with await arbiter.async_acquire(owner="nomad_embed", engine="ollama", timeout_s=45.0, evict_other=True):
            async with httpx.AsyncClient(timeout=45.0, trust_env=False) as client:
                resp = await client.post(
                    f"{self.ollama_url}/api/embeddings",
                    json={"model": self.embed_model, "prompt": text, "keep_alive": "30s"},
                )
                resp.raise_for_status()
                return resp.json()["embedding"]

    async def get_vault_status(self) -> Dict[str, Any]:
        """Inspects status of Nomad infrastructure without modifying data."""
        status_report: Dict[str, Any] = {
            "qdrant": {"status": "offline", "points_count": 0, "collection": self.collection_name},
            "kiwix": {"status": "offline", "books_count": 0, "books": []},
            "embedding_engine": {"status": "offline", "model": self.embed_model},
        }

        async with httpx.AsyncClient(timeout=4.0) as client:
            async def _probe_qdrant() -> None:
                try:
                    res = await client.get(f"{self.qdrant_url}/collections/{self.collection_name}")
                    if res.status_code == 200:
                        data = res.json().get("result", {})
                        status_report["qdrant"]["status"] = "online"
                        status_report["qdrant"]["points_count"] = data.get("points_count", 0)
                except Exception as exc:
                    logger.debug(f"Nomad Qdrant probe failed: {exc}")

            async def _probe_kiwix() -> None:
                try:
                    res = await client.get(f"{self.kiwix_url}/catalog/v2/entries")
                    if res.status_code == 200:
                        status_report["kiwix"]["status"] = "online"
                        root = ET.fromstring(res.text)
                        ns = {"atom": "http://www.w3.org/2005/Atom"}
                        books = []
                        for entry in root.findall("atom:entry", ns):
                            title_el = entry.find("atom:title", ns)
                            id_el = entry.find("atom:id", ns)
                            link_el = entry.find("atom:link[@type='text/html']", ns)
                            books.append({
                                "id": id_el.text if id_el is not None else "",
                                "title": title_el.text if title_el is not None else "Unknown Document",
                                "url": f"{self.kiwix_url}{link_el.attrib.get('href', '')}" if link_el is not None else "",
                            })
                        status_report["kiwix"]["books_count"] = len(books)
                        status_report["kiwix"]["books"] = books
                except Exception as exc:
                    logger.debug(f"Nomad Kiwix probe failed: {exc}")

            async def _probe_embed() -> None:
                try:
                    res = await client.get(f"{self.ollama_url}/api/tags")
                    if res.status_code == 200:
                        models = [m.get("name", "") for m in res.json().get("models", [])]
                        if any(self.embed_model in m for m in models):
                            status_report["embedding_engine"]["status"] = "online"
                except Exception as exc:
                    logger.debug(f"Nomad Ollama probe failed: {exc}")

            await asyncio.gather(_probe_qdrant(), _probe_kiwix(), _probe_embed())

        return status_report

    async def search_vector_vault(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        """Performs direct HTTP REST vector search on nomad_knowledge_base."""
        try:
            vector = await self.get_embedding(query)
            async with httpx.AsyncClient(timeout=30.0) as client:
                url = f"{self.qdrant_url}/collections/{self.collection_name}/points/search"
                resp = await client.post(
                    url,
                    json={"vector": vector, "limit": limit, "with_payload": True},
                )
                if resp.status_code != 200:
                    return []
                hits = resp.json().get("result", [])
                results = []
                for hit in hits:
                    payload = hit.get("payload", {})
                    results.append({
                        "id": str(hit.get("id")),
                        "score": float(hit.get("score", 0.0)),
                        "title": payload.get("title") or payload.get("source") or "Nomad Document",
                        "snippet": payload.get("text") or payload.get("content") or "",
                        "source": payload.get("source", "nomad_vector_vault"),
                        "type": "vector",
                    })
                return results
        except Exception as exc:
            logger.warning(f"Nomad vector search failed: {exc}")
            return []

    async def search_kiwix(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        """Queries Kiwix search endpoint and extracts matched offline document links and snippets."""
        try:
            has_persian = any("\u0600" <= ch <= "\u06ff" for ch in query)
            lang_filter = "fas" if has_persian else "eng"
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=True, trust_env=False) as client:
                async def _fetch(q: str) -> httpx.Response:
                    r = await client.get(
                        f"{self.kiwix_url}/search",
                        params={"pattern": q, "books.filter.lang": lang_filter},
                    )
                    if r.status_code == 400:
                        r = await client.get(f"{self.kiwix_url}/search", params={"pattern": q})
                    return r

                resp = await _fetch(query)
                if resp.status_code != 200:
                    return []
                if "/content/" not in resp.text:
                    tokens = [t for t in re.findall(r"[\w\u0600-\u06ff]+", query) if len(t) >= 3]
                    if len(tokens) > 2:
                        fallback_q = " ".join(tokens[:2])
                        fb_resp = await _fetch(fallback_q)
                        if fb_resp.status_code == 200 and "/content/" in fb_resp.text:
                            resp = fb_resp

                results = []
                # Match each <li> block containing <a href="/content/...">
                pattern = re.compile(
                    r'<li[^>]*>\s*<a\s+href="(/content/[^"]+)"[^>]*>(.*?)</a>'
                    r'(?:\s*<cite>(.*?)</cite>)?'
                    r'(?:\s*<div\s+class="book-title">(.*?)</div>)?',
                    re.DOTALL | re.IGNORECASE,
                )

                for match in pattern.finditer(resp.text):
                    href, raw_title, raw_cite, raw_book = match.groups()
                    clean_title = re.sub(r'<[^>]+>', '', raw_title).strip()
                    clean_snippet = re.sub(r'<[^>]+>', '', raw_cite or '').strip()
                    clean_book = re.sub(r'<[^>]+>', '', raw_book or '').strip()

                    results.append({
                        "id": href,
                        "title": clean_title,
                        "url": f"{self.kiwix_url}{href}",
                        "snippet": clean_snippet,
                        "book": clean_book,
                        "source": "kiwix_offline",
                        "type": "document",
                    })
                    if len(results) >= limit:
                        break

                return results
        except Exception as exc:
            logger.warning(f"Kiwix search failed: {exc}")
            return []

    async def list_offline_books(self) -> List[Dict[str, Any]]:
        """Returns list of installed offline books and packs from Kiwix."""
        status = await self.get_vault_status()
        return status.get("kiwix", {}).get("books", [])

    async def hybrid_search(self, query: str, limit: int = 5) -> Dict[str, Any]:
        """Merges read-only semantic vector hits and Kiwix offline articles concurrently."""
        vector_hits, kiwix_hits = await asyncio.gather(
            self.search_vector_vault(query, limit=limit),
            self.search_kiwix(query, limit=limit),
        )

        return {
            "query": query,
            "total_matches": len(vector_hits) + len(kiwix_hits),
            "vector_results": vector_hits,
            "document_results": kiwix_hits,
        }
