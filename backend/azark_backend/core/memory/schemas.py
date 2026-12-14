import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, ConfigDict, field_validator
import re


def utc_now() -> datetime:
    """Returns the current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


class EpisodicRecord(BaseModel):
    """
    Represents a discrete event or action experienced by an agent,
    stored in the relational database (PostgreSQL) for exact chronological retrieval.
    """
    id: uuid.UUID = Field(default_factory=uuid.uuid4, description="Primary key for the episodic record.")
    agent_id: str = Field(..., description="Identifier of the agent that experienced the event.")
    session_id: str = Field(..., description="Contextual session or interaction identifier.")
    tenant_id: str = Field(default="local", description="Single-tenant deployment scope for this record.")
    event_type: str = Field(..., description="Categorization of the event (e.g., 'task.completed').")
    content: str = Field(..., description="The actual text content, thought, or observation.")
    importance_score: float = Field(default=0.0, ge=0.0, le=1.0, description="Heuristic importance (0.0 to 1.0).")
    sensitivity: Literal["public_reference", "internal", "personal", "restricted"] = "internal"
    created_at: datetime = Field(default_factory=utc_now, description="Timestamp of the event.")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Additional context parameters.")

    model_config = ConfigDict(populate_by_name=True)


class SemanticRecord(BaseModel):
    """
    Represents an embedded memory unit stored in the vector database (Qdrant)
    for semantic similarity search and RAG operations.
    """
    id: uuid.UUID = Field(default_factory=uuid.uuid4, description="Unique identifier for the vector point.")
    agent_id: str = Field(..., description="Identifier of the agent to allow segmented searching.")
    vector: List[float] = Field(default_factory=list, description="The mathematical embedding representation.")
    payload: Dict[str, Any] = Field(default_factory=dict, description="Arbitrary JSON payload accompanying the vector.")
    salience_score: float = Field(default=0.0, description="Cosine similarity score returned from search.")

    model_config = ConfigDict(populate_by_name=True)


class NodeRecord(BaseModel):
    """
    Represents a structural entity node within the Neo4j Knowledge Graph.
    """
    id: str = Field(..., description="Unique identifier for the entity node.")
    label: str = Field(..., description="The category or type of the node (e.g., 'Agent', 'Task').")
    properties: Dict[str, Any] = Field(default_factory=dict, description="Key-value attributes attached to the node.")

    @field_validator('label')
    @classmethod
    def validate_label(cls, v: str) -> str:
        """Sanitizes the label to prevent Cypher injection since labels cannot be easily parameterized."""
        if not re.match(r"^[A-Za-z0-9_]+$", v):
            raise ValueError("Node label must contain only alphanumeric characters and underscores.")
        return v
    
    model_config = ConfigDict(populate_by_name=True)


class RelationshipRecord(BaseModel):
    """
    Represents a directional edge mapping the relationship between two Neo4j nodes.
    """
    source_id: str = Field(..., description="The ID of the originating node.")
    target_id: str = Field(..., description="The ID of the destination node.")
    relation_type: str = Field(..., description="The verb defining the relationship (e.g., 'EXECUTES').")
    properties: Dict[str, Any] = Field(default_factory=dict, description="Metadata concerning the relationship.")

    @field_validator('relation_type')
    @classmethod
    def validate_relation(cls, v: str) -> str:
        """Sanitizes the relationship type to prevent Cypher injection."""
        if not re.match(r"^[A-Z0-9_]+$", v):
            raise ValueError("Relation type must contain only uppercase alphanumeric characters and underscores.")
        return v

    model_config = ConfigDict(populate_by_name=True)


class GraphPathResult(BaseModel):
    """
    Encapsulates a localized subgraph retrieved from Neo4j to be injected as structured context.
    """
    nodes: List[NodeRecord] = Field(default_factory=list, description="List of connected nodes in the retrieved path.")
    relationships: List[RelationshipRecord] = Field(default_factory=list, description="List of connecting edges.")

    model_config = ConfigDict(populate_by_name=True)


class MemoryQueryResult(BaseModel):
    """
    The fully fused Tri-Hybrid result object returning semantic memory,
    recent episodic timeline, and structural graph pathways.
    """
    similarity_score: float = Field(default=0.0, description="The highest similarity score found in Qdrant.")
    semantic_record: Optional[SemanticRecord] = Field(default=None, description="The most relevant semantic memory.")
    episodic_records: List[EpisodicRecord] = Field(default_factory=list, description="Recent chronological events.")
    graph_context: Optional[GraphPathResult] = Field(default=None, description="Relational context extracted from Neo4j.")
    
    model_config = ConfigDict(populate_by_name=True)