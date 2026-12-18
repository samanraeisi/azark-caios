"""Incremental Playbook Delta Optimizer — ACE / GEPA pattern (v1.5).

Evolves playbooks/prompts through bounded, human-readable atomic deltas
(NEVER full-file rewrite, which prevents Context Collapse).

  * propose_delta(failure_traces, current_playbook) emits atomic
    additions/refinements targeted at specific anchors.
  * evaluate_paired_regression(baseline_score, candidate_score) enforces
    strict non-regression: any regression on any scenario, or zero net
    improvement, causes automatic rejection.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping


@dataclass
class DeltaOperation:
    """One atomic edit operation targeting a specific anchor in the playbook."""

    op: str  # "add" | "refine" | "remove"
    target: str  # section/anchor identifier
    anchor: str  # human-readable location hint (e.g. function name, line range)
    content: str  # the incremental addition/refinement text
    rationale: str = ""

    def is_full_file_rewrite(self, current_playbook: str) -> bool:
        """True if this operation would replace the entire playbook."""
        return self.op == "replace" or self.content.strip() == current_playbook.strip()


@dataclass
class PlaybookDelta:
    """A bounded, human-readable atomic delta over a playbook."""

    delta_id: str
    operations: list[DeltaOperation] = field(default_factory=list)
    rationale: str = ""
    is_full_rewrite: bool = False

    def add_operation(self, op: DeltaOperation, current_playbook: str) -> None:
        if op.is_full_file_rewrite(current_playbook):
            self.is_full_rewrite = True
        self.operations.append(op)


@dataclass
class PairedVerdict:
    """Result of a paired baseline vs candidate regression evaluation."""

    accepted: bool
    reason: str
    regressed_scenarios: list[str] = field(default_factory=list)
    net_delta: float = 0.0


class PlaybookDeltaOptimizer:
    """Produces and validates incremental playbook deltas under ACE/GEPA."""

    def propose_delta(
        self,
        failure_traces: list[str],
        current_playbook: str,
        *,
        max_operations: int = 8,
    ) -> PlaybookDelta:
        """Propose bounded atomic refinements keyed to failure traces.

        Each operation targets a specific anchor (section/line range) and is
        strictly additive/refinement — never a full-file rewrite.
        """
        delta = PlaybookDelta(delta_id=self._delta_id(failure_traces, current_playbook))
        traces = list(failure_traces or [])
        budget = max(1, int(max_operations))
        for idx, trace in enumerate(traces[:budget]):
            anchor = self._extract_anchor(trace)
            op = DeltaOperation(
                op="refine",
                target=f"trace-{idx}",
                anchor=anchor,
                content=trace.strip(),
                rationale="Address failure trace via targeted refinement.",
            )
            delta.add_operation(op, current_playbook)
        if delta.is_full_rewrite:
            delta.operations = []
            delta.is_full_rewrite = True
            delta.rationale = "Rejected: proposed delta was a full-file rewrite."
        else:
            delta.rationale = (
                f"{len(delta.operations)} atomic refinement(s) derived from "
                f"{len(traces)} failure trace(s)."
            )
        return delta

    def apply_delta(self, current_playbook: str, delta: PlaybookDelta) -> str:
        """Apply a bounded delta to a playbook (append refinements as sections).

        Full-rewrite deltas are rejected fail-closed.
        """
        if delta.is_full_rewrite:
            raise ValueError("Refusing to apply a full-file rewrite delta.")
        parts = [current_playbook.rstrip(), ""]
        for op in delta.operations:
            parts.append(f"# Delta refinement: {op.anchor}")
            parts.append(op.content.strip())
            parts.append("")
        return "\n".join(parts).strip() + "\n"

    def evaluate_paired_regression(
        self,
        baseline_score: Mapping[str, float] | float,
        candidate_score: Mapping[str, float] | float,
    ) -> PairedVerdict:
        """Strict non-regression paired evaluation.

        Accepts only if the candidate is >= baseline on every scenario and
        shows strictly positive net improvement on at least one scenario.
        Any regression on any scenario, or zero net improvement, rejects.
        """
        baseline = self._as_map(baseline_score)
        candidate = self._as_map(candidate_score)

        scenarios = set(baseline) | set(candidate)
        regressed: list[str] = []
        net_delta = 0.0
        improved = False

        for scen in sorted(scenarios):
            b = baseline.get(scen, 0.0)
            c = candidate.get(scen, 0.0)
            delta = c - b
            net_delta += delta
            if delta < 0:
                regressed.append(scen)
            elif delta > 0:
                improved = True

        if regressed:
            return PairedVerdict(
                accepted=False,
                reason="Regression detected on scenarios: " + ", ".join(regressed),
                regressed_scenarios=regressed,
                net_delta=net_delta,
            )
        if not improved and net_delta <= 0:
            return PairedVerdict(
                accepted=False,
                reason="Zero net improvement; candidate is not strictly better.",
                regressed_scenarios=[],
                net_delta=net_delta,
            )
        return PairedVerdict(
            accepted=True,
            reason="No regression; strict net improvement confirmed.",
            regressed_scenarios=[],
            net_delta=net_delta,
        )

    @staticmethod
    def _as_map(score: Mapping[str, float] | float) -> dict[str, float]:
        if isinstance(score, dict):
            return {str(k): float(v) for k, v in score.items()}
        return {"overall": float(score)}

    @staticmethod
    def _extract_anchor(trace: str) -> str:
        import re

        trace = (trace or "").strip()
        m = re.search(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*[:(]", trace)
        if m:
            return m.group(1)
        return trace.splitlines()[0][:60] if trace else "trace"

    @staticmethod
    def _delta_id(failure_traces: list[str], current_playbook: str) -> str:
        import hashlib

        payload = "\n".join(failure_traces) + "\n---\n" + current_playbook
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
