"""
AZARK OS v2.1 — Canonical Memory Retrieval Gateway.

``CanonicalMemoryGateway`` funnels all retrieved memory results (unified
context, Neo4j keyword hits, episodic memories) through two fail-closed
defenses before they reach API callers or prompts:

  1. ``RetrievalACL`` — owner/project scope, trust-tier, data-class cap and
     top-k fan-out cap (cross-project leakage blocked fail-closed).
  2. ``ConsensusMemoryValidator`` (AMemGuard) — provenance / leave-one-out /
     signature / temporal consensus lanes that quarantine poisoned records.

Only ``active``, in-scope, within-trust-tier, within-class-cap records survive.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from core.memory.amemguard import ConsensusMemoryValidator
from core.memory.bitemporal_graph import BiTemporalGraphStore
from core.memory.retrieval_acl import (
    MemoryAccessContext,
    MemoryRecord,
    RetrievalACL,
)


@dataclass
class CanonicalRetrievalResult:
    admitted_records: list[MemoryRecord]
    blocked_count: int
    quarantined_count: int
    acl_blocked_reasons: list[str]
    consensus_attack_indicators: list[str]
    consensus_score: float
    critical_rejected: bool


class CanonicalMemoryGateway:
    """Fail-closed canonical memory retrieval gateway."""

    def __init__(
        self,
        *,
        retrieval_acl: Optional[RetrievalACL] = None,
        validator: Optional[ConsensusMemoryValidator] = None,
        bitemporal_store: Any = None,
    ) -> None:
        if retrieval_acl is None:
            retrieval_acl = RetrievalACL(hard_top_k_ceiling=5)
        self.retrieval_acl = retrieval_acl
        if validator is None:
            validator = ConsensusMemoryValidator()
        self.validator = validator
        self.bitemporal_store = bitemporal_store

    def retrieve(
        self,
        records: list[MemoryRecord],
        context: MemoryAccessContext,
        *,
        critical_operation: bool = False,
    ) -> CanonicalRetrievalResult:
        """Funnel records through ACL then AMemGuard; return admitted subset."""
        acl_verdict = self.retrieval_acl.retrieve_with_verdict(
            records, context, critical_operation=critical_operation
        )
        admitted = list(acl_verdict.admitted_records)

        consensus_verdict = self.validator.validate(admitted, critical_operation=critical_operation)
        final = list(consensus_verdict.admitted_records)

        blocked_count = len(records) - len(admitted)
        quarantined_count = len(consensus_verdict.quarantined_records)

        return CanonicalRetrievalResult(
            admitted_records=final,
            blocked_count=blocked_count,
            quarantined_count=quarantined_count,
            acl_blocked_reasons=[],
            consensus_attack_indicators=list(consensus_verdict.attack_indicators),
            consensus_score=float(consensus_verdict.consensus_score),
            critical_rejected=bool(consensus_verdict.critical_rejected),
        )

    def filter_for_api(
        self,
        records: list[MemoryRecord],
        owner_id: str,
        project_scope: str,
        agent_id: str,
        *,
        top_k: int = 5,
        max_data_class: str = "D2_CONFIDENTIAL",
        allowed_trust_tiers: Optional[tuple[str, ...]] = None,
        critical_operation: bool = False,
    ) -> CanonicalRetrievalResult:
        """Convenience: build an access context from primitives and retrieve."""
        tiers: tuple[str, ...] = tuple(allowed_trust_tiers or ("OWNER_VERIFIED",))
        context = MemoryAccessContext(
            owner_id=owner_id,
            project_scope=project_scope,
            agent_id=agent_id,
            allowed_trust_tiers=tiers,
            max_data_class=max_data_class,
            top_k=top_k,
        )
        return self.retrieve(records, context, critical_operation=critical_operation)
