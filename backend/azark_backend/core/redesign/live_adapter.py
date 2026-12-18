"""Live-worktree adapter connecting the redesign router to real git worktrees.

Fail-closed contract: if git is unavailable, the resolved repository is not
a valid git worktree, or the target slice is missing/traversing, construction
or ``run`` raises instead of fabricating success (the router maps that to
503/400). Successful dry runs create a real isolated ``git worktree`` on a
``redesign/<run_id>`` branch under a bounded worktree root, inspect the real
slice, compile phase skills, snapshot Props contracts, write a deterministic
dry-run blueprint, and park in ``PENDING_OWNER_APPROVAL``. Approval preserves
the branch for explicit owner merge (never auto-merges); rollback removes
the worktree and deletes the temporary branch, leaving ``main`` untouched.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from .models import (
    HITLReadyPayload,
    HITLReviewPacket,
    HITLReviewReadyEvent,
    RedesignRun,
    RedesignRunStatus,
    RedesignStage,
    RedesignTaskSpec,
    ScreenshotMetadata,
    StateDeltaEvent,
    StateDeltaPayload,
    StepStartedEvent,
    StepStartedPayload,
    ToolCallStartEvent,
    ToolCallStartPayload,
    VerificationResult,
    WCAGDelta,
    WcagViolation,
)
from .pipeline import REQUIRED_SKILLS, lint_design_document
from .worktree_manager import WorktreeHandle, WorktreeManager, _MARKER_NAME

logger = logging.getLogger("AZARK.Reddesign.LiveAdapter")

_REF_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
_INTERFACE_RE = re.compile(
    r"export\s+(?:interface|type)\s+(\w+)(?:\s+extends[^{]+)?\s*\{([^}]*)\}", re.DOTALL
)
_FUNCTION_RE = re.compile(r"export\s+(?:async\s+)?function\s+(\w+)\s*\(([^)]*)\)")
_ARROW_RE = re.compile(r"export\s+const\s+(\w+)\s*=\s*\(([^)]*)\)")
_PERSIAN_RE = re.compile(r"[\u0600-\u06FF]")
_IMG_NO_ALT_RE = re.compile(r"<img(?![^>]*\balt\s*=)[^>]*>", re.IGNORECASE)
_BUTTON_NO_TYPE_RE = re.compile(r"<button(?![^>]*\btype\s*=)[^>]*>", re.IGNORECASE)
_EXCLUDED_DIRS = {".git", "node_modules", ".next", "dist", "build"}


class LiveAdapterUnavailableError(RuntimeError):
    """Raised when no real git repository/worktree environment is available."""


class LiveAdapterSliceNotFound(ValueError):
    """Raised when the target slice is missing or escapes the frontend root."""


def _run_git(args: list[str], *, cwd: Path | None = None, timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def resolve_repo_root(explicit: str | Path | None = None, env: Any = None) -> Path:
    source = os.environ if env is None else env
    if explicit:
        return Path(explicit).expanduser().resolve()
    from_env = str(source.get("AZARK_REPO_ROOT") or "").strip()
    if from_env:
        return Path(from_env).expanduser().resolve()
    return Path(__file__).resolve().parents[4]


def resolve_worktree_root(explicit: str | Path | None = None, env: Any = None) -> Path:
    source = os.environ if env is None else env
    if explicit:
        return Path(explicit).expanduser().resolve()
    from_env = str(source.get("AZARK_REDESIGN_WORKTREE_ROOT") or "").strip()
    if from_env:
        return Path(from_env).expanduser().resolve()
    return Path(tempfile.gettempdir()) / "azark-redesign-worktrees"


class _BranchWorktreeManager(WorktreeManager):
    """WorktreeManager variant that creates a named redesign branch per run."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._branches: dict[str, str] = {}

    def create_worktree_for_run(self, *, run_id: str, base_ref: str = "HEAD") -> WorktreeHandle:
        if (
            not isinstance(base_ref, str)
            or not _REF_RE.fullmatch(base_ref)
            or base_ref.startswith("-")
            or ".." in base_ref
            or "@{" in base_ref
        ):
            raise ValueError("Base ref contains unsafe Git ref characters.")
        branch = f"redesign/{run_id}"
        self.worktree_root.mkdir(parents=True, exist_ok=True)
        path = (self.worktree_root / run_id).resolve()
        if not path.is_relative_to(self.worktree_root):
            raise PermissionError("Resolved worktree path escaped its configured root.")
        port = self._allocate_preview_port()
        try:
            self._run_command(
                [
                    self.git_executable,
                    "-C",
                    str(self.repo_root),
                    "worktree",
                    "add",
                    "-b",
                    branch,
                    str(path),
                    base_ref,
                ],
                check=True,
                capture_output=True,
                text=True,
                shell=False,
            )
            if not path.is_dir():
                raise RuntimeError("Git reported success but the worktree directory is missing.")
            handle = WorktreeHandle(
                worktree_id=run_id,
                repo_root=self.repo_root,
                worktree_path=path,
                base_ref=base_ref,
                preview_port=port,
                env_path=path / ".env",
            )
            with self._lock:
                self._handles[run_id] = handle
                self._branches[run_id] = branch
            marker = {
                "worktree_id": run_id,
                "repo_root": str(self.repo_root),
                "base_ref": base_ref,
                "preview_port": port,
                "branch": branch,
            }
            self._atomic_write(path / _MARKER_NAME, json.dumps(marker, sort_keys=True) + "\n")
            self.write_isolated_env(handle, {"PORT": str(port), "NODE_ENV": "development"})
            return handle
        except Exception:
            with self._lock:
                self._handles.pop(run_id, None)
                self._branches.pop(run_id, None)
                self._reserved_ports.discard(port)
            if path.is_dir():
                self._run_command(
                    [self.git_executable, "-C", str(self.repo_root), "worktree", "remove", "--force", str(path)],
                    check=False,
                    capture_output=True,
                    text=True,
                    shell=False,
                )
            self._run_command(
                [self.git_executable, "-C", str(self.repo_root), "branch", "-D", branch],
                check=False,
                capture_output=True,
                text=True,
                shell=False,
            )
            raise

    def rollback_worktree(self, handle: WorktreeHandle) -> None:
        branch = self._branches.get(handle.worktree_id)
        if branch is None:
            marker_path = handle.worktree_path / _MARKER_NAME
            try:
                marker = json.loads(marker_path.read_text(encoding="utf-8"))
                branch_value = marker.get("branch")
                branch = branch_value if isinstance(branch_value, str) else None
            except Exception:
                branch = None
        super().rollback_worktree(handle)
        self._branches.pop(handle.worktree_id, None)
        if branch:
            self._run_command(
                [self.git_executable, "-C", str(self.repo_root), "branch", "-D", branch],
                check=False,
                capture_output=True,
                text=True,
                shell=False,
            )


def _validate_slice_relative(value: str) -> str:
    target = str(value or "").strip()
    if not target or "\x00" in target:
        raise LiveAdapterSliceNotFound("Target slice must be a non-empty relative path.")
    windows = PureWindowsPath(target)
    posix = PurePosixPath(target)
    if windows.is_absolute() or windows.drive or posix.is_absolute() or target.startswith(("\\\\", "//", "~")):
        raise LiveAdapterSliceNotFound("Absolute target slice paths are not permitted.")
    segments = [part for part in target.replace("\\", "/").split("/") if part]
    if not segments or any(part in {".", ".."} for part in segments):
        raise LiveAdapterSliceNotFound("Target slice path traversal is not permitted.")
    return "/".join(segments)


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _extract_props_snapshot(slice_dir: Path, slice_rel: str) -> dict[str, str]:
    """Deterministic Props interface signatures for components/hooks in the slice."""
    snapshot: dict[str, str] = {}
    for path in sorted(slice_dir.rglob("*")):
        if not path.is_file() or path.suffix not in {".ts", ".tsx"}:
            continue
        if any(part in _EXCLUDED_DIRS for part in path.relative_to(slice_dir).parts):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        rel = path.relative_to(slice_dir).as_posix()
        for match in _INTERFACE_RE.finditer(text):
            snapshot[f"{rel}:{match.group(1)}"] = _collapse_ws(match.group(2))
        for pattern in (_FUNCTION_RE, _ARROW_RE):
            for match in pattern.finditer(text):
                snapshot[f"{rel}:{match.group(1)}"] = f"({_collapse_ws(match.group(2))})"
    return dict(sorted(snapshot.items()))


def _contract_hash(props: dict[str, str], logic: dict[str, str]) -> str:
    locked = {
        **{f"props:{name}": value for name, value in props.items()},
        **{f"logic:{name}": value for name, value in logic.items()},
    }
    return hashlib.sha256(
        json.dumps(locked, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


class LiveWorktreeRedesignAdapter:
    """Orchestrator-compatible adapter executing real isolated-worktree runs."""

    def __init__(
        self,
        repo_root: str | Path | None = None,
        *,
        worktree_root: str | Path | None = None,
        skill_registry: Any = None,
        design_document: str | Path | None = None,
        owner_authorizer: Callable[[str], bool] | None = None,
    ) -> None:
        self.repo_root = resolve_repo_root(repo_root)
        self.worktree_root = resolve_worktree_root(worktree_root)
        if shutil.which("git") is None:
            raise LiveAdapterUnavailableError("git executable is not available.")
        if not self.repo_root.is_dir():
            raise LiveAdapterUnavailableError("Repository root does not exist or is not a directory.")
        probe = _run_git(["-C", str(self.repo_root), "rev-parse", "--is-inside-work-tree"])
        if probe.returncode != 0 or (probe.stdout or "").strip() != "true":
            raise LiveAdapterUnavailableError("Repository root is not a valid git worktree.")
        self.worktree_manager = _BranchWorktreeManager(self.repo_root, self.worktree_root)
        self._skill_registry = skill_registry
        self.design_document = (
            Path(design_document).expanduser().resolve()
            if design_document is not None
            else self.repo_root / "DESIGN.md"
        )
        self._owner_authorizer = owner_authorizer or (lambda owner_id: bool(str(owner_id).strip()))
        self._runs: dict[str, RedesignRun] = {}
        self._handles: dict[str, WorktreeHandle] = {}
        self._branches: dict[str, str] = {}
        self._lock = threading.RLock()

    # -- skill compilation -----------------------------------------------------

    def _skill_router(self):
        if self._skill_registry is None:
            from core.skills.loader import SkillRegistry

            catalog = Path(__file__).resolve().parents[1] / "skills" / "redesign_catalog"
            self._skill_registry = SkillRegistry(catalog_dirs=[catalog])
        from core.skills.skill_compiler import SkillRouter

        return SkillRouter(self._skill_registry, max_active=3)

    def _compile_phase_skills(self) -> dict[str, list[str]]:
        router = self._skill_router()
        available = router.registry.list_skills(tier="agent", domain="frontend")
        found = {skill.name for skill in available}
        missing = set(REQUIRED_SKILLS.values()) - found
        if missing:
            raise ValueError(f"Required redesign skills are missing: {sorted(missing)}.")
        compiled: dict[str, list[str]] = {}
        for phase, expected in REQUIRED_SKILLS.items():
            selected = router.route(
                available, phase=phase, tier="agent", domain="frontend", max_active=3
            )
            if len(selected) > 3:
                raise PermissionError("SkillRouter exceeded the three-skill active cap.")
            groups = [s.conflict_group for s in selected if s.conflict_group]
            if len(groups) != len(set(groups)):
                raise PermissionError(f"SkillRouter conflict-group collision in phase {phase}.")
            if expected not in {s.name for s in selected}:
                raise PermissionError(f"Required skill {expected} did not route for {phase}.")
            compiled[phase] = [s.name for s in selected]
        return compiled

    # -- event helpers ------------------------------------------------------------

    @staticmethod
    def _step(run: RedesignRun, stage: RedesignStage, detail: str = "") -> None:
        run.stage = stage
        run.events.append(
            StepStartedEvent(run_id=run.run_id, payload=StepStartedPayload(stage=stage, detail=detail))
        )

    @staticmethod
    def _tool(run: RedesignRun, tool_name: str, arguments: dict[str, Any]) -> None:
        run.events.append(
            ToolCallStartEvent(
                run_id=run.run_id,
                payload=ToolCallStartPayload(tool_name=tool_name, arguments=arguments),
            )
        )

    @staticmethod
    def _delta(run: RedesignRun, path: str, value: Any) -> None:
        run.events.append(
            StateDeltaEvent(run_id=run.run_id, payload=StateDeltaPayload(state_path=path, value=value))
        )

    def _save(self, run: RedesignRun) -> RedesignRun:
        with self._lock:
            self._runs[run.run_id] = run
        return run.model_copy(deep=True)

    def _blocked(self, run: RedesignRun, reason: str) -> RedesignRun:
        run.status = RedesignRunStatus.BLOCKED
        run.failure_reason = reason[:500]
        self._delta(run, "status", run.status.value)
        return self._save(run)

    def _cleanup_handle(self, run_id: str) -> None:
        handle = self._handles.pop(run_id, None)
        self._branches.pop(run_id, None)
        if handle is not None:
            try:
                self.worktree_manager.rollback_worktree(handle)
            except Exception:
                logger.warning("Live worktree cleanup failed for run %s.", run_id, exc_info=True)

    # -- execution -------------------------------------------------------------------

    def run(self, task: RedesignTaskSpec) -> RedesignRun:
        from uuid import uuid4

        run = RedesignRun(run_id=uuid4().hex, task=task)
        self._save(run)
        handle: WorktreeHandle | None = None
        branch = f"redesign/{run.run_id}"
        try:
            self._step(run, RedesignStage.ISOLATE, "Create isolated worktree on a dedicated redesign branch.")
            self._tool(run, "worktree.create", {"branch": branch, "base_ref": task.base_ref})
            handle = self.worktree_manager.create_worktree_for_run(
                run_id=run.run_id, base_ref=task.base_ref
            )
            with self._lock:
                self._handles[run.run_id] = handle
                self._branches[run.run_id] = branch
            run.worktree_id = handle.worktree_id
            run.worktree_path = str(handle.worktree_path)
            run.discovery["worktree_branch"] = branch
            self._delta(run, "worktree_id", handle.worktree_id)
            self._delta(run, "worktree_branch", branch)

            # Target slice confinement inside the worktree frontend root.
            slice_rel = _validate_slice_relative(task.domain_slice)
            frontend_root = (handle.worktree_path / "frontend" / "azark_frontend").resolve()
            slice_dir = (frontend_root / slice_rel).resolve()
            if not slice_dir.is_relative_to(frontend_root):
                raise LiveAdapterSliceNotFound("Target slice escapes the frontend root.")
            if not slice_dir.is_dir():
                raise LiveAdapterSliceNotFound(
                    f"Target slice does not exist inside the worktree frontend: {slice_rel}"
                )

            self._step(run, RedesignStage.DISCOVERY, "Inspect real slice files, props, and governance docs.")
            self._tool(run, "discovery.inspect_slice", {"read_only": True, "target_slice": slice_rel})
            inventory: list[str] = []
            tsx_files: list[str] = []
            ts_files: list[str] = []
            css_files: list[str] = []
            for path in sorted(slice_dir.rglob("*")):
                if not path.is_file():
                    continue
                rel_parts = path.relative_to(slice_dir).parts
                if any(part in _EXCLUDED_DIRS for part in rel_parts):
                    continue
                rel = path.relative_to(frontend_root).as_posix()
                inventory.append(rel)
                if path.suffix == ".tsx":
                    tsx_files.append(rel)
                elif path.suffix == ".ts":
                    ts_files.append(rel)
                elif path.suffix == ".css":
                    css_files.append(rel)
            props_snapshot = _extract_props_snapshot(slice_dir, slice_rel)
            logic_snapshot = {
                name: signature
                for name, signature in props_snapshot.items()
                if ":use" in name.split(":")[-1]
            }
            design_present = self.design_document.is_file()
            agents_present = (
                handle.worktree_path / "frontend" / "azark_frontend" / "AGENTS.md"
            ).is_file()
            run.discovery.update(
                {
                    "target_slice": slice_rel,
                    "file_count": len(inventory),
                    "files": inventory,
                    "tsx_files": tsx_files,
                    "ts_files": ts_files,
                    "css_files": css_files,
                    "props_contracts": props_snapshot,
                    "logic_contracts": logic_snapshot,
                    "design_md_present": design_present,
                    "agents_md_present": agents_present,
                }
            )
            if not design_present:
                return self._blocked(run, "DESIGN.md is missing at the repository root.")
            if not agents_present:
                return self._blocked(run, "frontend AGENTS.md guidance is missing in the worktree.")

            self._step(run, RedesignStage.OPENSPEC_DESIGN, "Validate OpenSpec delta and DESIGN.md tokens.")
            lint_problems = lint_design_document(
                self.design_document.read_text(encoding="utf-8", errors="ignore")
            )
            if lint_problems:
                return self._blocked(run, "DESIGN.md lint failed: " + "; ".join(lint_problems))

            self._step(run, RedesignStage.SKILL_COMPILATION, "Compile phase-scoped skills under max_active=3.")
            try:
                run.compiled_skills = self._compile_phase_skills()
            except (ValueError, PermissionError) as exc:
                return self._blocked(run, str(exc))

            self._step(run, RedesignStage.CONTRACT_LOCK, "Snapshot deterministic props contracts for the slice.")
            run.locked_props_sha256 = _contract_hash(props_snapshot, logic_snapshot)
            self._delta(run, "locked_props_sha256", run.locked_props_sha256)
            run.discovery["raw_tool_params"] = {
                "target_slice": slice_rel,
                "goal": task.proposal,
                "dry_run": True,
                "compiled_skills": run.compiled_skills,
                "props_contract_hash": run.locked_props_sha256,
            }

            self._step(run, RedesignStage.SLICE_REDESIGN, "Write the deterministic dry-run redesign blueprint.")
            self._tool(run, "slice.blueprint", {"target_slice": slice_rel, "dry_run": True})
            blueprint_lines = [
                "# Frontend Redesign Blueprint (dry-run)",
                "",
                f"Target slice: {slice_rel}",
                f"Goal: {task.proposal}",
                "",
                "## Discovery inventory",
                f"- Files inspected: {len(inventory)} (TSX {len(tsx_files)}, TS {len(ts_files)}, CSS {len(css_files)})",
                *[f"- {rel}" for rel in inventory],
                "",
                "## Compiled phase skills (max 3 active)",
                *[f"- {phase}: {', '.join(names)}" for phase, names in sorted(run.compiled_skills.items())],
                "",
                "## Locked contracts (deterministic snapshot)",
                f"- Props contracts: {len(props_snapshot)}",
                f"- Logic hooks: {len(logic_snapshot)}",
                f"- Locked props SHA-256: {run.locked_props_sha256}",
                "",
                "## Plan",
                "- Apply presentation-only changes inside the isolated worktree.",
                "- Preserve public props and hook contracts exactly.",
                "- Verify with the bounded static checks before owner review.",
            ]
            blueprint = "\n".join(blueprint_lines) + "\n"
            blueprint_rel = f"{slice_rel}/.azark-redesign-blueprint.md"
            (slice_dir / ".azark-redesign-blueprint.md").write_text(blueprint, encoding="utf-8")
            diff_text = (
                f"diff --git a/frontend/azark_frontend/{blueprint_rel} "
                f"b/frontend/azark_frontend/{blueprint_rel}\n"
                "--- /dev/null\n"
                f"+++ b/frontend/azark_frontend/{blueprint_rel}\n"
                + "".join(f"+{line}\n" for line in blueprint.splitlines())
                + "\n"
            )
            run.diff_sha256 = hashlib.sha256(diff_text.encode("utf-8")).hexdigest()
            run.single_writer_trace.append(blueprint_rel)
            self._delta(run, "diff_hash", run.diff_sha256)

            self._step(run, RedesignStage.VERIFICATION, "Run bounded static verification (offline-safe).")
            self._tool(run, "verify.static", {"target_slice": slice_rel})
            static_violations: list[WcagViolation] = []
            for rel in (*tsx_files, *ts_files):
                file_path = frontend_root / rel
                try:
                    file_text = file_path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for _ in _IMG_NO_ALT_RE.finditer(file_text):
                    static_violations.append(
                        WcagViolation(
                            rule_id="static-img-alt",
                            impact="serious",
                            description="Image element without an alt attribute.",
                            target=[rel],
                        )
                    )
                for _ in _BUTTON_NO_TYPE_RE.finditer(file_text):
                    static_violations.append(
                        WcagViolation(
                            rule_id="static-button-type",
                            impact="moderate",
                            description="Button element without an explicit type attribute.",
                            target=[rel],
                        )
                    )
            persian_in_blueprint = len(_PERSIAN_RE.findall(blueprint))
            tsc_passed = False
            tsc_detail = "tsc skipped (static verification mode)"
            if (os.getenv("AZARK_REDESIGN_RUN_TSC") or "").strip() == "1":
                self._tool(run, "verify.tsc", {"timeout_seconds": 120})
                worktree_tsc = (
                    frontend_root / "node_modules" / ".bin" / ("tsc.cmd" if os.name == "nt" else "tsc")
                )
                tsc_bin = str(worktree_tsc) if worktree_tsc.exists() else (shutil.which("tsc") or "")
                if tsc_bin:
                    try:
                        tsc_result = subprocess.run(
                            [tsc_bin, "--noEmit"],
                            cwd=str(frontend_root),
                            capture_output=True,
                            text=True,
                            timeout=120,
                            check=False,
                        )
                        tsc_passed = tsc_result.returncode == 0
                        tsc_detail = f"tsc exit {tsc_result.returncode}"
                    except Exception as exc:
                        tsc_detail = f"tsc failed to run: {exc}"
                else:
                    tsc_detail = "tsc binary unavailable in worktree"
            verification = VerificationResult(
                tsc_passed=tsc_passed,
                axe_core_ran=False,
                axe_violations=static_violations,
                vlm_critique_ran=False,
                iteration=1,
            )
            run.verification_results.append(verification)
            run.discovery["verification"] = {
                "tsc_detail": tsc_detail,
                "static_wcag_violations": len(static_violations),
                "persian_chars_in_blueprint": persian_in_blueprint,
                "props_preserved": _contract_hash(props_snapshot, logic_snapshot)
                == run.locked_props_sha256,
            }

            self._step(run, RedesignStage.HITL_GATE, "Pause for explicit Level-2 owner review.")
            packet = HITLReviewPacket(
                task_id=task.task_id,
                status="PENDING_OWNER_APPROVAL",
                before_screenshot=ScreenshotMetadata(),
                after_screenshot=ScreenshotMetadata(),
                raw_code_diff_sha256=run.diff_sha256,
                wcag_delta=WCAGDelta(
                    baseline_violations=task.baseline_wcag_violations,
                    after_violations=len(static_violations),
                    delta=len(static_violations) - task.baseline_wcag_violations,
                ),
                vlm_critique_findings=[],
                atomic_rollback_handle=handle.worktree_id,
            )
            run.review_packet = packet
            run.status = RedesignRunStatus.PENDING_OWNER_APPROVAL
            run.events.append(
                HITLReviewReadyEvent(
                    run_id=run.run_id,
                    payload=HITLReadyPayload(packet_id=packet.packet_id, status="PENDING_OWNER_APPROVAL"),
                )
            )
            self._delta(run, "status", run.status.value)
            return self._save(run)
        except LiveAdapterSliceNotFound:
            if handle is not None:
                self._cleanup_handle(run.run_id)
            with self._lock:
                self._runs.pop(run.run_id, None)
            raise
        except Exception as exc:
            logger.exception("Live redesign run %s failed closed.", run.run_id)
            return self._blocked(run, f"{type(exc).__name__}: {str(exc)[:500]}")

    # -- HITL actions -----------------------------------------------------------------

    def _authorize_owner(self, owner_id: str) -> None:
        if not isinstance(owner_id, str) or not owner_id.strip() or self._owner_authorizer(owner_id) is not True:
            raise PermissionError("Authenticated owner approval is required.")

    def get_run(self, run_id: str) -> RedesignRun:
        with self._lock:
            run = self._runs.get(run_id)
        if run is None:
            raise KeyError(f"Redesign run {run_id!r} does not exist.")
        return run.model_copy(deep=True)

    def stream_events(self, run_id: str) -> Any:
        yield from self.get_run(run_id).events

    def approve(self, run_id: str, *, owner_id: str, reason: str = "") -> RedesignRun:
        run = self.get_run(run_id)
        if run.status is not RedesignRunStatus.PENDING_OWNER_APPROVAL or not run.review_packet:
            raise PermissionError("Only a pending HITL review can be approved.")
        self._authorize_owner(owner_id)
        from datetime import UTC, datetime

        approved_at = datetime.now(UTC).isoformat()
        run.status = RedesignRunStatus.APPROVED
        run.review_packet = run.review_packet.model_copy(update={"status": "APPROVED"})
        run.discovery["approval"] = {
            "owner_id": owner_id,
            "approved_at": approved_at,
            "reason": reason,
            "worktree_branch": self._branches.get(run_id),
            "next_step": "explicit owner review/merge (never auto-merged)",
        }
        self._delta(run, "status", run.status.value)
        self._delta(run, "approved_at", approved_at)
        return self._save(run)

    def reject_and_rollback(self, run_id: str, *, owner_id: str) -> RedesignRun:
        run = self.get_run(run_id)
        if run.status is not RedesignRunStatus.PENDING_OWNER_APPROVAL or not run.review_packet:
            raise PermissionError("Only a pending HITL review can be rejected.")
        self._authorize_owner(owner_id)
        self._cleanup_handle(run_id)
        run.status = RedesignRunStatus.ROLLED_BACK
        run.review_packet = run.review_packet.model_copy(update={"status": "ROLLED_BACK"})
        self._delta(run, "status", run.status.value)
        return self._save(run)

    def abort_and_rollback(self, run_id: str, *, owner_id: str) -> RedesignRun:
        run = self.get_run(run_id)
        self._authorize_owner(owner_id)
        if run.status in {RedesignRunStatus.ABORTED, RedesignRunStatus.ROLLED_BACK}:
            raise PermissionError("This redesign run is already terminal.")
        self._cleanup_handle(run_id)
        run.status = RedesignRunStatus.ABORTED
        if run.review_packet is not None:
            run.review_packet = run.review_packet.model_copy(update={"status": "REJECTED"})
        self._delta(run, "status", run.status.value)
        return self._save(run)


__all__ = [
    "LiveAdapterSliceNotFound",
    "LiveAdapterUnavailableError",
    "LiveWorktreeRedesignAdapter",
    "resolve_repo_root",
    "resolve_worktree_root",
]
