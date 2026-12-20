"""Thread-safe runtime guard wiring IFC policy, lineage DAG, and canonical sinks."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

from core.security.ifc.labels import (
    Confidentiality,
    FlowLabel,
    Integrity,
    TaintEnvelope,
    compute_payload_sha256,
)
from core.security.ifc.lineage import DataLineageGraph
from core.security.ifc.policy import (
    FlowDecision,
    IFCBlockedError,
    InformationFlowPolicy,
    OwnerDeclassificationToken,
    SinkDescriptor,
    issue_declassification_token as _issue_declassification_token,
)

CANONICAL_SINK_IDS: tuple[str, ...] = (
    "public_egress",
    "local_shell_tool",
    "filesystem_write_tool",
    "memory_store",
    "external_mcp_tool",
)


def build_default_sinks() -> dict[str, SinkDescriptor]:
    """Construct canonical fail-closed default sink descriptors."""
    sinks = (
        SinkDescriptor(
            sink_id="public_egress",
            max_confidentiality=Confidentiality.PUBLIC,
            min_integrity=Integrity.VERIFIED_LOCAL,
            allowed_compartments=frozenset(),
            egress_mode="EXPLICIT_OPT_IN",
            description=(
                "External public network egress sink; blocks INTERNAL/PRIVATE/SECRET, "
                "all compartments, and untrusted or LLM-derived payloads."
            ),
        ),
        SinkDescriptor(
            sink_id="local_shell_tool",
            max_confidentiality=Confidentiality.PRIVATE,
            min_integrity=Integrity.VERIFIED_LOCAL,
            allowed_compartments=frozenset({"ops"}),
            egress_mode="LOCAL_ONLY",
            description=(
                "Privileged local shell execution sink; blocks UNTRUSTED_EXTERNAL and "
                "DERIVED_LLM inputs to prevent prompt-injection command execution."
            ),
        ),
        SinkDescriptor(
            sink_id="filesystem_write_tool",
            max_confidentiality=Confidentiality.PRIVATE,
            min_integrity=Integrity.VERIFIED_LOCAL,
            allowed_compartments=frozenset({"ops", "workspace"}),
            egress_mode="LOCAL_ONLY",
            description=(
                "Local filesystem write sink; enforces VERIFIED_LOCAL+ integrity and "
                "restricts writes to ops/workspace compartments."
            ),
        ),
        SinkDescriptor(
            sink_id="memory_store",
            max_confidentiality=Confidentiality.SECRET,
            min_integrity=Integrity.DERIVED_LLM,
            allowed_compartments=frozenset({"general", "ops", "workspace", "memory", "pii"}),
            egress_mode="LOCAL_ONLY",
            description=(
                "Local persistent memory store; prevents direct poisoning from "
                "UNTRUSTED_EXTERNAL inputs."
            ),
        ),
        SinkDescriptor(
            sink_id="external_mcp_tool",
            max_confidentiality=Confidentiality.PUBLIC,
            min_integrity=Integrity.VERIFIED_LOCAL,
            allowed_compartments=frozenset(),
            egress_mode="APPROVED_REMOTE",
            description=(
                "External MCP tool sink; blocks non-PUBLIC data, compartments, "
                "and untrusted or LLM-derived inputs."
            ),
        ),
    )
    return {sink.sink_id: sink for sink in sinks}


def _sink_to_dict(sink: SinkDescriptor) -> dict[str, Any]:
    return {
        "sink_id": sink.sink_id,
        "max_confidentiality": sink.max_confidentiality.name,
        "min_integrity": sink.min_integrity.name,
        "allowed_compartments": sorted(sink.allowed_compartments),
        "egress_mode": sink.egress_mode,
        "description": sink.description,
    }


class IFCRuntimeGuard:
    """Thread-safe runtime facade over InformationFlowPolicy and DataLineageGraph."""

    def __init__(
        self,
        *,
        lineage: DataLineageGraph | None = None,
        policy: InformationFlowPolicy | None = None,
        sinks: Iterable[SinkDescriptor] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        if policy is not None:
            if lineage is not None and policy.lineage is not lineage:
                raise ValueError("Supplied lineage must match policy.lineage.")
            self.policy = policy
            self.lineage = policy.lineage
        else:
            self.lineage = lineage if lineage is not None else DataLineageGraph()
            self.policy = InformationFlowPolicy(self.lineage, clock=clock)
        self._clock = clock
        self._sinks: dict[str, SinkDescriptor] = build_default_sinks()
        if sinks is not None:
            for sink in sinks:
                self.register_sink(sink)
        self._issued_tokens: dict[str, OwnerDeclassificationToken] = {}

    def register_sink(self, sink: SinkDescriptor) -> SinkDescriptor:
        """Register or replace a named SinkDescriptor."""
        if not isinstance(sink, SinkDescriptor):
            raise TypeError(f"Expected SinkDescriptor, got {type(sink).__name__}.")
        with self._lock:
            self._sinks[sink.sink_id] = sink
        return sink

    def get_sink(self, sink_id: str) -> SinkDescriptor | None:
        """Return a registered SinkDescriptor by id, or None if unknown."""
        if not isinstance(sink_id, str):
            return None
        with self._lock:
            return self._sinks.get(sink_id.strip())

    def list_sinks(self) -> list[SinkDescriptor]:
        """Return all registered sinks sorted by sink_id."""
        with self._lock:
            return [self._sinks[key] for key in sorted(self._sinks)]

    def ingest_data(
        self,
        payload: Any = None,
        label: FlowLabel | None = None,
        *,
        payload_sha256: str | None = None,
        operation: str = "ingest",
        node_id: str | None = None,
        payload_ref: str = "",
        metadata: Mapping[str, Any] | None = None,
        keep_payload: bool = False,
    ) -> TaintEnvelope[Any]:
        """Record an ingested datum in the lineage DAG and return its TaintEnvelope."""
        if not isinstance(label, FlowLabel):
            raise ValueError("label must be a FlowLabel instance.")
        if payload_sha256 is not None:
            digest = payload_sha256.strip()
            if not digest:
                raise ValueError("payload_sha256 must be non-empty when provided.")
        elif payload is not None:
            digest = compute_payload_sha256(payload)
        else:
            raise ValueError("Either payload or payload_sha256 must be provided.")

        with self._lock:
            node = self.lineage.record_ingestion(
                label,
                payload_sha256=digest,
                operation=operation,
                node_id=node_id,
                metadata=metadata,
            )
            return TaintEnvelope(
                label=label,
                lineage_node_id=node.node_id,
                payload_sha256=digest,
                payload_ref=payload_ref,
                payload=payload if keep_payload else None,
            )

    def merge_data(
        self,
        parents: Sequence[TaintEnvelope[Any] | str],
        *,
        merged_payload: Any = None,
        payload_sha256: str | None = None,
        operation: str = "merge",
        node_id: str | None = None,
        payload_ref: str = "",
        source_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        keep_payload: bool = False,
    ) -> TaintEnvelope[Any]:
        """Join parent envelopes/nodes monotonically and record a TRANSFORM node."""
        if not parents:
            raise ValueError("merge_data requires at least one parent envelope or node_id.")

        with self._lock:
            parent_ids: list[str] = []
            parent_labels: list[FlowLabel] = []
            parent_digests: list[str] = []
            for item in parents:
                if isinstance(item, TaintEnvelope):
                    if self.lineage.get_node(item.lineage_node_id) is None:
                        raise KeyError(
                            f"Parent lineage node {item.lineage_node_id!r} does not exist."
                        )
                    parent_ids.append(item.lineage_node_id)
                    parent_labels.append(item.label)
                    parent_digests.append(item.payload_sha256)
                elif isinstance(item, str):
                    node = self.lineage.get_node(item.strip())
                    if node is None:
                        raise KeyError(f"Parent lineage node {item!r} does not exist.")
                    parent_ids.append(node.node_id)
                    parent_labels.append(node.label)
                    parent_digests.append(node.payload_sha256)
                else:
                    raise TypeError(
                        f"Expected TaintEnvelope or node_id str, got {type(item).__name__}."
                    )

            merged_label = FlowLabel.join_all(parent_labels, source_id=source_id or operation)
            if payload_sha256 is not None:
                digest = payload_sha256.strip()
                if not digest:
                    raise ValueError("payload_sha256 must be non-empty when provided.")
            elif merged_payload is not None:
                digest = compute_payload_sha256(merged_payload)
            else:
                digest = compute_payload_sha256(":".join(parent_digests))

            node = self.lineage.record_transform(
                parent_ids,
                merged_label,
                payload_sha256=digest,
                operation=operation,
                node_id=node_id,
                metadata=metadata,
            )
            return TaintEnvelope(
                label=merged_label,
                lineage_node_id=node.node_id,
                payload_sha256=digest,
                payload_ref=payload_ref,
                payload=merged_payload if keep_payload else None,
            )

    def _deny_and_record(
        self,
        *,
        sink_id: str,
        node_id: str,
        payload_sha256: str,
        label: FlowLabel | None,
        reason: str,
        violations: tuple[str, ...],
        raise_on_deny: bool,
    ) -> FlowDecision:
        audit_label = label or FlowLabel(
            confidentiality=Confidentiality.SECRET,
            integrity=Integrity.UNTRUSTED_EXTERNAL,
            source_id="ifc_runtime_guard",
        )
        entry = self.lineage.record_decision(
            node_id,
            sink_id=sink_id,
            action="DENY",
            payload_sha256=payload_sha256,
            label=audit_label,
            reason=reason,
        )
        decision = FlowDecision(
            allowed=False,
            action="DENY",
            reason=reason,
            sink_id=sink_id,
            lineage_node_id=node_id,
            payload_sha256=payload_sha256,
            effective_label=label,
            violations=violations,
            ledger_entry=entry,
        )
        if raise_on_deny:
            raise IFCBlockedError(reason)
        return decision

    def evaluate_sink(
        self,
        envelope_or_label: TaintEnvelope[Any] | FlowLabel | str,
        sink: SinkDescriptor | str,
        *,
        payload_sha256: str = "",
        lineage_node_id: str | None = None,
        declassification_token: OwnerDeclassificationToken | str | None = None,
        raise_on_deny: bool = False,
    ) -> FlowDecision:
        """Evaluate a flow against a named or supplied sink fail-closed."""
        with self._lock:
            resolved_sink: SinkDescriptor | None
            if isinstance(sink, SinkDescriptor):
                resolved_sink = sink
            elif isinstance(sink, str) and sink.strip():
                resolved_sink = self._sinks.get(sink.strip())
                if resolved_sink is None:
                    fallback_node_id = (
                        envelope_or_label.lineage_node_id
                        if isinstance(envelope_or_label, TaintEnvelope)
                        else (
                            envelope_or_label.strip()
                            if isinstance(envelope_or_label, str) and envelope_or_label.strip()
                            else (lineage_node_id or "unknown")
                        )
                    )
                    fallback_label = (
                        envelope_or_label.label
                        if isinstance(envelope_or_label, TaintEnvelope)
                        else (
                            envelope_or_label
                            if isinstance(envelope_or_label, FlowLabel)
                            else None
                        )
                    )
                    fallback_digest = payload_sha256 or (
                        envelope_or_label.payload_sha256
                        if isinstance(envelope_or_label, TaintEnvelope)
                        else ""
                    )
                    return self._deny_and_record(
                        sink_id=sink.strip(),
                        node_id=fallback_node_id,
                        payload_sha256=fallback_digest,
                        label=fallback_label,
                        reason=f"Unknown sink '{sink.strip()}'; flow rejected fail-closed.",
                        violations=("unknown_sink",),
                        raise_on_deny=raise_on_deny,
                    )
            else:
                return self._deny_and_record(
                    sink_id="unknown",
                    node_id=lineage_node_id or "unknown",
                    payload_sha256=payload_sha256,
                    label=None,
                    reason="Invalid sink identifier or descriptor; flow rejected fail-closed.",
                    violations=("invalid_sink",),
                    raise_on_deny=raise_on_deny,
                )

            resolved_source: TaintEnvelope[Any] | FlowLabel
            if isinstance(envelope_or_label, str):
                node_id_key = envelope_or_label.strip()
                node = self.lineage.get_node(node_id_key)
                if node is None:
                    return self._deny_and_record(
                        sink_id=resolved_sink.sink_id,
                        node_id=node_id_key or "unknown",
                        payload_sha256=payload_sha256,
                        label=None,
                        reason=(
                            f"Unknown lineage node '{node_id_key}'; flow rejected fail-closed."
                        ),
                        violations=("unknown_lineage_node",),
                        raise_on_deny=raise_on_deny,
                    )
                resolved_source = TaintEnvelope(
                    label=node.label,
                    lineage_node_id=node.node_id,
                    payload_sha256=payload_sha256 or node.payload_sha256,
                )
            elif isinstance(envelope_or_label, (TaintEnvelope, FlowLabel)):
                resolved_source = envelope_or_label
            else:
                return self._deny_and_record(
                    sink_id=resolved_sink.sink_id,
                    node_id=lineage_node_id or "unknown",
                    payload_sha256=payload_sha256,
                    label=None,
                    reason="Invalid envelope, label, or node_id; flow rejected fail-closed.",
                    violations=("invalid_label",),
                    raise_on_deny=raise_on_deny,
                )

            resolved_token: OwnerDeclassificationToken | None = None
            if isinstance(declassification_token, OwnerDeclassificationToken):
                resolved_token = declassification_token
            elif isinstance(declassification_token, str):
                token_key = declassification_token.strip()
                resolved_token = self._issued_tokens.get(token_key)
                if resolved_token is None:
                    eff_node_id = (
                        resolved_source.lineage_node_id
                        if isinstance(resolved_source, TaintEnvelope)
                        else (lineage_node_id or "unknown")
                    )
                    eff_label = (
                        resolved_source.label
                        if isinstance(resolved_source, TaintEnvelope)
                        else resolved_source
                    )
                    eff_digest = payload_sha256 or (
                        resolved_source.payload_sha256
                        if isinstance(resolved_source, TaintEnvelope)
                        else ""
                    )
                    return self._deny_and_record(
                        sink_id=resolved_sink.sink_id,
                        node_id=eff_node_id,
                        payload_sha256=eff_digest,
                        label=eff_label,
                        reason=(
                            f"Unknown declassification token '{token_key}'; "
                            "flow rejected fail-closed."
                        ),
                        violations=("unknown_declassification_token",),
                        raise_on_deny=raise_on_deny,
                    )
            elif declassification_token is not None:
                eff_node_id = (
                    resolved_source.lineage_node_id
                    if isinstance(resolved_source, TaintEnvelope)
                    else (lineage_node_id or "unknown")
                )
                eff_label = (
                    resolved_source.label
                    if isinstance(resolved_source, TaintEnvelope)
                    else resolved_source
                )
                eff_digest = payload_sha256 or (
                    resolved_source.payload_sha256
                    if isinstance(resolved_source, TaintEnvelope)
                    else ""
                )
                return self._deny_and_record(
                    sink_id=resolved_sink.sink_id,
                    node_id=eff_node_id,
                    payload_sha256=eff_digest,
                    label=eff_label,
                    reason="Invalid declassification token type; flow rejected fail-closed.",
                    violations=("invalid_declassification_token",),
                    raise_on_deny=raise_on_deny,
                )

            return self.policy.check_flow(
                resolved_source,
                resolved_sink,
                payload_sha256=payload_sha256,
                lineage_node_id=lineage_node_id,
                declassification_token=resolved_token,
                raise_on_deny=raise_on_deny,
            )

    def issue_declassification_token(
        self,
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
        token_id: str | None = None,
    ) -> OwnerDeclassificationToken:
        """Issue and register a single-use scoped OwnerDeclassificationToken."""
        cleaned_node = lineage_node_id.strip()
        cleaned_sink = sink_id.strip()
        cleaned_digest = payload_sha256.strip()
        if not cleaned_node:
            raise ValueError("lineage_node_id must be non-empty.")
        if not cleaned_sink:
            raise ValueError("sink_id must be non-empty.")
        if not cleaned_digest:
            raise ValueError("payload_sha256 must be non-empty.")

        now = self._clock() if self._clock is not None else None
        token = _issue_declassification_token(
            lineage_node_id=cleaned_node,
            sink_id=cleaned_sink,
            payload_sha256=cleaned_digest,
            reason=reason,
            approver_id=approver_id,
            ttl_seconds=ttl_seconds,
            target_confidentiality=target_confidentiality,
            target_integrity=target_integrity,
            target_compartments=target_compartments,
            now=now,
            token_id=token_id,
        )
        with self._lock:
            if token.token_id in self._issued_tokens:
                raise ValueError(
                    f"Declassification token {token.token_id!r} already exists."
                )
            self._issued_tokens[token.token_id] = token
        return token

    def trace_lineage(self, node_id: str) -> dict[str, Any]:
        """Return upstream ancestors and downstream descendants for forensic tracing."""
        key = node_id.strip()
        with self._lock:
            node = self.lineage.get_node(key)
            ancestors = self.lineage.trace_ancestors(key)
            descendants = self.lineage.trace_descendants(key)
            return {
                "node_id": key,
                "found": node is not None,
                "node": node.to_dict() if node is not None else None,
                "ancestors": [n.to_dict() for n in ancestors],
                "descendants": [n.to_dict() for n in descendants],
                "ancestor_count": len(ancestors),
                "descendant_count": len(descendants),
                "chain_valid": self.lineage.verify_chain(),
            }

    def status_snapshot(self) -> dict[str, Any]:
        """Return live IFC governance status including hash-chain verification."""
        with self._lock:
            entries = self.lineage.ledger
            nodes = self.lineage.nodes
            allowed_count = sum(1 for e in entries if e.action == "ALLOW")
            denied_count = sum(1 for e in entries if e.action == "DENY")
            declassified_count = sum(1 for e in entries if e.action == "DECLASSIFIED")
            sinks = self.list_sinks()
            return {
                "chain_valid": self.lineage.verify_chain(),
                "total_nodes": len(nodes),
                "total_decisions": len(entries),
                "allowed_count": allowed_count,
                "denied_count": denied_count,
                "declassified_count": declassified_count,
                "issued_tokens_count": len(self._issued_tokens),
                "registered_sink_ids": [s.sink_id for s in sinks],
                "registered_sinks": [_sink_to_dict(s) for s in sinks],
            }


_guard_lock = threading.RLock()
_default_guard: IFCRuntimeGuard | None = None


def get_ifc_runtime_guard() -> IFCRuntimeGuard:
    """Return the process-wide IFCRuntimeGuard singleton, creating it lazily."""
    global _default_guard
    with _guard_lock:
        if _default_guard is None:
            _default_guard = IFCRuntimeGuard()
        return _default_guard


def set_ifc_runtime_guard(guard: IFCRuntimeGuard) -> IFCRuntimeGuard:
    """Install a custom IFCRuntimeGuard instance (e.g., for testing or custom policy)."""
    if not isinstance(guard, IFCRuntimeGuard):
        raise TypeError(f"Expected IFCRuntimeGuard, got {type(guard).__name__}.")
    global _default_guard
    with _guard_lock:
        _default_guard = guard
        return _default_guard


def reset_ifc_runtime_guard() -> None:
    """Clear the process-wide IFCRuntimeGuard singleton."""
    global _default_guard
    with _guard_lock:
        _default_guard = None


__all__ = [
    "CANONICAL_SINK_IDS",
    "IFCRuntimeGuard",
    "build_default_sinks",
    "get_ifc_runtime_guard",
    "reset_ifc_runtime_guard",
    "set_ifc_runtime_guard",
]
