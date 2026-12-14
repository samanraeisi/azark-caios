"""
Canonical execution contracts for ATLAS Tabular AutoML workflows inside AZARK OS.
Designed to attach directly to Nexus Task/Workflow, ToolRegistry, ResourceGovernor,
and ControlledMemoryPromoter without introducing parallel subsystems.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator

# Standardized event types compatible with AzarkEvent(type=...)
ATLAS_EVENT_STARTED = "atlas.experiment.started"
ATLAS_EVENT_PROFILED = "atlas.dataset.profiled"
ATLAS_EVENT_COMPLETED = "atlas.experiment.completed"
ATLAS_EVENT_FAILED = "atlas.experiment.failed"

_EXPERIMENT_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{3,64}$")

# Conservative hardware & foundation-model bounds for local workstation baseline
TABPFN_MAX_ROWS = 10_000
TABPFN_MAX_FEATURES = 500
TABPFN_MAX_CLASSES = 10


class TabularProblemType(str, Enum):
    AUTO = "auto"
    BINARY = "binary"
    MULTICLASS = "multiclass"
    REGRESSION = "regression"


class AtlasEngineMode(str, Enum):
    AUTOGLUON_CPU = "autogluon_cpu"
    AUTOGLUON_TABPFN_HYBRID = "autogluon_tabpfn_hybrid"
    TABPFN_FAST = "tabpfn_fast"


class AtlasExperimentStatus(str, Enum):
    QUEUED = "QUEUED"
    PROFILING = "PROFILING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    REJECTED_RESOURCE = "REJECTED_RESOURCE"
    REJECTED_POLICY = "REJECTED_POLICY"


class TabularDatasetProfile(BaseModel):
    """Deterministic read-only profile of a workspace tabular dataset."""

    dataset_path: str
    sha256: str
    file_size_bytes: int
    row_count: int
    column_count: int
    columns: List[str] = Field(default_factory=list)
    numeric_columns: List[str] = Field(default_factory=list)
    categorical_columns: List[str] = Field(default_factory=list)
    missing_cell_ratio: float = 0.0
    target_column: Optional[str] = None
    target_unique_count: Optional[int] = None
    inferred_problem_type: TabularProblemType = TabularProblemType.AUTO
    tabpfn_eligible: bool = False
    tabpfn_ineligibility_reasons: List[str] = Field(default_factory=list)


class AtlasExperimentSpec(BaseModel):
    """Typed execution specification submitted to the isolated tabular sandbox."""

    experiment_id: str = Field(default_factory=lambda: f"atlas-{uuid4().hex[:10]}")
    dataset_path: str
    target_column: str
    problem_type: TabularProblemType = TabularProblemType.AUTO
    eval_metric: Optional[str] = None
    presets: str = Field(default="medium_quality", description="AutoGluon preset name.")
    time_limit_seconds: int = Field(default=60, ge=10, le=1800)
    engine_mode: AtlasEngineMode = AtlasEngineMode.AUTOGLUON_CPU
    max_ram_mib: int = Field(default=4096, ge=1024, le=12288)
    cpu_limit: float = Field(default=4.0, ge=1.0, le=16.0)
    allow_gpu: bool = False
    tabpfn_license_acknowledged: bool = False
    random_seed: int = 42

    @field_validator("experiment_id")
    @classmethod
    def _validate_experiment_id(cls, v: str) -> str:
        if not _EXPERIMENT_ID_RE.match(v):
            raise ValueError(
                "experiment_id must match ^[a-zA-Z0-9_-]{3,64}$ to guarantee safe artifact paths."
            )
        return v


class ModelLeaderboardEntry(BaseModel):
    """Single evaluated candidate model from AutoGluon or TabPFN adapter."""

    model_name: str
    engine: str = "autogluon"
    score_val: Optional[float] = None
    pred_time_val: Optional[float] = None
    fit_time: Optional[float] = None
    stack_level: Optional[int] = None


class AtlasExperimentResult(BaseModel):
    """Authoritative, evidence-backed result artifact of an ATLAS experiment."""

    experiment_id: str
    status: AtlasExperimentStatus
    engine_mode: AtlasEngineMode
    dataset_profile: Optional[TabularDatasetProfile] = None
    best_model: Optional[str] = None
    best_score: Optional[float] = None
    eval_metric: Optional[str] = None
    leaderboard: List[ModelLeaderboardEntry] = Field(default_factory=list)
    artifact_dir: Optional[str] = None
    manifest_path: Optional[str] = None
    execution_seconds: float = 0.0
    hardware_snapshot: Dict[str, Any] = Field(default_factory=dict)
    error_message: Optional[str] = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
