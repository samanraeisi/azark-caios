"""Typed task, verification, HITL, and AG-UI event models."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
from typing import Annotated, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RedesignStage(str, Enum):
    ISOLATE = "isolate"
    DISCOVERY = "discovery"
    OPENSPEC_DESIGN = "openspec_design"
    SKILL_COMPILATION = "skill_compilation"
    CONTRACT_LOCK = "contract_lock"
    SLICE_REDESIGN = "slice_redesign"
    VERIFICATION = "verification"
    HITL_GATE = "hitl_gate"


class RedesignRunStatus(str, Enum):
    RUNNING = "RUNNING"
    PENDING_OWNER_APPROVAL = "PENDING_OWNER_APPROVAL"
    APPROVED = "APPROVED"
    BLOCKED = "BLOCKED"
    ABORTED = "ABORTED"
    ROLLED_BACK = "ROLLED_BACK"


class ScreenshotMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    available: bool = False
    asset_id: str = ""
    sha256: str = ""
    viewport_width: int | None = Field(default=None, ge=1)
    viewport_height: int | None = Field(default=None, ge=1)
    captured_at: datetime | None = None


class RedesignTaskSpec(BaseModel):
    """OpenSpec delta and bounded domain-slice inputs."""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(default_factory=lambda: uuid4().hex)
    domain_slice: str = Field(min_length=1, max_length=160)
    proposal: str = Field(min_length=1, max_length=12000)
    design: str = Field(min_length=1, max_length=12000)
    tasks: list[str] = Field(min_length=1, max_length=32)
    base_ref: str = "HEAD"
    props_contracts: dict[str, str] = Field(default_factory=dict)
    logic_contracts: dict[str, str] = Field(default_factory=dict)
    baseline_wcag_violations: int = Field(default=0, ge=0)
    before_screenshot: ScreenshotMetadata | None = None

    @field_validator("tasks")
    @classmethod
    def tasks_must_not_be_blank(cls, value: list[str]) -> list[str]:
        if any(not task.strip() for task in value):
            raise ValueError("Redesign tasks must not be blank.")
        return value


class WcagViolation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_id: str = Field(min_length=1)
    impact: Literal["minor", "moderate", "serious", "critical"]
    description: str
    target: list[str] = Field(default_factory=list)


class VLMFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: Literal["P0", "P1", "P2"]
    finding: str = Field(min_length=1)
    target: str = ""


class VerificationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tsc_passed: bool
    axe_core_ran: bool = False
    axe_violations: list[WcagViolation] = Field(default_factory=list)
    vlm_critique_ran: bool = False
    wcag_standard: Literal["WCAG 2.2 AA"] = "WCAG 2.2 AA"
    lcp_ms: float | None = Field(default=None, ge=0.0)
    cls: float | None = Field(default=None, ge=0.0)
    vlm_findings: list[VLMFinding] = Field(default_factory=list)
    iteration: int = Field(default=1, ge=1, le=3)
    before_screenshot: ScreenshotMetadata | None = None
    after_screenshot: ScreenshotMetadata | None = None

    @property
    def passed(self) -> bool:
        return (
            self.tsc_passed
            and self.axe_core_ran
            and self.vlm_critique_ran
            and not self.axe_violations
            and not any(item.severity in {"P0", "P1"} for item in self.vlm_findings)
        )


class WCAGDelta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    baseline_violations: int = Field(ge=0)
    after_violations: int = Field(ge=0)
    delta: int


class HITLReviewPacket(BaseModel):
    model_config = ConfigDict(extra="forbid")

    packet_id: str = Field(default_factory=lambda: uuid4().hex)
    task_id: str
    review_level: Literal[2] = 2
    status: Literal["PENDING_OWNER_APPROVAL", "APPROVED", "REJECTED", "ROLLED_BACK"]
    before_screenshot: ScreenshotMetadata
    after_screenshot: ScreenshotMetadata
    raw_code_diff_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    wcag_delta: WCAGDelta
    vlm_critique_findings: list[VLMFinding] = Field(default_factory=list)
    atomic_rollback_handle: str = Field(min_length=1)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class StepStartedPayload(BaseModel):
    stage: RedesignStage
    detail: str = ""


class ToolCallStartPayload(BaseModel):
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class StateDeltaPayload(BaseModel):
    state_path: str
    value: Any


class HITLReadyPayload(BaseModel):
    packet_id: str
    status: Literal["PENDING_OWNER_APPROVAL"]


class _AGUIBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class StepStartedEvent(_AGUIBase):
    type: Literal["STEP_STARTED"] = "STEP_STARTED"
    payload: StepStartedPayload


class ToolCallStartEvent(_AGUIBase):
    type: Literal["TOOL_CALL_START"] = "TOOL_CALL_START"
    payload: ToolCallStartPayload


class StateDeltaEvent(_AGUIBase):
    type: Literal["STATE_DELTA"] = "STATE_DELTA"
    payload: StateDeltaPayload


class HITLReviewReadyEvent(_AGUIBase):
    type: Literal["HITL_REVIEW_READY"] = "HITL_REVIEW_READY"
    payload: HITLReadyPayload


AGUIEvent = Annotated[
    StepStartedEvent | ToolCallStartEvent | StateDeltaEvent | HITLReviewReadyEvent,
    Field(discriminator="type"),
]


class RedesignRun(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    run_id: str
    task: RedesignTaskSpec
    status: RedesignRunStatus = RedesignRunStatus.RUNNING
    stage: RedesignStage = RedesignStage.ISOLATE
    events: list[AGUIEvent] = Field(default_factory=list)
    review_packet: HITLReviewPacket | None = None
    verification_results: list[VerificationResult] = Field(default_factory=list)
    worktree_id: str | None = None
    worktree_path: str | None = None
    single_writer_trace: list[str] = Field(default_factory=list)
    locked_props_sha256: str = ""
    diff_sha256: str = ""
    failure_reason: str = ""
    discovery: dict[str, Any] = Field(default_factory=dict)
    compiled_skills: dict[str, list[str]] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


__all__ = [
    "AGUIEvent",
    "HITLReviewPacket",
    "RedesignRun",
    "RedesignRunStatus",
    "RedesignStage",
    "RedesignTaskSpec",
    "ScreenshotMetadata",
    "VLMFinding",
    "VerificationResult",
    "WCAGDelta",
    "WcagViolation",
]
