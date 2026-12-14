from __future__ import annotations

import json
import math
import os
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.memory.interfaces import IMemoryStore

_TOKEN_RE = re.compile(r"[A-Za-z0-9_\u0600-\u06FF]+")


def _tokenize(text: str) -> Counter[str]:
    return Counter(_TOKEN_RE.findall(text.lower()))


def _cosine_similarity(a: Counter[str], b: Counter[str]) -> float:
    if not a or not b:
        return 0.0
    common = set(a.keys()) & set(b.keys())
    if not common:
        return 0.0
    dot = sum(a[t] * b[t] for t in common)
    norm_a = math.sqrt(sum(v * v for v in a.values()))
    norm_b = math.sqrt(sum(v * v for v in b.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class ShortTermMemory(IMemoryStore):
    """
    Volatile memory layer using an in-memory dictionary.
    Optimized for low latency (e.g., current conversation context).
    """

    def __init__(self, max_capacity: int = 1000):
        self._store: Dict[str, Any] = {}
        self._keys: List[str] = []
        self._max_capacity = max_capacity

    def store(self, key: str, value: Any, metadata: Optional[Dict[str, Any]] = None) -> None:
        """Stores data and enforces FIFO capacity limits."""
        if key not in self._store:
            self._keys.append(key)

        self._store[key] = {"value": value, "metadata": metadata or {}}

        if len(self._keys) > self._max_capacity:
            oldest_key = self._keys.pop(0)
            del self._store[oldest_key]

    def retrieve(self, query: str, limit: int = 5) -> List[Any]:
        """Performs exact key matching for short-term recall."""
        if query in self._store:
            return [self._store[query]]
        return []


class SQLiteLongTermMemory(IMemoryStore):
    """
    Persistent SQLite-backed long-term memory with lexical cosine similarity search.
    """

    def __init__(self, db_path: Optional[str] = None):
        resolved = db_path or os.getenv(
            "AZARK_LTM_SQLITE_PATH",
            str(Path.home() / ".azark" / "long_term_memory.sqlite3"),
        )
        self._db_path = resolved
        if resolved != ":memory:":
            Path(resolved).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS long_term_memory (
                key TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                metadata TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        self._conn.commit()

    def store(self, key: str, value: Any, metadata: Optional[Dict[str, Any]] = None) -> None:
        content_str = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
        meta_str = json.dumps(metadata or {}, ensure_ascii=False, default=str)
        self._conn.execute(
            """
            INSERT INTO long_term_memory (key, content, metadata, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(key) DO UPDATE SET
                content = excluded.content,
                metadata = excluded.metadata,
                updated_at = CURRENT_TIMESTAMP
            """,
            (key, content_str, meta_str),
        )
        self._conn.commit()

    def retrieve(self, query: str, limit: int = 5) -> List[Any]:
        q_vec = _tokenize(query)
        rows = self._conn.execute(
            "SELECT key, content, metadata FROM long_term_memory ORDER BY updated_at DESC"
        ).fetchall()
        scored: List[Dict[str, Any]] = []
        for key, content, meta_raw in rows:
            doc_vec = _tokenize(f"{key} {content}")
            score = _cosine_similarity(q_vec, doc_vec)
            if score > 0.0:
                try:
                    meta = json.loads(meta_raw)
                except Exception:
                    meta = {}
                scored.append(
                    {
                        "key": key,
                        "content": content,
                        "metadata": meta,
                        "score": round(score, 4),
                    }
                )
        scored.sort(key=lambda item: item["score"], reverse=True)
        return scored[: max(1, int(limit))]

    def close(self) -> None:
        self._conn.close()
