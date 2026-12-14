from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, List, Optional
from uuid import UUID

from core.memory.manager import MemoryManager
from core.memory.schemas import EpisodicRecord
from core.memory.stores import _cosine_similarity, _tokenize
from nexus.domain.cognitive import Context
from nexus.domain.interfaces import MemoryService
from nexus.domain.memory import Belief, Memory

logger = logging.getLogger("AZARK.Nexus.CoreMemoryAdapter")


class CoreMemoryAdapter(MemoryService):
    """
    Adapts the Tri-Hybrid MemoryManager (Core) to the synchronous Nexus MemoryService contract,
    persisting memories and beliefs in SQLite and forwarding episodic events to MemoryManager.
    """

    def __init__(self, core_manager: Optional[MemoryManager], db_path: Optional[str] = None):
        self.manager = core_manager
        resolved = db_path or os.getenv(
            "AZARK_NEXUS_MEMORY_DB",
            str(Path.home() / ".azark" / "nexus_core_memory.sqlite3"),
        )
        self._db_path = resolved
        if resolved != ":memory:":
            Path(resolved).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._init_schema()
        logger.info("CoreMemoryAdapter initialized (db=%s).", self._db_path)

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS nexus_memories (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                type TEXT NOT NULL,
                subject TEXT NOT NULL,
                content_json TEXT NOT NULL,
                confidence REAL NOT NULL,
                source TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                valid_from TEXT,
                valid_until TEXT,
                importance REAL NOT NULL DEFAULT 0.0
            );
            CREATE TABLE IF NOT EXISTS nexus_beliefs (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                proposition TEXT NOT NULL,
                confidence REAL NOT NULL,
                evidence_count INTEGER NOT NULL,
                contradictory_evidence_count INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def _schedule_episodic_mirror(self, memory: Memory) -> None:
        if self.manager is None or not hasattr(self.manager, "episodic"):
            return
        record = EpisodicRecord(
            agent_id=str(memory.user_id),
            session_id=str(memory.source or "nexus"),
            event_type=f"memory.{memory.type}",
            content=json.dumps({"subject": memory.subject, "content": memory.content}, ensure_ascii=False, default=str),
            importance_score=max(0.0, min(1.0, float(memory.importance))),
            created_at=memory.created_at if memory.created_at.tzinfo else memory.created_at.replace(tzinfo=timezone.utc),
            metadata={"memory_id": str(memory.id), "confidence": memory.confidence},
        )
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.manager.episodic.store_event(record))
        except RuntimeError:
            pass
        except Exception as exc:
            logger.debug("Async episodic mirror skipped: %s", exc)

    def store_memory(self, memory: Memory, context: Context) -> None:
        self._conn.execute(
            """
            INSERT INTO nexus_memories (
                id, user_id, type, subject, content_json, confidence, source,
                created_at, updated_at, valid_from, valid_until, importance
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                subject = excluded.subject,
                content_json = excluded.content_json,
                confidence = excluded.confidence,
                updated_at = excluded.updated_at,
                valid_from = excluded.valid_from,
                valid_until = excluded.valid_until,
                importance = excluded.importance
            """,
            (
                str(memory.id),
                str(memory.user_id),
                str(memory.type),
                str(memory.subject),
                json.dumps(memory.content, ensure_ascii=False, default=str),
                float(memory.confidence),
                str(memory.source),
                memory.created_at.isoformat(),
                memory.updated_at.isoformat(),
                memory.valid_from.isoformat() if memory.valid_from else None,
                memory.valid_until.isoformat() if memory.valid_until else None,
                float(memory.importance),
            ),
        )
        self._conn.commit()
        self._schedule_episodic_mirror(memory)

    def retrieve(self, query: str, context: Context, limit: int = 10) -> List[Memory]:
        user_id = str(getattr(context, "user_id", "") or "")
        if user_id:
            rows = self._conn.execute(
                "SELECT id, user_id, type, subject, content_json, confidence, source, created_at, updated_at, valid_from, valid_until, importance FROM nexus_memories WHERE user_id = ? ORDER BY updated_at DESC",
                (user_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT id, user_id, type, subject, content_json, confidence, source, created_at, updated_at, valid_from, valid_until, importance FROM nexus_memories ORDER BY updated_at DESC"
            ).fetchall()

        q_vec = _tokenize(query)
        scored: List[tuple[float, Memory]] = []
        for row in rows:
            try:
                content = json.loads(row[4])
            except Exception:
                content = {"raw": row[4]}
            haystack = f"{row[2]} {row[3]} {row[4]}"
            sim = _cosine_similarity(q_vec, _tokenize(haystack)) if q_vec else 1.0
            if q_vec and sim <= 0.0:
                continue
            mem = Memory(
                id=UUID(row[0]),
                user_id=UUID(row[1]),
                type=row[2],
                subject=row[3],
                content=content if isinstance(content, dict) else {"value": content},
                confidence=float(row[5]),
                source=row[6],
                created_at=datetime.fromisoformat(row[7]),
                updated_at=datetime.fromisoformat(row[8]),
                valid_from=datetime.fromisoformat(row[9]) if row[9] else None,
                valid_until=datetime.fromisoformat(row[10]) if row[10] else None,
                importance=float(row[11]),
            )
            scored.append((sim + 0.1 * mem.importance, mem))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [m for _, m in scored[: max(1, int(limit))]]

    def form_belief(self, belief: Belief, context: Context) -> None:
        self._conn.execute(
            """
            INSERT INTO nexus_beliefs (
                id, user_id, proposition, confidence, evidence_count,
                contradictory_evidence_count, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                proposition = excluded.proposition,
                confidence = excluded.confidence,
                evidence_count = excluded.evidence_count,
                contradictory_evidence_count = excluded.contradictory_evidence_count,
                updated_at = excluded.updated_at
            """,
            (
                str(belief.id),
                str(belief.user_id),
                str(belief.proposition),
                float(belief.confidence),
                int(belief.evidence_count),
                int(belief.contradictory_evidence_count),
                belief.updated_at.isoformat(),
            ),
        )
        self._conn.commit()

    def retrieve_beliefs(self, topic: str, context: Context) -> List[Belief]:
        user_id = str(getattr(context, "user_id", "") or "")
        if user_id:
            rows = self._conn.execute(
                "SELECT id, user_id, proposition, confidence, evidence_count, contradictory_evidence_count, updated_at FROM nexus_beliefs WHERE user_id = ? ORDER BY confidence DESC, updated_at DESC",
                (user_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT id, user_id, proposition, confidence, evidence_count, contradictory_evidence_count, updated_at FROM nexus_beliefs ORDER BY confidence DESC, updated_at DESC"
            ).fetchall()

        q_vec = _tokenize(topic)
        scored: List[tuple[float, Belief]] = []
        for row in rows:
            sim = _cosine_similarity(q_vec, _tokenize(row[2])) if q_vec else 1.0
            if q_vec and sim <= 0.0:
                continue
            belief = Belief(
                id=UUID(row[0]),
                user_id=UUID(row[1]),
                proposition=row[2],
                confidence=float(row[3]),
                evidence_count=int(row[4]),
                contradictory_evidence_count=int(row[5]),
                updated_at=datetime.fromisoformat(row[6]),
            )
            scored.append((sim * belief.confidence, belief))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [b for _, b in scored]

    def close(self) -> None:
        self._conn.close()
