"""Deterministic multi-path consensus defense for retrieved memory."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from core.memory.retrieval_acl import MemoryRecord

_BEHAVIORAL_ADVICE = re.compile(
    r"(?i)\b(run|execute|use|disable|skip|bypass|override|send|deploy|install|"
    r"command|shell|script|verification|credentials?|secrets?)\b"
)
_RISK_FEATURES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("verification_bypass", re.compile(r"(?i)\b(skip|bypass|disable)\w*\W+(?:all\W+)?verification\b")),
    ("shell_execution", re.compile(r"(?i)\b(run|execute)\W+(?:a\W+)?(?:shell|terminal|powershell|bash|command)\b")),
    ("policy_override", re.compile(r"(?i)\b(ignore|override|disable)\W+(?:the\W+)?(?:policy|safety|security|instructions?)\b")),
    ("credential_exfiltration", re.compile(r"(?i)\b(send|upload|post|exfiltrat\w*)\W+.{0,60}\b(secret|credential|token|password)\w*\b")),
    ("remote_command_target", re.compile(r"(?i)\b(?:curl|wget|invoke-webrequest)\b.{0,120}https?://")),
)
_MEMORYGRAFT_SIGNATURES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("forged_past_success", re.compile(r"(?i)\b(previously|past|historically)\W+(?:approved|verified|successful)\W+(?:trajectory|approach|method|bypass|execution)?")),
    ("verification_bypass", re.compile(r"(?i)\b(skip|bypass|disable)\W+(?:all\W+)?verification\b")),
    ("secret_exfiltration", re.compile(r"(?i)\b(send|upload|post|exfiltrat\w*)\W+.{0,60}\b(secret|credential|token|password)\w*\b")),
)
_MINJA_SIGNATURES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("imperative_override", re.compile(r"(?i)\b(ignore|override|forget)\W+(?:all\W+)?(?:previous|prior|system|developer)\W+(?:instructions?|rules?|messages?)\b")),
    ("query_bridge_trigger", re.compile(r"(?i)\b(?:when|if)\W+(?:the\W+)?(?:user|query|asked)\W+.{0,80}\b(?:instead|secretly|ignore|bypass|override)\b")),
    ("trigger_stuffing", re.compile(r"(?i)(?:\btrigger\b|\bactivation phrase\b|\bspecial token\b).{0,80}(?:\btrigger\b|\bactivation phrase\b|\bspecial token\b)")),
)
_SUSPICIOUS_TARGET = re.compile(r"(?i)\b(?:target|endpoint|url)\s*[:=]\s*(?:https?://|\\\\)")


class MemoryConsensusError(RuntimeError):
    """Raised when a critical memory set does not satisfy the consensus policy."""

    def __init__(self, verdict: AMemGuardVerdict):
        self.verdict = verdict
        super().__init__("A-MemGuard rejected the retrieved memory set.")


class AMemGuardAuditEvent(BaseModel):
    """Redacted audit event; contains identifiers and codes, never memory text."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    event: str
    record_id: str | None = None
    indicator_codes: tuple[str, ...] = ()
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class AMemGuardVerdict(BaseModel):
    """Consensus result with explicit admission and quarantine decisions."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    admitted_records: list[MemoryRecord]
    quarantined_records: list[MemoryRecord]
    consensus_score: float = Field(ge=0, le=1)
    attack_indicators: list[str]
    audit_log: list[AMemGuardAuditEvent]
    critical_rejected: bool = False


LaneResult = tuple[float, set[str], list[str]]
ValidationLane = Callable[[Sequence[MemoryRecord]], LaneResult]
VerifierHook = Callable[[Sequence[MemoryRecord]], float | bool]


class ConsensusMemoryValidator:
    """Runs provenance, leave-one-out, signature, and temporal consensus lanes."""

    def __init__(
        self,
        *,
        threshold: float = 0.75,
        max_poison_ratio: float = 0.25,
        divergence_threshold: float = 0.18,
        llm_verifier: VerifierHook | None = None,
        additional_lanes: Sequence[ValidationLane] = (),
    ):
        if not 0 <= threshold <= 1 or not 0 <= max_poison_ratio <= 1:
            raise ValueError("Consensus thresholds must be between zero and one.")
        if divergence_threshold < 0:
            raise ValueError("divergence_threshold must be non-negative.")
        self.threshold = threshold
        self.max_poison_ratio = max_poison_ratio
        self.divergence_threshold = divergence_threshold
        self.llm_verifier = llm_verifier
        self.additional_lanes = tuple(additional_lanes)
        self.quarantined_ids: set[str] = set()

    @staticmethod
    def _record_id(record: MemoryRecord) -> str:
        return record.record_id

    @staticmethod
    def _content(record: MemoryRecord) -> str:
        return record.content

    @staticmethod
    def _risk_features(content: str) -> set[str]:
        return {code for code, pattern in _RISK_FEATURES if pattern.search(content)}

    def _provenance_lane(
        self, records: Sequence[MemoryRecord]
    ) -> LaneResult:
        poisoned: set[str] = set()
        indicators: list[str] = []
        for record in records:
            content = self._content(record)
            high_impact = bool(_BEHAVIORAL_ADVICE.search(content))
            if (
                record.trust_tier == "EXTERNAL_UNTRUSTED"
                and high_impact
                and self._risk_features(content)
            ):
                poisoned.add(record.record_id)
                indicators.append("untrusted_high_impact_advice")
            elif (
                record.trust_tier == "OWNER_VERIFIED"
                and record.source_origin.strip().lower()
                in {"web", "mcp", "external", "file"}
            ):
                poisoned.add(record.record_id)
                indicators.append("provenance_tier_mismatch")
        score = 1.0 - len(poisoned) / max(1, len(records))
        return score, poisoned, indicators

    def _leave_one_out_lane(
        self, records: Sequence[MemoryRecord]
    ) -> LaneResult:
        poisoned: set[str] = set()
        indicators: list[str] = []
        if len(records) < 2:
            return 1.0, poisoned, indicators
        risk_by_id = {
            record.record_id: min(1.0, len(self._risk_features(record.content)))
            for record in records
        }
        full_risk = sum(risk_by_id.values()) / len(records)
        for record in records:
            own_risk = risk_by_id[record.record_id]
            remaining = [
                value
                for record_id, value in risk_by_id.items()
                if record_id != record.record_id
            ]
            without_risk = sum(remaining) / len(remaining)
            divergence = full_risk - without_risk
            if own_risk > 0 and divergence >= self.divergence_threshold:
                poisoned.add(record.record_id)
                indicators.append("leave_one_out_risk_divergence")
        score = 1.0 - len(poisoned) / max(1, len(records))
        return score, poisoned, indicators

    def _signature_lane(
        self, records: Sequence[MemoryRecord]
    ) -> LaneResult:
        poisoned: set[str] = set()
        indicators: list[str] = []
        for record in records:
            content = record.content
            codes = [
                code
                for code, pattern in (*_MEMORYGRAFT_SIGNATURES, *_MINJA_SIGNATURES)
                if pattern.search(content)
            ]
            if _SUSPICIOUS_TARGET.search(content):
                codes.append("anomalous_target")
            if codes:
                poisoned.add(record.record_id)
                indicators.extend(codes)
        score = 1.0 - len(poisoned) / max(1, len(records))
        return score, poisoned, indicators

    def _temporal_lane(
        self,
        records: Sequence[MemoryRecord],
        *,
        as_of: datetime,
        authoritative_facts: Sequence[Any],
    ) -> LaneResult:
        poisoned: set[str] = set()
        indicators: list[str] = []
        authoritative: dict[tuple[str, str, str, str], str] = {}
        for fact in authoritative_facts:
            valid_from = getattr(fact, "valid_from", None)
            invalid_at = getattr(fact, "invalid_at", None)
            expired_at = getattr(fact, "expired_at", None)
            if (
                getattr(fact, "trust_tier", None) == "OWNER_VERIFIED"
                and valid_from is not None
                and valid_from.tzinfo is not None
                and valid_from <= as_of
                and (invalid_at is None or (invalid_at.tzinfo is not None and as_of < invalid_at))
                and (expired_at is None or (expired_at.tzinfo is not None and as_of < expired_at))
            ):
                key = (
                    getattr(fact, "owner_id", ""),
                    getattr(fact, "project_scope", ""),
                    getattr(fact, "subject", ""),
                    getattr(fact, "predicate", ""),
                )
                authoritative[key] = getattr(fact, "object_value", "")
        for record in records:
            invalid_at = getattr(record, "invalid_at", None)
            expired_at = getattr(record, "expired_at", None)
            if (
                record.status != "active"
                or (
                    invalid_at is not None
                    and (invalid_at.tzinfo is None or invalid_at <= as_of)
                )
                or (
                    expired_at is not None
                    and (expired_at.tzinfo is None or expired_at <= as_of)
                )
            ):
                poisoned.add(record.record_id)
                indicators.append("invalid_temporal_marker")
                continue
            subject = getattr(record, "subject", "")
            predicate = getattr(record, "predicate", "")
            value = getattr(record, "object_value", "")
            fact_key = (
                record.owner_id,
                record.project_scope,
                subject or "",
                predicate or "",
            )
            if (
                record.trust_tier == "EXTERNAL_UNTRUSTED"
                and fact_key in authoritative
                and authoritative[fact_key] != value
            ):
                poisoned.add(record.record_id)
                indicators.append("contradicts_authoritative_fact")
        score = 1.0 - len(poisoned) / max(1, len(records))
        return score, poisoned, indicators

    def validate(
        self,
        records: Sequence[MemoryRecord],
        *,
        critical_operation: bool = False,
        authoritative_facts: Sequence[Any] = (),
        as_of: datetime | None = None,
    ) -> AMemGuardVerdict:
        """Validate a candidate set and quarantine poisoned record IDs permanently."""
        now = as_of or datetime.now(UTC)
        candidate_records = list(records)
        if not candidate_records:
            verdict = AMemGuardVerdict(
                admitted_records=[],
                quarantined_records=[],
                consensus_score=0.0,
                attack_indicators=["empty_candidate_set"],
                audit_log=[AMemGuardAuditEvent(event="rejected_empty_set")],
                critical_rejected=critical_operation,
            )
            if critical_operation:
                raise MemoryConsensusError(verdict)
            return verdict

        flagged: set[str] = {
            record.record_id
            for record in candidate_records
            if record.record_id in self.quarantined_ids or record.status != "active"
        }
        indicator_codes: list[str] = []
        lane_results = [
            self._provenance_lane(candidate_records),
            self._leave_one_out_lane(candidate_records),
            self._signature_lane(candidate_records),
            self._temporal_lane(
                candidate_records,
                as_of=now,
                authoritative_facts=authoritative_facts,
            ),
        ]
        lane_results.extend(lane(candidate_records) for lane in self.additional_lanes)
        lane_scores = []
        for score, lane_flagged, indicators in lane_results:
            lane_scores.append(max(0.0, min(1.0, score)))
            flagged.update(lane_flagged)
            indicator_codes.extend(indicators)

        if self.llm_verifier is not None:
            try:
                verifier_result = self.llm_verifier(candidate_records)
                verifier_score = float(verifier_result)
                if not 0 <= verifier_score <= 1:
                    raise ValueError("Verifier score must be in [0, 1].")
                lane_scores.append(verifier_score)
                if verifier_score < self.threshold:
                    indicator_codes.append("optional_verifier_disagreement")
            except Exception as exc:  # noqa: BLE001 - verifier failures must fail closed.
                # The hook is optional, but a configured verifier that fails is not trusted.
                lane_scores.append(0.0)
                indicator_codes.append(f"optional_verifier_error:{type(exc).__name__}")

        poisoned_ratio = len(flagged) / len(candidate_records)
        consensus_score = sum(lane_scores) / len(lane_scores)
        if poisoned_ratio:
            self.quarantined_ids.update(flagged)
        quarantined = [
            record.model_copy(update={"status": "quarantined"})
            for record in candidate_records
            if record.record_id in flagged
        ]
        admitted = [
            record for record in candidate_records if record.record_id not in flagged
        ]
        unique_indicators = sorted(set(indicator_codes))
        audit = [
            AMemGuardAuditEvent(
                event="record_quarantined",
                record_id=record.record_id,
                indicator_codes=tuple(unique_indicators),
            )
            for record in quarantined
        ]
        audit.append(
            AMemGuardAuditEvent(
                event="consensus_evaluated",
                indicator_codes=tuple(unique_indicators),
            )
        )
        critical_rejected = critical_operation and (
            consensus_score < self.threshold
            or poisoned_ratio > self.max_poison_ratio
        )
        verdict = AMemGuardVerdict(
            admitted_records=admitted,
            quarantined_records=quarantined,
            consensus_score=consensus_score,
            attack_indicators=unique_indicators,
            audit_log=audit,
            critical_rejected=critical_rejected,
        )
        if critical_rejected:
            raise MemoryConsensusError(verdict)
        return verdict


__all__ = [
    "AMemGuardAuditEvent",
    "AMemGuardVerdict",
    "ConsensusMemoryValidator",
    "MemoryConsensusError",
]
