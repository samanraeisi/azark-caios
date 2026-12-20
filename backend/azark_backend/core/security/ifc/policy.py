"""Fail-closed InformationFlowPolicy enforcing confidentiality, integrity, and declassification."""

from __future__ import annotations

import enum
import hmac
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from core.security.ifc.labels import (
    Confidentiality,
    FlowLabel,
    Integrity,
    TaintEnvelope,
    _normalize_compartments,
)
from core.security.ifc.lineage import DataLineageGraph, LedgerEntry


class IFCBlockedError(PermissionError):
    """Raised fail-closed when an information flow policy invariant is violated."""


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _normalize_egress_mode(value: Any) -> str:
    if isinstance(value, enum.Enum):
        return str(value.value)
    return str(value).strip().upper() or "LOCAL_ONLY"


@dataclass(frozen=True)
class SinkDescriptor:
    """Security policy contract describing a destination sink."""

    sink_id: str
    max_confidentiality: Confidentiality
    min_integrity: Integrity
    allowed_compartments: frozenset[str] = field(default_factory=frozenset)
    egress_mode: str = "LOCAL_ONLY"
    description: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.sink_id, str) or not self.sink_id.strip():
            raise ValueError("sink_id must be a non-empty string.")
        if not isinstance(self.max_confidentiality, Confidentiality):
            raise ValueError("max_confidentiality must be a Confidentiality enum member.")
        if not isinstance(self.min_integrity, Integrity):
            raise ValueError("min_integrity must be an Integrity enum member.")
        object.__setattr__(
            self, "allowed_compartments", _normalize_compartments(self.allowed_compartments)
        )
        object.__setattr__(self, "egress_mode", _normalize_egress_mode(self.egress_mode))


@dataclass(frozen=True)
class OwnerDeclassificationToken:
    """Single-use, reason-logged owner token bound to an exact node, sink, and payload digest."""

    token_id: str
    lineage_node_id: str
    sink_id: str
    payload_sha256: str
    reason: str
    approver_id: str
    target_confidentiality: Confidentiality | None = None
    target_integrity: Integrity | None = None
    target_compartments: frozenset[str] | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    expires_at: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "created_at", _to_utc(self.created_at))
        if self.expires_at is not None:
            object.__setattr__(self, "expires_at", _to_utc(self.expires_at))
        if self.target_compartments is not None:
            object.__setattr__(
                self, "target_compartments", _normalize_compartments(self.target_compartments)
            )


def issue_declassification_token(
    *,
    lineage_node_id: str,
    sink_id: str,
    payload_sha256: str,
    reason: str,
    approver_id: str = "owner",
    ttl_seconds: float = 300.0,
    target_confidentiality: Confidentiality | None = None,
    target_integrity: Integrity | None = None,
    target_compartments: frozenset[str] | None = None,
    now: datetime | None = None,
    token_id: str | None = None,
) -> OwnerDeclassificationToken:
    """Issue a scoped, single-use OwnerDeclassificationToken with default expiry."""
    if not reason.strip():
        raise ValueError("Declassification reason must be non-empty.")
    if ttl_seconds <= 0:
        raise ValueError("ttl_seconds must be positive.")
    issued = _to_utc(now) if now is not None else datetime.now(UTC)
    return OwnerDeclassificationToken(
        token_id=token_id or f"odc-{uuid4().hex}",
        lineage_node_id=lineage_node_id,
        sink_id=sink_id,
        payload_sha256=payload_sha256,
        reason=reason.strip(),
        approver_id=approver_id.strip(),
        target_confidentiality=target_confidentiality,
        target_integrity=target_integrity,
        target_compartments=target_compartments,
        created_at=issued,
        expires_at=issued + timedelta(seconds=ttl_seconds),
    )


@dataclass(frozen=True)
class FlowDecision:
    """Structured result of evaluating a data flow against a SinkDescriptor."""

    allowed: bool
    action: Literal["ALLOW", "DENY", "DECLASSIFIED"]
    reason: str
    sink_id: str
    lineage_node_id: str
    payload_sha256: str
    effective_label: FlowLabel | None
    violations: tuple[str, ...] = ()
    declassification_token_id: str | None = None
    ledger_entry: LedgerEntry | None = None


class InformationFlowPolicy:
    """Fail-closed IFC policy gate with single-use declassification and hash-chained audit."""

    def __init__(
        self,
        lineage: DataLineageGraph | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.lineage = lineage if lineage is not None else DataLineageGraph()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._consumed_tokens: set[str] = set()

    def _finish_deny(
        self,
        *,
        sink_id: str,
        node_id: str,
        digest: str,
        label: FlowLabel | None,
        reason: str,
        violations: tuple[str, ...],
        raise_on_deny: bool,
    ) -> FlowDecision:
        audit_label = label or FlowLabel(
            confidentiality=Confidentiality.SECRET,
            integrity=Integrity.UNTRUSTED_EXTERNAL,
            source_id="invalid_input",
        )
        entry = self.lineage.record_decision(
            node_id,
            sink_id=sink_id,
            action="DENY",
            payload_sha256=digest,
            label=audit_label,
            reason=reason,
        )
        decision = FlowDecision(
            allowed=False,
            action="DENY",
            reason=reason,
            sink_id=sink_id,
            lineage_node_id=node_id,
            payload_sha256=digest,
            effective_label=label,
            violations=violations,
            ledger_entry=entry,
        )
        if raise_on_deny:
            raise IFCBlockedError(reason)
        return decision

    def _validate_and_apply_token_locked(
        self,
        *,
        token: Any,
        label: FlowLabel,
        node_id: str,
        sink: SinkDescriptor,
        digest: str,
        disallowed_compartments: frozenset[str],
    ) -> tuple[FlowLabel | None, str]:
        if not isinstance(token, OwnerDeclassificationToken):
            return None, "invalid_declassification_token"
        if not all(
            isinstance(v, str) and bool(v.strip())
            for v in (
                token.token_id,
                token.lineage_node_id,
                token.sink_id,
                token.payload_sha256,
                token.reason,
                token.approver_id,
            )
        ):
            return None, "malformed_declassification_token"

        if token.token_id in self._consumed_tokens:
            return None, "token_replayed"

        now = _to_utc(self._clock())
        if token.expires_at is not None and now >= _to_utc(token.expires_at):
            return None, "token_expired"

        if token.lineage_node_id != node_id:
            return None, "token_node_mismatch"

        if token.sink_id != sink.sink_id:
            return None, "token_sink_mismatch"

        if not digest or not hmac.compare_digest(token.payload_sha256, digest):
            return None, "token_payload_mismatch"

        if token.target_confidentiality is not None:
            if not isinstance(token.target_confidentiality, Confidentiality):
                return None, "invalid_target_confidentiality"
            new_conf = token.target_confidentiality
        else:
            new_conf = min(label.confidentiality, sink.max_confidentiality)

        if new_conf > sink.max_confidentiality:
            return None, "declassification_confidentiality_insufficient"

        if token.target_integrity is not None:
            if not isinstance(token.target_integrity, Integrity):
                return None, "invalid_target_integrity"
            new_integ = token.target_integrity
        else:
            new_integ = max(label.integrity, sink.min_integrity)

        if sink.min_integrity > new_integ:
            return None, "endorsement_integrity_insufficient"

        if token.target_compartments is not None:
            if token.target_compartments - sink.allowed_compartments:
                return None, "declassification_compartments_insufficient"
            new_compartments = token.target_compartments
        elif disallowed_compartments:
            new_compartments = label.compartments & sink.allowed_compartments
        else:
            new_compartments = label.compartments

        self._consumed_tokens.add(token.token_id)
        new_label = FlowLabel(
            confidentiality=new_conf,
            integrity=new_integ,
            compartments=new_compartments,
            source_id=f"declassified:{token.token_id}",
        )
        return new_label, "ok"

    def check_flow(
        self,
        envelope_or_label: TaintEnvelope[Any] | FlowLabel,
        sink: SinkDescriptor,
        *,
        payload_sha256: str = "",
        lineage_node_id: str | None = None,
        declassification_token: OwnerDeclassificationToken | None = None,
        raise_on_deny: bool = False,
    ) -> FlowDecision:
        """Evaluate whether data may flow to ``sink`` under confidentiality and integrity rules."""
        if not isinstance(sink, SinkDescriptor):
            reason = "Invalid SinkDescriptor; flow rejected fail-closed."
            return self._finish_deny(
                sink_id="unknown",
                node_id=lineage_node_id or "unknown",
                digest=payload_sha256,
                label=None,
                reason=reason,
                violations=("invalid_sink",),
                raise_on_deny=raise_on_deny,
            )

        if isinstance(envelope_or_label, TaintEnvelope):
            label = envelope_or_label.label
            node_id = envelope_or_label.lineage_node_id
            digest = payload_sha256 or envelope_or_label.payload_sha256
        elif isinstance(envelope_or_label, FlowLabel):
            label = envelope_or_label
            node_id = lineage_node_id or f"ln-anon-{uuid4().hex}"
            digest = payload_sha256
        else:
            reason = "Invalid envelope or FlowLabel; flow rejected fail-closed."
            return self._finish_deny(
                sink_id=sink.sink_id,
                node_id=lineage_node_id or "unknown",
                digest=payload_sha256,
                label=None,
                reason=reason,
                violations=("invalid_label",),
                raise_on_deny=raise_on_deny,
            )

        violations: list[str] = []
        if label.confidentiality > sink.max_confidentiality:
            violations.append(
                f"confidentiality_exceeds_sink_max:{label.confidentiality.name}>{sink.max_confidentiality.name}"
            )
        disallowed_compartments = label.compartments - sink.allowed_compartments
        if disallowed_compartments:
            violations.append(
                "disallowed_compartments:" + ",".join(sorted(disallowed_compartments))
            )
        if sink.min_integrity > label.integrity:
            violations.append(
                f"integrity_below_sink_min:{label.integrity.name}<{sink.min_integrity.name}"
            )

        with self._lock:
            if not violations:
                reason = (
                    f"Flow allowed to sink '{sink.sink_id}' "
                    f"(conf={label.confidentiality.name}, integ={label.integrity.name})."
                )
                entry = self.lineage.record_decision(
                    node_id,
                    sink_id=sink.sink_id,
                    action="ALLOW",
                    payload_sha256=digest,
                    label=label,
                    reason=reason,
                )
                return FlowDecision(
                    allowed=True,
                    action="ALLOW",
                    reason=reason,
                    sink_id=sink.sink_id,
                    lineage_node_id=node_id,
                    payload_sha256=digest,
                    effective_label=label,
                    violations=(),
                    ledger_entry=entry,
                )

            if declassification_token is None:
                reason = (
                    f"Flow denied to sink '{sink.sink_id}': " + "; ".join(violations)
                )
                return self._finish_deny(
                    sink_id=sink.sink_id,
                    node_id=node_id,
                    digest=digest,
                    label=label,
                    reason=reason,
                    violations=tuple(violations),
                    raise_on_deny=raise_on_deny,
                )

            new_label, token_status = self._validate_and_apply_token_locked(
                token=declassification_token,
                label=label,
                node_id=node_id,
                sink=sink,
                digest=digest,
                disallowed_compartments=disallowed_compartments,
            )
            if new_label is None:
                reason = (
                    f"Flow denied to sink '{sink.sink_id}': declassification rejected "
                    f"({token_status}); original violations: " + "; ".join(violations)
                )
                return self._finish_deny(
                    sink_id=sink.sink_id,
                    node_id=node_id,
                    digest=digest,
                    label=label,
                    reason=reason,
                    violations=tuple([*violations, token_status]),
                    raise_on_deny=raise_on_deny,
                )

            declass_reason = (
                f"Declassified by '{declassification_token.approver_id}' "
                f"(token={declassification_token.token_id}) for sink '{sink.sink_id}': "
                f"{declassification_token.reason}"
            )
            if disallowed_compartments:
                declass_reason += (
                    " [compartments_cleared="
                    + ",".join(sorted(disallowed_compartments))
                    + "]"
                )
            decl_node, entry = self.lineage.record_declassification(
                node_id,
                new_label,
                sink_id=sink.sink_id,
                payload_sha256=digest,
                reason=declass_reason,
                token_id=declassification_token.token_id,
                approver_id=declassification_token.approver_id,
            )
            return FlowDecision(
                allowed=True,
                action="DECLASSIFIED",
                reason=declass_reason,
                sink_id=sink.sink_id,
                lineage_node_id=decl_node.node_id,
                payload_sha256=digest,
                effective_label=new_label,
                violations=tuple(violations),
                declassification_token_id=declassification_token.token_id,
                ledger_entry=entry,
            )

    def enforce_flow(
        self,
        envelope_or_label: TaintEnvelope[Any] | FlowLabel,
        sink: SinkDescriptor,
        *,
        payload_sha256: str = "",
        lineage_node_id: str | None = None,
        declassification_token: OwnerDeclassificationToken | None = None,
    ) -> FlowDecision:
        """Fail-closed helper that raises IFCBlockedError on any denied flow."""
        return self.check_flow(
            envelope_or_label,
            sink,
            payload_sha256=payload_sha256,
            lineage_node_id=lineage_node_id,
            declassification_token=declassification_token,
            raise_on_deny=True,
        )


__all__ = [
    "FlowDecision",
    "IFCBlockedError",
    "InformationFlowPolicy",
    "OwnerDeclassificationToken",
    "SinkDescriptor",
    "issue_declassification_token",
]
