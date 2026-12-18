"""Local teacher-trace collection and distillation infrastructure."""

from .collector import RejectionSampler, TraceCollector
from .edge_4b_factory import (
    Edge4BBaseProfile,
    Edge4BExportPlan,
    Edge4BFactory,
    EvalGateResult,
    EvaluationMetrics,
    PromotionDecision,
    Stage1Readiness,
    TrainingJobManifest,
    UnslothQLoRAConfig,
    build_export_plan,
    build_qlora_config,
    build_training_manifest,
    canonical_base_profile,
    evaluate_non_regression,
    generate_ollama_modelfile,
    prepare_stage1_dataset,
    render_training_script,
)
from .harvester import TeacherHarvester
from .schemas import DistillationDomain, DistillationTrace
from .store import DistillationStore

__all__ = [
    "DistillationDomain",
    "DistillationStore",
    "DistillationTrace",
    "Edge4BBaseProfile",
    "Edge4BExportPlan",
    "Edge4BFactory",
    "EvalGateResult",
    "EvaluationMetrics",
    "PromotionDecision",
    "RejectionSampler",
    "Stage1Readiness",
    "TeacherHarvester",
    "TraceCollector",
    "TrainingJobManifest",
    "UnslothQLoRAConfig",
    "build_export_plan",
    "build_qlora_config",
    "build_training_manifest",
    "canonical_base_profile",
    "evaluate_non_regression",
    "generate_ollama_modelfile",
    "prepare_stage1_dataset",
    "render_training_script",
]
