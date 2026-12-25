"""
AZARK OS — Local Knowledge Base Ingestion & Vector Retrieval (AG10-06).
Executes 100% offline using Local Persistent Qdrant storage (or local Qdrant HTTP if active)
and local Ollama embeddings (qwen3-embedding:0.6b, 1024-dim).
"""

import asyncio
import logging
import os
from pathlib import Path as _Path
_env_p = _Path(__file__).resolve().parents[2] / ".env"
if _env_p.exists():
    for _ln in _env_p.read_text(encoding="utf-8").splitlines():
        _s = _ln.strip()
        if _s and not _s.startswith("#") and "=" in _s:
            _k, _, _v = _s.partition("=")
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from qdrant_client import AsyncQdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchValue,
    PointStruct,
    VectorParams,
)

logger = logging.getLogger("AZARK.Memory.LocalKB")

_DEFAULT_STORAGE_DIR = Path(__file__).resolve().parents[2] / "azark_data" / "qdrant_local"
_SHARED_LOCAL_CLIENTS: Dict[str, AsyncQdrantClient] = {}
_CLIENT_LOCK = asyncio.Lock()


class LocalKnowledgeBase:
    def __init__(
        self,
        qdrant_url: Optional[str] = None,
        ollama_url: str = "http://127.0.0.1:11434",
        collection_name: str = "azark_offline_knowledge",
        embed_model: Optional[str] = None,
        storage_path: Optional[str | Path] = None,
        vector_size: Optional[int] = None,
    ):
        self.qdrant_url = (qdrant_url or os.getenv("AZARK_QDRANT_URL", "")).rstrip("/")
        self.ollama_url = (ollama_url or os.getenv("AZARK_OLLAMA_URL", "http://127.0.0.1:11434")).rstrip("/")
        self.collection_name = collection_name
        self.embed_model = embed_model or os.getenv("AZARK_EMBED_MODEL", "qwen3-embedding:0.6b")
        self.vector_size = int(vector_size if vector_size is not None else os.getenv("AZARK_EMBED_DIM", "1024"))

        resolved_path = Path(storage_path or os.getenv("AZARK_QDRANT_PATH", str(_DEFAULT_STORAGE_DIR))).resolve()
        self.storage_path = resolved_path
        self.storage_mode = "remote_http" if self.qdrant_url else "local_disk"
        self._client: Optional[AsyncQdrantClient] = None

    async def _get_client(self) -> AsyncQdrantClient:
        if self._client is not None:
            return self._client

        async with _CLIENT_LOCK:
            if self.qdrant_url:
                self._client = AsyncQdrantClient(url=self.qdrant_url, check_compatibility=False)
                return self._client

            key = str(self.storage_path)
            if key not in _SHARED_LOCAL_CLIENTS:
                self.storage_path.mkdir(parents=True, exist_ok=True)
                _SHARED_LOCAL_CLIENTS[key] = AsyncQdrantClient(
                    path=key,
                    force_disable_check_same_thread=True,
                )
            self._client = _SHARED_LOCAL_CLIENTS[key]
            return self._client

    async def close(self) -> None:
        """Safely closes the underlying Qdrant client when shutting down CLI or worker."""
        async with _CLIENT_LOCK:
            key = str(self.storage_path)
            if key in _SHARED_LOCAL_CLIENTS:
                client = _SHARED_LOCAL_CLIENTS.pop(key)
                await client.close()
            elif self._client is not None:
                await self._client.close()
            self._client = None

    async def get_embedding(self, text: str) -> List[float]:
        """Fetches vector embedding strictly from the configured local Ollama embedding model (default: qwen3-embedding:0.6b, 1024-dim)."""
        if not text or not text.strip():
            raise ValueError("Cannot generate embedding for empty text.")

        model_name = self.embed_model
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{self.ollama_url}/api/embeddings",
                json={"model": model_name, "prompt": text},
            )
            resp.raise_for_status()
            data = resp.json()
            vec = data.get("embedding")
            if not isinstance(vec, list) or len(vec) != self.vector_size:
                raise ValueError(
                    f"Invalid embedding dimension from {model_name}: expected {self.vector_size}, got {len(vec) if isinstance(vec, list) else type(vec)}"
                )
            return [float(x) for x in vec]

    async def initialize(self, vector_size: Optional[int] = None) -> Dict[str, Any]:
        """Ensures Qdrant collection exists with verified vector dimension and Cosine metric."""
        target_dim = vector_size or self.vector_size
        client = await self._get_client()
        collections = await client.get_collections()
        exists = any(c.name == self.collection_name for c in collections.collections)
        created = False
        if not exists:
            await client.create_collection(
                collection_name=self.collection_name,
                vectors_config=VectorParams(size=target_dim, distance=Distance.COSINE),
            )
            created = True
            logger.info(f"Created collection '{self.collection_name}' (dim={target_dim}, mode={self.storage_mode})")

        info = await client.get_collection(self.collection_name)
        return {
            "collection_name": self.collection_name,
            "created": created,
            "points_count": info.points_count or 0,
            "vector_size": target_dim,
            "storage_mode": self.storage_mode,
            "storage_path": str(self.storage_path) if self.storage_mode == "local_disk" else self.qdrant_url,
        }

    async def get_existing_document_chunks(self, document_id: str) -> Dict[str, Dict[str, Any]]:
        """Returns mapping of point_id -> payload for all chunks belonging to a given document_id."""
        client = await self._get_client()
        await self.initialize()
        doc_filter = Filter(
            must=[FieldCondition(key="document_id", match=MatchValue(value=document_id))]
        )
        records, _ = await client.scroll(
            collection_name=self.collection_name,
            scroll_filter=doc_filter,
            limit=1000,
            with_payload=True,
            with_vectors=False,
        )
        return {str(r.id): (r.payload or {}) for r in records}

    async def upsert_points(self, points: List[PointStruct]) -> int:
        """Upserts validated vector points into the collection."""
        if not points:
            return 0
        client = await self._get_client()
        await self.initialize()
        await client.upsert(collection_name=self.collection_name, points=points)
        return len(points)

    async def delete_points_by_ids(self, point_ids: List[str]) -> int:
        """Removes stale chunk IDs after a document update."""
        if not point_ids:
            return 0
        client = await self._get_client()
        await client.delete(collection_name=self.collection_name, points_selector=point_ids)
        return len(point_ids)

    async def get_collection_stats(self) -> Dict[str, Any]:
        """Returns truthful collection statistics and unique source document count."""
        client = await self._get_client()
        init_meta = await self.initialize()
        records, _ = await client.scroll(
            collection_name=self.collection_name,
            limit=5000,
            with_payload=True,
            with_vectors=False,
        )
        unique_docs = set()
        for r in records:
            payload = r.payload or {}
            src = payload.get("source_path") or payload.get("source")
            if src:
                unique_docs.add(src)

        return {
            **init_meta,
            "points_count": len(records),
            "unique_documents": len(unique_docs),
            "sources": sorted(unique_docs),
        }

    async def query(self, query: str, limit: int = 3, score_threshold: float = 0.62) -> List[Dict[str, Any]]:
        """
        Retrieves top matching context chunks using real vector search.
        Returns structured items with text, source, metadata, and similarity score.
        """
        try:
            query_vec = await self.get_embedding(query)
            client = await self._get_client()
            await self.initialize(vector_size=len(query_vec))

            response = await client.query_points(
                collection_name=self.collection_name,
                query=query_vec,
                limit=limit,
                score_threshold=score_threshold,
                with_payload=True,
            )

            results: List[Dict[str, Any]] = []
            seen_hashes = set()
            for hit in response.points:
                payload = hit.get("payload", {}) if isinstance(hit, dict) else (hit.payload or {})
                content_hash = payload.get("content_hash")
                if content_hash and content_hash in seen_hashes:
                    continue
                if content_hash:
                    seen_hashes.add(content_hash)

                source_path = payload.get("source_path") or payload.get("source") or "azark_local_kb"
                results.append({
                    "id": str(hit.id),
                    "score": round(float(hit.score or 0.0), 4),
                    "source": source_path,
                    "source_path": source_path,
                    "source_name": payload.get("source_name") or Path(source_path).name,
                    "document_title": payload.get("document_title") or Path(source_path).stem,
                    "section_path": payload.get("section_path") or "General",
                    "text": payload.get("content") or payload.get("text") or "",
                    "chunk_index": int(payload.get("chunk_index", 0)),
                    "document_id": payload.get("document_id", ""),
                })
            return results
        except Exception as exc:
            logger.warning(f"LocalKnowledgeBase retrieval failed or unavailable: {exc}")
            return []

    async def search(self, query: str, limit: int = 3) -> List[str]:
        """Legacy helper returning plain string chunks for backward compatibility."""
        hits = await self.query(query, limit=limit)
        return [h["text"] for h in hits if h.get("text")]
