"""Fail-closed, human-gated frontend redesign orchestration."""

from .models import (
    AGUIEvent,
    HITLReviewPacket,
    RedesignRun,
    RedesignRunStatus,
    RedesignStage,
    RedesignTaskSpec,
    VerificationResult,
)
from .pipeline import FrontendRedesignOrchestrator, ReadOnlyDiscoveryContext
from .worktree_manager import WorktreeHandle, WorktreeManager

__all__ = [
    "AGUIEvent",
    "FrontendRedesignOrchestrator",
    "HITLReviewPacket",
    "ReadOnlyDiscoveryContext",
    "RedesignRun",
    "RedesignRunStatus",
    "RedesignStage",
    "RedesignTaskSpec",
    "VerificationResult",
    "WorktreeHandle",
    "WorktreeManager",
]
