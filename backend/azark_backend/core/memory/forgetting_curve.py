"""Differential memory retention and bounded in-memory capacity management."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field


class ForgettingCurve:
    """Retention scorer with distinct episodic and semantic decay rates."""

    BETA: ClassVar[dict[str, float]] = {"episodic": 1.2, "semantic": 0.8}

    def __init__(self, lambda_i: float = 0.1, recall_boost: float = 0.25):
        if lambda_i < 0 or recall_boost < 0:
            raise ValueError("Forgetting and recall parameters must be non-negative.")
        self.lambda_i = lambda_i
        self.recall_boost = recall_boost

    def score(
        self,
        v0: float,
        delta_days: float,
        *,
        item_type: str,
        successful_recalls: int = 0,
    ) -> float:
        if item_type not in self.BETA:
            raise ValueError("item_type must be 'episodic' or 'semantic'.")
        if v0 < 0 or delta_days < 0 or successful_recalls < 0:
            raise ValueError("Retention inputs must be non-negative.")
        beta_i = self.BETA[item_type]
        base = v0 * math.exp(-self.lambda_i * (delta_days**beta_i))
        return base * (1.0 + self.recall_boost * successful_recalls)

    def recall_boosted_score(
        self,
        v0: float,
        delta_days: float,
        *,
        item_type: str,
        successful_recalls: int = 0,
    ) -> float:
        return self.score(
            v0,
            delta_days,
            item_type=item_type,
            successful_recalls=successful_recalls,
        )


class CapacityRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    record_id: str = Field(min_length=1)
    value: float = 1.0
    item_type: str = "episodic"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_recalled_at: datetime | None = None
    successful_recalls: int = 0
    status: str = "active"


class CapacityGovernor:
    """Archives stale low-value records and drops quarantined content immediately."""

    def __init__(
        self,
        *,
        capacity_ratio: float = 0.70,
        forgetting_curve: ForgettingCurve | None = None,
    ):
        if not 0 < capacity_ratio <= 1:
            raise ValueError("capacity_ratio must be in (0, 1].")
        self.capacity_ratio = capacity_ratio
        self.forgetting_curve = forgetting_curve or ForgettingCurve()
        self.records: dict[str, CapacityRecord] = {}
        self.archive: dict[str, CapacityRecord] = {}
        self.quarantined_ids: set[str] = set()

    def add(self, record: CapacityRecord) -> None:
        if record.record_id in self.quarantined_ids:
            raise ValueError("Quarantined memory records cannot be restored.")
        self.records[record.record_id] = record

    def successful_recall(self, record_id: str, *, at: datetime | None = None) -> None:
        record = self.records.get(record_id)
        if record is None:
            raise KeyError(record_id)
        self.records[record_id] = record.model_copy(
            update={
                "last_recalled_at": at or datetime.now(UTC),
                "successful_recalls": record.successful_recalls + 1,
            }
        )

    def active_delete(self, record_id: str) -> bool:
        """Purges content now and remembers only the id to prevent re-ingestion."""
        existed = self.records.pop(record_id, None) is not None
        self.archive.pop(record_id, None)
        self.quarantined_ids.add(record_id)
        return existed

    quarantine = active_delete

    def enforce_capacity(
        self,
        capacity: int,
        *,
        now: datetime | None = None,
        stale_after_days: float = 0.0,
    ) -> list[str]:
        if capacity < 1:
            raise ValueError("capacity must be positive.")
        if len(self.records) <= capacity:
            return []
        current = now or datetime.now(UTC)
        target_count = max(1, int(capacity * self.capacity_ratio))
        candidates: list[tuple[float, datetime, str]] = []
        for record in self.records.values():
            age_days = max(0.0, (current - record.created_at).total_seconds() / 86400)
            if age_days < stale_after_days:
                continue
            candidates.append(
                (
                    self.forgetting_curve.score(
                        record.value,
                        age_days,
                        item_type=record.item_type,
                        successful_recalls=record.successful_recalls,
                    ),
                    record.created_at,
                    record.record_id,
                )
            )
        candidates.sort()
        to_archive = min(len(candidates), max(0, len(self.records) - target_count))
        archived: list[str] = []
        for _score, _created, record_id in candidates[:to_archive]:
            self.archive[record_id] = self.records.pop(record_id).model_copy(
                update={"status": "archived"}
            )
            archived.append(record_id)
        return archived


__all__ = ["CapacityGovernor", "CapacityRecord", "ForgettingCurve"]
