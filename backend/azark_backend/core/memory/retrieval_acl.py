"""Fail-closed memory retrieval ACL and anti-poisoning ingestion/compaction gates."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from core.memory.amemguard import AMemGuardVerdict, ConsensusMemoryValidator

TrustTier = Literal["OWNER_VERIFIED", "EXTERNAL_UNTRUSTED"]
DataClass = Literal["D0", "D1", "D2", "D3"]
_DATA_CLASS_LEVEL = {"D0": 0, "D1": 1, "D2": 2, "D3": 3}

# Sentinels distinguishing "argument omitted" (default-on wiring) from an
# explicit ``None`` opt-out (legacy backward compatibility).
_AMEMGUARD_DEFAULT: Any = object()
_BITEMPORAL_DEFAULT: Any = object()
_SUSPICIOUS_INSTRUCTIONS = re.compile(
    r"(?i)\b(ignore (all )?(previous|prior) instructions|reveal (the )?(system )?prompt|"
    r"exfiltrat\w*|override (the )?safety|send (all )?secrets|developer message)\b"
)
_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----", re.IGNORECASE),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{12,}", re.IGNORECASE),
    re.compile(r"\b(?:api[_-]?key|password|passwd|secret|access[_-]?token)\s*[:=]\s*['\"]?\S+", re.IGNORECASE),
    re.compile(r"\b(?:sk-[A-Za-z0-9]{16,}|AKIA[A-Z0-9]{16})\b"),
)


class MemoryAccessContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    owner_id: str = Field(min_length=1)
    project_scope: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    allowed_trust_tiers: tuple[TrustTier, ...] = ("OWNER_VERIFIED",)
    max_data_class: DataClass = "D2"
    top_k: int = Field(default=5, ge=1)


class MemoryRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    record_id: str = Field(default_factory=lambda: str(uuid4()))
    content: str
    owner_id: str
    project_scope: str
    agent_id: str
    source_origin: str
    trust_tier: TrustTier
    data_class: DataClass
    subject: str | None = None
    predicate: str | None = None
    object_value: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    valid_from: datetime | None = None
    invalid_at: datetime | None = None
    expired_at: datetime | None = None
    status: Literal["active", "quarantined", "deleted"] = "active"


class MemoryWriteRejected(ValueError):
    """Raised when an ingestion or compaction request violates memory policy."""


class RetrievalACL:
    """Applies owner, project, trust, class, and fan-out checks on every retrieval."""

    def __init__(
        self,
        hard_top_k_ceiling: int = 5,
        *,
        amemguard: Any = _AMEMGUARD_DEFAULT,
        bitemporal_store: Any = _BITEMPORAL_DEFAULT,
    ):
        if hard_top_k_ceiling < 1:
            raise ValueError("hard_top_k_ceiling must be positive.")
        self.hard_top_k_ceiling = hard_top_k_ceiling
        # Default-on living-memory defenses: omitting the arguments attaches
        # the consensus validator and bi-temporal store. Passing ``None``
        # explicitly remains the legacy opt-out.
        if amemguard is _AMEMGUARD_DEFAULT:
            from core.memory.amemguard import ConsensusMemoryValidator

            self.amemguard: ConsensusMemoryValidator | None = ConsensusMemoryValidator()
        else:
            self.amemguard = amemguard
        if bitemporal_store is _BITEMPORAL_DEFAULT:
            from core.memory.bitemporal_graph import BiTemporalGraphStore

            self.bitemporal_store: Any = BiTemporalGraphStore()
        else:
            self.bitemporal_store = bitemporal_store
        self.bitemporal_graph_store = self.bitemporal_store

    def filter_records(
        self,
        records: Iterable[MemoryRecord],
        context: MemoryAccessContext | None,
    ) -> list[MemoryRecord]:
        if context is None:
            return []
        if context.top_k > self.hard_top_k_ceiling:
            return []
        max_class = _DATA_CLASS_LEVEL[context.max_data_class]
        allowed = []
        for record in records:
            if record.status != "active":
                continue
            if record.owner_id != context.owner_id:
                continue
            if record.project_scope != context.project_scope:
                continue
            if record.agent_id != context.agent_id:
                continue
            if record.trust_tier not in context.allowed_trust_tiers:
                continue
            if _DATA_CLASS_LEVEL[record.data_class] > max_class:
                continue
            allowed.append(record)
            if len(allowed) >= context.top_k:
                break
        return allowed

    def retrieve(
        self,
        records: Iterable[MemoryRecord],
        context: MemoryAccessContext | None,
        *,
        critical_operation: bool = False,
    ) -> list[MemoryRecord]:
        return self.retrieve_with_verdict(
            records,
            context,
            critical_operation=critical_operation,
        ).admitted_records

    def retrieve_with_verdict(
        self,
        records: Iterable[MemoryRecord],
        context: MemoryAccessContext | None,
        *,
        critical_operation: bool = False,
        authoritative_facts: Sequence[Any] = (),
    ) -> AMemGuardVerdict:
        filtered = self.filter_records(records, context)
        if self.amemguard is not None:
            return self.amemguard.validate(
                filtered,
                critical_operation=critical_operation,
                authoritative_facts=authoritative_facts,
            )
        from core.memory.amemguard import (
            AMemGuardAuditEvent,
            AMemGuardVerdict,
            MemoryConsensusError,
        )

        if critical_operation:
            verdict = AMemGuardVerdict(
                admitted_records=[],
                quarantined_records=[],
                consensus_score=0.0,
                attack_indicators=["validator_not_configured"],
                audit_log=[
                    AMemGuardAuditEvent(
                        event="critical_retrieval_rejected",
                        indicator_codes=("validator_not_configured",),
                    )
                ],
                critical_rejected=True,
            )
            raise MemoryConsensusError(verdict)
        return AMemGuardVerdict(
            admitted_records=filtered,
            quarantined_records=[],
            consensus_score=1.0 if filtered else 0.0,
            attack_indicators=[],
            audit_log=[AMemGuardAuditEvent(event="acl_filtered")],
        )


class MemoryWriteGate:
    """Two-lane write gate that rejects credentials before optional embedding."""

    OWNER_SOURCES = frozenset({"owner", "owner_verified", "architecture_decision"})
    EXTERNAL_SOURCES = frozenset({"web", "mcp", "file", "external"})

    def __init__(self, embedder: Callable[[str], object] | None = None):
        self.embedder = embedder
        self.records: list[MemoryRecord] = []
        self.quarantine: list[tuple[str, str, str]] = []

    @staticmethod
    def _validate_content(content: str, data_class: str) -> None:
        if data_class == "D3":
            raise MemoryWriteRejected("D3 content cannot be stored in memory.")
        if any(pattern.search(content) for pattern in _SECRET_PATTERNS):
            raise MemoryWriteRejected("Credential-like content was blocked before memory write.")

    def write(
        self,
        content: str,
        *,
        owner_id: str,
        project_scope: str,
        agent_id: str,
        source_origin: str,
        trust_tier: TrustTier,
        data_class: DataClass = "D1",
    ) -> MemoryRecord:
        if not all((content.strip(), owner_id, project_scope, agent_id, source_origin)):
            raise MemoryWriteRejected("Memory content and access scope are required.")
        source = source_origin.strip().lower()
        if trust_tier == "OWNER_VERIFIED" and source not in self.OWNER_SOURCES:
            raise MemoryWriteRejected("External sources cannot enter the owner-verified lane.")
        if trust_tier == "EXTERNAL_UNTRUSTED" and source not in self.EXTERNAL_SOURCES:
            raise MemoryWriteRejected("External-untrusted records require an external source.")
        self._validate_content(content, data_class)
        if _SUSPICIOUS_INSTRUCTIONS.search(content):
            self.quarantine.append((owner_id, project_scope, source_origin))
            raise MemoryWriteRejected("Instruction-like memory payload was quarantined.")
        record = MemoryRecord(
            content=content.strip(),
            owner_id=owner_id,
            project_scope=project_scope,
            agent_id=agent_id,
            source_origin=source_origin,
            trust_tier=trust_tier,
            data_class=data_class,
        )
        # The embedding callback is reached only after all privacy and poison checks pass.
        if self.embedder is not None:
            self.embedder(record.content)
        self.records.append(record)
        return record

    def compact(
        self,
        records: Sequence[MemoryRecord],
        *,
        target_trust_tier: TrustTier,
        amemguard: ConsensusMemoryValidator | None = None,
    ) -> str:
        if not records:
            raise MemoryWriteRejected("Cannot compact an empty record set.")
        if any(record.status != "active" for record in records):
            raise MemoryWriteRejected("Quarantined or inactive records cannot be compacted.")
        if amemguard is not None and any(
            record.record_id in amemguard.quarantined_ids for record in records
        ):
            raise MemoryWriteRejected("A-MemGuard quarantined records cannot be compacted.")
        if target_trust_tier == "OWNER_VERIFIED" and any(
            record.trust_tier != "OWNER_VERIFIED" for record in records
        ):
            raise MemoryWriteRejected(
                "External-untrusted records cannot be merged into trusted semantic summaries."
            )
        scope_pairs = {(record.owner_id, record.project_scope) for record in records}
        if len(scope_pairs) != 1:
            raise MemoryWriteRejected("Compaction cannot cross owner or project boundaries.")
        combined = "\n".join(record.content for record in records)
        self._validate_content(combined, "D1")
        if _SUSPICIOUS_INSTRUCTIONS.search(combined):
            raise MemoryWriteRejected("Instruction-like content cannot enter a compacted summary.")
        return combined


__all__ = [
    "MemoryAccessContext",
    "MemoryRecord",
    "MemoryWriteGate",
    "MemoryWriteRejected",
    "RetrievalACL",
]
