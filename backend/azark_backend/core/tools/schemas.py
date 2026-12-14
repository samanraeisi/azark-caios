from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class RiskLevel(str, Enum):
    """
    Defines the potential danger of executing a specific tool.
    HIGH/CRITICAL tools require explicit human approval before execution.
    """

    LOW = "LOW"           # e.g., Read a file, query offline ZIM archive
    MEDIUM = "MEDIUM"     # e.g., Propose sandbox patch, query local DB
    HIGH = "HIGH"         # e.g., Apply sandbox patch, browser form submission
    CRITICAL = "CRITICAL" # e.g., Destructive state mutation


class ToolContract(BaseModel):
    """
    The strict contract that every tool in AZARK OS must declare.
    Includes schemas, risk, permissions, timeout, resource limits,
    locality/offline status, and audit behavior (Roadmap Phase 3).
    """

    name: str = Field(description="The unique programmatic name of the tool.")
    description: str = Field(description="A clear explanation of what the tool does and when to use it.")
    input_schema: Dict[str, Any] = Field(description="JSON Schema defining the required inputs.")
    output_schema: Dict[str, Any] = Field(description="JSON Schema defining the expected output.")
    risk_level: RiskLevel = Field(default=RiskLevel.LOW, description="The security risk level of this tool.")
    requires_human_approval: bool = Field(
        default=False,
        description="If True, execution halts until human PolicyGate approval is granted.",
    )
    permissions: List[str] = Field(
        default_factory=list,
        description="Explicit capability/resource permissions required by this tool.",
    )
    timeout_seconds: float = Field(
        default=30.0,
        ge=0.1,
        description="Maximum execution wall-clock timeout in seconds.",
    )
    resource_limits: Dict[str, Any] = Field(
        default_factory=lambda: {"max_memory_mb": 256, "max_output_bytes": 65536},
        description="Bounded CPU/memory/output limits enforced for this tool.",
    )
    locality: str = Field(
        default="local_offline",
        description="Execution locality classification: 'local_offline' | 'local_network' | 'external_network'.",
    )
    offline_capable: bool = Field(
        default=True,
        description="Whether the tool operates deterministically with internet disconnected.",
    )
    audit_behavior: str = Field(
        default="ledger_all",
        description="Audit logging behavior: 'ledger_all' | 'ledger_mutations' | 'none'.",
    )


class ToolResult(BaseModel):
    """
    The definitive output of a tool execution.
    Fulfills the 'Evidence Engineering' directive: No success without evidence.
    """

    success: bool = Field(description="True if the tool executed successfully, False otherwise.")
    data: Any = Field(description="The actual data returned by the tool.")
    evidence: Any = Field(description="Verifiable proof of execution.")
    error_message: Optional[str] = Field(default=None, description="Detailed error message if execution failed.")
