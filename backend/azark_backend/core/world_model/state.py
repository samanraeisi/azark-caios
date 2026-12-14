from typing import Dict, Any, List, Optional
from pydantic import BaseModel, Field
from datetime import datetime, timezone

class ResourceState(BaseModel):
    """
    Represents the current state of a specific OS or external resource.
    Example: Database health, Docker container status, MT5 connection state.
    """
    resource_id: str = Field(description="Unique identifier of the resource (e.g., 'docker_daemon')")
    status: str = Field(description="Current operational status (e.g., 'Running', 'Failed', 'Degraded')")
    last_updated: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: Dict[str, Any] = Field(default_factory=dict)

class WorldState(BaseModel):
    """
    The definitive 'Present State' of the Nexus environment.
    Unlike Memory (which stores the past), the World Model represents the 'NOW'.
    The Perception Engine constantly updates this state, and the Cognitive Core 
    reads it before making any decisions.
    """
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    active_tasks: List[str] = Field(default_factory=list, description="Currently running Nexus tasks")
    resources: Dict[str, ResourceState] = Field(default_factory=dict, description="State of all monitored systems")
    environmental_context: Dict[str, Any] = Field(default_factory=dict, description="Visual/Audio/Terminal contexts")
    system_risk_level: str = Field(default="LOW", description="Overall system risk (LOW, MEDIUM, HIGH, CRITICAL)")
    
    def update_resource(self, resource: ResourceState) -> None:
        """Updates or adds a resource state based on new perception data."""
        self.resources[resource.resource_id] = resource
        self.timestamp = datetime.now(timezone.utc)