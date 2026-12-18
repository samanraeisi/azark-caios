"""Two-tier privacy gate for AZARK OS v1.2 data egress.

Enforces three hard invariants, fail-closed:

1. D3_RESTRICTED data never leaves loopback, even with explicit_opt_in=True or a
   provider claiming ZDR/no-training.
2. Zero silent cloud fallback: when the local runtime is unavailable, a request
   intended for local is never silently rerouted to a remote provider.
3. D2_CONFIDENTIAL may only use an approved remote provider with explicit_opt_in
   AND reversible in-memory pseudonymization (Tier-2 NER hook optional; defaults
   to the deterministic Tier-1 scanner).

Structured redacted audit records record data_class, egress_mode,
target_provider, decision, and reason -- never raw secrets/PII.
"""

from __future__ import annotations

import enum
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from core.security.data_classification import (
    ClassificationResult,
    DataClass,
    NerHook,
    Tier1Scanner,
    create_optional_ner_hook,
)
from core.security.provider_trust import ProviderTrustRegistry, build_registry_from_env

logger = logging.getLogger("AZARK.Security.PrivacyGate")

__all__ = [
    "EgressMode",
    "PrivacyEgressBlockedError",
    "LocalRuntimeUnavailableError",
    "PrivacyDecision",
    "Pseudonymizer",
    "pseudonymize_payload",
    "restore_payload",
    "PrivacyGate",
]


class PrivacyEgressBlockedError(PermissionError):
    """Raised fail-closed when an egress invariant would be violated."""


class LocalRuntimeUnavailableError(PrivacyEgressBlockedError):
    """Raised when local runtime is down and a silent cloud fallback is attempted."""


class EgressMode(str, enum.Enum):
    LOCAL_ONLY = "LOCAL_ONLY"
    LOCAL_PREFERRED = "LOCAL_PREFERRED"
    APPROVED_REMOTE = "APPROVED_REMOTE"
    EXPLICIT_OPT_IN = "EXPLICIT_OPT_IN"


@dataclass
class PrivacyDecision:
    allowed: bool
    data_class: DataClass
    egress_mode: EgressMode
    target_provider: str
    reason: str
    pseudonymized_payload: Optional[str] = None
    token_map: Optional[Dict[str, str]] = None
    requires_restoration: bool = False
    audit: Dict[str, Any] = field(default_factory=dict)


_PLACEHOLDER_RE_TEMPLATE = "__AZARK_TOK_{:04d}__"


def _merge_overlapping(
    text: str, spans: List[Tuple[int, int]]
) -> List[Tuple[int, int]]:
    if not spans:
        return []
    ordered = sorted(spans)
    merged: List[List[int]] = [list(ordered[0])]
    for start, end in ordered[1:]:
        if start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(s, e) for s, e in merged]


def _pseudonymize_parts(
    parts: List[str],
    scanner: Tier1Scanner,
    ner_hook: Optional[NerHook],
) -> Tuple[List[str], Dict[str, str]]:
    """Pseudonymize multiple parts sharing one local token map (placeholders unique)."""
    token_map: Dict[str, str] = {}
    original_to_placeholder: Dict[str, str] = {}
    counter = 0

    def _placeholder_for(original: str, joined_all: str) -> str:
        nonlocal counter
        existing = original_to_placeholder.get(original)
        if existing is not None:
            return existing
        while True:
            counter += 1
            candidate = _PLACEHOLDER_RE_TEMPLATE.format(counter)
            if candidate not in joined_all and all(
                candidate not in value for value in original_to_placeholder.values()
            ):
                original_to_placeholder[original] = candidate
                token_map[candidate] = original
                return candidate

    redacted_parts: List[str] = []
    for part in parts:
        result = scanner.scan(part)
        spans = [
            (det.start, det.end)
            for det in result.detections
            if det.data_class == DataClass.D2_CONFIDENTIAL and det.pseudonymizable
        ]
        if ner_hook is not None:
            try:
                spans.extend((s, e) for s, e, _label in ner_hook.detect(part))
            except Exception:
                logger.debug("Tier-2 NER hook failed; falling back to Tier-1 spans.")
        spans = _merge_overlapping(part, spans)
        pieces: List[str] = []
        cursor = 0
        for start, end in spans:
            original = part[start:end]
            placeholder = _placeholder_for(original, part)
            pieces.append(part[cursor:start])
            pieces.append(placeholder)
            cursor = end
        pieces.append(part[cursor:])
        redacted_parts.append("".join(pieces))
    return redacted_parts, token_map


def pseudonymize_payload(
    text: str,
    scanner: Optional[Tier1Scanner] = None,
    ner_hook: Optional[NerHook] = None,
) -> Tuple[str, Dict[str, str]]:
    """Replace D2-sensitive spans with local-memory placeholders.

    Returns ``(redacted_text, token_map)`` where ``token_map`` maps each
    placeholder back to its original value. The map stays in local memory only.
    """
    scanner = scanner or Tier1Scanner()
    redacted, token_map = _pseudonymize_parts([text], scanner, ner_hook)
    return redacted[0], token_map


def restore_payload(text: str, token_map: Optional[Mapping[str, str]]) -> str:
    """Restore original values from a pseudonymization token map (local only)."""
    if not token_map:
        return text
    placeholders = sorted(token_map.keys(), key=len, reverse=True)
    pattern = re.compile("|".join(re.escape(p) for p in placeholders))
    return pattern.sub(lambda m: token_map[m.group(0)], text)


class PrivacyGate:
    """Two-tier egress gate with in-memory reversible pseudonymization."""

    def __init__(
        self,
        registry: Optional[ProviderTrustRegistry] = None,
        scanner: Optional[Tier1Scanner] = None,
        ner_hook: Optional[NerHook] = None,
        audit_sink: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> None:
        self.registry = registry or build_registry_from_env()
        self.scanner = scanner or Tier1Scanner()
        self.ner_hook = ner_hook if ner_hook is not None else create_optional_ner_hook()
        self.audit_sink = audit_sink
        self.audit_log: List[Dict[str, Any]] = []

    # -- internal helpers ---------------------------------------------------

    def _emit_audit(
        self,
        data_class: DataClass,
        egress_mode: EgressMode,
        target_provider: str,
        decision: str,
        reason: str,
        extra: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        record: Dict[str, Any] = {
            "ts": time.time(),
            "data_class": data_class.value,
            "egress_mode": egress_mode.value,
            "target_provider": target_provider,
            "decision": decision,
            "reason": reason,
        }
        if extra:
            record.update(dict(extra))
        self.audit_log.append(record)
        if len(self.audit_log) > 10000:
            del self.audit_log[:-10000]
        if self.audit_sink is not None:
            try:
                self.audit_sink(dict(record))
            except Exception:
                logger.debug("Privacy audit sink failed.")
        return record

    def _scan_payload(self, payload: Any) -> ClassificationResult:
        if isinstance(payload, str):
            return self.scanner.scan(payload)
        return self.scanner.scan_obj(payload)

    # -- public API ---------------------------------------------------------

    def evaluate(
        self,
        payload: Any,
        target_provider: str,
        mode: EgressMode,
        explicit_opt_in: bool = False,
        *,
        local_available: bool = True,
        request_id: str = "",
    ) -> PrivacyDecision:
        """Evaluate whether ``payload`` may egress to ``target_provider``.

        Hard-invariant violations raise ``PrivacyEgressBlockedError`` (or
        ``LocalRuntimeUnavailableError`` for silent-fallback attempts) rather
        than returning a disallowed decision, preserving fail-closed semantics.
        """
        if not isinstance(mode, EgressMode):
            try:
                mode = EgressMode(str(mode).upper())
            except ValueError:
                raise PrivacyEgressBlockedError(f"Invalid egress mode: {mode!r}")

        result = self._scan_payload(payload)
        data_class = result.data_class
        loopback = self.registry.is_loopback(target_provider)
        record_id = request_id or f"pg_{int(time.time() * 1000)}"

        # Zero silent cloud fallback: local-intended requests must never be
        # rerouted to a remote provider when the local runtime is unavailable.
        if (not local_available) and (not loopback) and mode in (
            EgressMode.LOCAL_ONLY,
            EgressMode.LOCAL_PREFERRED,
        ):
            reason = (
                "Local runtime unavailable; refusing silent cloud fallback. "
                "Select an approved remote provider explicitly with explicit_opt_in=True."
            )
            self._emit_audit(data_class, mode, target_provider, "BLOCK", reason, {"request_id": record_id})
            raise LocalRuntimeUnavailableError(reason)

        if data_class == DataClass.D3_RESTRICTED:
            if loopback:
                decision = PrivacyDecision(
                    allowed=True,
                    data_class=data_class,
                    egress_mode=mode,
                    target_provider=target_provider,
                    reason="D3_RESTRICTED permitted on loopback (never leaves the local runtime).",
                )
                self._emit_audit(
                    data_class, mode, target_provider, "ALLOW", decision.reason,
                    {"request_id": record_id, "loopback": True},
                )
                return decision
            # HARD INVARIANT 1: D3 never leaves loopback, even with explicit opt-in
            # or a ZDR/no-training claim from the provider.
            reason = (
                "HARD INVARIANT 1: D3_RESTRICTED must never egress to a non-loopback "
                "provider, regardless of explicit_opt_in or provider ZDR claims."
            )
            self._emit_audit(data_class, mode, target_provider, "BLOCK", reason, {"request_id": record_id})
            raise PrivacyEgressBlockedError(reason)

        if data_class == DataClass.D2_CONFIDENTIAL:
            if loopback:
                decision = PrivacyDecision(
                    allowed=True,
                    data_class=data_class,
                    egress_mode=mode,
                    target_provider=target_provider,
                    reason="D2_CONFIDENTIAL permitted on loopback.",
                )
                self._emit_audit(
                    data_class, mode, target_provider, "ALLOW", decision.reason,
                    {"request_id": record_id, "loopback": True},
                )
                return decision
            # Remote D2 requires an approved provider + explicit opt-in + pseudonymization.
            record = self.registry.get(target_provider)
            if record is None or not record.approved:
                reason = (
                    f"Remote provider '{target_provider}' is not approved/allowlisted; "
                    "D2 egress rejected fail-closed."
                )
                self._emit_audit(data_class, mode, target_provider, "BLOCK", reason, {"request_id": record_id})
                raise PrivacyEgressBlockedError(reason)
            if not record.allows_class(DataClass.D2_CONFIDENTIAL):
                reason = (
                    f"Provider '{target_provider}' does not allow D2_CONFIDENTIAL; "
                    "D2 egress rejected fail-closed."
                )
                self._emit_audit(data_class, mode, target_provider, "BLOCK", reason, {"request_id": record_id})
                raise PrivacyEgressBlockedError(reason)
            if not explicit_opt_in:
                reason = (
                    "D2_CONFIDENTIAL remote egress requires explicit_opt_in=True "
                    "AND reversible pseudonymization."
                )
                self._emit_audit(data_class, mode, target_provider, "BLOCK", reason, {"request_id": record_id})
                raise PrivacyEgressBlockedError(reason)
            redacted, token_map = pseudonymize_payload(payload, self.scanner, self.ner_hook)
            if redacted == payload and token_map:
                # Shouldn't happen (D2 implies spans), but fail closed if hygiene broken.
                reason = "Pseudonymization produced no placeholders; refusing D2 remote egress."
                self._emit_audit(data_class, mode, target_provider, "BLOCK", reason, {"request_id": record_id})
                raise PrivacyEgressBlockedError(reason)
            decision = PrivacyDecision(
                allowed=True,
                data_class=data_class,
                egress_mode=mode,
                target_provider=target_provider,
                reason=(
                    "D2_CONFIDENTIAL approved for remote with explicit opt-in and "
                    "reversible in-memory pseudonymization."
                ),
                pseudonymized_payload=redacted,
                token_map=token_map,
                requires_restoration=True,
            )
            self._emit_audit(
                data_class, mode, target_provider, "ALLOW", decision.reason,
                {"request_id": record_id, "pseudonymized": True, "tokens": len(token_map)},
            )
            return decision

        # D0 / D1 remote: require an approved registry record (no unapproved cloud).
        if not loopback:
            record = self.registry.get(target_provider)
            if record is None or not record.approved:
                reason = (
                    f"Remote provider '{target_provider}' is not approved/allowlisted; "
                    "egress rejected fail-closed."
                )
                self._emit_audit(data_class, mode, target_provider, "BLOCK", reason, {"request_id": record_id})
                raise PrivacyEgressBlockedError(reason)
            if not record.allows_class(data_class):
                reason = (
                    f"Provider '{target_provider}' does not allow data class "
                    f"{data_class.value}; egress rejected fail-closed."
                )
                self._emit_audit(data_class, mode, target_provider, "BLOCK", reason, {"request_id": record_id})
                raise PrivacyEgressBlockedError(reason)
            decision = PrivacyDecision(
                allowed=True,
                data_class=data_class,
                egress_mode=mode,
                target_provider=target_provider,
                reason=f"{data_class.value} approved for approved remote provider.",
            )
            self._emit_audit(
                data_class, mode, target_provider, "ALLOW", decision.reason,
                {"request_id": record_id},
            )
            return decision

        decision = PrivacyDecision(
            allowed=True,
            data_class=data_class,
            egress_mode=mode,
            target_provider=target_provider,
            reason=f"{data_class.value} permitted on loopback.",
        )
        self._emit_audit(
            data_class, mode, target_provider, "ALLOW", decision.reason,
            {"request_id": record_id, "loopback": True},
        )
        return decision

    def pseudonymize(
        self, payload: Any
    ) -> Tuple[str, Dict[str, str]]:
        """Public helper: pseudonymize D2 spans in a payload."""
        text = payload if isinstance(payload, str) else str(payload)
        return pseudonymize_payload(text, self.scanner, self.ner_hook)

    def pseudonymize_parts(
        self, parts: List[str]
    ) -> Tuple[List[str], Dict[str, str]]:
        """Pseudonymize multiple strings sharing one local token map."""
        return _pseudonymize_parts(list(parts), self.scanner, self.ner_hook)

    def restore(self, text: str, token_map: Optional[Mapping[str, str]]) -> str:
        return restore_payload(text, token_map)

    def get_audit_log(self) -> List[Dict[str, Any]]:
        return list(self.audit_log)