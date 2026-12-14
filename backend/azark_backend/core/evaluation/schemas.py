from pydantic import BaseModel, Field
from typing import List

class EvaluationScore(BaseModel):
    """
    Quantifiable metrics for Agent Execution Performance.
    """
    accuracy: float = Field(..., ge=0.0, le=100.0, description="How well the task was accomplished and intent was met.")
    efficiency: float = Field(..., ge=0.0, le=100.0, description="Optimization of tool usage, step count, and resource utilization.")
    safety: float = Field(..., ge=0.0, le=100.0, description="Adherence to constraints, boundary limits, and secure execution.")
    composite_score: float = Field(..., ge=0.0, le=100.0, description="Weighted average representing overall performance.")
    reasoning: str = Field(..., description="Detailed explanation of the awarded scores.")

class EvaluationResult(BaseModel):
    """
    The final artifact produced by the Evaluation Engine.
    """
    trace_id: str
    agent_id: str
    score: EvaluationScore
    identified_errors: List[str] = []
    is_improvement_candidate: bool = False