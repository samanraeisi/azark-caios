import logging
from typing import List, Dict
from uuid import UUID, uuid4
from datetime import datetime, timezone

from nexus.domain.memory import Memory, Belief
from nexus.domain.cognitive import Context
from nexus.domain.execution import TaskObservation
from nexus.domain.interfaces import MemoryService, MemoryEvaluator

logger = logging.getLogger(__name__)


def utc_now() -> datetime:
    """Returns timezone-aware current UTC time."""
    return datetime.now(timezone.utc)


class BaseMemoryService:
    """
    In-Memory MVP implementation of the MemoryService Protocol.
    Acts as the primary port for retrieving and storing cognitive memories and beliefs.
    Will be swapped with a Django/PostgreSQL/VectorDB repository in production.
    """

    def __init__(self):
        self._memories: Dict[UUID, Memory] = {}
        self._beliefs: Dict[UUID, Belief] = {}

    def retrieve(self, query: str, context: Context, limit: int = 10) -> List[Memory]:
        """
        Retrieves relevant memories based on a simple keyword heuristic for the MVP.
        Future implementations will use Vector embeddings.
        """
        logger.debug(f"Retrieving memories for user {context.user_id} with query: '{query}'")
        results = []
        query_lower = query.lower()
        
        for mem in self._memories.values():
            if mem.user_id == context.user_id:
                # Basic keyword matching on subject and content
                if query_lower in mem.subject.lower() or query_lower in str(mem.content).lower():
                    results.append(mem)
        
        # Sort by importance and confidence to prioritize highly relevant cognitive data
        results.sort(key=lambda x: (x.importance, x.confidence), reverse=True)
        return results[:limit]

    def store(self, memory: Memory) -> Memory:
        """Persists a new memory into the cognitive store."""
        self._memories[memory.id] = memory
        logger.info(f"Stored new memory: {memory.id} (Type: {memory.type}, Subject: {memory.subject})")
        return memory

    def update(self, memory: Memory) -> Memory:
        """Updates an existing memory with new understanding or confidence levels."""
        memory.updated_at = utc_now()
        self._memories[memory.id] = memory
        logger.debug(f"Updated memory: {memory.id}")
        return memory

    def forget(self, memory_id: UUID) -> None:
        """Removes a memory entirely, simulating cognitive decay or explicit deletion."""
        if memory_id in self._memories:
            del self._memories[memory_id]
            logger.debug(f"Forgot memory: {memory_id}")


class BaseMemoryEvaluator:
    """
    Evaluates TaskObservations to determine if new Memories should be consolidated.
    Acts as the bridge between the Execution Runtime and the Memory Runtime.
    """

    def __init__(self, memory_service: MemoryService):
        self.memory_service = memory_service

    def evaluate(self, observation: TaskObservation, context: Context) -> List[Memory]:
        """
        Extracts highly confident facts and metrics from an observation and 
        consolidates them into persistent Memories.
        """
        logger.info(f"Evaluating TaskObservation {observation.id} for Memory extraction")
        new_memories = []

        # 1. Extract significant facts as episodic memory
        if observation.facts:
            mem_facts = Memory(
                id=uuid4(),
                user_id=context.user_id,
                type="episodic_fact",
                subject=f"Extracted Facts from Action {observation.action_id}",
                content=observation.facts,
                confidence=0.85,
                source="system_observation",
                created_at=utc_now(),
                updated_at=utc_now(),
                importance=0.6
            )
            new_memories.append(self.memory_service.store(mem_facts))

        # 2. Extract operational metrics
        if observation.metrics:
            mem_metrics = Memory(
                id=uuid4(),
                user_id=context.user_id,
                type="episodic_metric",
                subject=f"Execution Metrics from Action {observation.action_id}",
                content=observation.metrics,
                confidence=1.0,  # Metrics are objective facts
                source="system_observation",
                created_at=utc_now(),
                updated_at=utc_now(),
                importance=0.7
            )
            new_memories.append(self.memory_service.store(mem_metrics))
        
        return new_memories