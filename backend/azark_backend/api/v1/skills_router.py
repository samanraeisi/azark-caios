"""
AZARK OS - Live Skills Engine Control Plane Router (/api/v1/skills).
Exposes truthful read/inspect/match/reload operations directly backed by
core.skills.SkillRegistry and on-disk SKILL.md manifests without synthetic data.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from core.security.api_auth import AuthPrincipal, Role, require_role
from core.skills import SkillDefinition, get_default_skill_registry

router = APIRouter(prefix="/api/v1/skills", tags=["AZARK Skills Engine"])


class SkillMatchRequest(BaseModel):
    """Input payload for live skill trigger scoring and budget selection."""

    query: str = Field(..., min_length=1, max_length=1000)
    tier: str = Field(default="agent", description="tiny | fast | deep | agent | all")
    domain: Optional[str] = Field(default=None)
    max_skills: int = Field(default=3, ge=1, le=10)
    max_tokens: Optional[int] = Field(default=None, ge=50, le=4000)


def _serialize_skill(skill: SkillDefinition, *, include_body: bool = False) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "name": skill.name,
        "description": skill.description,
        "tiers": list(skill.tiers),
        "domains": list(skill.domains),
        "triggers": list(skill.triggers),
        "priority": skill.priority,
        "max_tokens": skill.max_tokens,
        "estimated_tokens": skill.estimated_tokens,
        "source": skill.source,
    }
    if include_body:
        payload["body"] = skill.body
    return payload


@router.get("")
async def list_skills(
    tier: Optional[str] = Query(default=None, description="Filter by tier: tiny, fast, deep, agent, all"),
    domain: Optional[str] = Query(default=None, description="Filter by skill domain"),
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Lists all live SKILL.md definitions currently loaded in SkillRegistry."""
    reg = get_default_skill_registry()
    skills = reg.list_skills(tier=tier, domain=domain)
    by_tier: Dict[str, int] = {"tiny": 0, "fast": 0, "deep": 0, "agent": 0}
    for s in skills:
        for t in s.tiers:
            if t in by_tier:
                by_tier[t] += 1
    return {
        "status": "ok",
        "data_state": "real",
        "total": len(skills),
        "by_tier": by_tier,
        "skills": [_serialize_skill(s, include_body=False) for s in skills],
    }


@router.get("/{skill_name}")
async def get_skill_detail(
    skill_name: str,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Returns full metadata and Markdown instructions of a single SKILL.md module."""
    reg = get_default_skill_registry()
    skill = reg.get(skill_name)
    if skill is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Skill '{skill_name}' not found in catalog.",
        )
    return {
        "status": "ok",
        "data_state": "real",
        "skill": _serialize_skill(skill, include_body=True),
    }


@router.post("/match")
async def match_skills_for_query(
    payload: SkillMatchRequest,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Evaluates live trigger matching and token-budget selection for a Persian/English prompt."""
    reg = get_default_skill_registry()
    chosen = reg.select_skills(
        payload.query,
        tier=payload.tier,
        domain=payload.domain,
        max_skills=payload.max_skills,
        max_tokens=payload.max_tokens,
    )
    rendered_block = reg.render_skill_block(
        payload.query,
        tier=payload.tier,
        domain=payload.domain,
        max_skills=payload.max_skills,
        max_tokens=payload.max_tokens,
    )
    import re

    q_lower = payload.query.lower()
    q_tokens = set(re.findall(r"[a-z0-9_]+|[\u0600-\u06ff]+", q_lower))
    enriched = []
    for s in chosen:
        hit_triggers = []
        for trig in s.triggers:
            if not trig:
                continue
            if trig in q_lower:
                hit_triggers.append(trig)
            else:
                trig_parts = set(re.findall(r"[a-z0-9_]+|[\u0600-\u06ff]+", trig))
                if trig_parts & q_tokens:
                    hit_triggers.append(trig)
        item = _serialize_skill(s, include_body=False)
        item["matched_triggers"] = hit_triggers
        item["match_reason"] = "keyword_trigger" if hit_triggers else "baseline_priority"
        enriched.append(item)

    return {
        "status": "ok",
        "data_state": "real",
        "query": payload.query,
        "tier": payload.tier,
        "matched_count": len(chosen),
        "total_estimated_tokens": sum(s.estimated_tokens for s in chosen),
        "matched_skills": enriched,
        "rendered_preview": rendered_block,
    }


@router.post("/reload")
async def reload_skills_catalog(
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """Hot-reloads SKILL.md files from disk without restarting the AZARK backend."""
    reg = get_default_skill_registry()
    count = reg.reload()
    return {
        "status": "reloaded",
        "data_state": "real",
        "total": count,
        "skill_names": [s.name for s in reg.list_skills()],
    }
