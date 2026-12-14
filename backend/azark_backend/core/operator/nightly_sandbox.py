"""
AZARK OS — Autonomous Nightly Sandbox Controller (RHEL Stability Standard).
Provides deterministic branch isolation, thermal circuit breaking, offline
verification gating (py_compile + optional ruff + pytest), atomic commits,
and guaranteed atomic rollback on test failure.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

from pydantic import BaseModel, Field

logger = logging.getLogger("AZARK.Operator.NightlySandbox")


class NightlyCycleReport(BaseModel):
    branch: str
    status: str  # committed | rolled_back | blocked
    reason: str
    commit_sha: Optional[str] = None
    gpu_temp_c: Optional[float] = None
    verification_passed: bool = False
    verification_output: str = ""
    lesson_recorded: str = ""
    changed_files: List[str] = Field(default_factory=list)


class AutonomousNightlyController:
    """Enforces Test-Gated Commit & Atomic Rollback for overnight autonomous cycles."""

    def __init__(
        self,
        repo_root: str | Path,
        allowed_branch_prefixes: Tuple[str, ...] = ("azark/nightly-", "azark/bench-"),
        max_gpu_temp_c: float = 82.0,
        python_executable: Optional[str] = None,
    ):
        self.repo_root = Path(repo_root).resolve()
        self.allowed_branch_prefixes = allowed_branch_prefixes
        self.max_gpu_temp_c = max_gpu_temp_c
        self.python_executable = python_executable or sys.executable

    def _run_git(self, *args: str, timeout: float = 15.0) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-C", str(self.repo_root), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def get_active_branch(self) -> str:
        res = self._run_git("rev-parse", "--abbrev-ref", "HEAD", timeout=3.0)
        return res.stdout.strip() if res.returncode == 0 else ""

    def is_isolated_branch(self, branch: Optional[str] = None) -> bool:
        b = branch if branch is not None else self.get_active_branch()
        if not b or b in ("main", "master", "HEAD"):
            return False
        return any(b.startswith(prefix) for prefix in self.allowed_branch_prefixes)

    @staticmethod
    def read_gpu_temp_c() -> Optional[float]:
        try:
            res = subprocess.run(
                ["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            if res.returncode == 0 and res.stdout.strip():
                return float(res.stdout.strip().splitlines()[0].strip())
        except Exception:
            pass
        return None

    def run_verification_gate(
        self,
        changed_files: List[str],
        pytest_targets: List[str],
        timeout_sec: int = 120,
    ) -> Tuple[bool, str]:
        """Runs 100% offline verification: py_compile -> optional ruff -> pytest."""
        logs: List[str] = []
        py_files = [
            str((self.repo_root / f).resolve())
            for f in changed_files
            if f.endswith(".py") and (self.repo_root / f).exists()
        ]

        if py_files:
            comp = subprocess.run(
                [self.python_executable, "-m", "py_compile", *py_files],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if comp.returncode != 0:
                logs.append(f"[FAIL] py_compile:\n{comp.stderr or comp.stdout}")
                return False, "\n".join(logs)
            logs.append(f"[PASS] py_compile ({len(py_files)} file(s))")

            venv_ruff = Path(self.python_executable).absolute().parent / "ruff"
            ruff_bin = str(venv_ruff) if venv_ruff.exists() else shutil.which("ruff")
            if ruff_bin:
                rf = subprocess.run(
                    [ruff_bin, "check", "--select", "E9,F63,F7,F82", *py_files],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                if rf.returncode != 0:
                    logs.append(f"[FAIL] ruff:\n{rf.stdout}\n{rf.stderr}")
                    return False, "\n".join(logs)
                logs.append("[PASS] ruff fatal lint check")

        if pytest_targets:
            pt = subprocess.run(
                [self.python_executable, "-m", "pytest", "-q", "--tb=short", "-W", "ignore::DeprecationWarning", *pytest_targets],
                cwd=str(self.repo_root),
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
            summary = (pt.stdout + "\n" + pt.stderr).strip()
            if pt.returncode != 0:
                logs.append(f"[FAIL] pytest:\n{summary[-800:]}")
                return False, "\n".join(logs)
            logs.append(f"[PASS] pytest: {summary.splitlines()[-1] if summary else 'ok'}")

        return True, "\n".join(logs)

    def atomic_rollback(
        self,
        tracked_files: List[str],
        untracked_files: Optional[List[str]] = None,
    ) -> bool:
        """Restores tracked files via git checkout and removes specified untracked sandbox files."""
        ok = True
        if tracked_files:
            res = self._run_git("checkout", "--", *tracked_files, timeout=10.0)
            if res.returncode != 0:
                logger.error("Atomic rollback git checkout failed: %s", res.stderr)
                ok = False
        for uf in (untracked_files or []):
            target = (self.repo_root / uf).resolve()
            if target.is_relative_to(self.repo_root) and target.exists() and target.is_file():
                try:
                    target.unlink()
                except Exception as exc:
                    logger.error("Failed removing untracked file %s: %s", target, exc)
                    ok = False
        return ok

    def finalize_cycle(
        self,
        changed_files: List[str],
        pytest_targets: List[str],
        commit_message: str,
        untracked_files: Optional[List[str]] = None,
        gpu_temp_override_c: Optional[float] = None,
    ) -> NightlyCycleReport:
        branch = self.get_active_branch()
        temp_c = (
            float(gpu_temp_override_c)
            if gpu_temp_override_c is not None
            else self.read_gpu_temp_c()
        )

        if not self.is_isolated_branch(branch):
            return NightlyCycleReport(
                branch=branch,
                status="blocked",
                reason=f"Refused autonomous commit on non-isolated branch '{branch}'.",
                gpu_temp_c=temp_c,
                changed_files=list(changed_files),
            )

        if temp_c is not None and temp_c >= self.max_gpu_temp_c:
            self.atomic_rollback(changed_files, untracked_files=untracked_files)
            return NightlyCycleReport(
                branch=branch,
                status="blocked",
                reason=f"Thermal guard tripped ({temp_c:.1f}C >= {self.max_gpu_temp_c:.1f}C); rolled back safely.",
                gpu_temp_c=temp_c,
                changed_files=list(changed_files),
            )

        passed, output = self.run_verification_gate(changed_files, pytest_targets)
        if not passed:
            self.atomic_rollback(changed_files, untracked_files=untracked_files)
            lesson = (
                f"Autonomous patch on branch '{branch}' touching {changed_files} failed verification "
                f"and was atomically rolled back. Evidence: {output.splitlines()[-1] if output else 'unknown'}"
            )
            return NightlyCycleReport(
                branch=branch,
                status="rolled_back",
                reason="Verification gate failed; changes rolled back atomically.",
                gpu_temp_c=temp_c,
                verification_passed=False,
                verification_output=output,
                lesson_recorded=lesson,
                changed_files=list(changed_files),
            )

        add_res = self._run_git("add", *changed_files)
        if add_res.returncode != 0:
            self.atomic_rollback(changed_files, untracked_files=untracked_files)
            return NightlyCycleReport(
                branch=branch,
                status="rolled_back",
                reason=f"git add failed: {add_res.stderr.strip()}",
                gpu_temp_c=temp_c,
                verification_passed=True,
                verification_output=output,
                changed_files=list(changed_files),
            )

        commit_res = self._run_git("commit", "-m", commit_message)
        if commit_res.returncode != 0:
            self.atomic_rollback(changed_files, untracked_files=untracked_files)
            return NightlyCycleReport(
                branch=branch,
                status="rolled_back",
                reason=f"git commit failed: {commit_res.stderr.strip()}",
                gpu_temp_c=temp_c,
                verification_passed=True,
                verification_output=output,
                changed_files=list(changed_files),
            )

        sha = self._run_git("rev-parse", "--short", "HEAD").stdout.strip()
        return NightlyCycleReport(
            branch=branch,
            status="committed",
            reason="Verification gate passed; committed atomically to isolated sandbox branch.",
            commit_sha=sha,
            gpu_temp_c=temp_c,
            verification_passed=True,
            verification_output=output,
            lesson_recorded=f"Verified autonomous improvement committed ({sha}) on {branch}.",
            changed_files=list(changed_files),
        )
