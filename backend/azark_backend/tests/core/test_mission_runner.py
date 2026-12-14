"""Unit tests for AutonomousMissionRunner (scheduling, flock, self-healing, atomic rollback)."""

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

from core.operator.execution_lock import AutonomousExecutionLock
from core.llm.providers.external_openai import ExternalProviderPolicyError
from core.security.execution_context import (
    ApprovalSource,
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from core.security.founder_gate import (
    FOUNDER_ID_ENV,
    FOUNDER_PUBLIC_KEY_ENV,
    FounderApprovalArtifact,
    founder_action_fingerprint,
)
from core.operator.mission_runner import (
    AutonomousMissionRunner,
    MissionSpec,
    compute_deadline,
    parse_duration_seconds,
)


def _init_git_repo(repo: Path) -> None:
    def _git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)

    _git("init", "-b", "main")
    _git("config", "user.email", "azark@local")
    _git("config", "user.name", "AZARK Mission")
    (repo / "math_ops.py").write_text("def double(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
    (repo / "test_math_ops.py").write_text(
        "from math_ops import double\n\ndef test_double():\n    assert double(4) == 8\n",
        encoding="utf-8",
    )
    _git("add", "math_ops.py", "test_math_ops.py")
    _git("commit", "-m", "chore: seed")


def test_flexible_duration_and_until_scheduling():
    assert parse_duration_seconds("90s") == 90.0
    assert parse_duration_seconds("45m") == 2700.0
    assert parse_duration_seconds("1.5h") == 5400.0

    base = datetime(2026, 11, 26, 23, 0, tzinfo=timezone.utc)
    d_dur = compute_deadline(duration="30m", now=base)
    assert d_dur == base + timedelta(minutes=30)

    # 04:30 is earlier than 23:00 -> rolls cleanly to next day
    d_until = compute_deadline(until="04:30", now=base)
    assert d_until == datetime(2026, 11, 27, 4, 30, tzinfo=timezone.utc)

    with pytest.raises(ValueError):
        compute_deadline(duration="10m", until="04:30", now=base)


def test_mission_runner_blocks_main_and_respects_flock(tmp_path: Path):
    _init_git_repo(tmp_path)
    lock_file = tmp_path / "mission.lock"
    runner = AutonomousMissionRunner(
        repo_root=tmp_path,
        backend_root=tmp_path,
        lock_path=lock_file,
        llm_caller=lambda _m, _p: ("```python\ndef double(x: int) -> int:\n    return x * 2\n```", 50.0),
        gpu_temp_override_c=55.0,
    )
    spec = MissionSpec(goal="Add docstring", target_file="math_ops.py", pytest_targets=["test_math_ops.py"])
    deadline = datetime.now(timezone.utc) + timedelta(minutes=5)

    # 1) Active flock blocks second mission immediately
    with AutonomousExecutionLock(lock_path=lock_file, label="other-process"):
        locked_rep = runner.execute_mission(spec, deadline)
        assert locked_rep.status == "locked"

    # 2) main branch is refused fail-closed
    blocked_rep = runner.execute_mission(spec, deadline)
    assert blocked_rep.status == "blocked"


def test_mission_runner_self_heals_and_commits_only_target(tmp_path: Path):
    _init_git_repo(tmp_path)
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "-b", "azark/mission-test"], check=True, capture_output=True)

    # Unrelated uncommitted file must remain untouched
    unrelated = tmp_path / "unrelated_dirty.txt"
    unrelated.write_text("do not commit me\n", encoding="utf-8")

    calls = {"n": 0}
    def _mock_llm(_model: str, prompt: str):
        calls["n"] += 1
        assert "MISSION GOAL:" in prompt
        if calls["n"] == 1:
            return ("```python\ndef double(x: int) -> int:\n    return x * 999\n```", 48.0)
        assert "PREVIOUS VERIFICATION FAILURE" in prompt
        return ('```python\ndef double(x: int) -> int:\n    """Return 2x."""\n    return x * 2\n```', 51.0)

    runner = AutonomousMissionRunner(
        repo_root=tmp_path,
        backend_root=tmp_path,
        lock_path=tmp_path / "mission.lock",
        llm_caller=_mock_llm,
        gpu_temp_override_c=58.0,
    )
    spec = MissionSpec(goal="Document double helper", target_file="math_ops.py", pytest_targets=["test_math_ops.py"], max_retries=2)
    rep = runner.execute_mission(spec, datetime.now(timezone.utc) + timedelta(minutes=5))

    assert rep.status == "committed"
    assert rep.commit_sha
    assert len(rep.attempts) == 2
    assert rep.attempts[0].status == "rolled_back"
    assert rep.attempts[1].status == "passed"
    assert unrelated.exists()


def test_founder_approved_protected_edit_and_commit_succeeds(tmp_path: Path, monkeypatch):
    import core.operator.mission_runner as mission_runner_module

    _init_git_repo(tmp_path)
    target_path = "core/operator/mission_runner.py"
    target = tmp_path / target_path
    target.parent.mkdir(parents=True)
    target.write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(tmp_path), "add", target_path],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(tmp_path), "commit", "-m", "chore: add protected target"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(tmp_path), "checkout", "-b", "azark/mission-founder-test"],
        check=True,
        capture_output=True,
    )

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            fixed = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
            return fixed if tz else fixed.replace(tzinfo=None)

    monkeypatch.setattr(mission_runner_module, "datetime", FixedDatetime)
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

    mission_id = "msn-20261209-120000"
    candidate = "VALUE = 2\n"
    write_arguments = {
        "file_path": target_path,
        "operation": "mission_apply_and_commit",
        "branch": "azark/mission-founder-test",
        "task_id": mission_id,
        "candidate_sha256": hashlib.sha256(candidate.encode("utf-8")).hexdigest(),
    }
    unsigned = FounderApprovalArtifact(
        grant_id=uuid4(),
        founder_id="founder-test",
        action="mission_apply_and_commit",
        target_scope=target_path,
        action_fingerprint=founder_action_fingerprint(
            "mission_apply_and_commit",
            target_path,
            write_arguments,
        ),
        manifest_hash=hashlib.sha256(candidate.encode("utf-8")).hexdigest(),
        issued_at=datetime.now(timezone.utc),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        signature=base64.b64encode(b"placeholder").decode("ascii"),
    )
    approval = unsigned.model_copy(
        update={"signature": base64.b64encode(private_key.sign(unsigned.signing_payload())).decode("ascii")}
    )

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
        datetime(2026, 12, 9, 13, 0, tzinfo=timezone.utc),
    )

    assert report.status == "committed", report.reason
    assert target.read_text(encoding="utf-8") == candidate
    assert report.commit_sha


def test_mission_runner_bit_exact_rollback_on_exhausted_retries(tmp_path: Path):
    _init_git_repo(tmp_path)
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "-b", "azark/mission-fail"], check=True, capture_output=True)

    target = tmp_path / "math_ops.py"
    original_sha = hashlib.sha256(target.read_bytes()).hexdigest()

    runner = AutonomousMissionRunner(
        repo_root=tmp_path,
        backend_root=tmp_path,
        lock_path=tmp_path / "mission.lock",
        llm_caller=lambda _m, _p: ("```python\ndef double(x: int) -> int:\n    return -1\n```", 45.0),
        gpu_temp_override_c=58.0,
    )
    spec = MissionSpec(goal="Break it", target_file="math_ops.py", pytest_targets=["test_math_ops.py"], max_retries=1)
    rep = runner.execute_mission(spec, datetime.now(timezone.utc) + timedelta(minutes=5))

    assert rep.status == "rolled_back"
    assert len(rep.attempts) == 2
    assert hashlib.sha256(target.read_bytes()).hexdigest() == original_sha


def test_queue_executes_sequentially_isolates_failures_and_persists_idempotently(tmp_path: Path):
    from core.operator.mission_runner import (
        MissionQueueSpec,
        QueueTaskItem,
        load_mission_queue,
        save_mission_queue_atomic,
    )

    _init_git_repo(tmp_path)
    (tmp_path / "str_ops.py").write_text("def clean(s: str) -> str:\n    return s.strip()\n", encoding="utf-8")
    (tmp_path / "test_str_ops.py").write_text(
        "from str_ops import clean\n\ndef test_clean():\n    assert clean(' hi ') == 'hi'\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(tmp_path), "add", "str_ops.py", "test_str_ops.py"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "chore: add str_ops"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "-b", "azark/mission-queue-test"], check=True, capture_output=True)

    math_original_sha = hashlib.sha256((tmp_path / "math_ops.py").read_bytes()).hexdigest()

    def _mock_llm(_model: str, prompt: str):
        if "math_ops.py" in prompt:
            return ("```python\ndef double(x: int) -> int:\n    return -999\n```", 45.0)
        return ('```python\ndef clean(s: str) -> str:\n    """Strip whitespace."""\n    return s.strip()\n```', 52.0)

    queue_file = tmp_path / "mission_queue.json"
    q_spec = MissionQueueSpec(
        queue_name="unit-test-queue",
        stop_on_failure=False,
        tasks=[
            QueueTaskItem(
                id="t1-fail",
                spec=MissionSpec(goal="Break math", target_file="math_ops.py", pytest_targets=["test_math_ops.py"], max_retries=0),
            ),
            QueueTaskItem(
                id="t2-pass",
                spec=MissionSpec(goal="Document clean", target_file="str_ops.py", pytest_targets=["test_str_ops.py"], max_retries=1),
            ),
        ],
    )
    save_mission_queue_atomic(q_spec, queue_file)

    runner = AutonomousMissionRunner(
        repo_root=tmp_path,
        backend_root=tmp_path,
        lock_path=tmp_path / "queue.lock",
        llm_caller=_mock_llm,
        gpu_temp_override_c=57.0,
    )
    rep = runner.execute_queue(
        queue=load_mission_queue(queue_file),
        deadline_utc=datetime.now(timezone.utc) + timedelta(minutes=5),
        persist_queue_path=queue_file,
    )

    assert rep.status == "partial"
    assert rep.executed_tasks == 2
    assert rep.succeeded_tasks == 1
    assert rep.failed_tasks == 1
    assert rep.results[0].status == "rolled_back"
    assert rep.results[1].status == "committed"
    # Failed task file restored bit-for-bit
    assert hashlib.sha256((tmp_path / "math_ops.py").read_bytes()).hexdigest() == math_original_sha

    # Persisted queue skips already-processed tasks on immediate re-run
    reloaded = load_mission_queue(queue_file)
    assert reloaded.tasks[0].status == "rolled_back"
    assert reloaded.tasks[1].status == "committed"
    rep2 = runner.execute_queue(queue=reloaded, deadline_utc=datetime.now(timezone.utc) + timedelta(minutes=5))
    assert rep2.status == "empty"
    assert rep2.executed_tasks == 0


def test_queue_respects_flock_and_shared_deadline(tmp_path: Path):
    from core.operator.mission_runner import MissionQueueSpec, QueueTaskItem

    _init_git_repo(tmp_path)
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "-b", "azark/mission-deadline"], check=True, capture_output=True)
    lock_file = tmp_path / "queue.lock"
    q_spec = MissionQueueSpec(
        tasks=[
            QueueTaskItem(
                id="t1",
                spec=MissionSpec(goal="Doc", target_file="math_ops.py", pytest_targets=["test_math_ops.py"]),
            )
        ]
    )
    runner = AutonomousMissionRunner(
        repo_root=tmp_path,
        backend_root=tmp_path,
        lock_path=lock_file,
        llm_caller=lambda _m, _p: ("```python\ndef double(x: int) -> int:\n    return x * 2\n```", 50.0),
        gpu_temp_override_c=55.0,
    )

    # 1) Held flock blocks queue immediately
    with AutonomousExecutionLock(lock_path=lock_file, label="busy"):
        locked_rep = runner.execute_queue(q_spec, datetime.now(timezone.utc) + timedelta(minutes=5))
        assert locked_rep.status == "locked"

    # 2) Expired deadline skips all remaining tasks cleanly
    expired_rep = runner.execute_queue(q_spec, datetime.now(timezone.utc) - timedelta(seconds=5))
    assert expired_rep.status == "timed_out"
    assert expired_rep.executed_tasks == 0
    assert expired_rep.skipped_tasks == 1


def test_write_boundary_missing_or_revoked_grant_never_mutates_target(tmp_path: Path):
    _init_git_repo(tmp_path)
    subprocess.run(
        ["git", "-C", str(tmp_path), "checkout", "-b", "azark/mission-grant-missing"],
        check=True,
        capture_output=True,
    )
    target = tmp_path / "math_ops.py"
    original = target.read_bytes()
    runner = AutonomousMissionRunner(
        repo_root=tmp_path,
        backend_root=tmp_path,
        lock_path=tmp_path / "grant-missing.lock",
        llm_caller=lambda _m, _p: (
            "```python\ndef double(x: int) -> int:\n    return x * 123\n```",
            40.0,
        ),
        gpu_temp_override_c=55.0,
    )
    original_evaluate = runner.gate.evaluate_autonomous_sandbox_trust

    def revoked_evaluate(**kwargs):
        context = original_evaluate(**kwargs)
        if context is not None:
            runner.gate.registry.revoke_grant(context.approval_grant_id)
        return context

    runner.gate.evaluate_autonomous_sandbox_trust = revoked_evaluate
    rep = runner.execute_mission(
        MissionSpec(goal="Mutate helper", target_file="math_ops.py", pytest_targets=[]),
        datetime.now(timezone.utc) + timedelta(minutes=5),
    )

    assert rep.status == "blocked"
    assert "grant consumption" in rep.reason.lower()
    assert target.read_bytes() == original


def test_write_boundary_replay_and_mismatch_fail_closed(tmp_path: Path):
    _init_git_repo(tmp_path)
    subprocess.run(
        ["git", "-C", str(tmp_path), "checkout", "-b", "azark/mission-grant-replay"],
        check=True,
        capture_output=True,
    )
    target = tmp_path / "math_ops.py"
    original = target.read_bytes()
    runner = AutonomousMissionRunner(
        repo_root=tmp_path,
        backend_root=tmp_path,
        lock_path=tmp_path / "grant-replay.lock",
        llm_caller=lambda _m, _p: (
            "```python\ndef double(x: int) -> int:\n    return x * 123\n```",
            40.0,
        ),
        gpu_temp_override_c=55.0,
    )
    original_evaluate = runner.gate.evaluate_autonomous_sandbox_trust

    def replay_evaluate(**kwargs):
        context = original_evaluate(**kwargs)
        if context is not None:
            arguments = kwargs["arguments"]
            ok, _error = context.verify_authorization(
                "sandbox_apply_patch",
                arguments,
                target_path=arguments["file_path"],
                branch="azark/mission-grant-replay",
            )
            assert ok
        return context

    runner.gate.evaluate_autonomous_sandbox_trust = replay_evaluate
    rep = runner.execute_mission(
        MissionSpec(goal="Mutate helper", target_file="math_ops.py", pytest_targets=[]),
        datetime.now(timezone.utc) + timedelta(minutes=5),
    )

    assert rep.status == "blocked"
    assert "already consumed" in rep.reason.lower()
    assert target.read_bytes() == original

    registry = TrustedExecutionRegistry()
    arguments = {"file_path": "math_ops.py"}
    fingerprint = generate_action_fingerprint(
        "task-mismatch",
        "apply-patch",
        "sandbox_apply_patch",
        arguments,
    )
    grant = registry.issue_grant(
        tool_name="sandbox_apply_patch",
        task_id="task-mismatch",
        action_id="apply-patch",
        fingerprint=fingerprint,
        source=ApprovalSource.USER_CLI,
        target_path="math_ops.py",
        branch="azark/mission-grant-replay",
    )
    ok, _error = registry.verify_and_consume(
        grant.grant_id,
        fingerprint,
        "sandbox_apply_patch",
        "task-mismatch",
        "apply-patch",
        target_path="other.py",
        branch="azark/mission-grant-replay",
    )
    assert not ok


def test_explicit_cloud_alias_fails_closed_when_disabled(monkeypatch):
    monkeypatch.setenv("AZARK_INFERENCE_MODE", "local_only")
    monkeypatch.setenv("AZARK_EXTERNAL_INFERENCE_ENABLED", "false")
    monkeypatch.delenv("AZARK_CLOUD_ALIAS_AGENT", raising=False)

    runner = AutonomousMissionRunner(
        repo_root=Path(".").resolve(),
        gpu_temp_override_c=55.0,
    )
    with pytest.raises(ExternalProviderPolicyError):
        runner._call_model("azark-cloud-chabokan-gpt4o-mini", "hello")

    with pytest.raises(ExternalProviderPolicyError, match="Unknown or unconfigured"):
        runner._call_model("azark-cloud-unknown-role", "hello")
