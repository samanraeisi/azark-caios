"""Offline tests for v1.5 learning pipeline + meta-skill compiler.

Covers:
* Single canonical schema definitions (AST-verified, zero duplicates).
* ci_feedback -> CompoundEngine verified failure/fix -> quarantined SKILL.md
  draft in PENDING_OWNER_APPROVAL; activation only via explicit owner approval.
* Phase-scoped SkillRouter: hard max-3 budget + conflict_group exclusivity.
* compile_meta_skill: deterministic KV-cache-stable merge, single-skill worked
  example stripping, one shared example, SHA-256 cache key.
* Backward-compatible optional SKILL.md frontmatter (phase/conflict_group).
"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path
from typing import List

import pytest

from core.learning.ci_feedback import (
    PersistentLearningRepository,
    record_ci_fix_outcome,
    record_ci_outcome,
)
from core.learning.compound import CompoundEngine
from core.learning.schemas import (
    ConfidenceLevel,
    LearningArtifact,
    LearningConfidence,
    LearningState,
    LearningType,
    SkillDraft,
    SkillDraftStatus,
    StructuredReflection,
)
from core.skills.loader import (
    SkillDefinition,
    SkillRegistry,
    parse_skill_markdown,
    parse_skill_markdown_raw,
)
from core.skills.skill_compiler import (
    MAX_ACTIVE_SKILLS,
    SkillDraftQuarantine,
    SkillRouter,
    clamp_max_active,
    compile_meta_skill,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]
SCHEMAS_PATH = BACKEND_ROOT / "core" / "learning" / "schemas.py"


# -- 1. Canonical schemas ------------------------------------------------------


def test_schemas_have_single_canonical_definitions_and_backcompat_aliases() -> None:
    tree = ast.parse(SCHEMAS_PATH.read_text(encoding="utf-8"))
    class_names = [node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    assert len(class_names) == len(set(class_names)), f"duplicate class definitions: {class_names}"
    expected = {
        "LearningType",
        "LearningConfidence",
        "LearningState",
        "SkillDraftStatus",
        "StructuredReflection",
        "LearningArtifact",
        "SkillDraft",
    }
    assert expected.issubset(set(class_names))
    for name in expected:
        assert class_names.count(name) == 1, f"{name} defined {class_names.count(name)} times"

    # Enum values are canonical + alias remains identical, not a copy.
    assert ConfidenceLevel is LearningConfidence
    assert LearningState.PENDING_VALIDATION.value == "PENDING_VALIDATION"
    assert LearningState.ACTIVE.value == "ACTIVE"
    assert SkillDraftStatus.PENDING_OWNER_APPROVAL.value == "PENDING_OWNER_APPROVAL"

    # Backward-compatible alias construction still works.
    artifact = LearningArtifact.model_validate(
        {
            "id": "LRN-COMPAT",
            "type": LearningType.RULE.value,
            "source_execution_trace_id": "trace-1",
            "observation": "obs",
            "inference": "inf",
            "recommended_action": "act",
            "context": {"branch": "main"},
            "evidence": {"exit_code": 0},
            "confidence": LearningConfidence.OBSERVED.value,
            "state": LearningState.PENDING_VALIDATION.value,
            "parent_id": "LRN-PARENT",
        }
    )
    assert artifact.source_execution_trace_id == "trace-1"
    assert artifact.state is LearningState.PENDING_VALIDATION
    assert artifact.parent_id == "LRN-PARENT"

    reflection = StructuredReflection(
        what_happened="ci failed",
        what_was_expected="ci passed",
        the_difference="assertion",
        why_it_happened="regression",
        what_worked=["repro"],
        what_failed=["missing guard"],
        recommended_change="add guard",
    )
    assert reflection.recommended_change == "add guard"

    draft = SkillDraft(name="safe_draft", markdown="---\nname: safe_draft\n---\nbody\n")
    assert draft.status is SkillDraftStatus.PENDING_OWNER_APPROVAL
    assert draft.is_pending_owner_approval is True
    assert draft.is_active is False


# -- 2. ci_feedback -> CompoundEngine quarantined draft -----------------------


@pytest.mark.asyncio
async def test_ci_feedback_to_compound_draft_is_quarantined_until_owner_approval(
    tmp_path: Path,
) -> None:
    store_path = tmp_path / "learning-artifacts.json"
    quarantine_dir = tmp_path / "quarantine"
    catalog_root = tmp_path / "catalog"
    failed_log = tmp_path / "failed-pytest.log"
    failed_log.write_text(
        "FAILED tests/test_parser.py::test_none_guard - AttributeError: NoneType\n",
        encoding="utf-8",
    )
    repo = PersistentLearningRepository(store_path=store_path)

    failure = record_ci_outcome(
        exit_code=1,
        pytest_log_path=str(failed_log),
        branch="azark/fix-none-guard",
        duration_sec="1.5",
        suites_count=2,
        passed_count=3,
        store_path=store_path,
    )
    assert failure.type is LearningType.ANTI_PATTERN
    assert failure.validation_status is LearningState.PENDING_VALIDATION

    # Verified fix requires a green run; non-zero exit is rejected fail-closed.
    with pytest.raises(ValueError):
        record_ci_fix_outcome(
            failure_artifact_id=failure.id,
            exit_code=1,
            pytest_log_path=str(failed_log),
            branch="azark/fix-none-guard",
            duration_sec="1.5",
            suites_count=2,
            passed_count=3,
            fix_summary="Guard None before attribute access.",
            store_path=store_path,
        )

    fix = record_ci_fix_outcome(
        failure_artifact_id=failure.id,
        exit_code=0,
        pytest_log_path=str(tmp_path / "green-pytest.log"),
        branch="azark/fix-none-guard",
        duration_sec="2.0",
        suites_count=2,
        passed_count=6,
        fix_summary="Guard None before attribute access in parser.load().",
        store_path=store_path,
        commit_sha="deadbeef",
    )
    assert fix.type is LearningType.SUCCESS_PATTERN
    assert fix.validation_status is LearningState.PENDING_VALIDATION
    assert fix.evidence["fixed_failure_id"] == failure.id
    assert fix.evidence["exit_code"] == 0

    engine = CompoundEngine(repo)
    # Not ACTIVE yet -> fail-closed: no drafts from unapproved artifacts.
    assert await engine.generate_skill_draft_proposals(quarantine_dir, phase="testing") == []

    repo.approve_artifact(
        failure.id, expected_version=1, reviewer="founder", reason="CI regression evidence verified."
    )
    repo.approve_artifact(
        fix.id, expected_version=1, reviewer="founder", reason="Green run verifies the fix."
    )

    proposals = await engine.generate_skill_draft_proposals(
        quarantine_dir, phase="testing", max_drafts=10
    )
    assert len(proposals) == 1
    draft = proposals[0]
    assert draft.status is SkillDraftStatus.PENDING_OWNER_APPROVAL
    assert draft.is_pending_owner_approval is True
    assert draft.is_active is False
    assert draft.name.startswith("ci_fix_")
    assert draft.phase == "testing"
    assert draft.conflict_group
    assert draft.source_artifact_ids == [failure.id, fix.id]
    assert draft.content_sha256 == hashlib.sha256(draft.markdown.encode("utf-8")).hexdigest()

    markdown = draft.markdown
    assert "name: " + draft.name in markdown
    assert "phase: testing" in markdown
    assert f"conflict_group: {draft.conflict_group}" in markdown
    assert "Verified Fix" in markdown
    assert "Guard None before attribute access" in markdown
    assert "tests/test_parser.py::test_none_guard" in markdown

    # Quarantined on disk, NOT in the active skill catalog.
    assert (quarantine_dir / f"{draft.id}.json").is_file()
    assert not (catalog_root / draft.name / "SKILL.md").exists()
    registry = SkillRegistry([catalog_root])
    assert registry.get(draft.name) is None
    assert registry.list_skills() == []

    # Repeat generation is idempotent and still pending (never auto-activates).
    again = await engine.generate_skill_draft_proposals(quarantine_dir, phase="testing")
    assert [d.id for d in again] == [draft.id]
    assert again[0].status is SkillDraftStatus.PENDING_OWNER_APPROVAL
    assert [d.status for d in SkillDraftQuarantine(quarantine_dir).list_drafts()] == [
        SkillDraftStatus.PENDING_OWNER_APPROVAL
    ]

    # Non-pending states cannot be smuggled into quarantine storage.
    quarantine = SkillDraftQuarantine(quarantine_dir)
    forced = draft.model_copy(update={"status": SkillDraftStatus.APPROVED})
    with pytest.raises(ValueError):
        quarantine.save_draft(forced)

    # Approval requires explicit reviewer + reason.
    with pytest.raises(ValueError):
        await engine.approve_skill_draft(
            quarantine_dir, draft.id, reviewer="", reason="", catalog_root=catalog_root
        )
    assert not (catalog_root / draft.name / "SKILL.md").exists()

    # Explicit owner approval is the ONLY activation path.
    approved = await engine.approve_skill_draft(
        quarantine_dir,
        draft.id,
        reviewer="founder",
        reason="Draft reviewed and approved for the testing phase.",
        catalog_root=catalog_root,
    )
    assert approved.status is SkillDraftStatus.APPROVED
    assert approved.approved_by == "founder"
    skill_file = catalog_root / draft.name / "SKILL.md"
    assert skill_file.is_file()
    active_registry = SkillRegistry([catalog_root])
    loaded = active_registry.get(draft.name)
    assert loaded is not None
    assert loaded.phase == "testing"
    assert loaded.conflict_group == draft.conflict_group

    # Double approval is refused.
    with pytest.raises(ValueError):
        await engine.approve_skill_draft(
            quarantine_dir,
            draft.id,
            reviewer="founder",
            reason="Duplicate approval.",
            catalog_root=catalog_root,
        )


# -- 3. Phase-scoped router + conflict groups ---------------------------------


def _skill(
    name: str,
    *,
    priority: int = 50,
    phase: str = "general",
    conflict_group: str = "",
    body: str = "",
    description: str = "",
) -> SkillDefinition:
    return SkillDefinition(
        name=name,
        description=description or f"{name} description",
        tiers=["agent", "deep"],
        domains=["general", "dev"],
        triggers=[name],
        priority=priority,
        phase=phase,
        conflict_group=conflict_group,
        body=body or f"Core guidance for {name}.",
    )


def test_router_enforces_hard_max_three_and_phase_scoping() -> None:
    assert MAX_ACTIVE_SKILLS == 3
    assert clamp_max_active(10) == 3
    assert clamp_max_active(0) == 1
    assert clamp_max_active(None) == 3

    skills: List[SkillDefinition] = [
        _skill(f"skill_{idx}", priority=90 - idx, phase="implementation", conflict_group=f"g{idx}")
        for idx in range(5)
    ]
    skills.append(_skill("planning_only", priority=100, phase="planning"))
    skills.append(_skill("general_high", priority=99, phase="general", conflict_group="general"))

    router = SkillRouter(registry=SkillRegistry([]), max_active=99)
    assert router.max_active == 3

    routed = router.route(skills, phase="implementation", max_active=10)
    assert len(routed) == 3
    names = [s.name for s in routed]
    assert "planning_only" not in names
    assert all(s.phase in {"implementation", "general"} for s in routed)
    # Phase-exact candidates rank ahead of general fallbacks; priority is deterministic.
    assert names[:3] == ["skill_0", "skill_1", "skill_2"]
    # Same input set in any order routes identically.
    reversed_route = router.route(list(reversed(skills)), phase="implementation", max_active=10)
    assert [s.name for s in reversed_route] == names


def test_router_conflict_group_exclusivity_is_deterministic() -> None:
    high = _skill(
        "debug_fast", priority=80, phase="implementation",
        conflict_group="debug_playbook", body="FAST_DEBUG_BODY",
    )
    low = _skill(
        "debug_slow", priority=20, phase="implementation",
        conflict_group="debug_playbook", body="SLOW_DEBUG_BODY",
    )
    other = _skill("verify_helper", priority=60, phase="implementation", conflict_group="verify")

    router = SkillRouter(registry=SkillRegistry([]), max_active=3)
    routed_a = router.route([low, other, high], phase="implementation")
    routed_b = router.route([high, low, other], phase="implementation")
    assert [s.name for s in routed_a] == [s.name for s in routed_b]
    assert [s.name for s in routed_a] == ["debug_fast", "verify_helper"]
    assert "debug_slow" not in [s.name for s in routed_a]

    compiled = compile_meta_skill([low, other, high], phase="implementation")
    assert compiled.skill_names == ["debug_fast", "verify_helper"]
    assert "debug_slow" in compiled.dropped_skills
    assert "SLOW_DEBUG_BODY" not in compiled.prompt
    assert "FAST_DEBUG_BODY" in compiled.prompt


# -- 4. Meta-skill compiler: deterministic merge, example stripping ----------


def test_compile_meta_skill_is_stable_strips_examples_and_enforces_budget() -> None:
    a = _skill(
        "alpha",
        priority=70,
        phase="implementation",
        conflict_group="plan",
        body=(
            "ALPHA_CORE_RULE: inspect state first.\n\n"
            "## Worked Example\n"
            "Example: old alpha-only recipe\n"
            "```python\n"
            "print('ALPHA_SINGLE_EXAMPLE')\n"
            "```\n"
        ),
    )
    b = _skill(
        "beta",
        priority=65,
        phase="implementation",
        conflict_group="edit",
        body=(
            "BETA_CORE_RULE: apply minimal diff.\n"
            "Example:\n"
            "```python\n"
            "print('BETA_SINGLE_EXAMPLE')\n"
            "```\n"
        ),
    )
    c = _skill(
        "gamma",
        priority=60,
        phase="implementation",
        conflict_group="verify",
        body="GAMMA_CORE_RULE: run targeted pytest.",
    )
    extra = [
        _skill(f"extra_{idx}", priority=10, phase="implementation", conflict_group=f"x{idx}")
        for idx in range(3)
    ]
    shared = "SHARED_EXAMPLE: run pytest tests/test_feature.py on a failing fixture."

    compiled_a = compile_meta_skill(
        [a, b, c, *extra], shared_example=shared, phase="implementation", max_active=9
    )
    compiled_b = compile_meta_skill(
        list(reversed([a, b, c, *extra])), shared_example=shared, phase="implementation", max_active=3
    )

    assert compiled_a.prompt == compiled_b.prompt
    assert compiled_a.cache_key == compiled_b.cache_key
    assert compiled_a.cache_key == hashlib.sha256(compiled_a.prompt.encode("utf-8")).hexdigest()
    assert compiled_a.max_active == 3
    assert len(compiled_a.skill_names) == 3
    assert compiled_a.skill_names == sorted(compiled_a.skill_names)
    assert len(compiled_a.dropped_skills) == 3

    prompt = compiled_a.prompt
    assert "ALPHA_CORE_RULE" in prompt
    assert "BETA_CORE_RULE" in prompt
    assert "GAMMA_CORE_RULE" in prompt
    # Single-skill conflicting worked examples are stripped; one unified example attached.
    assert "ALPHA_SINGLE_EXAMPLE" not in prompt
    assert "BETA_SINGLE_EXAMPLE" not in prompt
    assert "old alpha-only recipe" not in prompt
    assert prompt.count("UNIFIED EXAMPLE") == 1
    assert prompt.count(shared) == 1
    assert "## Worked Example" not in prompt


def test_skill_frontmatter_optional_phase_conflict_group_backward_compatible() -> None:
    with_metadata = (
        "---\n"
        "name: phased_skill\n"
        "description: Phase-aware skill.\n"
        "phase: Verification\n"
        "conflict_group: TestSuite\n"
        "priority: 77\n"
        "---\n"
        "Body text.\n"
    )
    parsed = parse_skill_markdown(with_metadata)
    assert parsed.phase == "verification"
    assert parsed.conflict_group == "testsuite"
    assert parsed.priority == 77
    raw = parse_skill_markdown_raw(with_metadata, default_name="fallback")
    assert raw["phase"] == "verification"
    assert raw["conflict_group"] == "testsuite"

    legacy = "---\nname: legacy_skill\ndescription: Legacy.\n---\nLegacy body.\n"
    parsed_legacy = parse_skill_markdown(legacy)
    assert parsed_legacy.phase == "general"
    assert parsed_legacy.conflict_group == ""

    # Existing catalog SKILL.md files without new fields still parse cleanly.
    registry = SkillRegistry()
    sample = registry.get("systematic_debugging")
    assert sample is not None
    assert sample.phase == "general"
    assert sample.conflict_group == ""
