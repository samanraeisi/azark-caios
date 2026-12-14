"""
RoadMap Operator Lite & Boost package (AZK-R8 / AZK-R9).
Uses PEP 562 lazy attribute exports to prevent circular imports when submodules
(such as decision_engine) are imported by core.memory.context_resolver.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from core.operator.boost_coordinator import BoostExecutionCoordinator
    from core.operator.journal import OperatorTaskJournal, PostgresTaskJournalStore
    from core.operator.models import (
        BoostExecutionReport,
        BoostHandoffPackage,
        BoostRecommendation,
        KnowledgeUnderstanding,
        ObservationSnapshot,
        OperatorTaskRecord,
        OperatorTaskState,
        ProposedActionStep,
        ProposedTaskPlan,
        ValidatedActionStep,
        ValidatedTaskPlan,
        VerificationReport,
    )
    from core.operator.orchestrator import RoadMapOperator

_EXPORT_MAP = {
    "BoostExecutionCoordinator": "core.operator.boost_coordinator",
    "OperatorTaskJournal": "core.operator.journal",
    "PostgresTaskJournalStore": "core.operator.journal",
    "BoostExecutionReport": "core.operator.models",
    "BoostHandoffPackage": "core.operator.models",
    "BoostRecommendation": "core.operator.models",
    "KnowledgeUnderstanding": "core.operator.models",
    "ObservationSnapshot": "core.operator.models",
    "OperatorTaskRecord": "core.operator.models",
    "OperatorTaskState": "core.operator.models",
    "ProposedActionStep": "core.operator.models",
    "ProposedTaskPlan": "core.operator.models",
    "ValidatedActionStep": "core.operator.models",
    "ValidatedTaskPlan": "core.operator.models",
    "VerificationReport": "core.operator.models",
    "RoadMapOperator": "core.operator.orchestrator",
}

__all__ = list(_EXPORT_MAP.keys())


def __getattr__(name: str) -> Any:
    module_path = _EXPORT_MAP.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(module_path)
    value = getattr(module, name)
    globals()[name] = value
    return value
