from pydantic import BaseModel, Field
from typing import Optional, Any, List, Dict

class InstructRequest(BaseModel):
    """Payload for triggering an agent instruction via REST."""
    instruction: str = Field(..., description="The main task instruction for the agent")
    target_agent: Optional[str] = Field("auto", description="Target agent ID")
    entity_id: Optional[str] = Field(None, description="Optional entity focus")

class InstructResponse(BaseModel):
    """Standardized response schema for agent execution."""
    status: str
    result: Optional[Any] = None
    agent_used: Optional[str] = None
    trace_id: Optional[str] = None
    retrieval_status: Optional[str] = "none"
    sources: Optional[List[Dict[str, Any]]] = None

class TaskRequest(BaseModel):
    """Task dispatch schema for capability-based execution."""
    agent_id: str = Field(..., description="ID of the agent to execute the task")
    instruction: str = Field(..., description="The main prompt or task for the agent")
    entity_id: Optional[str] = Field(None, description="Optional entity focus")

class ApprovalRequest(BaseModel):
    """Payload for human-in-the-loop validation of high-risk learnings."""
    is_approved: bool = Field(..., description="True to promote to ACTIVE, False to REJECT")
    feedback: Optional[str] = Field(None, description="Reason for rejection or modification notes")
