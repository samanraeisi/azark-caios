"""Bi-Temporal Live Memory Store with Fail-Closed Retrieval ACL.

Implements append-only bi-temporal memory assertions tracking both:
- Valid time (world truth window): ``[valid_from, valid_to)`` (UTC)
- Transaction / ingestion time (system knowledge window): ``[ingested_at, invalidated_at)`` (UTC)

Every assertion carries a mandatory ``RetrievalACL`` envelope enforced fail-closed
on every ``query_at`` and ``history`` call. Denied record contents are never
returned or leaked in audit summaries.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Classification = Literal["PUBLIC", "INTERNAL", "PRIVATE", "SECRET"]

CLASSIFICATION_RANK: dict[str, int] = {
    "PUBLIC": 0,
    "INTERNAL": 1,
    "PRIVATE": 2,
    "SECRET": 3,
}


def _to_utc(value: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC."""
    if not isinstance(value, datetime):
        raise TypeError(f"Expected datetime, got {type(value).__name__}.")
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _dt_to_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return _to_utc(value).isoformat()


def _dt_from_iso(value: str | None) -> datetime | None:
    if value is None:
        return None
    return _to_utc(datetime.fromisoformat(value))


def _intervals_overlap(
    start_a: datetime,
    end_a: datetime | None,
    start_b: datetime,
    end_b: datetime | None,
) -> bool:
    """Return True iff half-open intervals [start_a, end_a) and [start_b, end_b) overlap."""
    cond_ab = end_a is None or start_b < end_a
    cond_ba = end_b is None or start_a < end_b
    return cond_ab and cond_ba


def _in_window(
    target: datetime,
    start: datetime,
    end: datetime | None,
) -> bool:
    """Return True iff start <= target < (end or +inf)."""
    return start <= target and (end is None or target < end)


class RetrievalACL(BaseModel):
    """Mandatory Access Control envelope attached to every bi-temporal record."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    owner_id: str = Field(min_length=1)
    tenant_or_scope: str = Field(min_length=1)
    classification: Classification
    allowed_principals: frozenset[str] = Field(default_factory=frozenset)
    allowed_purposes: frozenset[str] = Field(default_factory=frozenset)

    @field_validator("owner_id", "tenant_or_scope")
    @classmethod
    def _validate_non_empty_str(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("ACL string fields must be non-empty.")
        return stripped

    @field_validator("classification")
    @classmethod
    def _validate_classification(cls, value: str) -> str:
        if value not in CLASSIFICATION_RANK:
            raise ValueError(f"Unsupported classification {value!r}.")
        return value

    @field_validator("allowed_principals", "allowed_purposes", mode="before")
    @classmethod
    def _coerce_frozenset(cls, value: Any) -> frozenset[str]:
        if isinstance(value, (str, bytes)):
            raise ValueError("ACL sets must be collections of strings, not a bare string.")
        if not isinstance(value, (frozenset, set, list, tuple)):
            raise ValueError("ACL sets must be frozenset/set/list/tuple of non-empty strings.")
        cleaned: set[str] = set()
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("ACL set entries must be non-empty strings.")
            cleaned.add(item.strip())
        return frozenset(cleaned)


class BiTemporalRecord(BaseModel):
    """Append-only bi-temporal memory assertion with lineage and ACL envelope."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    record_id: str = Field(default_factory=lambda: f"btr-{uuid4().hex}")
    fact_key: str = Field(min_length=1)
    version: int = Field(default=1, ge=1)
    supersedes_id: str | None = None
    superseded_by_id: str | None = None

    valid_from: datetime
    valid_to: datetime | None = None
    ingested_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    invalidated_at: datetime | None = None

    content: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    source_ref: str = ""
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)

    acl: RetrievalACL

    retracted: bool = False
    retraction_reason: str | None = None
    retracted_by: str | None = None

    @field_validator("fact_key")
    @classmethod
    def _validate_fact_key(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("fact_key must be non-empty.")
        return stripped

    @field_validator("valid_from", "ingested_at")
    @classmethod
    def _normalize_required_dt(cls, value: datetime) -> datetime:
        return _to_utc(value)

    @field_validator("valid_to", "invalidated_at")
    @classmethod
    def _normalize_optional_dt(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _to_utc(value)

    @model_validator(mode="after")
    def _validate_windows(self) -> BiTemporalRecord:
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise ValueError("valid_to must be greater than or equal to valid_from.")
        if self.invalidated_at is not None and self.invalidated_at < self.ingested_at:
            raise ValueError("invalidated_at must be greater than or equal to ingested_at.")
        return self


class RetrievalDecision(BaseModel):
    """Structured audit envelope returned by ``query_at`` without leaking denied content."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    records: list[BiTemporalRecord] = Field(default_factory=list)
    returned: int = 0
    denied_by_acl: int = 0
    filtered_by_time: int = 0
    filtered_by_scope: int = 0
    filtered_by_key: int = 0
    denial_reasons: dict[str, int] = Field(default_factory=dict)
    queried_valid_at: datetime
    queried_known_at: datetime
    caller_principal: str
    caller_clearance: str
    purpose: str


class _TimelineSlice(BaseModel):
    """Immutable bi-temporal rectangle referencing a logical ``record_id``.

    Splitting active rectangles on supersede/retract preserves true SQL:2011
    bi-temporality (including retroactive corrections and mid-interval updates)
    while keeping logical ``history()`` chains clean (one entry per version).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    slice_id: str = Field(default_factory=lambda: f"bts-{uuid4().hex}")
    record_id: str
    fact_key: str
    tenant_or_scope: str
    valid_from: datetime
    valid_to: datetime | None = None
    ingested_at: datetime
    invalidated_at: datetime | None = None

    @field_validator("valid_from", "ingested_at")
    @classmethod
    def _normalize_req(cls, value: datetime) -> datetime:
        return _to_utc(value)

    @field_validator("valid_to", "invalidated_at")
    @classmethod
    def _normalize_opt(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _to_utc(value)


class _StoredEntry:
    """Internal wrapper retaining raw entries so tampered/malformed ACLs fail closed."""

    __slots__ = ("record_id", "fact_key", "record", "malformed")

    def __init__(
        self,
        *,
        record_id: str,
        fact_key: str,
        record: BiTemporalRecord | None,
        malformed: bool = False,
    ) -> None:
        self.record_id = record_id
        self.fact_key = fact_key
        self.record = record
        self.malformed = malformed


def _is_valid_non_empty_frozenset_field(value: Any) -> bool:
    if not isinstance(value, frozenset):
        return False
    return all(isinstance(item, str) and bool(item.strip()) for item in value)


def _evaluate_acl(
    record: BiTemporalRecord | None,
    *,
    malformed_flag: bool = False,
    caller_principal: Any,
    caller_clearance: Any,
    purpose: Any,
    owner_clearance: bool = False,
) -> tuple[bool, str]:
    """Fail-closed ACL evaluator. Returns ``(allowed, reason_code)``."""
    if malformed_flag or record is None:
        return False, "malformed_acl"

    acl = getattr(record, "acl", None)
    if acl is None or not isinstance(acl, RetrievalACL):
        return False, "malformed_acl"

    owner_id = getattr(acl, "owner_id", None)
    tenant_or_scope = getattr(acl, "tenant_or_scope", None)
    classification = getattr(acl, "classification", None)
    allowed_principals = getattr(acl, "allowed_principals", None)
    allowed_purposes = getattr(acl, "allowed_purposes", None)

    if (
        not isinstance(owner_id, str)
        or not owner_id.strip()
        or not isinstance(tenant_or_scope, str)
        or not tenant_or_scope.strip()
        or not isinstance(classification, str)
        or classification not in CLASSIFICATION_RANK
        or not _is_valid_non_empty_frozenset_field(allowed_principals)
        or not _is_valid_non_empty_frozenset_field(allowed_purposes)
    ):
        return False, "malformed_acl"

    if not isinstance(caller_principal, str) or not caller_principal.strip():
        return False, "invalid_caller_principal"
    principal = caller_principal.strip()

    if not isinstance(caller_clearance, str) or caller_clearance not in CLASSIFICATION_RANK:
        return False, "invalid_caller_clearance"

    if not isinstance(purpose, str) or not purpose.strip():
        return False, "invalid_purpose"
    req_purpose = purpose.strip()

    if CLASSIFICATION_RANK[classification] > CLASSIFICATION_RANK[caller_clearance]:
        return False, "insufficient_clearance"

    is_explicit_owner = bool(owner_clearance) and principal == owner_id
    if principal not in allowed_principals and not is_explicit_owner:
        return False, "principal_not_allowed"

    if req_purpose not in allowed_purposes:
        return False, "purpose_not_allowed"

    return True, "allowed"


def _parse_entry_from_payload(record_id: str, fact_key: str, raw_json: str) -> _StoredEntry:
    """Parse a persisted record payload; malformed ACL/schema becomes fail-closed."""
    try:
        data = json.loads(raw_json)
        if not isinstance(data, dict):
            return _StoredEntry(record_id=record_id, fact_key=fact_key, record=None, malformed=True)
        record = BiTemporalRecord.model_validate(data)
        return _StoredEntry(
            record_id=record.record_id,
            fact_key=record.fact_key,
            record=record,
            malformed=False,
        )
    except Exception:
        return _StoredEntry(record_id=record_id, fact_key=fact_key, record=None, malformed=True)


class BiTemporalMemoryStore:
    """Thread-safe append-only bi-temporal store with optional SQLite/JSON persistence."""

    _SQLITE_SCHEMA = """
    CREATE TABLE IF NOT EXISTS bitemporal_records (
        record_id TEXT PRIMARY KEY,
        fact_key TEXT NOT NULL,
        version INTEGER NOT NULL,
        payload TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_btr_fact_key
        ON bitemporal_records(fact_key);

    CREATE TABLE IF NOT EXISTS bitemporal_slices (
        slice_id TEXT PRIMARY KEY,
        record_id TEXT NOT NULL,
        fact_key TEXT NOT NULL,
        tenant_or_scope TEXT NOT NULL,
        valid_from TEXT NOT NULL,
        valid_to TEXT,
        ingested_at TEXT NOT NULL,
        invalidated_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_bts_fact_key
        ON bitemporal_slices(fact_key);
    """

    def __init__(self, db_path: str | Path | None = None) -> None:
        self._lock = threading.RLock()
        self._db_path: Path | None = Path(db_path).expanduser() if db_path is not None else None
        self._mode: Literal["memory", "sqlite", "json"] = "memory"
        self._conn: sqlite3.Connection | None = None

        self._entries: dict[str, _StoredEntry] = {}
        self._entry_order: list[str] = []
        self._slices: list[_TimelineSlice] = []

        if self._db_path is not None:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            if self._db_path.suffix.casefold() == ".json":
                self._mode = "json"
                self._load_json()
            else:
                self._mode = "sqlite"
                self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
                self._conn.row_factory = sqlite3.Row
                with self._lock:
                    self._conn.execute("PRAGMA journal_mode=WAL;")
                    self._conn.executescript(self._SQLITE_SCHEMA)
                    self._conn.commit()
                    self._load_sqlite()

    @property
    def backend_mode(self) -> str:
        """Truthful storage mode: ``memory`` | ``sqlite`` | ``json``."""
        return self._mode

    @property
    def is_persistent(self) -> bool:
        """True only when backed by SQLite or JSON on disk."""
        return self._mode in {"sqlite", "json"}

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __enter__(self) -> BiTemporalMemoryStore:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def _ensure_open(self) -> None:
        if self._mode == "sqlite" and self._conn is None:
            raise RuntimeError("BiTemporalMemoryStore is closed.")

    def _load_sqlite(self) -> None:
        assert self._conn is not None
        self._entries.clear()
        self._entry_order.clear()
        self._slices.clear()

        rec_rows = self._conn.execute(
            "SELECT record_id, fact_key, payload FROM bitemporal_records ORDER BY rowid ASC"
        ).fetchall()
        for row in rec_rows:
            entry = _parse_entry_from_payload(row["record_id"], row["fact_key"], row["payload"])
            self._entries[entry.record_id] = entry
            self._entry_order.append(entry.record_id)

        slice_rows = self._conn.execute(
            """
            SELECT slice_id, record_id, fact_key, tenant_or_scope,
                   valid_from, valid_to, ingested_at, invalidated_at
            FROM bitemporal_slices
            ORDER BY rowid ASC
            """
        ).fetchall()
        for row in slice_rows:
            self._slices.append(
                _TimelineSlice(
                    slice_id=row["slice_id"],
                    record_id=row["record_id"],
                    fact_key=row["fact_key"],
                    tenant_or_scope=row["tenant_or_scope"],
                    valid_from=_dt_from_iso(row["valid_from"]),  # type: ignore[arg-type]
                    valid_to=_dt_from_iso(row["valid_to"]),
                    ingested_at=_dt_from_iso(row["ingested_at"]),  # type: ignore[arg-type]
                    invalidated_at=_dt_from_iso(row["invalidated_at"]),
                )
            )

    def _load_json(self) -> None:
        self._entries.clear()
        self._entry_order.clear()
        self._slices.clear()

        if self._db_path is None or not self._db_path.exists():
            return
        raw = json.loads(self._db_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return
        for item in raw.get("records", []):
            if not isinstance(item, dict):
                continue
            rid = str(item.get("record_id", f"malformed-{uuid4().hex}"))
            fkey = str(item.get("fact_key", ""))
            entry = _parse_entry_from_payload(rid, fkey, json.dumps(item))
            self._entries[rid] = entry
            self._entry_order.append(rid)

        for item in raw.get("slices", []):
            if not isinstance(item, dict):
                continue
            self._slices.append(_TimelineSlice.model_validate(item))

    def _persist_json_locked(self) -> None:
        if self._db_path is None:
            return
        records_payload: list[dict[str, Any]] = []
        for rid in self._entry_order:
            entry = self._entries[rid]
            if entry.record is not None:
                records_payload.append(entry.record.model_dump(mode="json"))
            else:
                records_payload.append(
                    {"record_id": entry.record_id, "fact_key": entry.fact_key, "malformed": True}
                )
        data = {
            "records": records_payload,
            "slices": [s.model_dump(mode="json") for s in self._slices],
        }
        encoded = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self._db_path.parent),
            prefix=f".{self._db_path.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(encoded)
            os.replace(tmp_name, self._db_path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def _persist_sqlite_mutations_locked(
        self,
        *,
        upserted_records: list[BiTemporalRecord],
        updated_slices: list[_TimelineSlice],
        inserted_slices: list[_TimelineSlice],
    ) -> None:
        assert self._conn is not None
        with self._conn:
            for rec in upserted_records:
                payload = json.dumps(rec.model_dump(mode="json"), sort_keys=True)
                self._conn.execute(
                    """
                    INSERT INTO bitemporal_records (record_id, fact_key, version, payload)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(record_id) DO UPDATE SET
                        fact_key = excluded.fact_key,
                        version = excluded.version,
                        payload = excluded.payload
                    """,
                    (rec.record_id, rec.fact_key, rec.version, payload),
                )
            for slc in updated_slices:
                self._conn.execute(
                    "UPDATE bitemporal_slices SET invalidated_at = ? WHERE slice_id = ?",
                    (_dt_to_iso(slc.invalidated_at), slc.slice_id),
                )
            for slc in inserted_slices:
                self._conn.execute(
                    """
                    INSERT INTO bitemporal_slices (
                        slice_id, record_id, fact_key, tenant_or_scope,
                        valid_from, valid_to, ingested_at, invalidated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        slc.slice_id,
                        slc.record_id,
                        slc.fact_key,
                        slc.tenant_or_scope,
                        _dt_to_iso(slc.valid_from),
                        _dt_to_iso(slc.valid_to),
                        _dt_to_iso(slc.ingested_at),
                        _dt_to_iso(slc.invalidated_at),
                    ),
                )

    def ingest(
        self,
        fact_key: str,
        content: str,
        *,
        acl: RetrievalACL,
        valid_from: datetime | None = None,
        valid_to: datetime | None = None,
        ingested_at: datetime | None = None,
        metadata: dict[str, Any] | None = None,
        source_ref: str = "",
        confidence: float = 1.0,
        record_id: str | None = None,
    ) -> BiTemporalRecord:
        """Append a new bi-temporal assertion, non-destructively superseding overlaps."""
        if not isinstance(acl, RetrievalACL):
            raise ValueError("A valid RetrievalACL instance is required for ingest.")

        clean_key = fact_key.strip() if isinstance(fact_key, str) else ""
        if not clean_key:
            raise ValueError("fact_key must be non-empty.")

        tx_time = _to_utc(ingested_at) if ingested_at is not None else datetime.now(UTC)
        vf = _to_utc(valid_from) if valid_from is not None else tx_time
        vt = _to_utc(valid_to) if valid_to is not None else None
        if vt is not None and vt < vf:
            raise ValueError("valid_to must be greater than or equal to valid_from.")

        new_id = record_id if record_id else f"btr-{uuid4().hex}"

        with self._lock:
            self._ensure_open()
            if new_id in self._entries:
                raise ValueError(f"Record ID {new_id!r} already exists.")

            existing_versions = [
                entry.record.version
                for rid in self._entry_order
                if (entry := self._entries[rid]).record is not None
                and entry.record.fact_key == clean_key
                and entry.record.acl.tenant_or_scope == acl.tenant_or_scope
            ]
            next_version = (max(existing_versions) + 1) if existing_versions else 1

            overlapping_indices: list[int] = []
            for idx, slc in enumerate(self._slices):
                if (
                    slc.invalidated_at is None
                    and slc.fact_key == clean_key
                    and slc.tenant_or_scope == acl.tenant_or_scope
                    and _intervals_overlap(slc.valid_from, slc.valid_to, vf, vt)
                ):
                    overlapping_indices.append(idx)

            supersedes_id: str | None = None
            superseded_record_ids: list[str] = []
            seen_rids: set[str] = set()
            for idx in overlapping_indices:
                rid = self._slices[idx].record_id
                if rid not in seen_rids:
                    seen_rids.add(rid)
                    superseded_record_ids.append(rid)

            if superseded_record_ids:
                supersedes_id = max(
                    superseded_record_ids,
                    key=lambda rid: (
                        self._entries[rid].record.version
                        if self._entries[rid].record is not None
                        else 0,
                        self._entries[rid].record.ingested_at
                        if self._entries[rid].record is not None
                        else datetime.min.replace(tzinfo=UTC),
                    ),
                )

            new_record = BiTemporalRecord(
                record_id=new_id,
                fact_key=clean_key,
                version=next_version,
                supersedes_id=supersedes_id,
                superseded_by_id=None,
                valid_from=vf,
                valid_to=vt,
                ingested_at=tx_time,
                invalidated_at=None,
                content=content,
                metadata=dict(metadata) if metadata is not None else {},
                source_ref=source_ref,
                confidence=confidence,
                acl=acl,
            )

            upserted_records: list[BiTemporalRecord] = []
            updated_slices: list[_TimelineSlice] = []
            inserted_slices: list[_TimelineSlice] = []

            for idx in overlapping_indices:
                old_slice = self._slices[idx]
                close_tx = max(tx_time, old_slice.ingested_at)
                closed_slice = old_slice.model_copy(update={"invalidated_at": close_tx})
                self._slices[idx] = closed_slice
                updated_slices.append(closed_slice)

                if old_slice.valid_from < vf:
                    prefix_slice = _TimelineSlice(
                        record_id=old_slice.record_id,
                        fact_key=old_slice.fact_key,
                        tenant_or_scope=old_slice.tenant_or_scope,
                        valid_from=old_slice.valid_from,
                        valid_to=vf,
                        ingested_at=close_tx,
                        invalidated_at=None,
                    )
                    self._slices.append(prefix_slice)
                    inserted_slices.append(prefix_slice)

                if vt is not None and (old_slice.valid_to is None or vt < old_slice.valid_to):
                    suffix_slice = _TimelineSlice(
                        record_id=old_slice.record_id,
                        fact_key=old_slice.fact_key,
                        tenant_or_scope=old_slice.tenant_or_scope,
                        valid_from=vt,
                        valid_to=old_slice.valid_to,
                        ingested_at=close_tx,
                        invalidated_at=None,
                    )
                    self._slices.append(suffix_slice)
                    inserted_slices.append(suffix_slice)

            for rid in superseded_record_ids:
                entry = self._entries[rid]
                if entry.record is None:
                    continue
                old_rec = entry.record
                updates: dict[str, Any] = {
                    "invalidated_at": max(tx_time, old_rec.ingested_at),
                    "superseded_by_id": new_record.record_id,
                }
                if old_rec.valid_from < vf and (old_rec.valid_to is None or vf < old_rec.valid_to):
                    updates["valid_to"] = vf
                updated_rec = old_rec.model_copy(update=updates)
                self._entries[rid] = _StoredEntry(
                    record_id=rid,
                    fact_key=updated_rec.fact_key,
                    record=updated_rec,
                    malformed=False,
                )
                upserted_records.append(updated_rec)

            new_slice = _TimelineSlice(
                record_id=new_record.record_id,
                fact_key=new_record.fact_key,
                tenant_or_scope=new_record.acl.tenant_or_scope,
                valid_from=vf,
                valid_to=vt,
                ingested_at=tx_time,
                invalidated_at=None,
            )
            self._entries[new_record.record_id] = _StoredEntry(
                record_id=new_record.record_id,
                fact_key=new_record.fact_key,
                record=new_record,
                malformed=False,
            )
            self._entry_order.append(new_record.record_id)
            self._slices.append(new_slice)
            upserted_records.append(new_record)
            inserted_slices.append(new_slice)

            if self._mode == "sqlite":
                self._persist_sqlite_mutations_locked(
                    upserted_records=upserted_records,
                    updated_slices=updated_slices,
                    inserted_slices=inserted_slices,
                )
            elif self._mode == "json":
                self._persist_json_locked()

            return new_record

    def retract(
        self,
        fact_key: str,
        *,
        as_of: datetime | None = None,
        reason: str = "",
        actor: str = "",
        retracted_at: datetime | None = None,
        scope_filter: str | None = None,
    ) -> list[BiTemporalRecord]:
        """Non-destructively close validity windows for ``fact_key`` starting at ``as_of``."""
        clean_key = fact_key.strip() if isinstance(fact_key, str) else ""
        if not clean_key:
            raise ValueError("fact_key must be non-empty.")

        tx_time = _to_utc(retracted_at) if retracted_at is not None else datetime.now(UTC)
        close_at = _to_utc(as_of) if as_of is not None else tx_time

        with self._lock:
            self._ensure_open()

            target_indices: list[int] = []
            for idx, slc in enumerate(self._slices):
                if (
                    slc.invalidated_at is None
                    and slc.fact_key == clean_key
                    and (scope_filter is None or slc.tenant_or_scope == scope_filter)
                    and (slc.valid_to is None or close_at < slc.valid_to)
                ):
                    target_indices.append(idx)

            if not target_indices:
                return []

            for idx in target_indices:
                if tx_time < self._slices[idx].ingested_at:
                    raise ValueError("retracted_at cannot precede record ingestion time.")

            updated_slices: list[_TimelineSlice] = []
            inserted_slices: list[_TimelineSlice] = []
            affected_rids: list[str] = []
            seen: set[str] = set()

            for idx in target_indices:
                old_slice = self._slices[idx]
                closed_slice = old_slice.model_copy(update={"invalidated_at": tx_time})
                self._slices[idx] = closed_slice
                updated_slices.append(closed_slice)

                if old_slice.valid_from < close_at:
                    prefix_slice = _TimelineSlice(
                        record_id=old_slice.record_id,
                        fact_key=old_slice.fact_key,
                        tenant_or_scope=old_slice.tenant_or_scope,
                        valid_from=old_slice.valid_from,
                        valid_to=close_at,
                        ingested_at=tx_time,
                        invalidated_at=None,
                    )
                    self._slices.append(prefix_slice)
                    inserted_slices.append(prefix_slice)

                if old_slice.record_id not in seen:
                    seen.add(old_slice.record_id)
                    affected_rids.append(old_slice.record_id)

            retracted_records: list[BiTemporalRecord] = []
            for rid in affected_rids:
                entry = self._entries[rid]
                if entry.record is None:
                    continue
                old_rec = entry.record
                new_valid_to = max(old_rec.valid_from, close_at)
                if old_rec.valid_to is not None:
                    new_valid_to = min(old_rec.valid_to, new_valid_to)
                updated_rec = old_rec.model_copy(
                    update={
                        "valid_to": new_valid_to,
                        "invalidated_at": tx_time,
                        "retracted": True,
                        "retraction_reason": reason,
                        "retracted_by": actor,
                    }
                )
                self._entries[rid] = _StoredEntry(
                    record_id=rid,
                    fact_key=updated_rec.fact_key,
                    record=updated_rec,
                    malformed=False,
                )
                retracted_records.append(updated_rec)

            if self._mode == "sqlite":
                self._persist_sqlite_mutations_locked(
                    upserted_records=retracted_records,
                    updated_slices=updated_slices,
                    inserted_slices=inserted_slices,
                )
            elif self._mode == "json":
                self._persist_json_locked()

            return retracted_records

    def query_at(
        self,
        *,
        valid_at: datetime,
        known_at: datetime,
        caller_principal: str,
        caller_clearance: str,
        purpose: str,
        scope_filter: str | None = None,
        fact_key: str | None = None,
        owner_clearance: bool = False,
    ) -> RetrievalDecision:
        """Query facts active at ``(valid_at, known_at)`` with fail-closed ACL checks."""
        vt = _to_utc(valid_at)
        kt = _to_utc(known_at)

        returned_records: list[BiTemporalRecord] = []
        denied_by_acl = 0
        filtered_by_time = 0
        filtered_by_scope = 0
        filtered_by_key = 0
        denial_reasons: dict[str, int] = {}

        def _deny(reason: str) -> None:
            nonlocal denied_by_acl
            denied_by_acl += 1
            denial_reasons[reason] = denial_reasons.get(reason, 0) + 1

        with self._lock:
            self._ensure_open()

            matched_slices_by_record: dict[str, _TimelineSlice] = {}
            records_with_slices: set[str] = set()
            for slc in self._slices:
                records_with_slices.add(slc.record_id)
                if fact_key is not None and slc.fact_key != fact_key:
                    continue
                if scope_filter is not None and slc.tenant_or_scope != scope_filter:
                    continue
                if _in_window(vt, slc.valid_from, slc.valid_to) and _in_window(
                    kt, slc.ingested_at, slc.invalidated_at
                ):
                    matched_slices_by_record[slc.record_id] = slc

            for rid in self._entry_order:
                entry = self._entries[rid]
                if fact_key is not None and entry.fact_key != fact_key:
                    filtered_by_key += 1
                    continue

                if entry.malformed or entry.record is None:
                    _deny("malformed_acl")
                    continue

                record = entry.record
                if scope_filter is not None:
                    rec_scope = getattr(record.acl, "tenant_or_scope", None)
                    if not isinstance(rec_scope, str) or not rec_scope.strip():
                        _deny("malformed_acl")
                        continue
                    if rec_scope != scope_filter:
                        filtered_by_scope += 1
                        continue

                if rid in records_with_slices:
                    in_bi_temporal_window = rid in matched_slices_by_record
                else:
                    in_bi_temporal_window = _in_window(
                        vt, record.valid_from, record.valid_to
                    ) and _in_window(kt, record.ingested_at, record.invalidated_at)

                if not in_bi_temporal_window:
                    filtered_by_time += 1
                    continue

                allowed, reason = _evaluate_acl(
                    record,
                    malformed_flag=entry.malformed,
                    caller_principal=caller_principal,
                    caller_clearance=caller_clearance,
                    purpose=purpose,
                    owner_clearance=owner_clearance,
                )
                if not allowed:
                    _deny(reason)
                    continue

                returned_records.append(record)

        returned_records.sort(key=lambda r: (r.valid_from, r.ingested_at, r.version, r.record_id))
        return RetrievalDecision(
            records=returned_records,
            returned=len(returned_records),
            denied_by_acl=denied_by_acl,
            filtered_by_time=filtered_by_time,
            filtered_by_scope=filtered_by_scope,
            filtered_by_key=filtered_by_key,
            denial_reasons=denial_reasons,
            queried_valid_at=vt,
            queried_known_at=kt,
            caller_principal=caller_principal if isinstance(caller_principal, str) else "",
            caller_clearance=caller_clearance if isinstance(caller_clearance, str) else "",
            purpose=purpose if isinstance(purpose, str) else "",
        )

    def history(
        self,
        fact_key: str,
        *,
        caller_principal: str,
        caller_clearance: str,
        purpose: str,
        scope_filter: str | None = None,
        owner_clearance: bool = False,
    ) -> list[BiTemporalRecord]:
        """Return the chronological version chain for ``fact_key``, ACL-filtered fail-closed."""
        clean_key = fact_key.strip() if isinstance(fact_key, str) else ""
        if not clean_key:
            return []

        results: list[BiTemporalRecord] = []
        with self._lock:
            self._ensure_open()
            for rid in self._entry_order:
                entry = self._entries[rid]
                if entry.fact_key != clean_key:
                    continue
                if entry.malformed or entry.record is None:
                    continue
                record = entry.record
                if scope_filter is not None and record.acl.tenant_or_scope != scope_filter:
                    continue
                allowed, _ = _evaluate_acl(
                    record,
                    malformed_flag=entry.malformed,
                    caller_principal=caller_principal,
                    caller_clearance=caller_clearance,
                    purpose=purpose,
                    owner_clearance=owner_clearance,
                )
                if allowed:
                    results.append(record)

        results.sort(key=lambda r: (r.version, r.ingested_at, r.valid_from, r.record_id))
        return results


__all__ = [
    "CLASSIFICATION_RANK",
    "BiTemporalMemoryStore",
    "BiTemporalRecord",
    "Classification",
    "RetrievalACL",
    "RetrievalDecision",
]
