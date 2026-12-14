"""
AZARK OS — Markdown + YAML Agent Loader (Phase 4).
Loads open-source Markdown agent specifications (compatible with agency-agents /
wshobson / VoltAgent frontmatter conventions) directly into AZARK AgentRegistry
without duplicating boilerplate Python classes or mocking execution boundaries.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from pydantic import BaseModel, Field

from core.agents.registry import AgentRegistry
from core.agents.schemas import AgentConfig, AgentOutput, TaskContext
from core.agents.specialized_roster import SpecializedRoleAgent
from core.events.broker import RedisEventBroker
from core.learning.compound import CompoundEngine
from core.memory.manager import MemoryManager
from core.perception.engine import PerceptionEngine
from core.skills import get_default_skill_registry
from core.tools.registry import ToolRegistry

logger = logging.getLogger("AZARK.Agents.MarkdownLoader")


class MarkdownAgentDefinition(BaseModel):
    config: AgentConfig
    system_prompt: str = ""
    source_path: str = ""
    source_pattern: str = "azark-markdown-agent"
    skill_tier: str = "agent"
    tags: List[str] = Field(default_factory=list)


def _parse_scalar(val: str) -> Any:
    v = val.strip()
    if not v:
        return ""
    if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
        return v[1:-1]
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(part) for part in inner.split(",") if part.strip()]
    if v.lower() in {"true", "false"}:
        return v.lower() == "true"
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    return v


def _as_str_list(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str):
        if "," in raw:
            return [p.strip() for p in raw.split(",") if p.strip()]
        return [raw.strip()] if raw.strip() else []
    return [str(raw).strip()]


def parse_agent_markdown(text: str, path: Optional[Path] = None) -> MarkdownAgentDefinition:
    """Parses a Markdown+YAML frontmatter agent spec into an AZARK AgentConfig + persona prompt."""
    cleaned = text.lstrip("\ufeff")
    meta: Dict[str, Any] = {}
    body = cleaned.strip()

    if cleaned.startswith("---"):
        parts = re.split(r"^---\s*$", cleaned, maxsplit=2, flags=re.MULTILINE)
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

    stem = path.stem if path else "markdown_agent"
    raw_id = str(meta.get("agent_id") or meta.get("id") or f"{stem}_agent").strip()
    agent_id = re.sub(r"[^a-zA-Z0-9_.-]+", "_", raw_id).lower()
    name = str(meta.get("name") or stem.replace("_", " ").replace("-", " ").title()).strip()
    role = str(meta.get("role") or meta.get("description") or "Specialized Markdown Agent").strip()
    domain = str(meta.get("domain") or "general").strip().lower()
    capabilities = _as_str_list(meta.get("capabilities"))
    tools = _as_str_list(meta.get("tools") or meta.get("allowed_tools"))
    subscribed_events = _as_str_list(meta.get("subscribed_events")) or [f"azark.task.{domain}"]
    risk_level = str(meta.get("risk_level") or "LOW").strip().upper()
    default_tier = str(meta.get("default_tier") or meta.get("model") or "D1").strip()
    skill_tier = str(meta.get("skill_tier") or ("deep" if default_tier.upper() == "D3" else "agent")).strip().lower()
    source_pattern = str(meta.get("source") or "azark-markdown-agent").strip()
    tags = _as_str_list(meta.get("tags"))

    config = AgentConfig(
        agent_id=agent_id,
        name=name,
        role=role,
        domain=domain,
        capabilities=capabilities,
        tools=tools,
        risk_level=risk_level,
        health="HEALTHY",
        subscribed_events=subscribed_events,
        max_concurrent_tasks=int(meta.get("max_concurrent_tasks", 5)),
        metadata={
            "default_tier": default_tier,
            "skill_tier": skill_tier,
            "source_pattern": source_pattern,
            "markdown_source": str(path) if path else "",
            "tags": tags,
            "has_persona_prompt": bool(body),
        },
    )

    return MarkdownAgentDefinition(
        config=config,
        system_prompt=body,
        source_path=str(path) if path else "",
        source_pattern=source_pattern,
        skill_tier=skill_tier,
        tags=tags,
    )


class MarkdownDrivenAgent(SpecializedRoleAgent):
    """
    Production agent instantiated dynamically from a Markdown+YAML spec.
    Preserves SpecializedRoleAgent's fail-closed tool allowlist while layering
    the agent's persona instructions and On-Demand SkillRegistry playbooks.
    """

    def __init__(
        self,
        definition: MarkdownAgentDefinition,
        event_broker: RedisEventBroker,
        memory_manager: MemoryManager,
        perception_engine: PerceptionEngine,
        compound_engine: CompoundEngine,
        tool_registry: ToolRegistry,
    ):
        super().__init__(
            config=definition.config,
            event_broker=event_broker,
            memory_manager=memory_manager,
            perception_engine=perception_engine,
            compound_engine=compound_engine,
            tool_registry=tool_registry,
        )
        self.definition = definition
        self.persona_prompt = definition.system_prompt

    def compose_effective_system_prompt(self, query: str) -> str:
        """Combines the agent's Markdown persona with tier-appropriate On-Demand SKILL.md modules."""
        reg = get_default_skill_registry()
        skill_block = reg.render_skill_block(
            query,
            tier=self.definition.skill_tier,
            domain=self.config.domain,
            max_skills=2,
        )
        if skill_block and self.persona_prompt:
            return f"{self.persona_prompt}\n\n{skill_block}"
        return self.persona_prompt or skill_block

    async def execute(self, context: TaskContext) -> AgentOutput:
        reg = get_default_skill_registry()
        matched_skills = reg.select_skills(
            context.prompt,
            tier=self.definition.skill_tier,
            domain=self.config.domain,
            max_skills=2,
        )
        base_out = await super().execute(context)
        result_data = dict(base_out.result_data or {})
        result_data["markdown_source"] = self.definition.source_path
        result_data["source_pattern"] = self.definition.source_pattern
        result_data["skill_tier"] = self.definition.skill_tier
        result_data["active_skills"] = [s.name for s in matched_skills]
        result_data["persona_chars"] = len(self.persona_prompt)
        return AgentOutput(
            task_id=base_out.task_id,
            success=base_out.success,
            result_data=result_data,
            thought_process=(
                f"{base_out.thought_process} "
                f"Active skills: {[s.name for s in matched_skills]}."
            ),
            error_message=base_out.error_message,
        )


def load_markdown_agent_definitions(
    catalog_dirs: Optional[Sequence[Path | str]] = None,
) -> List[MarkdownAgentDefinition]:
    default_dir = Path(__file__).resolve().parent / "catalog"
    dirs = [Path(d) for d in (catalog_dirs if catalog_dirs is not None else [default_dir])]
    definitions: List[MarkdownAgentDefinition] = []
    seen_ids = set()
    for base in dirs:
        if not base.exists():
            continue
        for md_file in sorted(base.rglob("*.md")):
            if md_file.name.upper() == "README.MD":
                continue
            defn = parse_agent_markdown(md_file.read_text(encoding="utf-8"), path=md_file)
            if defn.config.agent_id in seen_ids:
                logger.warning("Duplicate markdown agent_id '%s' at %s; skipping.", defn.config.agent_id, md_file)
                continue
            seen_ids.add(defn.config.agent_id)
            definitions.append(defn)
    return definitions


def register_markdown_agents(
    agent_registry: AgentRegistry,
    event_broker: RedisEventBroker,
    memory_manager: MemoryManager,
    perception_engine: PerceptionEngine,
    compound_engine: CompoundEngine,
    tool_registry: ToolRegistry,
    catalog_dirs: Optional[Sequence[Path | str]] = None,
) -> List[MarkdownDrivenAgent]:
    """Idempotently instantiates and registers all Markdown-defined agents into AgentRegistry."""
    registered: List[MarkdownDrivenAgent] = []
    for defn in load_markdown_agent_definitions(catalog_dirs=catalog_dirs):
        if agent_registry.get_agent(defn.config.agent_id) is not None:
            continue
        agent = MarkdownDrivenAgent(
            definition=defn,
            event_broker=event_broker,
            memory_manager=memory_manager,
            perception_engine=perception_engine,
            compound_engine=compound_engine,
            tool_registry=tool_registry,
        )
        agent_registry.register(agent)
        registered.append(agent)
    logger.info("Registered %d Markdown-driven specialist agents.", len(registered))
    return registered
