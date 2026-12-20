"""Typed models for the Phase-3 nightly evolution consolidation engine.

These models are deliberately self-contained (no live skill/playbook/system
prompt objects) so a nightly cycle can only ever *propose* changes.  A
``EvolutionProposal`` is always persisted first as
``PENDING_OWNER_APPROVAL`` with a tamper-evident ``content_sha256`` over its
canonical content payload; nothing in this module applies a proposal to a
live catalog.

Note on naming: the legacy v1.5 worktree pipeline in
``core.evolution.nightly_pipeline`` defines its own architect-proposal
dataclass, accessible at that fully-qualified submodule path.  The class
here is the Phase-3 consolidation proposal (``core.evolution.models``).

Schema conventions follow the existing skill/playbook models in this
codebase: Pydantic ``BaseModel`` with ``Literal`` status/kind unions.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator

TraceOutcome = Literal["success", "failure", "aborted"]
Sensitivity = Literal["PUBLIC", "INTERNAL", "PRIVATE", "SECRET"]
ProposalKind = Literal[
    "memory_consolidation", "skill_patch", "playbook_patch", "routing_rule"
]
ProposalStatus = Literal["PENDING_OWNER_APPROVAL", "APPROVED", "REJECTED", "EXPIRED"]
CycleStatus = Literal["RUNNING", "COMPLETED", "BUDGET_EXHAUSTED", "FAILED"]


class ProposalTamperError(ValueError):
    """Raised when a stored proposal's content no longer matches its hash."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _canonical_json(value: Any) -> str:
    """Deterministic JSON encoding for hashing / serialization."""
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            default=str,
        )
    except (TypeError, ValueError):
        return json.dumps(str(value), ensure_ascii=False)


class EvalReport(BaseModel):
    """Structured result of the deterministic offline evaluation gate."""

    passed: bool = False
    pass_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    baseline_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    regressions: list[str] = Field(default_factory=list)
    reason: str = ""


class EpisodicTrace(BaseModel):
    """One episodic execution trace eligible for nightly consolidation."""

    trace_id: str = Field(default_factory=lambda: f"trace-{uuid4().hex[:12]}")
    timestamp_utc: datetime = Field(default_factory=_utcnow)
    domain: str = ""
    intent: str = ""
    outcome: TraceOutcome = "success"
    tool_calls: list[Any] = Field(default_factory=list)
    latency_ms: float = Field(default=0.0, ge=0.0)
    tokens_used: int = Field(default=0, ge=0)
    lessons: list[str] = Field(default_factory=list)
    sensitivity: Sensitivity = "INTERNAL"

    @field_validator("outcome", mode="before")
    @classmethod
    def _normalize_outcome(cls, value: Any) -> Any:
        return str(value).strip().lower() if isinstance(value, str) else value

    @field_validator("sensitivity", mode="before")
    @classmethod
    def _normalize_sensitivity(cls, value: Any) -> Any:
        return str(value).strip().upper() if isinstance(value, str) else value

    @field_validator("tool_calls", "lessons", mode="before")
    @classmethod
    def _none_to_empty_list(cls, value: Any) -> Any:
        if value is None:
            return []
        if isinstance(value, (str, dict)):
            return [value]
        return value

    @field_validator("trace_id", "domain", "intent", mode="before")
    @classmethod
    def _strip_strings(cls, value: Any) -> Any:
        return str(value).strip() if isinstance(value, str) else value

    @property
    def is_secret(self) -> bool:
        return self.sensitivity == "SECRET"


class EvolutionProposal(BaseModel):
    """A hashed, HITL-gated nightly consolidation proposal.

    ``content_sha256`` is computed over the canonical content payload
    (proposal identity, kind, title/summary, diff payload, evidence,
    risk tier and eval report).  Lifecycle fields (``status`` and the
    review metadata) are intentionally excluded so owner approve/reject
    transitions do not invalidate the reviewed-content hash.
    """

    proposal_id: str = Field(default_factory=lambda: f"prop-{uuid4().hex[:12]}")
    cycle_id: str = ""
    kind: ProposalKind = "memory_consolidation"
    title: str = ""
    summary: str = ""
    diff_payload: Any = Field(default_factory=dict)
    evidence_trace_ids: list[str] = Field(default_factory=list)
    eval_report: EvalReport | dict[str, Any] | None = None
    risk_tier: Literal[2, 3] = 2
    status: ProposalStatus = "PENDING_OWNER_APPROVAL"
    content_sha256: str = ""
    # Owner-review metadata; recorded only via explicit approve/reject.
    reviewed_by: str = ""
    review_reason: str = ""
    reviewed_at: datetime | None = None

    @field_validator("kind", mode="before")
    @classmethod
    def _normalize_kind(cls, value: Any) -> Any:
        return str(value).strip().lower() if isinstance(value, str) else value

    @field_validator("status", mode="before")
    @classmethod
    def _normalize_status(cls, value: Any) -> Any:
        return str(value).strip().upper() if isinstance(value, str) else value

    @field_validator("evidence_trace_ids", mode="before")
    @classmethod
    def _none_evidence(cls, value: Any) -> Any:
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        return value

    @field_validator("diff_payload", mode="before")
    @classmethod
    def _none_diff(cls, value: Any) -> Any:
        return {} if value is None else value

    @field_validator("proposal_id", "cycle_id", "title", "summary", mode="before")
    @classmethod
    def _strip_text(cls, value: Any) -> Any:
        return str(value).strip() if isinstance(value, str) else value

    def normalized_eval_report(self) -> EvalReport | None:
        if self.eval_report is None:
            return None
        if isinstance(self.eval_report, EvalReport):
            return self.eval_report
        try:
            return EvalReport.model_validate(self.eval_report)
        except Exception:
            return None

    def canonical_payload(self) -> dict[str, Any]:
        """Canonical content payload covered by ``content_sha256``."""
        report = self.normalized_eval_report()
        return {
            "proposal_id": self.proposal_id,
            "cycle_id": self.cycle_id,
            "kind": self.kind,
            "title": self.title,
            "summary": self.summary,
            "diff_payload": self.diff_payload,
            "evidence_trace_ids": list(self.evidence_trace_ids),
            "eval_report": report.model_dump(mode="json") if report else None,
            "risk_tier": self.risk_tier,
        }

    def compute_content_sha256(self) -> str:
        """Tamper-evident SHA-256 over the canonical content payload."""
        encoded = _canonical_json(self.canonical_payload()).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def verify_content_hash(self) -> bool:
        stored = str(self.content_sha256 or "").strip().lower()
        return bool(stored) and stored == self.compute_content_sha256()


class NightlyCycleReport(BaseModel):
    """Outcome of one nightly cycle (idempotent per ``cycle_id``)."""

    cycle_id: str = ""
    started_at: datetime = Field(default_factory=_utcnow)
    finished_at: datetime | None = None
    traces_scanned: int = Field(default=0, ge=0)
    traces_skipped_sensitive: int = Field(default=0, ge=0)
    proposals_created: int = Field(default=0, ge=0)
    proposals_blocked_by_eval: int = Field(default=0, ge=0)
    budget_exhausted: bool = False
    status: CycleStatus = "RUNNING"
    errors: list[str] = Field(default_factory=list)

    @field_validator("status", mode="before")
    @classmethod
    def _normalize_cycle_status(cls, value: Any) -> Any:
        return str(value).strip().upper() if isinstance(value, str) else value

    @field_validator("cycle_id", mode="before")
    @classmethod
    def _strip_cycle_id(cls, value: Any) -> Any:
        return str(value).strip() if isinstance(value, str) else value


__all__ = [
    "CycleStatus",
    "EpisodicTrace",
    "EvalReport",
    "EvolutionProposal",
    "NightlyCycleReport",
    "ProposalKind",
    "ProposalStatus",
    "ProposalTamperError",
    "Sensitivity",
    "TraceOutcome",
]
