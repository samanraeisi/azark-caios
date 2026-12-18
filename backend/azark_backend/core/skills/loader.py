from __future__ import annotations

import math
import re
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from pydantic import BaseModel, Field


class SkillTier(str, Enum):
    TINY = "tiny"       # Qwen3-0.6B ultra-compact routing
    FAST = "fast"       # Qwen3-1.7B fast tool & JSON dispatch
    DEEP = "deep"       # AirLLM 27B deep planning & root-cause reasoning
    AGENT = "agent"     # Execution agents (DeveloperAgent / OpenCode / MCP ops)
    ALL = "all"


class SkillDefinition(BaseModel):
    name: str
    description: str
    tiers: List[str] = Field(default_factory=lambda: ["agent"])
    domains: List[str] = Field(default_factory=lambda: ["general"])
    triggers: List[str] = Field(default_factory=list)
    priority: int = 50
    max_tokens: int = 250
    source: str = "azark-native"
    path: str = ""
    body: str = ""
    phase: str = "general"
    conflict_group: str = ""

    @property
    def estimated_tokens(self) -> int:
        # Conservative bilingual (EN/FA) token estimate (~3.5 chars/token)
        return max(1, math.ceil(len(self.body) / 3.5))


# --- Native Rust fast path (azark_skills_rs) ---
_NATIVE_PARSE_SKILL_RAW = None
try:
    import sys as _sys
    _rs_pkg_dir = Path(__file__).resolve().parents[2] / "native" / "azark_skills_rs" / "python"
    if _rs_pkg_dir.is_dir() and str(_rs_pkg_dir) not in _sys.path:
        _sys.path.insert(0, str(_rs_pkg_dir))
    from azark_skills_rs import parse_skill_markdown_raw as _rs_parse_skill_markdown_raw  # type: ignore
    _NATIVE_PARSE_SKILL_RAW = _rs_parse_skill_markdown_raw
except Exception:
    _NATIVE_PARSE_SKILL_RAW = None


def _parse_scalar(val: str):
    v = val.strip()
    if not v:
        return ""
    if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
        return v[1:-1] if len(v) >= 2 else ""
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(part) for part in inner.split(",") if part.strip()]
    if v.lower() in {"true", "false"}:
        return v.lower() == "true"
    if re.fullmatch(r"-?[0-9]+", v):
        n = int(v)
        if -(2**63) <= n <= (2**63 - 1):
            return n
    return v


def _coerce_int(val: Any, default: int) -> int:
    if isinstance(val, bool):
        return int(val)
    if isinstance(val, int):
        return val
    try:
        return int(str(val).strip())
    except (TypeError, ValueError):
        return default


def parse_skill_markdown_raw(
    text: str,
    default_name: Optional[str] = None,
    path_str: Optional[str] = None,
) -> Dict[str, Any]:
    """Frontmatter + body parser returning a plain dict (uses Rust azark_skills_rs with Python fallback)."""
    if not isinstance(text, str):
        raise TypeError("text must be str")
    if default_name is not None and not isinstance(default_name, str):
        raise TypeError("default_name must be str or None")
    if path_str is not None and not isinstance(path_str, str):
        raise TypeError("path_str must be str or None")

    if _NATIVE_PARSE_SKILL_RAW is not None:
        return _NATIVE_PARSE_SKILL_RAW(text, default_name, path_str)

    effective_default_name = "unnamed_skill" if default_name is None else default_name
    effective_path_str = "" if path_str is None else path_str

    cleaned = text.lstrip("\ufeff")
    meta: Dict[str, Any] = {}
    body = cleaned.strip()

    if cleaned.startswith("---"):
        parts = re.split(r"^---[ \t\r]*$", cleaned, maxsplit=2, flags=re.MULTILINE)
        if len(parts) == 3:
            fm_lines = parts[1].splitlines()
            body = parts[2].strip()
            current_list_key: Optional[str] = None
            for raw_line in fm_lines:
                line = raw_line.rstrip()
                if not line.strip() or line.strip().startswith("#"):
                    continue
                if re.match(r"^\s*-\s+", line) and current_list_key:
                    item = _parse_scalar(re.sub(r"^\s*-\s+", "", line))
                    meta.setdefault(current_list_key, [])
                    if isinstance(meta[current_list_key], list):
                        meta[current_list_key].append(item)
                    continue
                if ":" in line:
                    k, v = line.split(":", 1)
                    k = k.strip()
                    v_str = v.strip()
                    if not v_str:
                        meta[k] = []
                        current_list_key = k
                    else:
                        meta[k] = _parse_scalar(v_str)
                        current_list_key = None

    name = str(meta.get("name") or effective_default_name).strip()
    description = str(meta.get("description") or "").strip()
    tiers_raw = meta.get("tiers") or ["agent"]
    domains_raw = meta.get("domains") or ["general"]
    triggers_raw = meta.get("triggers") or []

    tiers = [str(x).lower() for x in (tiers_raw if isinstance(tiers_raw, list) else [tiers_raw])]
    domains = [str(x).lower() for x in (domains_raw if isinstance(domains_raw, list) else [domains_raw])]
    triggers = [str(x).lower() for x in (triggers_raw if isinstance(triggers_raw, list) else [triggers_raw])]

    return {
        "name": name,
        "description": description,
        "tiers": tiers,
        "domains": domains,
        "triggers": triggers,
        "priority": _coerce_int(meta.get("priority", 50), 50),
        "max_tokens": _coerce_int(meta.get("max_tokens", 250), 250),
        "source": str(meta.get("source", "azark-native")),
        "path": effective_path_str,
        "body": body,
        "phase": str(meta.get("phase") or "general").strip().lower(),
        "conflict_group": str(meta.get("conflict_group") or "").strip().lower(),
    }


def parse_skill_markdown(text: str, path: Optional[Path] = None) -> SkillDefinition:
    """Parses standard AgentSkills.io / SKILL.md (YAML frontmatter + Markdown body).

    Optional v1.5 fields ``phase`` and ``conflict_group`` default safely for
    every pre-existing SKILL.md that omits them.
    """
    default_name = path.parent.name if path else "unnamed_skill"
    path_str = str(path) if path else ""
    raw = dict(parse_skill_markdown_raw(text, default_name=default_name, path_str=path_str))
    raw["phase"] = str(raw.get("phase") or "general").strip().lower()
    raw["conflict_group"] = str(raw.get("conflict_group") or "").strip().lower()
    return SkillDefinition(**raw)


class SkillRegistry:
    """
    On-Demand, tier-aware SKILL.md registry for AZARK OS.
    Loads compact skills for tiny/fast dispatchers and deep operational playbooks
    for AirLLM 27B and autonomous execution agents without bloating context windows.
    """

    def __init__(self, catalog_dirs: Optional[Sequence[Path | str]] = None):
        default_dir = Path(__file__).resolve().parent / "catalog"
        self.catalog_dirs: List[Path] = [
            Path(d) for d in (catalog_dirs if catalog_dirs is not None else [default_dir])
        ]
        self._skills: Dict[str, SkillDefinition] = {}
        self.reload()

    def reload(self) -> int:
        loaded: Dict[str, SkillDefinition] = {}
        for base in self.catalog_dirs:
            if not base.exists():
                continue
            for skill_file in sorted(base.rglob("SKILL.md")):
                skill = parse_skill_markdown(skill_file.read_text(encoding="utf-8"), path=skill_file)
                loaded[skill.name] = skill
        self._skills = loaded
        return len(self._skills)

    def get(self, name: str) -> Optional[SkillDefinition]:
        return self._skills.get(name)

    def list_skills(self, tier: Optional[str] = None, domain: Optional[str] = None) -> List[SkillDefinition]:
        tier_l = tier.lower() if tier else None
        domain_l = domain.lower() if domain else None
        out: List[SkillDefinition] = []
        for s in self._skills.values():
            if tier_l and tier_l != "all" and tier_l not in s.tiers and "all" not in s.tiers:
                continue
            if domain_l and domain_l not in s.domains and "general" not in s.domains:
                continue
            out.append(s)
        return sorted(out, key=lambda s: (-s.priority, s.name))

    def select_skills(
        self,
        query: str,
        *,
        tier: str = "agent",
        domain: Optional[str] = None,
        max_skills: int = 3,
        max_tokens: Optional[int] = None,
    ) -> List[SkillDefinition]:
        """Selects the highest-signal skills matching query, tier, domain, and token budget.

        Hard anti-takeover budget: at most 3 active skills per turn, and at
        most one skill per ``conflict_group`` (deterministic by score).
        """
        max_skills = max(1, min(int(max_skills), 3))
        q_lower = (query or "").lower()
        q_tokens = set(re.findall(r"[a-z0-9_]+|[\u0600-\u06ff]+", q_lower))
        budget = max_tokens
        if budget is None:
            budget = 380 if tier.lower() in {"tiny", "fast"} else 1400

        candidates = self.list_skills(tier=tier, domain=domain)
        scored: List[Tuple[float, SkillDefinition]] = []
        for skill in candidates:
            score = 0.0
            for trig in skill.triggers:
                if trig and trig in q_lower:
                    score += 4.0
                else:
                    trig_parts = set(re.findall(r"[a-z0-9_]+|[\u0600-\u06ff]+", trig))
                    overlap = len(trig_parts & q_tokens)
                    if overlap:
                        score += 1.5 * overlap
            if domain and domain.lower() in skill.domains:
                score += 2.0
            if score == 0.0 and skill.priority >= 90:
                score = 0.5 + (skill.priority / 1000.0)
            elif score > 0.0:
                score += skill.priority / 100.0
            if score > 0.0:
                scored.append((score, skill))

        scored.sort(key=lambda item: (-item[0], -item[1].priority, item[1].name))

        selected: List[SkillDefinition] = []
        used_tokens = 0
        seen_conflict_groups: set[str] = set()
        for _, skill in scored:
            est = skill.estimated_tokens
            if len(selected) >= max_skills:
                break
            conflict_group = str(getattr(skill, "conflict_group", "") or "").strip().lower()
            if conflict_group and conflict_group in seen_conflict_groups:
                continue
            if selected and (used_tokens + est) > budget:
                continue
            if not selected and est > budget and tier.lower() in {"tiny", "fast"}:
                continue
            selected.append(skill)
            if conflict_group:
                seen_conflict_groups.add(conflict_group)
            used_tokens += est
        return selected

    def render_skill_block(
        self,
        query: str,
        *,
        tier: str = "agent",
        domain: Optional[str] = None,
        max_skills: int = 3,
        max_tokens: Optional[int] = None,
    ) -> str:
        chosen = self.select_skills(
            query,
            tier=tier,
            domain=domain,
            max_skills=max_skills,
            max_tokens=max_tokens,
        )
        if not chosen:
            return ""
        sections = [f"### SKILL: {s.name} ({s.source})\n{s.body}" for s in chosen]
        return "## ACTIVE AZARK SKILLS\n" + "\n\n".join(sections)


_DEFAULT_REGISTRY: Optional[SkillRegistry] = None


def get_default_skill_registry() -> SkillRegistry:
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = SkillRegistry()
    return _DEFAULT_REGISTRY
