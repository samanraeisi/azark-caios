from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Optional
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

RuleCheck = Literal[
    "non_empty",
    "no_think_leakage",
    "valid_json",
    "persian_purity",
    "python_syntax",
    "has_verification",
    "no_secrets",
    "chatml_jsonl",
]


class PlaybookRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_id: str = Field(min_length=1, max_length=96, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")
    description: str = Field(min_length=1, max_length=1000)
    check: RuleCheck
    required: bool = True
    enabled: bool = True


class ToolboxAsset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: str = Field(min_length=1, max_length=96, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")
    path: str = Field(min_length=1, max_length=512)
    asset_type: str = Field(min_length=1, max_length=48)
    description: str = Field(min_length=1, max_length=1000)
    read_only: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)


class PlaybookDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    playbook_id: str = Field(min_length=1, max_length=96, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")
    title: str = Field(min_length=1, max_length=160)
    version: int = Field(default=1, ge=1)
    rules: list[PlaybookRule] = Field(default_factory=list)
    toolbox_asset_ids: list[str] = Field(default_factory=list)
    read_only: bool = False
    seed: bool = False
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    metadata: dict[str, Any] = Field(default_factory=dict)


class PlaybookSelfReviewResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    playbook_id: str
    playbook_version: int
    passed: bool
    checks: dict[str, bool] = Field(default_factory=dict)
    blockers: list[str] = Field(default_factory=list)
    reviewed_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class PlaybookSelfReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifact_text: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class PlaybookPatchApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner_approved: bool = False


class PlaybookPatchProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_id: str = Field(default_factory=lambda: uuid4().hex)
    playbook_id: str
    base_version: int = Field(ge=1)
    failure_reason: str = Field(min_length=1, max_length=4000)
    suggested_rule: PlaybookRule
    status: Literal["pending_owner_approval", "approved"] = "pending_owner_approval"
    approval_policy: Literal["AZK-R15"] = "AZK-R15"
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    approved_at: Optional[str] = None
