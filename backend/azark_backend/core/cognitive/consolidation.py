"""Fail-closed Phase P5 cognitive consolidation runner for ``azark-cogd``.

Design invariants:
- Defaults strictly to ``dry_run=True`` and ``confirm=False``.
- Zero production mocks and zero fabricated scores: when ``azark-cogd`` is
  offline or unreachable, reports honest ``status="OFFLINE"`` with
  ``available=False`` and ``applied=False``.
- Client-side fail-closed guard: refuses ``dry_run=False`` unless BOTH
  ``confirm=True`` AND a non-empty ``policy_clearance_id`` are supplied.
- Nightly Evolution / Sleep-Gate integration preserves existing
  ``enabled=False`` / ``mode=dry_run`` defaults and refuses unattended
  ``dry_run=False`` runs unless the ``SleepGate`` explicitly allows execution.
- Thread-safe ``get_last_report()`` telemetry and optional Canonical EventBus
  emission (``cognitive.consolidation.completed``).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .cogd_client import (
    CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED,
    DEFAULT_CONSOLIDATION_TIMEOUT_S,
    CogdClient,
    CogdError,
    CogdUnavailableError,
    CogdValidationError,
    get_cogd_client,
)

logger = logging.getLogger(__name__)

CONSOLIDATION_EVENT_TYPE = "cognitive.consolidation.completed"
CONSOLIDATION_STATUS_OFFLINE = "OFFLINE"
CONSOLIDATION_STATUS_FAILED = "FAILED"
DEFAULT_DRY_RUN = True


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class ConsolidationRunReport:
    """Structured, honest telemetry record for a single consolidation run."""

    status: str
    dry_run: bool
    confirm: bool
    applied: bool
    available: bool
    version_before: int | None
    version_after: int | None
    receipts_analyzed: int
    pruned_edges: int
    stabilized_edges: int
    baseline_score: float | None
    candidate_score: float | None
    regression_delta: float | None
    structural_invariants_ok: bool | None
    rollback_verified: bool | None
    rejection_reason: str
    pre_state_digest_hex: str
    post_state_digest_hex: str
    receipt: dict[str, Any] | None
    policy_clearance_id: str
    reason: str
    recorded_at: str
    latency_ms: float
    source: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "dry_run": self.dry_run,
            "confirm": self.confirm,
            "applied": self.applied,
            "available": self.available,
            "version_before": self.version_before,
            "version_after": self.version_after,
            "receipts_analyzed": self.receipts_analyzed,
            "pruned_edges": self.pruned_edges,
            "stabilized_edges": self.stabilized_edges,
            "baseline_score": self.baseline_score,
            "candidate_score": self.candidate_score,
            "regression_delta": self.regression_delta,
            "structural_invariants_ok": self.structural_invariants_ok,
            "rollback_verified": self.rollback_verified,
            "rejection_reason": self.rejection_reason,
            "pre_state_digest_hex": self.pre_state_digest_hex,
            "post_state_digest_hex": self.post_state_digest_hex,
            "receipt": dict(self.receipt) if self.receipt is not None else None,
            "policy_clearance_id": self.policy_clearance_id,
            "reason": self.reason,
            "recorded_at": self.recorded_at,
            "latency_ms": round(self.latency_ms, 4),
            "source": self.source,
        }


def _denied_report(
    *,
    dry_run: bool,
    confirm: bool,
    policy_clearance_id: str,
    reason: str,
    rejection_reason: str,
    source: str,
) -> ConsolidationRunReport:
    return ConsolidationRunReport(
        status=CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED,
        dry_run=dry_run,
        confirm=confirm,
        applied=False,
        available=True,
        version_before=None,
        version_after=None,
        receipts_analyzed=0,
        pruned_edges=0,
        stabilized_edges=0,
        baseline_score=None,
        candidate_score=None,
        regression_delta=None,
        structural_invariants_ok=None,
        rollback_verified=None,
        rejection_reason=rejection_reason,
        pre_state_digest_hex="",
        post_state_digest_hex="",
        receipt=None,
        policy_clearance_id=policy_clearance_id,
        reason=reason,
        recorded_at=_utc_now_iso(),
        latency_ms=0.0,
        source=source,
    )


def _offline_report(
    *,
    status: str,
    dry_run: bool,
    confirm: bool,
    policy_clearance_id: str,
    reason: str,
    rejection_reason: str,
    latency_ms: float,
    source: str,
) -> ConsolidationRunReport:
    return ConsolidationRunReport(
        status=status,
        dry_run=dry_run,
        confirm=confirm,
        applied=False,
        available=False,
        version_before=None,
        version_after=None,
        receipts_analyzed=0,
        pruned_edges=0,
        stabilized_edges=0,
        baseline_score=None,
        candidate_score=None,
        regression_delta=None,
        structural_invariants_ok=None,
        rollback_verified=None,
        rejection_reason=rejection_reason,
        pre_state_digest_hex="",
        post_state_digest_hex="",
        receipt=None,
        policy_clearance_id=policy_clearance_id,
        reason=reason,
        recorded_at=_utc_now_iso(),
        latency_ms=latency_ms,
        source=source,
    )


class CognitiveConsolidationRunner:
    """Thread-safe, fail-closed runner for Phase P5 cognitive consolidation."""

    def __init__(
        self,
        client: CogdClient | None = None,
        *,
        event_bus: Any = None,
        timeout_s: float = DEFAULT_CONSOLIDATION_TIMEOUT_S,
    ) -> None:
        self._client = client
        self._event_bus = event_bus
        self._timeout_s = float(timeout_s)
        self._lock = threading.Lock()
        self._last_report: ConsolidationRunReport | None = None
        self._runs_total = 0
        self._background_tasks: set[asyncio.Task[Any]] = set()

    def set_event_bus(self, event_bus: Any) -> None:
        """Attach or clear the Canonical EventBus used for consolidation telemetry."""
        with self._lock:
            self._event_bus = event_bus

    def _get_event_bus(self) -> Any:
        with self._lock:
            return self._event_bus

    def _resolve_client(self, override: CogdClient | None = None) -> CogdClient:
        if override is not None:
            return override
        if self._client is not None:
            return self._client
        return get_cogd_client()

    def _record_report(self, report: ConsolidationRunReport) -> ConsolidationRunReport:
        with self._lock:
            self._last_report = report
            self._runs_total += 1
        return report

    def get_last_report(self) -> dict[str, Any] | None:
        """Return a thread-safe copy of the most recent consolidation report, or ``None``."""
        with self._lock:
            if self._last_report is None:
                return None
            return self._last_report.to_dict()

    def get_runs_total(self) -> int:
        with self._lock:
            return self._runs_total

    def _build_event(self, report: ConsolidationRunReport) -> Any | None:
        try:
            from nexus.domain.events import AzarkEvent

            return AzarkEvent(
                type=CONSOLIDATION_EVENT_TYPE,
                source="cognitive_consolidation",
                data=report.to_dict(),
            )
        except Exception as exc:  # noqa: BLE001 - optional EventBus payload failure is non-fatal
            logger.warning("Failed to construct %s event: %s", CONSOLIDATION_EVENT_TYPE, exc)
            return None

    def _on_background_task_done(self, task: asyncio.Task[Any]) -> None:
        with self._lock:
            self._background_tasks.discard(task)
        if task.cancelled():
            return
        try:
            exc = task.exception()
        except Exception:  # noqa: BLE001 - best-effort cleanup
            return
        if exc is not None:
            logger.warning(
                "EventBus background publish task failed for %s (non-fatal): %s",
                CONSOLIDATION_EVENT_TYPE,
                exc,
            )

    async def _await_publish_safely(self, awaitable: Any) -> None:
        try:
            await awaitable
        except Exception as exc:  # noqa: BLE001 - telemetry emission must never fail consolidation
            logger.warning(
                "EventBus publish failed for %s (non-fatal): %s",
                CONSOLIDATION_EVENT_TYPE,
                exc,
            )

    async def _publish_event_async(self, report: ConsolidationRunReport, event_bus: Any = None) -> None:
        bus = self._get_event_bus() if event_bus is None else event_bus
        if bus is None or not hasattr(bus, "publish"):
            return
        event = self._build_event(report)
        if event is None:
            return
        try:
            res = bus.publish(event)
            if inspect.isawaitable(res):
                await res
        except Exception as exc:  # noqa: BLE001 - telemetry emission must never fail consolidation
            logger.warning(
                "EventBus publish failed for %s (non-fatal): %s",
                CONSOLIDATION_EVENT_TYPE,
                exc,
            )

    def _emit_event_sync_best_effort(self, report: ConsolidationRunReport) -> None:
        bus = self._get_event_bus()
        if bus is None or not hasattr(bus, "publish"):
            return
        event = self._build_event(report)
        if event is None:
            return
        try:
            res = bus.publish(event)
            if inspect.isawaitable(res):
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    asyncio.run(self._await_publish_safely(res))
                else:
                    task = loop.create_task(self._await_publish_safely(res))
                    with self._lock:
                        self._background_tasks.add(task)
                    task.add_done_callback(self._on_background_task_done)
        except Exception as exc:  # noqa: BLE001 - telemetry emission must never fail consolidation
            logger.warning(
                "EventBus publish failed for %s (non-fatal): %s",
                CONSOLIDATION_EVENT_TYPE,
                exc,
            )

    def run(
        self,
        *,
        dry_run: bool = DEFAULT_DRY_RUN,
        confirm: bool = False,
        min_verified_receipts: int = 3,
        decay_factor: float = 0.05,
        prune_epsilon: float = 0.05,
        max_allowed_regression: float = 0.0,
        policy_clearance_id: str = "",
        reason: str = "",
        force_reject_for_test: bool = False,
        source: str = "direct",
        client: CogdClient | None = None,
        emit_event: bool = True,
    ) -> ConsolidationRunReport:
        """Execute consolidation against ``azark-cogd`` with strict fail-closed guards."""
        if not isinstance(dry_run, bool):
            raise CogdValidationError("dry_run must be a boolean")
        if not isinstance(confirm, bool):
            raise CogdValidationError("confirm must be a boolean")
        if not isinstance(force_reject_for_test, bool):
            raise CogdValidationError("force_reject_for_test must be a boolean")
        if not isinstance(reason, str):
            raise CogdValidationError("reason must be a string")
        if not isinstance(policy_clearance_id, str):
            report = self._record_report(
                _denied_report(
                    dry_run=dry_run,
                    confirm=confirm,
                    policy_clearance_id="",
                    reason=reason,
                    rejection_reason="policy_clearance_id must be a string",
                    source=source,
                )
            )
            if emit_event:
                self._emit_event_sync_best_effort(report)
            return report

        clearance = policy_clearance_id.strip()

        if not dry_run:
            if not confirm:
                report = self._record_report(
                    _denied_report(
                        dry_run=False,
                        confirm=False,
                        policy_clearance_id=clearance,
                        reason=reason,
                        rejection_reason="confirm=True is required when dry_run=False",
                        source=source,
                    )
                )
                if emit_event:
                    self._emit_event_sync_best_effort(report)
                return report
            if not clearance:
                report = self._record_report(
                    _denied_report(
                        dry_run=False,
                        confirm=True,
                        policy_clearance_id="",
                        reason=reason,
                        rejection_reason=(
                            "non-empty policy_clearance_id is required when dry_run=False"
                        ),
                        source=source,
                    )
                )
                if emit_event:
                    self._emit_event_sync_best_effort(report)
                return report

        t0 = time.perf_counter()
        try:
            res = self._resolve_client(client).run_consolidation(
                dry_run=dry_run,
                min_verified_receipts=min_verified_receipts,
                decay_factor=decay_factor,
                prune_epsilon=prune_epsilon,
                max_allowed_regression=max_allowed_regression,
                policy_clearance_id=clearance,
                reason=reason,
                force_reject_for_test=force_reject_for_test,
                timeout_s=self._timeout_s,
            )
        except CogdValidationError:
            raise
        except CogdUnavailableError as exc:
            report = self._record_report(
                _offline_report(
                    status=CONSOLIDATION_STATUS_OFFLINE,
                    dry_run=dry_run,
                    confirm=confirm,
                    policy_clearance_id=clearance,
                    reason=reason,
                    rejection_reason=str(exc),
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    source=source,
                )
            )
            if emit_event:
                self._emit_event_sync_best_effort(report)
            return report
        except CogdError as exc:
            report = self._record_report(
                _offline_report(
                    status=CONSOLIDATION_STATUS_FAILED,
                    dry_run=dry_run,
                    confirm=confirm,
                    policy_clearance_id=clearance,
                    reason=reason,
                    rejection_reason=str(exc),
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    source=source,
                )
            )
            if emit_event:
                self._emit_event_sync_best_effort(report)
            return report

        latency_ms = (time.perf_counter() - t0) * 1000.0
        if force_reject_for_test and res.applied:
            logger.error(
                "force_reject_for_test invariant violated by daemon response; denying fail-closed"
            )
            report = self._record_report(
                _denied_report(
                    dry_run=dry_run,
                    confirm=confirm,
                    policy_clearance_id=clearance,
                    reason=reason,
                    rejection_reason="force_reject_for_test cannot produce applied=True",
                    source=source,
                )
            )
            if emit_event:
                self._emit_event_sync_best_effort(report)
            return report

        report = self._record_report(
            ConsolidationRunReport(
                status=res.status,
                dry_run=res.dry_run,
                confirm=confirm,
                applied=res.applied,
                available=True,
                version_before=res.version_before,
                version_after=res.version_after,
                receipts_analyzed=res.receipts_analyzed,
                pruned_edges=res.pruned_edges,
                stabilized_edges=res.stabilized_edges,
                baseline_score=res.baseline_score,
                candidate_score=res.candidate_score,
                regression_delta=res.regression_delta,
                structural_invariants_ok=res.structural_invariants_ok,
                rollback_verified=res.rollback_verified,
                rejection_reason=res.rejection_reason,
                pre_state_digest_hex=res.pre_state_digest_hex,
                post_state_digest_hex=res.post_state_digest_hex,
                receipt=res.receipt.to_dict() if res.receipt is not None else None,
                policy_clearance_id=clearance,
                reason=reason,
                recorded_at=_utc_now_iso(),
                latency_ms=latency_ms,
                source=source,
            )
        )
        if emit_event:
            self._emit_event_sync_best_effort(report)
        return report

    async def run_async(
        self,
        *,
        dry_run: bool = DEFAULT_DRY_RUN,
        confirm: bool = False,
        min_verified_receipts: int = 3,
        decay_factor: float = 0.05,
        prune_epsilon: float = 0.05,
        max_allowed_regression: float = 0.0,
        policy_clearance_id: str = "",
        reason: str = "",
        force_reject_for_test: bool = False,
        source: str = "direct",
        client: CogdClient | None = None,
        event_bus: Any = None,
    ) -> ConsolidationRunReport:
        """Async wrapper executing ``run()`` off the event loop and emitting EventBus telemetry."""
        report = await asyncio.to_thread(
            self.run,
            dry_run=dry_run,
            confirm=confirm,
            min_verified_receipts=min_verified_receipts,
            decay_factor=decay_factor,
            prune_epsilon=prune_epsilon,
            max_allowed_regression=max_allowed_regression,
            policy_clearance_id=policy_clearance_id,
            reason=reason,
            force_reject_for_test=force_reject_for_test,
            source=source,
            client=client,
            emit_event=False,
        )
        await self._publish_event_async(report, event_bus=event_bus)
        return report

    def run_for_nightly_cycle(
        self,
        *,
        cycle_id: str,
        sleep_gate: Any = None,
        sleep_gate_allowed: bool | None = None,
        dry_run: bool = DEFAULT_DRY_RUN,
        confirm: bool = False,
        policy_clearance_id: str = "",
        min_verified_receipts: int = 3,
        decay_factor: float = 0.05,
        prune_epsilon: float = 0.05,
        max_allowed_regression: float = 0.0,
    ) -> ConsolidationRunReport:
        """Nightly Evolution / Sleep-Gate hook defaulting strictly to ``dry_run=True``."""
        reason = f"nightly_evolution:{cycle_id.strip()}" if cycle_id.strip() else "nightly_evolution"
        if not isinstance(policy_clearance_id, str):
            report = self._record_report(
                _denied_report(
                    dry_run=dry_run,
                    confirm=confirm,
                    policy_clearance_id="",
                    reason=reason,
                    rejection_reason="policy_clearance_id must be a string",
                    source="nightly_evolution",
                )
            )
            self._emit_event_sync_best_effort(report)
            return report
        clearance = policy_clearance_id.strip()

        gate_allowed: bool | None = sleep_gate_allowed
        gate_reasons: list[str] = []
        if sleep_gate is not None:
            decision = sleep_gate.evaluate()
            gate_allowed = bool(decision.allowed)
            gate_reasons = [str(r) for r in getattr(decision, "reasons", ())]

        if gate_allowed is False:
            detail = "sleep_gate_denied"
            if gate_reasons:
                detail = f"sleep_gate_denied: {', '.join(gate_reasons)}"
            report = self._record_report(
                _denied_report(
                    dry_run=dry_run,
                    confirm=confirm,
                    policy_clearance_id=clearance,
                    reason=reason,
                    rejection_reason=detail,
                    source="nightly_evolution",
                )
            )
            self._emit_event_sync_best_effort(report)
            return report

        if not dry_run and gate_allowed is not True:
            report = self._record_report(
                _denied_report(
                    dry_run=False,
                    confirm=confirm,
                    policy_clearance_id=clearance,
                    reason=reason,
                    rejection_reason="sleep_gate approval is required when dry_run=False",
                    source="nightly_evolution",
                )
            )
            self._emit_event_sync_best_effort(report)
            return report

        return self.run(
            dry_run=dry_run,
            confirm=confirm,
            min_verified_receipts=min_verified_receipts,
            decay_factor=decay_factor,
            prune_epsilon=prune_epsilon,
            max_allowed_regression=max_allowed_regression,
            policy_clearance_id=clearance,
            reason=reason,
            source="nightly_evolution",
        )


_RUNNER_LOCK = threading.Lock()
_DEFAULT_RUNNER: CognitiveConsolidationRunner | None = None
_DEFAULT_EVENT_BUS: Any = None


def configure_consolidation_event_bus(event_bus: Any) -> CognitiveConsolidationRunner:
    """Attach or clear the Canonical EventBus on the shared consolidation runner."""
    global _DEFAULT_EVENT_BUS, _DEFAULT_RUNNER
    with _RUNNER_LOCK:
        _DEFAULT_EVENT_BUS = event_bus
        if _DEFAULT_RUNNER is None:
            _DEFAULT_RUNNER = CognitiveConsolidationRunner(event_bus=event_bus)
        else:
            _DEFAULT_RUNNER.set_event_bus(event_bus)
        return _DEFAULT_RUNNER


def get_consolidation_runner(
    *,
    client: CogdClient | None = None,
    event_bus: Any = None,
    timeout_s: float = DEFAULT_CONSOLIDATION_TIMEOUT_S,
    force_new: bool = False,
) -> CognitiveConsolidationRunner:
    """Return the shared ``CognitiveConsolidationRunner`` singleton (or a new instance)."""
    global _DEFAULT_RUNNER
    if force_new or client is not None or event_bus is not None:
        return CognitiveConsolidationRunner(
            client=client,
            event_bus=event_bus,
            timeout_s=timeout_s,
        )
    with _RUNNER_LOCK:
        if _DEFAULT_RUNNER is None:
            _DEFAULT_RUNNER = CognitiveConsolidationRunner(
                event_bus=_DEFAULT_EVENT_BUS,
                timeout_s=timeout_s,
            )
        return _DEFAULT_RUNNER


def reset_consolidation_runner() -> None:
    """Reset the cached default ``CognitiveConsolidationRunner`` singleton and event bus."""
    global _DEFAULT_RUNNER, _DEFAULT_EVENT_BUS
    with _RUNNER_LOCK:
        _DEFAULT_RUNNER = None
        _DEFAULT_EVENT_BUS = None


__all__ = [
    "CONSOLIDATION_EVENT_TYPE",
    "CONSOLIDATION_STATUS_FAILED",
    "CONSOLIDATION_STATUS_OFFLINE",
    "DEFAULT_DRY_RUN",
    "CognitiveConsolidationRunner",
    "ConsolidationRunReport",
    "configure_consolidation_event_bus",
    "get_consolidation_runner",
    "reset_consolidation_runner",
]
