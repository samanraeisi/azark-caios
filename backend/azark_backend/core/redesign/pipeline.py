"""Eight-stage, serial-writer frontend redesign state machine."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from core.security.flowsh_guard import FlowshCommandGuard
from core.security.sandbox import ExecutionSandbox
from core.skills.loader import SkillRegistry
from core.skills.skill_compiler import CompiledMetaSkill, SkillRouter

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
)
from .worktree_manager import WorktreeHandle

logger = logging.getLogger(__name__)

MAX_VERIFICATION_ITERATIONS = 3
REQUIRED_SKILLS = {
    "discovery": "frontend-slice-discovery",
    "logic_isolation": "frontend-logic-separation",
    "implementation": "frontend-slice-redesign",
    "audit": "frontend-visual-wcag-audit",
}


class WorktreeOperations(Protocol):
    def create_worktree(self, *, base_ref: str = "HEAD") -> WorktreeHandle: ...

    def rollback_worktree(self, handle: WorktreeHandle) -> None: ...


class CircuitState(str, Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class DoomLoopDetector:
    """Three-state circuit breaker for repeated visual critique signatures."""

    def __init__(self) -> None:
        self.state = CircuitState.CLOSED
        self._last_signature = ""
        self._repeats = 0

    def allow_attempt(self) -> bool:
        if self.state is CircuitState.OPEN:
            self.state = CircuitState.HALF_OPEN
            return True
        return self.state is not CircuitState.HALF_OPEN

    def observe_failure(self, signature: str) -> None:
        if self.state is CircuitState.HALF_OPEN:
            self.state = CircuitState.OPEN
            return
        if signature == self._last_signature:
            self._repeats += 1
        else:
            self._last_signature = signature
            self._repeats = 1
        if self._repeats >= 2:
            self.state = CircuitState.OPEN

    def observe_success(self) -> None:
        self.state = CircuitState.CLOSED
        self._last_signature = ""
        self._repeats = 0


@dataclass(frozen=True)
class SliceEditResult:
    diff: str
    props_contracts_after: Mapping[str, str]
    logic_contracts_after: Mapping[str, str]



@dataclass(frozen=True)
class ReadOnlyDiscoveryContext:
    """Bounded read-only file access supplied to parallel discovery workers."""

    task_id: str
    worktree_id: str
    workspace_root: Path
    max_file_bytes: int = 1_000_000

    def _resolve(self, relative_path: str) -> Path:
        candidate = (self.workspace_root / relative_path).resolve()
        if not candidate.is_relative_to(self.workspace_root.resolve()):
            raise PermissionError("Discovery file path escaped the isolated workspace.")
        if any(
            part == ".git" or part.casefold().startswith(".env")
            for part in candidate.relative_to(self.workspace_root.resolve()).parts
        ):
            raise PermissionError("Discovery cannot read Git metadata or environment files.")
        return candidate

    def read_text(self, relative_path: str) -> str:
        path = self._resolve(relative_path)
        if not path.is_file():
            raise FileNotFoundError(f"Discovery file does not exist: {relative_path}")
        if path.stat().st_size > self.max_file_bytes:
            raise ValueError(f"Discovery file exceeds the {self.max_file_bytes}-byte read limit.")
        return path.read_text(encoding="utf-8")

    def list_files(self, *, limit: int = 2000) -> list[str]:
        if limit < 1:
            raise ValueError("Discovery file listing limit must be positive.")
        found: list[str] = []
        excluded = {".git", "node_modules", ".next", "dist", "build"}
        for path in self.workspace_root.rglob("*"):
            relative = path.relative_to(self.workspace_root)
            if any(part in excluded or part.casefold().startswith(".env") for part in relative.parts):
                continue
            if path.is_file():
                found.append(relative.as_posix())
                if len(found) > limit:
                    raise ValueError(f"Discovery file listing exceeded its {limit}-file limit.")
        return sorted(found)


Reader = Callable[[ReadOnlyDiscoveryContext], Any]
SliceRedesigner = Callable[[str, WorktreeHandle, Mapping[str, str]], SliceEditResult]
Verifier = Callable[[WorktreeHandle, int], VerificationResult]
Fixer = Callable[[WorktreeHandle, VerificationResult], bool]
SandboxFactory = Callable[[WorktreeHandle], ExecutionSandbox]
ContractVerifier = Callable[[WorktreeHandle, RedesignTaskSpec], bool]


def lint_design_document(text: str) -> list[str]:
    """Validate governed YAML token frontmatter and required design sections."""
    problems: list[str] = []
    if not text.startswith("---\n"):
        return ["DESIGN.md must start with YAML frontmatter."]
    parts = re.split(r"^---[ \t]*$", text, maxsplit=2, flags=re.MULTILINE)
    if len(parts) != 3:
        return ["DESIGN.md YAML frontmatter is not closed."]
    try:
        import yaml
    except ImportError as exc:
        return [f"DESIGN.md YAML parser is unavailable: {type(exc).__name__}."]
    try:
        frontmatter = yaml.safe_load(parts[1])
    except yaml.YAMLError as exc:
        return [f"DESIGN.md YAML frontmatter could not be parsed: {type(exc).__name__}."]
    if not isinstance(frontmatter, dict):
        return ["DESIGN.md frontmatter must be a YAML object."]
    system = frontmatter.get("design_system")
    if not isinstance(system, dict):
        return ["DESIGN.md requires a design_system token object."]
    colors = system.get("colors")
    typography = system.get("typography")
    spacing = system.get("spacing")
    if not isinstance(colors, dict) or not colors:
        problems.append("Design tokens must define colors.")
    elif any(not isinstance(value, str) or not value.startswith("oklch(") for value in colors.values()):
        problems.append("Every color token must use an OKLCH value.")
    if not isinstance(typography, dict) or not isinstance(typography.get("families"), dict):
        problems.append("Typography must define font families.")
    elif (
        typography["families"].get("latin") != "Inter"
        or typography["families"].get("persian") != "Vazirmatn"
        or typography.get("numeric_features") != "tabular-nums"
    ):
        problems.append("Typography must define Inter, Vazirmatn, and tabular-nums.")
    if (
        not isinstance(spacing, dict)
        or spacing.get("base") != "4px"
        or "8px" not in spacing.get("scale", [])
    ):
        problems.append("Spacing must include the 4px base and 8px rhythm.")
    contrast = system.get("contrast")
    if not isinstance(contrast, dict):
        problems.append("Design tokens must define WCAG contrast minima.")
        contrast = {}
    if contrast.get("normal_text_minimum") != "4.5:1":
        problems.append("Normal text contrast must declare the WCAG 2.2 AA 4.5:1 minimum.")
    if contrast.get("large_text_and_ui_minimum") != "3:1":
        problems.append("Large text and UI contrast must declare the 3:1 minimum.")
    body = parts[2]
    required_sections = (
        "Overview",
        "Colors",
        "Typography",
        "Layout",
        "Elevation & Depth",
        "Shapes",
        "Components",
        "Do's and Don'ts",
    )
    for section in required_sections:
        if f"## {section}" not in body:
            problems.append(f"DESIGN.md is missing the {section} section.")
    if "extendTailwindMerge" not in body or "@theme" not in body:
        problems.append("DESIGN.md must define Tailwind v4 @theme and extendTailwindMerge safety.")
    return problems


class FrontendRedesignOrchestrator:
    """Read-parallel/write-serial redesign pipeline with an explicit owner gate."""

    def __init__(
        self,
        *,
        worktree_manager: WorktreeOperations,
        parallel_readers: Mapping[str, Reader],
        verifier: Verifier,
        slice_redesigner: SliceRedesigner,
        contract_verifier: ContractVerifier,
        owner_authorizer: Callable[[str], bool] | None = None,
        fixer: Fixer | None = None,
        sandbox_factory: SandboxFactory | None = None,
        skill_router: SkillRouter | None = None,
        design_document: str | Path | None = None,
        max_verification_iterations: int = MAX_VERIFICATION_ITERATIONS,
    ) -> None:
        required_readers = {"code_graph", "baseline_audit", "memory_context"}
        if set(parallel_readers) != required_readers:
            raise ValueError(f"parallel_readers must provide exactly {sorted(required_readers)}.")
        if max_verification_iterations < 1:
            raise ValueError("At least one verification iteration is required.")
        self.worktree_manager = worktree_manager
        self.parallel_readers = dict(parallel_readers)
        self.verifier = verifier
        self.slice_redesigner = slice_redesigner
        self.contract_verifier = contract_verifier
        self.owner_authorizer = owner_authorizer
        self.fixer = fixer
        self.sandbox_factory = sandbox_factory or self._default_sandbox_factory
        self.skill_router = skill_router or self._build_skill_router()
        repo_root = Path(__file__).resolve().parents[4]
        self.design_document = Path(design_document) if design_document else repo_root / "DESIGN.md"
        self.max_verification_iterations = min(
            max_verification_iterations,
            MAX_VERIFICATION_ITERATIONS,
        )
        self._runs: dict[str, RedesignRun] = {}
        self._handles: dict[str, WorktreeHandle] = {}
        self._lock = threading.RLock()

    @staticmethod
    def _default_sandbox_factory(handle: WorktreeHandle) -> ExecutionSandbox:
        guard = FlowshCommandGuard(handle.worktree_path)
        return ExecutionSandbox(
            handle.worktree_path,
            require_os_sandbox=True,
            flowsh_guard=guard,
        )

    @staticmethod
    def _build_skill_router() -> SkillRouter:
        catalog = Path(__file__).resolve().parents[1] / "skills" / "redesign_catalog"
        registry = SkillRegistry(catalog_dirs=[catalog])
        return SkillRouter(registry, max_active=3)

    def _save(self, run: RedesignRun) -> RedesignRun:
        with self._lock:
            self._runs[run.run_id] = run
        return run.model_copy(deep=True)

    @staticmethod
    def _step(run: RedesignRun, stage: RedesignStage, detail: str = "") -> None:
        run.stage = stage
        run.events.append(
            StepStartedEvent(
                run_id=run.run_id,
                payload=StepStartedPayload(stage=stage, detail=detail),
            )
        )

    @staticmethod
    def _state_delta(run: RedesignRun, path: str, value: Any) -> None:
        run.events.append(
            StateDeltaEvent(
                run_id=run.run_id,
                payload=StateDeltaPayload(state_path=path, value=value),
            )
        )

    def _blocked(self, run: RedesignRun, reason: str) -> RedesignRun:
        run.status = RedesignRunStatus.BLOCKED
        run.failure_reason = reason
        self._state_delta(run, "status", run.status.value)
        return self._save(run)

    def _parallel_discovery(
        self,
        handle: WorktreeHandle,
        task_id: str,
    ) -> dict[str, Any]:
        context = ReadOnlyDiscoveryContext(
            task_id=task_id,
            worktree_id=handle.worktree_id,
            workspace_root=handle.worktree_path.resolve(),
        )
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="redesign-read") as pool:
            futures = {
                name: pool.submit(reader, context)
                for name, reader in self.parallel_readers.items()
            }
            return {name: futures[name].result() for name in sorted(futures)}

    def _compile_phase_skills(self) -> dict[str, list[str]]:
        phases = ("discovery", "logic_isolation", "implementation", "audit")
        registry = self.skill_router.registry
        available = registry.list_skills(tier="agent", domain="frontend")
        found = {skill.name for skill in available}
        missing = set(REQUIRED_SKILLS.values()) - found
        if missing:
            raise ValueError(f"Required redesign skills are missing: {sorted(missing)}.")
        compiled: dict[str, list[str]] = {}
        for phase in phases:
            selected = self.skill_router.route(
                available,
                phase=phase,
                tier="agent",
                domain="frontend",
                max_active=3,
            )
            if len(selected) > 3:
                raise PermissionError("SkillRouter exceeded the three-skill active cap.")
            groups = [skill.conflict_group for skill in selected if skill.conflict_group]
            if len(groups) != len(set(groups)):
                raise PermissionError(f"SkillRouter conflict-group collision in phase {phase}.")
            expected = REQUIRED_SKILLS[phase]
            if expected not in {skill.name for skill in selected}:
                raise PermissionError(f"Required skill {expected} did not route for {phase}.")
            meta: CompiledMetaSkill = self.skill_router.compile(
                " ".join(skill.triggers[0] for skill in selected),
                phase=phase,
                tier="agent",
                domain="frontend",
                max_active=3,
                name=f"frontend_redesign_{phase}",
            )
            if not meta.skill_names or len(meta.skill_names) > 3:
                raise PermissionError(f"SkillRouter compiled no skills or exceeded its cap for {phase}.")
            if expected not in meta.skill_names:
                raise PermissionError(f"Compiled skill set omitted required phase skill {expected}.")
            if len(meta.conflict_groups) != len(set(meta.conflict_groups)):
                raise PermissionError(f"Compiled skills collide in conflict groups for {phase}.")
            compiled[phase] = meta.skill_names
        return compiled

    @staticmethod
    def _critique_signature(result: VerificationResult) -> str:
        payload = {
            "tsc": result.tsc_passed,
            "axe": [
                (item.rule_id, item.impact, tuple(item.target))
                for item in result.axe_violations
            ],
            "vlm": [(item.severity, item.finding, item.target) for item in result.vlm_findings],
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()

    def run(self, task: RedesignTaskSpec) -> RedesignRun:
        run = RedesignRun(run_id=uuid4().hex, task=task)
        self._save(run)
        handle: WorktreeHandle | None = None
        try:
            self._step(run, RedesignStage.ISOLATE, "Create isolated worktree and sandbox profile.")
            run.events.append(
                ToolCallStartEvent(
                    run_id=run.run_id,
                    payload=ToolCallStartPayload(
                        tool_name="worktree.create",
                        arguments={"base_ref": task.base_ref},
                    ),
                )
            )
            handle = self.worktree_manager.create_worktree(base_ref=task.base_ref)
            self._handles[run.run_id] = handle
            run.worktree_id = handle.worktree_id
            run.worktree_path = str(handle.worktree_path)
            sandbox = self.sandbox_factory(handle)
            if sandbox is None:
                raise PermissionError("No sandbox profile was created.")
            if getattr(sandbox, "require_os_sandbox", False):
                sandbox.build_command(["python", "--version"])
            self._state_delta(run, "worktree_id", handle.worktree_id)

            self._step(run, RedesignStage.DISCOVERY, "Run graph, baseline, and memory readers concurrently.")
            for name in ("code_graph", "baseline_audit", "memory_context"):
                run.events.append(
                    ToolCallStartEvent(
                        run_id=run.run_id,
                        payload=ToolCallStartPayload(
                            tool_name=f"discovery.{name}",
                            arguments={"read_only": True},
                        ),
                    )
                )
            run.discovery = self._parallel_discovery(handle, task.task_id)

            self._step(run, RedesignStage.OPENSPEC_DESIGN, "Validate OpenSpec delta and DESIGN.md tokens.")
            if not task.proposal.strip() or not task.design.strip() or any(not item.strip() for item in task.tasks):
                raise ValueError("OpenSpec proposal, design, and every task must be non-empty.")
            design_text = self.design_document.read_text(encoding="utf-8")
            lint_problems = lint_design_document(design_text)
            if lint_problems:
                raise ValueError("DESIGN.md lint failed: " + "; ".join(lint_problems))

            self._step(run, RedesignStage.SKILL_COMPILATION, "Compile phase-scoped skills under max_active=3.")
            run.compiled_skills = self._compile_phase_skills()

            self._step(run, RedesignStage.CONTRACT_LOCK, "Lock public props contracts before presentation edits.")
            contracts = {
                "props": dict(task.props_contracts),
                "logic": dict(task.logic_contracts),
            }
            if any(
                not contracts[kind]
                or any(not key.strip() or not value.strip() for key, value in contracts[kind].items())
                for kind in ("props", "logic")
            ):
                raise ValueError("Named props and custom-hook logic contracts must both be locked.")
            if self.contract_verifier(handle, task) is not True:
                raise PermissionError("Hook/props unit or contract tests failed before JSX changes.")
            locked_contracts = {
                f"{kind}:{name}": value
                for kind, entries in contracts.items()
                for name, value in entries.items()
            }
            run.locked_props_sha256 = hashlib.sha256(
                json.dumps(locked_contracts, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            self._state_delta(run, "locked_props_sha256", run.locked_props_sha256)

            self._step(run, RedesignStage.SLICE_REDESIGN, "Apply domain-slice edits serially with one writer.")
            diffs: list[str] = []
            for slice_task in task.tasks:
                run.single_writer_trace.append(slice_task)
                self._state_delta(run, "single_writer_trace", list(run.single_writer_trace))
                edit = self.slice_redesigner(slice_task, handle, locked_contracts)
                if not isinstance(edit, SliceEditResult):
                    raise TypeError("Slice redesign must return a SliceEditResult.")
                diffs.append(edit.diff)
                run.diff_sha256 = hashlib.sha256("\n".join(diffs).encode("utf-8")).hexdigest()
                if (
                    dict(edit.props_contracts_after) != task.props_contracts
                    or dict(edit.logic_contracts_after) != task.logic_contracts
                ):
                    return self._blocked(
                        run,
                        f"Locked props contract or hook contract changed during task {slice_task!r}.",
                    )
            raw_diff = "\n".join(diffs)
            run.diff_sha256 = hashlib.sha256(raw_diff.encode("utf-8")).hexdigest()

            self._step(run, RedesignStage.VERIFICATION, "Run type, WCAG, performance, and VLM verification.")
            detector = DoomLoopDetector()
            verified: VerificationResult | None = None
            for iteration in range(1, self.max_verification_iterations + 1):
                if not detector.allow_attempt():
                    return self._blocked(run, "Visual critique circuit breaker remained open.")
                result = self.verifier(handle, iteration)
                if not isinstance(result, VerificationResult):
                    raise TypeError("Verifier must return a VerificationResult.")
                result = result.model_copy(update={"iteration": iteration})
                run.verification_results.append(result)
                if result.passed:
                    detector.observe_success()
                    verified = result
                    break
                signature = self._critique_signature(result)
                detector.observe_failure(signature)
                if self.fixer is None or self.fixer(handle, result) is not True:
                    return self._blocked(
                        run,
                        f"Verification iteration {iteration} failed and no successful fix was applied.",
                    )
            if verified is None:
                return self._blocked(
                    run,
                    f"Verification did not pass within {self.max_verification_iterations} iterations.",
                )

            self._step(run, RedesignStage.HITL_GATE, "Pause for explicit Level-2 owner review.")
            before = task.before_screenshot or ScreenshotMetadata()
            after = verified.after_screenshot or ScreenshotMetadata()
            packet = HITLReviewPacket(
                task_id=task.task_id,
                status="PENDING_OWNER_APPROVAL",
                before_screenshot=before,
                after_screenshot=after,
                raw_code_diff_sha256=run.diff_sha256,
                wcag_delta=WCAGDelta(
                    baseline_violations=task.baseline_wcag_violations,
                    after_violations=len(verified.axe_violations),
                    delta=len(verified.axe_violations) - task.baseline_wcag_violations,
                ),
                vlm_critique_findings=verified.vlm_findings,
                atomic_rollback_handle=handle.worktree_id,
            )
            run.review_packet = packet
            run.status = RedesignRunStatus.PENDING_OWNER_APPROVAL
            run.events.append(
                HITLReviewReadyEvent(
                    run_id=run.run_id,
                    payload=HITLReadyPayload(
                        packet_id=packet.packet_id,
                        status="PENDING_OWNER_APPROVAL",
                    ),
                )
            )
            self._state_delta(run, "status", run.status.value)
            return self._save(run)
        except Exception as exc:
            logger.exception("Frontend redesign run %s failed closed.", run.run_id)
            return self._blocked(
                run,
                f"{type(exc).__name__}: {str(exc)[:500]}",
            )

    def approve(self, run_id: str, *, owner_id: str) -> RedesignRun:
        run = self.get_run(run_id)
        if run.status is not RedesignRunStatus.PENDING_OWNER_APPROVAL or not run.review_packet:
            raise PermissionError("Only a pending HITL review can be approved.")
        self._authorize_owner(owner_id)
        run.status = RedesignRunStatus.APPROVED
        run.review_packet = run.review_packet.model_copy(update={"status": "APPROVED"})
        self._state_delta(run, "status", run.status.value)
        return self._save(run)

    def reject_and_rollback(self, run_id: str, *, owner_id: str) -> RedesignRun:
        run = self.get_run(run_id)
        if run.status is not RedesignRunStatus.PENDING_OWNER_APPROVAL or not run.review_packet:
            raise PermissionError("Only a pending HITL review can be rejected.")
        self._authorize_owner(owner_id)
        handle = self._handles.get(run_id)
        if handle is None:
            raise RuntimeError("The isolated worktree rollback handle is unavailable.")
        self.worktree_manager.rollback_worktree(handle)
        self._handles.pop(run_id, None)
        run.status = RedesignRunStatus.ROLLED_BACK
        run.review_packet = run.review_packet.model_copy(update={"status": "ROLLED_BACK"})
        self._state_delta(run, "status", run.status.value)
        return self._save(run)

    def abort_and_rollback(self, run_id: str, *, owner_id: str) -> RedesignRun:
        run = self.get_run(run_id)
        self._authorize_owner(owner_id)
        if run.status in {
            RedesignRunStatus.ABORTED,
            RedesignRunStatus.ROLLED_BACK,
        }:
            raise PermissionError("This redesign run is already terminal.")
        handle = self._handles.get(run_id)
        if handle is not None:
            self.worktree_manager.rollback_worktree(handle)
            self._handles.pop(run_id, None)
        run.status = RedesignRunStatus.ABORTED
        if run.review_packet is not None:
            run.review_packet = run.review_packet.model_copy(update={"status": "REJECTED"})
        self._state_delta(run, "status", run.status.value)
        return self._save(run)

    def _authorize_owner(self, owner_id: str) -> None:
        if (
            not isinstance(owner_id, str)
            or not owner_id.strip()
            or self.owner_authorizer is None
            or self.owner_authorizer(owner_id) is not True
        ):
            raise PermissionError("Authenticated owner approval is required.")

    def get_run(self, run_id: str) -> RedesignRun:
        with self._lock:
            run = self._runs.get(run_id)
        if run is None:
            raise KeyError(f"Redesign run {run_id!r} does not exist.")
        return run.model_copy(deep=True)

    def stream_events(self, run_id: str) -> Iterator[Any]:
        """Replay the typed AG-UI-compatible events emitted for a completed stage/run."""
        yield from self.get_run(run_id).events


__all__ = [
    "CircuitState",
    "DoomLoopDetector",
    "FrontendRedesignOrchestrator",
    "ReadOnlyDiscoveryContext",
    "SliceEditResult",
    "lint_design_document",
]
