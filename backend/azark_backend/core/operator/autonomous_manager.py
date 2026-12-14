"""
AZARK OS — Autonomous Sandbox Run Manager.
Coordinates time-bounded autonomous runs inside isolated git worktrees,
enforces fail-closed PolicyGate and GPU thermal circuit breaking, tracks
commits/rollbacks via AutonomousNightlyController, and streams sequenced
events to both run-scoped WebSockets and the global ws_manager bus.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import subprocess
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from core.communication.ws_manager import ws_manager
from core.llm.providers.airllm_provider import AirLLMProvider
from core.llm.providers.contracts import InferenceRequest
from core.memory.schemas import EpisodicRecord
from core.operator.mission_runner import AutonomousMissionRunner, MissionReport, MissionSpec
from core.operator.nightly_sandbox import AutonomousNightlyController
from core.security.redaction import redact_sensitive_data
from core.security.execution_context import TrustedExecutionRegistry
from core.security.policy_gate import PendingApprovalStore, PolicyGate

logger = logging.getLogger("AZARK.Operator.AutonomousManager")

ALLOWED_BRANCH_PREFIXES = ("azark/nightly-", "azark/bench-")
SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{4,96}$")
SAFE_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")

AutonomousRunStatus = Literal[
    "QUEUED",
    "RUNNING",
    "PAUSED_OWNER",
    "PAUSED_THERMAL",
    "PAUSED_POLICY",
    "COMPLETED",
    "FAILED",
    "STOPPED",
]

ThermalState = Literal["NOMINAL", "WARM", "THROTTLED", "CRITICAL_PAUSE", "UNAVAILABLE"]


class IsolationConfig(BaseModel):
    base_branch: str = "main"
    branch_name: Optional[str] = None
    use_git_worktree: bool = True


class GuardrailConfig(BaseModel):
    gpu_temp_warn_c: float = Field(default=76.0, ge=40.0, le=95.0)
    gpu_temp_pause_c: float = Field(default=82.0, ge=45.0, le=98.0)
    vram_limit_mb: int = Field(default=3400, ge=512, le=65536)
    auto_rollback_on_test_fail: bool = True
    max_consecutive_rollbacks: int = Field(default=3, ge=1, le=20)
    max_consecutive_failures: int = Field(default=3, ge=1, le=10)
    policy_mode: Literal["fail_closed"] = "fail_closed"


class StartAutonomousRunRequest(BaseModel):
    prompt: str = Field(..., min_length=3, max_length=4000)
    duration_minutes: int = Field(default=30, ge=1, le=180)
    max_duration_minutes: int = Field(default=180, ge=1, le=180)
    max_cycles: int = Field(default=10, ge=1, le=100)
    target_files: List[str] = Field(default_factory=list, max_length=8)
    pytest_targets: List[str] = Field(default_factory=list, max_length=12)
    isolation: IsolationConfig = Field(default_factory=IsolationConfig)
    guardrails: GuardrailConfig = Field(default_factory=GuardrailConfig)
    origin: Literal["dashboard", "shell", "api"] = "dashboard"
    cycle_interval_sec: float = Field(default=4.0, ge=0.05, le=120.0)


class PauseRunRequest(BaseModel):
    reason: str = "owner_inspect"


class ResumeRunRequest(BaseModel):
    extend_minutes: Optional[int] = Field(default=None, ge=1, le=240)


class StopRunRequest(BaseModel):
    cleanup_worktree: bool = False


class RollbackRunRequest(BaseModel):
    target_commit: str = "base"
    reason: str = "owner_manual"
    founder_approval: Optional[Dict[str, Any]] = None


class ApproveGateRequest(BaseModel):
    decision: Literal["approve", "deny"]
    note: Optional[str] = None


class GpuThermalSnapshot(BaseModel):
    temp_c: Optional[float] = None
    vram_used_mb: Optional[int] = None
    vram_total_mb: Optional[int] = None
    utilization_pct: Optional[int] = None
    thermal_state: ThermalState = "UNAVAILABLE"


class PendingPolicyGate(BaseModel):
    gate_id: str
    cycle: int
    action: str
    risk_level: Literal["MEDIUM", "HIGH", "CRITICAL"] = "HIGH"
    command_or_path: str
    expires_at: str


class AutonomousCommitInfo(BaseModel):
    commit_hash: str
    message: str
    author_date: str
    files_changed: int = 0
    insertions: int = 0
    deletions: int = 0


class AutonomousArtifactInfo(BaseModel):
    artifact_id: str
    cycle: int
    branch: str
    target_file: str
    verdict: str
    commit_hash: Optional[str] = None
    verification_signal: str = ""
    review_status: Literal["pending_owner_review", "not_committed"] = "not_committed"


class AutonomousEventEnvelope(BaseModel):
    seq: int
    run_id: str
    event_type: str
    ts: str
    payload: Dict[str, Any] = Field(default_factory=dict)


class AutonomousCycleHeartbeat(BaseModel):
    cycle_index: int = 0
    active_sub_goal: Optional[str] = None
    model_phase: Literal["idle", "teacher_27b", "student_4b"] = "idle"
    gpu_temp_c: Optional[float] = None
    gpu_vram_used_mb: Optional[int] = None
    gpu_vram_total_mb: Optional[int] = None
    commits_delta: int = 0
    artifacts_delta: int = 0
    last_episodic_lesson: Optional[str] = None
    updated_at: str


class AutonomousRunSnapshot(BaseModel):
    run_id: str
    status: AutonomousRunStatus
    origin: str
    prompt: str
    branch: str
    worktree_path: Optional[str] = None
    base_commit: str
    head_commit: str
    started_at: str
    deadline_at: str
    elapsed_seconds: int
    remaining_seconds: int
    current_cycle: int
    max_cycles: int
    max_duration_minutes: int
    rollback_count: int
    consecutive_failures: int
    gpu: GpuThermalSnapshot
    guardrails: GuardrailConfig
    heartbeat: AutonomousCycleHeartbeat
    pending_approval: Optional[PendingPolicyGate] = None
    artifacts: List[AutonomousArtifactInfo] = Field(default_factory=list)
    last_error: Optional[str] = None
    event_count: int = 0


@dataclass
class _RunRecord:
    run_id: str
    origin: str
    prompt: str
    target_files: List[str]
    pytest_targets: List[str]
    branch: str
    worktree_path: Path
    using_worktree: bool
    base_commit: str
    head_commit: str
    started_at: datetime
    deadline_at: datetime
    max_cycles: int
    max_duration_minutes: int
    cycle_interval_sec: float
    guardrails: GuardrailConfig
    controller: AutonomousNightlyController
    policy_gate: PolicyGate
    status: AutonomousRunStatus = "QUEUED"
    current_cycle: int = 0
    rollback_count: int = 0
    consecutive_failures: int = 0
    gpu: GpuThermalSnapshot = field(default_factory=GpuThermalSnapshot)
    heartbeat: Optional[AutonomousCycleHeartbeat] = None
    pending_approval: Optional[PendingPolicyGate] = None
    artifacts: List[AutonomousArtifactInfo] = field(default_factory=list)
    active_mission_runner: Optional[AutonomousMissionRunner] = None
    last_error: Optional[str] = None
    last_episodic_lesson: Optional[str] = None
    seq: int = 0
    events: Deque[AutonomousEventEnvelope] = field(default_factory=lambda: deque(maxlen=500))
    subscribers: List[asyncio.Queue[AutonomousEventEnvelope]] = field(default_factory=list)
    resume_event: asyncio.Event = field(default_factory=asyncio.Event)
    stop_requested: bool = False
    task: Optional[asyncio.Task[None]] = None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def read_host_gpu_telemetry(warn_c: float = 76.0, pause_c: float = 82.0) -> GpuThermalSnapshot:
    """Reads live NVIDIA GPU temperature, VRAM usage, and utilization via nvidia-smi."""
    try:
        res = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=temperature.gpu,memory.used,memory.total,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        if res.returncode == 0 and res.stdout.strip():
            parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
            if len(parts) >= 4:
                temp_c = float(parts[0])
                vram_used = int(float(parts[1]))
                vram_total = int(float(parts[2]))
                util_pct = int(float(parts[3]))
                if temp_c >= pause_c:
                    state: ThermalState = "CRITICAL_PAUSE"
                elif temp_c >= warn_c:
                    state = "WARM"
                else:
                    state = "NOMINAL"
                return GpuThermalSnapshot(
                    temp_c=temp_c,
                    vram_used_mb=vram_used,
                    vram_total_mb=vram_total,
                    utilization_pct=util_pct,
                    thermal_state=state,
                )
    except Exception:
        pass
    return GpuThermalSnapshot(thermal_state="UNAVAILABLE")


class AutonomousRunManager:
    """Manages lifecycle, git isolation, thermal safety, and event streaming for autonomous runs."""

    def __init__(
        self,
        repo_root: Optional[str | Path] = None,
        gpu_reader: Optional[Callable[[float, float], GpuThermalSnapshot]] = None,
    ) -> None:
        if repo_root is None:
            # Default to repository root (two levels above backend/azark_backend)
            detected = Path(__file__).resolve().parents[4]
            self.repo_root = detected if (detected / ".git").exists() else Path.cwd().resolve()
        else:
            self.repo_root = Path(repo_root).resolve()

        self._gpu_reader = gpu_reader or read_host_gpu_telemetry
        self._runs: Dict[str, _RunRecord] = {}
        self._worktree_base = self.repo_root / ".azark_worktrees"
        self._episodic_memory: Any = None

    def set_episodic_memory(self, episodic_memory: Any) -> None:
        self._episodic_memory = episodic_memory

    @staticmethod
    def _link_frontend_node_modules(repo_root: Path, worktree_path: Path) -> bool:
        source = repo_root / "frontend" / "azark_frontend" / "node_modules"
        target = worktree_path / "frontend" / "azark_frontend" / "node_modules"
        if not source.is_dir() or target.exists() or target.is_symlink():
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(source.resolve(), target_is_directory=True)
        return True

    def _run_git(self, cwd: Path, *args: str, timeout: float = 15.0) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def _ensure_worktree_git_exclude(self) -> None:
        """Adds .azark_worktrees/ to .git/info/exclude so the main working tree stays clean."""
        exclude_file = self.repo_root / ".git" / "info" / "exclude"
        if not exclude_file.exists():
            return
        try:
            text = exclude_file.read_text(encoding="utf-8")
            if ".azark_worktrees/" not in text:
                sep = "" if text.endswith("\n") or not text else "\n"
                exclude_file.write_text(f"{text}{sep}.azark_worktrees/\n", encoding="utf-8")
        except Exception as exc:
            logger.debug("Could not update .git/info/exclude: %s", exc)

    @staticmethod
    def _validate_isolated_branch(branch: str) -> str:
        clean = (branch or "").strip()
        if not clean or clean in ("main", "master", "HEAD"):
            raise ValueError("Refused non-isolated branch; branch must start with 'azark/nightly-' or 'azark/bench-'.")
        if not SAFE_BRANCH_RE.match(clean) or ".." in clean or clean.startswith("-"):
            raise ValueError(f"Invalid branch name syntax: '{clean}'.")
        if not any(clean.startswith(prefix) for prefix in ALLOWED_BRANCH_PREFIXES):
            raise ValueError(
                f"Branch '{clean}' violates AUTONOMOUS_SANDBOX isolation prefixes {ALLOWED_BRANCH_PREFIXES}."
            )
        return clean

    async def _emit(self, rec: _RunRecord, event_type: str, payload: Dict[str, Any]) -> AutonomousEventEnvelope:
        rec.seq += 1
        env = AutonomousEventEnvelope(
            seq=rec.seq,
            run_id=rec.run_id,
            event_type=event_type,
            ts=_iso_utc(_utc_now()),
            payload=payload,
        )
        rec.events.append(env)

        for q in list(rec.subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(env)
            except asyncio.QueueFull:
                pass

        # Mirror summary onto global ws_manager so dashboard header and azark-shell receive live updates
        try:
            await ws_manager.broadcast(
                {
                    "type": event_type,
                    "event_type": event_type,
                    "ts": env.ts,
                    "payload": {
                        "run_id": rec.run_id,
                        "seq": env.seq,
                        "branch": rec.branch,
                        "status": rec.status,
                        **payload,
                    },
                }
            )
        except Exception as exc:
            logger.debug("Global WS broadcast skipped for %s: %s", event_type, exc)

        return env

    def _to_snapshot(self, rec: _RunRecord) -> AutonomousRunSnapshot:
        now = _utc_now()
        elapsed = max(0, int((now - rec.started_at).total_seconds()))
        remaining = max(0, int((rec.deadline_at - now).total_seconds()))
        return AutonomousRunSnapshot(
            run_id=rec.run_id,
            status=rec.status,
            origin=rec.origin,
            prompt=rec.prompt,
            branch=rec.branch,
            worktree_path=str(rec.worktree_path),
            base_commit=rec.base_commit,
            head_commit=rec.head_commit,
            started_at=_iso_utc(rec.started_at),
            deadline_at=_iso_utc(rec.deadline_at),
            elapsed_seconds=elapsed,
            remaining_seconds=remaining,
            current_cycle=rec.current_cycle,
            max_cycles=rec.max_cycles,
            max_duration_minutes=rec.max_duration_minutes,
            rollback_count=rec.rollback_count,
            consecutive_failures=rec.consecutive_failures,
            gpu=rec.gpu,
            guardrails=rec.guardrails,
            heartbeat=rec.heartbeat or self._make_heartbeat(rec),
            pending_approval=rec.pending_approval,
            artifacts=list(rec.artifacts),
            last_error=rec.last_error,
            event_count=rec.seq,
        )

    @staticmethod
    def _make_heartbeat(
        rec: _RunRecord,
        *,
        active_sub_goal: Optional[str] = None,
        model_phase: Literal["idle", "teacher_27b", "student_4b"] = "idle",
    ) -> AutonomousCycleHeartbeat:
        committed_artifacts = sum(artifact.commit_hash is not None for artifact in rec.artifacts)
        return AutonomousCycleHeartbeat(
            cycle_index=rec.current_cycle,
            active_sub_goal=(active_sub_goal or "")[:400] or None,
            model_phase=model_phase,
            gpu_temp_c=rec.gpu.temp_c,
            gpu_vram_used_mb=rec.gpu.vram_used_mb,
            gpu_vram_total_mb=rec.gpu.vram_total_mb,
            commits_delta=committed_artifacts,
            artifacts_delta=len(rec.artifacts),
            last_episodic_lesson=rec.last_episodic_lesson,
            updated_at=_iso_utc(_utc_now()),
        )

    def _refresh_heartbeat(
        self,
        rec: _RunRecord,
        *,
        active_sub_goal: Optional[str] = None,
        model_phase: Optional[Literal["idle", "teacher_27b", "student_4b"]] = None,
    ) -> None:
        current = rec.heartbeat
        rec.heartbeat = self._make_heartbeat(
            rec,
            active_sub_goal=(
                active_sub_goal
                if active_sub_goal is not None
                else (current.active_sub_goal if current else None)
            ),
            model_phase=(
                model_phase
                if model_phase is not None
                else (current.model_phase if current else "idle")
            ),
        )

    @staticmethod
    def _register_cycle_failure(rec: _RunRecord) -> bool:
        rec.consecutive_failures += 1
        return rec.consecutive_failures >= rec.guardrails.max_consecutive_failures

    async def start_run(self, req: StartAutonomousRunRequest) -> AutonomousRunSnapshot:
        if req.duration_minutes > req.max_duration_minutes:
            raise ValueError("duration_minutes cannot exceed max_duration_minutes.")
        now = _utc_now()
        short_id = uuid.uuid4().hex[:8]
        run_id = f"run_{now.strftime('%Y%m%d_%H%M%S')}_{short_id}"

        requested_branch = req.isolation.branch_name or f"azark/nightly-{now.strftime('%Y%m%d-%H%M%S')}-{short_id[:4]}"
        branch = self._validate_isolated_branch(requested_branch)

        head_res = self._run_git(self.repo_root, "rev-parse", "--short", "HEAD", timeout=5.0)
        if head_res.returncode != 0 or not head_res.stdout.strip():
            raise RuntimeError(f"Repository at {self.repo_root} does not have a valid git HEAD.")
        base_commit = head_res.stdout.strip()

        worktree_path = self.repo_root
        using_worktree = False
        if req.isolation.use_git_worktree:
            self._ensure_worktree_git_exclude()
            self._worktree_base.mkdir(parents=True, exist_ok=True)
            candidate_path = (self._worktree_base / run_id).resolve()

            # Check if branch already exists; create new isolated branch at base_commit otherwise
            branch_check = self._run_git(self.repo_root, "show-ref", "--verify", f"refs/heads/{branch}", timeout=5.0)
            if branch_check.returncode == 0:
                wt_res = self._run_git(self.repo_root, "worktree", "add", str(candidate_path), branch, timeout=20.0)
            else:
                wt_res = self._run_git(
                    self.repo_root, "worktree", "add", "-b", branch, str(candidate_path), base_commit, timeout=20.0
                )
            if wt_res.returncode != 0:
                raise RuntimeError(f"Failed to provision isolated git worktree: {wt_res.stderr.strip()}")
            worktree_path = candidate_path
            using_worktree = True
            try:
                self._link_frontend_node_modules(self.repo_root, worktree_path)
            except OSError as exc:
                self._run_git(self.repo_root, "worktree", "remove", "--force", str(worktree_path), timeout=15.0)
                raise RuntimeError(
                    f"Failed to link frontend dependencies into isolated worktree: {exc}"
                ) from exc
        else:
            active_branch = self._run_git(self.repo_root, "rev-parse", "--abbrev-ref", "HEAD", timeout=5.0).stdout.strip()
            if active_branch != branch:
                raise ValueError(
                    f"use_git_worktree=False requires repo to already be on isolated branch '{branch}' (currently '{active_branch}')."
                )

        gpu = self._gpu_reader(req.guardrails.gpu_temp_warn_c, req.guardrails.gpu_temp_pause_c)
        controller = AutonomousNightlyController(
            repo_root=worktree_path,
            allowed_branch_prefixes=ALLOWED_BRANCH_PREFIXES,
            max_gpu_temp_c=req.guardrails.gpu_temp_pause_c,
        )
        gate = PolicyGate(registry=TrustedExecutionRegistry(), store=PendingApprovalStore())

        rec = _RunRecord(
            run_id=run_id,
            origin=req.origin,
            prompt=req.prompt.strip(),
            target_files=list(req.target_files),
            pytest_targets=list(req.pytest_targets),
            branch=branch,
            worktree_path=worktree_path,
            using_worktree=using_worktree,
            base_commit=base_commit,
            head_commit=base_commit,
            started_at=now,
            deadline_at=now + timedelta(minutes=req.duration_minutes),
            max_cycles=req.max_cycles,
            max_duration_minutes=req.max_duration_minutes,
            cycle_interval_sec=req.cycle_interval_sec,
            guardrails=req.guardrails,
            controller=controller,
            policy_gate=gate,
            status="RUNNING",
            gpu=gpu,
            heartbeat=AutonomousCycleHeartbeat(
                gpu_temp_c=gpu.temp_c,
                gpu_vram_used_mb=gpu.vram_used_mb,
                gpu_vram_total_mb=gpu.vram_total_mb,
                updated_at=_iso_utc(now),
            ),
        )
        rec.resume_event.set()
        self._runs[run_id] = rec

        await self._emit(
            rec,
            "sandbox.run.started",
            {
                "prompt": rec.prompt,
                "branch": rec.branch,
                "base_commit": rec.base_commit,
                "max_cycles": rec.max_cycles,
                "duration_minutes": req.duration_minutes,
                "max_duration_minutes": req.max_duration_minutes,
                "origin": rec.origin,
            },
        )
        await self._emit(rec, "sandbox.gpu.thermal", rec.gpu.model_dump())

        rec.task = asyncio.create_task(self._execute_run_loop(rec), name=f"azark-autonomous-{run_id}")
        return self._to_snapshot(rec)

    def _candidate_python_files(self, rec: _RunRecord) -> List[str]:
        tracked = self._run_git(rec.worktree_path, "ls-files", "--", "*.py", timeout=10.0)
        if tracked.returncode != 0:
            raise RuntimeError(f"Could not enumerate tracked Python files: {tracked.stderr.strip()}")
        candidates = []
        for raw_path in tracked.stdout.splitlines():
            path = raw_path.strip().replace("\\", "/")
            if not self._is_iteration_target_allowed(path):
                continue
            absolute = (rec.worktree_path / path).resolve()
            if absolute.is_file() and absolute.is_relative_to(rec.worktree_path.resolve()):
                candidates.append(path)
        return candidates

    @staticmethod
    def _is_iteration_target_allowed(path: str) -> bool:
        normalized = path.replace("\\", "/").lstrip("/")
        protected_prefixes = (
            "backend/azark_backend/api/",
            "backend/azark_backend/core/mcp/",
            "backend/azark_backend/core/operator/",
            "backend/azark_backend/core/security/",
            "backend/azark_backend/core/skills/",
            "backend/azark_backend/tests/",
            "backend/azark_backend/nexus/application/gateway.py",
        )
        return (
            normalized.startswith("backend/azark_backend/")
            and normalized.endswith(".py")
            and not normalized.startswith(protected_prefixes)
            and not normalized.startswith(".")
        )

    def _resolve_iteration_target(self, rec: _RunRecord, raw_path: str) -> str:
        path = Path(raw_path)
        if path.is_absolute():
            raise ValueError("Iteration targets must be repository-relative paths.")
        resolved = (rec.worktree_path / path).resolve()
        if not resolved.is_relative_to(rec.worktree_path.resolve()) or not resolved.is_file():
            raise ValueError(f"Iteration target is missing or outside the worktree: {raw_path}")
        relative = resolved.relative_to(rec.worktree_path.resolve()).as_posix()
        if not self._is_iteration_target_allowed(relative):
            raise ValueError(
                f"Iteration target is outside the eligible non-security backend scope: {relative}"
            )
        return relative

    def _resolve_iteration_tests(self, rec: _RunRecord, raw_tests: List[str]) -> List[str]:
        backend_root = (rec.worktree_path / "backend" / "azark_backend").resolve()
        resolved_tests = []
        for raw_path in raw_tests[:5]:
            path = Path(raw_path)
            if path.is_absolute():
                candidate = path.resolve()
            else:
                candidate = (rec.worktree_path / path).resolve()
                if not candidate.is_file():
                    candidate = (backend_root / path).resolve()
            if not candidate.is_relative_to(backend_root) or not candidate.is_file():
                raise ValueError(f"Verification target must be an existing backend file: {raw_path}")
            resolved_tests.append(candidate.relative_to(backend_root).as_posix())
        return resolved_tests

    async def _generate_deep_text(self, provider: Any, prompt: str, timeout: int = 300) -> str:
        response = await provider.generate_unified(
            InferenceRequest(
                prompt=prompt,
                model="qwen3.8-27b",
                timeout=timeout,
                options={
                    "temperature": 0.2,
                    "max_new_tokens": 2048,
                    "enable_thinking": False,
                },
            )
        )
        if response.status not in ("success", "ok") or not response.text.strip():
            raise RuntimeError(response.error or "Local AirLLM 27B returned no usable output.")
        return response.text.strip()

    async def _recent_episode_context(self, goal: str) -> str:
        memory = self._episodic_memory
        if memory is None:
            return ""
        try:
            records = await memory.get_recent_timeline(
                agent_id="autonomous_sandbox",
                limit=12,
            )
        except Exception as exc:
            logger.warning("Recent autonomous lessons unavailable: %s", exc)
            return ""

        goal_terms = {
            term.lower()
            for term in re.findall(r"[A-Za-z0-9_]{3,}", goal)
        }
        ranked = []
        for record in records:
            metadata = record.metadata if isinstance(record.metadata, dict) else {}
            episode_goal = str(metadata.get("goal") or record.content)
            episode_terms = {
                term.lower()
                for term in re.findall(r"[A-Za-z0-9_]{3,}", episode_goal)
            }
            overlap = len(goal_terms & episode_terms)
            ranked.append((overlap, record))
        ranked.sort(key=lambda item: (item[0], item[1].created_at), reverse=True)
        selected = [record for overlap, record in ranked if overlap > 0][:4]
        if not selected:
            selected = [record for _overlap, record in ranked[:3]]

        summaries = []
        for record in selected:
            metadata = record.metadata if isinstance(record.metadata, dict) else {}
            summaries.append(
                {
                    "goal": metadata.get("goal", record.content[:300]),
                    "verdict": metadata.get("verdict", record.event_type),
                    "signal": metadata.get("signal", ""),
                    "files_touched": metadata.get("files_touched", []),
                }
            )
        return json.dumps(summaries, ensure_ascii=False, default=str)[:3500]

    async def _plan_iteration(
        self,
        rec: _RunRecord,
        provider: Any,
        cycle_no: int,
    ) -> tuple[str, str, List[str]]:
        if rec.target_files:
            target = self._resolve_iteration_target(
                rec,
                rec.target_files[(cycle_no - 1) % len(rec.target_files)],
            )
            tests = self._resolve_iteration_tests(rec, rec.pytest_targets)
            return target, rec.prompt, tests

        candidates = self._candidate_python_files(rec)
        if not candidates:
            raise RuntimeError("No eligible tracked Python source files were found in the worktree.")
        prompt_terms = set(re.findall(r"[A-Za-z0-9_]{3,}", rec.prompt.lower()))
        ranked_candidates = sorted(
            candidates,
            key=lambda path: (
                -len(prompt_terms & set(re.findall(r"[A-Za-z0-9_]{3,}", path.lower()))),
                path,
            ),
        )[:120]
        episode_context = await self._recent_episode_context(rec.prompt)
        planning_prompt = (
            "Plan one small, verifiable improvement for this isolated AZARK repository worktree. "
            "Do not propose changes to security controls, frontend files, or core/skills. "
            "Choose exactly one target from the supplied allowlist and return only JSON with keys "
            '"target_file", "goal", and "pytest_targets". The target_file must be an exact allowlist '
            "entry. pytest_targets must contain only existing backend test paths, or be empty.\n\n"
            f"Run goal:\n{rec.prompt[:2500]}\n\n"
            f"Recent lessons:\n{episode_context or '[]'}\n\n"
            f"Eligible target files:\n{json.dumps(ranked_candidates, ensure_ascii=False)}"
        )
        raw_plan = await self._generate_deep_text(provider, planning_prompt)
        match = re.search(r"\{[\s\S]*\}", raw_plan)
        if not match:
            raise ValueError("AirLLM planner did not return a JSON improvement plan.")
        try:
            plan = json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise ValueError(f"AirLLM planner returned invalid JSON: {exc}") from exc
        if not isinstance(plan, dict):
            raise ValueError("AirLLM planner returned a non-object plan.")
        target = str(plan.get("target_file") or "").strip()
        if target not in ranked_candidates:
            raise ValueError("AirLLM planner selected a target outside the eligible file allowlist.")
        target = self._resolve_iteration_target(rec, target)
        goal = str(plan.get("goal") or "").strip()
        if not goal or len(goal) > 800:
            raise ValueError("AirLLM planner returned an empty or oversized iteration goal.")
        raw_tests = plan.get("pytest_targets", [])
        if not isinstance(raw_tests, list) or any(not isinstance(path, str) for path in raw_tests):
            raise ValueError("AirLLM planner returned invalid pytest_targets.")
        tests = self._resolve_iteration_tests(rec, raw_tests)
        return target, goal, tests

    async def _execute_iteration(
        self,
        rec: _RunRecord,
        cycle_no: int,
        provider: Any,
        owner_loop: asyncio.AbstractEventLoop,
    ) -> Optional[tuple[MissionReport, str]]:
        self._refresh_heartbeat(
            rec,
            active_sub_goal=rec.prompt,
            model_phase="teacher_27b",
        )
        target_file, goal, pytest_targets = await self._plan_iteration(rec, provider, cycle_no)
        if rec.stop_requested or rec.status in ("PAUSED_OWNER", "PAUSED_POLICY"):
            return None
        episode_context = await self._recent_episode_context(goal)
        self._refresh_heartbeat(
            rec,
            active_sub_goal=goal,
            model_phase="teacher_27b",
        )

        await self._emit(
            rec,
            "sandbox.cycle.planned",
            {
                "cycle": cycle_no,
                "goal": goal[:400],
                "target_file": target_file,
                "pytest_targets": pytest_targets,
            },
        )
        runner: Optional[AutonomousMissionRunner] = None

        def call_deep_model(model_name: str, prompt: str) -> tuple[str, float]:
            request = InferenceRequest(
                prompt=prompt,
                model=model_name,
                timeout=240,
                options={
                    "temperature": 0.2,
                    "max_new_tokens": 4096,
                    "enable_thinking": False,
                },
            )
            future = asyncio.run_coroutine_threadsafe(
                provider.generate_unified(request),
                owner_loop,
            )
            response = future.result(timeout=245)
            if response.status not in ("success", "ok") or not response.text.strip():
                raise RuntimeError(response.error or "Local AirLLM 27B returned no code response.")
            metrics = (response.metadata or {}).get("metrics", {})
            try:
                tokens_per_second = float(metrics.get("tokens_per_second", 0.0))
            except (TypeError, ValueError):
                tokens_per_second = 0.0
            return response.text.strip(), tokens_per_second

        runner = AutonomousMissionRunner(
            repo_root=rec.worktree_path,
            backend_root=rec.worktree_path / "backend" / "azark_backend",
            lock_path=rec.worktree_path / ".azark_data" / "locks" / "autonomous-mission.lock",
            llm_caller=call_deep_model,
            gpu_temp_override_c=rec.gpu.temp_c,
        )
        rec.active_mission_runner = runner
        try:
            spec = MissionSpec(
                goal=goal,
                target_file=target_file,
                pytest_targets=pytest_targets,
                constraints=(
                    "Make one minimal backward-compatible Python improvement. Preserve all security "
                    "controls. Do not change files outside the target or any frontend/core/skills file."
                    + (
                        f" Earlier cycle lessons for context only: {episode_context}"
                        if episode_context
                        else ""
                    )
                ),
                model_name="qwen3.8-27b",
                max_retries=1,
                max_gpu_temp_c=rec.guardrails.gpu_temp_pause_c,
                commit_prefix="feat(autonomous)",
            )
            report = await asyncio.to_thread(
                runner.execute_mission,
                spec,
                rec.deadline_at,
            )
        finally:
            rec.active_mission_runner = None
        actual_branch = self._run_git(
            rec.worktree_path,
            "rev-parse",
            "--abbrev-ref",
            "HEAD",
            timeout=5.0,
        )
        if actual_branch.returncode != 0 or actual_branch.stdout.strip() != rec.branch:
            raise RuntimeError(
                f"Autonomous iteration changed branch unexpectedly; expected {rec.branch!r}."
            )
        return report, goal

    async def _record_cycle_artifact(
        self,
        rec: _RunRecord,
        cycle_no: int,
        report: Optional[MissionReport],
        *,
        goal: Optional[str] = None,
        error: Optional[str] = None,
    ) -> AutonomousArtifactInfo:
        attempts = report.attempts if report else []
        signal = (
            attempts[-1].verification_output
            if attempts and attempts[-1].verification_output
            else (report.reason if report else (error or "Iteration did not complete."))
        )
        safe_payload = redact_sensitive_data(
            {
                "goal": goal or rec.prompt,
                "verdict": report.status if report else "failed",
                "signal": signal,
                "files_touched": [report.target_file] if report and report.commit_sha else [],
            }
        )
        safe_payload = safe_payload if isinstance(safe_payload, dict) else {}
        commit_hash = report.commit_sha if report else None
        artifact = AutonomousArtifactInfo(
            artifact_id=f"{rec.run_id}-cycle-{cycle_no}",
            cycle=cycle_no,
            branch=rec.branch,
            target_file=report.target_file if report else "",
            verdict=report.status if report else "failed",
            commit_hash=commit_hash,
            verification_signal=str(safe_payload.get("signal") or signal)[:1200],
            review_status="pending_owner_review" if commit_hash else "not_committed",
        )
        rec.artifacts.append(artifact)
        rec.last_episodic_lesson = (
            f"{artifact.verdict}: {artifact.verification_signal[:240]}"
        )
        self._refresh_heartbeat(rec)
        await self._emit(
            rec,
            "sandbox.cycle.artifact",
            {
                **artifact.model_dump(),
                "run_id": rec.run_id,
                "base_commit": rec.base_commit,
                "goal": str(safe_payload.get("goal") or rec.prompt)[:400],
                "files_touched": safe_payload.get("files_touched", []),
            },
        )

        memory = self._episodic_memory
        if memory is not None:
            record = EpisodicRecord(
                agent_id="autonomous_sandbox",
                session_id=rec.run_id,
                event_type=f"autonomous.cycle.{artifact.verdict}",
                content=(
                    f"Goal: {str(safe_payload.get('goal') or rec.prompt)[:400]}; "
                    f"verdict: {artifact.verdict}; signal: {artifact.verification_signal[:600]}"
                ),
                importance_score=0.75 if commit_hash else 0.4,
                metadata={
                    "run_id": rec.run_id,
                    "cycle": cycle_no,
                    "goal": str(safe_payload.get("goal") or rec.prompt)[:400],
                    "verdict": artifact.verdict,
                    "signal": artifact.verification_signal[:600],
                    "files_touched": safe_payload.get("files_touched", []),
                    "commit_hash": commit_hash,
                    "branch": rec.branch,
                    "review_status": artifact.review_status,
                },
            )
            schedule_write = getattr(memory, "store_event_nonblocking", None)
            if callable(schedule_write):
                if not schedule_write(record):
                    logger.error("Could not schedule episodic lesson for run %s cycle %s.", rec.run_id, cycle_no)
            else:
                task = asyncio.create_task(memory.store_event(record))
                task.add_done_callback(self._log_episode_write)
        return artifact

    @staticmethod
    def _log_episode_write(task: asyncio.Task) -> None:
        try:
            task.result()
        except Exception:
            logger.exception("Autonomous cycle episodic lesson write failed.")

    async def _execute_run_loop(self, rec: _RunRecord) -> None:
        """Bounded autonomous supervision loop with thermal guard and PolicyGate verification."""
        owner_loop = asyncio.get_running_loop()
        provider: Any = None
        try:
            if (
                rec.gpu.temp_c is None
                or rec.gpu.temp_c < rec.guardrails.gpu_temp_pause_c
            ):
                await asyncio.sleep(min(max(rec.cycle_interval_sec, 0.1), 1.0))
            while not rec.stop_requested:
                # 1) Deadline & cycle ceiling check
                if _utc_now() >= rec.deadline_at:
                    rec.status = "FAILED" if rec.consecutive_failures else "COMPLETED"
                    await self._emit(
                        rec,
                        "sandbox.run.finished",
                        {
                            "status": rec.status,
                            "reason": (
                                "duration_budget_reached_with_failures"
                                if rec.consecutive_failures
                                else "duration_budget_reached"
                            ),
                            "cycles": rec.current_cycle,
                        },
                    )
                    return

                if rec.current_cycle >= rec.max_cycles:
                    rec.status = "FAILED" if rec.consecutive_failures else "COMPLETED"
                    await self._emit(
                        rec,
                        "sandbox.run.finished",
                        {
                            "status": rec.status,
                            "reason": (
                                "max_cycles_completed_with_failures"
                                if rec.consecutive_failures
                                else "max_cycles_completed"
                            ),
                            "cycles": rec.current_cycle,
                        },
                    )
                    return

                # 2) Respect manual pause / policy gate pause
                if rec.status in ("PAUSED_OWNER", "PAUSED_POLICY"):
                    await rec.resume_event.wait()
                    if rec.stop_requested:
                        return
                    continue

                # 3) Live GPU thermal guard before starting next cycle
                rec.gpu = self._gpu_reader(rec.guardrails.gpu_temp_warn_c, rec.guardrails.gpu_temp_pause_c)
                self._refresh_heartbeat(rec)
                await self._emit(rec, "sandbox.gpu.thermal", rec.gpu.model_dump())

                if rec.gpu.temp_c is not None and rec.gpu.temp_c >= rec.guardrails.gpu_temp_pause_c:
                    if rec.status != "PAUSED_THERMAL":
                        rec.status = "PAUSED_THERMAL"
                        await self._emit(
                            rec,
                            "sandbox.run.status_changed",
                            {
                                "status": rec.status,
                                "reason": f"GPU thermal circuit breaker ({rec.gpu.temp_c:.1f}C >= {rec.guardrails.gpu_temp_pause_c:.1f}C)",
                            },
                        )
                    await asyncio.sleep(min(rec.cycle_interval_sec, 3.0))
                    continue

                if rec.status == "PAUSED_THERMAL":
                    cool_threshold = rec.guardrails.gpu_temp_warn_c - 3.0
                    if rec.gpu.temp_c is None or rec.gpu.temp_c <= cool_threshold:
                        rec.status = "RUNNING"
                        await self._emit(
                            rec,
                            "sandbox.run.status_changed",
                            {"status": rec.status, "reason": "GPU cooled to nominal threshold; resuming"},
                        )
                    else:
                        await asyncio.sleep(min(rec.cycle_interval_sec, 3.0))
                        continue

                # 4) Start next bounded cycle under fail-closed PolicyGate verification
                rec.current_cycle += 1
                cycle_no = rec.current_cycle
                self._refresh_heartbeat(
                    rec,
                    active_sub_goal=rec.prompt,
                    model_phase="teacher_27b",
                )

                await self._emit(
                    rec,
                    "sandbox.cycle.started",
                    {
                        "cycle": cycle_no,
                        "max_cycles": rec.max_cycles,
                        "goal": rec.prompt[:160],
                        "target_files": [],
                    },
                )

                trust_ctx = rec.policy_gate.evaluate_autonomous_sandbox_trust(
                    tool_name="bounded_pytest",
                    arguments={},
                    workspace_root=str(rec.worktree_path),
                    task_id=rec.run_id,
                    action_id=f"cycle-{cycle_no}",
                    allowed_branch_prefixes=ALLOWED_BRANCH_PREFIXES,
                    max_gpu_temp_c=rec.guardrails.gpu_temp_pause_c,
                    current_branch=rec.branch,
                    gpu_temp_override_c=rec.gpu.temp_c,
                )

                if trust_ctx is None:
                    rec.status = "PAUSED_POLICY"
                    rec.resume_event.clear()
                    gate = PendingPolicyGate(
                        gate_id=f"gate_{uuid.uuid4().hex[:8]}",
                        cycle=cycle_no,
                        action="AUTONOMOUS_SANDBOX_POLICY_HOLD",
                        risk_level="HIGH",
                        command_or_path=rec.branch,
                        expires_at=_iso_utc(_utc_now() + timedelta(minutes=15)),
                    )
                    rec.pending_approval = gate
                    await self._emit(rec, "sandbox.policy.gate", gate.model_dump())
                    await self._emit(
                        rec,
                        "sandbox.run.status_changed",
                        {"status": rec.status, "reason": "PolicyGate fail-closed hold triggered"},
                    )
                    continue
                rec.policy_gate.registry.revoke_grant(
                    trust_ctx.approval_grant_id,
                    "Autonomous cycle preflight only",
                )

                await self._emit(
                    rec,
                    "sandbox.cycle.step",
                    {
                        "cycle": cycle_no,
                        "stage": "POLICY_VERIFIED",
                        "detail": f"PolicyGate grant active on isolated branch {rec.branch}",
                    },
                )

                try:
                    if provider is None:
                        from core.llm.providers.airllm_provider import AirLLMProvider

                        provider = AirLLMProvider().for_profile("deep")
                    iteration = await self._execute_iteration(
                        rec,
                        cycle_no,
                        provider,
                        owner_loop,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    rec.last_error = str(exc)
                    await self._record_cycle_artifact(
                        rec,
                        cycle_no,
                        None,
                        goal=rec.prompt,
                        error=str(exc),
                    )
                    circuit_open = self._register_cycle_failure(rec)
                    self._refresh_heartbeat(
                        rec,
                        active_sub_goal="",
                        model_phase="idle",
                    )
                    await self._emit(
                        rec,
                        "sandbox.cycle.failed",
                        {
                            "cycle": cycle_no,
                            "consecutive_failures": rec.consecutive_failures,
                            "failure_limit": rec.guardrails.max_consecutive_failures,
                            "reason": str(exc),
                        },
                    )
                    if circuit_open:
                        rec.status = "FAILED"
                        await self._emit(
                            rec,
                            "sandbox.run.finished",
                            {
                                "status": rec.status,
                                "reason": "consecutive_failure_circuit_breaker",
                                "cycles": rec.current_cycle,
                            },
                        )
                        return
                    self._refresh_heartbeat(
                        rec,
                        active_sub_goal="",
                        model_phase="idle",
                    )
                    await asyncio.sleep(rec.cycle_interval_sec)
                    continue

                if iteration is None:
                    if rec.stop_requested:
                        break
                    continue

                report, goal = iteration
                artifact = await self._record_cycle_artifact(
                    rec,
                    cycle_no,
                    report,
                    goal=goal,
                )
                if report.commit_sha:
                    rec.head_commit = report.commit_sha
                    rec.consecutive_failures = 0
                    await self._emit(
                        rec,
                        "sandbox.commit.created",
                        {
                            "cycle": cycle_no,
                            "commit_hash": report.commit_sha,
                            "message": report.reason,
                            "files_changed": 1,
                            "insertions": 0,
                            "deletions": 0,
                            "verification_passed": True,
                            "review_status": artifact.review_status,
                        },
                    )
                elif report.status == "rolled_back":
                    rec.rollback_count += 1

                self._refresh_heartbeat(
                    rec,
                    active_sub_goal="",
                    model_phase="idle",
                )
                if report.status not in ("committed", "interrupted"):
                    circuit_open = self._register_cycle_failure(rec)
                    rec.last_error = report.reason
                    await self._emit(
                        rec,
                        "sandbox.cycle.failed",
                        {
                            "cycle": cycle_no,
                            "consecutive_failures": rec.consecutive_failures,
                            "failure_limit": rec.guardrails.max_consecutive_failures,
                            "reason": report.reason,
                        },
                    )
                    if circuit_open:
                        rec.status = "FAILED"
                        await self._emit(
                            rec,
                            "sandbox.run.finished",
                            {
                                "status": rec.status,
                                "reason": "consecutive_failure_circuit_breaker",
                                "cycles": rec.current_cycle,
                            },
                        )
                        return

                await self._emit(
                    rec,
                    "sandbox.cycle.step",
                    {
                        "cycle": cycle_no,
                        "stage": "CYCLE_COMPLETE",
                        "detail": (
                            f"Cycle #{cycle_no}/{rec.max_cycles} completed with "
                            f"{report.status} on {rec.branch}; artifact {artifact.artifact_id}."
                        ),
                    },
                )

                if rec.stop_requested:
                    break
                await asyncio.sleep(rec.cycle_interval_sec)

            rec.status = "STOPPED"
            await self._emit(
                rec,
                "sandbox.run.finished",
                {"status": rec.status, "reason": "owner_kill_switch", "cycles": rec.current_cycle},
            )
        except asyncio.CancelledError:
            if rec.current_cycle and not any(
                artifact.cycle == rec.current_cycle for artifact in rec.artifacts
            ):
                await self._record_cycle_artifact(
                    rec,
                    rec.current_cycle,
                    None,
                    goal=rec.prompt,
                    error="Autonomous cycle was cancelled before completion.",
                )
            return
        except Exception as exc:
            logger.exception("Autonomous run %s failed unexpectedly: %s", rec.run_id, exc)
            if rec.current_cycle and not any(
                artifact.cycle == rec.current_cycle for artifact in rec.artifacts
            ):
                await self._record_cycle_artifact(
                    rec,
                    rec.current_cycle,
                    None,
                    goal=rec.prompt,
                    error=str(exc),
                )
            rec.status = "FAILED"
            rec.last_error = str(exc)
            await self._emit(
                rec,
                "sandbox.run.finished",
                {"status": rec.status, "reason": str(exc), "cycles": rec.current_cycle},
            )

    def list_runs(self, status_filter: Optional[List[str]] = None, limit: int = 20) -> List[AutonomousRunSnapshot]:
        items = list(self._runs.values())
        items.sort(key=lambda r: r.started_at, reverse=True)
        if status_filter:
            allowed = {s.upper() for s in status_filter}
            items = [r for r in items if r.status.upper() in allowed]
        return [self._to_snapshot(r) for r in items[:limit]]

    def get_run(self, run_id: str) -> AutonomousRunSnapshot:
        rec = self._get_record(run_id)
        return self._to_snapshot(rec)

    def _get_record(self, run_id: str) -> _RunRecord:
        rec = self._runs.get(run_id)
        if not rec:
            raise KeyError(f"Autonomous run '{run_id}' not found.")
        return rec

    async def pause_run(self, run_id: str, reason: str = "owner_inspect") -> AutonomousRunSnapshot:
        rec = self._get_record(run_id)
        if rec.status in ("COMPLETED", "FAILED", "STOPPED"):
            return self._to_snapshot(rec)
        rec.status = "PAUSED_OWNER"
        rec.resume_event.clear()
        if rec.active_mission_runner is not None:
            rec.active_mission_runner.request_stop()
        await self._emit(rec, "sandbox.run.status_changed", {"status": rec.status, "reason": reason})
        return self._to_snapshot(rec)

    async def resume_run(self, run_id: str, extend_minutes: Optional[int] = None) -> AutonomousRunSnapshot:
        rec = self._get_record(run_id)
        if rec.status in ("COMPLETED", "FAILED", "STOPPED"):
            return self._to_snapshot(rec)
        if extend_minutes:
            rec.deadline_at = max(rec.deadline_at, _utc_now()) + timedelta(minutes=extend_minutes)
        rec.pending_approval = None
        rec.status = "RUNNING"
        rec.resume_event.set()
        await self._emit(
            rec,
            "sandbox.run.status_changed",
            {"status": rec.status, "reason": "owner_resumed", "extend_minutes": extend_minutes},
        )
        return self._to_snapshot(rec)

    async def stop_run(self, run_id: str, cleanup_worktree: bool = False) -> AutonomousRunSnapshot:
        rec = self._get_record(run_id)
        rec.stop_requested = True
        rec.resume_event.set()
        if rec.task and not rec.task.done():
            if rec.active_mission_runner is not None:
                rec.active_mission_runner.request_stop()
            else:
                rec.task.cancel()
            try:
                await rec.task
            except asyncio.CancelledError:
                pass

        rec.status = "STOPPED"
        if cleanup_worktree and rec.using_worktree and rec.worktree_path.exists():
            rm_res = self._run_git(self.repo_root, "worktree", "remove", "--force", str(rec.worktree_path), timeout=15.0)
            if rm_res.returncode != 0:
                logger.warning("Worktree cleanup failed for %s: %s", rec.run_id, rm_res.stderr.strip())

        await self._emit(
            rec,
            "sandbox.run.finished",
            {"status": rec.status, "reason": "owner_kill_switch", "cleanup_worktree": cleanup_worktree},
        )
        return self._to_snapshot(rec)

    async def rollback_run(
        self,
        run_id: str,
        target_commit: str = "base",
        reason: str = "owner_manual",
    ) -> AutonomousRunSnapshot:
        rec = self._get_record(run_id)
        if not rec.controller.is_isolated_branch(rec.branch):
            raise ValueError(f"Refused rollback on non-isolated branch '{rec.branch}'.")

        started = time.perf_counter()
        resolved_target = rec.base_commit if target_commit == "base" else target_commit.strip()
        if not SAFE_SHA_RE.match(resolved_target):
            raise ValueError(f"Invalid target commit SHA: '{target_commit}'.")

        from_commit = rec.head_commit
        reset_res = self._run_git(rec.worktree_path, "reset", "--hard", resolved_target, timeout=15.0)
        if reset_res.returncode != 0:
            raise RuntimeError(f"Atomic rollback failed: {reset_res.stderr.strip()}")
        self._run_git(rec.worktree_path, "clean", "-fd", timeout=10.0)

        new_head = self._run_git(rec.worktree_path, "rev-parse", "--short", "HEAD", timeout=5.0).stdout.strip()
        rec.head_commit = new_head or resolved_target
        rec.rollback_count += 1
        duration_ms = int((time.perf_counter() - started) * 1000)

        await self._emit(
            rec,
            "sandbox.rollback.executed",
            {
                "cycle": rec.current_cycle,
                "from_commit": from_commit,
                "to_commit": rec.head_commit,
                "trigger": "owner_manual" if reason == "owner_manual" else "test_failure",
                "reason": reason,
                "duration_ms": duration_ms,
            },
        )
        return self._to_snapshot(rec)

    def get_rollback_manifest(self, run_id: str, target_commit: str = "base") -> Dict[str, Any]:
        """Returns the exact commit and file scope an owner-signed rollback would affect."""
        rec = self._get_record(run_id)
        if not rec.controller.is_isolated_branch(rec.branch):
            raise ValueError(f"Refused rollback on non-isolated branch '{rec.branch}'.")

        resolved_target = rec.base_commit if target_commit == "base" else target_commit.strip()
        if not SAFE_SHA_RE.match(resolved_target):
            raise ValueError(f"Invalid target commit SHA: '{target_commit}'.")

        diff_res = self._run_git(
            rec.worktree_path,
            "diff",
            "--name-only",
            resolved_target,
            rec.head_commit,
            timeout=10.0,
        )
        if diff_res.returncode != 0:
            raise RuntimeError(f"Unable to resolve rollback manifest: {diff_res.stderr.strip()}")

        return {
            "run_id": rec.run_id,
            "branch": rec.branch,
            "from_commit": rec.head_commit,
            "to_commit": resolved_target,
            "files": sorted(path for path in diff_res.stdout.splitlines() if path),
        }

    async def resolve_policy_gate(
        self,
        run_id: str,
        gate_id: str,
        decision: Literal["approve", "deny"],
        note: Optional[str] = None,
    ) -> AutonomousRunSnapshot:
        rec = self._get_record(run_id)
        if not rec.pending_approval or rec.pending_approval.gate_id != gate_id:
            raise KeyError(f"Policy gate '{gate_id}' is not pending for run '{run_id}'.")

        rec.pending_approval = None
        if decision == "approve":
            rec.status = "RUNNING"
            rec.resume_event.set()
            await self._emit(
                rec,
                "sandbox.run.status_changed",
                {"status": rec.status, "reason": f"gate_approved:{gate_id}", "note": note},
            )
        else:
            rec.status = "PAUSED_OWNER"
            await self._emit(
                rec,
                "sandbox.run.status_changed",
                {"status": rec.status, "reason": f"gate_denied:{gate_id}", "note": note},
            )
        return self._to_snapshot(rec)

    def list_commits(
        self,
        run_id: str,
        include_diff: bool = False,
        commit_sha: Optional[str] = None,
    ) -> Dict[str, Any]:
        rec = self._get_record(run_id)
        # Sync head_commit with live worktree HEAD (covers manual or paused commits)
        if rec.worktree_path.exists():
            live_head = self._run_git(rec.worktree_path, "rev-parse", "--short", "HEAD", timeout=5.0)
            if live_head.returncode == 0 and live_head.stdout.strip():
                rec.head_commit = live_head.stdout.strip()
        commits: List[AutonomousCommitInfo] = []

        log_res = self._run_git(
            rec.worktree_path,
            "log",
            f"{rec.base_commit}..HEAD",
            "--format=%h%x1f%s%x1f%aI",
            "--shortstat",
            timeout=10.0,
        )
        if log_res.returncode == 0 and log_res.stdout.strip():
            lines = [ln for ln in log_res.stdout.splitlines() if ln.strip()]
            idx = 0
            while idx < len(lines):
                line = lines[idx]
                if "\x1f" in line:
                    sha, msg, dt = line.split("\x1f", 2)
                    files_changed = insertions = deletions = 0
                    if idx + 1 < len(lines) and "\x1f" not in lines[idx + 1]:
                        stat_ln = lines[idx + 1]
                        m_f = re.search(r"(\d+)\s+file", stat_ln)
                        m_i = re.search(r"(\d+)\s+insertion", stat_ln)
                        m_d = re.search(r"(\d+)\s+deletion", stat_ln)
                        files_changed = int(m_f.group(1)) if m_f else 0
                        insertions = int(m_i.group(1)) if m_i else 0
                        deletions = int(m_d.group(1)) if m_d else 0
                        idx += 1
                    commits.append(
                        AutonomousCommitInfo(
                            commit_hash=sha.strip(),
                            message=msg.strip(),
                            author_date=dt.strip(),
                            files_changed=files_changed,
                            insertions=insertions,
                            deletions=deletions,
                        )
                    )
                idx += 1

        diff_text: Optional[str] = None
        if include_diff:
            target = (
                commit_sha.strip()
                if commit_sha
                else (commits[0].commit_hash if commits else rec.head_commit)
            )
            if target and SAFE_SHA_RE.match(target):
                show_res = self._run_git(rec.worktree_path, "show", "--stat", "--patch", target, timeout=10.0)
                if show_res.returncode == 0:
                    diff_text = show_res.stdout[:16384]

        return {
            "run_id": rec.run_id,
            "branch": rec.branch,
            "base_commit": rec.base_commit,
            "head_commit": rec.head_commit,
            "commits": [c.model_dump() for c in commits],
            "diff": diff_text,
        }

    def get_events_after(self, run_id: str, after_seq: int = 0) -> List[AutonomousEventEnvelope]:
        rec = self._get_record(run_id)
        return [ev for ev in rec.events if ev.seq > after_seq]

    def subscribe(self, run_id: str) -> asyncio.Queue[AutonomousEventEnvelope]:
        rec = self._get_record(run_id)
        q: asyncio.Queue[AutonomousEventEnvelope] = asyncio.Queue(maxsize=256)
        rec.subscribers.append(q)
        return q

    def unsubscribe(self, run_id: str, q: asyncio.Queue[AutonomousEventEnvelope]) -> None:
        rec = self._runs.get(run_id)
        if rec and q in rec.subscribers:
            rec.subscribers.remove(q)


_manager_instance: Optional[AutonomousRunManager] = None


def get_autonomous_manager() -> AutonomousRunManager:
    global _manager_instance
    if _manager_instance is None:
        _manager_instance = AutonomousRunManager()
    return _manager_instance
