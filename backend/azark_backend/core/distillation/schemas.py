from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Literal, Optional
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field


class DistillationDomain(str, Enum):
    PERSIAN_CHAT = "persian_chat"
    TOOL_JSON = "tool_json"
    CODE_DEBUG = "code_debug"
    SECURITY_GUARD = "security_guard"


class DistillationTrace(BaseModel):
    model_config = ConfigDict(use_enum_values=True)

    trace_id: UUID = Field(default_factory=uuid4)
    domain: DistillationDomain
    prompt: str = Field(min_length=1, max_length=12000)
    response: str = Field(default="", max_length=24000)
    accepted: bool
    quality_score: float = Field(ge=0.0, le=1.0)
    rejection_reason: Optional[str] = Field(default=None, max_length=1000)
    teacher_model: str = Field(default="qwen3.8-27b", max_length=128)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: Dict[str, Any] = Field(default_factory=dict)


class HarvestRequest(BaseModel):
    domain: Literal["all", "persian_chat", "tool_json", "code_debug", "security_guard"] = "all"
    count: int = Field(default=1, ge=1, le=50)


class HarvestResult(BaseModel):
    harvested: int = 0
    accepted: int = 0
    rejected: int = 0
    skipped_thermal: int = 0


class ExportRequest(BaseModel):
    domain: Literal["all", "persian_chat", "tool_json", "code_debug", "security_guard"] = "all"
    min_quality: float = Field(default=0.0, ge=0.0, le=1.0)


class ExportResult(BaseModel):
    export_path: str
    exported_count: int
    format: Literal["chatml_jsonl"] = "chatml_jsonl"


class DistillationStatus(BaseModel):
    status: Literal["ok"] = "ok"
    teacher_model: str = "qwen3.8-27b"
    student_target: str = "azark-4b-artemis-textonly:latest"
    total_traces: int = 0
    accepted_traces: int = 0
    rejected_traces: int = 0
    by_domain: Dict[str, int] = Field(
        default_factory=lambda: {domain.value: 0 for domain in DistillationDomain}
    )
    latest_export_path: Optional[str] = None
    active_harvest: bool = False
