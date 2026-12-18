import hashlib
import logging
import re
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

from core.learning.repositories import LearningRepositoryProtocol
from core.learning.schemas import (
    LearningArtifact,
    LearningState,
    LearningType,
    SkillDraft,
    SkillDraftStatus,
)
from core.skills.skill_compiler import SkillDraftQuarantine

class CompoundEngine:
    """
    The Compound Engineering Layer.
    Responsible for fetching ACTIVE, VALIDATED knowledge from the repository
    and dynamically injecting it into the Agent's context or Planner's rules.
    This is where 'Memory' physically transforms into 'Behavioral Change'.
    """

    _DRAFT_SOURCE_TYPES: Tuple[LearningType, ...] = (
        LearningType.ANTI_PATTERN,
        LearningType.FAILURE_MODE,
        LearningType.SUCCESS_PATTERN,
        LearningType.RULE,
        LearningType.PATTERN,
        LearningType.OPTIMIZATION,
        LearningType.HEURISTIC,
        LearningType.CONSTRAINT,
    )

    def __init__(self, repository: LearningRepositoryProtocol):
        self.repository = repository
        self.logger = logging.getLogger("CompoundEngine")

    # -- CI failure -> fix -> SKILL.md draft proposal (quarantined) ----------

    async def _load_active_artifacts(self) -> List[LearningArtifact]:
        found: Dict[str, LearningArtifact] = {}
        for learning_type in self._DRAFT_SOURCE_TYPES:
            try:
                items = await self.repository.get_active_knowledge(learning_type)
            except Exception as exc:  # repository unavailable -> fail closed
                self.logger.warning(
                    "CompoundEngine could not read %s artifacts: %s", learning_type.value, exc
                )
                continue
            for artifact in items or []:
                if getattr(artifact, "validation_status", None) == LearningState.ACTIVE:
                    found[artifact.id] = artifact
        return [found[key] for key in sorted(found)]

    @staticmethod
    def _slug(value: str, fallback: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "_", (value or "").lower()).strip("_")
        slug = re.sub(r"_+", "_", slug)[:48].strip("_")
        return slug or fallback

    @staticmethod
    def _failed_nodes(artifact: LearningArtifact) -> List[str]:
        raw = (artifact.evidence or {}).get("failed_nodes") or []
        if isinstance(raw, str):
            raw = [raw]
        return [str(node) for node in raw if str(node).strip()]

    @staticmethod
    def _evidence_branch(artifact: LearningArtifact) -> str:
        return str((artifact.evidence or {}).get("branch") or "")

    def _pair_failure_with_fix(
        self, failures: Sequence[LearningArtifact], fixes: Sequence[LearningArtifact]
    ) -> List[Tuple[LearningArtifact, LearningArtifact]]:
        pairs: List[Tuple[LearningArtifact, LearningArtifact]] = []
        ordered_failures = sorted(failures, key=lambda a: a.id)
        ordered_fixes = sorted(fixes, key=lambda a: a.id)
        for failure in ordered_failures:
            linked = [
                fix for fix in ordered_fixes
                if str((fix.evidence or {}).get("fixed_failure_id") or "") == failure.id
            ]
            if not linked:
                failure_branch = self._evidence_branch(failure)
                linked = [
                    fix for fix in ordered_fixes
                    if fix.type in (LearningType.SUCCESS_PATTERN, LearningType.RULE)
                    and self._evidence_branch(fix) == failure_branch
                    and int((fix.evidence or {}).get("exit_code", 1)) == 0
                    and int((fix.evidence or {}).get("passed_count", 0) or 0) > 0
                ]
            for fix in linked:
                pairs.append((failure, fix))
                break  # deterministic: first sorted verified fix per failure
        return pairs

    def _render_skill_draft_markdown(
        self,
        *,
        name: str,
        phase: str,
        conflict_group: str,
        failure: LearningArtifact,
        fix: LearningArtifact,
    ) -> str:
        failed_nodes = self._failed_nodes(failure)
        summary_nodes = ", ".join(failed_nodes[:5]) if failed_nodes else "pytest invariant"
        triggers: List[str] = []
        for node in failed_nodes[:3]:
            base = re.split(r"::", node)[-1]
            token = re.sub(r"[^a-z0-9_]+", "_", base.lower()).strip("_")
            if token and token not in triggers:
                triggers.append(token)
        for fallback in ("ci", "pytest", "regression", "fix"):
            if fallback not in triggers:
                triggers.append(fallback)
        branches = " ".join(
            sorted({self._evidence_branch(failure), self._evidence_branch(fix)} - {""})
        )
        description = f"Verified CI failure-to-fix playbook for {summary_nodes}."
        description = re.sub(r"\s+", " ", description).replace("\n", " ").strip()
        lines = [
            "---",
            f"name: {name}",
            f"description: {description}",
            "tiers: [agent, deep]",
            "domains: [general, testing, dev]",
            "triggers: [" + ", ".join(triggers) + "]",
            "priority: 65",
            "max_tokens: 280",
            "source: azark-learned",
            f"phase: {phase}",
            f"conflict_group: {conflict_group}",
            "---",
            f"## Failure Signature ({summary_nodes})",
            failure.observation.strip(),
            "",
            "## Root Cause",
            failure.inference.strip(),
            "",
            "## Verified Fix",
            str(fix.recommended_action or "").strip(),
            fix.inference.strip(),
            "",
            "## Verification",
            fix.observation.strip(),
            "",
            "## Provenance",
            f"failure_artifact={failure.id}; fix_artifact={fix.id}"
            + (f"; branch={branches}" if branches else ""),
            "",
        ]
        return "\n".join(lines)

    async def generate_skill_draft_proposals(
        self,
        quarantine: SkillDraftQuarantine | str | Path,
        *,
        phase: str = "learned",
        skill_prefix: str = "ci_fix",
        max_drafts: int = 3,
    ) -> List[SkillDraft]:
        """Generate quarantined SKILL.md proposals from ACTIVE verified CI fixes.

        Non-negotiable invariant: every returned draft is persisted in
        ``PENDING_OWNER_APPROVAL`` inside ``quarantine`` and never touches the
        active skill catalog. Activation requires an explicit owner
        ``quarantine.approve(...)`` (or ``approve_skill_draft``) call.
        """
        q = (
            quarantine
            if isinstance(quarantine, SkillDraftQuarantine)
            else SkillDraftQuarantine(quarantine)
        )
        limit = max(1, min(int(max_drafts), 3))
        artifacts = await self._load_active_artifacts()
        failures = [
            a for a in artifacts
            if a.type in (LearningType.ANTI_PATTERN, LearningType.FAILURE_MODE)
            and (a.evidence or {}).get("failed_nodes")
        ]
        fixes = [
            a for a in artifacts
            if a.type in (
                LearningType.SUCCESS_PATTERN, LearningType.RULE, LearningType.PATTERN,
                LearningType.OPTIMIZATION, LearningType.HEURISTIC, LearningType.CONSTRAINT,
            )
        ]
        pairs = self._pair_failure_with_fix(failures, fixes)
        if not pairs:
            return []

        existing = {
            (d.name, d.content_sha256): d
            for d in q.list_drafts()
            if d.status in (SkillDraftStatus.PENDING_OWNER_APPROVAL, SkillDraftStatus.APPROVED)
            and d.content_sha256
        }
        phase_l = (phase or "learned").strip().lower()
        proposals: List[SkillDraft] = []
        seen_names: set[str] = set()
        for failure, fix in pairs:
            if len(proposals) >= limit:
                break
            failed_nodes = self._failed_nodes(failure)
            slug_source = failed_nodes[0] if failed_nodes else failure.id
            slug = self._slug(slug_source, self._slug(failure.id, "regression"))
            skill_name = self._slug(f"{skill_prefix}_{slug}", "ci_fix_regression")[:64]
            if skill_name in seen_names:
                continue
            seen_names.add(skill_name)
            conflict_group = self._slug(
                str((failure.evidence or {}).get("conflict_group") or f"ci_fix_{slug}"),
                f"ci_fix_{slug}",
            )
            markdown = self._render_skill_draft_markdown(
                name=skill_name,
                phase=phase_l,
                conflict_group=conflict_group,
                failure=failure,
                fix=fix,
            )
            digest = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
            cached = existing.get((skill_name, digest))
            if cached is not None:
                proposals.append(cached)
                continue
            draft = q.submit(
                name=skill_name,
                markdown=markdown,
                phase=phase_l,
                conflict_group=conflict_group,
                priority=65,
                source_artifact_ids=[failure.id, fix.id],
                source_trace_ids=[failure.source_execution_trace, fix.source_execution_trace],
                source_branch=self._evidence_branch(fix) or self._evidence_branch(failure),
            )
            if draft.status != SkillDraftStatus.PENDING_OWNER_APPROVAL:
                raise RuntimeError("Fail-closed invariant violated: draft left quarantine pending state.")
            proposals.append(draft)
        return proposals

    async def approve_skill_draft(
        self,
        quarantine: SkillDraftQuarantine | str | Path,
        draft_id: str,
        *,
        reviewer: str,
        reason: str,
        catalog_root: str | Path,
    ) -> SkillDraft:
        """Explicit owner approval entry point (never called automatically)."""
        if not str(reviewer or "").strip() or not str(reason or "").strip():
            raise ValueError("Explicit reviewer and approval reason are required.")
        q = (
            quarantine
            if isinstance(quarantine, SkillDraftQuarantine)
            else SkillDraftQuarantine(quarantine)
        )
        return q.approve(
            draft_id, reviewer=reviewer, reason=reason, catalog_root=catalog_root
        )

    async def generate_dynamic_guidelines(self) -> str:
        """
        Retrieves all active rules, heuristics, and constraints.
        Formats them into a strict prompt payload to alter agent behavior for the next iteration.
        
        Returns:
            str: A formatted block of text to be injected into the LLM's system prompt.
        """
        self.logger.debug("Fetching active engineering knowledge from Repository...")
        
        # Fetching specific actionable knowledge types
        active_rules = await self.repository.get_active_knowledge(LearningType.RULE)
        active_heuristics = await self.repository.get_active_knowledge(LearningType.HEURISTIC)
        active_constraints = await self.repository.get_active_knowledge(LearningType.CONSTRAINT)
        active_anti_patterns = await self.repository.get_active_knowledge(LearningType.ANTI_PATTERN)

        if not (active_rules or active_heuristics or active_constraints or active_anti_patterns):
            return ""

        payload = "\n=======================================================\n"
        payload += "🧠 DYNAMIC OS KNOWLEDGE (COMPOUNDED ENGINEERING RULES)\n"
        payload += "=======================================================\n"
        payload += "You MUST adhere to the following evidence-backed rules learned from previous iterations:\n\n"

        if active_rules:
            payload += "--- STRICT RULES ---\n"
            for rule in active_rules:
                payload += f"✅ {rule.inference}\n"
                
        if active_constraints:
            payload += "\n--- HARD CONSTRAINTS ---\n"
            for constraint in active_constraints:
                payload += f"🔒 {constraint.inference}\n"

        if active_anti_patterns:
            payload += "\n--- ANTI-PATTERNS (DO NOT DO THIS) ---\n"
            for anti in active_anti_patterns:
                payload += f"❌ {anti.inference}\n"

        if active_heuristics:
            payload += "\n--- OPTIMIZATION HEURISTICS ---\n"
            for heuristic in active_heuristics:
                payload += f"💡 {heuristic.inference}\n"

        payload += "=======================================================\n"
        
        self.logger.info(f"Dynamically compounded {len(active_rules) + len(active_constraints) + len(active_anti_patterns) + len(active_heuristics)} knowledge artifacts into context.")
        return payload