from __future__ import annotations

import base64
import hashlib
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import ValidationError

from core.operator.mission_runner import AutonomousMissionRunner, MissionSpec
from core.security.agent_identity import AgentIdentityRegistry
from core.security.execution_context import TrustedExecutionRegistry
from core.security.founder_gate import (
    FounderApprovalArtifact,
    FounderGate,
    founder_action_fingerprint,
)
from core.security.sandbox import ExecutionSandbox


def _founder_approval(
    *,
    action: str,
    target: str,
    arguments: dict,
    content: str,
    mission_id: str,
):
    private_key = Ed25519PrivateKey.generate()
    registry = TrustedExecutionRegistry(":memory:")
    gate = FounderGate(registry, private_key.public_key(), "founder-test")
    now = datetime.now(timezone.utc)
    unsigned = FounderApprovalArtifact(
        grant_id=uuid4(),
        founder_id="founder-test",
        action=action,
        target_scope=target,
        action_fingerprint=founder_action_fingerprint(action, target, arguments),
        manifest_hash=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        issued_at=now,
        expires_at=now + timedelta(minutes=5),
        signature=base64.b64encode(b"placeholder").decode("ascii"),
    )
    approval = unsigned.model_copy(
        update={
            "signature": base64.b64encode(
                private_key.sign(unsigned.signing_payload())
            ).decode("ascii")
        }
    )
    return registry, gate, approval, content, private_key


def _init_repo(repo: Path, target_path: str) -> None:
    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            capture_output=True,
            text=True,
        )

    git("init", "-b", "main")
    git("config", "user.email", "test@local")
    git("config", "user.name", "AZARK Test")
    target = repo / target_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("VALUE = 1\n", encoding="utf-8")
    git("add", target_path)
    git("commit", "-m", "chore: seed protected target")
    git("checkout", "-b", "azark/mission-founder-v12")


def test_protected_mission_write_verify_commit_uses_chained_founder_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import core.operator.mission_runner as mission_runner_module

    target_path = "core/operator/mission_runner.py"
    _init_repo(tmp_path, target_path)

    fixed_now = datetime.now(timezone.utc)

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz else fixed_now.replace(tzinfo=None)

    monkeypatch.setattr(mission_runner_module, "datetime", FixedDatetime)
    mission_id = fixed_now.strftime("msn-%Y%m%d-%H%M%S")
    candidate = "VALUE = 2\n"
    arguments = {
        "file_path": target_path,
        "operation": "mission_apply_and_commit",
        "branch": "azark/mission-founder-v12",
        "task_id": mission_id,
        "candidate_sha256": hashlib.sha256(candidate.encode("utf-8")).hexdigest(),
    }
    _registry, _gate, approval, _content, private_key = _founder_approval(
        action="mission_apply_and_commit",
        target=target_path,
        arguments=arguments,
        content=candidate,
        mission_id=mission_id,
    )
    public_key = tmp_path / "founder-public.pem"
    from core.security.founder_gate import FOUNDER_ID_ENV, FOUNDER_PUBLIC_KEY_ENV

    monkeypatch.setenv(FOUNDER_ID_ENV, "founder-test")
    public_key.write_bytes(
        private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    monkeypatch.setenv(FOUNDER_PUBLIC_KEY_ENV, str(public_key))
    runner = AutonomousMissionRunner(
        repo_root=tmp_path,
        backend_root=tmp_path,
        lock_path=tmp_path / "mission.lock",
        llm_caller=lambda _model, _prompt: ("```python\nVALUE = 2\n```", 50.0),
        gpu_temp_override_c=55.0,
    )

    report = runner.execute_mission(
        MissionSpec(
            goal="Update protected value",
            target_file=target_path,
            founder_approval=approval.model_dump(mode="json"),
        ),
        fixed_now + timedelta(minutes=5),
    )

    assert report.status == "committed", report.reason
    assert (tmp_path / target_path).read_text(encoding="utf-8") == candidate
    assert report.commit_sha


def test_founder_grant_rejects_missing_approval_replay_and_manifest_tampering(
    tmp_path: Path,
):
    action = "mission_apply_and_commit"
    target = "core/operator/mission_runner.py"
    mission_id = "mission-test"
    content = "VALUE = 2\n"
    arguments = {"file_path": target, "task_id": mission_id}
    registry, gate, approval, _, _private_key = _founder_approval(
        action=action,
        target=target,
        arguments=arguments,
        content=content,
        mission_id=mission_id,
    )
    fingerprint = founder_action_fingerprint(action, target, arguments)
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()

    missing, missing_error = gate.issue_chained_commit_grant(
        None,
        action=action,
        target_scope=target,
        action_fingerprint=fingerprint,
        expected_manifest_hash=digest,
        mission_id=mission_id,
    )
    assert missing is None
    assert missing_error

    first_ok, _ = gate.verify_and_consume(
        approval,
        action=action,
        target_scope=target,
        action_fingerprint=fingerprint,
        expected_manifest_hash=digest,
    )
    assert first_ok
    chained, error = gate.issue_chained_commit_grant(
        approval,
        action=action,
        target_scope=target,
        action_fingerprint=fingerprint,
        expected_manifest_hash=digest,
        mission_id=mission_id,
    )
    assert chained is not None, error
    target_file = tmp_path / "mission-target.py"
    target_file.write_text(content, encoding="utf-8")
    target_file.write_text("VALUE = 999\n", encoding="utf-8")
    tampered_hash = hashlib.sha256(target_file.read_bytes()).hexdigest()
    tampered, _ = gate.verify_chained_commit_grant(
        chained,
        mission_id=mission_id,
        protected_path=target,
        expected_manifest_hash=tampered_hash,
    )
    assert not tampered
    allowed, _ = gate.verify_chained_commit_grant(
        chained,
        mission_id=mission_id,
        protected_path=target,
        expected_manifest_hash=digest,
    )
    assert allowed
    replayed_commit, _ = gate.verify_chained_commit_grant(
        chained,
        mission_id=mission_id,
        protected_path=target,
        expected_manifest_hash=digest,
    )
    assert not replayed_commit
    replayed, _ = gate.verify_and_consume(
        approval,
        action=action,
        target_scope=target,
        action_fingerprint=fingerprint,
        expected_manifest_hash=digest,
    )
    assert not replayed
    registry.close()


def test_sandbox_builds_isolated_command_and_strips_credentials(tmp_path: Path):
    sandbox = ExecutionSandbox(
        tmp_path,
        bwrap_path="/usr/bin/bwrap",
        platform="linux",
        environ={
            "AZARK_ADMIN_KEY": "admin",
            "AZARK_STEP_UP_TOTP_SECRET": "totp",
            "SERVICE_API_KEY": "api",
            "SERVICE_TOKEN": "token",
            "SERVICE_SECRET": "secret",
            "SAFE_VALUE": "kept",
        },
    )
    command = sandbox.build_command(["python", "-m", "pytest"])
    assert "--unshare-net" in command
    assert "--unshare-pid" in command
    assert "--die-with-parent" in command
    assert "--new-session" in command
    assert command.count("--bind") == 1
    bind_index = command.index("--bind")
    assert command[bind_index + 1 : bind_index + 3] == [
        str(tmp_path.resolve()),
        str(tmp_path.resolve()),
    ]
    assert all(
        any(
            command[index + 1].endswith(suffix)
            for index, value in enumerate(command[:-1])
            if value == "--tmpfs"
        )
        for suffix in ("/.ssh", "/.gnupg", "/.aws")
    )
    assert "/var/run/docker.sock" not in command
    assert str(tmp_path / ".env") in command
    env = sandbox.build_environment()
    assert env == {"SAFE_VALUE": "kept"}


def test_sandbox_requires_bwrap_when_os_isolation_is_mandatory(tmp_path: Path):
    sandbox = ExecutionSandbox(
        tmp_path,
        require_os_sandbox=True,
        bwrap_path="",
        platform="linux",
    )
    with pytest.raises(RuntimeError, match="bubblewrap"):
        sandbox.build_command(["python", "-c", "pass"])


def test_agent_registry_enforces_profiles_scope_expiry_and_revocation(
    tmp_path: Path,
):
    registry = AgentIdentityRegistry()
    validator_token = registry.new_ephemeral_token()
    validator = registry.register(
        "validator-1",
        "validator",
        validator_token,
        workspace_path=tmp_path,
    )
    assert registry.authorize(
        "validator-1", "read", ephemeral_token=validator_token, path=tmp_path
    )
    assert registry.authorize(
        "validator-1", "test", ephemeral_token=validator_token, path=tmp_path
    )
    assert not registry.authorize(
        "validator-1", "write", ephemeral_token=validator_token, path=tmp_path
    )
    assert not registry.authorize(
        "validator-1",
        "read",
        ephemeral_token=validator_token,
        path=tmp_path.parent,
    )

    builder_token = registry.new_ephemeral_token()
    builder = registry.register(
        "builder-1",
        "builder",
        builder_token,
        workspace_path=tmp_path,
    )
    assert registry.authorize(
        "builder-1", "write", ephemeral_token=builder_token, path=tmp_path
    )
    assert not registry.authorize(
        "builder-1", "write", ephemeral_token=builder_token, path=tmp_path.parent
    )

    escalated = validator.model_copy(update={"capabilities": ("read", "write", "test")})
    assert "write" in escalated.capabilities
    assert not registry.authorize(
        "validator-1", "write", ephemeral_token=validator_token, path=tmp_path
    )

    assert registry.revoke("builder-1")
    assert not registry.authorize(
        "builder-1", "write", ephemeral_token=builder_token, path=tmp_path
    )
    expired = validator.model_copy(
        update={"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)}
    )
    registry._identities["validator-1"] = expired
    assert not registry.authorize(
        "validator-1", "read", ephemeral_token=validator_token, path=tmp_path
    )
    with pytest.raises(ValidationError):
        validator.capabilities = ("read", "write")
