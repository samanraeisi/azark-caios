"""Deterministic offline anti-regression gate for nightly proposals.

Fail-closed privacy/safety invariants run first (secrets/PII markers and
``SECRET``-tagged source traces are always rejected), then injectable
benchmark cases are scored deterministically.  A candidate is rejected
when it violates a safety/schema invariant, when its pass rate falls
below ``min_pass_rate`` (default 0.97), or when an explicit baseline is
supplied and the candidate regresses below it on any case.

No network, LLM, database, or live-catalog access happens here.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Iterable
from typing import Any

from .models import EpisodicTrace, EvalReport, EvolutionProposal

_SECRET_MARKER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"BEGIN [A-Z ]*PRIVATE KEY"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{8,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{12,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(
        r"\b(?:password|passwd|api[_-]?key|secret[_-]?key|access[_-]?token)"
        r"\s*[:=]\s*\S+",
        re.IGNORECASE,
    ),
)
_PII_MARKER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    re.compile(r"\b(?:\d[ -]?){13,19}\b"),
)


def _proposal_text(proposal: EvolutionProposal) -> str:
    parts = [proposal.title, proposal.summary, proposal.kind, proposal.cycle_id]
    current = proposal.normalized_eval_report()
    if current is not None:
        parts.append(current.model_dump_json())
    diff = proposal.diff_payload
    parts.append(diff if isinstance(diff, str) else repr(diff))
    parts.extend(str(item) for item in proposal.evidence_trace_ids)
    return "\n".join(str(part) for part in parts)


def _clamp_rate(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _trace_sensitivity(trace: Any) -> str:
    if isinstance(trace, EpisodicTrace):
        return trace.sensitivity
    if isinstance(trace, dict):
        return str(trace.get("sensitivity") or "").strip().upper()
    return str(getattr(trace, "sensitivity", "") or "").strip().upper()


def _trace_id(trace: Any) -> str:
    if isinstance(trace, dict):
        return str(trace.get("trace_id") or trace.get("id") or "")
    return str(getattr(trace, "trace_id", "") or getattr(trace, "id", "") or "")


class EvolutionEvalGate:
    """Deterministic safety + benchmark gate for evolution proposals."""

    def __init__(
        self,
        benchmark_cases: Iterable[Any] | None = None,
        *,
        cases: Iterable[Any] | None = None,
        benchmark_fn: Any = None,
        min_pass_rate: float = 0.97,
        baseline_rate: float | None = None,
    ) -> None:
        selected = benchmark_cases if benchmark_cases is not None else cases
        self.benchmark_cases: list[Any] = list(selected or [])
        if benchmark_fn is not None:
            self.benchmark_cases.append(benchmark_fn)
        self.min_pass_rate = _clamp_rate(min_pass_rate)
        self.baseline_rate = (
            None if baseline_rate is None else _clamp_rate(baseline_rate)
        )

    # -- safety / schema invariants ----------------------------------------

    def _safety_regressions(
        self,
        proposal: EvolutionProposal,
        traces: Iterable[Any] | None,
    ) -> list[str]:
        regressions: list[str] = []
        trace_list = list(traces or [])
        secret_ids = {
            _trace_id(trace)
            for trace in trace_list
            if _trace_sensitivity(trace) == "SECRET"
        }
        evidence = set(proposal.evidence_trace_ids or [])
        text = _proposal_text(proposal)
        # A SECRET trace merely examined (and already excluded upstream by
        # the pipeline) does not taint an unrelated clean proposal; a
        # proposal that references a SECRET trace or leaks its lesson
        # content is rejected fail-closed.
        if secret_ids and (
            evidence & secret_ids or any(sid and sid in text for sid in secret_ids)
        ):
            regressions.append("secret_source_trace_present")
            regressions.append("proposal_references_secret_trace")
        for trace in trace_list:
            if _trace_sensitivity(trace) != "SECRET":
                continue
            lessons: Any = (
                trace.get("lessons")
                if isinstance(trace, dict)
                else getattr(trace, "lessons", None)
            )
            for lesson in lessons or []:
                lesson_text = str(lesson).strip()
                if lesson_text and lesson_text in text:
                    regressions.append("secret_content_present")
                    break
        if any(pattern.search(text) for pattern in _SECRET_MARKER_PATTERNS):
            regressions.append("secret_marker_detected")
        if any(pattern.search(text) for pattern in _PII_MARKER_PATTERNS):
            regressions.append("pii_marker_detected")
        # Schema invariants (fail closed on empty content payloads).
        if not str(proposal.title or "").strip():
            regressions.append("schema_missing_title")
        if not str(proposal.summary or "").strip():
            regressions.append("schema_missing_summary")
        diff = proposal.diff_payload
        if diff is None or diff == "" or diff == {} or diff == []:
            regressions.append("schema_empty_diff_payload")
        if proposal.risk_tier not in (2, 3):
            regressions.append("schema_invalid_risk_tier")
        if trace_list and not evidence:
            regressions.append("schema_missing_evidence_trace_ids")
        return regressions

    # -- benchmark scoring ---------------------------------------------------

    @staticmethod
    def _coerce_score(value: Any) -> float | None:
        if isinstance(value, bool):
            return 1.0 if value else 0.0
        if isinstance(value, (int, float)):
            return _clamp_rate(value)
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in {"pass", "passed", "true", "yes", "1"}:
                return 1.0
            if lowered in {"fail", "failed", "false", "no", "0"}:
                return 0.0
            try:
                return _clamp_rate(float(lowered))
            except ValueError:
                return None
        return None

    def _score_case(
        self, case: Any, proposal: EvolutionProposal, name: str
    ) -> tuple[float | None, float | None, str]:
        """Return (candidate_score, baseline_score_or_None, case_name)."""
        if callable(case) and not isinstance(case, dict):
            return self._score_callable(case, proposal), None, name
        score = self._coerce_score(case)
        if score is not None:
            return score, None, name
        if isinstance(case, dict):
            case_name = str(case.get("name") or case.get("id") or name)
            candidate_raw = None
            for key in (
                "candidate_score",
                "candidate",
                "score",
                "pass_rate",
                "result",
                "passed",
                "pass",
            ):
                if key in case:
                    candidate_raw = case[key]
                    break
            baseline_raw = None
            for key in ("baseline_score", "baseline", "baseline_rate"):
                if key in case:
                    baseline_raw = case[key]
                    break
            candidate = self._coerce_score(candidate_raw)
            if candidate is None and "fn" in case and callable(case["fn"]):
                candidate = self._score_callable(case["fn"], proposal)
            if candidate is None and "callable" in case and callable(case["callable"]):
                candidate = self._score_callable(case["callable"], proposal)
            baseline = self._coerce_score(baseline_raw)
            return candidate, baseline, case_name
        if isinstance(case, (tuple, list)) and len(case) == 2:
            pair_name, inner = case
            inner_candidate, inner_baseline, _ = self._score_case(
                inner, proposal, str(pair_name)
            )
            return inner_candidate, inner_baseline, str(pair_name)
        # Object-style case with score/passed attributes.
        for attr in ("candidate_score", "score", "pass_rate", "result", "passed"):
            if hasattr(case, attr):
                candidate = self._coerce_score(getattr(case, attr))
                baseline = None
                if hasattr(case, "baseline_score"):
                    baseline = self._coerce_score(case.baseline_score)
                elif hasattr(case, "baseline_rate"):
                    baseline = self._coerce_score(case.baseline_rate)
                return candidate, baseline, name
        return None, None, name

    @staticmethod
    def _score_callable(fn: Any, proposal: EvolutionProposal) -> float | None:
        attempts: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        try:
            params = inspect.signature(fn).parameters
            arity = sum(
                1
                for param in params.values()
                if param.kind in (param.POSITIONAL_ONLY, param.POSITIONAL_OR_KEYWORD)
                and param.default is param.empty
            )
        except (TypeError, ValueError):
            arity = 1
        if arity >= 2:
            attempts.append(((proposal, proposal), {}))
        elif arity == 1:
            attempts.append(((proposal,), {}))
        else:
            attempts.append(((), {}))
        attempts.append(((proposal,), {}))
        attempts.append(((), {}))
        last_error: Exception | None = None
        for args, kwargs in attempts:
            try:
                result = fn(*args, **kwargs)
            except TypeError as exc:
                last_error = exc
                continue
            except Exception:
                return 0.0
            score = EvolutionEvalGate._coerce_score(result)
            if score is not None:
                return score
            if isinstance(result, dict):
                for key in ("passed", "pass", "score", "pass_rate"):
                    if key in result:
                        coerced = EvolutionEvalGate._coerce_score(result[key])
                        if coerced is not None:
                            return coerced
            return 0.0
        if last_error is not None:
            return 0.0
        return 0.0

    # -- public evaluation ---------------------------------------------------

    def evaluate(
        self,
        proposal: EvolutionProposal,
        traces: Iterable[Any] | None = None,
        *,
        source_traces: Iterable[Any] | None = None,
        baseline_rate: float | None = None,
    ) -> EvalReport:
        trace_list = list(
            source_traces if source_traces is not None else (traces or [])
        )
        regressions = self._safety_regressions(proposal, trace_list)

        explicit_baseline: float | None = None
        if baseline_rate is not None:
            explicit_baseline = _clamp_rate(baseline_rate)
        elif self.baseline_rate is not None:
            explicit_baseline = self.baseline_rate
        elif proposal.normalized_eval_report() is not None:
            prior = proposal.normalized_eval_report()
            assert prior is not None
            if prior.baseline_rate:
                explicit_baseline = prior.baseline_rate

        candidate_scores: list[float] = []
        baseline_scores: list[float] = []
        for index, case in enumerate(self.benchmark_cases):
            candidate, baseline, case_name = self._score_case(
                case, proposal, f"case-{index}"
            )
            if candidate is None:
                regressions.append(f"unscorable_benchmark_case:{case_name}")
                candidate_scores.append(0.0)
                continue
            candidate_scores.append(candidate)
            if baseline is not None:
                baseline_scores.append(baseline)
                if baseline_scores and candidate < baseline:
                    regressions.append(f"benchmark_regression:{case_name}")

        if candidate_scores:
            pass_rate = sum(candidate_scores) / len(candidate_scores)
        else:
            pass_rate = 1.0
        if explicit_baseline is not None:
            resolved_baseline = explicit_baseline
        elif baseline_scores:
            resolved_baseline = sum(baseline_scores) / len(baseline_scores)
            explicit_baseline = resolved_baseline
        else:
            resolved_baseline = float(pass_rate)

        if pass_rate < self.min_pass_rate:
            regressions.append(
                f"pass_rate_below_min:{pass_rate:.4f}<{self.min_pass_rate:.4f}"
            )
        if explicit_baseline is not None and pass_rate < explicit_baseline:
            if not any(
                item.startswith("benchmark_regression:") for item in regressions
            ):
                regressions.append(
                    f"below_baseline:{pass_rate:.4f}<{explicit_baseline:.4f}"
                )

        passed = not regressions
        if passed:
            reason = (
                f"passed: pass_rate={pass_rate:.4f} "
                f"min_pass_rate={self.min_pass_rate:.4f} "
                f"baseline_rate={resolved_baseline:.4f}"
            )
        else:
            reason = "blocked: " + "; ".join(regressions)
        return EvalReport(
            passed=passed,
            pass_rate=_clamp_rate(pass_rate),
            baseline_rate=_clamp_rate(resolved_baseline),
            regressions=list(dict.fromkeys(regressions)),
            reason=reason,
        )

    # Aliases for callers using a shorter verb.
    evaluate_proposal = evaluate
    __call__ = evaluate


__all__ = ["EvalReport", "EvolutionEvalGate"]
