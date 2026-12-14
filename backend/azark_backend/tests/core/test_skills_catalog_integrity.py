"""Catalog integrity, policy-compliance, and bilingual routing tests.

Validates all 32 AZARK skills (27 pre-existing + 5 Wave 3) through the public
loader/selector APIs in ``core.skills.loader`` (``SkillRegistry``,
``parse_skill_markdown``, ``SkillDefinition``). Offline/CPU-only: parsing and
selecting skills never invokes a model, GPU, or network.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest

from core.skills.loader import SkillRegistry, parse_skill_markdown


TEST_FILE = Path(__file__).resolve()
BACKEND_ROOT = TEST_FILE.parents[2]
CATALOG_DIR = BACKEND_ROOT / "core" / "skills" / "catalog"

EXPECTED_SKILLS = {
    "bilingual_intent_routing",
    "code_intelligence_ops",
    "database_migration_safety",
    "deep_escalation_gate",
    "diagram_design_svg",
    "distillation_pipeline_ops",
    "docker_and_service_ops",
    "episodic_shift_postmortem",
    "flow_automation_ops",
    "frontend_azark_ui_standards",
    "graph_first_architecture",
    "guarded_system_browser_ops",
    "humanizer_editorial",
    "local_fusion_routing",
    "mcp_builder",
    "nightly_autonomous_ops",
    "offline_knowledge_fallback",
    "persian_pipeline_qa",
    "playbook_self_repair",
    "rust_anything",
    "security_policygate_discipline",
    "security_redteam_audit",
    "strict_tool_json",
    "superpowers_brainstorming",
    "superpowers_code_review",
    "superpowers_subagent_execution",
    "surgical_patch_discipline",
    "systematic_debugging",
    "test_driven_development",
    "tri_hybrid_memory_ops",
    "verification_before_completion",
    "writing_plans",
}
WAVE3_SKILLS = {
    "flow_automation_ops",
    "code_intelligence_ops",
    "guarded_system_browser_ops",
    "security_redteam_audit",
    "database_migration_safety",
}
VALID_TIERS = {"tiny", "fast", "deep", "agent", "all"}

_WILDCARD_ALLOW_RE = re.compile(r"--allow\s+[\"']\*[\"']")
_WILDCARD_ALLOWED_TOOLS_RE = re.compile(
    r"allowed_tools\s*:\s*\[\s*[\"']\*[\"']\s*\]"
)


def _skill_files() -> list[Path]:
    return sorted(CATALOG_DIR.glob("*/SKILL.md"))


def _frontmatter_params():
    return [path.parent.name for path in _skill_files()]


@pytest.fixture(scope="module")
def registry() -> SkillRegistry:
    return SkillRegistry()


# ---------------------------------------------------------------------------
# Catalog completeness
# ---------------------------------------------------------------------------


def test_catalog_contains_exactly_the_expected_skills() -> None:
    files = _skill_files()
    assert len(files) == 32, f"expected 32 SKILL.md files, found {len(files)}"
    assert {path.parent.name for path in files} == EXPECTED_SKILLS


def test_wave3_skills_are_present() -> None:
    assert WAVE3_SKILLS.issubset(EXPECTED_SKILLS)
    for skill_name in WAVE3_SKILLS:
        assert (CATALOG_DIR / skill_name / "SKILL.md").is_file(), skill_name


def test_all_skills_parse_with_zero_errors_and_unique_names() -> None:
    parsed_names: list[str] = []
    for path in _skill_files():
        skill = parse_skill_markdown(path.read_text(encoding="utf-8"), path=path)
        # Directory name is the canonical skill identity (loader default name).
        assert skill.name == path.parent.name, path
        assert skill.body.strip(), f"empty body: {path}"
        parsed_names.append(skill.name)

    duplicates = [name for name, count in Counter(parsed_names).items() if count > 1]
    assert duplicates == [], f"duplicate skill names: {duplicates}"
    assert set(parsed_names) == EXPECTED_SKILLS


def test_registry_loads_every_skill_file(registry: SkillRegistry) -> None:
    loaded = registry.list_skills()
    assert len(loaded) == len(_skill_files()) == 32
    assert {skill.name for skill in loaded} == EXPECTED_SKILLS
    for skill_name in EXPECTED_SKILLS:
        assert registry.get(skill_name) is not None, skill_name


# ---------------------------------------------------------------------------
# Frontmatter validity (every skill)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("skill_name", _frontmatter_params())
def test_every_skill_has_valid_frontmatter(
    registry: SkillRegistry, skill_name: str
) -> None:
    skill = registry.get(skill_name)
    assert skill is not None, skill_name

    assert skill.description.strip(), f"{skill_name}: empty description"
    assert skill.tiers, f"{skill_name}: empty tiers"
    assert set(skill.tiers) <= VALID_TIERS, f"{skill_name}: tiers={skill.tiers}"
    assert skill.domains, f"{skill_name}: empty domains"
    assert all(domain.strip() for domain in skill.domains), skill_name
    assert skill.triggers, f"{skill_name}: empty triggers"
    assert all(trigger.strip() for trigger in skill.triggers), skill_name

    assert isinstance(skill.priority, int) and not isinstance(skill.priority, bool)
    assert 0 <= skill.priority <= 100, f"{skill_name}: priority={skill.priority}"
    assert isinstance(skill.max_tokens, int) and not isinstance(
        skill.max_tokens, bool
    )
    assert 50 <= skill.max_tokens <= 1000, (
        f"{skill_name}: unreasonable max_tokens={skill.max_tokens}"
    )
    assert skill.source.strip(), f"{skill_name}: empty source"


def test_wave3_skills_within_token_budget(registry: SkillRegistry) -> None:
    for skill_name in sorted(WAVE3_SKILLS):
        skill = registry.get(skill_name)
        assert skill is not None, skill_name
        assert skill.estimated_tokens <= skill.max_tokens, (
            f"{skill_name}: estimated {skill.estimated_tokens} > "
            f"max_tokens {skill.max_tokens}"
        )


# ---------------------------------------------------------------------------
# Policy-compliance invariants (ALL skills)
# ---------------------------------------------------------------------------


def test_no_skill_recommends_wildcard_mcp_allowlist() -> None:
    offenders: list[str] = []
    for path in _skill_files():
        text = path.read_text(encoding="utf-8")
        if _WILDCARD_ALLOW_RE.search(text) or _WILDCARD_ALLOWED_TOOLS_RE.search(text):
            offenders.append(str(path.relative_to(CATALOG_DIR)))
    assert offenders == [], f"wildcard MCP allowlist recommendation in: {offenders}"


def test_no_skill_references_forbidden_external_student_tags() -> None:
    offenders: list[str] = []
    for path in _skill_files():
        if "azark-n8n" in path.read_text(encoding="utf-8").lower():
            offenders.append(str(path.relative_to(CATALOG_DIR)))
    assert offenders == [], f"forbidden azark-n8n student tag in: {offenders}"


# ---------------------------------------------------------------------------
# Bilingual (English + Persian) trigger routing to Wave 3 skills
# ---------------------------------------------------------------------------

_ROUTING_CASES = [
    # (case id, prompt, expected skill)
    (
        "flow-en",
        "Design an automation workflow with webhook trigger and execution flow, validate it",
        "flow_automation_ops",
    ),
    (
        "flow-fa",
        "یک ورک‌فلو اتوماسیون با وب‌هوک و جریان اجرا طراحی کن",
        "flow_automation_ops",
    ),
    (
        "code-en",
        "Find symbol references in the codebase with AST and serena context7 docs before refactor",
        "code_intelligence_ops",
    ),
    (
        "code-fa",
        "نمادهای کدبیس را با ریفکتور و مستندات بررسی کن",
        "code_intelligence_ops",
    ),
    (
        "browser-en",
        "Use headless browser playwright screenshot to inspect the desktop terminal process",
        "guarded_system_browser_ops",
    ),
    (
        "browser-fa",
        "با مرورگر اسکرین‌شات بگیر و فرآیند ترمینال را بررسی کن",
        "guarded_system_browser_ops",
    ),
    (
        "redteam-en",
        "Redteam audit for PolicyGate vulnerability injection bypass replay hardening",
        "security_redteam_audit",
    ),
    (
        "redteam-fa",
        "ممیزی امنیتی برای آسیب‌پذیری و تزریق و دور زدن PolicyGate انجام بده",
        "security_redteam_audit",
    ),
    (
        "db-en",
        "Plan a postgres qdrant migration schema backup with sql cypher and neo4j",
        "database_migration_safety",
    ),
    (
        "db-fa",
        "برای مایگریشن اسکیما دیتابیس و بکاپ برنامه بنویس",
        "database_migration_safety",
    ),
]


@pytest.mark.parametrize(
    "case_id,prompt,expected_skill",
    [(case_id, prompt, expected) for case_id, prompt, expected in _ROUTING_CASES],
    ids=[case_id for case_id, _prompt, _expected in _ROUTING_CASES],
)
@pytest.mark.parametrize("tier", ["agent", "deep"])
def test_bilingual_prompts_route_to_wave3_skills(
    registry: SkillRegistry, case_id: str, prompt: str, expected_skill: str, tier: str
) -> None:
    selected = registry.select_skills(prompt, tier=tier)
    names = [skill.name for skill in selected]
    assert names, f"{case_id} ({tier}): no skills selected for prompt {prompt!r}"
    assert expected_skill in names, (
        f"{case_id} ({tier}): expected {expected_skill} in {names} "
        f"for prompt {prompt!r}"
    )
    assert names[0] == expected_skill, (
        f"{case_id} ({tier}): expected {expected_skill} ranked first, got {names}"
    )
