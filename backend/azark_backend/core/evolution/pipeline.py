"""Nightly evolution consolidation pipeline (Phase 3).

Fail-closed HITL invariant: a nightly cycle NEVER mutates live skills,
live playbooks, or live system prompts.  It reads episodic traces via an
injectable offline seam, consolidates them into candidate proposals,
runs every candidate through :class:`EvolutionEvalGate`, hashes passing
candidates, and persists them strictly as ``PENDING_OWNER_APPROVAL``.
The only way a proposal's status changes is an explicit owner
:meth:`NightlyEvolutionPipeline.approve_proposal` (hash-verified) or
:meth:`NightlyEvolutionPipeline.reject_proposal` call — and even
approval here only marks the stored proposal ``APPROVED``; installing
anything into a live catalog remains a separate, explicit owner action
outside this package.
"""

from __future__ import annotations

import inspect
import json
import os
import threading
import time
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from .evaluator import EvolutionEvalGate
from .models import (
    EpisodicTrace,
    EvolutionProposal,
    NightlyCycleReport,
    ProposalTamperError,
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _default_monotonic() -> float:
    return time.monotonic()


def _coerce_proposal_obj(value: Any) -> EvolutionProposal:
    if isinstance(value, EvolutionProposal):
        return value
    if isinstance(value, dict):
        data = dict(value)
        if "proposal_id" not in data and data.get("id"):
            data["proposal_id"] = data["id"]
        return EvolutionProposal.model_validate(data)
    # Duck-typed object: pull known fields by attribute name.
    fields: dict[str, Any] = {}
    for name in (
        "proposal_id",
        "cycle_id",
        "kind",
        "title",
        "summary",
        "diff_payload",
        "evidence_trace_ids",
        "risk_tier",
        "status",
        "content_sha256",
    ):
        if hasattr(value, name):
            fields[name] = getattr(value, name)
    if fields:
        return EvolutionProposal.model_validate(fields)
    raise TypeError(f"Cannot coerce {type(value).__name__} to EvolutionProposal.")


def _coerce_report_obj(value: Any) -> NightlyCycleReport:
    if isinstance(value, NightlyCycleReport):
        return value
    if isinstance(value, dict):
        return NightlyCycleReport.model_validate(value)
    raise TypeError(f"Cannot coerce {type(value).__name__} to NightlyCycleReport.")


class InMemoryProposalStore:
    """In-memory proposal/cycle store (optionally over a caller dict)."""

    def __init__(self, backing: dict[str, Any] | None = None) -> None:
        self._lock = threading.RLock()
        self._proposals: dict[str, Any] = backing if isinstance(backing, dict) else {}
        self._cycles: dict[str, Any] = {}

    def save_proposal(self, proposal: EvolutionProposal) -> EvolutionProposal:
        with self._lock:
            self._proposals[str(proposal.proposal_id)] = proposal
        return proposal

    save = save_proposal
    put = save_proposal
    add = save_proposal

    def get_proposal(self, proposal_id: str) -> EvolutionProposal:
        with self._lock:
            if str(proposal_id) not in self._proposals:
                raise KeyError(f"Evolution proposal {proposal_id!r} does not exist.")
            return _coerce_proposal_obj(self._proposals[str(proposal_id)])

    get = get_proposal

    def list_proposals(self, status: str | None = None) -> list[EvolutionProposal]:
        with self._lock:
            values = [_coerce_proposal_obj(v) for v in self._proposals.values()]
        if status:
            wanted = str(status).strip().upper()
            values = [item for item in values if item.status == wanted]
        return values

    list_all = list_proposals

    def record_cycle(self, report: NightlyCycleReport) -> NightlyCycleReport:
        with self._lock:
            self._cycles[str(report.cycle_id)] = report
        return report

    save_cycle = record_cycle
    put_cycle = record_cycle

    def get_cycle(self, cycle_id: str) -> NightlyCycleReport | None:
        with self._lock:
            stored = self._cycles.get(str(cycle_id))
        return None if stored is None else _coerce_report_obj(stored)

    def has_cycle(self, cycle_id: str) -> bool:
        return self.get_cycle(cycle_id) is not None


class FileProposalStore:
    """File-backed JSON proposal store with atomic writes.

    The file is re-read on every operation, so tampering with the stored
    JSON between ``save`` and owner approval is detected by the pipeline's
    SHA-256 verification instead of being masked by an in-memory cache.
    """

    def __init__(self, path: str | Path) -> None:
        target = Path(path).expanduser()
        if target.is_dir() or target.suffix == "":
            target = target / "evolution_proposals.json"
        self.path = target
        self.store_path = target
        self._lock = threading.RLock()

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"version": 1, "proposals": {}, "cycles": {}}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Proposal store is unreadable/corrupt: {exc}") from exc
        if not isinstance(raw, dict):
            raise ValueError("Proposal store is corrupt: top level is not an object.")
        proposals = raw.get("proposals") or {}
        cycles = raw.get("cycles") or {}
        if not isinstance(proposals, dict) or not isinstance(cycles, dict):
            raise ValueError("Proposal store is corrupt: invalid structure.")
        return {"version": 1, "proposals": proposals, "cycles": cycles}

    def _save_data(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_name(self.path.name + ".tmp")
        payload = json.dumps(data, indent=2, sort_keys=True, default=str) + "\n"
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self.path)

    @staticmethod
    def _validate_id(proposal_id: str) -> str:
        value = str(proposal_id or "")
        if (
            not value
            or "/" in value
            or "\\" in value
            or "\x00" in value
            or ".." in value
        ):
            raise ValueError(f"Unsafe proposal id: {proposal_id!r}")
        return value

    def save_proposal(self, proposal: EvolutionProposal) -> EvolutionProposal:
        proposal_id = self._validate_id(proposal.proposal_id)
        with self._lock:
            data = self._load()
            data["proposals"][proposal_id] = proposal.model_dump(mode="json")
            self._save_data(data)
        return proposal

    save = save_proposal
    put = save_proposal
    add = save_proposal

    def get_proposal(self, proposal_id: str) -> EvolutionProposal:
        proposal_id = self._validate_id(proposal_id)
        with self._lock:
            data = self._load()
        stored = data["proposals"].get(proposal_id)
        if stored is None:
            raise KeyError(f"Evolution proposal {proposal_id!r} does not exist.")
        return _coerce_proposal_obj(stored)

    get = get_proposal

    def list_proposals(self, status: str | None = None) -> list[EvolutionProposal]:
        with self._lock:
            data = self._load()
        values = [_coerce_proposal_obj(v) for v in data["proposals"].values()]
        if status:
            wanted = str(status).strip().upper()
            values = [item for item in values if item.status == wanted]
        return sorted(values, key=lambda item: item.proposal_id)

    list_all = list_proposals

    def record_cycle(self, report: NightlyCycleReport) -> NightlyCycleReport:
        with self._lock:
            data = self._load()
            data["cycles"][str(report.cycle_id)] = report.model_dump(mode="json")
            self._save_data(data)
        return report

    save_cycle = record_cycle
    put_cycle = record_cycle

    def get_cycle(self, cycle_id: str) -> NightlyCycleReport | None:
        with self._lock:
            data = self._load()
        stored = data["cycles"].get(str(cycle_id))
        return None if stored is None else _coerce_report_obj(stored)

    def has_cycle(self, cycle_id: str) -> bool:
        return self.get_cycle(cycle_id) is not None


class NightlyEvolutionPipeline:
    """Budgeted, idempotent nightly consolidation with strict HITL."""

    def __init__(
        self,
        *,
        trace_source: Any = None,
        consolidator_fn: Any = None,
        eval_gate: Any = None,
        proposal_store: Any = None,
        max_traces_per_cycle: int = 500,
        max_proposals_per_cycle: int = 20,
        max_runtime_seconds: float = 300.0,
        traces: Iterable[Any] | None = None,
        monotonic_fn: Any = None,
        **kwargs: Any,
    ) -> None:
        # Friendly aliases (accepted, never silently required).
        if trace_source is None:
            trace_source = kwargs.pop("trace_source_fn", None) or kwargs.pop(
                "trace_fn", None
            )
        if consolidator_fn is None:
            consolidator_fn = kwargs.pop("consolidator", None)
        if proposal_store is None:
            proposal_store = (
                kwargs.pop("store", None)
                or kwargs.pop("store_path", None)
                or kwargs.pop("path", None)
            )
        if eval_gate is None:
            bench = kwargs.pop("benchmark_cases", None)
            min_rate = kwargs.pop("min_pass_rate", 0.97)
            if bench is not None or "min_pass_rate" in kwargs:
                eval_gate = EvolutionEvalGate(bench, min_pass_rate=float(min_rate))
        if kwargs:
            raise TypeError(
                f"Unexpected NightlyEvolutionPipeline arguments: {sorted(kwargs)}"
            )
        if int(max_traces_per_cycle) < 0 or int(max_proposals_per_cycle) < 0:
            raise ValueError("Cycle budgets must be non-negative.")
        if float(max_runtime_seconds) < 0:
            raise ValueError("max_runtime_seconds must be non-negative.")
        self.trace_source = trace_source
        self._initial_traces = list(traces) if traces is not None else None
        self.consolidator_fn = consolidator_fn
        self.eval_gate = eval_gate or EvolutionEvalGate()
        self.proposal_store = self._coerce_store(proposal_store)
        self.max_traces_per_cycle = int(max_traces_per_cycle)
        self.max_proposals_per_cycle = int(max_proposals_per_cycle)
        self.max_runtime_seconds = float(max_runtime_seconds)
        self._monotonic = monotonic_fn or _default_monotonic
        self._completed_cycles: dict[str, NightlyCycleReport] = {}

    # -- store coercion / helpers -------------------------------------------

    @staticmethod
    def _coerce_store(store: Any) -> Any:
        if store is None:
            return InMemoryProposalStore()
        if isinstance(store, (InMemoryProposalStore, FileProposalStore)):
            return store
        if isinstance(store, (str, Path)):
            return FileProposalStore(store)
        if isinstance(store, dict):
            return InMemoryProposalStore(backing=store)
        if any(
            callable(getattr(store, name, None))
            for name in ("save_proposal", "save", "put", "get_proposal", "get")
        ):
            return store
        raise TypeError("proposal_store must be a path, dict, or store object.")

    def _store_save(self, proposal: EvolutionProposal) -> None:
        store = self.proposal_store
        for name in ("save_proposal", "save", "put", "add", "persist"):
            method = getattr(store, name, None)
            if callable(method):
                method(proposal)
                return
        raise TypeError("Proposal store does not expose a save method.")

    def _store_get_required(self, proposal_id: str) -> EvolutionProposal:
        store = self.proposal_store
        for name in ("get_proposal", "get", "load", "fetch"):
            method = getattr(store, name, None)
            if callable(method):
                result = method(str(proposal_id))
                if result is None:
                    raise KeyError(
                        f"Evolution proposal {proposal_id!r} does not exist."
                    )
                return _coerce_proposal_obj(result)
        raise TypeError("Proposal store does not expose a get method.")

    def _store_get_optional(self, proposal_id: str) -> EvolutionProposal | None:
        try:
            return self._store_get_required(proposal_id)
        except KeyError:
            return None

    def _store_list(self) -> list[EvolutionProposal]:
        store = self.proposal_store
        for name in ("list_proposals", "list_all", "list", "all"):
            method = getattr(store, name, None)
            if callable(method):
                try:
                    values = method()
                except TypeError:
                    values = method(None)
                return [_coerce_proposal_obj(v) for v in values or []]
        return []

    def _store_get_cycle(self, cycle_id: str) -> NightlyCycleReport | None:
        store = self.proposal_store
        for name in ("get_cycle", "get_report", "cycle"):
            method = getattr(store, name, None)
            if callable(method):
                result = method(str(cycle_id))
                return None if result is None else _coerce_report_obj(result)
        return None

    def _store_record_cycle(self, report: NightlyCycleReport) -> None:
        store = self.proposal_store
        for name in ("record_cycle", "save_cycle", "put_cycle"):
            method = getattr(store, name, None)
            if callable(method):
                method(report)
                return

    def _completed_report(self, cycle_id: str) -> NightlyCycleReport | None:
        if cycle_id in self._completed_cycles:
            return self._completed_cycles[cycle_id].model_copy(deep=True)
        stored = self._store_get_cycle(cycle_id)
        if stored is not None and stored.status in {"COMPLETED", "BUDGET_EXHAUSTED"}:
            self._completed_cycles[cycle_id] = stored.model_copy(deep=True)
            return stored.model_copy(deep=True)
        return None

    # -- trace loading --------------------------------------------------------

    @staticmethod
    def _coerce_trace(value: Any) -> EpisodicTrace:
        if isinstance(value, EpisodicTrace):
            return value
        if isinstance(value, dict):
            data = dict(value)
            if "trace_id" not in data and data.get("id"):
                data["trace_id"] = data["id"]
            return EpisodicTrace.model_validate(data)
        fields: dict[str, Any] = {}
        for name in (
            "trace_id",
            "timestamp_utc",
            "domain",
            "intent",
            "outcome",
            "tool_calls",
            "latency_ms",
            "tokens_used",
            "lessons",
            "sensitivity",
        ):
            if hasattr(value, name):
                fields[name] = getattr(value, name)
        if "trace_id" not in fields and hasattr(value, "id"):
            fields["trace_id"] = value.id
        if fields:
            return EpisodicTrace.model_validate(fields)
        raise TypeError(f"Cannot coerce trace {type(value).__name__}.")

    def _load_traces(self, cycle_id: str) -> list[EpisodicTrace]:
        source = self.trace_source
        if self._initial_traces is not None:
            raw: Any = list(self._initial_traces)
        elif source is None:
            raw = []
        elif callable(source):
            raw = self._call_with_arity(source, (cycle_id,), ())
        else:
            method = None
            for name in ("list_traces", "get_traces", "fetch_traces", "read_traces"):
                candidate = getattr(source, name, None)
                if callable(candidate):
                    method = candidate
                    break
            if method is not None:
                raw = method()
            else:
                raw = list(source)
        if raw is None:
            return []
        return [self._coerce_trace(item) for item in raw]

    @staticmethod
    def _call_with_arity(
        fn: Any, multi_args: tuple[Any, ...], single_args: tuple[Any, ...]
    ) -> Any:
        try:
            params = [
                param
                for param in inspect.signature(fn).parameters.values()
                if param.kind in (param.POSITIONAL_ONLY, param.POSITIONAL_OR_KEYWORD)
            ]
            arity = len(params)
            required = sum(1 for param in params if param.default is param.empty)
        except (TypeError, ValueError):
            arity, required = 1, 1
            params = []
        if required == 0:
            return fn()
        if arity >= 2 and len(multi_args) >= 2:
            return fn(*multi_args[:2])
        if arity >= 1 and single_args:
            return fn(single_args[0])
        if arity >= 1 and multi_args:
            return fn(multi_args[0])
        return fn()

    # -- consolidation --------------------------------------------------------

    def _default_consolidator(
        self, traces: list[EpisodicTrace]
    ) -> list[dict[str, Any]]:
        groups: dict[tuple[str, str], list[EpisodicTrace]] = {}
        order: list[tuple[str, str]] = []
        for trace in traces:
            key = (trace.domain or "general", trace.intent or "general")
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(trace)
        candidates: list[dict[str, Any]] = []
        for domain, intent in order:
            members = groups[(domain, intent)]
            lessons: list[str] = []
            for trace in members:
                for lesson in trace.lessons or []:
                    text = str(lesson).strip()
                    if text and text not in lessons:
                        lessons.append(text)
            if not lessons:
                lessons = [
                    f"{member.outcome} trace in {domain}: {intent}"
                    for member in members
                ]
            candidates.append(
                {
                    "kind": "memory_consolidation",
                    "title": f"Consolidate {domain} lessons ({len(members)} trace(s))",
                    "summary": "; ".join(lessons)[:1000],
                    "diff_payload": {
                        "lessons": lessons,
                        "operations": [
                            {
                                "op": "add",
                                "target": domain,
                                "content": lesson,
                            }
                            for lesson in lessons
                        ],
                    },
                    "evidence_trace_ids": [m.trace_id for m in members],
                    "risk_tier": 3
                    if any(m.sensitivity == "PRIVATE" for m in members)
                    else 2,
                }
            )
        return candidates

    def _call_consolidator(
        self, traces: list[EpisodicTrace], cycle_id: str
    ) -> list[Any]:
        fn = self.consolidator_fn or self._default_consolidator
        if fn is self._default_consolidator:
            result: Any = fn(traces)
        else:
            result = self._call_with_arity(fn, (traces, cycle_id), (traces,))
        if inspect.isawaitable(result):
            raise TypeError(
                "Async consolidator_fn is not supported (offline sync seam)."
            )
        if result is None:
            return []
        if isinstance(result, (EvolutionProposal, dict, str)):
            return [result]
        return list(result)

    def _normalize_candidate(
        self,
        raw: Any,
        *,
        cycle_id: str,
        filtered: list[EpisodicTrace],
    ) -> EvolutionProposal:
        if isinstance(raw, EvolutionProposal):
            proposal = raw.model_copy(deep=True)
        elif isinstance(raw, dict):
            data = dict(raw)
            if isinstance(data.get("proposal"), dict):
                nested = dict(data["proposal"])
                nested.update({k: v for k, v in data.items() if k != "proposal"})
                data = nested
            if "proposal_id" not in data and data.get("id"):
                data["proposal_id"] = data["id"]
            if "kind" not in data and data.get("type"):
                data["kind"] = data["type"]
            if "diff_payload" not in data:
                for key in ("payload", "diff", "content", "markdown", "body"):
                    if key in data:
                        value = data.pop(key)
                        data["diff_payload"] = (
                            value if isinstance(value, dict) else {"content": value}
                        )
                        break
            if "evidence_trace_ids" not in data:
                for key in ("evidence", "trace_ids", "traces", "source_trace_ids"):
                    if key in data:
                        data["evidence_trace_ids"] = data.pop(key)
                        break
            if "summary" not in data and data.get("description"):
                data["summary"] = data["description"]
            if "title" not in data and data.get("name"):
                data["title"] = data["name"]
            known = {
                "proposal_id",
                "cycle_id",
                "kind",
                "title",
                "summary",
                "diff_payload",
                "evidence_trace_ids",
                "eval_report",
                "risk_tier",
                "status",
                "content_sha256",
            }
            proposal = EvolutionProposal(
                **{key: value for key, value in data.items() if key in known}
            )
        elif isinstance(raw, str):
            proposal = EvolutionProposal(
                title=raw.strip().splitlines()[0][:160] if raw.strip() else "",
                summary=raw.strip(),
                diff_payload={"content": raw},
            )
        else:
            proposal = _coerce_proposal_obj(raw)
        proposal.cycle_id = cycle_id
        proposal.status = "PENDING_OWNER_APPROVAL"
        proposal.reviewed_by = ""
        proposal.review_reason = ""
        proposal.reviewed_at = None
        proposal.content_sha256 = ""
        if not proposal.evidence_trace_ids:
            proposal.evidence_trace_ids = [t.trace_id for t in filtered]
        seen: set[str] = set()
        deduped: list[str] = []
        for trace_id in proposal.evidence_trace_ids:
            text = str(trace_id)
            if text not in seen:
                seen.add(text)
                deduped.append(text)
        proposal.evidence_trace_ids = deduped
        if not str(proposal.title or "").strip():
            proposal.title = f"{proposal.kind} proposal ({cycle_id})"
        if not str(proposal.summary or "").strip():
            proposal.summary = proposal.title
        if proposal.risk_tier not in (2, 3):
            proposal.risk_tier = 3
        return proposal

    # -- cycle execution --------------------------------------------------------

    def run_cycle(
        self, cycle_id: str | None = None, **kwargs: Any
    ) -> NightlyCycleReport:
        if cycle_id is None:
            cycle_id = kwargs.pop("cycle", None) or kwargs.pop("id", None)
        if kwargs:
            raise TypeError(f"Unexpected run_cycle arguments: {sorted(kwargs)}")
        started_at = _utcnow()
        start_mono = float(self._monotonic())
        resolved_cycle = str(cycle_id or "").strip() or (
            f"nightly-{started_at.strftime('%Y%m%d')}-{uuid4().hex[:8]}"
        )

        existing = self._completed_report(resolved_cycle)
        if existing is not None:
            replay = existing.model_copy(deep=True)
            replay.proposals_created = 0
            replay.proposals_blocked_by_eval = 0
            note = "idempotent_rerun: cycle already processed; no duplicates created"
            if note not in replay.errors:
                replay.errors.append(note)
            return replay

        report = NightlyCycleReport(
            cycle_id=resolved_cycle, started_at=started_at, status="RUNNING"
        )

        def elapsed() -> float:
            return float(self._monotonic()) - start_mono

        try:
            if self.max_runtime_seconds <= 0:
                report.budget_exhausted = True
                report.status = "BUDGET_EXHAUSTED"
                report.errors.append("runtime budget exhausted before consolidation")
                report.finished_at = _utcnow()
                self._record_completed(report)
                return report.model_copy(deep=True)

            all_traces = self._load_traces(resolved_cycle)
            secret_ids = {
                trace.trace_id for trace in all_traces if trace.sensitivity == "SECRET"
            }
            filtered: list[EpisodicTrace] = []
            examined: list[EpisodicTrace] = []
            for trace in all_traces:
                if elapsed() > self.max_runtime_seconds:
                    report.budget_exhausted = True
                    break
                if (
                    len(filtered) >= self.max_traces_per_cycle
                    and trace.sensitivity != "SECRET"
                ):
                    report.budget_exhausted = True
                    break
                report.traces_scanned += 1
                examined.append(trace)
                if trace.sensitivity == "SECRET":
                    report.traces_skipped_sensitive += 1
                    continue
                filtered.append(trace)

            candidates: list[Any] = []
            if not report.budget_exhausted or elapsed() <= self.max_runtime_seconds:
                if elapsed() > self.max_runtime_seconds:
                    report.budget_exhausted = True
                else:
                    candidates = self._call_consolidator(filtered, resolved_cycle)
            if elapsed() > self.max_runtime_seconds:
                report.budget_exhausted = True
                candidates = []

            for raw in candidates:
                if elapsed() > self.max_runtime_seconds:
                    report.budget_exhausted = True
                    break
                if report.proposals_created >= self.max_proposals_per_cycle:
                    report.budget_exhausted = True
                    break
                try:
                    proposal = self._normalize_candidate(
                        raw, cycle_id=resolved_cycle, filtered=filtered
                    )
                except Exception as exc:
                    report.proposals_blocked_by_eval += 1
                    report.errors.append(
                        f"candidate_normalization_failed:{type(exc).__name__}:{exc}"[
                            :500
                        ]
                    )
                    continue
                if set(proposal.evidence_trace_ids) & secret_ids:
                    report.proposals_blocked_by_eval += 1
                    report.errors.append("blocked_secret_evidence_reference")
                    continue
                if not str(proposal.proposal_id or "").strip():
                    proposal.proposal_id = f"prop-{uuid4().hex[:12]}"
                if self._store_get_optional(proposal.proposal_id) is not None:
                    continue
                try:
                    eval_report = self.eval_gate.evaluate(proposal, examined)
                except Exception as exc:
                    report.proposals_blocked_by_eval += 1
                    report.errors.append(
                        f"eval_gate_failed:{type(exc).__name__}:{exc}"[:500]
                    )
                    continue
                proposal.eval_report = eval_report
                if not eval_report.passed:
                    report.proposals_blocked_by_eval += 1
                    continue
                proposal.status = "PENDING_OWNER_APPROVAL"
                proposal.content_sha256 = proposal.compute_content_sha256()
                self._store_save(proposal)
                report.proposals_created += 1

            report.status = (
                "BUDGET_EXHAUSTED" if report.budget_exhausted else "COMPLETED"
            )
        except Exception as exc:
            report.status = "FAILED"
            report.errors.append(f"{type(exc).__name__}:{exc}"[:500])
            report.finished_at = _utcnow()
            return report.model_copy(deep=True)

        report.finished_at = _utcnow()
        self._record_completed(report)
        return report.model_copy(deep=True)

    def _record_completed(self, report: NightlyCycleReport) -> None:
        self._completed_cycles[str(report.cycle_id)] = report.model_copy(deep=True)
        try:
            self._store_record_cycle(report)
        except Exception as exc:
            report.errors.append(
                f"cycle_ledger_persist_failed:{type(exc).__name__}:{exc}"[:500]
            )

    run_nightly_cycle = run_cycle
    run = run_cycle
    __call__ = run_cycle

    # -- owner review (strict HITL) -------------------------------------------

    def get_proposal(self, proposal_id: str) -> EvolutionProposal:
        return self._store_get_required(proposal_id)

    def list_proposals(self, status: str | None = None) -> list[EvolutionProposal]:
        values = self._store_list()
        if status:
            wanted = str(status).strip().upper()
            values = [item for item in values if item.status == wanted]
        return values

    def pending_proposals(self) -> list[EvolutionProposal]:
        return self.list_proposals("PENDING_OWNER_APPROVAL")

    def proposals_for_cycle(self, cycle_id: str) -> list[EvolutionProposal]:
        return [
            item for item in self._store_list() if str(item.cycle_id) == str(cycle_id)
        ]

    @staticmethod
    def _validate_owner(owner_id: Any, reason: Any) -> tuple[str, str]:
        owner = str(owner_id or "").strip()
        text_reason = str(reason or "").strip()
        if not owner:
            raise ValueError("Explicit owner_id is required.")
        if not text_reason:
            raise ValueError("Explicit review reason is required.")
        return owner, text_reason

    def approve_proposal(
        self,
        proposal_id: str,
        owner_id: Any = None,
        reason: Any = "",
        expected_sha256: str | None = None,
        **kwargs: Any,
    ) -> EvolutionProposal:
        if owner_id is None:
            owner_id = kwargs.pop("reviewer", None) or kwargs.pop("owner", None)
        if kwargs:
            raise TypeError(f"Unexpected approve_proposal arguments: {sorted(kwargs)}")
        owner, text_reason = self._validate_owner(owner_id, reason)
        proposal = self._store_get_required(proposal_id)
        if proposal.status != "PENDING_OWNER_APPROVAL":
            raise ValueError(
                f"Evolution proposal '{proposal_id}' is {proposal.status}, not pending."
            )
        computed = proposal.compute_content_sha256()
        stored = str(proposal.content_sha256 or "").strip().lower()
        if not stored or stored != computed:
            raise ProposalTamperError(
                f"content_sha256 mismatch for proposal '{proposal_id}': "
                "stored payload does not match its hash (tampering suspected)."
            )
        if expected_sha256 is not None and str(expected_sha256).strip():
            if str(expected_sha256).strip().lower() != computed:
                raise ProposalTamperError(
                    f"expected_sha256 mismatch for proposal '{proposal_id}': "
                    "owner-reviewed hash does not match stored content."
                )
        proposal.status = "APPROVED"
        proposal.reviewed_by = owner
        proposal.review_reason = text_reason
        proposal.reviewed_at = _utcnow()
        self._store_save(proposal)
        return proposal

    approve = approve_proposal

    def reject_proposal(
        self,
        proposal_id: str,
        owner_id: Any = None,
        reason: Any = "",
        **kwargs: Any,
    ) -> EvolutionProposal:
        if owner_id is None:
            owner_id = kwargs.pop("reviewer", None) or kwargs.pop("owner", None)
        if kwargs:
            raise TypeError(f"Unexpected reject_proposal arguments: {sorted(kwargs)}")
        owner, text_reason = self._validate_owner(owner_id, reason)
        proposal = self._store_get_required(proposal_id)
        if proposal.status != "PENDING_OWNER_APPROVAL":
            raise ValueError(
                f"Evolution proposal '{proposal_id}' is {proposal.status}, not pending."
            )
        proposal.status = "REJECTED"
        proposal.reviewed_by = owner
        proposal.review_reason = text_reason
        proposal.reviewed_at = _utcnow()
        self._store_save(proposal)
        return proposal

    reject = reject_proposal


__all__ = [
    "FileProposalStore",
    "InMemoryProposalStore",
    "NightlyEvolutionPipeline",
    "ProposalTamperError",
]
