"""
AZARK OS — Phase-scoped skill router, meta-skill compiler and draft quarantine.

2026 anti-takeover safeguards:

* A hard active-skill budget of ``MAX_ACTIVE_SKILLS`` (3). Context never gets
  flooded by skill overload, and ``max_active`` can only be configured *down*.
* ``conflict_group`` exclusivity: two skills in the same group are never
  injected raw side-by-side; one deterministic winner is selected per phase.
* ``compile_meta_skill`` merges complementary skills into one canonical prompt
  block, strips single-skill worked examples, attaches one shared compatible
  example, and emits a stable SHA-256 cache key (KV-cache prefix friendly).
* ``SkillDraftQuarantine`` stores generated SKILL.md proposals outside the
  active catalog in ``PENDING_OWNER_APPROVAL``. Only an explicit owner
  ``approve(...)`` call with reviewer + reason installs a skill.

Everything here is deterministic and offline: no LLM/network calls.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple
from uuid import uuid4

from pydantic import BaseModel, Field

from core.cognitive import CognitiveAdvisoryBridge, get_advisory_bridge
from core.learning.schemas import SkillDraft, SkillDraftStatus
from core.skills.loader import (
    SkillDefinition,
    SkillRegistry,
    get_default_skill_registry,
    parse_skill_markdown,
)

logger = logging.getLogger("AZARK.Skills.Compiler")

MAX_ACTIVE_SKILLS = 3
DEFAULT_META_PHASE = "general"

_FENCE_RE = re.compile(r"^\s*(```+|~~~+)\s*([^\s`]*)")
_EXAMPLE_HEADING_RE = re.compile(
    r"^\s*#{1,6}\s+.*\b(?:example|examples|worked\s+example)\b", re.IGNORECASE
)
_EXAMPLE_LABEL_RE = re.compile(
    r"^\s*(?:[-*]\s*)?(?:\*\*)?(?:single[- ]skill\s+|worked\s+)?examples?(?:\*\*)?\s*:",
    re.IGNORECASE,
)
_HEADING_RE = re.compile(r"^\s*(#{1,6})\s+")
_SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
_DRAFT_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


def clamp_max_active(value: Optional[int] = None) -> int:
    """Hard cap: at most ``MAX_ACTIVE_SKILLS`` skills, at least one."""
    try:
        requested = MAX_ACTIVE_SKILLS if value is None else int(value)
    except (TypeError, ValueError):
        requested = MAX_ACTIVE_SKILLS
    return max(1, min(requested, MAX_ACTIVE_SKILLS))


def _skill_phase(skill: SkillDefinition) -> str:
    return str(getattr(skill, "phase", "") or DEFAULT_META_PHASE).strip().lower()


def _skill_conflict_group(skill: SkillDefinition) -> str:
    return str(getattr(skill, "conflict_group", "") or "").strip().lower()


def _phase_compatible(skill: SkillDefinition, phase: Optional[str]) -> bool:
    if not phase:
        return True
    wanted = phase.strip().lower()
    return _skill_phase(skill) in {wanted, "general", "all"}


def _skill_matches_filters(
    skill: SkillDefinition,
    *,
    tier: Optional[str] = None,
    domain: Optional[str] = None,
) -> bool:
    if tier:
        tier_l = tier.strip().lower()
        tiers = {str(t).lower() for t in skill.tiers}
        if tier_l not in {"all"} and tier_l not in tiers and "all" not in tiers:
            return False
    if domain:
        domain_l = domain.strip().lower()
        domains = {str(d).lower() for d in skill.domains}
        if domain_l not in domains and "general" not in domains:
            return False
    return True


def _strip_single_skill_examples(body: str) -> str:
    """Remove per-skill worked examples deterministically (keeps core guidance)."""
    lines = (body or "").splitlines()
    out: List[str] = []
    idx = 0
    total = len(lines)
    while idx < total:
        line = lines[idx]
        heading = _HEADING_RE.match(line)
        if heading and _EXAMPLE_HEADING_RE.match(line):
            level = len(heading.group(1))
            idx += 1
            while idx < total:
                next_heading = _HEADING_RE.match(lines[idx])
                if next_heading and len(next_heading.group(1)) <= level:
                    break
                idx += 1
            continue

        fence = _FENCE_RE.match(line)
        if fence:
            marker = fence.group(1)[0]
            info = fence.group(2).lower()
            block = [line]
            idx += 1
            while idx < total:
                block.append(lines[idx])
                if lines[idx].strip().startswith(marker * 3):
                    idx += 1
                    break
                idx += 1
            context = [ln for ln in out[-3:] if ln.strip()]
            example_context = any(
                _EXAMPLE_HEADING_RE.match(ln) or _EXAMPLE_LABEL_RE.match(ln) for ln in context
            )
            content_example = any("example" in ln.lower() for ln in block[:2])
            if "example" in info or example_context or content_example:
                continue  # strip the single-skill worked example block
            out.extend(block)
            continue

        if _EXAMPLE_LABEL_RE.match(line):
            idx += 1
            # Drop an immediately-following fenced example block too.
            while idx < total and not lines[idx].strip():
                idx += 1
            if idx < total and _FENCE_RE.match(lines[idx]):
                fence2 = _FENCE_RE.match(lines[idx])
                marker2 = fence2.group(1)[0]
                idx += 1
                while idx < total:
                    done = lines[idx].strip().startswith(marker2 * 3)
                    idx += 1
                    if done:
                        break
            continue

        out.append(line)
        idx += 1

    cleaned = "\n".join(out)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def _skill_sort_key(skill: SkillDefinition) -> Tuple[int, str]:
    return (-int(skill.priority), str(skill.name))


class CompiledMetaSkill(BaseModel):
    """Canonical compiled prompt block + stable KV-cache key."""

    name: str = "meta_skill"
    phase: str = DEFAULT_META_PHASE
    prompt: str
    cache_key: str
    skill_names: List[str] = Field(default_factory=list)
    conflict_groups: List[str] = Field(default_factory=list)
    dropped_skills: List[str] = Field(default_factory=list)
    max_active: int = MAX_ACTIVE_SKILLS


def _dedupe_and_enforce(
    skills: Sequence[SkillDefinition],
    *,
    phase: Optional[str],
    max_active: int,
) -> Tuple[List[SkillDefinition], List[str]]:
    dropped: List[str] = []
    candidates = [s for s in skills if _phase_compatible(s, phase)]
    candidates.sort(key=_skill_sort_key)
    selected: List[SkillDefinition] = []
    by_name: Dict[str, SkillDefinition] = {}
    for skill in candidates:
        existing = by_name.get(skill.name)
        if existing is not None:
            # Keep the higher-priority deterministic definition.
            if _skill_sort_key(skill) >= _skill_sort_key(existing):
                dropped.append(skill.name)
                continue
        by_name[skill.name] = skill

    seen_groups: set[str] = set()
    for skill in sorted(by_name.values(), key=_skill_sort_key):
        group = _skill_conflict_group(skill)
        if group and group in seen_groups:
            dropped.append(skill.name)
            continue
        if len(selected) >= max_active:
            dropped.append(skill.name)
            continue
        if group:
            seen_groups.add(group)
        selected.append(skill)

    selected.sort(key=lambda s: str(s.name))
    return selected, sorted(set(dropped))


def compile_meta_skill(
    skills: Sequence[SkillDefinition],
    *,
    shared_example: Optional[str] = None,
    phase: Optional[str] = None,
    max_active: Optional[int] = None,
    name: str = "meta_skill",
) -> CompiledMetaSkill:
    """Merge complementary skills into one deterministic canonical prompt.

    Input order never matters: selection and rendering are sorted, and the
    cache key is a SHA-256 of the final prompt (stable KV-cache prefix).
    """
    limit = clamp_max_active(max_active)
    selected, dropped = _dedupe_and_enforce(skills, phase=phase, max_active=limit)

    resolved_phase = (
        phase.strip().lower()
        if phase
        else (sorted({_skill_phase(s) for s in selected})[0] if selected else DEFAULT_META_PHASE)
    )
    skill_names = [str(s.name) for s in selected]
    conflict_groups = sorted({_skill_conflict_group(s) for s in selected if _skill_conflict_group(s)})

    lines: List[str] = [f"# COMPILED META-SKILL: {name}", f"Phase: {resolved_phase}"]
    if skill_names:
        lines.append(f"Active skills ({len(skill_names)}): " + ", ".join(skill_names))
    lines.append("")
    for skill in selected:
        cleaned = _strip_single_skill_examples(skill.body) or str(skill.description or "").strip()
        lines.append(f"### SKILL: {skill.name}")
        if cleaned:
            lines.append(cleaned)
        lines.append("")

    unified = (shared_example or "").strip()
    if unified:
        lines.append("## UNIFIED EXAMPLE (SHARED)")
        lines.append(unified)
        lines.append("")

    prompt = "\n".join(lines).rstrip() + "\n"
    cache_key = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    return CompiledMetaSkill(
        name=name,
        phase=resolved_phase,
        prompt=prompt,
        cache_key=cache_key,
        skill_names=skill_names,
        conflict_groups=conflict_groups,
        dropped_skills=dropped,
        max_active=limit,
    )


class SkillRouter:
    """Phase-scoped deterministic router with a hard max-3 active budget."""

    def __init__(
        self,
        registry: Optional[SkillRegistry] = None,
        *,
        max_active: int = MAX_ACTIVE_SKILLS,
        advisory_bridge: Optional[CognitiveAdvisoryBridge] = None,
    ) -> None:
        self.registry = registry or get_default_skill_registry()
        self.max_active = clamp_max_active(max_active)
        self._advisory_bridge = advisory_bridge
        self.last_advisory_result = None

    def route(
        self,
        skills: Sequence[SkillDefinition],
        *,
        phase: Optional[str] = None,
        tier: Optional[str] = None,
        domain: Optional[str] = None,
        max_active: Optional[int] = None,
    ) -> List[SkillDefinition]:
        """Select at most ``max_active`` skills with conflict-group exclusivity."""
        limit = clamp_max_active(max_active if max_active is not None else self.max_active)
        candidates = [
            s
            for s in skills
            if _phase_compatible(s, phase) and _skill_matches_filters(s, tier=tier, domain=domain)
        ]
        wanted = phase.strip().lower() if phase else None
        candidates.sort(
            key=lambda s: (
                0 if wanted and _skill_phase(s) == wanted else 1,
                -int(s.priority),
                str(s.name),
            )
        )
        selected: List[SkillDefinition] = []
        seen_groups: set[str] = set()
        for skill in candidates:
            if len(selected) >= limit:
                break
            group = _skill_conflict_group(skill)
            if group and group in seen_groups:
                continue
            if group:
                seen_groups.add(group)
            selected.append(skill)
        return selected

    def select(
        self,
        query: str,
        *,
        phase: Optional[str] = None,
        tier: str = "agent",
        domain: Optional[str] = None,
        max_active: Optional[int] = None,
        session_key: Optional[str] = None,
        user_pinned: bool = False,
    ) -> List[SkillDefinition]:
        """Score the registry for ``query``, then apply phase/conflict routing."""
        limit = clamp_max_active(max_active if max_active is not None else self.max_active)
        ranked = self.registry.select_skills(
            query,
            tier=tier,
            domain=domain,
            max_skills=max(64, limit * 16),
            max_tokens=10**9,
        )
        eligible = [
            s
            for s in ranked
            if _phase_compatible(s, phase) and _skill_matches_filters(s, tier=tier, domain=domain)
        ]
        wanted = phase.strip().lower() if phase else None
        eligible.sort(
            key=lambda s: (
                0 if wanted and _skill_phase(s) == wanted else 1,
                -int(s.priority),
                str(s.name),
            )
        )
        if eligible:
            try:
                bridge = self._advisory_bridge or get_advisory_bridge()
                effective_session = (
                    session_key
                    if session_key
                    else f"skill-router:{phase or DEFAULT_META_PHASE}:{tier}:{domain or 'any'}"
                )
                advisory = bridge.consult_skills(
                    prompt=query,
                    candidates=eligible,
                    session_key=effective_session,
                    key_fn=lambda s: str(s.name),
                    user_pinned=user_pinned,
                )
                self.last_advisory_result = advisory
                if advisory.reranked and not user_pinned:
                    eligible = advisory.candidates
            except Exception as exc:
                logger.warning("SkillRouter cognitive advisory failed (non-fatal): %s", exc)
                self.last_advisory_result = None
        selected: List[SkillDefinition] = []
        seen_groups: set[str] = set()
        for skill in eligible:
            if len(selected) >= limit:
                break
            group = _skill_conflict_group(skill)
            if group and group in seen_groups:
                continue
            if group:
                seen_groups.add(group)
            selected.append(skill)
        return selected

    def compile(
        self,
        query: str,
        *,
        phase: Optional[str] = None,
        tier: str = "agent",
        domain: Optional[str] = None,
        shared_example: Optional[str] = None,
        max_active: Optional[int] = None,
        name: str = "meta_skill",
    ) -> CompiledMetaSkill:
        selected = self.select(
            query, phase=phase, tier=tier, domain=domain, max_active=max_active
        )
        return compile_meta_skill(
            selected,
            shared_example=shared_example,
            phase=phase,
            max_active=max_active if max_active is not None else self.max_active,
            name=name,
        )


class SkillDraftQuarantine:
    """File-backed quarantine for generated SKILL.md drafts.

    Drafts never enter the active catalog here. ``approve`` is the only method
    that installs a ``SKILL.md`` and it requires explicit reviewer + reason.
    """

    def __init__(self, quarantine_dir: str | Path) -> None:
        self.quarantine_dir = Path(quarantine_dir).expanduser()
        self.quarantine_dir.mkdir(parents=True, exist_ok=True)

    def _draft_path(self, draft_id: str) -> Path:
        if not _DRAFT_ID_RE.match(str(draft_id)):
            raise ValueError(f"Unsafe skill draft id: {draft_id!r}")
        return self.quarantine_dir / f"{draft_id}.json"

    @staticmethod
    def _atomic_write(path: Path, payload: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(path.name + ".tmp")
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, path)

    def submit(
        self,
        *,
        name: str,
        markdown: str,
        phase: str = DEFAULT_META_PHASE,
        conflict_group: str = "",
        priority: int = 50,
        source_artifact_ids: Optional[Iterable[str]] = None,
        source_trace_ids: Optional[Iterable[str]] = None,
        source_branch: str = "",
        draft_id: Optional[str] = None,
    ) -> SkillDraft:
        """Persist a new draft strictly in ``PENDING_OWNER_APPROVAL``."""
        safe_name = str(name or "").strip().lower()
        if not _SKILL_NAME_RE.match(safe_name):
            raise ValueError(f"Invalid skill draft name: {name!r}")
        if not str(markdown or "").strip():
            raise ValueError("Skill draft markdown must not be empty.")
        draft = SkillDraft(
            id=draft_id or f"DRF-{uuid4().hex[:8].upper()}",
            name=safe_name,
            markdown=str(markdown),
            status=SkillDraftStatus.PENDING_OWNER_APPROVAL,
            phase=str(phase or DEFAULT_META_PHASE).strip().lower(),
            conflict_group=str(conflict_group or "").strip().lower(),
            priority=int(priority),
            source_artifact_ids=[str(x) for x in (source_artifact_ids or [])],
            source_trace_ids=[str(x) for x in (source_trace_ids or [])],
            source_branch=str(source_branch or ""),
            content_sha256=hashlib.sha256(str(markdown).encode("utf-8")).hexdigest(),
        )
        draft.quarantined_path = str(self._draft_path(draft.id))
        self.save_draft(draft)
        return draft

    def save_draft(self, draft: SkillDraft) -> SkillDraft:
        """Persist a pending draft. Refuses to store non-pending states."""
        if draft.status != SkillDraftStatus.PENDING_OWNER_APPROVAL:
            raise ValueError(
                "Only PENDING_OWNER_APPROVAL drafts may be written to quarantine; "
                "use approve()/reject() for lifecycle transitions."
            )
        path = self._draft_path(draft.id)
        draft.quarantined_path = str(path)
        self._atomic_write(path, draft.model_dump_json(indent=2) + "\n")
        return draft

    def get(self, draft_id: str) -> SkillDraft:
        path = self._draft_path(draft_id)
        if not path.is_file():
            raise KeyError(f"Skill draft '{draft_id}' does not exist.")
        return SkillDraft.model_validate_json(path.read_text(encoding="utf-8"))

    def list_drafts(self, status: Optional[SkillDraftStatus | str] = None) -> List[SkillDraft]:
        wanted = status.value if isinstance(status, SkillDraftStatus) else (
            str(status).strip().upper() if status else None
        )
        drafts: List[SkillDraft] = []
        for path in sorted(self.quarantine_dir.glob("*.json")):
            try:
                draft = SkillDraft.model_validate_json(path.read_text(encoding="utf-8"))
            except Exception as exc:  # corrupt draft is ignored, never activated
                logger.warning("Skipping unreadable skill draft %s: %s", path.name, exc)
                continue
            if wanted and draft.status.value != wanted:
                continue
            drafts.append(draft)
        return sorted(drafts, key=lambda d: (d.created_at.isoformat(), d.id))

    def list_pending(self) -> List[SkillDraft]:
        return self.list_drafts(SkillDraftStatus.PENDING_OWNER_APPROVAL)

    def preview_markdown(self, draft_id: str) -> str:
        return self.get(draft_id).markdown

    def approve(
        self,
        draft_id: str,
        *,
        reviewer: str,
        reason: str,
        catalog_root: str | Path,
    ) -> SkillDraft:
        """Explicit owner approval: the ONLY path that installs a draft."""
        draft = self.get(draft_id)
        if draft.status != SkillDraftStatus.PENDING_OWNER_APPROVAL:
            raise ValueError(f"Skill draft '{draft_id}' is {draft.status.value}, not pending.")
        if not str(reviewer or "").strip() or not str(reason or "").strip():
            raise ValueError("Explicit reviewer and approval reason are required.")
        if not _SKILL_NAME_RE.match(draft.name):
            raise ValueError(f"Unsafe skill name in draft: {draft.name!r}")

        target_dir = Path(catalog_root).expanduser() / draft.name
        target_path = target_dir / "SKILL.md"
        if target_path.exists():
            raise FileExistsError(f"Active skill already exists: {target_path}")

        # Validate the installed draft parses before it can ever go live.
        parsed = parse_skill_markdown(draft.markdown, path=target_path)
        if parsed.name != draft.name:
            raise ValueError(
                f"Draft frontmatter name {parsed.name!r} does not match draft id {draft.name!r}."
            )

        self._atomic_write(target_path, draft.markdown)
        draft.mark_approved(reviewer, reason)
        self._atomic_write(
            self._draft_path(draft.id), draft.model_dump_json(indent=2) + "\n"
        )
        logger.info("Owner approved skill draft %s -> %s", draft.id, target_path)
        return draft

    def approve_and_install(
        self,
        draft_id: str,
        *,
        reviewer: str,
        reason: str,
        catalog_root: str | Path,
    ) -> SkillDraft:
        return self.approve(
            draft_id, reviewer=reviewer, reason=reason, catalog_root=catalog_root
        )

    def reject(self, draft_id: str, *, reviewer: str, reason: str) -> SkillDraft:
        draft = self.get(draft_id)
        draft.mark_rejected(reviewer, reason)
        self._atomic_write(
            self._draft_path(draft.id), draft.model_dump_json(indent=2) + "\n"
        )
        return draft


__all__ = [
    "MAX_ACTIVE_SKILLS",
    "DEFAULT_META_PHASE",
    "clamp_max_active",
    "CompiledMetaSkill",
    "compile_meta_skill",
    "SkillRouter",
    "SkillDraftQuarantine",
]
