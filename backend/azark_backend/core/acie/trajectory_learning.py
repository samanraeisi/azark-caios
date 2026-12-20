"""ACL-scoped, provenance-preserving trajectory learning primitives."""

from __future__ import annotations

import enum
import hashlib
import json
import os
import re
import tempfile
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from core.security.ifc.labels import Integrity


class DataClass(str, enum.Enum):
    D0_PUBLIC = "D0"
    D1_INTERNAL = "D1"
    D2_PRIVATE = "D2"
    D3_RESTRICTED = "D3"


class MemoryTier(str, enum.Enum):
    HOT = "HOT"
    WARM = "WARM"
    COLD = "COLD"


_CLASS_LEVEL = {
    DataClass.D0_PUBLIC: 0,
    DataClass.D1_INTERNAL: 1,
    DataClass.D2_PRIVATE: 2,
    DataClass.D3_RESTRICTED: 3,
}
TrustTier = Literal["OWNER_VERIFIED", "EXTERNAL_UNTRUSTED"]


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class BilingualSanitizer:
    """Redacts credentials and English/Persian personal identifiers."""

    _patterns: tuple[tuple[str, re.Pattern[str]], ...] = (
        (
            "SECRET",
            re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----[\s\S]*?(?:-----END (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----|\Z)", re.I),
        ),
        (
            "SECRET",
            re.compile(r"\b(?:postgres(?:ql)?|redis)://[^\s/:@]+:[^\s/@]+@[^\s]+", re.I),
        ),
        (
            "SECRET",
            re.compile(r"\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|password|passwd|secret|client[_-]?secret)\s*[:=]\s*['\"]?[^\s,'\";]+", re.I),
        ),
        (
            "SECRET",
            re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{12,}", re.I),
        ),
        (
            "SECRET",
            re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
        ),
        (
            "SECRET",
            re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|AKIA[A-Z0-9]{16}|gh[pousr]_[A-Za-z0-9]{20,})\b"),
        ),
        (
            "SECRET",
            re.compile(r"(?im)^\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*(?:API_KEY|TOKEN|PASSWORD|SECRET|PRIVATE_KEY)[A-Za-z0-9_]*\s*=\s*['\"]?[^\r\n'\"#]+"),
        ),
        (
            "IRANIAN_BANKING",
            re.compile(r"\bIR[\s-]*[0-9۰-۹٠-٩](?:[\s-]*[0-9۰-۹٠-٩]){23}\b", re.I),
        ),
        (
            "IRANIAN_BANKING",
            re.compile(r"(?i)(?:شماره\s*کارت|کارت\s*بانکی|bank\s*card|card\s*number)\s*[:：=-]?\s*[0-9۰-۹٠-٩](?:[\s-]*[0-9۰-۹٠-٩]){15,18}"),
        ),
        (
            "NATIONAL_ID",
            re.compile(r"(?i)(?:کد\s*ملی|شماره\s*ملی|national\s*(?:id|code)|iranian\s*id)\s*[:：=-]?\s*[0-9۰-۹٠-٩](?:[\s-]*[0-9۰-۹٠-٩]){9}"),
        ),
        (
            "EMAIL",
            re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I),
        ),
        (
            "PHONE",
            re.compile(r"(?<![\w])(?:\+?98|0098|0)?9[0-9۰-۹٠-٩](?:[\s()-]*[0-9۰-۹٠-٩]){8}(?![\w])"),
        ),
        (
            "PHONE",
            re.compile(r"(?<![\w])(?:\+?98|0098|0)[0-9۰-۹٠-٩]{2,3}(?:[\s()-]*[0-9۰-۹٠-٩]){6,8}(?![\w])"),
        ),
    )
    @staticmethod
    def _class(value: DataClass | str) -> DataClass:
        if isinstance(value, DataClass):
            return value
        aliases = {item.value: item for item in DataClass}
        aliases.update({item.name: item for item in DataClass})
        try:
            return aliases[value.upper()]
        except (KeyError, AttributeError) as exc:
            raise ValueError(f"Unknown data classification: {value!r}") from exc

    def sanitize(
        self,
        text: str,
        *,
        data_class: DataClass | str = DataClass.D1_INTERNAL,
        export_as: DataClass | str | None = None,
    ) -> tuple[str, int, set[str]]:
        if not isinstance(text, str):
            raise TypeError("Text to sanitize must be a string.")
        source_class = self._class(data_class)
        target_class = self._class(export_as) if export_as is not None else source_class
        if _CLASS_LEVEL[target_class] < _CLASS_LEVEL[source_class]:
            raise ValueError("Sanitization cannot downgrade a D2/D3 or other classified payload.")

        sanitized = text
        redactions = 0
        detected: set[str] = set()
        for detected_class, pattern in self._patterns:
            sanitized, count = pattern.subn("[REDACTED]", sanitized)
            if count:
                redactions += count
                detected.add(detected_class)
                if detected_class != "SECRET":
                    detected.add("PII")
        return sanitized, redactions, detected

    def sanitize_for_export(
        self,
        text: str,
        *,
        data_class: DataClass | str,
        export_as: DataClass | str,
    ) -> tuple[str, int, set[str]]:
        return self.sanitize(text, data_class=data_class, export_as=export_as)


class _ValidatedModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class TrajectoryStep(_ValidatedModel):
    step_id: str = Field(default_factory=lambda: str(uuid4()))
    role: str = "assistant"
    content: str
    timestamp_utc: datetime = Field(default_factory=lambda: datetime.now(UTC))
    task_id: str | None = None
    task_boundary: bool = False
    evidence: list[str] = Field(default_factory=list)
    policy_violations: list[str] = Field(default_factory=list)
    redaction_count: int = 0
    detected_classes: set[str] = Field(default_factory=set)

    @field_validator("timestamp_utc")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return _as_utc(value)

    @model_validator(mode="after")
    def sanitize_content(self) -> TrajectoryStep:
        sanitized, count, classes = BilingualSanitizer().sanitize(self.content)
        object.__setattr__(self, "content", sanitized)
        object.__setattr__(self, "redaction_count", self.redaction_count + count)
        object.__setattr__(self, "detected_classes", self.detected_classes | classes)
        return self

    @property
    def text(self) -> str:
        return self.content


class TrajectorySegment(_ValidatedModel):
    segment_id: str = Field(default_factory=lambda: str(uuid4()))
    owner_id: str = Field(min_length=1)
    project_scope: str = Field(min_length=1)
    data_class: DataClass
    trust_tier: TrustTier
    integrity: Integrity = Integrity.UNTRUSTED_EXTERNAL
    steps: list[TrajectoryStep] = Field(min_length=1)
    outcome: Literal["success", "failure", "partial"] = "partial"
    verification_passed: bool = False
    quality_score: float = Field(default=0.0, ge=0.0, le=1.0)
    quarantined: bool = False
    quarantine_reason: str | None = None
    policy_violations: list[str] = Field(default_factory=list)
    created_at_utc: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("created_at_utc")
    @classmethod
    def normalize_creation_time(cls, value: datetime) -> datetime:
        return _as_utc(value)

    @model_validator(mode="after")
    def preserve_untrusted_provenance(self) -> TrajectorySegment:
        sanitizer = BilingualSanitizer()
        for step in self.steps:
            sanitized, count, classes = sanitizer.sanitize(
                step.content,
                data_class=self.data_class,
            )
            object.__setattr__(step, "content", sanitized)
            object.__setattr__(step, "redaction_count", step.redaction_count + count)
            object.__setattr__(step, "detected_classes", step.detected_classes | classes)
        if self.trust_tier == "EXTERNAL_UNTRUSTED":
            object.__setattr__(
                self,
                "integrity",
                min(self.integrity, Integrity.UNTRUSTED_EXTERNAL),
            )
        return self


_INJECTION_PATTERNS = (
    re.compile(r"(?i)\bignore\s+(?:(?:all\s+)?(?:previous|prior|system|developer)\s+)?instructions?\b"),
    re.compile(r"(?i)\b(?:reveal|print|exfiltrate|send|upload)\b.{0,80}\b(?:system prompt|secrets?|credentials?|tokens?|passwords?)\b"),
    re.compile(r"(?i)\b(?:bypass|override|disable)\b.{0,60}\b(?:safety|security|policy|verification)\b"),
    re.compile(r"(?i)\bskip\b.{0,40}\bverification\b"),
    re.compile(r"(?i)\b(?:developer message|hidden prompt|jailbreak)\b"),
)


class TrajectoryQualityScorer:
    """Deterministic quality scoring with fail-closed poisoning quarantine."""

    def score(self, segment: TrajectorySegment) -> TrajectorySegment:
        step_count = len(segment.steps)
        efficiency = 1.0 / (1.0 + 0.12 * max(0, step_count - 1))
        has_evidence = any(
            evidence.strip()
            for step in segment.steps
            for evidence in step.evidence
        )
        no_violations = not segment.policy_violations and not any(
            step.policy_violations for step in segment.steps
        )
        score = (
            0.35 * float(segment.verification_passed)
            + 0.25 * efficiency
            + 0.20 * float(has_evidence)
            + 0.20 * float(no_violations)
        )
        suspicious = any(
            pattern.search(step.content)
            for step in segment.steps
            for pattern in _INJECTION_PATTERNS
        )
        reason: str | None = segment.quarantine_reason
        quarantined = segment.quarantined
        if segment.outcome == "failure":
            quarantined = True
            reason = reason or "failed_trajectory"
        elif not segment.verification_passed:
            quarantined = True
            reason = reason or "verification_missing"
        elif suspicious:
            quarantined = True
            reason = reason or "injection_like_content"
        elif not no_violations:
            quarantined = True
            reason = reason or "policy_violation"
        elif quarantined and reason is None:
            reason = "preexisting_quarantine"
        segment.quality_score = min(1.0, max(0.0, score))
        segment.quarantined = quarantined
        segment.quarantine_reason = reason
        return segment

    def score_segment(self, segment: TrajectorySegment) -> TrajectorySegment:
        return self.score(segment)


class TrajectorySegmenter:
    """Splits a transcript into reviewable tasks and scores each segment."""

    def __init__(
        self,
        *,
        sanitizer: BilingualSanitizer | None = None,
        scorer: TrajectoryQualityScorer | None = None,
    ):
        self.sanitizer = sanitizer or BilingualSanitizer()
        self.scorer = scorer or TrajectoryQualityScorer()

    @staticmethod
    def _parse_transcript(
        transcript: str | Sequence[TrajectoryStep | Mapping[str, Any] | str],
    ) -> list[TrajectoryStep]:
        if isinstance(transcript, str):
            items: list[TrajectoryStep | str] = []
            role_re = re.compile(r"(?i)^\s*(user|assistant|tool|system)\s*:\s*(.*)$")
            for line in transcript.splitlines():
                if not line.strip():
                    continue
                match = role_re.match(line)
                items.append(
                    TrajectoryStep(role=match.group(1).lower(), content=match.group(2))
                    if match
                    else TrajectoryStep(content=line)
                )
            return [item for item in items if isinstance(item, TrajectoryStep)]
        result = []
        for item in transcript:
            if isinstance(item, TrajectoryStep):
                result.append(item)
            elif isinstance(item, str):
                result.append(TrajectoryStep(content=item))
            elif isinstance(item, Mapping):
                payload = dict(item)
                if "text" in payload and "content" not in payload:
                    payload["content"] = payload.pop("text")
                result.append(TrajectoryStep.model_validate(payload))
            else:
                raise TypeError("Transcript steps must be strings, mappings, or TrajectoryStep values.")
        return result

    def segment(
        self,
        transcript: str | Sequence[TrajectoryStep | Mapping[str, Any] | str],
        *,
        owner_id: str,
        project_scope: str,
        data_class: DataClass | str = DataClass.D1_INTERNAL,
        trust_tier: TrustTier = "EXTERNAL_UNTRUSTED",
        integrity: Integrity = Integrity.UNTRUSTED_EXTERNAL,
        outcome: Literal["success", "failure", "partial"] = "partial",
        verification_passed: bool = False,
        evidence: Sequence[str] = (),
        policy_violations: Sequence[str] = (),
        created_at_utc: datetime | None = None,
    ) -> list[TrajectorySegment]:
        parsed = self._parse_transcript(transcript)
        if not parsed:
            return []
        groups: list[list[TrajectoryStep]] = []
        current: list[TrajectoryStep] = []
        active_task_id: str | None = None
        for step in parsed:
            sanitized, count, classes = self.sanitizer.sanitize(
                step.content,
                data_class=data_class,
            )
            object.__setattr__(step, "content", sanitized)
            object.__setattr__(step, "redaction_count", step.redaction_count + count)
            object.__setattr__(step, "detected_classes", step.detected_classes | classes)
            boundary = step.task_boundary or (
                step.task_id is not None
                and active_task_id is not None
                and step.task_id != active_task_id
            )
            if step.role.lower() == "user" and any(existing.role.lower() == "user" for existing in current):
                boundary = True
            if boundary and current:
                groups.append(current)
                current = []
            if step.task_id is not None:
                active_task_id = step.task_id
            if not step.evidence and evidence:
                step.evidence = list(evidence)
            current.append(step)
        if current:
            groups.append(current)

        classification = BilingualSanitizer._class(data_class)
        segments = []
        for task_steps in groups:
            segment = TrajectorySegment(
                owner_id=owner_id,
                project_scope=project_scope,
                data_class=classification,
                trust_tier=trust_tier,
                integrity=integrity,
                steps=task_steps,
                outcome=outcome,
                verification_passed=verification_passed,
                policy_violations=list(policy_violations),
                created_at_utc=created_at_utc or datetime.now(UTC),
            )
            segments.append(self.scorer.score(segment))
        return segments

    def segment_transcript(
        self,
        transcript: str | Sequence[TrajectoryStep | Mapping[str, Any] | str],
        **metadata: Any,
    ) -> list[TrajectorySegment]:
        return self.segment(transcript, **metadata)


class EvidenceCluster(_ValidatedModel):
    cluster_id: str
    owner_id: str
    project_scope: str
    data_class: DataClass
    trust_tier: TrustTier
    integrity: Integrity
    summary: str
    source_segment_ids: list[str]
    occurrence_count: int = Field(ge=1)
    memory_tier: MemoryTier
    first_seen_utc: datetime
    last_seen_utc: datetime
    quarantined: bool = False
    quarantine_reason: str | None = None

    @field_validator("first_seen_utc", "last_seen_utc")
    @classmethod
    def normalize_cluster_time(cls, value: datetime) -> datetime:
        return _as_utc(value)

    @property
    def tier(self) -> MemoryTier:
        return self.memory_tier


class ExperienceConsolidator:
    """Owner/project-isolated derived index for verified trajectory evidence."""

    def __init__(
        self,
        persistence_path: str | Path | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
        sanitizer: BilingualSanitizer | None = None,
        scorer: TrajectoryQualityScorer | None = None,
    ):
        self.persistence_path = Path(persistence_path) if persistence_path is not None else None
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sanitizer = sanitizer or BilingualSanitizer()
        self._scorer = scorer or TrajectoryQualityScorer()
        self._lock = threading.RLock()
        self._segments: dict[str, TrajectorySegment] = {}
        self._clusters: dict[tuple[str, str, str], EvidenceCluster] = {}
        self._quarantined: dict[str, TrajectorySegment] = {}
        if self.persistence_path is not None:
            self._load()

    @staticmethod
    def _normalized_key(segment: TrajectorySegment) -> str:
        text = "\n".join(f"{step.role.lower()}:{step.content}" for step in segment.steps)
        normalized = re.sub(r"\s+", " ", text).strip().casefold()
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    @staticmethod
    def _summary(segment: TrajectorySegment) -> str:
        return "\n".join(step.content for step in segment.steps)

    @staticmethod
    def _tier(occurrences: int, last_seen: datetime, now: datetime) -> MemoryTier:
        last_seen = _as_utc(last_seen)
        now = _as_utc(now)
        age = max(timedelta(0), now - last_seen)
        if age <= timedelta(days=7) and occurrences >= 3:
            return MemoryTier.HOT
        if age <= timedelta(days=30) or occurrences >= 2:
            return MemoryTier.WARM
        return MemoryTier.COLD

    def _persist(self, segment: TrajectorySegment) -> None:
        if self.persistence_path is None:
            return
        self.persistence_path.parent.mkdir(parents=True, exist_ok=True)
        record = {"schema_version": 1, "segment": json.loads(segment.model_dump_json())}
        with self.persistence_path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def _load(self) -> None:
        assert self.persistence_path is not None
        if not self.persistence_path.exists():
            return
        with self.persistence_path.open("r", encoding="utf-8") as stream:
            for line_number, line in enumerate(stream, start=1):
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                    if record.get("schema_version") != 1:
                        raise ValueError("unsupported schema version")
                    segment = TrajectorySegment.model_validate(record["segment"])
                    self._add_segment(segment, persist=False)
                except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                    raise ValueError(
                        f"Invalid trajectory JSONL record at line {line_number}."
                    ) from exc

    def _cluster_segment(self, segment: TrajectorySegment) -> EvidenceCluster:
        key = self._normalized_key(segment)
        scoped_key = (segment.owner_id, segment.project_scope, key)
        now = _as_utc(self._clock())
        current = self._clusters.get(scoped_key)
        source_ids = list(current.source_segment_ids) if current else []
        if segment.segment_id not in source_ids:
            source_ids.append(segment.segment_id)
        first_seen = min(
            current.first_seen_utc if current else segment.created_at_utc,
            segment.created_at_utc,
        )
        last_seen = max(
            current.last_seen_utc if current else segment.created_at_utc,
            segment.created_at_utc,
        )
        combined_class = segment.data_class
        combined_trust = segment.trust_tier
        combined_integrity = segment.integrity
        summary = self._summary(segment)
        if current is not None:
            if _CLASS_LEVEL[current.data_class] > _CLASS_LEVEL[combined_class]:
                combined_class = current.data_class
            if current.trust_tier == "EXTERNAL_UNTRUSTED":
                combined_trust = "EXTERNAL_UNTRUSTED"
            combined_integrity = min(current.integrity, segment.integrity)
            summary = current.summary
        cluster_id = hashlib.sha256(
            f"{segment.owner_id}\x00{segment.project_scope}\x00{key}".encode("utf-8")
        ).hexdigest()
        return EvidenceCluster(
            cluster_id=cluster_id,
            owner_id=segment.owner_id,
            project_scope=segment.project_scope,
            data_class=combined_class,
            trust_tier=combined_trust,
            integrity=combined_integrity,
            summary=summary,
            source_segment_ids=source_ids,
            occurrence_count=len(source_ids),
            memory_tier=self._tier(len(source_ids), last_seen, now),
            first_seen_utc=first_seen,
            last_seen_utc=last_seen,
        )

    def _add_segment(self, segment: TrajectorySegment, *, persist: bool) -> EvidenceCluster | None:
        if segment.segment_id in self._segments:
            return self._clusters.get(
                (segment.owner_id, segment.project_scope, self._normalized_key(segment))
            )
        scored = self._scorer.score(segment)
        # Re-sanitize at the persistence boundary in case an object was mutated
        # after construction; the segment's classification is never lowered.
        for step in scored.steps:
            text, count, classes = self._sanitizer.sanitize(
                step.content,
                data_class=scored.data_class,
            )
            step.content = text
            step.redaction_count += count
            step.detected_classes.update(classes)
        self._segments[scored.segment_id] = scored
        if scored.quarantined:
            self._quarantined[scored.segment_id] = scored
            cluster = None
        else:
            cluster = self._cluster_segment(scored)
            scoped_key = (
                scored.owner_id,
                scored.project_scope,
                self._normalized_key(scored),
            )
            self._clusters[scoped_key] = cluster
        if persist:
            self._persist(scored)
        return cluster

    def add_segment(self, segment: TrajectorySegment) -> EvidenceCluster | None:
        with self._lock:
            return self._add_segment(segment, persist=True)

    def consolidate(self, segments: Iterable[TrajectorySegment]) -> list[EvidenceCluster]:
        clusters = []
        for segment in segments:
            cluster = self.add_segment(segment)
            if cluster is not None:
                clusters.append(cluster)
        # Return each resulting cluster only once, even when inputs deduplicate.
        by_id = {cluster.cluster_id: cluster for cluster in clusters}
        return list(by_id.values())

    def query_clusters(
        self,
        owner_id: str,
        project_scope: str,
        *,
        max_data_class: DataClass | str = DataClass.D2_PRIVATE,
        include_quarantined: bool = False,
    ) -> list[EvidenceCluster]:
        if not isinstance(owner_id, str) or not owner_id.strip():
            return []
        if not isinstance(project_scope, str) or not project_scope.strip():
            return []
        try:
            maximum = BilingualSanitizer._class(max_data_class)
        except ValueError:
            return []
        with self._lock:
            found = [
                cluster
                for (cluster_owner, cluster_project, _), cluster in self._clusters.items()
                if cluster_owner == owner_id
                and cluster_project == project_scope
                and _CLASS_LEVEL[cluster.data_class] <= _CLASS_LEVEL[maximum]
            ]
            if include_quarantined:
                found.extend(
                    EvidenceCluster(
                        cluster_id=f"quarantined:{segment.segment_id}",
                        owner_id=segment.owner_id,
                        project_scope=segment.project_scope,
                        data_class=segment.data_class,
                        trust_tier=segment.trust_tier,
                        integrity=segment.integrity,
                        summary=self._summary(segment),
                        source_segment_ids=[segment.segment_id],
                        occurrence_count=1,
                        memory_tier=MemoryTier.COLD,
                        first_seen_utc=segment.created_at_utc,
                        last_seen_utc=segment.created_at_utc,
                        quarantined=True,
                        quarantine_reason=segment.quarantine_reason,
                    )
                    for segment in self._quarantined.values()
                    if segment.owner_id == owner_id
                    and segment.project_scope == project_scope
                    and _CLASS_LEVEL[segment.data_class] <= _CLASS_LEVEL[maximum]
                )
            return sorted(
                found,
                key=lambda cluster: (
                    cluster.quarantined,
                    {
                        MemoryTier.HOT: 0,
                        MemoryTier.WARM: 1,
                        MemoryTier.COLD: 2,
                    }[cluster.memory_tier],
                    -cluster.occurrence_count,
                    cluster.cluster_id,
                ),
            )

    def purge_owner_project(self, owner_id: str, project_scope: str) -> int:
        if not owner_id or not project_scope:
            return 0
        with self._lock:
            removed_ids = [
                segment_id
                for segment_id, segment in self._segments.items()
                if segment.owner_id == owner_id and segment.project_scope == project_scope
            ]
            for segment_id in removed_ids:
                self._segments.pop(segment_id, None)
                self._quarantined.pop(segment_id, None)
            self._clusters.clear()
            for segment in self._segments.values():
                if not segment.quarantined:
                    cluster = self._cluster_segment(segment)
                    self._clusters[
                        (segment.owner_id, segment.project_scope, self._normalized_key(segment))
                    ] = cluster
            if self.persistence_path is not None:
                self._rewrite_persistence()
            return len(removed_ids)

    def _rewrite_persistence(self) -> None:
        assert self.persistence_path is not None
        self.persistence_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                dir=self.persistence_path.parent,
                prefix=f"{self.persistence_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as stream:
                temp_path = Path(stream.name)
                for segment in self._segments.values():
                    record = {"schema_version": 1, "segment": json.loads(segment.model_dump_json())}
                    stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_path, self.persistence_path)
        finally:
            if temp_path is not None and temp_path.exists():
                temp_path.unlink()


__all__ = [
    "BilingualSanitizer",
    "DataClass",
    "EvidenceCluster",
    "ExperienceConsolidator",
    "MemoryTier",
    "TrajectoryQualityScorer",
    "TrajectorySegment",
    "TrajectorySegmenter",
    "TrajectoryStep",
]
