"""Fail-closed cognitive advisory bridge wrapping ``CogdClient``.

Design invariants:
- Strictly read-only advisory: never grants capabilities, never bypasses
  ``PolicyGate``/``PrivacyGate``/``FounderGate``, and never injects unauthorized
  skills outside the caller's candidate list.
- Zero production mocks and zero fabricated scores: when ``azark-cogd`` is
  offline, slow, or in ``off`` mode, callers receive unmodified baseline
  candidates with honest fallback telemetry.
- Hot-path circuit breaker: opens after 3 consecutive connection/timeout
  failures for a 15s cooldown so offline daemons add <1ms overhead.
- Modes controlled by ``AZARK_COGNITIVE_ADVISORY_MODE``:
  ``off`` | ``shadow`` (default) | ``advisory``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from .cogd_client import (
    SESSION_ID_LEN,
    CogdClient,
    CogdCommitResult,
    CogdError,
    CogdUnavailableError,
    CogdValidationError,
    get_cogd_client,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")

ENV_ADVISORY_MODE = "AZARK_COGNITIVE_ADVISORY_MODE"

MODE_OFF = "off"
MODE_SHADOW = "shadow"
MODE_ADVISORY = "advisory"
VALID_MODES = (MODE_OFF, MODE_SHADOW, MODE_ADVISORY)
DEFAULT_MODE = MODE_SHADOW

DEFAULT_CONSULT_TIMEOUT_S = 0.06
DEFAULT_FAILURE_THRESHOLD = 3
DEFAULT_COOLDOWN_S = 15.0
MAX_ADVISORY_BOOST = 0.15

_TOKEN_RE = re.compile(r"[a-z0-9_]+")


def resolve_advisory_mode(mode: str | None = None) -> str:
    """Resolve and validate ``AZARK_COGNITIVE_ADVISORY_MODE`` safely."""
    raw = os.environ.get(ENV_ADVISORY_MODE, DEFAULT_MODE) if mode is None else mode
    normalized = str(raw).strip().lower()
    if normalized in VALID_MODES:
        return normalized
    logger.warning(
        "Invalid %s=%r; falling back safely to %r",
        ENV_ADVISORY_MODE,
        raw,
        DEFAULT_MODE,
    )
    return DEFAULT_MODE


def derive_session_id(session_key: str) -> bytes:
    """Derive a deterministic, isolated 16-byte ``SessionId`` from ``session_key``."""
    if not isinstance(session_key, str):
        raise CogdValidationError("session_key must be a string")
    return hashlib.sha256(session_key.encode("utf-8")).digest()[:SESSION_ID_LEN]


def encode_feature_vector(text: str, dim: int = 64) -> list[float]:
    """Deterministic stdlib hashed token/trigram projection normalized to unit L2 norm.

    Uses zero VRAM and produces identical vectors on Linux and Windows.
    """
    if isinstance(dim, bool) or not isinstance(dim, int) or dim <= 0:
        raise CogdValidationError("dim must be a positive integer")
    if not isinstance(text, str):
        raise CogdValidationError("text must be a string")

    vec = [0.0] * dim
    cleaned = text.strip().lower()
    if not cleaned:
        return vec

    tokens = _TOKEN_RE.findall(cleaned)
    features: list[tuple[str, float]] = [(f"t:{tok}", 1.0) for tok in tokens]
    for tok in tokens:
        if len(tok) >= 3:
            for idx in range(len(tok) - 2):
                features.append((f"g:{tok[idx : idx + 3]}", 0.5))
    if not features:
        for idx in range(max(1, len(cleaned) - 2)):
            features.append((f"c:{cleaned[idx : idx + 3]}", 0.5))

    for feat, weight in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        h_val = int.from_bytes(digest[:4], "big")
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[h_val % dim] += sign * weight

    norm_sq = sum(v * v for v in vec)
    if norm_sq <= 0.0:
        return [0.0] * dim
    inv_norm = 1.0 / math.sqrt(norm_sq)
    return [v * inv_norm for v in vec]


def _canonical_evidence_digest(evidence_payload: Mapping[str, Any] | str) -> bytes:
    if isinstance(evidence_payload, str):
        raw = evidence_payload.encode("utf-8")
    elif isinstance(evidence_payload, Mapping):
        raw = json.dumps(
            evidence_payload,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
    else:
        raise CogdValidationError("evidence_payload must be a mapping or string")
    return hashlib.sha256(raw).digest()


def _candidate_boost(
    candidate_key: str,
    node_scores: Sequence[float],
    max_prior_score: float | None,
) -> float:
    """Compute a strictly bounded additive tie-breaker boost in ``[0.0, MAX_ADVISORY_BOOST]``."""
    wave_norm = 0.0
    if node_scores:
        digest = hashlib.blake2b(candidate_key.encode("utf-8"), digest_size=4).digest()
        idx = int.from_bytes(digest, "big") % len(node_scores)
        raw_val = node_scores[idx]
        if math.isfinite(raw_val):
            abs_val = abs(raw_val)
            wave_norm = abs_val / (1.0 + abs_val)

    if max_prior_score is not None and math.isfinite(max_prior_score):
        prior_norm = min(1.0, max(0.0, max_prior_score))
        signal = (0.7 * wave_norm) + (0.3 * prior_norm)
    else:
        signal = wave_norm

    return min(MAX_ADVISORY_BOOST, max(0.0, signal * MAX_ADVISORY_BOOST))


@dataclass(frozen=True)
class AdvisorySkillResult(Generic[T]):
    """Outcome of a bounded advisory consultation over an existing candidate set."""

    candidates: list[T]
    mode: str
    available: bool
    baseline_top: str | None
    cognitive_top: str | None
    agreement: bool
    latency_ms: float
    priors_count: int
    reranked: bool
    boost_applied_max: float
    read_only_advisory: bool = True
    state_digest_hex: str = ""
    reason: str = ""


class CognitiveAdvisoryBridge:
    """Thread-safe, circuit-broken, fail-closed advisory bridge to ``azark-cogd``."""

    def __init__(
        self,
        client: CogdClient | None = None,
        *,
        mode: str | None = None,
        consult_timeout_s: float = DEFAULT_CONSULT_TIMEOUT_S,
        failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
        cooldown_s: float = DEFAULT_COOLDOWN_S,
    ) -> None:
        if (
            isinstance(consult_timeout_s, bool)
            or not isinstance(consult_timeout_s, (int, float))
            or not math.isfinite(float(consult_timeout_s))
            or float(consult_timeout_s) <= 0.0
        ):
            raise CogdValidationError("consult_timeout_s must be a positive finite number")
        if (
            isinstance(failure_threshold, bool)
            or not isinstance(failure_threshold, int)
            or failure_threshold <= 0
        ):
            raise CogdValidationError("failure_threshold must be a positive integer")
        if (
            isinstance(cooldown_s, bool)
            or not isinstance(cooldown_s, (int, float))
            or not math.isfinite(float(cooldown_s))
            or float(cooldown_s) < 0.0
        ):
            raise CogdValidationError("cooldown_s must be a non-negative finite number")

        self._client = client
        self._explicit_mode = None if mode is None else resolve_advisory_mode(mode)
        self._consult_timeout_s = float(consult_timeout_s)
        self._failure_threshold = failure_threshold
        self._cooldown_s = float(cooldown_s)

        self._lock = threading.Lock()
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0

        self._consultations_total = 0
        self._shadow_agreements = 0
        self._advisory_reranks = 0
        self._fallbacks_total = 0
        self._outcomes_committed = 0
        self._outcomes_rejected_fail_closed = 0
        self._consult_latency_sum_ms = 0.0
        self._consult_latency_samples = 0

    @property
    def mode(self) -> str:
        if self._explicit_mode is not None:
            return self._explicit_mode
        return resolve_advisory_mode()

    def _get_client(self) -> CogdClient:
        if self._client is not None:
            return self._client
        return get_cogd_client()

    def _is_circuit_open(self) -> bool:
        now = time.monotonic()
        with self._lock:
            return now < self._circuit_open_until

    def _record_success(self) -> None:
        with self._lock:
            self._consecutive_failures = 0
            self._circuit_open_until = 0.0

    def _record_failure(self) -> None:
        now = time.monotonic()
        with self._lock:
            self._consecutive_failures += 1
            if self._consecutive_failures >= self._failure_threshold:
                self._circuit_open_until = now + self._cooldown_s

    def _record_consult_latency(self, latency_ms: float) -> None:
        with self._lock:
            self._consult_latency_sum_ms += latency_ms
            self._consult_latency_samples += 1

    def consult_skills(
        self,
        prompt: str,
        candidates: Sequence[T],
        session_key: str,
        *,
        key_fn: Callable[[T], str] | None = None,
        base_scores: Sequence[float] | None = None,
        user_pinned: bool = False,
    ) -> AdvisorySkillResult[T]:
        """Consult ``azark-cogd`` in ``shadow`` or bounded ``advisory`` mode.

        Never injects candidates outside ``candidates``, never overrides
        ``user_pinned=True``, and always returns unmodified baseline ordering
        when ``azark-cogd`` is offline, slow, or disabled.
        """
        active_mode = self.mode
        cand_list = list(candidates)
        key_of: Callable[[T], str] = key_fn if key_fn is not None else str
        baseline_keys = [str(key_of(item)) for item in cand_list]
        baseline_top = baseline_keys[0] if baseline_keys else None

        if active_mode == MODE_OFF:
            return AdvisorySkillResult(
                candidates=cand_list,
                mode=active_mode,
                available=False,
                baseline_top=baseline_top,
                cognitive_top=baseline_top,
                agreement=True,
                latency_ms=0.0,
                priors_count=0,
                reranked=False,
                boost_applied_max=0.0,
                read_only_advisory=True,
                reason="mode_off",
            )

        if not cand_list:
            return AdvisorySkillResult(
                candidates=[],
                mode=active_mode,
                available=False,
                baseline_top=None,
                cognitive_top=None,
                agreement=True,
                latency_ms=0.0,
                priors_count=0,
                reranked=False,
                boost_applied_max=0.0,
                read_only_advisory=True,
                reason="no_candidates",
            )

        with self._lock:
            self._consultations_total += 1
            if time.monotonic() < self._circuit_open_until:
                self._fallbacks_total += 1
                return AdvisorySkillResult(
                    candidates=cand_list,
                    mode=active_mode,
                    available=False,
                    baseline_top=baseline_top,
                    cognitive_top=baseline_top,
                    agreement=True,
                    latency_ms=0.0,
                    priors_count=0,
                    reranked=False,
                    boost_applied_max=0.0,
                    read_only_advisory=True,
                    reason="circuit_open",
                )

        t0 = time.perf_counter()
        try:
            sid = derive_session_id(session_key)
            input_vec = encode_feature_vector(prompt, dim=64)
            trace_hash = hashlib.blake2b(
                f"{session_key}:{prompt}".encode(), digest_size=8
            ).hexdigest()
            trace_id = f"adv-{trace_hash}"
            client = self._get_client()
            deadline = time.monotonic() + self._consult_timeout_s
            remaining_wave = min(self._consult_timeout_s, deadline - time.monotonic())
            if remaining_wave <= 0.0:
                raise CogdUnavailableError("consult budget exhausted before execute_wave")
            wave = client.execute_wave(
                sid,
                trace_id,
                entry_node_id=0,
                input_vector=input_vec,
                timeout_s=remaining_wave,
            )
            remaining_prior = min(self._consult_timeout_s, deadline - time.monotonic())
            if remaining_prior <= 0.0:
                raise CogdUnavailableError("consult budget exhausted before query_memory_prior")
            priors = client.query_memory_prior(
                sid,
                query_text=prompt or trace_id,
                target_node_id=0,
                max_priors=4,
                timeout_s=remaining_prior,
            )
            for prior in priors:
                if not prior.read_only_advisory:
                    raise CogdUnavailableError("daemon violated read_only_advisory invariant")
        except CogdValidationError as exc:
            latency_ms = (time.perf_counter() - t0) * 1000.0
            with self._lock:
                self._fallbacks_total += 1
            self._record_consult_latency(latency_ms)
            return AdvisorySkillResult(
                candidates=cand_list,
                mode=active_mode,
                available=False,
                baseline_top=baseline_top,
                cognitive_top=baseline_top,
                agreement=True,
                latency_ms=latency_ms,
                priors_count=0,
                reranked=False,
                boost_applied_max=0.0,
                read_only_advisory=True,
                reason=f"validation_error: {exc}",
            )
        except (CogdUnavailableError, CogdError) as exc:
            latency_ms = (time.perf_counter() - t0) * 1000.0
            self._record_failure()
            with self._lock:
                self._fallbacks_total += 1
            self._record_consult_latency(latency_ms)
            return AdvisorySkillResult(
                candidates=cand_list,
                mode=active_mode,
                available=False,
                baseline_top=baseline_top,
                cognitive_top=baseline_top,
                agreement=True,
                latency_ms=latency_ms,
                priors_count=0,
                reranked=False,
                boost_applied_max=0.0,
                read_only_advisory=True,
                reason=str(exc),
            )

        latency_ms = (time.perf_counter() - t0) * 1000.0
        self._record_success()
        self._record_consult_latency(latency_ms)

        scores: list[float]
        if base_scores is not None and len(base_scores) == len(cand_list):
            scores = [
                float(s) if (not isinstance(s, bool) and math.isfinite(float(s))) else 0.0
                for s in base_scores
            ]
        else:
            if base_scores is not None:
                logger.warning(
                    "base_scores length %d != candidates length %d; using rank spacing",
                    len(base_scores),
                    len(cand_list),
                )
            scores = [1.0 - (idx * 0.05) for idx in range(len(cand_list))]

        max_prior_score = max((p.score for p in priors), default=None)
        boosts = [
            _candidate_boost(ckey, wave.node_scores, max_prior_score)
            for ckey in baseline_keys
        ]
        boost_applied_max = max(boosts, default=0.0)

        ranked_indices = sorted(
            range(len(cand_list)),
            key=lambda idx: (scores[idx] + boosts[idx], -idx),
            reverse=True,
        )
        cognitive_top = baseline_keys[ranked_indices[0]]
        agreement = cognitive_top == baseline_top

        if active_mode == MODE_SHADOW:
            if agreement:
                with self._lock:
                    self._shadow_agreements += 1
            return AdvisorySkillResult(
                candidates=cand_list,
                mode=active_mode,
                available=True,
                baseline_top=baseline_top,
                cognitive_top=cognitive_top,
                agreement=agreement,
                latency_ms=latency_ms,
                priors_count=len(priors),
                reranked=False,
                boost_applied_max=0.0,
                read_only_advisory=True,
                state_digest_hex=wave.state_digest_hex,
                reason="",
            )

        # MODE_ADVISORY: never override explicit user pins.
        if user_pinned:
            return AdvisorySkillResult(
                candidates=cand_list,
                mode=active_mode,
                available=True,
                baseline_top=baseline_top,
                cognitive_top=cognitive_top,
                agreement=agreement,
                latency_ms=latency_ms,
                priors_count=len(priors),
                reranked=False,
                boost_applied_max=0.0,
                read_only_advisory=True,
                state_digest_hex=wave.state_digest_hex,
                reason="user_pinned",
            )

        reordered = [cand_list[idx] for idx in ranked_indices]
        reranked = [baseline_keys[idx] for idx in ranked_indices] != baseline_keys
        if reranked:
            with self._lock:
                self._advisory_reranks += 1

        return AdvisorySkillResult(
            candidates=reordered,
            mode=active_mode,
            available=True,
            baseline_top=baseline_top,
            cognitive_top=cognitive_top,
            agreement=agreement,
            latency_ms=latency_ms,
            priors_count=len(priors),
            reranked=reranked,
            boost_applied_max=boost_applied_max,
            read_only_advisory=True,
            state_digest_hex=wave.state_digest_hex,
            reason="",
        )

    def record_verified_outcome(
        self,
        workflow_id: str,
        session_key: str,
        verifier_id: str,
        policy_clearance_id: str,
        reward_signal: float,
        evidence_payload: Mapping[str, Any] | str,
        *,
        blocked_by_policy: bool = False,
        proposed_synapse_ids: Sequence[int] | None = None,
    ) -> CogdCommitResult | None:
        """Forward a verified, policy-cleared outcome receipt to ``azark-cogd``.

        Strictly fail-closed: rejects policy-denied, unverified, missing-clearance,
        or out-of-range outcomes client-side without calling ``CommitVerifiedOutcome``.
        """
        if blocked_by_policy:
            with self._lock:
                self._outcomes_rejected_fail_closed += 1
            return None
        if (
            not isinstance(workflow_id, str)
            or not workflow_id.strip()
            or not isinstance(verifier_id, str)
            or not verifier_id.strip()
            or not isinstance(policy_clearance_id, str)
            or not policy_clearance_id.strip()
        ):
            with self._lock:
                self._outcomes_rejected_fail_closed += 1
            return None
        if (
            isinstance(reward_signal, bool)
            or not isinstance(reward_signal, (int, float))
            or not math.isfinite(float(reward_signal))
            or not (-1.0 <= float(reward_signal) <= 1.0)
        ):
            with self._lock:
                self._outcomes_rejected_fail_closed += 1
            return None

        if self.mode == MODE_OFF:
            return None

        if self._is_circuit_open():
            with self._lock:
                self._fallbacks_total += 1
            return None

        try:
            evidence_sha256 = _canonical_evidence_digest(evidence_payload)
            sid = derive_session_id(session_key)
            wf = workflow_id.strip()
            receipt_id = (
                f"rcpt-{wf}-{hashlib.blake2b(evidence_sha256, digest_size=6).hexdigest()}"
            )
            trace_id = f"wf-{wf}"
            result = self._get_client().commit_verified_outcome(
                receipt_id=receipt_id,
                session_id=sid,
                trace_id=trace_id,
                reward_signal=float(reward_signal),
                verifier_id=verifier_id.strip(),
                evidence_sha256=evidence_sha256,
                policy_clearance_id=policy_clearance_id.strip(),
                proposed_synapse_ids=proposed_synapse_ids,
            )
        except CogdValidationError:
            with self._lock:
                self._outcomes_rejected_fail_closed += 1
            return None
        except (CogdUnavailableError, CogdError):
            self._record_failure()
            with self._lock:
                self._fallbacks_total += 1
            return None

        self._record_success()
        with self._lock:
            if result.accepted:
                self._outcomes_committed += 1
            else:
                self._outcomes_rejected_fail_closed += 1
        return result

    def reset_session(self, session_key: str, reason: str = "reset") -> bool:
        """Clear session working memory in ``azark-cogd`` safely (never raises)."""
        if self.mode == MODE_OFF or self._is_circuit_open():
            return False
        try:
            sid = derive_session_id(session_key)
            res = self._get_client().reset_session_memory(
                sid,
                reason=reason,
                timeout_s=self._consult_timeout_s,
            )
        except (CogdUnavailableError, CogdError):
            self._record_failure()
            with self._lock:
                self._fallbacks_total += 1
            return False
        except CogdValidationError:
            with self._lock:
                self._fallbacks_total += 1
            return False

        self._record_success()
        return bool(res.cleared)

    def get_metrics(self) -> dict[str, Any]:
        """Return a thread-safe snapshot of advisory bridge telemetry."""
        now = time.monotonic()
        with self._lock:
            avg_ms = (
                self._consult_latency_sum_ms / self._consult_latency_samples
                if self._consult_latency_samples > 0
                else 0.0
            )
            return {
                "mode": self.mode,
                "circuit_open": now < self._circuit_open_until,
                "consultations_total": self._consultations_total,
                "shadow_agreements": self._shadow_agreements,
                "advisory_reranks": self._advisory_reranks,
                "fallbacks_total": self._fallbacks_total,
                "outcomes_committed": self._outcomes_committed,
                "outcomes_rejected_fail_closed": self._outcomes_rejected_fail_closed,
                "avg_consult_ms": round(avg_ms, 4),
            }


_BRIDGE_LOCK = threading.Lock()
_DEFAULT_BRIDGE: CognitiveAdvisoryBridge | None = None


def get_advisory_bridge(
    *,
    client: CogdClient | None = None,
    mode: str | None = None,
    consult_timeout_s: float = DEFAULT_CONSULT_TIMEOUT_S,
    force_new: bool = False,
) -> CognitiveAdvisoryBridge:
    """Return the shared ``CognitiveAdvisoryBridge`` singleton (or a new instance)."""
    global _DEFAULT_BRIDGE
    if force_new or client is not None or mode is not None:
        return CognitiveAdvisoryBridge(
            client=client,
            mode=mode,
            consult_timeout_s=consult_timeout_s,
        )
    with _BRIDGE_LOCK:
        if _DEFAULT_BRIDGE is None:
            _DEFAULT_BRIDGE = CognitiveAdvisoryBridge(
                consult_timeout_s=consult_timeout_s
            )
        return _DEFAULT_BRIDGE


def reset_advisory_bridge() -> None:
    """Reset the cached default ``CognitiveAdvisoryBridge`` singleton."""
    global _DEFAULT_BRIDGE
    with _BRIDGE_LOCK:
        _DEFAULT_BRIDGE = None


__all__ = [
    "DEFAULT_CONSULT_TIMEOUT_S",
    "DEFAULT_COOLDOWN_S",
    "DEFAULT_FAILURE_THRESHOLD",
    "DEFAULT_MODE",
    "ENV_ADVISORY_MODE",
    "MAX_ADVISORY_BOOST",
    "MODE_ADVISORY",
    "MODE_OFF",
    "MODE_SHADOW",
    "VALID_MODES",
    "AdvisorySkillResult",
    "CognitiveAdvisoryBridge",
    "derive_session_id",
    "encode_feature_vector",
    "get_advisory_bridge",
    "reset_advisory_bridge",
    "resolve_advisory_mode",
]
