"""
AZARK OS — Autonomous Mission Runner (Single & Multi-Mission Queue, Flexible Scheduling, OS flock).
Executes scoped, test-gated, atomic-rollback engineering missions on isolated git branches.
"""

from __future__ import annotations

import hashlib
import asyncio
import logging
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
from core.llm.gpu_arbiter import (
    Priority,
    evict_ollama_models_sync,
    get_gpu_governor,
)
from pydantic import BaseModel, Field

from core.operator.execution_lock import AutonomousExecutionLock, AutonomousLockError
from core.operator.nightly_sandbox import AutonomousNightlyController
from core.llm.providers.contracts import InferenceRequest
from core.llm.providers.external_openai import (
    ExternalProviderPolicyError,
    build_external_providers_from_env,
    resolve_cloud_model_alias,
)
from core.security.execution_context import TrustedExecutionRegistry
from core.security.founder_gate import (
    FounderGate,
    founder_action_fingerprint,
    founder_gate_required,
    manifest_hash,
)
from core.security.flowsh_guard import FlowshCommandGuard, FlowshViolationError
from core.security.policy_gate import PendingApprovalStore, PolicyGate
from core.security.sandbox import ExecutionSandbox

logger = logging.getLogger("AZARK.Operator.MissionRunner")

OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_CODER_MODEL = "qwen2.5-coder:3b"
DEFAULT_DEEP_MODEL = os.getenv("AZARK_DEEP_MODEL", "hf.co/turintech/Qwen3.5-4B-Artemis-GGUF:Q4_K_M")
ALLOWED_MISSION_PREFIXES: Tuple[str, ...] = ("azark/nightly-", "azark/bench-", "azark/mission-")


def parse_duration_seconds(spec: str) -> float:
    """Parses duration strings like '30m', '1.5h', '90s', or plain minutes ('45')."""
    raw = spec.strip().lower()
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([smh]?)", raw)
    if not m:
        raise ValueError(f"Invalid duration format '{spec}'. Use e.g. '45m', '2h', or '90s'.")
    value = float(m.group(1))
    unit = m.group(2) or "m"
    if value <= 0:
        raise ValueError("Duration must be greater than zero.")
    multipliers = {"s": 1.0, "m": 60.0, "h": 3600.0}
    return value * multipliers[unit]


def compute_deadline(
    duration: Optional[str] = None,
    until: Optional[str] = None,
    now: Optional[datetime] = None,
) -> datetime:
    """Computes an absolute UTC deadline from either --duration or --until (HH:MM local time)."""
    if duration and until:
        raise ValueError("Specify either --duration or --until, not both.")
    current = now or datetime.now().astimezone()
    if duration:
        return (current + timedelta(seconds=parse_duration_seconds(duration))).astimezone(timezone.utc)
    if until:
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", until.strip())
        if not m:
            raise ValueError(f"Invalid --until time '{until}'. Expected HH:MM (24-hour format).")
        hour, minute = int(m.group(1)), int(m.group(2))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError(f"Out-of-range --until time '{until}'.")
        target = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target <= current:
            target += timedelta(days=1)
        return target.astimezone(timezone.utc)
    return (current + timedelta(minutes=30)).astimezone(timezone.utc)


_SEARCH_REPLACE_RE = re.compile(
    r"<<<<<<<\s*SEARCH\s*\n(.*?)\n=======\s*\n(.*?)\n>>>>>>>\s*REPLACE",
    flags=re.DOTALL,
)


def extract_python_block(response_text: str) -> str:
    """Extracts the primary Python code block safely, even if the model left a fence unclosed."""
    text = (response_text or "").strip()
    match = re.search(r"```(?:python|py)?\s*\n(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip() + "\n"

    # Handle truncated/unclosed opening code fences cleanly so ```python is never written into .py files
    open_match = re.search(r"```(?:python|py)?\s*\n(.*)$", text, flags=re.DOTALL | re.IGNORECASE)
    if open_match:
        code = open_match.group(1)
        code = re.sub(r"\n```\s*$", "", code)
        return code.strip() + "\n"

    lines = text.splitlines()
    if lines and lines[0].strip().startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip() + "\n"


def _common_leading_spaces(lines: List[str]) -> int:
    """Computes the minimum leading space count across all non-empty lines."""
    indents = [len(ln) - len(ln.lstrip(" ")) for ln in lines if ln.strip()]
    return min(indents) if indents else 0


def _dedent_by(lines: List[str], spaces: int) -> List[str]:
    """Removes up to `spaces` leading spaces from each line and strips trailing whitespace."""
    out: List[str] = []
    for ln in lines:
        if not ln.strip():
            out.append("")
        else:
            strip_n = min(spaces, len(ln) - len(ln.lstrip(" ")))
            out.append(ln[strip_n:].rstrip())
    return out


def _reindent_replace(replace_txt: str, search_indent: int, target_indent: int) -> str:
    """Shifts a REPLACE block from the model's indentation level to the target file's indentation level."""
    prefix = " " * max(0, target_indent)
    reindented: List[str] = []
    for ln in replace_txt.splitlines():
        if not ln.strip():
            reindented.append("")
        else:
            strip_n = min(search_indent, len(ln) - len(ln.lstrip(" ")))
            reindented.append(prefix + ln[strip_n:].rstrip())
    return "\n".join(reindented) + "\n"


def apply_search_replace_blocks(original_code: str, response_text: str) -> Tuple[Optional[str], int, str]:
    """
    Applies one or more SEARCH/REPLACE diff blocks onto original_code.
    Supports exact match, right-trimmed match, and uniform indentation-shifted match
    with automatic REPLACE re-indentation.
    Returns (updated_code_or_None, applied_count, error_reason).
    """
    matches = list(_SEARCH_REPLACE_RE.finditer(response_text or ""))
    if not matches:
        return None, 0, "no_search_replace_blocks"

    updated = original_code
    applied = 0
    for idx, m in enumerate(matches, start=1):
        search_txt = m.group(1)
        replace_txt = m.group(2)
        if not search_txt.strip():
            return None, applied, f"Block #{idx} has empty SEARCH section."

        # Stage 1: Exact substring match
        if search_txt in updated:
            updated = updated.replace(search_txt, replace_txt, 1)
            applied += 1
            continue

        orig_lines = updated.splitlines(keepends=True)
        raw_search_lines = search_txt.splitlines()
        search_lines_rtrim = [ln.rstrip() for ln in raw_search_lines]

        # Stage 2: Right-trimmed line-by-line match
        matched_start = -1
        for i in range(0, len(orig_lines) - len(search_lines_rtrim) + 1):
            window = [orig_lines[i + j].rstrip() for j in range(len(search_lines_rtrim))]
            if window == search_lines_rtrim:
                matched_start = i
                break

        if matched_start != -1:
            rep_block = replace_txt if replace_txt.endswith("\n") else replace_txt + "\n"
            updated = (
                "".join(orig_lines[:matched_start])
                + rep_block
                + "".join(orig_lines[matched_start + len(search_lines_rtrim):])
            )
            applied += 1
            continue

        # Stage 3: Uniform indentation-shifted match (handles model +4/-4 space hallucination)
        search_indent = _common_leading_spaces(raw_search_lines)
        dedented_search = _dedent_by(raw_search_lines, search_indent)
        indent_matches: List[Tuple[int, int]] = []
        for i in range(0, len(orig_lines) - len(dedented_search) + 1):
            win_raw = [orig_lines[i + j].rstrip("\r\n") for j in range(len(dedented_search))]
            win_indent = _common_leading_spaces(win_raw)
            if _dedent_by(win_raw, win_indent) == dedented_search:
                indent_matches.append((i, win_indent))

        if len(indent_matches) == 1:
            start_idx, target_indent = indent_matches[0]
            rep_block = _reindent_replace(replace_txt, search_indent, target_indent)
            updated = (
                "".join(orig_lines[:start_idx])
                + rep_block
                + "".join(orig_lines[start_idx + len(dedented_search):])
            )
            applied += 1
            continue

        preview = raw_search_lines[0][:80] if raw_search_lines else ""
        if len(indent_matches) > 1:
            return None, applied, f"SEARCH block #{idx} matched {len(indent_matches)} ambiguous locations (starts with: {preview!r})."
        return (
            None,
            applied,
            f"SEARCH block #{idx} did not match target file (starts with: {preview!r}). "
            "Copy exact verbatim lines and indentation from CURRENT FILE CONTENT.",
        )

    return updated, applied, ""


class MissionSpec(BaseModel):
    goal: str
    target_file: str
    pytest_targets: List[str] = Field(default_factory=list)
    constraints: str = "Keep all public signatures backward-compatible. Do not add external dependencies."
    model_name: str = DEFAULT_CODER_MODEL
    max_retries: int = 2
    max_gpu_temp_c: float = 82.0
    dry_run: bool = False
    commit_prefix: str = "feat(mission)"
    founder_approval: Optional[Dict[str, Any]] = None


class QueueTaskItem(BaseModel):
    id: str
    enabled: bool = True
    status: str = "pending"  # pending | committed | dry_run_passed | rolled_back | blocked | skipped
    spec: MissionSpec


class MissionQueueSpec(BaseModel):
    queue_name: str = "azark-autonomous-queue"
    stop_on_failure: bool = False
    default_dry_run: bool = False
    tasks: List[QueueTaskItem] = Field(default_factory=list)


class AttemptRecord(BaseModel):
    attempt: int
    status: str  # passed | rolled_back | no_change | blocked | error
    elapsed_s: float
    gen_tps: float = 0.0
    verification_output: str = ""
    commit_sha: Optional[str] = None


class MissionReport(BaseModel):
    mission_id: str
    task_id: Optional[str] = None
    branch: str
    target_file: str
    model_name: str
    status: str  # committed | dry_run_passed | rolled_back | blocked | locked | timed_out | interrupted
    reason: str
    dry_run: bool
    started_at_utc: str
    finished_at_utc: str
    total_elapsed_s: float
    commit_sha: Optional[str] = None
    attempts: List[AttemptRecord] = Field(default_factory=list)


class QueueRunReport(BaseModel):
    queue_run_id: str
    queue_name: str
    branch: str
    status: str  # completed | partial | locked | blocked | timed_out | interrupted | empty
    reason: str
    dry_run: bool
    started_at_utc: str
    finished_at_utc: str
    total_elapsed_s: float
    total_tasks: int
    executed_tasks: int
    succeeded_tasks: int
    failed_tasks: int
    skipped_tasks: int
    results: List[MissionReport] = Field(default_factory=list)


def load_mission_queue(queue_path: str | Path) -> MissionQueueSpec:
    """Loads and validates a mission_queue.json file."""
    path = Path(queue_path)
    if not path.exists():
        raise FileNotFoundError(f"Mission queue file not found: {path}")
    return MissionQueueSpec.model_validate_json(path.read_text(encoding="utf-8"))


def save_mission_queue_atomic(queue: MissionQueueSpec, queue_path: str | Path) -> None:
    """Atomically writes queue state via temp file + os.replace to prevent corruption on crash."""
    path = Path(queue_path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(queue.model_dump_json(indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, path)


class AutonomousMissionRunner:
    """
    Executes single or multi-task autonomous engineering sessions against real repository files:
      1. Acquires a single OS-level flock for the entire session (single mission or full queue).
      2. Enforces isolated git branch + PolicyGate AUTONOMOUS_SANDBOX trust + thermal guard.
      3. Runs English-only coding prompt + AST outline -> py_compile + ruff + pytest gate.
      4. Isolates failures per task and guarantees bit-exact rollback of target files.
    """

    def __init__(
        self,
        repo_root: str | Path,
        backend_root: Optional[str | Path] = None,
        lock_path: Optional[str | Path] = None,
        llm_caller: Optional[Callable[[str, str], Tuple[str, float]]] = None,
        gpu_temp_override_c: Optional[float] = None,
    ):
        self.repo_root = Path(repo_root).resolve()
        self.backend_root = Path(backend_root).resolve() if backend_root else self.repo_root
        self.lock_path = Path(lock_path) if lock_path else None
        self._llm_caller = llm_caller or self._call_ollama
        self._gpu_temp_override_c = gpu_temp_override_c
        self._stop_requested = False

        self.gate = PolicyGate(registry=TrustedExecutionRegistry(), store=PendingApprovalStore())
        # Default-on Flowsh IFC: missions run shell commands through a guard
        # pre-flight and carry a guard-backed ExecutionSandbox (best effort;
        # a missing workspace never blocks runner construction).
        self.flowsh_guard: Optional[FlowshCommandGuard] = None
        self.sandbox: Optional[ExecutionSandbox] = None
        try:
            if self.repo_root.is_dir():
                self.flowsh_guard = FlowshCommandGuard(self.repo_root)
                self.sandbox = ExecutionSandbox(
                    self.repo_root, flowsh_guard=self.flowsh_guard
                )
        except Exception as exc:  # wiring must never crash construction
            logger.warning("Flowsh guard wiring unavailable (continuing): %s", exc)
            self.flowsh_guard = None
            self.sandbox = None
        self.controller = AutonomousNightlyController(
            repo_root=self.repo_root,
            allowed_branch_prefixes=ALLOWED_MISSION_PREFIXES,
            python_executable=sys.executable,
        )

    def request_stop(self) -> None:
        self._stop_requested = True

    def _resolve_repo_relative(self, file_path: str) -> Tuple[Path, str]:
        """Resolves a path relative to backend_root or repo_root and returns (abs_path, repo_rel_posix).

        The relative scope is always slash-separated POSIX form so Founder
        fingerprints/scopes match signed artifacts identically on POSIX and
        Windows (where ``str(Path)`` would use backslashes).
        """
        raw = Path(file_path)
        candidates = [raw] if raw.is_absolute() else [self.backend_root / raw, self.repo_root / raw]
        for cand in candidates:
            resolved = cand.resolve()
            if resolved.is_relative_to(self.repo_root) and resolved.exists():
                return resolved, resolved.relative_to(self.repo_root).as_posix()
        fallback = (self.backend_root / raw).resolve()
        if not fallback.is_relative_to(self.repo_root):
            raise ValueError(f"Target path escapes repository root: {file_path}")
        return fallback, fallback.relative_to(self.repo_root).as_posix()

    def _collect_ast_outline(self, abs_file: Path) -> str:
        """Uses symlink-safe .venv/bin/ast-grep to build a concise symbol outline for the model."""
        ast_bin = Path(sys.executable).absolute().parent / "ast-grep"
        if not ast_bin.exists() or abs_file.suffix != ".py":
            return ""
        try:
            res = subprocess.run(
                [str(ast_bin), "run", "-p", "def $NAME($$$)", "-l", "python", str(abs_file)],
                capture_output=True,
                text=True,
                timeout=10.0,
            )
            if res.returncode == 0 and res.stdout.strip():
                lines = [ln.strip() for ln in res.stdout.splitlines() if "def " in ln][:40]
                return "\n".join(lines)
        except Exception:
            pass
        return ""

    @staticmethod
    def _unload_ollama(model_name: str) -> None:
        try:
            with get_gpu_governor().sync_acquire(
                priority=Priority.P2_MISSION,
                caller_id="mission_runner_unload",
                backend_kind="ollama",
                timeout_s=10.0,
                evict_other=False,
            ):
                with httpx.Client(trust_env=False, timeout=20.0) as cli:
                    cli.post(
                        f"{OLLAMA_URL}/api/generate",
                        json={"model": model_name, "prompt": "", "keep_alive": 0},
                    )
        except Exception:
            evict_ollama_models_sync()

    @staticmethod
    def _call_ollama(model_name: str, prompt: str) -> Tuple[str, float]:
        payload: Dict[str, Any] = {
            "model": model_name,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are AZARK Autonomous Code Engineer. "
                        "Write minimal, clean, production-grade Python code with strictly English comments and docstrings. "
                        "Follow the exact output format requested in DELIVERABLE (SEARCH/REPLACE blocks for large files, "
                        "or a single ```python``` block for small files)."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            "stream": False,
            "options": {"temperature": 0.1, "num_predict": 4096, "num_ctx": 8192},
        }
        payload["keep_alive"] = "60s"
        if any(k in model_name.lower() for k in ("qwen3", "artemis", "9b", "deepseek")):
            payload["think"] = False

        with get_gpu_governor().sync_acquire(
            priority=Priority.P2_MISSION,
            caller_id="mission_runner_ollama",
            backend_kind="ollama",
            timeout_s=60.0,
        ):
            with httpx.Client(trust_env=False, timeout=240.0) as cli:
                res = cli.post(f"{OLLAMA_URL}/api/chat", json=payload)
                if res.status_code == 400 and "think" in payload:
                    payload.pop("think", None)
                    res = cli.post(f"{OLLAMA_URL}/api/chat", json=payload)
                res.raise_for_status()
                data = res.json()
        ev_count = data.get("eval_count", 0)
        ev_sec = max(data.get("eval_duration", 1) / 1e9, 1e-6)
        content = ((data.get("message") or {}).get("content") or "").strip()
        content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
        return content, round(ev_count / ev_sec, 1)

    @staticmethod
    def _call_external_cloud(model_name: str, prompt: str) -> Tuple[str, float]:
        """Routes an explicit azark-cloud alias through the authorized external gateway only."""
        providers = build_external_providers_from_env()
        resolved = resolve_cloud_model_alias(model_name, providers)
        if resolved is None:
            raise ExternalProviderPolicyError(
                f"Unknown or unconfigured explicit cloud model alias '{model_name}'."
            )

        provider, remote_model, _profile = resolved
        request = InferenceRequest(
            prompt=prompt,
            model=remote_model,
            system_prompt="You are AZARK Autonomous Code Engineer.",
            options={"temperature": 0.1, "num_predict": 4096},
            timeout=240,
        )
        try:
            response = asyncio.run(provider.generate_unified(request))
        except ExternalProviderPolicyError:
            raise
        except Exception as exc:
            raise RuntimeError(f"External cloud transport failed: {type(exc).__name__}: {exc}") from exc

        if response.status != "success":
            raise RuntimeError(
                f"External cloud transport failed for '{model_name}': {response.error or 'unknown error'}"
            )
        if not response.text:
            raise RuntimeError(f"External cloud returned an empty response for '{model_name}'.")
        return response.text.strip(), 0.0

    def _call_model(self, model_name: str, prompt: str) -> Tuple[str, float]:
        """Dispatches cloud aliases exclusively to external inference and preserves local defaults."""
        if model_name.strip().lower().startswith("azark-cloud-"):
            return self._call_external_cloud(model_name, prompt)
        return self._llm_caller(model_name, prompt)

    @staticmethod
    def _is_explicit_cloud_model(model_name: str) -> bool:
        return model_name.strip().lower().startswith("azark-cloud-")

    @staticmethod
    def _build_english_prompt(
        spec: MissionSpec,
        repo_rel_path: str,
        original_code: str,
        ast_outline: str,
        test_context: str,
        prior_error: str = "",
    ) -> str:
        sections = [
            f"MISSION GOAL:\n{spec.goal}",
            f"TARGET FILE:\n{repo_rel_path}",
            f"CONSTRAINTS:\n{spec.constraints}",
        ]
        if ast_outline:
            sections.append(f"AST FUNCTION OUTLINE:\n{ast_outline}")
        sections.append(f"CURRENT FILE CONTENT:\n```python\n{original_code}\n```")
        if test_context:
            sections.append(f"RELEVANT TEST SUITE:\n```python\n{test_context}\n```")
        if prior_error:
            sections.append(
                f"PREVIOUS VERIFICATION FAILURE (FIX THIS EXACT ISSUE):\n{prior_error[-1200:]}"
            )
        if len(original_code) > 3500:
            sections.append(
                "DELIVERABLE (PATCH MODE — DO NOT REWRITE THE WHOLE FILE):\n"
                "Return 1 to 3 minimal exact SEARCH/REPLACE blocks using this exact delimiter format:\n"
                "<<<<<<< SEARCH\n<exact existing lines copied verbatim from CURRENT FILE CONTENT>\n"
                "=======\n<updated replacement lines>\n>>>>>>> REPLACE\n"
                "Output ONLY the SEARCH/REPLACE blocks with zero prose."
            )
        else:
            sections.append(
                "DELIVERABLE:\nReturn ONLY the complete, valid updated Python source for "
                f"`{repo_rel_path}` inside a single ```python``` code block. No prose outside the fence."
            )
        return "\n\n".join(sections)

    def _wait_thermal_guard(self, max_temp_c: float, deadline_utc: datetime) -> bool:
        """Pauses for cooldown if GPU exceeds max_temp_c. Returns False if deadline expires."""
        while not self._stop_requested:
            temp_c = (
                self._gpu_temp_override_c
                if self._gpu_temp_override_c is not None
                else self.controller.read_gpu_temp_c()
            )
            if temp_c is None or temp_c < max_temp_c:
                return True
            if datetime.now(timezone.utc) >= deadline_utc:
                return False
            logger.warning("Thermal guard active: %.1fC >= %.1fC. Cooling 15s...", temp_c, max_temp_c)
            time.sleep(15.0)
        return False

    def _run_scoped_pytest(self, pytest_targets: List[str], timeout_sec: int = 120) -> Tuple[bool, str]:
        if not pytest_targets:
            return True, "[PASS] no pytest targets specified"
        pytest_argv = [
            sys.executable, "-m", "pytest", "-q", "--tb=short",
            "-W", "ignore::DeprecationWarning", *pytest_targets,
        ]
        if self.flowsh_guard is not None:
            try:
                self.flowsh_guard.check(pytest_argv, cwd=self.backend_root)
            except FlowshViolationError as exc:
                return False, f"[FAIL] flowsh guard blocked pytest: {exc}"
        pt = subprocess.run(
            pytest_argv,
            cwd=str(self.backend_root),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
        summary = (pt.stdout + "\n" + pt.stderr).strip()
        if pt.returncode != 0:
            return False, f"[FAIL] pytest:\n{summary[-1000:]}"
        return True, f"[PASS] pytest: {summary.splitlines()[-1] if summary else 'ok'}"

    def _commit_only_target(self, repo_rel_path: str, commit_message: str) -> Tuple[bool, str]:
        """Commits strictly the target file via `git commit --only` so unrelated dirty files are untouched."""
        res = subprocess.run(
            ["git", "-C", str(self.repo_root), "commit", "--only", "-m", commit_message, "--", repo_rel_path],
            capture_output=True,
            text=True,
            timeout=20.0,
        )
        if res.returncode != 0:
            return False, (res.stderr or res.stdout).strip()
        sha = subprocess.run(
            ["git", "-C", str(self.repo_root), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5.0,
        ).stdout.strip()
        return True, sha

    def _execute_mission_unlocked(
        self,
        spec: MissionSpec,
        deadline_utc: datetime,
        task_id: Optional[str] = None,
    ) -> MissionReport:
        """Core single-mission execution logic; caller MUST hold AutonomousExecutionLock."""
        t_start = time.perf_counter()
        started_iso = datetime.now(timezone.utc).isoformat()
        mission_id = f"msn-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
        if task_id:
            mission_id = f"{mission_id}-{task_id}"
        branch = self.controller.get_active_branch()

        if not self.controller.is_isolated_branch(branch):
            return MissionReport(
                mission_id=mission_id,
                task_id=task_id,
                branch=branch,
                target_file=spec.target_file,
                model_name=spec.model_name,
                status="blocked",
                reason=f"Refused autonomous mission on non-isolated branch '{branch}'. Allowed prefixes: {ALLOWED_MISSION_PREFIXES}",
                dry_run=spec.dry_run,
                started_at_utc=started_iso,
                finished_at_utc=datetime.now(timezone.utc).isoformat(),
                total_elapsed_s=round(time.perf_counter() - t_start, 2),
            )

        try:
            abs_target, repo_rel_target = self._resolve_repo_relative(spec.target_file)
        except ValueError as exc:
            return MissionReport(
                mission_id=mission_id,
                task_id=task_id,
                branch=branch,
                target_file=spec.target_file,
                model_name=spec.model_name,
                status="blocked",
                reason=str(exc),
                dry_run=spec.dry_run,
                started_at_utc=started_iso,
                finished_at_utc=datetime.now(timezone.utc).isoformat(),
                total_elapsed_s=round(time.perf_counter() - t_start, 2),
            )

        if not abs_target.exists():
            return MissionReport(
                mission_id=mission_id,
                task_id=task_id,
                branch=branch,
                target_file=spec.target_file,
                model_name=spec.model_name,
                status="blocked",
                reason=f"Target file does not exist: {spec.target_file}",
                dry_run=spec.dry_run,
                started_at_utc=started_iso,
                finished_at_utc=datetime.now(timezone.utc).isoformat(),
                total_elapsed_s=round(time.perf_counter() - t_start, 2),
            )

        founder_operation = (
            "mission_dry_run" if spec.dry_run else "mission_apply_and_commit"
        )
        if founder_gate_required(
            "sandbox_apply_patch",
            {"operation": founder_operation},
            repo_rel_target,
        ) and spec.founder_approval is None:
            FounderGate.from_env(self.gate.registry).verify_and_consume(
                None,
                action=founder_operation,
                target_scope=repo_rel_target,
                action_fingerprint="",
                expected_manifest_hash="",
            )
            return MissionReport(
                mission_id=mission_id,
                task_id=task_id,
                branch=branch,
                target_file=repo_rel_target,
                model_name=spec.model_name,
                status="blocked",
                reason="Founder Gate approval is required for this protected mission target.",
                dry_run=spec.dry_run,
                started_at_utc=started_iso,
                finished_at_utc=datetime.now(timezone.utc).isoformat(),
                total_elapsed_s=round(time.perf_counter() - t_start, 2),
            )

        trust_ctx = self.gate.evaluate_autonomous_sandbox_trust(
            tool_name="sandbox_apply_patch",
            arguments={"file_path": repo_rel_target},
            workspace_root=str(self.repo_root),
            task_id=mission_id,
            action_id="apply-patch",
            allowed_branch_prefixes=ALLOWED_MISSION_PREFIXES,
            max_gpu_temp_c=spec.max_gpu_temp_c,
            current_branch=branch,
            gpu_temp_override_c=self._gpu_temp_override_c,
        )
        if trust_ctx is None:
            return MissionReport(
                mission_id=mission_id,
                task_id=task_id,
                branch=branch,
                target_file=repo_rel_target,
                model_name=spec.model_name,
                status="blocked",
                reason="PolicyGate AUTONOMOUS_SANDBOX denied execution (branch, protected path, or thermal limit).",
                dry_run=spec.dry_run,
                started_at_utc=started_iso,
                finished_at_utc=datetime.now(timezone.utc).isoformat(),
                total_elapsed_s=round(time.perf_counter() - t_start, 2),
            )
        self.gate.registry.revoke_grant(
            trust_ctx.approval_grant_id,
            "Mission preflight grant",
        )

        original_bytes = abs_target.read_bytes()
        original_sha256 = hashlib.sha256(original_bytes).hexdigest()
        original_code = original_bytes.decode("utf-8")
        ast_outline = self._collect_ast_outline(abs_target)

        test_chunks: List[str] = []
        for t_path in spec.pytest_targets[:2]:
            try:
                abs_t, rel_t = self._resolve_repo_relative(t_path)
                if abs_t.exists():
                    test_chunks.append(f"# {rel_t}\n" + abs_t.read_text(encoding="utf-8")[:3500])
            except Exception:
                pass
        test_context = "\n\n".join(test_chunks)

        attempts: List[AttemptRecord] = []
        prior_error = ""
        total_attempts = 1 + max(0, spec.max_retries)
        founder_lifecycle_gate = FounderGate.from_env(self.gate.registry)

        for attempt_idx in range(1, total_attempts + 1):
            if self._stop_requested:
                abs_target.write_bytes(original_bytes)
                return MissionReport(
                    mission_id=mission_id,
                    task_id=task_id,
                    branch=branch,
                    target_file=repo_rel_target,
                    model_name=spec.model_name,
                    status="interrupted",
                    reason="Graceful shutdown requested; original file restored bit-for-bit.",
                    dry_run=spec.dry_run,
                    started_at_utc=started_iso,
                    finished_at_utc=datetime.now(timezone.utc).isoformat(),
                    total_elapsed_s=round(time.perf_counter() - t_start, 2),
                    attempts=attempts,
                )

            if datetime.now(timezone.utc) >= deadline_utc:
                abs_target.write_bytes(original_bytes)
                return MissionReport(
                    mission_id=mission_id,
                    task_id=task_id,
                    branch=branch,
                    target_file=repo_rel_target,
                    model_name=spec.model_name,
                    status="timed_out",
                    reason="Mission deadline reached before completion; original file restored.",
                    dry_run=spec.dry_run,
                    started_at_utc=started_iso,
                    finished_at_utc=datetime.now(timezone.utc).isoformat(),
                    total_elapsed_s=round(time.perf_counter() - t_start, 2),
                    attempts=attempts,
                )

            if not self._wait_thermal_guard(spec.max_gpu_temp_c, deadline_utc):
                abs_target.write_bytes(original_bytes)
                return MissionReport(
                    mission_id=mission_id,
                    task_id=task_id,
                    branch=branch,
                    target_file=repo_rel_target,
                    model_name=spec.model_name,
                    status="timed_out",
                    reason="Deadline expired during thermal cooldown.",
                    dry_run=spec.dry_run,
                    started_at_utc=started_iso,
                    finished_at_utc=datetime.now(timezone.utc).isoformat(),
                    total_elapsed_s=round(time.perf_counter() - t_start, 2),
                    attempts=attempts,
                )

            a_t0 = time.perf_counter()
            prompt = self._build_english_prompt(
                spec=spec,
                repo_rel_path=repo_rel_target,
                original_code=original_code,
                ast_outline=ast_outline,
                test_context=test_context,
                prior_error=prior_error,
            )
            try:
                raw_out, gen_tps = self._call_model(spec.model_name, prompt)
                if "<<<<<<< SEARCH" in raw_out and ">>>>>>> REPLACE" in raw_out:
                    patched_code, applied_cnt, patch_err = apply_search_replace_blocks(original_code, raw_out)
                    if patched_code is None:
                        raise ValueError(f"Patch apply failed ({applied_cnt} applied): {patch_err}")
                    candidate_code = patched_code
                else:
                    candidate_code = extract_python_block(raw_out)
            except Exception as exc:
                attempts.append(
                    AttemptRecord(
                        attempt=attempt_idx,
                        status="error",
                        elapsed_s=round(time.perf_counter() - a_t0, 2),
                        verification_output=f"LLM error: {exc}",
                    )
                )
                prior_error = str(exc)
                continue

            if self._stop_requested:
                abs_target.write_bytes(original_bytes)
                return MissionReport(
                    mission_id=mission_id,
                    task_id=task_id,
                    branch=branch,
                    target_file=repo_rel_target,
                    model_name=spec.model_name,
                    status="interrupted",
                    reason="Graceful shutdown requested; original file restored bit-for-bit.",
                    dry_run=spec.dry_run,
                    started_at_utc=started_iso,
                    finished_at_utc=datetime.now(timezone.utc).isoformat(),
                    total_elapsed_s=round(time.perf_counter() - t_start, 2),
                    attempts=attempts,
                )

            if hashlib.sha256(candidate_code.encode("utf-8")).hexdigest() == original_sha256:
                attempts.append(
                    AttemptRecord(
                        attempt=attempt_idx,
                        status="no_change",
                        elapsed_s=round(time.perf_counter() - a_t0, 2),
                        gen_tps=gen_tps,
                        verification_output="Candidate output was identical to original file.",
                    )
                )
                prior_error = "Your output made zero changes to the file. Implement the requested goal."
                continue

            candidate_sha256 = hashlib.sha256(candidate_code.encode("utf-8")).hexdigest()
            write_args = {
                "file_path": repo_rel_target,
                "operation": founder_operation,
                "branch": branch,
                "task_id": task_id or mission_id,
                "candidate_sha256": candidate_sha256,
            }
            write_ctx = self.gate.evaluate_autonomous_sandbox_trust(
                tool_name="sandbox_apply_patch",
                arguments=write_args,
                workspace_root=str(self.repo_root),
                task_id=mission_id,
                action_id=f"apply-patch-{attempt_idx}",
                allowed_branch_prefixes=ALLOWED_MISSION_PREFIXES,
                max_gpu_temp_c=spec.max_gpu_temp_c,
                current_branch=branch,
                gpu_temp_override_c=self._gpu_temp_override_c,
            )
            if write_ctx is None:
                return MissionReport(
                    mission_id=mission_id,
                    task_id=task_id,
                    branch=branch,
                    target_file=spec.target_file,
                    model_name=spec.model_name,
                    status="blocked",
                    reason=f"PolicyGate denied write boundary authorization on attempt {attempt_idx}.",
                    dry_run=spec.dry_run,
                    started_at_utc=started_iso,
                    finished_at_utc=datetime.now(timezone.utc).isoformat(),
                    total_elapsed_s=round(time.perf_counter() - t_start, 2),
                    attempts=attempts,
                )
            write_ctx = write_ctx.model_copy(
                update={"founder_approval": spec.founder_approval}
            )
            auth_ok, auth_err = write_ctx.verify_authorization(
                "sandbox_apply_patch",
                write_args,
                target_path=repo_rel_target,
                branch=branch,
                founder_target_scope=repo_rel_target,
                founder_manifest_hash=manifest_hash(candidate_code),
            )
            if not auth_ok:
                abs_target.write_bytes(original_bytes)
                return MissionReport(
                    mission_id=mission_id,
                    task_id=task_id,
                    branch=branch,
                    target_file=spec.target_file,
                    model_name=spec.model_name,
                    status="blocked",
                    reason=f"TrustedExecutionContext grant consumption failed at write boundary: {auth_err}",
                    dry_run=spec.dry_run,
                    started_at_utc=started_iso,
                    finished_at_utc=datetime.now(timezone.utc).isoformat(),
                    total_elapsed_s=round(time.perf_counter() - t_start, 2),
                    attempts=attempts,
                )

            chained_commit_grant = None
            if founder_gate_required(
                "sandbox_apply_patch",
                {"operation": founder_operation},
                repo_rel_target,
            ):
                chained_commit_grant, lifecycle_error = (
                    founder_lifecycle_gate.issue_chained_commit_grant(
                        spec.founder_approval,
                        action=founder_operation,
                        target_scope=repo_rel_target,
                        action_fingerprint=founder_action_fingerprint(
                            founder_operation,
                            repo_rel_target,
                            write_args,
                        ),
                        expected_manifest_hash=candidate_sha256,
                        mission_id=task_id or mission_id,
                    )
                )
                if chained_commit_grant is None:
                    abs_target.write_bytes(original_bytes)
                    return MissionReport(
                        mission_id=mission_id,
                        task_id=task_id,
                        branch=branch,
                        target_file=repo_rel_target,
                        model_name=spec.model_name,
                        status="blocked",
                        reason=(
                            "Founder Gate could not chain commit authorization: "
                            f"{lifecycle_error}"
                        ),
                        dry_run=spec.dry_run,
                        started_at_utc=started_iso,
                        finished_at_utc=datetime.now(timezone.utc).isoformat(),
                        total_elapsed_s=round(time.perf_counter() - t_start, 2),
                        attempts=attempts,
                    )

            try:
                # Byte-exact write: Path.write_text translates LF -> CRLF on
                # Windows, which would corrupt the candidate manifest hash
                # and force a retry against the single-use Founder grant.
                abs_target.write_bytes(candidate_code.encode("utf-8"))
            except Exception as exc:
                abs_target.write_bytes(original_bytes)
                attempts.append(
                    AttemptRecord(
                        attempt=attempt_idx,
                        status="rolled_back",
                        elapsed_s=round(time.perf_counter() - a_t0, 2),
                        gen_tps=gen_tps,
                        verification_output=f"[FAIL] trusted file write: {exc}",
                    )
                )
                prior_error = f"trusted file write failed: {exc}"
                continue
            static_ok, static_log = self.controller.run_verification_gate(
                changed_files=[repo_rel_target],
                pytest_targets=[],
            )
            pytest_ok, pytest_log = (True, "")
            if static_ok:
                pytest_ok, pytest_log = self._run_scoped_pytest(spec.pytest_targets)

            full_log = "\n".join(x for x in (static_log, pytest_log) if x)
            if self._stop_requested:
                abs_target.write_bytes(original_bytes)
                return MissionReport(
                    mission_id=mission_id,
                    task_id=task_id,
                    branch=branch,
                    target_file=repo_rel_target,
                    model_name=spec.model_name,
                    status="interrupted",
                    reason="Graceful shutdown requested; original file restored bit-for-bit.",
                    dry_run=spec.dry_run,
                    started_at_utc=started_iso,
                    finished_at_utc=datetime.now(timezone.utc).isoformat(),
                    total_elapsed_s=round(time.perf_counter() - t_start, 2),
                    attempts=attempts,
                )

            if static_ok and pytest_ok:
                if spec.dry_run:
                    abs_target.write_bytes(original_bytes)
                    attempts.append(
                        AttemptRecord(
                            attempt=attempt_idx,
                            status="passed",
                            elapsed_s=round(time.perf_counter() - a_t0, 2),
                            gen_tps=gen_tps,
                            verification_output=full_log,
                        )
                    )
                    return MissionReport(
                        mission_id=mission_id,
                        task_id=task_id,
                        branch=branch,
                        target_file=repo_rel_target,
                        model_name=spec.model_name,
                        status="dry_run_passed",
                        reason="Verification gate passed in dry-run mode; file restored cleanly.",
                        dry_run=True,
                        started_at_utc=started_iso,
                        finished_at_utc=datetime.now(timezone.utc).isoformat(),
                        total_elapsed_s=round(time.perf_counter() - t_start, 2),
                        attempts=attempts,
                    )

                short_goal = re.sub(r"\s+", " ", spec.goal.strip())[:72]
                commit_msg = f"{spec.commit_prefix}: {short_goal}"
                verified_manifest_hash = manifest_hash(abs_target.read_bytes())
                if verified_manifest_hash != candidate_sha256:
                    abs_target.write_bytes(original_bytes)
                    attempts.append(
                        AttemptRecord(
                            attempt=attempt_idx,
                            status="rolled_back",
                            elapsed_s=round(time.perf_counter() - a_t0, 2),
                            gen_tps=gen_tps,
                            verification_output=(
                                "[FAIL] Candidate content changed after write verification."
                            ),
                        )
                    )
                    prior_error = "candidate manifest hash mismatch at commit boundary"
                    continue
                if chained_commit_grant is not None:
                    lifecycle_ok, lifecycle_error = (
                        founder_lifecycle_gate.verify_chained_commit_grant(
                            chained_commit_grant,
                            mission_id=task_id or mission_id,
                            protected_path=repo_rel_target,
                            expected_manifest_hash=verified_manifest_hash,
                        )
                    )
                    if not lifecycle_ok:
                        abs_target.write_bytes(original_bytes)
                        attempts.append(
                            AttemptRecord(
                                attempt=attempt_idx,
                                status="rolled_back",
                                elapsed_s=round(time.perf_counter() - a_t0, 2),
                                gen_tps=gen_tps,
                                verification_output=(
                                    "[FAIL] Founder lifecycle commit authorization: "
                                    f"{lifecycle_error}"
                                ),
                            )
                        )
                        prior_error = (
                            "Founder lifecycle commit authorization failed: "
                            f"{lifecycle_error}"
                        )
                        continue
                commit_args = {
                    "file_path": repo_rel_target,
                    "operation": "git_commit_only",
                }
                commit_ctx = self.gate.evaluate_autonomous_sandbox_trust(
                    tool_name="sandbox_apply_patch",
                    arguments=commit_args,
                    workspace_root=str(self.repo_root),
                    task_id=mission_id,
                    action_id=f"apply-patch-{attempt_idx}-commit",
                    allowed_branch_prefixes=ALLOWED_MISSION_PREFIXES,
                    max_gpu_temp_c=spec.max_gpu_temp_c,
                    current_branch=branch,
                    gpu_temp_override_c=self._gpu_temp_override_c,
                )
                if commit_ctx is None:
                    abs_target.write_bytes(original_bytes)
                    attempts.append(
                        AttemptRecord(
                            attempt=attempt_idx,
                            status="rolled_back",
                            elapsed_s=round(time.perf_counter() - a_t0, 2),
                            gen_tps=gen_tps,
                            verification_output="[FAIL] PolicyGate denied git commit grant.",
                        )
                    )
                    prior_error = "PolicyGate denied git commit grant"
                    continue

                if commit_ctx.registry is None or commit_ctx.approval_grant_id is None:
                    commit_ok, commit_err = False, "Commit grant registry is unavailable."
                else:
                    # The Founder approval covers the full edit-and-commit cycle and was consumed at write.
                    commit_ok, commit_err = commit_ctx.registry.verify_and_consume(
                        commit_ctx.approval_grant_id,
                        commit_ctx.action_fingerprint,
                        "sandbox_apply_patch",
                        commit_ctx.task_id,
                        commit_ctx.action_id,
                        agent_id=commit_ctx.agent_id,
                        target_path=repo_rel_target,
                        branch=branch,
                    )
                if not commit_ok:
                    abs_target.write_bytes(original_bytes)
                    attempts.append(
                        AttemptRecord(
                            attempt=attempt_idx,
                            status="rolled_back",
                            elapsed_s=round(time.perf_counter() - a_t0, 2),
                            gen_tps=gen_tps,
                            verification_output=f"[FAIL] git commit grant verification: {commit_err}",
                        )
                    )
                    prior_error = f"git commit grant verification failed: {commit_err}"
                    continue

                if self.controller.get_active_branch() != branch:
                    abs_target.write_bytes(original_bytes)
                    attempts.append(
                        AttemptRecord(
                            attempt=attempt_idx,
                            status="rolled_back",
                            elapsed_s=round(time.perf_counter() - a_t0, 2),
                            gen_tps=gen_tps,
                            verification_output="[FAIL] active git branch changed at commit boundary.",
                        )
                    )
                    prior_error = "active git branch changed at commit boundary"
                    continue

                if manifest_hash(abs_target.read_bytes()) != candidate_sha256:
                    abs_target.write_bytes(original_bytes)
                    attempts.append(
                        AttemptRecord(
                            attempt=attempt_idx,
                            status="rolled_back",
                            elapsed_s=round(time.perf_counter() - a_t0, 2),
                            gen_tps=gen_tps,
                            verification_output=(
                                "[FAIL] Candidate content changed before git commit."
                            ),
                        )
                    )
                    prior_error = "candidate manifest hash mismatch immediately before commit"
                    continue

                committed, sha_or_err = self._commit_only_target(repo_rel_target, commit_msg)
                if not committed:
                    abs_target.write_bytes(original_bytes)
                    attempts.append(
                        AttemptRecord(
                            attempt=attempt_idx,
                            status="rolled_back",
                            elapsed_s=round(time.perf_counter() - a_t0, 2),
                            gen_tps=gen_tps,
                            verification_output=f"{full_log}\n[FAIL] git commit --only: {sha_or_err}",
                        )
                    )
                    prior_error = f"git commit failed: {sha_or_err}"
                    continue

                attempts.append(
                    AttemptRecord(
                        attempt=attempt_idx,
                        status="passed",
                        elapsed_s=round(time.perf_counter() - a_t0, 2),
                        gen_tps=gen_tps,
                        verification_output=full_log,
                        commit_sha=sha_or_err,
                    )
                )
                return MissionReport(
                    mission_id=mission_id,
                    task_id=task_id,
                    branch=branch,
                    target_file=repo_rel_target,
                    model_name=spec.model_name,
                    status="committed",
                    reason=f"Verified via py_compile + ruff + pytest and committed atomically ({sha_or_err}).",
                    dry_run=False,
                    started_at_utc=started_iso,
                    finished_at_utc=datetime.now(timezone.utc).isoformat(),
                    total_elapsed_s=round(time.perf_counter() - t_start, 2),
                    commit_sha=sha_or_err,
                    attempts=attempts,
                )

            abs_target.write_bytes(original_bytes)
            assert hashlib.sha256(abs_target.read_bytes()).hexdigest() == original_sha256
            prior_error = full_log
            attempts.append(
                AttemptRecord(
                    attempt=attempt_idx,
                    status="rolled_back",
                    elapsed_s=round(time.perf_counter() - a_t0, 2),
                    gen_tps=gen_tps,
                    verification_output=full_log,
                )
            )

        return MissionReport(
            mission_id=mission_id,
            task_id=task_id,
            branch=branch,
            target_file=repo_rel_target,
            model_name=spec.model_name,
            status="rolled_back",
            reason=f"All {total_attempts} attempt(s) failed verification; target file restored bit-for-bit.",
            dry_run=spec.dry_run,
            started_at_utc=started_iso,
            finished_at_utc=datetime.now(timezone.utc).isoformat(),
            total_elapsed_s=round(time.perf_counter() - t_start, 2),
            attempts=attempts,
        )

    def execute_mission(self, spec: MissionSpec, deadline_utc: datetime) -> MissionReport:
        """Executes a single mission under an OS-level flock."""
        t_start = time.perf_counter()
        started_iso = datetime.now(timezone.utc).isoformat()
        mission_id = f"msn-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
        branch = self.controller.get_active_branch()

        exec_lock = AutonomousExecutionLock(lock_path=self.lock_path, label=f"mission:{mission_id}")
        try:
            exec_lock.acquire()
        except AutonomousLockError as exc:
            return MissionReport(
                mission_id=mission_id,
                branch=branch,
                target_file=spec.target_file,
                model_name=spec.model_name,
                status="locked",
                reason=str(exc),
                dry_run=spec.dry_run,
                started_at_utc=started_iso,
                finished_at_utc=datetime.now(timezone.utc).isoformat(),
                total_elapsed_s=round(time.perf_counter() - t_start, 2),
            )

        try:
            return self._execute_mission_unlocked(spec=spec, deadline_utc=deadline_utc)
        finally:
            if (
                self._llm_caller == self._call_ollama
                and not self._is_explicit_cloud_model(spec.model_name)
            ):
                self._unload_ollama(spec.model_name)
            exec_lock.release()

    def execute_queue(
        self,
        queue: MissionQueueSpec,
        deadline_utc: datetime,
        dry_run_override: bool = False,
        persist_queue_path: Optional[str | Path] = None,
    ) -> QueueRunReport:
        """
        Executes all enabled pending tasks in a MissionQueueSpec sequentially under ONE session flock.
        Isolates failures per task, enforces the shared deadline, and optionally persists state atomically.
        """
        t_start = time.perf_counter()
        started_iso = datetime.now(timezone.utc).isoformat()
        queue_run_id = f"qrun-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
        branch = self.controller.get_active_branch()
        effective_dry_run = dry_run_override or queue.default_dry_run

        exec_lock = AutonomousExecutionLock(lock_path=self.lock_path, label=f"queue:{queue_run_id}")
        try:
            exec_lock.acquire()
        except AutonomousLockError as exc:
            return QueueRunReport(
                queue_run_id=queue_run_id,
                queue_name=queue.queue_name,
                branch=branch,
                status="locked",
                reason=str(exc),
                dry_run=effective_dry_run,
                started_at_utc=started_iso,
                finished_at_utc=datetime.now(timezone.utc).isoformat(),
                total_elapsed_s=round(time.perf_counter() - t_start, 2),
                total_tasks=len(queue.tasks),
                executed_tasks=0,
                succeeded_tasks=0,
                failed_tasks=0,
                skipped_tasks=len(queue.tasks),
            )

        loaded_models: set[str] = set()
        results: List[MissionReport] = []
        skipped = 0
        succeeded = 0
        failed = 0
        stop_reason = ""
        final_status = "completed"

        try:
            if not self.controller.is_isolated_branch(branch):
                return QueueRunReport(
                    queue_run_id=queue_run_id,
                    queue_name=queue.queue_name,
                    branch=branch,
                    status="blocked",
                    reason=f"Refused queue execution on non-isolated branch '{branch}'. Allowed prefixes: {ALLOWED_MISSION_PREFIXES}",
                    dry_run=effective_dry_run,
                    started_at_utc=started_iso,
                    finished_at_utc=datetime.now(timezone.utc).isoformat(),
                    total_elapsed_s=round(time.perf_counter() - t_start, 2),
                    total_tasks=len(queue.tasks),
                    executed_tasks=0,
                    succeeded_tasks=0,
                    failed_tasks=0,
                    skipped_tasks=len(queue.tasks),
                )

            runnable = [t for t in queue.tasks if t.enabled and t.status == "pending"]
            skipped += len(queue.tasks) - len(runnable)
            if not runnable:
                return QueueRunReport(
                    queue_run_id=queue_run_id,
                    queue_name=queue.queue_name,
                    branch=branch,
                    status="empty",
                    reason="No enabled pending tasks left in queue.",
                    dry_run=effective_dry_run,
                    started_at_utc=started_iso,
                    finished_at_utc=datetime.now(timezone.utc).isoformat(),
                    total_elapsed_s=round(time.perf_counter() - t_start, 2),
                    total_tasks=len(queue.tasks),
                    executed_tasks=0,
                    succeeded_tasks=0,
                    failed_tasks=0,
                    skipped_tasks=skipped,
                )

            prev_model: Optional[str] = None
            for idx, item in enumerate(runnable):
                if self._stop_requested:
                    skipped += len(runnable) - idx
                    final_status = "interrupted"
                    stop_reason = "Graceful stop signal received before starting remaining tasks."
                    break

                if datetime.now(timezone.utc) >= deadline_utc:
                    skipped += len(runnable) - idx
                    final_status = "timed_out"
                    stop_reason = "Shared queue deadline reached; remaining tasks skipped safely."
                    break

                task_spec = item.spec.model_copy(update={"dry_run": item.spec.dry_run or effective_dry_run})
                if (
                    prev_model
                    and prev_model != task_spec.model_name
                    and self._llm_caller == self._call_ollama
                    and not self._is_explicit_cloud_model(prev_model)
                ):
                    self._unload_ollama(prev_model)
                prev_model = task_spec.model_name
                if not self._is_explicit_cloud_model(task_spec.model_name):
                    loaded_models.add(task_spec.model_name)

                rep = self._execute_mission_unlocked(spec=task_spec, deadline_utc=deadline_utc, task_id=item.id)
                results.append(rep)

                if rep.status in ("committed", "dry_run_passed"):
                    succeeded += 1
                    if not task_spec.dry_run:
                        item.status = rep.status
                else:
                    failed += 1
                    if not task_spec.dry_run and rep.status in ("rolled_back", "blocked"):
                        item.status = rep.status

                if persist_queue_path and not task_spec.dry_run:
                    save_mission_queue_atomic(queue, persist_queue_path)

                if rep.status == "interrupted":
                    skipped += len(runnable) - idx - 1
                    final_status = "interrupted"
                    stop_reason = rep.reason
                    break
                if rep.status == "timed_out":
                    skipped += len(runnable) - idx - 1
                    final_status = "timed_out"
                    stop_reason = rep.reason
                    break
                if queue.stop_on_failure and rep.status not in ("committed", "dry_run_passed"):
                    skipped += len(runnable) - idx - 1
                    final_status = "partial"
                    stop_reason = f"Halted queue on failure of task '{item.id}' (stop_on_failure=True)."
                    break

            if final_status == "completed" and failed > 0:
                final_status = "partial"
            if not stop_reason:
                stop_reason = f"Executed {len(results)} task(s): {succeeded} succeeded, {failed} failed, {skipped} skipped."

            return QueueRunReport(
                queue_run_id=queue_run_id,
                queue_name=queue.queue_name,
                branch=branch,
                status=final_status,
                reason=stop_reason,
                dry_run=effective_dry_run,
                started_at_utc=started_iso,
                finished_at_utc=datetime.now(timezone.utc).isoformat(),
                total_elapsed_s=round(time.perf_counter() - t_start, 2),
                total_tasks=len(queue.tasks),
                executed_tasks=len(results),
                succeeded_tasks=succeeded,
                failed_tasks=failed,
                skipped_tasks=skipped,
                results=results,
            )
        finally:
            if self._llm_caller == self._call_ollama:
                for m_name in loaded_models:
                    self._unload_ollama(m_name)
            exec_lock.release()
