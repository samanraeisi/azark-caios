from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.testclient import TestClient

from core.communication.ws_manager import WebSocketManager
from core.learning.ci_feedback import PersistentLearningRepository
from core.learning.schemas import (
    LearningArtifact,
    LearningConfidence,
    LearningState,
    LearningType,
)
from core.operator.mcp_toolset_bridge import _normalize_server_entry, load_mcp_server_configs
from core.security.egress.audit import NetworkPolicyAuditEvent
from core.security.egress.audit import NetworkAuditLedger
from core.security.egress.sqlite_store import SQLiteNetworkAuditStore
from core.security.egress.types import NetworkProfile
from core.security.execution_context import TrustedExecutionRegistry
from core.security.policy_gate import (
    ApprovalStatus,
    PendingApprovalStore,
    PolicyGate,
    StoredApprovalRequest,
)
from core.security.tool_audit import (
    OperatorToolAuditLedger,
    ToolAuditOutcome,
    ToolExecutionAuditEvent,
)
from core.security.tool_audit.sqlite_store import SQLiteToolAuditStore
from nexus.infrastructure.adapters.mcp_adapter import McpNexusAdapter, McpServerRegistration


def _resolve_ci_bash() -> str | None:
    """Return a usable bash executable, never the WSL launcher.

    On Windows runners ``shutil.which("bash")`` resolves to
    ``C:\\Windows\\System32\\bash.exe`` (the WSL launcher), which cannot
    open Windows paths and may have no distro installed. Git for Windows
    ships a real bash; prefer it explicitly.
    """
    if os.name != "nt":
        return shutil.which("bash")
    candidates: list[Path] = []
    for env_var in ("ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(env_var)
        if root:
            candidates.extend(
                [
                    Path(root) / "Git" / "bin" / "bash.exe",
                    Path(root) / "Git" / "usr" / "bin" / "bash.exe",
                ]
            )
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(Path(local_app_data) / "Programs" / "Git" / "bin" / "bash.exe")
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    found = shutil.which("bash")
    if found and "system32" not in found.lower():
        return found
    return None


def test_approval_and_single_use_grant_survive_restart_as_one_transaction(tmp_path: Path) -> None:
    db_path = str(tmp_path / "security.sqlite3")

    async def approve_request():
        registry = TrustedExecutionRegistry(db_path)
        store = PendingApprovalStore(storage_path=db_path)
        request = StoredApprovalRequest(
            request_id="request-persistent-1",
            task_id="trusted-task",
            session_id="session-1",
            tool_name="workspace.read",
            tool_arguments={"path": "README.md"},
            action_fingerprint="fingerprint-1",
        )
        await store.add_request(request)
        gate = PolicyGate(registry=registry, store=store)
        grant = await gate.process_dashboard_decision(
            request_id=request.request_id,
            action="approve",
            task_id="untrusted-task-override",
            decided_by="operator-1",
            reason="Verified the requested read operation.",
        )
        assert grant is not None
        store.close()
        registry.close()
        return grant

    grant = asyncio.run(approve_request())
    reopened_registry = TrustedExecutionRegistry(db_path)
    reopened_store = PendingApprovalStore(storage_path=db_path)
    reopened_request = asyncio.run(reopened_store.get_request("request-persistent-1"))
    approval_history = asyncio.run(reopened_store.get_history("request-persistent-1"))
    assert reopened_request is not None
    assert reopened_request.status is ApprovalStatus.APPROVED
    assert reopened_request.task_id == "trusted-task"
    assert str(reopened_request.issued_grant_id) == str(grant.grant_id)
    assert [item.status for item in approval_history] == [
        ApprovalStatus.PENDING,
        ApprovalStatus.APPROVED,
    ]
    assert reopened_registry.get_grant(grant.grant_id) is not None
    assert reopened_registry.verify_and_consume(
        grant.grant_id,
        "fingerprint-1",
        "workspace.read",
        "trusted-task",
        "request-persistent-1",
    ) == (True, None)
    reopened_registry.close()
    reopened_store.close()

    replay_registry = TrustedExecutionRegistry(db_path)
    assert replay_registry.verify_and_consume(
        grant.grant_id,
        "fingerprint-1",
        "workspace.read",
        "trusted-task",
        "request-persistent-1",
    )[0] is False
    replay_registry.close()


def test_grant_consumption_is_atomic_across_registry_instances(tmp_path: Path) -> None:
    db_path = str(tmp_path / "shared-security.sqlite3")
    issuer = TrustedExecutionRegistry(db_path)
    first = TrustedExecutionRegistry(db_path)
    second = TrustedExecutionRegistry(db_path)
    grant = issuer.issue_grant(
        tool_name="workspace.write",
        task_id="task-atomic",
        action_id="action-atomic",
        fingerprint="fingerprint-atomic",
    )

    def consume(registry: TrustedExecutionRegistry):
        return registry.verify_and_consume(
            grant.grant_id,
            "fingerprint-atomic",
            "workspace.write",
            "task-atomic",
            "action-atomic",
        )[0]

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(consume, (first, second)))
    assert sorted(results) == [False, True]
    issuer.close()
    first.close()
    second.close()


def test_sqlite_audit_stores_redact_and_recover_tool_and_network_events(tmp_path: Path) -> None:
    db_path = str(tmp_path / "audit.sqlite3")
    tool_store = SQLiteToolAuditStore(db_path)
    tool_event = ToolExecutionAuditEvent(
        tool_name="workspace.read",
        risk_level="LOW",
        outcome=ToolAuditOutcome.FAILED_EXECUTION,
        sanitized_args={"api_key": "do-not-persist-this"},
        error_message="Request failed with Bearer secret-token-value",
    )
    assert tool_store.store_event_sync(tool_event.model_dump()) is True
    asyncio.run(tool_store.disconnect())

    network_store = SQLiteNetworkAuditStore(db_path)
    network_event = NetworkPolicyAuditEvent(
        session_id="session-audit",
        task_id="task-audit",
        requested_profile=NetworkProfile.ISOLATED,
        authorized_profile=NetworkProfile.ISOLATED,
        effective_network_mode="isolated",
        decision_source="system_default",
        reason="Authorization: Bearer another-secret-token",
    )
    assert network_store.store_event_sync(network_event.model_dump()) is True
    asyncio.run(network_store.disconnect())

    recovered_tools = SQLiteToolAuditStore(db_path)
    tool_events = asyncio.run(recovered_tools.query_events(task_id="unscoped"))
    assert len(tool_events) == 1
    assert tool_events[0]["sanitized_args"]["api_key"] == "[REDACTED]"
    assert "[REDACTED]" in tool_events[0]["error_message"]
    assert "secret-token-value" not in json.dumps(tool_events)

    recovered_network = SQLiteNetworkAuditStore(db_path)
    network_events = asyncio.run(recovered_network.query_events(task_id="task-audit"))
    assert len(network_events) == 1
    assert "[REDACTED]" in network_events[0]["reason"]
    assert "another-secret-token" not in json.dumps(network_events)
    with sqlite3.connect(db_path) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE network_audit_events SET task_id = ? WHERE event_id = ?",
                ("tampered", network_events[0]["event_id"]),
            )
    asyncio.run(recovered_tools.disconnect())
    asyncio.run(recovered_network.disconnect())


def test_audit_ledgers_persist_locally_before_returning(tmp_path: Path) -> None:
    db_path = str(tmp_path / "ledger-audit.sqlite3")
    tool_store = SQLiteToolAuditStore(db_path)
    network_store = SQLiteNetworkAuditStore(db_path)
    previous_tool_store = OperatorToolAuditLedger._store
    previous_tool_local = OperatorToolAuditLedger._local_store
    previous_network_store = NetworkAuditLedger._store
    previous_network_local = NetworkAuditLedger._local_store
    try:
        OperatorToolAuditLedger.set_store(None)
        OperatorToolAuditLedger.set_local_store(tool_store)
        NetworkAuditLedger.set_store(None)
        NetworkAuditLedger.set_local_store(network_store)

        OperatorToolAuditLedger.record(
            ToolExecutionAuditEvent(
                task_id="ledger-tool-task",
                tool_name="workspace.read",
                risk_level="LOW",
                outcome=ToolAuditOutcome.ALLOWED,
            )
        )
        NetworkAuditLedger.record(
            NetworkPolicyAuditEvent(
                session_id="ledger-network-session",
                task_id="ledger-network-task",
                requested_profile=NetworkProfile.ISOLATED,
                authorized_profile=NetworkProfile.ISOLATED,
                effective_network_mode="isolated",
                decision_source="system_default",
            )
        )

        tool_events = asyncio.run(
            OperatorToolAuditLedger.get_recent_events_async(task_id="ledger-tool-task")
        )
        network_events = asyncio.run(
            NetworkAuditLedger.get_recent_events_async(task_id="ledger-network-task")
        )
        assert len(tool_events) == 1
        assert len(network_events) == 1
    finally:
        OperatorToolAuditLedger.set_store(previous_tool_store)
        OperatorToolAuditLedger.set_local_store(previous_tool_local)
        NetworkAuditLedger.set_store(previous_network_store)
        NetworkAuditLedger.set_local_store(previous_network_local)
        asyncio.run(tool_store.disconnect())
        asyncio.run(network_store.disconnect())


def test_websocket_broadcast_redacts_secret_bearing_payloads() -> None:
    manager = WebSocketManager()
    app = FastAPI()

    @app.websocket("/events")
    async def websocket_events(websocket: WebSocket) -> None:
        await manager.connect(websocket)
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            manager.disconnect(websocket)

    with TestClient(app) as client:
        with client.websocket_connect("/events") as websocket:
            manager.broadcast_sync(
                {
                    "type": "security.event",
                    "data": {
                        "authorization": "Bearer do-not-send-this-token",
                        "detail": "api_key=ghp_abcdefghijklmnopqrstuvwxyz123456",
                    },
                }
            )
            received = websocket.receive_json()
    assert received["data"]["authorization"] == "[REDACTED]"
    assert "ghp_abcdefghijklmnopqrstuvwxyz123456" not in json.dumps(received)


def test_mcp_config_is_exact_portable_and_unresolved_values_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AZARK_MCP_NODE_ROOT", str(tmp_path / "node"))
    monkeypatch.setenv("AZARK_WORKSPACE_ROOT", str(tmp_path / "workspace"))
    monkeypatch.setenv("AZARK_MCP_WRAPPER_ROOT", str(tmp_path / "wrappers"))
    config_path = Path(__file__).resolve().parents[2] / "core" / "mcp" / "mcp_servers.json"
    raw_config = json.loads(config_path.read_text(encoding="utf-8"))
    enabled_entries = [entry for entry in raw_config["servers"] if entry.get("enabled")]
    assert enabled_entries
    assert all(entry["allowed_tools"] and "*" not in entry["allowed_tools"] for entry in enabled_entries)
    assert "/home/" not in config_path.read_text(encoding="utf-8")

    normalized = load_mcp_server_configs(config_path)
    assert normalized
    assert all(config["allowed_tools"] and "*" not in config["allowed_tools"] for config in normalized)
    assert all(str(tmp_path) in " ".join([config["command"], *config["args"]]) for config in normalized)

    monkeypatch.delenv("AZARK_MISSING_ROOT", raising=False)
    assert _normalize_server_entry(
        {"server_id": "wildcard", "command": ["echo"], "allowed_tools": ["*"]}
    ) is None
    assert _normalize_server_entry(
        {
            "server_id": "unresolved",
            "command": ["${AZARK_MISSING_ROOT}/server"],
            "allowed_tools": ["read_file"],
        }
    ) is None

    adapter = McpNexusAdapter()
    with pytest.raises(ValueError, match="exact tool allowlist"):
        adapter.register_server(
            McpServerRegistration(
                server_id="wildcard",
                command=["echo"],
                allowed_tools=["*"],
            )
        )


def test_ci_script_defaults_to_verification_and_requires_explicit_push_confirmation() -> None:
    bash = _resolve_ci_bash()
    if bash is None:
        pytest.skip("Git Bash not available")
    script = Path(__file__).resolve().parents[2] / "azark_ci_push.sh"
    help_result = subprocess.run(
        [bash, script.name, "--help"],
        cwd=script.parent,
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_result.returncode == 0
    assert "--commit" in help_result.stdout
    assert "--push" in help_result.stdout
    assert "--confirm-push <branch>" in help_result.stdout
    assert "--approve-learnings" not in help_result.stdout

    push_result = subprocess.run(
        [bash, script.name, "--push"],
        cwd=script.parent,
        capture_output=True,
        text=True,
        check=False,
    )
    assert push_result.returncode != 0
    assert "--confirm-push" in push_result.stderr


def test_learning_approval_is_individual_versioned_and_stale_safe(tmp_path: Path) -> None:
    store_path = tmp_path / "learning.json"
    repository = PersistentLearningRepository(store_path)
    pending = LearningArtifact(
        id="LRN-PENDING-ONE",
        type=LearningType.SUCCESS_PATTERN,
        source_execution_trace="trace-one",
        evidence={"passed": 4, "branch": "main"},
        confidence=LearningConfidence.VALIDATED,
        context="verification",
        observation="All targeted checks passed.",
        inference="The tested change is stable.",
        recommended_action="Retain this verification baseline.",
        validation_status=LearningState.PENDING_VALIDATION,
    )
    unrelated = LearningArtifact(
        id="LRN-PENDING-TWO",
        type=LearningType.FAILURE_MODE,
        source_execution_trace="trace-two",
        evidence={"failed_nodes": ["test_example"]},
        confidence=LearningConfidence.OBSERVED,
        context="verification",
        observation="A test failed.",
        inference="A regression may exist.",
        recommended_action="Investigate the failed test.",
        validation_status=LearningState.PENDING_VALIDATION,
    )
    repository.save(pending)
    repository.save(unrelated)

    approved = repository.approve_artifact(
        pending.id,
        expected_version=1,
        reviewer="owner",
        reason="Reviewed the test evidence and change scope.",
    )
    items = {artifact.id: artifact for artifact in repository.get_all()}
    assert approved.validation_status is LearningState.ACTIVE
    assert approved.confidence is LearningConfidence.TRUSTED
    assert approved.version == 2
    assert len(approved.review_history) == 1
    assert items[unrelated.id].validation_status is LearningState.PENDING_VALIDATION
    assert items[unrelated.id].version == 1
    with pytest.raises(ValueError, match="version"):
        repository.approve_artifact(
            pending.id,
            expected_version=1,
            reviewer="owner",
            reason="Replay with an old version.",
        )


def test_bulk_learning_approval_command_is_removed() -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(backend_dir)
    result = subprocess.run(
        [sys.executable, "-m", "core.learning.ci_feedback", "approve-all"],
        cwd=backend_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "invalid choice" in result.stderr
