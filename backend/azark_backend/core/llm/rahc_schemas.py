"""
Data contracts and decision schemas for AZARK RAHC
(Resource-Aware Hierarchical Cascade).
Enforces semantic separation between TaskImpact (cognitive) and ActionRisk (execution).
"""

from enum import Enum
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4
from pydantic import BaseModel, ConfigDict, Field


class CognitiveComplexity(str, Enum):
    """Axis 1: Required reasoning and task decomposition depth."""
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class TaskImpact(str, Enum):
    """Cognitive and domain loss magnitude if analytical reasoning is erroneous."""
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class ActionRisk(str, Enum):
    """Axis 2: Direct blast radius and physical execution risk of tool actions."""
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


# Backward compatibility alias
DecisionRisk = ActionRisk


class ResourceState(str, Enum):
    """Axis 3: Real-time hardware status evaluated by Resource Governor."""
    AVAILABLE = "AVAILABLE"
    CONSTRAINED = "CONSTRAINED"
    UNAVAILABLE = "UNAVAILABLE"


class OperationalPath(str, Enum):
    """Canonical execution routes in AZARK RAHC."""
    D0_DETERMINISTIC = "D0"  # Direct execution of authorized capabilities without LLM
    D1_FAST_SINGLE = "D1"    # Single-pass Fast Planner (Ollama 3B)
    D2_FAST_MULTI = "D2"     # Multi-step Fast Planner + isolated tools
    D2_5_LOCAL_DEEP = "D2.5" # Hybrid local Deep Reasoning (Ollama 9B)
    D3_DEEP_WORKER = "D3"    # Escalated deep analytical reasoning via AirLLM 27B


class HardwareSnapshot(BaseModel):
    """Hardware telemetry snapshot captured before routing."""
    model_config = ConfigDict(frozen=True)

    vram_used_mib: int = Field(..., ge=0, description="Current GPU memory used in MiB")
    vram_free_mib: int = Field(..., ge=0, description="Current GPU memory free in MiB")
    ram_available_mib: int = Field(..., ge=0, description="Available host/WSL RAM in MiB")
    swap_used_mib: int = Field(..., ge=0, description="Current swap used in MiB")
    gpu_lease_locked: bool = Field(False, description="True if GPU is currently leased exclusively")
    ollama_evictable_vram_mib: int = Field(0, ge=0, description="VRAM reclaimable by evicting idle Ollama models")
    zram_swap_used_mib: int = Field(0, ge=0, description="Compressed in-RAM zram swap used in MiB")
    disk_swap_used_mib: Optional[int] = Field(None, ge=0, description="Disk-backed swap used in MiB (None if unmeasured)")


class RAHCDecisionEvaluation(BaseModel):
    """
    Audit record for 3-axis profiling and EV_deep score evaluation.
    Preserves backward compatibility while decoupling cognitive impact from action risk.
    """
    task_id: UUID = Field(default_factory=uuid4)
    complexity: CognitiveComplexity
    risk: ActionRisk = Field(default=ActionRisk.LOW, description="Direct tool execution risk")
    task_impact: TaskImpact = Field(default=TaskImpact.LOW, description="Analytical loss magnitude")
    resource_state: ResourceState
    prob_small_failure: float = Field(..., ge=0.0, le=1.0, description="P(failure_small | x)")
    loss_on_failure: float = Field(..., ge=0.0, description="L_failure penalty weight")
    estimated_delta_time_sec: float = Field(..., ge=0.0, description="Expected extra latency for Deep Worker")
    resource_cost: float = Field(..., ge=0.0, description="Normalized RAM/VRAM resource cost")
    queue_cost: float = Field(0.0, ge=0.0, description="Contention cost for waiting jobs")
    ev_deep_score: float = Field(..., description="Expected value score for escalation")
    threshold_theta: float = Field(..., description="Decision threshold theta")
    selected_path: OperationalPath
    requires_policy_approval: bool = Field(
        False, description="True when ActionRisk is MEDIUM, HIGH, or CRITICAL"
    )


class RoutingResult(BaseModel):
    """
    Structured outcome of RAHC routing decision and optional execution.
    Never equates router decision with tool execution permission.
    """
    model_config = ConfigDict(extra="forbid")

    selected_route: OperationalPath
    task_complexity: CognitiveComplexity
    task_impact: TaskImpact
    action_risk: ActionRisk
    decision_rationale: str
    resource_constraints: ResourceState
    requires_human_approval: bool
    ev_score: float
    decision_evaluation: Optional[RAHCDecisionEvaluation] = None
    response: Optional[str] = None
    provider_used: Optional[str] = None
    telemetry: Dict[str, Any] = Field(default_factory=dict)
    error: Optional[str] = None


class ContextSnippet(BaseModel):
    """Distilled, read-only source evidence sent to the Deep Worker."""
    source_path: str = Field(..., description="Relative file path or authoritative source identifier")
    line_range: Optional[str] = Field(None, description="Line range e.g. '10-45'")
    content: str = Field(..., description="Distilled source snippet text")


class DeepTaskRequest(BaseModel):
    """
    Input contract sent from NEXUS/HERMES to the AirLLM Deep Worker.
    The Deep Worker has zero tool execution authority.
    """
    model_config = ConfigDict(extra="forbid")

    task_id: UUID = Field(default_factory=uuid4)
    objective: str = Field(..., min_length=5, description="Analytical or architectural problem statement")
    constraints: List[str] = Field(
        default_factory=lambda: [
            "No direct tool or shell execution",
            "Use provided source evidence only",
        ]
    )
    context_snippets: List[ContextSnippet] = Field(default_factory=list)
    assumptions: List[str] = Field(default_factory=list)
    output_schema: str = Field(default="DeepTaskResult", frozen=True)
    max_input_tokens: int = Field(default=2048, ge=128, le=8192)
    max_new_tokens: int = Field(default=512, ge=64, le=4096)


class DeepTaskResult(BaseModel):
    """
    Output contract returned by the AirLLM Deep Worker to HERMES Verifier.
    """
    model_config = ConfigDict(extra="forbid")

    task_id: UUID
    status: str = Field(..., pattern="^(completed|failed|partial)$")
    analysis_summary: str = Field(..., description="Concise synthesis of the solution or analysis")
    findings: List[str] = Field(default_factory=list, description="Key technical or analytical findings")
    supporting_evidence: List[str] = Field(
        default_factory=list, description="References to input context snippets"
    )
    uncertainties: List[str] = Field(
        default_factory=list, description="Unverified assumptions or missing details"
    )
    recommendations: List[str] = Field(
        default_factory=list, description="Actionable recommendations for Fast Planner"
    )
    confidence_estimate: float = Field(
        default=0.0, ge=0.0, le=1.0, description="Diagnostic confidence estimate"
    )
    warnings: List[str] = Field(default_factory=list)
