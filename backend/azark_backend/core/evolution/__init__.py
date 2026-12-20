"""AZARK nightly evolution packages.

Includes the legacy v1.5 isolated worktree pipeline (``sleep_gate``,
``evaluator_pin``, ``nightly_pipeline``, ``playbook_delta`` — see those
submodules directly; ``nightly_pipeline.EvolutionProposal`` is the legacy
architect proposal) and the Phase-3 nightly consolidation engine in
``models`` / ``evaluator`` / ``pipeline``.

Phase-3 invariant: nightly cycles never mutate live skills, playbooks,
or system prompts.  Passing candidates are hashed and persisted strictly
as ``PENDING_OWNER_APPROVAL`` for explicit owner review.
"""

from __future__ import annotations

from .evaluator import EvalReport, EvolutionEvalGate
from .models import (
    EpisodicTrace,
    EvolutionProposal,
    NightlyCycleReport,
    ProposalTamperError,
)
from .pipeline import (
    FileProposalStore,
    InMemoryProposalStore,
    NightlyEvolutionPipeline,
)

__all__ = [
    # Legacy v1.5 submodules (importable as ``core.evolution.<name>``).
    "sleep_gate",
    "evaluator_pin",
    "nightly_pipeline",
    "playbook_delta",
    # Phase-3 nightly consolidation engine.
    "EpisodicTrace",
    "EvalReport",
    "EvolutionEvalGate",
    "EvolutionProposal",
    "FileProposalStore",
    "InMemoryProposalStore",
    "NightlyCycleReport",
    "NightlyEvolutionPipeline",
    "ProposalTamperError",
]
