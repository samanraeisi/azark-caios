"""
AZARK OS — Agent Runtime Foundation & ACP Protocol Contracts.
Defines foundational Pydantic v2 schemas and abstract runtime protocols
for external coding agents (OpenCode ACP, OpenHands Server, etc.).
"""

import os
from enum import Enum
from typing import runtime_checkable, AsyncIterator, Dict, List, Optional, Protocol, Union, Any
from uuid import UUID, uuid4
from datetime import datetime, timezone
from pydantic import BaseModel, Field, field_validator


class AgentTransport(str, Enum):
    ACP_STDIO = "acp_stdio"
    HTTP_SSE = "http_sse"


class AgentExecutionMode(str, Enum):
    READ_ONLY_PLAN = "plan"
    SANDBOX_WRITE = "sandbox_write"


class AgentSessionStatus(str, Enum):
    INITIALIZING = "initializing"
    ACTIVE = "active"
    PAUSED_FOR_APPROVAL = "paused_for_approval"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AgentTask(BaseModel):
    """Immutable operational assignment dispatched to an external Agent Runtime."""
    task_id: UUID = Field(default_factory=uuid4)
    trace_id: str
    instruction: str
    workspace_dir: str
    runtime_id: str = "opencode"
    execution_mode: AgentExecutionMode = AgentExecutionMode.READ_ONLY_PLAN
    timeout_seconds: int = 300
    permitted_capabilities: List[str] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("workspace_dir")
    @classmethod
    def validate_absolute_workspace(cls, v: str) -> str:
        if not os.path.isabs(v):
            raise ValueError(f"workspace_dir must be an absolute path: '{v}'")
        return v

    @field_validator("timeout_seconds")
    @classmethod
    def validate_timeout_bounds(cls, v: int) -> int:
        if v < 5 or v > 86400:
            raise ValueError(f"timeout_seconds must be within [5, 86400] seconds; got {v}")
        return v


class AgentSession(BaseModel):
    """Tracks active session state between AZARK OS and an external runtime."""
    task_id: UUID
    session_id: str
    runtime_id: str = "opencode"
    workspace_dir: str
    status: AgentSessionStatus = AgentSessionStatus.INITIALIZING
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    last_activity_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    negotiated_protocol_version: int = 1
    metadata: Dict[str, Any] = Field(default_factory=dict)


class AgentEvent(BaseModel):
    """Normalized telemetry event streamed from an external Agent Runtime."""
    session_id: str
    task_id: Optional[UUID] = None
    event_type: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    payload: Dict[str, Any] = Field(default_factory=dict)
    correlation_id: Optional[str] = None
    source_runtime: str = "opencode"
    is_trusted_instruction: bool = False
    metadata: Dict[str, Any] = Field(default_factory=dict)


class AgentPermissionRequest(BaseModel):
    """
    Structured action authorization request originated by an agent.
    Must pass through PolicyGate and receive a TrustedExecution grant before approval.
    """
    session_id: str
    transport_request_id: Union[str, int]
    tool_call_id: Optional[str] = None
    tool_name: str
    tool_title: Optional[str] = None
    tool_kind: Optional[str] = None
    tool_arguments: Dict[str, Any] = Field(default_factory=dict)
    available_options: List[str] = Field(default_factory=lambda: ["allow_once", "deny"])
    action_fingerprint: Optional[str] = None
    approval_grant_id: Optional[UUID] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("approval_grant_id", mode="before")
    @classmethod
    def forbid_external_grant_forgery(cls, v: Any) -> Optional[UUID]:
        if v is not None:
            raise ValueError("SECURITY REJECTION: External permission requests cannot supply or forge 'approval_grant_id'.")
        return None

    def bind_security_grant(self, grant_id: UUID, verified_fingerprint: str) -> None:
        """Securely attaches an internal AZARK approval grant after human/policy gate evaluation."""
        if self.action_fingerprint and self.action_fingerprint != verified_fingerprint:
            raise ValueError("Action fingerprint mismatch during grant binding.")
        object.__setattr__(self, "action_fingerprint", verified_fingerprint)
        object.__setattr__(self, "approval_grant_id", grant_id)


class ArtifactAttribution(BaseModel):
    """Immutable provenance record linking a modified artifact to its task and agent."""
    file_path: str
    task_id: UUID
    agent_id: str
    runtime_id: str
    session_id: str
    action: str = "modified"  # created | modified | proposed_patch | deleted
    sha256: str
    recorded_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class AgentResult(BaseModel):
    """Post-execution delivery report provided by the runtime. Subject to verification."""
    session_id: str
    success: bool
    summary: str = ""
    modified_files: List[str] = Field(default_factory=list)
    artifact_attributions: List[ArtifactAttribution] = Field(default_factory=list)
    diff_patch: Optional[str] = None
    error: Optional[str] = None
    stop_reason: Optional[str] = None
    untrusted_claims_verified: bool = False
    metadata: Dict[str, Any] = Field(default_factory=dict)


class AgentCapabilities(BaseModel):
    """Advertised features supported by the external Agent Runtime upon ACP handshake."""
    transport: AgentTransport = AgentTransport.ACP_STDIO
    protocol_version: int = 1
    available_session_operations: List[str] = Field(default_factory=list)
    supports_load_session: bool = False
    prompt_capabilities: Dict[str, Any] = Field(default_factory=dict)
    image_capabilities: Dict[str, Any] = Field(default_factory=dict)
    mcp_capabilities: Dict[str, Any] = Field(default_factory=dict)
    auth_methods: List[str] = Field(default_factory=list)
    other_features: Dict[str, Any] = Field(default_factory=dict)
    raw_metadata: Dict[str, Any] = Field(default_factory=dict)


@runtime_checkable
class AgentRuntimeProtocol(Protocol):
    """Abstract decoupled protocol defining mandatory lifecycle interactions with coding agents."""
    async def capabilities(self) -> AgentCapabilities: ...
    async def start_session(self, task: AgentTask) -> AgentSession: ...
    async def send_message(self, session_id: str, message: str) -> None: ...
    def stream_events(self, session_id: str) -> AsyncIterator[AgentEvent]: ...
    async def respond_permission(
        self,
        session_id: str,
        transport_request_id: Union[str, int],
        approved: bool,
        grant_id: Optional[UUID] = None
    ) -> None: ...
    async def cancel_session(self, session_id: str) -> None: ...
    async def inspect_result(self, session_id: str) -> AgentResult: ...
