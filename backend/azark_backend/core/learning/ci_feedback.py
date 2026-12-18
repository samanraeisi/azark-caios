"""
AZARK OS — CI/CD Verification to Self-Improvement Learning Bridge.
Converts deterministic pytest execution telemetry into versioned LearningArtifacts
stored in PENDING_VALIDATION state until reviewed/promoted into CompoundEngine.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional
from uuid import uuid4

from core.learning.schemas import (
    LearningArtifact,
    LearningConfidence,
    LearningState,
    LearningType,
)

DEFAULT_STORE_PATH = Path(__file__).resolve().parents[2] / "azark_data" / "learning_artifacts.json"


class PersistentLearningRepository:
    """File-backed LearningRepository compatible with CompoundEngine."""

    def __init__(self, store_path: Path = DEFAULT_STORE_PATH) -> None:
        self.store_path = Path(store_path)
        self.store_path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _exclusive_file_lock(self) -> Iterator[None]:
        lock_path = self.store_path.with_suffix(self.store_path.suffix + ".lock")
        with lock_path.open("a+b") as lock_file:
            if os.name == "nt":
                import msvcrt

                lock_file.seek(0)
                lock_file.write(b"\0")
                lock_file.flush()
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if os.name == "nt":
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _load_all(self) -> List[LearningArtifact]:
        if not self.store_path.exists():
            return []
        raw = json.loads(self.store_path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise ValueError(f"Learning artifact store '{self.store_path}' must contain a JSON array.")
        return [LearningArtifact.model_validate(item) for item in raw]

    def _save_all(self, artifacts: List[LearningArtifact]) -> None:
        payload = [a.model_dump(mode="json") for a in artifacts]
        temporary_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.store_path.parent,
                prefix=f".{self.store_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(json.dumps(payload, indent=2, ensure_ascii=False))
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_path, self.store_path)
            if os.name != "nt":
                directory_fd = os.open(self.store_path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
        finally:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink()

    def get_artifact(self, artifact_id: str) -> Optional[LearningArtifact]:
        return next((a for a in self.get_all() if a.id == artifact_id), None)

    def list_artifacts(self) -> List[LearningArtifact]:
        return self.get_all()

    def save(self, artifact: LearningArtifact) -> None:
        with self._exclusive_file_lock():
            items = self._load_all()
            updated = False
            for idx, existing in enumerate(items):
                if existing.id == artifact.id:
                    items[idx] = artifact
                    updated = True
                    break
            if not updated:
                items.append(artifact)
            self._save_all(items)

    def get_all(self) -> List[LearningArtifact]:
        with self._exclusive_file_lock():
            return self._load_all()

    async def get_active_knowledge(self, learning_type: LearningType) -> List[LearningArtifact]:
        return [
            a
            for a in self.get_all()
            if a.validation_status == LearningState.ACTIVE and a.type == learning_type
        ]

    def approve_artifact(
        self,
        artifact_id: str,
        *,
        expected_version: int,
        reviewer: str,
        reason: str,
    ) -> LearningArtifact:
        reviewer = reviewer.strip()
        reason = reason.strip()
        if not reviewer or not reason:
            raise ValueError("A reviewer and a non-empty approval reason are required.")

        with self._exclusive_file_lock():
            items = self._load_all()
            artifact = next((item for item in items if item.id == artifact_id), None)
            if artifact is None:
                raise KeyError(f"Learning artifact '{artifact_id}' does not exist.")
            if artifact.version != expected_version:
                raise ValueError(
                    f"Learning artifact '{artifact_id}' is version {artifact.version}, not {expected_version}."
                )
            if artifact.validation_status not in (
                LearningState.PENDING_VALIDATION,
                LearningState.VALIDATED,
            ):
                raise ValueError(
                    f"Learning artifact '{artifact_id}' cannot be approved from "
                    f"state {artifact.validation_status.value}."
                )
            if not artifact.evidence:
                raise ValueError(f"Learning artifact '{artifact_id}' has no evidence to review.")

            now = datetime.now(timezone.utc)
            artifact.review_history.append(
                {
                    "version": artifact.version,
                    "state": artifact.validation_status.value,
                    "confidence": artifact.confidence.value,
                    "reviewer": reviewer,
                    "reason": reason,
                    "reviewed_at": now.isoformat(),
                }
            )
            artifact.version += 1
            artifact.version_reason = reason
            artifact.validation_status = LearningState.ACTIVE
            artifact.confidence = LearningConfidence.TRUSTED
            artifact.updated_at = now
            self._save_all(items)
            return artifact


def record_ci_outcome(
    *,
    exit_code: int,
    pytest_log_path: str,
    branch: str,
    duration_sec: str,
    suites_count: int,
    passed_count: int,
    store_path: Path = DEFAULT_STORE_PATH,
    fix_summary: str = "",
    commit_sha: str = "",
    failure_artifact_id: str = "",
    metadata: Optional[Dict[str, Any]] = None,
) -> LearningArtifact:
    repo = PersistentLearningRepository(store_path=store_path)
    log_text = ""
    p = Path(pytest_log_path)
    if p.exists():
        log_text = p.read_text(encoding="utf-8", errors="ignore")

    trace_id = f"ci-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:6]}"
    failed_nodes = re.findall(r"^FAILED\s+([^\s]+)", log_text, flags=re.MULTILINE)
    trajectory_fields: Dict[str, Any] = {}
    if fix_summary.strip():
        trajectory_fields["fix_summary"] = fix_summary.strip()
    if commit_sha.strip():
        trajectory_fields["commit_sha"] = commit_sha.strip()
    if failure_artifact_id.strip():
        trajectory_fields["failure_artifact_id"] = failure_artifact_id.strip()
    if metadata:
        trajectory_fields["metadata"] = dict(metadata)

    if exit_code != 0:
        summary_nodes = ", ".join(failed_nodes[:5]) if failed_nodes else "pytest invariant check"
        artifact = LearningArtifact(
            id=f"LRN-CI-{uuid4().hex[:8].upper()}",
            type=LearningType.ANTI_PATTERN,
            source_execution_trace=trace_id,
            evidence={
                "exit_code": exit_code,
                "branch": branch,
                "duration_sec": duration_sec,
                "failed_nodes": failed_nodes[:10],
                "suites_count": suites_count,
                "passed_count": passed_count,
                **trajectory_fields,
            },
            confidence=LearningConfidence.OBSERVED,
            context=f"branch={branch};suites={suites_count}",
            observation=f"CI verification failed on branch '{branch}' ({summary_nodes}).",
            inference=f"Regression detected in {summary_nodes}; block push until invariant passes.",
            recommended_action=f"Fix failing test invariants ({summary_nodes}) and re-run azark-ci-push.",
            validation_status=LearningState.PENDING_VALIDATION,
        )
    else:
        artifact = LearningArtifact(
            id=f"LRN-CI-{uuid4().hex[:8].upper()}",
            type=LearningType.RULE,
            source_execution_trace=trace_id,
            evidence={
                "exit_code": 0,
                "branch": branch,
                "duration_sec": duration_sec,
                "suites_count": suites_count,
                "passed_count": passed_count,
                "failed_nodes": failed_nodes[:10],
                **trajectory_fields,
            },
            confidence=LearningConfidence.VALIDATED,
            context=f"branch={branch};suites={suites_count}",
            observation=f"All {passed_count} invariants passed across {suites_count} suites in {duration_sec}s on '{branch}'.",
            inference=f"Verified stable baseline on '{branch}' ({passed_count} passed / {duration_sec}s).",
            recommended_action=(
                fix_summary.strip()
                if fix_summary.strip()
                else "Maintain green test baseline before merging or deploying daily release."
            ),
            validation_status=LearningState.PENDING_VALIDATION,
        )

    repo.save(artifact)
    return artifact


def record_ci_fix_outcome(
    *,
    failure_artifact_id: str,
    exit_code: int,
    pytest_log_path: str,
    branch: str,
    duration_sec: str,
    suites_count: int,
    passed_count: int,
    fix_summary: str,
    store_path: Path = DEFAULT_STORE_PATH,
    commit_sha: str = "",
    metadata: Optional[Dict[str, Any]] = None,
) -> LearningArtifact:
    """Record a *verified* test failure -> fix trajectory.

    Fail-closed: requires a green CI run (``exit_code == 0``), an existing
    failure/anti-pattern artifact with evidence, and a concrete fix summary.
    The resulting SUCCESS_PATTERN artifact still starts in PENDING_VALIDATION
    and must be explicitly approved before CompoundEngine may draft skills.
    """
    if exit_code != 0:
        raise ValueError("Verified fix trajectory requires exit_code == 0.")
    fix_summary = (fix_summary or "").strip()
    if not fix_summary:
        raise ValueError("Verified fix trajectory requires a non-empty fix_summary.")
    repo = PersistentLearningRepository(store_path=store_path)
    failure = next((a for a in repo.get_all() if a.id == failure_artifact_id), None)
    if failure is None:
        raise KeyError(f"Failure artifact '{failure_artifact_id}' does not exist.")
    if failure.type not in (LearningType.ANTI_PATTERN, LearningType.FAILURE_MODE):
        raise ValueError(
            f"Artifact '{failure_artifact_id}' is {failure.type.value}, not a failure artifact."
        )
    if not failure.evidence:
        raise ValueError(f"Failure artifact '{failure_artifact_id}' has no evidence to verify against.")

    log_text = ""
    p = Path(pytest_log_path)
    if p.exists():
        log_text = p.read_text(encoding="utf-8", errors="ignore")
    failed_nodes = re.findall(r"^FAILED\s+([^\s]+)", log_text, flags=re.MULTILINE)
    if not failed_nodes:
        failed_nodes = [str(n) for n in (failure.evidence.get("failed_nodes") or []) if str(n)]
    summary_nodes = ", ".join(failed_nodes[:5]) if failed_nodes else "pytest invariant check"
    trace_id = f"ci-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:6]}"
    evidence: Dict[str, Any] = {
        "exit_code": 0,
        "branch": branch,
        "duration_sec": duration_sec,
        "suites_count": suites_count,
        "passed_count": passed_count,
        "failed_nodes": failed_nodes[:10],
        "fixed_failure_id": failure.id,
        "fix_summary": fix_summary,
    }
    if commit_sha.strip():
        evidence["commit_sha"] = commit_sha.strip()
    if metadata:
        evidence["metadata"] = dict(metadata)
    artifact = LearningArtifact(
        id=f"LRN-CI-{uuid4().hex[:8].upper()}",
        type=LearningType.SUCCESS_PATTERN,
        source_execution_trace=trace_id,
        evidence=evidence,
        confidence=LearningConfidence.VALIDATED,
        context=f"branch={branch};suites={suites_count}",
        observation=(
            f"Verified fix in {passed_count} passing tests on '{branch}' resolves "
            f"failure {failure.id} ({summary_nodes})."
        ),
        inference=f"Fixing {summary_nodes} with '{fix_summary}' restored the green test invariant.",
        recommended_action=fix_summary,
        validation_status=LearningState.PENDING_VALIDATION,
    )
    repo.save(artifact)
    return artifact


def main() -> None:
    parser = argparse.ArgumentParser(description="AZARK CI to CompoundEngine Learning Bridge")
    sub = parser.add_subparsers(dest="cmd", required=True)

    rec = sub.add_parser("record")
    rec.add_argument("--exit-code", type=int, required=True)
    rec.add_argument("--log-file", required=True)
    rec.add_argument("--branch", required=True)
    rec.add_argument("--duration", required=True)
    rec.add_argument("--suites", type=int, required=True)
    rec.add_argument("--passed", type=int, default=0)

    sub.add_parser("summary")
    approve = sub.add_parser("approve")
    approve.add_argument("artifact_id")
    approve.add_argument("--expected-version", type=int, required=True)
    approve.add_argument("--reviewer", required=True)
    approve.add_argument("--reason", required=True)

    args = parser.parse_args()

    if args.cmd == "record":
        art = record_ci_outcome(
            exit_code=args.exit_code,
            pytest_log_path=args.log_file,
            branch=args.branch,
            duration_sec=args.duration,
            suites_count=args.suites,
            passed_count=args.passed,
        )
        print(f"Recorded {art.id} [{art.type.value}] -> {art.validation_status.value}")
    elif args.cmd == "summary":
        repo = PersistentLearningRepository()
        items = repo.get_all()
        active = sum(1 for i in items if i.validation_status == LearningState.ACTIVE)
        pending = sum(1 for i in items if i.validation_status == LearningState.PENDING_VALIDATION)
        print(f"Total={len(items)} | Active={active} | PendingReview={pending}")
    elif args.cmd == "approve":
        repo = PersistentLearningRepository()
        artifact = repo.approve_artifact(
            args.artifact_id,
            expected_version=args.expected_version,
            reviewer=args.reviewer,
            reason=args.reason,
        )
        print(f"Approved {artifact.id} at version {artifact.version} -> {artifact.validation_status.value}")


if __name__ == "__main__":
    main()
