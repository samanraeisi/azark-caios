from __future__ import annotations

import shutil
import subprocess
import threading
from pathlib import Path

import pytest
from core.redesign.models import (
    RedesignRunStatus,
    RedesignTaskSpec,
    ScreenshotMetadata,
    VerificationResult,
    VLMFinding,
    WcagViolation,
)
from core.redesign.pipeline import (
    CircuitState,
    DoomLoopDetector,
    FrontendRedesignOrchestrator,
    ReadOnlyDiscoveryContext,
    SliceEditResult,
    lint_design_document,
)
from core.redesign.worktree_manager import WorktreeHandle, WorktreeManager
from core.skills.loader import SkillRegistry
from core.skills.skill_compiler import SkillRouter

REPOSITORY_ROOT = Path(__file__).resolve().parents[4]
REDESIGN_SKILLS_DIR = (
    REPOSITORY_ROOT
    / "backend"
    / "azark_backend"
    / "core"
    / "skills"
    / "redesign_catalog"
)


class FakeWorktrees:
    def __init__(self, root: Path):
        self.root = root
        self.handles: dict[str, WorktreeHandle] = {}
        self.rollback_ids: list[str] = []
        self.merge_calls = 0

    def create_worktree(self, *, base_ref: str = "HEAD") -> WorktreeHandle:
        worktree_id = f"worktree-{len(self.handles) + 1}"
        path = self.root / worktree_id
        path.mkdir(parents=True)
        handle = WorktreeHandle(
            worktree_id=worktree_id,
            repo_root=self.root,
            worktree_path=path,
            base_ref=base_ref,
            preview_port=45000 + len(self.handles),
            env_path=path / ".env",
        )
        self.handles[worktree_id] = handle
        return handle

    def rollback_worktree(self, handle: WorktreeHandle) -> None:
        self.rollback_ids.append(handle.worktree_id)
        for item in handle.worktree_path.iterdir():
            if item.is_file():
                item.unlink()
            elif item.is_dir():
                shutil.rmtree(item)
        handle.worktree_path.rmdir()
        handle.state = "ROLLED_BACK"


class FakeSandbox:
    require_os_sandbox = False


def _successful_verification(
    _handle: WorktreeHandle,
    iteration: int,
) -> VerificationResult:
    return VerificationResult(
        tsc_passed=True,
        axe_core_ran=True,
        vlm_critique_ran=True,
        lcp_ms=820.0,
        cls=0.01,
        iteration=iteration,
        after_screenshot=ScreenshotMetadata(
            available=True,
            asset_id="after-shot",
            sha256="a" * 64,
            viewport_width=1440,
            viewport_height=900,
        ),
    )


def _task(**overrides: object) -> RedesignTaskSpec:
    values: dict[str, object] = {
        "domain_slice": "system-overview",
        "proposal": "Improve hierarchy and scanability in the System overview.",
        "design": "Use semantic OKLCH tokens and preserve responsive behavior.",
        "tasks": ["Redesign the status summary"],
        "props_contracts": {"SystemStatusCard": "status: Status; updatedAt?: string"},
        "logic_contracts": {"useSystemStatus": "status: Status; refetch(): Promise<void>"},
        "before_screenshot": ScreenshotMetadata(
            available=True,
            asset_id="before-shot",
            sha256="b" * 64,
            viewport_width=1440,
            viewport_height=900,
        ),
    }
    values.update(overrides)
    return RedesignTaskSpec(**values)


def _orchestrator(
    tmp_path: Path,
    *,
    verifier=_successful_verification,
    redesigner=None,
    fixer=None,
    max_iterations=3,
):
    reader_threads: set[str] = set()
    reader_lock = threading.Lock()
    reader_barrier = threading.Barrier(3)

    def reader(name: str):
        def run(_handle: WorktreeHandle):
            reader_barrier.wait(timeout=5)
            with reader_lock:
                reader_threads.add(threading.current_thread().name)
            return {"source": name, "read_only": True}

        return run

    manager = FakeWorktrees(tmp_path / "isolated")
    manager.root.mkdir()
    pipeline = FrontendRedesignOrchestrator(
        worktree_manager=manager,
        parallel_readers={
            "code_graph": reader("graph"),
            "baseline_audit": reader("baseline"),
            "memory_context": reader("memory"),
        },
        verifier=verifier,
        owner_authorizer=lambda owner_id: owner_id == "owner-1",
        contract_verifier=lambda _handle, _task: True,
        slice_redesigner=redesigner
        or (
            lambda _task, _handle, _contracts: SliceEditResult(
                diff="diff --git a/card.tsx b/card.tsx\n+new layout",
                props_contracts_after={
                    "SystemStatusCard": "status: Status; updatedAt?: string"
                },
                logic_contracts_after={
                    "useSystemStatus": "status: Status; refetch(): Promise<void>"
                },
            )
        ),
        fixer=fixer,
        sandbox_factory=lambda _handle: FakeSandbox(),
        design_document=REPOSITORY_ROOT / "DESIGN.md",
        max_verification_iterations=max_iterations,
    )
    return pipeline, manager, reader_threads


def test_design_governance_document_passes_token_and_section_lint():
    design_text = (REPOSITORY_ROOT / "DESIGN.md").read_text(encoding="utf-8")
    assert lint_design_document(design_text) == []


def test_skill_subcatalog_loads_four_phase_skills_with_router_guards():
    registry = SkillRegistry(catalog_dirs=[REDESIGN_SKILLS_DIR])
    skills = registry.list_skills(tier="agent", domain="frontend")
    router = SkillRouter(registry, max_active=3)

    assert len(skills) == 4
    assert all(skill.estimated_tokens <= skill.max_tokens for skill in skills)
    assert router.max_active == 3
    routed = router.route(skills, max_active=99)
    assert len(routed) == 3
    groups = [skill.conflict_group for skill in routed if skill.conflict_group]
    assert len(groups) == len(set(groups))
    implementation_skill = registry.get("frontend-slice-redesign")
    competitor = implementation_skill.model_copy(
        update={"name": "competing-styling-skill", "priority": 79}
    )
    scoped_competition = router.route(
        [implementation_skill, competitor],
        phase="implementation",
        max_active=3,
    )
    assert len(scoped_competition) == 1
    for phase, name in (
        ("discovery", "frontend-slice-discovery"),
        ("logic_isolation", "frontend-logic-separation"),
        ("implementation", "frontend-slice-redesign"),
        ("audit", "frontend-visual-wcag-audit"),
    ):
        scoped = router.route(skills, phase=phase, max_active=3)
        assert [skill.name for skill in scoped] == [name]
    assert registry.get("frontend-slice-redesign").conflict_group == "ui-styling-primary"


def test_eight_stage_pipeline_pauses_for_hitl_and_never_merges_main(tmp_path):
    pipeline, manager, reader_threads = _orchestrator(tmp_path)

    result = pipeline.run(_task())

    assert result.status is RedesignRunStatus.PENDING_OWNER_APPROVAL
    assert result.stage.value == "hitl_gate"
    assert len(result.single_writer_trace) == 1
    assert result.discovery.keys() == {"code_graph", "baseline_audit", "memory_context"}
    assert len(reader_threads) == 3
    assert set(result.compiled_skills) == {
        "discovery",
        "logic_isolation",
        "implementation",
        "audit",
    }
    assert result.review_packet is not None
    assert result.review_packet.status == "PENDING_OWNER_APPROVAL"
    assert len(result.review_packet.raw_code_diff_sha256) == 64
    assert result.review_packet.atomic_rollback_handle == result.worktree_id
    event_types = [event.type for event in result.events]
    assert event_types.count("STEP_STARTED") == 8
    assert "TOOL_CALL_START" in event_types
    assert "STATE_DELTA" in event_types
    assert "HITL_REVIEW_READY" in event_types
    assert manager.merge_calls == 0
    assert manager.rollback_ids == []
    assert len(list(pipeline.stream_events(result.run_id))) == len(result.events)

    with pytest.raises(PermissionError, match="Authenticated owner"):
        pipeline.approve(result.run_id, owner_id="not-owner")
    assert pipeline.get_run(result.run_id).status is RedesignRunStatus.PENDING_OWNER_APPROVAL

    approved = pipeline.approve(result.run_id, owner_id="owner-1")
    assert approved.status is RedesignRunStatus.APPROVED
    assert manager.merge_calls == 0


def test_repeated_visual_critique_uses_three_state_breaker_and_iteration_cap(tmp_path):
    calls = 0

    def repeated_failure(_handle, iteration):
        nonlocal calls
        calls += 1
        return VerificationResult(
            tsc_passed=True,
            axe_core_ran=True,
            vlm_critique_ran=True,
            iteration=iteration,
            vlm_findings=[VLMFinding(severity="P1", finding="The same layout issue persists.")],
        )

    pipeline, _manager, _threads = _orchestrator(
        tmp_path,
        verifier=repeated_failure,
        fixer=lambda _handle, _result: True,
        max_iterations=99,
    )
    result = pipeline.run(_task())

    assert result.status is RedesignRunStatus.BLOCKED
    assert calls <= 3
    assert len(result.verification_results) <= 3
    assert "Verification" in result.failure_reason or "circuit breaker" in result.failure_reason

    breaker = DoomLoopDetector()
    breaker.observe_failure("same")
    breaker.observe_failure("same")
    assert breaker.state is CircuitState.OPEN
    assert breaker.allow_attempt()
    assert breaker.state is CircuitState.HALF_OPEN
    breaker.observe_failure("same")
    assert breaker.state is CircuitState.OPEN


def test_wcag_violation_blocks_handoff_when_not_fixed(tmp_path):
    pipeline, _manager, _threads = _orchestrator(
        tmp_path,
        verifier=lambda _handle, iteration: VerificationResult(
            tsc_passed=True,
            axe_core_ran=True,
            vlm_critique_ran=True,
            iteration=iteration,
            axe_violations=[
                WcagViolation(
                    rule_id="color-contrast",
                    impact="serious",
                    description="Text contrast is below the AA threshold.",
                )
            ],
        ),
        fixer=lambda _handle, _result: False,
    )

    result = pipeline.run(_task())

    assert result.status is RedesignRunStatus.BLOCKED
    assert result.review_packet is None
    assert "no successful fix" in result.failure_reason


def test_locked_props_regression_blocks_before_verification(tmp_path):
    verifier_calls = 0

    def verifier(_handle, _iteration):
        nonlocal verifier_calls
        verifier_calls += 1
        return _successful_verification(_handle, 1)

    pipeline, _manager, _threads = _orchestrator(
        tmp_path,
        verifier=verifier,
        redesigner=lambda _task, _handle, _contracts: SliceEditResult(
            diff="break props",
            props_contracts_after={"SystemStatusCard": "changed"},
            logic_contracts_after={
                "useSystemStatus": "status: Status; refetch(): Promise<void>"
            },
        ),
    )
    result = pipeline.run(_task())

    assert result.status is RedesignRunStatus.BLOCKED
    assert "Locked props contract or hook contract changed" in result.failure_reason
    assert verifier_calls == 0


def test_max_three_verification_iterations_blocks_unresolved_work(tmp_path):
    calls = 0

    def distinct_failure(_handle, iteration):
        nonlocal calls
        calls += 1
        return VerificationResult(
            tsc_passed=False,
            axe_core_ran=True,
            vlm_critique_ran=True,
            iteration=iteration,
            vlm_findings=[
                VLMFinding(severity="P1", finding=f"Distinct issue {iteration}.")
            ],
        )

    pipeline, _manager, _threads = _orchestrator(
        tmp_path,
        verifier=distinct_failure,
        fixer=lambda _handle, _result: True,
        max_iterations=50,
    )
    result = pipeline.run(_task())

    assert calls == 3
    assert len(result.verification_results) == 3
    assert result.status is RedesignRunStatus.BLOCKED
    assert "within 3 iterations" in result.failure_reason


def test_owner_rejection_atomically_rolls_back_isolated_worktree(tmp_path):
    pipeline, manager, _threads = _orchestrator(tmp_path)
    result = pipeline.run(_task())
    handle = manager.handles[result.worktree_id]
    changed_file = handle.worktree_path / "preview-change.tsx"
    changed_file.write_text("unapproved change", encoding="utf-8")

    rejected = pipeline.reject_and_rollback(result.run_id, owner_id="owner-1")

    assert rejected.status is RedesignRunStatus.ROLLED_BACK
    assert rejected.review_packet.status == "ROLLED_BACK"
    assert manager.rollback_ids == [handle.worktree_id]
    assert not handle.worktree_path.exists()
    assert manager.merge_calls == 0


def test_worktree_manager_isolates_env_and_validates_rollback_ownership(tmp_path):
    repo = tmp_path / "main"
    repo.mkdir()
    (repo / ".git").mkdir()
    worktree_root = tmp_path / "redesign-worktrees"
    commands: list[list[str]] = []

    def fake_git(command, **_kwargs):
        commands.append(list(command))
        if "add" in command:
            path = Path(command[command.index("--detach") + 1])
            path.mkdir(parents=True)
        elif "remove" in command:
            path = Path(command[-1])
            for item in path.iterdir():
                item.unlink()
            path.rmdir()
        return subprocess.CompletedProcess(command, 0, "", "")

    manager = WorktreeManager(repo, worktree_root, run_command=fake_git)
    handle = manager.create_worktree(base_ref="HEAD")
    assert handle.worktree_path.is_relative_to(worktree_root)
    assert "PORT=" in handle.env_path.read_text(encoding="utf-8")
    manager.write_isolated_env(handle, {"NEXT_PUBLIC_DEMO_MODE": "true"})
    assert handle.env_path.read_text(encoding="utf-8") == "NEXT_PUBLIC_DEMO_MODE=true\n"
    with pytest.raises(PermissionError, match="not permitted"):
        manager.write_isolated_env(handle, {"AZARK_API_KEY": "secret-value"})

    manager.rollback_worktree(handle)

    assert handle.state == "ROLLED_BACK"
    assert not handle.worktree_path.exists()
    assert commands[-1][3:6] == ["worktree", "remove", "--force"]
    assert list(repo.iterdir()) == [repo / ".git"]


def test_read_only_discovery_context_confines_reads_and_hides_env(tmp_path):
    root = tmp_path / "worktree"
    root.mkdir()
    (root / "src").mkdir()
    (root / "src" / "card.tsx").write_text("export const Card = () => null;", encoding="utf-8")
    (root / ".env").write_text("NEXT_PUBLIC_DEMO=true", encoding="utf-8")
    context = ReadOnlyDiscoveryContext(
        task_id="task-1",
        worktree_id="tree-1",
        workspace_root=root,
    )

    assert context.read_text("src/card.tsx").startswith("export const")
    assert context.list_files() == ["src/card.tsx"]
    with pytest.raises(PermissionError, match="environment files"):
        context.read_text(".env")
    with pytest.raises(PermissionError, match="escaped"):
        context.read_text("../outside.txt")


def test_skill_integrity_catalog_is_not_modified_by_redesign_subcatalog():
    default_registry = SkillRegistry()
    redesign_registry = SkillRegistry(catalog_dirs=[REDESIGN_SKILLS_DIR])
    catalog_reference = (
        REDESIGN_SKILLS_DIR
        / "frontend-slice-redesign"
        / "references"
        / "ui-component-catalog.md"
    ).read_text(encoding="utf-8")

    assert len(default_registry.list_skills()) == 32
    assert len(redesign_registry.list_skills()) == 4
    assert catalog_reference.count("| [") == 14
