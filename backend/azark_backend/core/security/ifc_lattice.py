"""Information-Flow Control (IFC) security lattice and capability engine (v2.0).

FIDES + CaMeL-inspired deterministic IFC engine for AZARK OS. Provides:

  * Confidentiality lattice: D0_PUBLIC < D1_INTERNAL < D2_CONFIDENTIAL < D3_RESTRICTED
  * Integrity lattice: TRUSTED_OWNER > VERIFIED_SYSTEM > EXTERNAL_UNTRUSTED > QUARANTINED_TAINTED
  * IFCLabel with monotonic join (⊔): (max confidentiality, min integrity) plus a bounded,
    deduplicated, sorted provenance tuple (source IDs + origin types).
  * TaggedValue (CaMeL-style capability container): wraps tool outputs/prompts with an
    IFCLabel and explicit allowed_sinks so untrusted data can be parsed by a quarantined
    consumer without ever steering privileged control flow.
  * Progent-style argument policy evaluator: validates structured tool arguments against
    explicit least-privilege constraints (allowed paths, allowed domains, forbidden command
    flags, max length, required fields) deterministically before dispatch.
  * Flow decision engine (evaluate_flow): no-write-down confidentiality rule, control-flow
    taint integrity rule, and PRUDENTIA low-friction untainted fast path. Never relaxes
    Tier 2/3/4 fail-closed invariants.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class ConfidentialityLevel(str, Enum):
    D0_PUBLIC = "D0_PUBLIC"
    D1_INTERNAL = "D1_INTERNAL"
    D2_CONFIDENTIAL = "D2_CONFIDENTIAL"
    D3_RESTRICTED = "D3_RESTRICTED"


class IntegrityLevel(str, Enum):
    TRUSTED_OWNER = "TRUSTED_OWNER"
    VERIFIED_SYSTEM = "VERIFIED_SYSTEM"
    EXTERNAL_UNTRUSTED = "EXTERNAL_UNTRUSTED"
    QUARANTINED_TAINTED = "QUARANTINED_TAINTED"


class OriginType(str, Enum):
    USER = "user"
    SYSTEM = "system"
    WEB = "web"
    FILE = "file"
    TOOL = "tool"
    API = "api"


_CONFIDENTIALITY_RANK = {
    ConfidentialityLevel.D0_PUBLIC: 0,
    ConfidentialityLevel.D1_INTERNAL: 1,
    ConfidentialityLevel.D2_CONFIDENTIAL: 2,
    ConfidentialityLevel.D3_RESTRICTED: 3,
}

_INTEGRITY_RANK = {
    IntegrityLevel.TRUSTED_OWNER: 3,
    IntegrityLevel.VERIFIED_SYSTEM: 2,
    IntegrityLevel.EXTERNAL_UNTRUSTED: 1,
    IntegrityLevel.QUARANTINED_TAINTED: 0,
}

# Sink tags treated as local-only (whitelisted for the untainted fast path).
LOCAL_SINK_TAGS = frozenset({"localhost", "127.0.0.1", "local", "filesystem_local", "local_fs"})


@dataclass(frozen=True)
class IFCLabel:
    """An IFC security label: confidentiality level, integrity level, provenance."""

    confidentiality: ConfidentialityLevel = ConfidentialityLevel.D0_PUBLIC
    integrity: IntegrityLevel = IntegrityLevel.TRUSTED_OWNER
    provenance: tuple[str, ...] = field(default_factory=tuple)

    def confidentiality_rank(self) -> int:
        return _CONFIDENTIALITY_RANK[self.confidentiality]

    def integrity_rank(self) -> int:
        return _INTEGRITY_RANK[self.integrity]

    def joins_with(self, other: "IFCLabel") -> "IFCLabel":
        """Monotonic join (⊔): max confidentiality, min integrity, unioned provenance."""
        if self.confidentiality_rank() >= other.confidentiality_rank():
            conf = self.confidentiality
        else:
            conf = other.confidentiality
        if self.integrity_rank() <= other.integrity_rank():
            integ = self.integrity
        else:
            integ = other.integrity
        provenance = tuple(sorted(set(self.provenance) | set(other.provenance)))
        return IFCLabel(confidentiality=conf, integrity=integ, provenance=provenance)

    def dominates(self, other: "IFCLabel") -> bool:
        """True if this label is at least as restrictive (higher/equal conf, lower/equal integ)."""
        return (
            self.confidentiality_rank() >= other.confidentiality_rank()
            and self.integrity_rank() <= other.integrity_rank()
        )


def join(*labels: IFCLabel) -> IFCLabel:
    """Monotonic join over zero or more IFCLabels."""
    result = IFCLabel()
    for label in labels:
        result = result.joins_with(label)
    return result


@dataclass
class TaggedValue:
    """CaMeL-style capability container pairing a value with an IFCLabel.

    allowed_sinks is an explicit capability: the tagged value may only be extracted
    for sinks listed here (or any sink when empty). A quarantined parser can read the
    value without the tainted label ever steering privileged control flow.
    """

    value: Any
    label: IFCLabel
    allowed_sinks: frozenset[str] = field(default_factory=frozenset)

    def may_flow_to(self, sink_tag: str) -> bool:
        return not self.allowed_sinks or sink_tag in self.allowed_sinks


@dataclass(frozen=True)
class ArgumentConstraint:
    """Least-privilege constraints for structured tool arguments (Progent-style)."""

    allowed_paths: tuple[str, ...] = field(default_factory=tuple)
    allowed_domains: tuple[str, ...] = field(default_factory=tuple)
    forbidden_flags: tuple[str, ...] = field(default_factory=tuple)
    max_length: Optional[int] = None
    required_fields: tuple[str, ...] = field(default_factory=tuple)
    allow_absolute_paths: bool = False


@dataclass(frozen=True)
class ArgumentDecision:
    allowed: bool
    reason: str
    violations: tuple[str, ...] = field(default_factory=tuple)


class ArgumentPolicyEvaluator:
    """Deterministic argument constraint evaluator (Progent-style)."""

    _URL_RE = re.compile(r"https?://([^/:]+)")

    def evaluate(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        constraint: ArgumentConstraint,
    ) -> ArgumentDecision:
        violations: list[str] = []
        args = dict(arguments or {})

        for field_name in constraint.required_fields:
            if field_name not in args or args[field_name] in (None, ""):
                violations.append(f"missing required field: {field_name}")

        if constraint.max_length is not None:
            for key, value in args.items():
                if isinstance(value, str) and len(value) > constraint.max_length:
                    violations.append(f"field '{key}' exceeds max length {constraint.max_length}")

        flat = " ".join(str(v) for v in args.values())
        for flag in constraint.forbidden_flags:
            if flag in flat:
                violations.append(f"forbidden flag present: {flag}")

        if constraint.allowed_paths:
            for key, value in args.items():
                if isinstance(value, str) and self._looks_like_path(value) and not self._path_allowed(
                    value, constraint.allowed_paths, constraint.allow_absolute_paths
                ):
                    violations.append(f"path not allowed for field '{key}': {value}")

        if constraint.allowed_domains:
            for key, value in args.items():
                if isinstance(value, str):
                    for domain in self._extract_domains(value):
                        if domain not in constraint.allowed_domains:
                            violations.append(f"domain not allowed for field '{key}': {domain}")

        allowed = len(violations) == 0
        return ArgumentDecision(
            allowed=allowed,
            reason="ok" if allowed else "; ".join(violations),
            violations=tuple(violations),
        )

    @staticmethod
    def _path_allowed(value: str, allowed_paths: tuple[str, ...], allow_absolute_paths: bool) -> bool:
        for allowed in allowed_paths:
            if value.startswith(allowed):
                return True
        if allow_absolute_paths and (value.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", value)):
            return True
        return False

    @staticmethod
    def _looks_like_path(value: str) -> bool:
        return (
            value.startswith("/")
            or value.startswith("./")
            or value.startswith("../")
            or value.startswith("~")
            or bool(re.match(r"^[A-Za-z]:[\\/]", value))
        )

    @classmethod
    def _extract_domains(cls, value: str) -> frozenset[str]:
        return frozenset(cls._URL_RE.findall(value))


@dataclass(frozen=True)
class SinkPolicy:
    """Security policy associated with a data sink / tool target."""

    sink_tag: str
    max_confidentiality: ConfidentialityLevel = ConfidentialityLevel.D3_RESTRICTED
    min_integrity: IntegrityLevel = IntegrityLevel.QUARANTINED_TAINTED
    tier: int = 1
    is_privileged: bool = False

    def max_confidentiality_rank(self) -> int:
        return _CONFIDENTIALITY_RANK[self.max_confidentiality]

    def min_integrity_rank(self) -> int:
        return _INTEGRITY_RANK[self.min_integrity]

    @property
    def is_privileged_side_effect(self) -> bool:
        return self.is_privileged or self.tier >= 2


@dataclass(frozen=True)
class FlowDecision:
    decision: str  # "ALLOW" | "DENY" | "STEP_UP_REQUIRED"
    reason: str
    source_label: IFCLabel
    sink_tag: str
    taint_provenance: tuple[str, ...] = field(default_factory=tuple)
    requires_step_up: bool = False


class FlowEngine:
    """Deterministic IFC flow decision engine.

    Enforces fail-closed confidentiality (no-write-down) and integrity (control-flow
    taint) rules, then offers a PRUDENTIA low-friction untainted fast path for
    read-only / local-only flows that satisfy sink bounds. Tier 2/3/4 fail-closed
    invariants are never relaxed.
    """

    def evaluate_flow(
        self,
        source_label: IFCLabel,
        sink_policy: SinkPolicy,
        tagged_value: Optional[TaggedValue] = None,
    ) -> FlowDecision:
        provenance = tuple(source_label.provenance)
        privileged = sink_policy.is_privileged_side_effect

        # --- Confidentiality rule: no-write-down (absolute, fail-closed) ---
        if source_label.confidentiality_rank() > sink_policy.max_confidentiality_rank():
            return FlowDecision(
                decision="DENY",
                reason=(
                    "confidentiality no-write-down: "
                    f"{source_label.confidentiality.value} exceeds sink max "
                    f"{sink_policy.max_confidentiality.value}"
                ),
                source_label=source_label,
                sink_tag=sink_policy.sink_tag,
                taint_provenance=provenance,
            )

        # --- Integrity rule: control-flow taint protection (absolute) ---
        integrity_rank = source_label.integrity_rank()
        quarantined = integrity_rank <= _INTEGRITY_RANK[IntegrityLevel.QUARANTINED_TAINTED]
        untrusted = integrity_rank <= _INTEGRITY_RANK[IntegrityLevel.EXTERNAL_UNTRUSTED]

        if quarantined and privileged:
            return FlowDecision(
                decision="DENY",
                reason="quarantined tainted data cannot trigger privileged side-effect",
                source_label=source_label,
                sink_tag=sink_policy.sink_tag,
                taint_provenance=provenance,
            )

        if untrusted and privileged:
            return FlowDecision(
                decision="STEP_UP_REQUIRED",
                reason=(
                    "external untrusted data "
                    f"({', '.join(provenance) if provenance else 'unknown source'}) "
                    "attempts privileged side-effect; human step-up required"
                ),
                source_label=source_label,
                sink_tag=sink_policy.sink_tag,
                taint_provenance=provenance,
                requires_step_up=True,
            )

        # --- PRUDENTIA low-friction untainted fast path ---
        # Strictly read-only (Tier 1) flows within sink bounds clear cleanly.
        if sink_policy.tier <= 1 and not privileged:
            return FlowDecision(
                decision="ALLOW",
                reason="read-only tier-1 flow within sink bounds",
                source_label=source_label,
                sink_tag=sink_policy.sink_tag,
                taint_provenance=provenance,
            )

        # Untainted TRUSTED_OWNER / VERIFIED_SYSTEM local-only flows clear cleanly.
        if source_label.integrity in (
            IntegrityLevel.TRUSTED_OWNER,
            IntegrityLevel.VERIFIED_SYSTEM,
        ):
            sink_local = sink_policy.sink_tag in LOCAL_SINK_TAGS
            if tagged_value is None or tagged_value.may_flow_to(sink_policy.sink_tag):
                if sink_local or not privileged:
                    return FlowDecision(
                        decision="ALLOW",
                        reason="untainted local flow within sink bounds",
                        source_label=source_label,
                        sink_tag=sink_policy.sink_tag,
                        taint_provenance=provenance,
                    )

        # Non-privileged flows within bounds are allowed.
        if not privileged:
            return FlowDecision(
                decision="ALLOW",
                reason="flow within sink bounds",
                source_label=source_label,
                sink_tag=sink_policy.sink_tag,
                taint_provenance=provenance,
            )

        # Privileged side-effect that passed taint checks still requires explicit auth.
        return FlowDecision(
            decision="STEP_UP_REQUIRED",
            reason="privileged side-effect requires explicit authorization",
            source_label=source_label,
            sink_tag=sink_policy.sink_tag,
            taint_provenance=provenance,
            requires_step_up=True,
        )
