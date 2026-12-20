"""Capability-bounded worker execution with untrusted IFC provenance."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from core.security.ifc.labels import (
    Confidentiality,
    FlowLabel,
    Integrity,
    TaintEnvelope,
    compute_payload_sha256,
)

_MAX_GRANT_DURATION_SEC = 300
_PROTECTED_TOOLS = frozenset(
    {
        "founder_gate",
        "policy_gate",
        "host_shell",
        "db_admin",
        "memory_write_canonical",
        "model_promote",
    }
)
_PATH_KEYS = frozenset(
    {"path", "paths", "file", "files", "target", "workspace_relpath", "workspace_relpaths"}
)
_TOOL_KEYS = frozenset({"tool", "tool_name", "tools"})
_ACTION_KEYS = frozenset({"action", "operation"})
_URL_RE = re.compile(r"(?i)\b(?:https?|ftp)://[^\s\"'<>]+")
_ABSOLUTE_TEXT_PATH_RE = re.compile(
    r"(?<![\w:])/(?:[A-Za-z0-9_.@+-]+/)*[A-Za-z0-9_.@+-]+|"
    r"(?<![\w])[A-Za-z]:[\\/][^\s\"'<>]+|"
    r"\\\\[^\\\s]+\\[^\\\s]+"
)
_SENSITIVE_PATH_RE = re.compile(
    r"(?i)(?:^|[/\\\s\"'=])(?:\.env(?:\.[A-Za-z0-9_-]+)?|\.ssh)(?:$|[/\\\s\"'])|"
    r"(?:^|[/\\])\.git[/\\]config(?:$|[\s\"'])|"
    r"(?:^|[/\\])etc[/\\]"
)
_SENSITIVE_TEXT_PATTERNS = (
    re.compile(r"(?i)\b(?:postgres(?:ql)?|qdrant|neo4j|bolt|redis)://\S+"),
    re.compile(r"(?i)\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|password|passwd|secret|client[_-]?secret)\s*[:=]\s*\S+"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{12,}"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|AKIA[A-Z0-9]{16}|gh[pousr]_[A-Za-z0-9]{20,})\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
)
_ZERO_HASH = "0" * 64


class WorkerCapabilityError(PermissionError):
    """Raised when a grant does not authorize the requested worker task."""


class WorkerBoundaryError(PermissionError):
    """Raised when payload content crosses a workspace or secret boundary."""


class WorkerTimeoutError(TimeoutError):
    """Raised for invalid worker time budgets or a worker execution timeout."""


class WorkerRevokedError(WorkerCapabilityError):
    """Raised when a worker capability has been revoked."""


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("Worker grant timestamps must include a timezone.")
    return value.astimezone(UTC)


def _normalize_relative_path(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise WorkerBoundaryError("Workspace paths must be non-empty relative paths.")
    raw = value.strip().replace("\\", "/")
    posix = PurePosixPath(raw)
    windows = PureWindowsPath(value.strip())
    if posix.is_absolute() or windows.is_absolute() or re.match(r"^[A-Za-z]:", raw):
        raise WorkerBoundaryError("Absolute host paths are not permitted.")
    if any(part in {"..", ""} for part in raw.split("/")) or raw in {".", ""}:
        raise WorkerBoundaryError("Workspace path traversal is not permitted.")
    normalized = str(posix)
    if _SENSITIVE_PATH_RE.search(f"/{normalized}"):
        raise WorkerBoundaryError("Sensitive workspace targets are not permitted.")
    return normalized


class CapabilityGrant(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    grant_id: str = Field(min_length=1, max_length=160)
    task_id: str = Field(min_length=1, max_length=160)
    worker_id: str = Field(min_length=1, max_length=160)
    allowed_tools: frozenset[str] = Field(default_factory=frozenset)
    allowed_workspace_relpaths: frozenset[str] = Field(default_factory=frozenset)
    allow_network: bool = False
    max_duration_sec: int = Field(default=60, ge=1, le=_MAX_GRANT_DURATION_SEC)
    expires_at_utc: datetime
    revoked: bool = False

    @field_validator("allowed_tools")
    @classmethod
    def normalize_tools(cls, values: frozenset[str]) -> frozenset[str]:
        normalized = frozenset(value.strip().lower() for value in values if value.strip())
        if len(normalized) != len(values):
            raise ValueError("Allowed tool names must be non-empty strings.")
        return normalized

    @field_validator("allowed_workspace_relpaths")
    @classmethod
    def validate_paths(cls, values: frozenset[str]) -> frozenset[str]:
        return frozenset(_normalize_relative_path(value) for value in values)

    @field_validator("expires_at_utc")
    @classmethod
    def validate_expiry(cls, value: datetime) -> datetime:
        return _utc(value)

    @model_validator(mode="after")
    def reject_protected_tools(self) -> CapabilityGrant:
        protected = self.allowed_tools & _PROTECTED_TOOLS
        if protected:
            raise ValueError("Grants cannot authorize protected core tools.")
        return self


class WorkerTaskEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    task_id: str = Field(min_length=1, max_length=160)
    worker_id: str = Field(min_length=1, max_length=160)
    grant_id: str = Field(min_length=1, max_length=160)
    payload: dict[str, Any]
    workspace_relpaths: frozenset[str] = Field(default_factory=frozenset)
    confidentiality: Confidentiality = Confidentiality.PRIVATE
    integrity: Integrity = Integrity.UNTRUSTED_EXTERNAL
    taint_envelope: TaintEnvelope[Any] | None = None

    @field_validator("workspace_relpaths")
    @classmethod
    def validate_workspace_paths(cls, values: frozenset[str]) -> frozenset[str]:
        return frozenset(_normalize_relative_path(value) for value in values)

    @field_validator("integrity", mode="before")
    @classmethod
    def force_external_integrity(cls, _value: Any) -> Integrity:
        return Integrity.UNTRUSTED_EXTERNAL

    @model_validator(mode="after")
    def attach_taint_envelope(self) -> WorkerTaskEnvelope:
        confidentiality = max(self.confidentiality, Confidentiality.PRIVATE)
        label = FlowLabel(
            confidentiality=confidentiality,
            integrity=Integrity.UNTRUSTED_EXTERNAL,
            source_id=f"worker-task:{self.task_id}",
        )
        envelope = TaintEnvelope.wrap(
            self.payload,
            label,
            lineage_node_id=self.task_id,
            payload_ref=self.task_id,
            keep_payload=False,
        )
        object.__setattr__(self, "confidentiality", confidentiality)
        object.__setattr__(self, "integrity", Integrity.UNTRUSTED_EXTERNAL)
        object.__setattr__(self, "taint_envelope", envelope)
        return self


class WorkerArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    artifact_id: str = Field(default_factory=lambda: str(uuid4()))
    content: str = ""
    workspace_relpath: str | None = None
    sha256: str = ""
    integrity: Integrity = Integrity.UNTRUSTED_EXTERNAL
    taint_envelope: TaintEnvelope[Any] | None = None

    @field_validator("integrity", mode="before")
    @classmethod
    def force_external_integrity(cls, _value: Any) -> Integrity:
        return Integrity.UNTRUSTED_EXTERNAL

    @model_validator(mode="after")
    def stamp_untrusted_artifact(self) -> WorkerArtifact:
        digest = compute_payload_sha256(self.content)
        label = FlowLabel(
            confidentiality=Confidentiality.PRIVATE,
            integrity=Integrity.UNTRUSTED_EXTERNAL,
            source_id=f"worker-artifact:{self.artifact_id}",
        )
        envelope = TaintEnvelope.wrap(
            self.content,
            label,
            lineage_node_id=self.artifact_id,
            payload_ref=self.workspace_relpath or "",
            keep_payload=False,
        )
        object.__setattr__(self, "integrity", Integrity.UNTRUSTED_EXTERNAL)
        object.__setattr__(self, "sha256", digest)
        object.__setattr__(self, "taint_envelope", envelope)
        return self


class WorkerExecutionResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    task_id: str
    worker_id: str
    status: Literal["succeeded", "failed", "timed_out", "cancelled", "blocked"]
    artifacts: list[WorkerArtifact] = Field(default_factory=list)
    output_summary: str = ""
    error_code: str | None = None
    integrity: Integrity = Integrity.UNTRUSTED_EXTERNAL
    taint_envelope: TaintEnvelope[Any] | None = None

    @field_validator("integrity", mode="before")
    @classmethod
    def force_external_integrity(cls, _value: Any) -> Integrity:
        return Integrity.UNTRUSTED_EXTERNAL

    @model_validator(mode="after")
    def stamp_untrusted_result(self) -> WorkerExecutionResult:
        payload = {
            "task_id": self.task_id,
            "worker_id": self.worker_id,
            "status": self.status,
            "output_summary": self.output_summary,
            "artifacts": [artifact.sha256 for artifact in self.artifacts],
        }
        envelope = TaintEnvelope.wrap(
            payload,
            FlowLabel(
                confidentiality=Confidentiality.PRIVATE,
                integrity=Integrity.UNTRUSTED_EXTERNAL,
                source_id=f"worker-result:{self.task_id}",
            ),
            lineage_node_id=self.task_id,
            payload_ref=self.worker_id,
            keep_payload=False,
        )
        object.__setattr__(self, "integrity", Integrity.UNTRUSTED_EXTERNAL)
        object.__setattr__(self, "taint_envelope", envelope)
        return self


class ExecutionWorkerAdapter(Protocol):
    async def execute(self, task: WorkerTaskEnvelope) -> WorkerExecutionResult:
        """Execute one task within the adapter's isolated worker boundary."""


class WorkerAdapterRegistry:
    """Thread-safe, reversible registration of worker execution adapters."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._adapters: dict[str, ExecutionWorkerAdapter] = {}

    def register(
        self,
        worker_id: str,
        adapter: ExecutionWorkerAdapter,
        *,
        replace: bool = False,
    ) -> ExecutionWorkerAdapter | None:
        key = worker_id.strip()
        if not key:
            raise ValueError("worker_id must be non-empty.")
        if not callable(getattr(adapter, "execute", None)):
            raise TypeError("Worker adapter must expose an execute(task) method.")
        with self._lock:
            previous = self._adapters.get(key)
            if previous is not None and not replace:
                raise ValueError(f"Worker adapter {key!r} is already registered.")
            self._adapters[key] = adapter
            return previous

    def unregister(self, worker_id: str) -> ExecutionWorkerAdapter | None:
        with self._lock:
            return self._adapters.pop(worker_id.strip(), None)

    def get(self, worker_id: str) -> ExecutionWorkerAdapter | None:
        with self._lock:
            return self._adapters.get(worker_id.strip())

    def worker_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._adapters))


@dataclass(frozen=True)
class WorkerAuditEvent:
    seq: int
    timestamp_utc: str
    actor_id: str
    task_id: str
    worker_id: str
    grant_id: str
    event: str
    status: str
    reason_code: str | None
    prev_hash: str
    entry_hash: str

    def canonical_fields(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "timestamp_utc": self.timestamp_utc,
            "actor_id": self.actor_id,
            "task_id": self.task_id,
            "worker_id": self.worker_id,
            "grant_id": self.grant_id,
            "event": self.event,
            "status": self.status,
            "reason_code": self.reason_code,
            "prev_hash": self.prev_hash,
        }


def validate_grant(
    grant: CapabilityGrant,
    *,
    task_id: str | None = None,
    worker_id: str | None = None,
    now: datetime | None = None,
    revoked_grant_ids: frozenset[str] = frozenset(),
) -> None:
    if not isinstance(grant, CapabilityGrant):
        raise WorkerCapabilityError("A validated capability grant is required.")
    if grant.revoked or grant.grant_id in revoked_grant_ids:
        raise WorkerRevokedError("Worker capability has been revoked.")
    if grant.expires_at_utc <= _utc(now or datetime.now(UTC)):
        raise WorkerCapabilityError("Worker capability has expired.")
    if task_id is not None and grant.task_id != task_id:
        raise WorkerCapabilityError("Worker capability is bound to a different task.")
    if worker_id is not None and grant.worker_id != worker_id:
        raise WorkerCapabilityError("Worker capability is bound to a different worker.")
    if not 1 <= grant.max_duration_sec <= _MAX_GRANT_DURATION_SEC:
        raise WorkerCapabilityError("Worker capability duration exceeds policy.")
    if grant.allowed_tools & _PROTECTED_TOOLS:
        raise WorkerCapabilityError("Worker capability includes a protected core tool.")
    for path in grant.allowed_workspace_relpaths:
        _normalize_relative_path(path)


def _walk_payload(
    value: Any,
    *,
    key: str,
    grant: CapabilityGrant,
    workspace_root: Path | None,
    allowed_paths: frozenset[str],
    depth: int,
    budget: list[int],
) -> None:
    budget[0] += 1
    if depth > 16 or budget[0] > 10000:
        raise WorkerBoundaryError("Worker payload exceeds structural limits.")
    normalized_key = key.strip().lower()
    if normalized_key in _TOOL_KEYS:
        tools = value if isinstance(value, (list, tuple, set, frozenset)) else [value]
        for tool in tools:
            if not isinstance(tool, str):
                raise WorkerBoundaryError("Worker tool names must be strings.")
            name = tool.strip().lower()
            if name in _PROTECTED_TOOLS:
                raise WorkerBoundaryError("Protected core tools cannot be delegated.")
            if name not in grant.allowed_tools:
                raise WorkerCapabilityError("Requested tool is outside the worker grant.")
    if normalized_key in _ACTION_KEYS and isinstance(value, str):
        if value.strip().lower() in _PROTECTED_TOOLS:
            raise WorkerBoundaryError("Protected core operations cannot be delegated.")
    if normalized_key in {"network", "allow_network"} and value is True and not grant.allow_network:
        raise WorkerCapabilityError("Network access is not authorized by the worker grant.")
    if normalized_key in _PATH_KEYS:
        if value is None:
            return
        paths = value if isinstance(value, (list, tuple, set, frozenset)) else [value]
        for raw_path in paths:
            if not isinstance(raw_path, str):
                raise WorkerBoundaryError("Workspace paths must be strings.")
            _validate_workspace_path(
                raw_path,
                workspace_root=workspace_root,
                allowed_paths=allowed_paths,
            )
        return
    if isinstance(value, Mapping):
        for child_key, child_value in value.items():
            if not isinstance(child_key, str):
                raise WorkerBoundaryError("Worker payload keys must be strings.")
            _walk_payload(
                child_value,
                key=child_key,
                grant=grant,
                workspace_root=workspace_root,
                allowed_paths=allowed_paths,
                depth=depth + 1,
                budget=budget,
            )
        return
    if isinstance(value, (list, tuple)):
        for child_value in value:
            _walk_payload(
                child_value,
                key="",
                grant=grant,
                workspace_root=workspace_root,
                allowed_paths=allowed_paths,
                depth=depth + 1,
                budget=budget,
            )
        return
    if isinstance(value, str):
        _validate_text(value, grant)
        return
    if value is not None and not isinstance(value, (bool, int, float)):
        raise WorkerBoundaryError("Worker payload must contain JSON-compatible values.")


def _validate_workspace_path(
    raw_path: str,
    *,
    workspace_root: Path | None,
    allowed_paths: frozenset[str],
) -> None:
    relative = _normalize_relative_path(raw_path)
    if not any(
        relative == allowed or relative.startswith(f"{allowed}/")
        for allowed in allowed_paths
    ):
        raise WorkerCapabilityError("Workspace path is outside the worker grant.")
    if workspace_root is None:
        raise WorkerBoundaryError("Workspace root is required for path validation.")
    root = workspace_root.expanduser().resolve()
    target = (root / Path(*PurePosixPath(relative).parts)).resolve(strict=False)
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise WorkerBoundaryError("Workspace symlink escapes are not permitted.") from exc
    authorized_roots = [
        (root / Path(*PurePosixPath(allowed).parts)).resolve(strict=False)
        for allowed in allowed_paths
        if relative == allowed or relative.startswith(f"{allowed}/")
    ]
    if not any(_is_relative_to(target, allowed_root) for allowed_root in authorized_roots):
        raise WorkerBoundaryError("Workspace symlink escapes the granted path scope.")


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _validate_text(text: str, grant: CapabilityGrant) -> None:
    for pattern in _SENSITIVE_TEXT_PATTERNS:
        if pattern.search(text):
            raise WorkerBoundaryError("Worker payload contains a secret or database credential.")
    if _SENSITIVE_PATH_RE.search(text):
        raise WorkerBoundaryError("Worker payload references a sensitive host target.")
    without_urls = _URL_RE.sub("", text)
    if _ABSOLUTE_TEXT_PATH_RE.search(without_urls):
        raise WorkerBoundaryError("Absolute host paths are not permitted.")
    if not grant.allow_network and _URL_RE.search(text):
        raise WorkerCapabilityError("Network access is not authorized by the worker grant.")
    if re.search(r"(?i)(?:^|[/\\])\.\.(?:[/\\]|$)", text):
        raise WorkerBoundaryError("Workspace path traversal is not permitted.")


def validate_worker_payload(
    payload: Any,
    grant: CapabilityGrant,
    workspace: str | Path | None = None,
    *,
    task_id: str | None = None,
    worker_id: str | None = None,
    revoked_grant_ids: frozenset[str] = frozenset(),
) -> None:
    validate_grant(
        grant,
        task_id=task_id,
        worker_id=worker_id,
        revoked_grant_ids=revoked_grant_ids,
    )
    if isinstance(payload, BaseModel):
        payload = payload.model_dump(mode="python")
    if not isinstance(payload, Mapping):
        raise WorkerBoundaryError("Worker payload must be a mapping.")
    root = Path(workspace) if workspace is not None else None
    declared_paths = payload.get("workspace_relpaths", ())
    if not isinstance(declared_paths, (list, tuple, set, frozenset)):
        raise WorkerBoundaryError("Declared workspace paths must be a collection.")
    explicit_paths = frozenset(_normalize_relative_path(path) for path in declared_paths)
    all_allowed_paths = grant.allowed_workspace_relpaths
    for path in explicit_paths:
        _validate_workspace_path(
            path,
            workspace_root=root,
            allowed_paths=all_allowed_paths,
        )
    _walk_payload(
        payload,
        key="",
        grant=grant,
        workspace_root=root,
        allowed_paths=all_allowed_paths,
        depth=0,
        budget=[0],
    )


class GovernedWorkerDispatcher:
    """Executes registered adapters only within short-lived capability grants."""

    def __init__(
        self,
        registry: WorkerAdapterRegistry | None = None,
        *,
        workspace: str | Path,
        clock: Any = None,
    ):
        self.registry = registry or WorkerAdapterRegistry()
        self.workspace = Path(workspace).expanduser().resolve()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = threading.RLock()
        self._revoked_grants: set[str] = set()
        self._active_tasks: dict[str, tuple[asyncio.Task[Any], asyncio.AbstractEventLoop]] = {}
        self._audit_events: list[WorkerAuditEvent] = []

    def _record(
        self,
        *,
        event: str,
        task_id: str,
        worker_id: str,
        grant_id: str,
        status: str,
        reason_code: str | None = None,
        actor_id: str | None = None,
    ) -> WorkerAuditEvent:
        with self._lock:
            previous = self._audit_events[-1].entry_hash if self._audit_events else _ZERO_HASH
            timestamp = _utc(self._clock()).isoformat()
            candidate = WorkerAuditEvent(
                seq=len(self._audit_events) + 1,
                timestamp_utc=timestamp,
                actor_id=actor_id or worker_id,
                task_id=task_id,
                worker_id=worker_id,
                grant_id=grant_id,
                event=event,
                status=status,
                reason_code=reason_code,
                prev_hash=previous,
                entry_hash="",
            )
            digest = hashlib.sha256(
                json.dumps(
                    candidate.canonical_fields(),
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode("utf-8")
            ).hexdigest()
            entry = WorkerAuditEvent(
                **{**candidate.canonical_fields(), "entry_hash": digest}
            )
            self._audit_events.append(entry)
            return entry

    @property
    def audit_events(self) -> tuple[WorkerAuditEvent, ...]:
        with self._lock:
            return tuple(self._audit_events)

    def verify_audit_chain(self) -> bool:
        with self._lock:
            previous = _ZERO_HASH
            for index, event in enumerate(self._audit_events, start=1):
                if event.seq != index or event.prev_hash != previous:
                    return False
                digest = hashlib.sha256(
                    json.dumps(
                        event.canonical_fields(),
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=False,
                    ).encode("utf-8")
                ).hexdigest()
                if digest != event.entry_hash:
                    return False
                previous = event.entry_hash
            return True

    def revoke_grant(
        self,
        grant_id: str,
        *,
        actor_id: str = "system",
        reason: str = "revoked",
    ) -> bool:
        grant_key = grant_id.strip()
        if not grant_key:
            raise ValueError("grant_id must be non-empty.")
        with self._lock:
            newly_revoked = grant_key not in self._revoked_grants
            self._revoked_grants.add(grant_key)
            active = self._active_tasks.get(grant_key)
        if active is not None:
            task, loop = active
            loop.call_soon_threadsafe(task.cancel)
        self._record(
            event="grant_revoked",
            task_id="",
            worker_id="",
            grant_id=grant_key,
            status="revoked",
            reason_code=re.sub(r"[^a-zA-Z0-9_.-]", "_", reason)[:80] or "revoked",
            actor_id=actor_id,
        )
        return newly_revoked

    @staticmethod
    def _blocked_result(task: WorkerTaskEnvelope, reason_code: str) -> WorkerExecutionResult:
        return WorkerExecutionResult(
            task_id=task.task_id,
            worker_id=task.worker_id,
            status="blocked",
            error_code=reason_code,
        )

    async def dispatch(
        self,
        task: WorkerTaskEnvelope,
        grant: CapabilityGrant,
        *,
        timeout_sec: float | None = None,
    ) -> WorkerExecutionResult:
        try:
            validate_grant(
                grant,
                task_id=task.task_id,
                worker_id=task.worker_id,
                now=self._clock(),
                revoked_grant_ids=self._revoked_snapshot(),
            )
            if task.grant_id != grant.grant_id:
                raise WorkerCapabilityError("Task envelope is bound to a different grant.")
            if timeout_sec is not None and timeout_sec <= 0:
                raise WorkerTimeoutError("Worker timeout must be positive.")
            validate_worker_payload(
                {
                    "payload": task.payload,
                    "workspace_relpaths": sorted(task.workspace_relpaths),
                },
                grant,
                self.workspace,
                task_id=task.task_id,
                worker_id=task.worker_id,
                revoked_grant_ids=self._revoked_snapshot(),
            )
            adapter = self.registry.get(task.worker_id)
            if adapter is None:
                raise WorkerCapabilityError("No adapter is registered for this worker.")
        except WorkerRevokedError:
            self._record(
                event="dispatch_denied",
                task_id=task.task_id,
                worker_id=task.worker_id,
                grant_id=grant.grant_id,
                status="blocked",
                reason_code="grant_revoked",
            )
            return self._blocked_result(task, "grant_revoked")
        except WorkerTimeoutError:
            self._record(
                event="dispatch_denied",
                task_id=task.task_id,
                worker_id=task.worker_id,
                grant_id=grant.grant_id,
                status="blocked",
                reason_code="invalid_timeout",
            )
            return self._blocked_result(task, "invalid_timeout")
        except WorkerCapabilityError:
            self._record(
                event="dispatch_denied",
                task_id=task.task_id,
                worker_id=task.worker_id,
                grant_id=grant.grant_id if isinstance(grant, CapabilityGrant) else "",
                status="blocked",
                reason_code="capability_denied",
            )
            return self._blocked_result(task, "capability_denied")
        except WorkerBoundaryError:
            self._record(
                event="dispatch_denied",
                task_id=task.task_id,
                worker_id=task.worker_id,
                grant_id=grant.grant_id,
                status="blocked",
                reason_code="boundary_denied",
            )
            return self._blocked_result(task, "boundary_denied")

        budget = min(float(grant.max_duration_sec), timeout_sec or float(grant.max_duration_sec))
        loop = asyncio.get_running_loop()
        with self._lock:
            if grant.grant_id in self._revoked_grants:
                self._record(
                    event="dispatch_denied",
                    task_id=task.task_id,
                    worker_id=task.worker_id,
                    grant_id=grant.grant_id,
                    status="blocked",
                    reason_code="grant_revoked",
                )
                return self._blocked_result(task, "grant_revoked")
            execution = loop.create_task(adapter.execute(task))
            self._active_tasks[grant.grant_id] = (execution, loop)
        self._record(
            event="dispatch_started",
            task_id=task.task_id,
            worker_id=task.worker_id,
            grant_id=grant.grant_id,
            status="started",
        )
        try:
            raw_result = await asyncio.wait_for(execution, timeout=budget)
        except (asyncio.TimeoutError, TimeoutError):
            self._record(
                event="dispatch_finished",
                task_id=task.task_id,
                worker_id=task.worker_id,
                grant_id=grant.grant_id,
                status="timed_out",
                reason_code="worker_timeout",
            )
            return WorkerExecutionResult(
                task_id=task.task_id,
                worker_id=task.worker_id,
                status="timed_out",
                error_code="worker_timeout",
            )
        except asyncio.CancelledError:
            self._record(
                event="dispatch_finished",
                task_id=task.task_id,
                worker_id=task.worker_id,
                grant_id=grant.grant_id,
                status="cancelled",
                reason_code="worker_cancelled",
            )
            return WorkerExecutionResult(
                task_id=task.task_id,
                worker_id=task.worker_id,
                status="cancelled",
                error_code="worker_cancelled",
            )
        except Exception as exc:
            self._record(
                event="dispatch_finished",
                task_id=task.task_id,
                worker_id=task.worker_id,
                grant_id=grant.grant_id,
                status="failed",
                reason_code=f"adapter_error_{type(exc).__name__}",
            )
            return WorkerExecutionResult(
                task_id=task.task_id,
                worker_id=task.worker_id,
                status="failed",
                error_code=f"adapter_error_{type(exc).__name__}",
            )
        finally:
            with self._lock:
                if self._active_tasks.get(grant.grant_id, (None, None))[0] is execution:
                    self._active_tasks.pop(grant.grant_id, None)

        try:
            normalized = self._normalize_result(raw_result, task)
            validate_worker_payload(
                {
                    "output_summary": normalized.output_summary,
                    "artifacts": [
                        {
                            "content": artifact.content,
                            "workspace_relpath": artifact.workspace_relpath,
                        }
                        for artifact in normalized.artifacts
                    ],
                },
                grant,
                self.workspace,
                task_id=task.task_id,
                worker_id=task.worker_id,
                revoked_grant_ids=self._revoked_snapshot(),
            )
        except (WorkerBoundaryError, WorkerCapabilityError, TypeError, ValueError):
            self._record(
                event="dispatch_finished",
                task_id=task.task_id,
                worker_id=task.worker_id,
                grant_id=grant.grant_id,
                status="blocked",
                reason_code="result_boundary_denied",
            )
            return self._blocked_result(task, "result_boundary_denied")

        self._record(
            event="dispatch_finished",
            task_id=task.task_id,
            worker_id=task.worker_id,
            grant_id=grant.grant_id,
            status=normalized.status,
        )
        return normalized

    @staticmethod
    def _normalize_result(raw_result: Any, task: WorkerTaskEnvelope) -> WorkerExecutionResult:
        if isinstance(raw_result, WorkerExecutionResult):
            payload = raw_result.model_dump(mode="python", exclude={"taint_envelope"})
        elif isinstance(raw_result, Mapping):
            payload = dict(raw_result)
        else:
            raise TypeError("Worker adapter returned an unsupported result type.")
        payload.setdefault("task_id", task.task_id)
        payload.setdefault("worker_id", task.worker_id)
        payload.setdefault("status", "succeeded")
        return WorkerExecutionResult.model_validate(payload)

    def _revoked_snapshot(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._revoked_grants)


__all__ = [
    "CapabilityGrant",
    "ExecutionWorkerAdapter",
    "GovernedWorkerDispatcher",
    "WorkerAdapterRegistry",
    "WorkerArtifact",
    "WorkerAuditEvent",
    "WorkerBoundaryError",
    "WorkerCapabilityError",
    "WorkerExecutionResult",
    "WorkerRevokedError",
    "WorkerTaskEnvelope",
    "WorkerTimeoutError",
    "validate_grant",
    "validate_worker_payload",
]
