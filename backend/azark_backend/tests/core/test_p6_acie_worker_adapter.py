from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from core.security.ifc.labels import Confidentiality, FlowLabel, Integrity
from core.acie.worker_adapter import (
    CapabilityGrant,
    GovernedWorkerDispatcher,
    WorkerAdapterRegistry,
    WorkerArtifact,
    WorkerBoundaryError,
    WorkerCapabilityError,
    WorkerExecutionResult,
    WorkerRevokedError,
    WorkerTaskEnvelope,
    validate_grant,
    validate_worker_payload,
)


class CountingAdapter:
    def __init__(self, result: WorkerExecutionResult | dict | None = None):
        self.calls = 0
        self.started = asyncio.Event()
        self.result = result

    async def execute(self, task: WorkerTaskEnvelope):
        self.calls += 1
        self.started.set()
        if self.result is not None:
            return self.result
        return WorkerExecutionResult(
            task_id=task.task_id,
            worker_id=task.worker_id,
            status="succeeded",
            output_summary="completed",
        )


class WaitingAdapter:
    def __init__(self):
        self.started = asyncio.Event()

    async def execute(self, task: WorkerTaskEnvelope):
        self.started.set()
        await asyncio.Event().wait()


def _grant(
    *,
    grant_id: str = "grant-1",
    expires_at_utc: datetime | None = None,
    allowed_tools: frozenset[str] = frozenset({"read_file"}),
    allowed_workspace_relpaths: frozenset[str] = frozenset({"workspace"}),
    max_duration_sec: int = 2,
) -> CapabilityGrant:
    return CapabilityGrant(
        grant_id=grant_id,
        task_id="task-1",
        worker_id="worker-1",
        allowed_tools=allowed_tools,
        allowed_workspace_relpaths=allowed_workspace_relpaths,
        max_duration_sec=max_duration_sec,
        expires_at_utc=expires_at_utc or datetime.now(UTC) + timedelta(minutes=5),
    )


def _task(
    grant: CapabilityGrant,
    *,
    payload: dict | None = None,
    paths: frozenset[str] = frozenset(),
) -> WorkerTaskEnvelope:
    return WorkerTaskEnvelope(
        task_id=grant.task_id,
        worker_id=grant.worker_id,
        grant_id=grant.grant_id,
        payload=payload or {"tool": "read_file", "path": "workspace/input.txt"},
        workspace_relpaths=paths,
    )


@pytest.mark.parametrize(
    "tool",
    [
        "founder_gate",
        "policy_gate",
        "host_shell",
        "db_admin",
        "memory_write_canonical",
        "model_promote",
    ],
)
def test_grants_cannot_authorize_protected_core_tools(tool: str):
    with pytest.raises(ValidationError):
        _grant(allowed_tools=frozenset({tool}))


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        "config/.env.production",
        ".ssh/id_ed25519",
        ".git/config",
        "../outside.txt",
        "workspace/../../outside.txt",
        "/etc/passwd",
        "C:\\Windows\\system.ini",
    ],
)
def test_grant_rejects_sensitive_or_escaping_paths(path: str):
    with pytest.raises((ValidationError, WorkerBoundaryError)):
        _grant(allowed_workspace_relpaths=frozenset({path}))


@pytest.mark.parametrize(
    "payload",
    [
        {"tool": "host_shell"},
        {"action": "model_promote"},
        {"network": True},
        {"path": ".env"},
        {"path": ".ssh/config"},
        {"path": "../outside.txt"},
        {"path": "/etc/passwd"},
        {"connection": "postgresql://user:password@db.internal/app"},
        {"connection": "qdrant://user:password@db.internal/collection"},
        {"connection": "neo4j://user:password@db.internal"},
        {"api_key": "sk-abcdefghijklmnopqrstuvwxyz123456"},
        {"access_token": "Bearer abcdefghijklmnopqrstuvwxyz123456"},
    ],
)
def test_payload_boundary_blocks_sensitive_requests(tmp_path: Path, payload: dict):
    grant = _grant()
    with pytest.raises((WorkerBoundaryError, WorkerCapabilityError)):
        validate_worker_payload(payload, grant, tmp_path, task_id=grant.task_id, worker_id=grant.worker_id)


def test_symlink_escape_is_rejected(tmp_path: Path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = workspace / "workspace"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is unavailable on this platform.")

    grant = _grant()
    with pytest.raises(WorkerBoundaryError, match="symlink"):
        validate_worker_payload(
            {"path": "workspace/secret.txt"},
            grant,
            workspace,
            task_id=grant.task_id,
            worker_id=grant.worker_id,
        )


def test_symlink_cannot_escape_granted_path_within_workspace(tmp_path: Path):
    workspace = tmp_path / "workspace"
    allowed = workspace / "allowed"
    private = workspace / "private"
    allowed.mkdir(parents=True)
    private.mkdir()
    link = allowed / "linked"
    try:
        link.symlink_to(private, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is unavailable on this platform.")

    grant = _grant(allowed_workspace_relpaths=frozenset({"allowed"}))
    with pytest.raises(WorkerBoundaryError, match="granted path scope"):
        validate_worker_payload(
            {"path": "allowed/linked/secret.txt"},
            grant,
            workspace,
            task_id=grant.task_id,
            worker_id=grant.worker_id,
        )


@pytest.mark.asyncio
async def test_expired_and_revoked_grants_fail_before_adapter_invocation(tmp_path: Path):
    registry = WorkerAdapterRegistry()
    adapter = CountingAdapter()
    registry.register("worker-1", adapter)
    dispatcher = GovernedWorkerDispatcher(registry, workspace=tmp_path)

    expired = _grant(expires_at_utc=datetime.now(UTC) - timedelta(seconds=1))
    expired_result = await dispatcher.dispatch(_task(expired), expired)
    assert expired_result.status == "blocked"
    assert expired_result.error_code == "capability_denied"
    assert adapter.calls == 0

    active = _grant(grant_id="revoked-grant")
    assert dispatcher.revoke_grant(active.grant_id) is True
    revoked_result = await dispatcher.dispatch(_task(active), active)
    assert revoked_result.status == "blocked"
    assert revoked_result.error_code == "grant_revoked"
    assert adapter.calls == 0
    with pytest.raises(WorkerRevokedError):
        validate_grant(active, revoked_grant_ids=frozenset({active.grant_id}))


@pytest.mark.asyncio
async def test_dispatch_enforces_timeout_and_external_cancellation(tmp_path: Path):
    registry = WorkerAdapterRegistry()
    waiting = WaitingAdapter()
    registry.register("worker-1", waiting)
    dispatcher = GovernedWorkerDispatcher(registry, workspace=tmp_path)

    timed = _grant(grant_id="timeout-grant", max_duration_sec=1)
    timeout_result = await dispatcher.dispatch(_task(timed), timed, timeout_sec=0.02)
    assert timeout_result.status == "timed_out"
    assert timeout_result.integrity == Integrity.UNTRUSTED_EXTERNAL

    cancelled_grant = _grant(grant_id="cancel-grant", max_duration_sec=2)
    waiting.started.clear()
    dispatch_task = asyncio.create_task(
        dispatcher.dispatch(_task(cancelled_grant), cancelled_grant)
    )
    await asyncio.wait_for(waiting.started.wait(), timeout=1)
    dispatch_task.cancel()
    cancelled_result = await asyncio.wait_for(dispatch_task, timeout=1)
    assert cancelled_result.status == "cancelled"
    assert cancelled_result.integrity == Integrity.UNTRUSTED_EXTERNAL
    assert dispatcher.verify_audit_chain() is True


@pytest.mark.asyncio
async def test_revocation_cancels_an_active_worker(tmp_path: Path):
    registry = WorkerAdapterRegistry()
    waiting = WaitingAdapter()
    registry.register("worker-1", waiting)
    dispatcher = GovernedWorkerDispatcher(registry, workspace=tmp_path)
    grant = _grant(grant_id="active-revoke", max_duration_sec=5)

    dispatch_task = asyncio.create_task(dispatcher.dispatch(_task(grant), grant))
    await asyncio.wait_for(waiting.started.wait(), timeout=1)
    assert dispatcher.revoke_grant(grant.grant_id, actor_id="owner") is True
    result = await asyncio.wait_for(dispatch_task, timeout=1)

    assert result.status == "cancelled"
    assert dispatcher.verify_audit_chain() is True


@pytest.mark.asyncio
async def test_worker_outputs_are_always_untrusted_and_audit_chain_detects_tampering(tmp_path: Path):
    grant = _grant(allowed_workspace_relpaths=frozenset({"workspace", "out"}))
    artifact = WorkerArtifact(
        content="verified-looking output",
        workspace_relpath="out/result.txt",
        integrity=Integrity.OWNER_SIGNED,
    )
    attempted_elevation = WorkerExecutionResult(
        task_id=grant.task_id,
        worker_id=grant.worker_id,
        status="succeeded",
        artifacts=[artifact],
        output_summary="finished",
        integrity=Integrity.OWNER_SIGNED,
    )
    assert artifact.integrity == Integrity.UNTRUSTED_EXTERNAL
    assert artifact.taint_envelope is not None
    assert artifact.taint_envelope.label.integrity == Integrity.UNTRUSTED_EXTERNAL
    assert attempted_elevation.integrity == Integrity.UNTRUSTED_EXTERNAL
    assert attempted_elevation.taint_envelope is not None
    assert attempted_elevation.taint_envelope.label.integrity == Integrity.UNTRUSTED_EXTERNAL

    registry = WorkerAdapterRegistry()
    adapter = CountingAdapter(attempted_elevation.model_dump(mode="python", exclude={"taint_envelope"}))
    registry.register("worker-1", adapter)
    dispatcher = GovernedWorkerDispatcher(registry, workspace=tmp_path)
    result = await dispatcher.dispatch(_task(grant), grant)
    assert result.status == "succeeded"
    assert result.integrity == Integrity.UNTRUSTED_EXTERNAL
    assert result.artifacts[0].integrity == Integrity.UNTRUSTED_EXTERNAL
    assert dispatcher.verify_audit_chain() is True

    object.__setattr__(dispatcher.audit_events[0], "status", "tampered")
    assert dispatcher.verify_audit_chain() is False


def test_registry_registration_and_removal_are_reversible():
    registry = WorkerAdapterRegistry()
    first = CountingAdapter()
    assert registry.register("worker-1", first) is None
    assert registry.get("worker-1") is first
    assert registry.unregister("worker-1") is first
    assert registry.get("worker-1") is None

    second = CountingAdapter()
    assert registry.register("worker-1", second) is None
    assert registry.get("worker-1") is second


def test_worker_task_taint_uses_requested_ifc_types():
    grant = _grant()
    task = _task(grant)
    assert task.integrity == Integrity.UNTRUSTED_EXTERNAL
    assert task.taint_envelope is not None
    assert isinstance(task.taint_envelope.label, FlowLabel)
    assert task.taint_envelope.label.confidentiality == Confidentiality.PRIVATE
    assert task.taint_envelope.label.integrity == Integrity.UNTRUSTED_EXTERNAL

    public_request = WorkerTaskEnvelope(
        task_id=grant.task_id,
        worker_id=grant.worker_id,
        grant_id=grant.grant_id,
        payload={},
        confidentiality=Confidentiality.PUBLIC,
    )
    assert public_request.confidentiality == Confidentiality.PRIVATE
    assert public_request.taint_envelope.label.confidentiality == Confidentiality.PRIVATE
