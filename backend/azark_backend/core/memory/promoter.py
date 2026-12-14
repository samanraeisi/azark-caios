"""
AZARK OS — Controlled Memory Promotion & Rollback Engine (Roadmap Phase 6).
Prevents unverified chat outputs from polluting long-term memory automatically.
Enforces explicit promotion with Provenance, sensitivity tagging, persistent audit ledger,
and reversible rollback (deleting promoted vectors from Qdrant on demand).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

from pydantic import BaseModel, Field
from qdrant_client.models import PointIdsList, PointStruct

from core.memory.graph_sync import GraphMemorySync
from core.memory.local_kb import LocalKnowledgeBase
from core.security.api_auth import get_runtime_tenant_id
from core.security.redaction import redact_string

logger = logging.getLogger("AZARK.Memory.Promoter")

_DEFAULT_LEDGER_PATH = Path(__file__).resolve().parents[2] / "azark_data" / "memory_promotion_ledger.json"


class MemoryPromotionRecord(BaseModel):
    """Auditable record for a controlled promotion into AZARK OS long-term memory."""

    promotion_id: str = Field(default_factory=lambda: f"prom-{uuid4().hex[:10]}")
    qdrant_point_id: str = Field(default_factory=lambda: str(uuid4()))
    target_tier: str = "SEMANTIC_VECTOR"  # SEMANTIC_VECTOR | KNOWLEDGE_GRAPH | EPISODIC_FACT
    source_type: str = "operator_verified"  # operator_verified | architecture_decision | manual_note
    source_ref: str = "command_center"
    subject: str
    content: str
    sensitivity: str = "internal"  # internal | personal | public_reference
    promoted_by: str = "owner"
    task_id: Optional[str] = None
    agent_id: Optional[str] = None
    tenant_id: str = "local"
    status: str = "ACTIVE"  # ACTIVE | ROLLED_BACK
    promoted_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    rolled_back_at: Optional[str] = None
    rollback_reason: Optional[str] = None


class ControlledMemoryPromoter:
    """
    Governs explicit knowledge promotion into Qdrant and maintains an append-audited
    ledger supporting deterministic rollback.
    """

    def __init__(
        self,
        kb: Optional[LocalKnowledgeBase] = None,
        ledger_path: Optional[Path] = None,
        graph_sync: Optional[GraphMemorySync] = None,
    ):
        self.kb = kb or LocalKnowledgeBase()
        self.graph_sync = graph_sync or GraphMemorySync()
        self.ledger_path = (ledger_path or _DEFAULT_LEDGER_PATH).resolve()
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)

    def _read_ledger(self) -> List[MemoryPromotionRecord]:
        if not self.ledger_path.exists():
            return []
        try:
            raw = json.loads(self.ledger_path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return []
            return [MemoryPromotionRecord.model_validate(item) for item in raw]
        except Exception as exc:
            logger.warning(f"Failed to parse promotion ledger: {exc}")
            return []

    def _write_ledger(self, records: List[MemoryPromotionRecord]) -> None:
        serialized = [rec.model_dump(mode="json") for rec in records]
        self.ledger_path.write_text(
            json.dumps(serialized, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def list_promotions(
        self,
        include_rolled_back: bool = True,
        tenant_id: Optional[str] = None,
    ) -> List[MemoryPromotionRecord]:
        records = self._read_ledger()
        scope = tenant_id or get_runtime_tenant_id()
        records = [record for record in records if record.tenant_id == scope]
        if include_rolled_back:
            return records
        return [r for r in records if r.status == "ACTIVE"]

    async def promote(
        self,
        *,
        subject: str,
        content: str,
        target_tier: str = "SEMANTIC_VECTOR",
        source_type: str = "operator_verified",
        source_ref: str = "command_center",
        sensitivity: str = "internal",
        promoted_by: str = "owner",
        task_id: Optional[str] = None,
        agent_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
    ) -> MemoryPromotionRecord:
        if target_tier not in {"SEMANTIC_VECTOR", "KNOWLEDGE_GRAPH", "EPISODIC_FACT"}:
            raise ValueError("Unsupported memory promotion target.")
        if sensitivity not in {"public_reference", "internal"}:
            raise ValueError("Only public_reference or internal memories may be promoted.")
        clean_subject = redact_string(subject.strip())
        clean_content = redact_string(content.strip())
        if not clean_subject or not clean_content:
            raise ValueError("Both 'subject' and 'content' are required for memory promotion.")

        rec = MemoryPromotionRecord(
            target_tier=target_tier,
            source_type=source_type,
            source_ref=redact_string(source_ref.strip()) or "command_center",
            subject=clean_subject,
            content=clean_content,
            sensitivity=sensitivity,
            promoted_by=redact_string(promoted_by),
            task_id=redact_string(task_id) if task_id else None,
            agent_id=redact_string(agent_id) if agent_id else None,
            tenant_id=tenant_id or get_runtime_tenant_id(),
        )

        # Persist vector point into Qdrant when target_tier is SEMANTIC_VECTOR
        if target_tier == "SEMANTIC_VECTOR":
            try:
                client = await self.kb._get_client()
                embed_input = f"{clean_subject}\n{clean_content}"
                vector = await self.kb.get_embedding(embed_input)
                await self.kb.initialize(vector_size=len(vector))
                payload: Dict[str, Any] = {
                    "source": f"promoted:{rec.promotion_id}:{rec.source_ref}",
                    "section": clean_subject,
                    "title": clean_subject,
                    "content": clean_content,
                    "text": clean_content,
                    "promotion_id": rec.promotion_id,
                    "source_type": rec.source_type,
                    "sensitivity": rec.sensitivity,
                    "promoted_at": rec.promoted_at,
                    "task_id": rec.task_id,
                    "agent_id": rec.agent_id,
                    "tenant_id": rec.tenant_id,
                }
                await client.upsert(
                    collection_name=self.kb.collection_name,
                    points=[
                        PointStruct(
                            id=rec.qdrant_point_id,
                            vector=vector,
                            payload=payload,
                        )
                    ],
                )
            except Exception as exc:
                logger.error(
                    "Qdrant vector upsert skipped during promotion '%s': %s",
                    rec.promotion_id,
                    redact_string(str(exc)),
                )
                raise RuntimeError("Qdrant vector persistence failed during memory promotion.") from exc

        records = self._read_ledger()
        records.insert(0, rec)
        self._write_ledger(records)
        return rec

    async def rollback(
        self,
        promotion_id: str,
        reason: str = "Rolled back by owner",
        tenant_id: Optional[str] = None,
    ) -> MemoryPromotionRecord:
        scope = tenant_id or get_runtime_tenant_id()
        records = self._read_ledger()
        target_rec: Optional[MemoryPromotionRecord] = None
        for rec in records:
            if rec.promotion_id == promotion_id and rec.tenant_id == scope:
                target_rec = rec
                break

        if target_rec is None:
            raise KeyError(f"Promotion record '{promotion_id}' not found.")

        if target_rec.status == "ROLLED_BACK":
            return target_rec

        if target_rec.target_tier == "SEMANTIC_VECTOR":
            try:
                client = await self.kb._get_client()
                await client.delete(
                    collection_name=self.kb.collection_name,
                    points_selector=PointIdsList(points=[target_rec.qdrant_point_id]),
                )
            except Exception as exc:
                logger.warning(
                    "Qdrant vector delete skipped during rollback '%s': %s",
                    promotion_id,
                    redact_string(str(exc)),
                )

        target_rec.status = "ROLLED_BACK"
        target_rec.rolled_back_at = datetime.now(timezone.utc).isoformat()
        target_rec.rollback_reason = redact_string(reason.strip()) or "Rolled back by owner"
        self._write_ledger(records)
        try:
            await self.graph_sync.mark_decision_stale(
                promotion_id,
                reason=target_rec.rollback_reason,
            )
        except Exception as exc:
            logger.debug(f"Graph stale propagation skipped for '{promotion_id}': {exc}")
        return target_rec
