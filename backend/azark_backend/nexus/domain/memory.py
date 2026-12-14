from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID
from typing import Any, Optional


@dataclass
class Memory:
    """Represents an episodic event or factual data point."""
    id: UUID
    user_id: UUID
    type: str
    subject: str
    content: dict[str, Any]
    confidence: float
    source: str
    created_at: datetime
    updated_at: datetime
    valid_from: Optional[datetime] = None
    valid_until: Optional[datetime] = None
    importance: float = 0.0


@dataclass
class Belief:
    """Represents a semantic worldview, preference, or derived knowledge."""
    id: UUID
    user_id: UUID
    proposition: str
    confidence: float
    evidence_count: int
    contradictory_evidence_count: int
    updated_at: datetime