"""Security lattice labels and immutable taint envelopes for IFC."""

from __future__ import annotations

import enum
import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

T = TypeVar("T")


class Confidentiality(enum.IntEnum):
    """Confidentiality lattice: PUBLIC < INTERNAL < PRIVATE < SECRET."""

    PUBLIC = 0
    INTERNAL = 1
    PRIVATE = 2
    SECRET = 3


class Integrity(enum.IntEnum):
    """Integrity/trust lattice: UNTRUSTED_EXTERNAL < DERIVED_LLM < VERIFIED_LOCAL < OWNER_SIGNED."""

    UNTRUSTED_EXTERNAL = 0
    DERIVED_LLM = 1
    VERIFIED_LOCAL = 2
    OWNER_SIGNED = 3


def compute_payload_sha256(payload: Any) -> str:
    """Compute a deterministic SHA-256 hex digest for bytes, text, or structured data."""
    if isinstance(payload, (bytes, bytearray, memoryview)):
        raw = bytes(payload)
    elif isinstance(payload, str):
        raw = payload.encode("utf-8")
    else:
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        raw = canonical.encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _normalize_compartments(value: Any) -> frozenset[str]:
    if isinstance(value, (str, bytes)):
        raise ValueError("compartments must be a collection of strings, not a bare string.")
    if not isinstance(value, (frozenset, set, list, tuple)):
        raise ValueError("compartments must be a frozenset/set/list/tuple of non-empty strings.")
    cleaned: set[str] = set()
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("compartment entries must be non-empty strings.")
        cleaned.add(item.strip())
    return frozenset(cleaned)


@dataclass(frozen=True)
class FlowLabel:
    """Immutable IFC security label with formal monotonic join semantics."""

    confidentiality: Confidentiality
    integrity: Integrity
    compartments: frozenset[str] = field(default_factory=frozenset)
    source_id: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.confidentiality, Confidentiality):
            raise ValueError(
                f"confidentiality must be a Confidentiality enum member, got {self.confidentiality!r}."
            )
        if not isinstance(self.integrity, Integrity):
            raise ValueError(
                f"integrity must be an Integrity enum member, got {self.integrity!r}."
            )
        normalized = _normalize_compartments(self.compartments)
        object.__setattr__(self, "compartments", normalized)
        if not isinstance(self.source_id, str):
            raise ValueError("source_id must be a string.")

    def merge(self, other: FlowLabel, *, source_id: str | None = None) -> FlowLabel:
        """Formal lattice join: max confidentiality, min integrity, union compartments."""
        if not isinstance(other, FlowLabel):
            raise TypeError(f"Expected FlowLabel, got {type(other).__name__}.")
        if source_id is not None:
            merged_source = source_id
        elif self.source_id and other.source_id:
            merged_source = f"merge({self.source_id},{other.source_id})"
        else:
            merged_source = self.source_id or other.source_id
        return FlowLabel(
            confidentiality=max(self.confidentiality, other.confidentiality),
            integrity=min(self.integrity, other.integrity),
            compartments=self.compartments | other.compartments,
            source_id=merged_source,
        )

    @classmethod
    def join_all(cls, labels: Iterable[FlowLabel], *, source_id: str = "merge") -> FlowLabel:
        """Join one or more FlowLabels into a single high-watermark/tainted label."""
        items = list(labels)
        if not items:
            raise ValueError("Cannot join an empty sequence of FlowLabels.")
        acc = items[0]
        for nxt in items[1:]:
            acc = acc.merge(nxt, source_id=source_id)
        return acc if len(items) > 1 else FlowLabel(
            confidentiality=acc.confidentiality,
            integrity=acc.integrity,
            compartments=acc.compartments,
            source_id=acc.source_id or source_id,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "confidentiality": self.confidentiality.name,
            "integrity": self.integrity.name,
            "compartments": sorted(self.compartments),
            "source_id": self.source_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FlowLabel:
        conf_raw = data["confidentiality"]
        integ_raw = data["integrity"]
        conf = conf_raw if isinstance(conf_raw, Confidentiality) else Confidentiality[str(conf_raw)]
        integ = integ_raw if isinstance(integ_raw, Integrity) else Integrity[str(integ_raw)]
        return cls(
            confidentiality=conf,
            integrity=integ,
            compartments=frozenset(data.get("compartments", ())),
            source_id=str(data.get("source_id", "")),
        )


@dataclass(frozen=True)
class TaintEnvelope(Generic[T]):
    """Immutable wrapper pairing a payload reference/digest with its FlowLabel and lineage node."""

    label: FlowLabel
    lineage_node_id: str
    payload_sha256: str
    payload_ref: str = ""
    payload: T | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.label, FlowLabel):
            raise ValueError("label must be a FlowLabel instance.")
        if not isinstance(self.lineage_node_id, str) or not self.lineage_node_id.strip():
            raise ValueError("lineage_node_id must be a non-empty string.")
        if not isinstance(self.payload_sha256, str) or not self.payload_sha256.strip():
            raise ValueError("payload_sha256 must be a non-empty SHA-256 hex digest.")

    @classmethod
    def wrap(
        cls,
        payload: T,
        label: FlowLabel,
        *,
        lineage_node_id: str,
        payload_ref: str = "",
        keep_payload: bool = True,
    ) -> TaintEnvelope[T]:
        """Wrap a payload with its deterministic SHA-256 digest, label, and lineage node ID."""
        digest = compute_payload_sha256(payload)
        return cls(
            label=label,
            lineage_node_id=lineage_node_id,
            payload_sha256=digest,
            payload_ref=payload_ref,
            payload=payload if keep_payload else None,
        )

    def merge(
        self,
        other: TaintEnvelope[Any],
        *,
        lineage_node_id: str,
        merged_payload: Any = None,
        payload_sha256: str | None = None,
        payload_ref: str = "",
        source_id: str | None = None,
    ) -> TaintEnvelope[Any]:
        """Merge two taint envelopes using formal lattice join semantics."""
        if not isinstance(other, TaintEnvelope):
            raise TypeError(f"Expected TaintEnvelope, got {type(other).__name__}.")
        merged_label = self.label.merge(other.label, source_id=source_id)
        if payload_sha256 is not None:
            digest = payload_sha256
        elif merged_payload is not None:
            digest = compute_payload_sha256(merged_payload)
        else:
            digest = compute_payload_sha256(f"{self.payload_sha256}:{other.payload_sha256}")
        return TaintEnvelope(
            label=merged_label,
            lineage_node_id=lineage_node_id,
            payload_sha256=digest,
            payload_ref=payload_ref,
            payload=merged_payload,
        )


__all__ = [
    "Confidentiality",
    "FlowLabel",
    "Integrity",
    "TaintEnvelope",
    "compute_payload_sha256",
]
