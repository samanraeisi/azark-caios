import logging
from typing import Dict, List, Optional
from pydantic import BaseModel, Field
from datetime import datetime, timezone

logger = logging.getLogger("LearningMetrics")

# ---------------------------------------------------------
# SCHEMAS FOR LEARNING METRICS
# ---------------------------------------------------------

class IterationPerformance(BaseModel):
    """Represents a single execution's performance score."""
    trace_id: str
    score: float
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class MetricRecord(BaseModel):
    """
    Tracks the historical performance of a specific task category (Intent) over time,
    proving quantitative improvement from baseline to current iterations.
    """
    task_intent_signature: str
    base_score: Optional[float] = None  # Performance of Iteration N
    latest_score: Optional[float] = None # Performance of Iteration N+X
    improvement_percentage: float = 0.0
    history: List[IterationPerformance] = []


# ---------------------------------------------------------
# METRICS ENGINE
# ---------------------------------------------------------

class MetricsEngine:
    """
    The Nexus Metrics Engine.
    Tracks execution scores across multiple iterations to calculate quantitative 
    learning improvements (N -> N+1). This serves as the ultimate proof of Self-Improvement.
    """

    def __init__(self):
        # In-memory storage for demonstration and fast retrieval. 
        # In production, this should be backed by Redis or PostgreSQL.
        self._metrics_store: Dict[str, MetricRecord] = {}

    def _generate_intent_signature(self, task_intent: str) -> str:
        """
        Creates a simplified signature/hash for a task to group similar tasks together.
        For now, we use a basic normalization. In production, this can use LLM embeddings.
        """
        # Simplistic normalization: lowercase and first 30 chars as a generic bucket
        return task_intent.lower().strip()[:30]

    def record_performance(self, task_intent: str, trace_id: str, score: float) -> MetricRecord:
        """
        Records the score of an execution, compares it to historical baselines, 
        and calculates the improvement delta (percentage).
        """
        signature = self._generate_intent_signature(task_intent)

        if signature not in self._metrics_store:
            # First time executing this type of task (Iteration N)
            record = MetricRecord(
                task_intent_signature=signature,
                base_score=score,
                latest_score=score,
                history=[IterationPerformance(trace_id=trace_id, score=score)]
            )
            self._metrics_store[signature] = record
            logger.info(f"Initialized baseline metric for '{signature}' with score {score}/100")
            return record

        # Subsequent iterations (Iteration N+X)
        record = self._metrics_store[signature]
        record.latest_score = score
        record.history.append(IterationPerformance(trace_id=trace_id, score=score))

        # Calculate Improvement Delta: ((New - Old) / Old) * 100
        if record.base_score and record.base_score > 0:
            delta = ((score - record.base_score) / record.base_score) * 100
            record.improvement_percentage = round(delta, 2)
        elif record.base_score == 0 and score > 0:
            record.improvement_percentage = 100.0 # From total failure to some success
        else:
            record.improvement_percentage = 0.0

        logger.info(
            f"Metrics Updated for '{signature}': "
            f"Base={record.base_score} -> Latest={score} | "
            f"Improvement: {record.improvement_percentage:+.2f}%"
        )
        
        return record

    def get_system_wide_improvement(self) -> float:
        """Calculates the average performance improvement across all tracked task categories."""
        if not self._metrics_store:
            return 0.0
            
        total_improvement = sum(record.improvement_percentage for record in self._metrics_store.values())
        return round(total_improvement / len(self._metrics_store), 2)