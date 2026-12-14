import uuid
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, ConfigDict


class AgentState(str, Enum):
    IDLE = "IDLE"
    BUSY = "BUSY"
    ERROR = "ERROR"
    STOPPED = "STOPPED"
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"


class AgentDescriptor(BaseModel):
    """Canonical control-plane descriptor exposed by AgentRegistry to Hermes."""

    agent_id: str
    name: str
    role: str
    domain: str
    capabilities: List[str] = Field(default_factory=list)
    allowed_tools: List[str] = Field(default_factory=list)
    risk_level: str = "LOW"
    health: str = "HEALTHY"
    runtime_state: str = "STOPPED"
    max_concurrent_tasks: int = 5
    metadata: Dict[str, Any] = Field(default_factory=dict)


class AgentConfig(BaseModel):
    agent_id: str = Field(..., description="Unique identifier for the agent instance.")
    name: str = Field(..., description="Human-readable name of the agent.")
    role: str = Field(..., description="The designated structural role (e.g., 'Analyst', 'Executor').")
    domain: str = Field(default="general", description="The operational domain (e.g., 'trading', 'webops', 'dev').")
    capabilities: List[str] = Field(default_factory=list, description="Specific capabilities of the agent.")
    tools: List[str] = Field(default_factory=list, description="List of tool names this agent is authorized to use.")
    risk_level: str = Field(default="LOW", description="The maximum risk level this agent can handle.")
    health: str = Field(default="HEALTHY", description="Current health status of the agent.")
    subscribed_events: List[str] = Field(default_factory=list, description="Event topics the agent listens to.")
    max_concurrent_tasks: int = Field(default=5, description="Maximum parallel tasks the agent can handle.")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Custom contextual parameters.")

    model_config = ConfigDict(populate_by_name=True)

    def to_descriptor(self, runtime_state: str = "STOPPED") -> AgentDescriptor:
        """Builds a canonical AgentDescriptor from this agent's configuration."""
        return AgentDescriptor(
            agent_id=self.agent_id,
            name=self.name,
            role=self.role,
            domain=self.domain,
            capabilities=list(self.capabilities),
            allowed_tools=list(self.tools),
            risk_level=self.risk_level,
            health=self.health,
            runtime_state=runtime_state,
            max_concurrent_tasks=self.max_concurrent_tasks,
            metadata=dict(self.metadata),
        )


class TaskContext(BaseModel):
    task_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    trace_id: uuid.UUID = Field(...)
    agent_id: Optional[str] = Field(default=None, description="Scoped identity of the executing agent.")
    allowed_tools: List[str] = Field(default_factory=list, description="Task-scoped tool allowlist.")
    prompt: str = Field(...)
    episodic_history: List[Any] = Field(default_factory=list)
    semantic_memories: List[Any] = Field(default_factory=list)
    graph_subgraph: Dict[str, Any] = Field(default_factory=dict)
    world_state: dict = {}
    model_config = ConfigDict(populate_by_name=True)


class AgentOutput(BaseModel):
    task_id: uuid.UUID = Field(...)
    success: bool = Field(...)
    result_data: Dict[str, Any] = Field(default_factory=dict)
    thought_process: str = Field(default="")
    error_message: Optional[str] = Field(default=None)
    model_config = ConfigDict(populate_by_name=True)
