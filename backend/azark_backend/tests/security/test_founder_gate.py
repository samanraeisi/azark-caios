from __future__ import annotations

import base64
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1 import codebase_graph_router as codebase_module
from api.v1.codebase_graph_router import router as codebase_router
from core.operator.mission_runner import AutonomousMissionRunner, MissionSpec
from core.security.api_auth import AuthPrincipal, Role
from core.security.execution_context import (
    ApprovalSource,
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from core.security.founder_gate import (
    FOUNDER_ID_ENV,
    FOUNDER_PUBLIC_KEY_ENV,
    FounderApprovalArtifact,
    FounderGate,
    founder_action_fingerprint,
    manifest_hash,
)
from core.security.policy_gate import PendingApprovalStore, PolicyGate


def _configure_founder_key(tmp_path: Path, monkeypatch) -> Ed25519PrivateKey:
    private_key = Ed25519PrivateKey.generate()
    public_key_path = tmp_path / "founder-public.pem"
    public_key_path.write_bytes(
        private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    monkeypatch.setenv(FOUNDER_PUBLIC_KEY_ENV, str(public_key_path))
    monkeypatch.setenv(FOUNDER_ID_ENV, "founder-test")
    return private_key


def _sign_approval(
    private_key: Ed25519PrivateKey,
    *,
    action: str,
    target_scope: str,
    arguments: dict,
    approved_manifest_hash: str,
    issued_at: datetime | None = None,
    expires_at: datetime | None = None,
) -> FounderApprovalArtifact:
    now = datetime.now(timezone.utc)
    unsigned = FounderApprovalArtifact(
        grant_id=uuid4(),
        founder_id="founder-test",
        action=action,
        target_scope=target_scope,
        action_fingerprint=founder_action_fingerprint(action, target_scope, arguments),
        manifest_hash=approved_manifest_hash,
        issued_at=issued_at or now,
        expires_at=expires_at or now + timedelta(minutes=10),
        signature=base64.b64encode(b"placeholder").decode("ascii"),
    )
    signature = private_key.sign(unsigned.signing_payload())
    return unsigned.model_copy(
        update={"signature": base64.b64encode(signature).decode("ascii")}
    )


def _issue_edit_grant(
    registry: TrustedExecutionRegistry,
    principal: AuthPrincipal,
    path: str,
    content: str,
):
    task_id = f"codebase-edit:{principal.actor}:{principal.role.name}"
    action_id = f"edit-{uuid4().hex}"
    arguments = {
        "file_path": path,
        "content": content,
        "actor": principal.actor,
        "role": principal.role.name,
        "operation": "codebase_edit",
    }
    grant = registry.issue_grant(
        tool_name="write_file",
        task_id=task_id,
        action_id=action_id,
        fingerprint=generate_action_fingerprint(
            task_id,
            action_id,
            "write_file",
            arguments,
        ),
        source=ApprovalSource.USER_CLI,
        target_path=path,
    )
    return grant


def test_core_codebase_edit_requires_signed_founder_approval_once(
    tmp_path: Path,
    monkeypatch,
):
    private_key = _configure_founder_key(tmp_path, monkeypatch)
    workspace = tmp_path / "workspace"
    protected_dir = workspace / "core" / "security"
    protected_dir.mkdir(parents=True)
    protected_file = protected_dir / "policy_gate.py"
    original = b"POLICY_VERSION = 1\n"
    protected_file.write_bytes(original)
    monkeypatch.setenv("AZARK_WORKSPACE_ROOT", str(workspace))

    registry = TrustedExecutionRegistry()
    gate = PolicyGate(registry=registry, store=PendingApprovalStore())
    principal = AuthPrincipal(
        role=Role.OPERATOR,
        actor="authorized-operator",
        credential_source="test",
    )
    app = FastAPI()
    app.include_router(codebase_router)
    app.state.policy_gate = gate
    app.dependency_overrides[codebase_module.OPERATOR_AUTH] = lambda: principal
    client = TestClient(app)
    target_scope = "core/security/policy_gate.py"
    content = "POLICY_VERSION = 2\n"
    action = "codebase_edit"
    arguments = {
        "file_path": target_scope,
        "content": content,
        "actor": principal.actor,
        "role": principal.role.name,
        "operation": action,
    }
    content_hash = manifest_hash(content)

    def submit(approval: FounderApprovalArtifact | None, edit_content: str = content):
        grant = _issue_edit_grant(registry, principal, target_scope, edit_content)
        body = {
            "file_path": target_scope,
            "content": edit_content,
            "approval_grant_id": str(grant.grant_id),
        }
        if approval is not None:
            body["founder_approval"] = approval.model_dump(mode="json")
        return client.post("/api/v1/codebase/edit", json=body)

    assert submit(None).status_code == 403
    assert protected_file.read_bytes() == original

    invalid = _sign_approval(
        private_key,
        action=action,
        target_scope=target_scope,
        arguments=arguments,
        approved_manifest_hash=content_hash,
    ).model_copy(update={"signature": base64.b64encode(b"invalid").decode("ascii")})
    assert submit(invalid).status_code == 403
    assert protected_file.read_bytes() == original

    now = datetime.now(timezone.utc)
    expired = _sign_approval(
        private_key,
        action=action,
        target_scope=target_scope,
        arguments=arguments,
        approved_manifest_hash=content_hash,
        issued_at=now - timedelta(minutes=20),
        expires_at=now - timedelta(minutes=10),
    )
    assert submit(expired).status_code == 403
    assert protected_file.read_bytes() == original

    mismatched = _sign_approval(
        private_key,
        action=action,
        target_scope="core/security/other.py",
        arguments=arguments,
        approved_manifest_hash=content_hash,
    )
    assert submit(mismatched).status_code == 403
    assert protected_file.read_bytes() == original

    wrong_fingerprint = _sign_approval(
        private_key,
        action=action,
        target_scope=target_scope,
        arguments={**arguments, "content": "different approved bytes\n"},
        approved_manifest_hash=content_hash,
    )
    assert submit(wrong_fingerprint).status_code == 403
    assert protected_file.read_bytes() == original

    wrong_manifest = _sign_approval(
        private_key,
        action=action,
        target_scope=target_scope,
        arguments=arguments,
        approved_manifest_hash="f" * 64,
    )
    assert submit(wrong_manifest).status_code == 403
    assert protected_file.read_bytes() == original

    valid = _sign_approval(
        private_key,
        action=action,
        target_scope=target_scope,
        arguments=arguments,
        approved_manifest_hash=content_hash,
    )
    success = submit(valid)
    assert success.status_code == 200
    assert protected_file.read_text(encoding="utf-8") == content

    replay = submit(valid)
    assert replay.status_code == 403
    assert protected_file.read_text(encoding="utf-8") == content


def test_founder_gate_fails_closed_without_trusted_key_or_on_wrong_manifest(tmp_path: Path):
    registry = TrustedExecutionRegistry()
    gate = FounderGate(registry=registry, public_key=None, founder_id=None)
    ok, _error = gate.verify_and_consume(
        None,
        action="core_release",
        target_scope="release/manifest.json",
        action_fingerprint="0" * 64,
        expected_manifest_hash="0" * 64,
    )
    assert not ok


def test_mission_runner_blocks_core_security_target_before_model_or_write(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@local"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Founder Gate Test"], check=True)
    protected_file = repo / "core" / "security" / "policy_gate.py"
    protected_file.parent.mkdir(parents=True)
    protected_file.write_text("POLICY_VERSION = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "seed"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "-b", "azark/mission-founder-test"],
        check=True,
        capture_output=True,
    )
    original = protected_file.read_bytes()
    runner = AutonomousMissionRunner(
        repo_root=repo,
        backend_root=repo,
        lock_path=repo / "mission.lock",
        gpu_temp_override_c=55.0,
    )

    report = runner.execute_mission(
        MissionSpec(
            goal="Change core policy",
            target_file="core/security/policy_gate.py",
            model_name="azark-cloud-not-configured",
            max_retries=0,
        ),
        datetime.now(timezone.utc) + timedelta(minutes=2),
    )

    assert report.status == "blocked"
    assert "Founder Gate" in report.reason
    assert protected_file.read_bytes() == original
