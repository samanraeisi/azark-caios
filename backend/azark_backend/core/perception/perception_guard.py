from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Mapping, Protocol


ObservationKind = Literal["window", "accessibility", "screen"]
AuditAction = Literal[
    "observe_window",
    "observe_accessibility",
    "observe_screen",
    "kill_switch_engaged",
    "kill_switch_released",
    "enable",
    "disable",
]
AuditDecision = Literal["ALLOW", "DENY"]
GENESIS_HASH = "0" * 64
_VALID_KINDS = frozenset({"window", "accessibility", "screen"})
_VALID_ACTIONS = frozenset(
    {
        "observe_window",
        "observe_accessibility",
        "observe_screen",
        "kill_switch_engaged",
        "kill_switch_released",
        "enable",
        "disable",
    }
)
_LOGGER = logging.getLogger("AZARK.PerceptionGuard")


class ObservationProvider(Protocol):
    def __call__(
        self,
        *,
        actor_id: str,
        purpose: str,
        extra: Mapping[str, Any],
    ) -> Any: ...


class ProviderResolver(Protocol):
    def __call__(self, kind: ObservationKind) -> ObservationProvider | None: ...


class IFCRuntimeGuardProtocol(Protocol):
    def ingest_data(
        self,
        payload: Any = None,
        label: Any = None,
        *,
        payload_sha256: str | None = None,
        operation: str = "ingest",
        node_id: str | None = None,
        payload_ref: str = "",
        metadata: Mapping[str, Any] | None = None,
        keep_payload: bool = False,
    ) -> Any: ...


class ObservationDeniedError(PermissionError):
    """Raised when policy denies a perception observation."""


class ObservationRateLimitError(RuntimeError):
    """Raised when the sliding-window observation limit is exhausted."""


class ProviderUnavailableError(RuntimeError):
    """Raised when an optional perception provider is unavailable."""


class PerceptionIntegrationError(RuntimeError):
    """Raised when required IFC lineage recording fails."""


@dataclass(frozen=True)
class PerceptionAuditEntry:
    seq: int
    timestamp_utc: datetime
    actor_id: str
    action: AuditAction
    decision: AuditDecision
    reason: str
    artifact_sha256: str | None
    prev_hash: str
    entry_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "timestamp_utc": self.timestamp_utc.isoformat(),
            "actor_id": self.actor_id,
            "action": self.action,
            "decision": self.decision,
            "reason": self.reason,
            "artifact_sha256": self.artifact_sha256,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
        }


class PerceptionAuditLedger:
    """Thread-safe append-only audit entries protected by a SHA-256 hash chain."""

    def __init__(self, persistence_path: str | Path | None = None) -> None:
        self._lock = threading.RLock()
        self._entries: list[PerceptionAuditEntry] = []
        self._path = Path(persistence_path) if persistence_path is not None else None
        if self._path is not None and self._path.exists():
            self._load_existing()

    def append(
        self,
        *,
        actor_id: str,
        action: AuditAction,
        decision: AuditDecision,
        reason: str,
        artifact_sha256: str | None = None,
    ) -> PerceptionAuditEntry:
        if action not in _VALID_ACTIONS:
            raise ValueError(f"Unsupported perception audit action: {action!r}")
        if decision not in ("ALLOW", "DENY"):
            raise ValueError(f"Unsupported perception audit decision: {decision!r}")
        if not isinstance(actor_id, str) or not isinstance(reason, str):
            raise TypeError("actor_id and reason must be strings")
        if artifact_sha256 is not None and (
            not isinstance(artifact_sha256, str)
            or len(artifact_sha256) != 64
            or any(char not in "0123456789abcdef" for char in artifact_sha256.lower())
        ):
            raise ValueError("artifact_sha256 must be a SHA-256 hex digest or None")

        with self._lock:
            if not self._verify_chain_locked():
                raise RuntimeError("Perception audit chain is invalid; refusing append")
            previous = self._entries[-1].entry_hash if self._entries else GENESIS_HASH
            timestamp = datetime.now(timezone.utc)
            seq = len(self._entries) + 1
            fields = {
                "seq": seq,
                "timestamp_utc": timestamp.isoformat(),
                "actor_id": actor_id,
                "action": action,
                "decision": decision,
                "reason": reason,
                "artifact_sha256": artifact_sha256,
                "prev_hash": previous,
            }
            entry = PerceptionAuditEntry(
                seq=seq,
                timestamp_utc=timestamp,
                actor_id=actor_id,
                action=action,
                decision=decision,
                reason=reason,
                artifact_sha256=artifact_sha256,
                prev_hash=previous,
                entry_hash=self._hash_fields(fields),
            )
            if self._path is not None:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with self._path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(entry.to_dict(), sort_keys=True, separators=(",", ":")))
                    stream.write("\n")
                    stream.flush()
            self._entries.append(entry)
            return entry

    def recent(self, limit: int = 50) -> list[PerceptionAuditEntry]:
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
            raise ValueError("limit must be a non-negative integer")
        with self._lock:
            return list(self._entries[-limit:]) if limit else []

    def verify_chain(self) -> bool:
        with self._lock:
            return self._verify_chain_locked()

    @property
    def entry_count(self) -> int:
        with self._lock:
            return len(self._entries)

    def _verify_chain_locked(self) -> bool:
        previous = GENESIS_HASH
        for expected_seq, entry in enumerate(self._entries, start=1):
            if entry.seq != expected_seq or entry.prev_hash != previous:
                return False
            timestamp = entry.timestamp_utc
            if (
                timestamp.tzinfo is None
                or timestamp.utcoffset() is None
                or timestamp.utcoffset().total_seconds() != 0
            ):
                return False
            fields = {
                "seq": entry.seq,
                "timestamp_utc": timestamp.isoformat(),
                "actor_id": entry.actor_id,
                "action": entry.action,
                "decision": entry.decision,
                "reason": entry.reason,
                "artifact_sha256": entry.artifact_sha256,
                "prev_hash": entry.prev_hash,
            }
            if self._hash_fields(fields) != entry.entry_hash:
                return False
            previous = entry.entry_hash
        return True

    def _load_existing(self) -> None:
        assert self._path is not None
        try:
            lines = self._path.read_text(encoding="utf-8").splitlines()
            for line in lines:
                raw = json.loads(line)
                timestamp = datetime.fromisoformat(raw["timestamp_utc"])
                self._entries.append(
                    PerceptionAuditEntry(
                        seq=raw["seq"],
                        timestamp_utc=timestamp,
                        actor_id=raw["actor_id"],
                        action=raw["action"],
                        decision=raw["decision"],
                        reason=raw["reason"],
                        artifact_sha256=raw["artifact_sha256"],
                        prev_hash=raw["prev_hash"],
                        entry_hash=raw["entry_hash"],
                    )
                )
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Perception audit ledger contains invalid JSONL data") from exc

    @staticmethod
    def _hash_fields(fields: Mapping[str, Any]) -> str:
        canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class PerceptionGuard:
    def __init__(
        self,
        *,
        enabled: bool | None = None,
        env: Mapping[str, str] | None = None,
        providers: Mapping[ObservationKind, ObservationProvider] | None = None,
        provider_resolver: ProviderResolver | None = None,
        ledger: PerceptionAuditLedger | None = None,
        max_observations_per_minute: int = 12,
        clock: Callable[[], float] = time.monotonic,
        ifc_guard: IFCRuntimeGuardProtocol | None = None,
    ) -> None:
        if (
            not isinstance(max_observations_per_minute, int)
            or isinstance(max_observations_per_minute, bool)
            or not 1 <= max_observations_per_minute <= 60
        ):
            raise ValueError("max_observations_per_minute must be between 1 and 60")
        configured_env = os.environ if env is None else env
        self._enabled = (
            enabled if enabled is not None else configured_env.get("AZARK_PERCEPTION_ENABLED") == "1"
        )
        self._kill_switch_engaged = False
        self._lock = threading.RLock()
        self._state_epoch = 0
        self._providers: dict[str, ObservationProvider] = dict(providers or {})
        if any(kind not in _VALID_KINDS for kind in self._providers):
            raise ValueError("providers contains an unsupported observation kind")
        self._provider_resolver = provider_resolver or self._resolve_optional_provider
        self.ledger = ledger or PerceptionAuditLedger()
        self.max_observations_per_minute = max_observations_per_minute
        self._clock = clock
        self._ifc_guard = ifc_guard
        self._observation_times: deque[float] = deque()
        self._total_observations = 0
        self._denied_count = 0

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def enable(self, actor_id: str, reason: str) -> None:
        self._set_enabled(True, actor_id, reason)

    def disable(self, actor_id: str, reason: str) -> None:
        self._set_enabled(False, actor_id, reason)

    def _set_enabled(self, enabled: bool, actor_id: str, reason: str) -> None:
        cleaned_reason = reason.strip() if isinstance(reason, str) else ""
        if not cleaned_reason:
            raise ValueError("An explicit audit reason is required")
        with self._lock:
            action: AuditAction = "enable" if enabled else "disable"
            self.ledger.append(
                actor_id=actor_id,
                action=action,
                decision="ALLOW",
                reason=cleaned_reason,
            )
            self._enabled = enabled
            self._state_epoch += 1

    def engage_kill_switch(self, actor_id: str, reason: str) -> None:
        cleaned_reason = reason.strip() if isinstance(reason, str) else ""
        if not cleaned_reason:
            raise ValueError("An explicit audit reason is required")
        with self._lock:
            self.ledger.append(
                actor_id=actor_id,
                action="kill_switch_engaged",
                decision="ALLOW",
                reason=cleaned_reason,
            )
            self._kill_switch_engaged = True
            self._state_epoch += 1

    def release_kill_switch(self, actor_id: str, reason: str) -> None:
        cleaned_reason = reason.strip() if isinstance(reason, str) else ""
        if not cleaned_reason:
            raise ValueError("An explicit audit reason is required to release the kill switch")
        with self._lock:
            self.ledger.append(
                actor_id=actor_id,
                action="kill_switch_released",
                decision="ALLOW",
                reason=cleaned_reason,
            )
            self._kill_switch_engaged = False
            self._state_epoch += 1

    def observe(
        self,
        *,
        kind: ObservationKind,
        actor_id: str,
        purpose: str,
        consent_granted: bool = False,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if kind not in _VALID_KINDS:
            raise ValueError("Unsupported perception observation kind")
        cleaned_purpose = purpose.strip() if isinstance(purpose, str) else ""
        with self._lock:
            if self._kill_switch_engaged:
                self._deny(kind, actor_id, "kill_switch_engaged", ObservationDeniedError)
            if not self._enabled:
                self._deny(kind, actor_id, "guard_disabled", ObservationDeniedError)
            if not cleaned_purpose:
                self._deny(kind, actor_id, "purpose_required", ObservationDeniedError)
            if kind == "screen" and consent_granted is not True:
                self._deny(kind, actor_id, "screen_consent_required", ObservationDeniedError)

            now = self._clock()
            while self._observation_times and self._observation_times[0] <= now - 60.0:
                self._observation_times.popleft()
            if len(self._observation_times) >= self.max_observations_per_minute:
                self._deny(kind, actor_id, "rate_limit_exceeded", ObservationRateLimitError)
            self._observation_times.append(now)
            state_epoch = self._state_epoch
            provider = self._get_provider(kind)
            if provider is None:
                self._deny(kind, actor_id, "provider_unavailable", ProviderUnavailableError)

        try:
            result = provider(
                actor_id=actor_id,
                purpose=cleaned_purpose,
                extra=extra or {},
            )
        except Exception as exc:
            with self._lock:
                self._denied_count += 1
                self.ledger.append(
                    actor_id=actor_id,
                    action=f"observe_{kind}",  # type: ignore[arg-type]
                    decision="DENY",
                    reason="provider_failed",
                )
            raise ProviderUnavailableError("Perception provider failed") from exc

        artifact_sha256 = _artifact_digest(result)
        lineage_node_id: str | None = None
        with self._lock:
            if state_epoch != self._state_epoch or self._kill_switch_engaged or not self._enabled:
                self._deny(kind, actor_id, "guard_state_changed_during_observation", ObservationDeniedError)
            if self._ifc_guard is not None:
                try:
                    lineage_node_id = self._record_ifc_lineage(
                        kind=kind,
                        actor_id=actor_id,
                        result=result,
                        artifact_sha256=artifact_sha256,
                    )
                except Exception as exc:
                    self._denied_count += 1
                    self.ledger.append(
                        actor_id=actor_id,
                        action=f"observe_{kind}",  # type: ignore[arg-type]
                        decision="DENY",
                        reason="ifc_lineage_recording_failed",
                        artifact_sha256=artifact_sha256,
                    )
                    raise PerceptionIntegrationError("IFC lineage recording failed") from exc
            self.ledger.append(
                actor_id=actor_id,
                action=f"observe_{kind}",  # type: ignore[arg-type]
                decision="ALLOW",
                reason=cleaned_purpose,
                artifact_sha256=artifact_sha256,
            )
            self._total_observations += 1
        return {
            "kind": kind,
            "result": result,
            "artifact_sha256": artifact_sha256,
            "lineage_node_id": lineage_node_id,
        }

    def _deny(
        self,
        kind: ObservationKind,
        actor_id: str,
        reason: str,
        error_type: type[Exception],
    ) -> None:
        self._denied_count += 1
        self.ledger.append(
            actor_id=actor_id,
            action=f"observe_{kind}",  # type: ignore[arg-type]
            decision="DENY",
            reason=reason,
        )
        raise error_type(reason)

    def _get_provider(self, kind: ObservationKind) -> ObservationProvider | None:
        provider = self._providers.get(kind)
        if provider is not None:
            return provider
        try:
            provider = self._provider_resolver(kind)
        except Exception as exc:
            _LOGGER.warning("Optional %s perception provider is unavailable: %s", kind, exc)
            provider = None
        if provider is not None:
            self._providers[kind] = provider
        return provider

    @staticmethod
    def _resolve_optional_provider(kind: ObservationKind) -> ObservationProvider | None:
        """Lazily build the default desktop adapter for ``kind`` (fail-closed).

        Construction of every adapter is side-effect free with respect to the
        live desktop: sensor/guard constructors only probe for tool
        availability, and pixels/text are read solely when the returned
        callable is actually invoked by :meth:`observe` after the guard's
        enabled/consent gates pass. ``None`` is returned when a platform
        backend is unavailable so the guard reports the provider as
        unconfigured instead of fabricating data.
        """
        if kind == "window":
            from core.perception.window_context import WindowContextSensor

            sensor = WindowContextSensor()

            def invoke_window(
                *, actor_id: str, purpose: str, extra: Mapping[str, Any]
            ) -> Any:
                return asdict(sensor.capture())

            return invoke_window

        if kind == "accessibility":
            from core.perception.accessibility_tree import AccessibilityExtractor

            extractor = AccessibilityExtractor()

            def invoke_accessibility(
                *, actor_id: str, purpose: str, extra: Mapping[str, Any]
            ) -> Any:
                return asdict(extractor.extract(str(extra.get("app_id", "unknown"))))

            return invoke_accessibility

        if kind == "screen":
            from core.perception.screen_capture import (
                CaptureRequest,
                RedactionRegion,
                ScreenCaptureGuard,
            )

            capture_guard = ScreenCaptureGuard()
            if not capture_guard.available:
                return None

            def invoke_screen(
                *, actor_id: str, purpose: str, extra: Mapping[str, Any]
            ) -> Any:
                regions: list[RedactionRegion] = []
                for entry in extra.get("redaction_regions") or []:
                    if isinstance(entry, RedactionRegion):
                        regions.append(entry)
                    elif isinstance(entry, Mapping):
                        regions.append(
                            RedactionRegion(
                                x=int(entry.get("x", 0)),
                                y=int(entry.get("y", 0)),
                                w=int(entry.get("w", 0)),
                                h=int(entry.get("h", 0)),
                                reason=str(entry.get("reason") or "perception_redaction"),
                            )
                        )
                    else:
                        raise ValueError("redaction_regions entries are malformed")
                compartments_raw = extra.get("compartments") or {"desktop_screen"}
                # PerceptionGuard.observe has already verified explicit screen
                # consent before invoking this provider, so the inner request
                # carries consent_granted=True truthfully.
                request = CaptureRequest(
                    consent_granted=True,
                    purpose=purpose,
                    actor_id=actor_id,
                    is_sensitive_context=extra.get("is_sensitive_context") is True,
                    redaction_regions=regions,
                    compartments=frozenset(str(item) for item in compartments_raw),
                )
                artifact = capture_guard.capture(request)
                return {
                    "artifact_id": artifact.artifact_id,
                    "sha256": artifact.sha256,
                    "byte_size": artifact.byte_size,
                    "width": artifact.width,
                    "height": artifact.height,
                    "mime_type": artifact.mime_type,
                    "redaction_applied": artifact.redaction_applied,
                    "redacted_regions": [
                        {
                            "x": region.x,
                            "y": region.y,
                            "w": region.w,
                            "h": region.h,
                            "reason": region.reason,
                        }
                        for region in artifact.redacted_regions
                    ],
                    "captured_at_utc": artifact.captured_at_utc.isoformat(),
                    "confidentiality": artifact.flow_label.confidentiality.name,
                    "source_integrity": artifact.flow_label.integrity.name,
                    "is_sensitive": artifact.is_sensitive,
                    "compartments": sorted(artifact.flow_label.compartments),
                }

            return invoke_screen

        return None

    def _record_ifc_lineage(
        self,
        *,
        kind: ObservationKind,
        actor_id: str,
        result: Any,
        artifact_sha256: str,
    ) -> str:
        from core.security.ifc import Confidentiality, FlowLabel, Integrity

        confidentiality_name = _result_confidentiality(result)
        confidentiality = (
            Confidentiality.SECRET
            if confidentiality_name == "SECRET"
            else Confidentiality.PRIVATE
        )
        label = FlowLabel(
            confidentiality=confidentiality,
            integrity=Integrity.UNTRUSTED_EXTERNAL,
            source_id=f"perception.{kind}",
        )
        envelope = self._ifc_guard.ingest_data(
            payload_sha256=artifact_sha256,
            label=label,
            operation=f"perception.observe.{kind}",
            metadata={"actor_id": actor_id, "kind": kind},
        )
        return envelope.lineage_node_id

    def status_snapshot(self) -> dict[str, Any]:
        with self._lock:
            configured = {
                kind: self._get_provider(kind) is not None
                for kind in ("window", "accessibility", "screen")
            }
            return {
                "enabled": self._enabled,
                "kill_switch_engaged": self._kill_switch_engaged,
                "max_observations_per_minute": self.max_observations_per_minute,
                "total_observations": self._total_observations,
                "denied_count": self._denied_count,
                "audit_entries": self.ledger.entry_count,
                "chain_valid": self.ledger.verify_chain(),
                "providers_configured": configured,
            }


def _result_confidentiality(result: Any) -> str:
    if isinstance(result, Mapping):
        if result.get("is_sensitive") is True:
            return "SECRET"
        value = result.get("confidentiality")
    else:
        if getattr(result, "is_sensitive", False) is True:
            return "SECRET"
        value = getattr(result, "confidentiality", None)
    if value is None:
        return "PRIVATE"
    return str(getattr(value, "name", value)).upper()


def _artifact_digest(value: Any) -> str:
    if is_dataclass(value) and not isinstance(value, type):
        value = asdict(value)
    elif hasattr(value, "model_dump") and callable(value.model_dump):
        value = value.model_dump(mode="json")
    canonical = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=lambda item: (
            item.isoformat()
            if isinstance(item, datetime)
            else getattr(item, "name", str(item))
        ),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


_SINGLETON_LOCK = threading.RLock()
_PERCEPTION_GUARD: PerceptionGuard | None = None


def get_perception_guard() -> PerceptionGuard:
    """Return the process-wide guard, wiring lazy default adapters + IFC.

    The singleton is disabled by default (``enabled=False`` unless
    ``AZARK_PERCEPTION_ENABLED=1``) and its construction never touches the
    live desktop. When the IFC runtime guard is unavailable the perception
    guard still constructs (observations then record no lineage rather than
    crashing status/DI wiring); this fallback is logged, never silent.
    """
    global _PERCEPTION_GUARD
    with _SINGLETON_LOCK:
        if _PERCEPTION_GUARD is None:
            ifc_guard: Any = None
            try:
                from core.security.ifc.runtime_guard import get_ifc_runtime_guard

                ifc_guard = get_ifc_runtime_guard()
            except Exception as exc:
                _LOGGER.warning(
                    "IFC runtime guard unavailable for perception wiring: %s", exc
                )
            _PERCEPTION_GUARD = PerceptionGuard(ifc_guard=ifc_guard)
        return _PERCEPTION_GUARD


def set_perception_guard(guard: PerceptionGuard) -> None:
    if not isinstance(guard, PerceptionGuard):
        raise TypeError("guard must be a PerceptionGuard")
    global _PERCEPTION_GUARD
    with _SINGLETON_LOCK:
        _PERCEPTION_GUARD = guard


def reset_perception_guard() -> None:
    global _PERCEPTION_GUARD
    with _SINGLETON_LOCK:
        _PERCEPTION_GUARD = None
