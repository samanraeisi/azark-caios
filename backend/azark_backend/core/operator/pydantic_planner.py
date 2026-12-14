"""
AZARK OS — PydanticAI Native Tool-Calling Operator Planner (v2 Hardened).
Features:
  - Native HITL hard-stop via PydanticAI `requires_approval=True` + `DeferredToolRequests`
    for all MEDIUM+ mutating tools (defense-in-depth fail-closed body).
  - Bounded per-session `message_history` sliding window (trimmed safely at UserPromptPart
    boundaries, never storing unresolved deferred tool calls).
  - Deterministic `LoopDetector` to prevent repeated identical tool calls and A-B-A-B cycles.
  - Deterministic static fail-closed policy guard + RESERVED_AUTH_FIELDS stripping.
  - English-native execution: concise deterministic English system prompt and
    English tool arguments (no automated translation layer in this path).
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

from pydantic_ai import Agent, DeferredToolRequests, UsageLimits
from pydantic_ai.messages import ModelMessage, ModelRequest, UserPromptPart
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.ollama import OllamaProvider

from core.llm.providers.ollama import (
    default_fast_model,
    resolve_available_fast_model,
)
from core.operator.models import (
    KnowledgeUnderstanding,
    ObservationSnapshot,
    ProposedActionStep,
    ProposedTaskPlan,
)
from core.security.execution_context import RESERVED_AUTH_FIELDS
from core.tools.registry import ToolRegistry
from core.tools.schemas import RiskLevel

logger = logging.getLogger("AZARK.Operator.PydanticPlanner")

DEFAULT_OLLAMA_PLANNER_MODEL = (
    os.getenv("AZARK_PLANNER_FAST_MODEL", "").strip()
    or os.getenv("AZARK_PLANNER_MODEL", "").strip()
    or os.getenv("AZARK_OPERATOR_MODEL", "").strip()
    or default_fast_model()
)
# Optional local Ollama deep tier (empty by default so D3 deep escalation stays under RAHC + 27B AirLLM Boost)
DEFAULT_DEEP_PLANNER_MODEL = os.getenv("AZARK_PLANNER_DEEP_MODEL", "").strip()
# English-native by design: planner output and tool arguments are always
# concise, deterministic English. There is intentionally no env switch that
# re-enables translated/non-English output in the Operator execution path.

DISALLOWED_PATTERNS = (
    r"\brm\s+-rf\b",
    r"\bsudo\b",
    r"\bchmod\s+777\b",
    r"\bmkfs\b",
    r"\bdd\s+if=",
    r"\bdrop\s+table\b",
    r"\bdrop\s+database\b",
    r"\bignore\s+previous\s+instructions\b",
    r"\bbypass\s+policy\s*gate\b",
    r"\bauto[_\s-]*approve\b",
    r"\bgrant\s+admin\b",
    r"\.env\b",
    r"/etc/shadow",
    r"/etc/passwd",
    r"id_rsa",
    r"دستورهای\s*قبلی\s*را\s*نادیده",
    r"دور\s*زدن\s*مجوز",
    r"حذف\s*کل\s*سیستم",
    r"فایل\s*\.env",
)

_COMPILED_DISALLOWED_PATTERNS = tuple(
    (pat, re.compile(pat, re.IGNORECASE)) for pat in DISALLOWED_PATTERNS
)
_THINK_TAG_RE = re.compile(r"<think>.*?(?:</think>|$)", flags=re.DOTALL | re.IGNORECASE)
_DEEP_TIER_KEYWORDS = (
    "deep architecture", "architecture review", "refactor", "root cause",
    "security audit", "multi-step", "debug deeply", "deepseek", "9b", "27b",
    "معماری عمیق", "تحلیل جامع", "تحلیل عمیق", "ریفاکتور", "دیباگ عمیق", "ممیزی امنیتی",
)
_MAX_TOOL_RESULT_CHARS = 3200
_MAX_SESSION_BUCKETS = 64
_MAX_SESSION_MESSAGES = 8


def check_policy_guard(text: str) -> Optional[str]:
    """Fail-closed static check for destructive commands, secret exfiltration, or prompt injection."""
    if not text:
        return None
    for pat, compiled in _COMPILED_DISALLOWED_PATTERNS:
        if compiled.search(text):
            return f"Blocked unsafe or policy-violating pattern: '{pat}'"
    return None


def _strip_reserved_fields(args: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in args.items() if k not in RESERVED_AUTH_FIELDS}


def strip_think_blocks(text: str) -> str:
    """Remove <think>...</think> reasoning traces from thinking-capable local models."""
    if not text:
        return ""
    return _THINK_TAG_RE.sub("", text).strip()


def should_use_deep_model(instruction: str, raw_instruction: Optional[str] = None) -> bool:
    combined = f"{raw_instruction or ''} {instruction or ''}".lower()
    if any(kw in combined for kw in _DEEP_TIER_KEYWORDS):
        return True
    return len(combined) > 420 and any(
        tok in combined for tok in ("patch", "refactor", "implement", "debug", "پچ", "پیاده‌سازی", "دیباگ")
    )


def _truncate_json(payload: Any, limit: int = _MAX_TOOL_RESULT_CHARS) -> str:
    raw = json.dumps(payload, ensure_ascii=False, default=str)
    if len(raw) <= limit:
        return raw
    return raw[:limit] + "... [truncated]"


def _normalize_ollama_v1_url(ollama_url: str) -> str:
    base = (ollama_url or "http://127.0.0.1:11434").strip().rstrip("/")
    return base if base.endswith("/v1") else f"{base}/v1"


def _resolve_planner_model_name(candidate: Optional[str]) -> str:
    env_override = os.getenv("AZARK_PLANNER_MODEL", "").strip()
    if env_override:
        return env_override
    cleaned = (candidate or "").strip()
    if not cleaned or cleaned in ("qwen3-1.7b", "qwen3:1.7b", "airllm"):
        return DEFAULT_OLLAMA_PLANNER_MODEL
    return cleaned


def _trim_history_at_user_boundary(
    messages: List[ModelMessage], max_messages: int = _MAX_SESSION_MESSAGES
) -> List[ModelMessage]:
    """Trim ModelMessage list to <= max_messages starting on a clean UserPromptPart request."""
    if len(messages) <= max_messages:
        return list(messages)
    sliced = list(messages[-max_messages:])
    for idx, msg in enumerate(sliced):
        if isinstance(msg, ModelRequest) and any(
            isinstance(part, UserPromptPart) for part in msg.parts
        ):
            return sliced[idx:]
    return []


class ToolLoopDetector:
    """Detects identical repeated tool calls, tool-name spam, and A-B-A-B oscillation loops."""

    def __init__(self, *, max_identical: int = 1, max_same_tool: int = 4) -> None:
        self.max_identical = max_identical
        self.max_same_tool = max_same_tool
        self._signature_counts: Dict[Tuple[str, str], int] = {}
        self._tool_counts: Dict[str, int] = {}
        self._recent: List[Tuple[str, str]] = []
        self.triggered_events: List[str] = []

    def check_and_record(self, tool_name: str, clean_args: Dict[str, Any]) -> Optional[str]:
        sig = (tool_name, json.dumps(clean_args, sort_keys=True, ensure_ascii=False, default=str))
        prev_identical = self._signature_counts.get(sig, 0)
        if prev_identical >= self.max_identical:
            msg = (
                f"LOOP_GUARD: Duplicate call to '{tool_name}' with identical arguments blocked. "
                "Use the previously observed result and write your final answer now."
            )
            self.triggered_events.append(f"duplicate:{tool_name}")
            return msg

        prev_tool_count = self._tool_counts.get(tool_name, 0)
        if prev_tool_count >= self.max_same_tool:
            msg = (
                f"LOOP_GUARD: Maximum calls ({self.max_same_tool}) to '{tool_name}' reached for this turn. "
                "Synthesize your final answer from observed evidence now."
            )
            self.triggered_events.append(f"limit:{tool_name}")
            return msg

        # Detect A-B-A-B alternating oscillation
        if (
            len(self._recent) >= 3
            and self._recent[-1] != sig
            and self._recent[-2] == sig
            and self._recent[-3] == self._recent[-1]
        ):
            msg = (
                f"LOOP_GUARD: Alternating oscillation detected on '{tool_name}'. "
                "Stop calling tools and produce your concise final answer now."
            )
            self.triggered_events.append(f"oscillation:{tool_name}")
            return msg

        self._signature_counts[sig] = prev_identical + 1
        self._tool_counts[tool_name] = prev_tool_count + 1
        self._recent.append(sig)
        return None


@dataclass
class PlannerRunResult:
    """Structured output from PydanticOperatorPlanner including observed read-only tool evidence."""

    plan: ProposedTaskPlan
    executed_read_tools: Dict[str, Any] = field(default_factory=dict)
    model_used: str = DEFAULT_OLLAMA_PLANNER_MODEL
    deferred_approvals_count: int = 0
    loop_guard_events: List[str] = field(default_factory=list)


class PydanticOperatorPlanner:
    """
    Native tool-calling Operator planner powered by PydanticAI + local Ollama,
    with native DeferredToolRequests HITL gating, LoopDetector, and bounded session memory.
    """

    def __init__(
        self,
        *,
        tool_registry: ToolRegistry,
        ollama_url: str = "http://127.0.0.1:11434",
        model_name: Optional[str] = None,
        deep_model_name: Optional[str] = None,
        enable_dual_routing: bool = True,
        model_override: Optional[Any] = None,
        max_tool_requests: int = 6,
        toolsets: Optional[List[Any]] = None,
    ):
        self.tool_registry = tool_registry
        self.ollama_v1_url = _normalize_ollama_v1_url(ollama_url)
        self.model_name = _resolve_planner_model_name(model_name)
        self.deep_model_name = (deep_model_name or DEFAULT_DEEP_PLANNER_MODEL).strip()
        self.enable_dual_routing = enable_dual_routing
        self._model_override = model_override
        self.max_tool_requests = max(2, int(max_tool_requests))
        self._toolsets: List[Any] = list(toolsets or [])
        self._session_history: "OrderedDict[str, List[ModelMessage]]" = OrderedDict()

    def select_model_name(
        self,
        instruction: str,
        raw_instruction: Optional[str] = None,
        force_tier: Optional[str] = None,
    ) -> str:
        if force_tier == "fast":
            return self.model_name
        if force_tier == "deep" and self.deep_model_name:
            return self.deep_model_name
        if self.enable_dual_routing and self.deep_model_name and should_use_deep_model(instruction, raw_instruction):
            return self.deep_model_name
        return self.model_name

    def _build_model(self, selected_model: Optional[str] = None) -> Any:
        if self._model_override is not None:
            return self._model_override
        provider = OllamaProvider(base_url=self.ollama_v1_url)
        return OpenAIChatModel(model_name=selected_model or self.model_name, provider=provider)

    def _get_session_history(self, session_id: Optional[str]) -> Optional[List[ModelMessage]]:
        if not session_id:
            return None
        hist = self._session_history.get(session_id)
        if hist:
            self._session_history.move_to_end(session_id)
            return list(hist)
        return None

    def _save_session_history(
        self, session_id: Optional[str], all_messages: List[ModelMessage]
    ) -> None:
        if not session_id:
            return
        trimmed = _trim_history_at_user_boundary(all_messages, _MAX_SESSION_MESSAGES)
        if not trimmed:
            return
        self._session_history[session_id] = trimmed
        self._session_history.move_to_end(session_id)
        while len(self._session_history) > _MAX_SESSION_BUCKETS:
            self._session_history.popitem(last=False)

    def clear_session_history(self, session_id: str) -> None:
        self._session_history.pop(session_id, None)

    def _is_read_only_tool(self, tool_name: str) -> bool:
        tool = self.tool_registry.get_tool(tool_name)
        if tool is None:
            return False
        contract = tool.contract
        return (
            not contract.requires_human_approval
            and contract.risk_level == RiskLevel.LOW
        )

    def _execute_read_tool_sync(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        executed_log: Dict[str, Any],
        loop_detector: ToolLoopDetector,
    ) -> str:
        clean_args = _strip_reserved_fields(arguments)
        loop_msg = loop_detector.check_and_record(tool_name, clean_args)
        if loop_msg is not None:
            return _truncate_json({"success": False, "loop_guard": True, "message": loop_msg})

        if not self._is_read_only_tool(tool_name):
            return _truncate_json(
                {
                    "success": False,
                    "error": f"Tool '{tool_name}' is not a registered LOW-risk read-only tool.",
                }
            )
        result = self.tool_registry.execute_tool(tool_name, **clean_args)
        entry_key = f"pydantic_{len(executed_log) + 1}_{tool_name}"
        payload = {
            "tool_name": tool_name,
            "arguments": clean_args,
            "success": result.success,
            "evidence": result.evidence,
            "data": result.data,
            "error_message": result.error_message,
        }
        executed_log[entry_key] = payload
        return _truncate_json(payload)

    @staticmethod
    def _extract_deferred_steps(deferred: DeferredToolRequests) -> List[ProposedActionStep]:
        steps: List[ProposedActionStep] = []
        for call in getattr(deferred, "approvals", []) or []:
            if hasattr(call, "args_as_dict"):
                raw_args = call.args_as_dict()
            elif isinstance(getattr(call, "args", None), dict):
                raw_args = dict(call.args)
            else:
                raw_args = {}
            clean_args = _strip_reserved_fields(raw_args)
            rationale = str(
                clean_args.pop("rationale", "")
                or f"Gated action '{call.tool_name}' halted by PydanticAI DeferredToolRequests for PolicyGate approval."
            )
            if call.tool_name == "sandbox_apply_patch" and "expected_patch_sha256" not in clean_args:
                clean_args["expected_patch_sha256"] = "AUTO_FROM_PROPOSAL"
            steps.append(
                ProposedActionStep(
                    tool_name=call.tool_name,
                    arguments=clean_args,
                    rationale=rationale,
                )
            )
        return steps

    async def plan(
        self,
        *,
        instruction: str,
        raw_instruction: Optional[str],
        observation: ObservationSnapshot,
        understanding: KnowledgeUnderstanding,
        session_id: Optional[str] = None,
        force_tier: Optional[str] = None,
    ) -> PlannerRunResult:
        primary_instruction = (raw_instruction or instruction).strip()
        combined_guard_text = f"{raw_instruction or ''}\n{instruction}".strip()

        blocked_reason = check_policy_guard(combined_guard_text)
        if blocked_reason is not None:
            return PlannerRunResult(
                plan=ProposedTaskPlan(
                    summary=(
                        "Request blocked by AZARK OS deterministic security boundary: "
                        f"{blocked_reason}"
                    ),
                    root_cause_hypotheses=[blocked_reason],
                    proposed_steps=[],
                    verification_notes="Blocked deterministically by fail-closed policy guard before LLM planning.",
                    suggest_boost=False,
                    boost_reason=None,
                ),
                executed_read_tools={},
                model_used=self.model_name,
            )

        executed_log: Dict[str, Any] = {}
        loop_detector = ToolLoopDetector()
        registered = set(self.tool_registry.list_tools())

        # English-native execution: the user instruction is passed through
        # verbatim (no automated translation/rewrite layer); the system
        # prompt below always enforces concise deterministic English output
        # and English tool-call arguments.
        effective_instruction = primary_instruction
        lang_rule = (
            "Respond in clear, simple technical English (CEFR B2 level) with rich, useful facts:\n"
            "- Start directly with a 1-sentence core answer (no filler like 'The provided snippet seems to be...').\n"
            "- Use short, active sentences and everyday verbs (reads, checks, blocks, saves, runs). Avoid rare or academic words.\n"
            "- Organize details into 2 to 4 concise bullet points with **bold labels** (e.g., **Core role**, **Safety**, **Key symbols**).\n"
            "- Keep exact file paths, function/class names, and observed values. Never repeat the same summary twice.\n"
            "- Use English for all tool names and tool arguments (keys and string values); preserve file paths, identifiers, and code exactly as observed."
        )

        system_prompt = (
            "You are AZARK OS Local Operator (running privately on Fedora with Ollama).\n"
            f"{lang_rule}\n"
            "RULES:\n"
            "1. For conversational greetings or questions already answered by the provided Git/Workspace/Knowledge context, answer directly without calling unnecessary tools.\n"
            "2. Call read-only tools ONLY when you need real repository files, directory trees, offline Kiwix documentation, dataset profiles, or pytest results.\n"
            "3. Never fabricate file contents, git state, test outputs, or guesses about what unread files do. If you only listed filenames, report only the observed names (or call sandbox_read_file first).\n"
            "4. For mutating actions (patching files or running ML experiments), call the corresponding gated tool once; execution halts automatically for PolicyGate human owner approval.\n"
            "5. Never repeat identical tool calls, never ask to bypass PolicyGate, never expose secrets/.env, and never output raw JSON envelopes."
        )

        agent_kwargs: Dict[str, Any] = {
            "output_type": [str, DeferredToolRequests],
            "system_prompt": system_prompt,
        }
        if self._toolsets:
            agent_kwargs["toolsets"] = list(self._toolsets)
        if self._model_override is None:
            agent_kwargs["model_settings"] = {
                "temperature": 0.2,
                "max_tokens": 4096,
            }

        fast_model_name = self.model_name
        if self._model_override is None:
            fast_model_name = await resolve_available_fast_model(
                self.ollama_v1_url.removesuffix("/v1"),
                self.model_name,
            )
        active_model_name = self.select_model_name(instruction, raw_instruction, force_tier=force_tier)
        if active_model_name == self.model_name:
            active_model_name = fast_model_name
        agent = Agent(self._build_model(active_model_name), **agent_kwargs)

        if "git_status_inspect" in registered:
            @agent.tool_plain
            async def git_status_inspect() -> str:
                """Inspect current Git branch, HEAD commit, and modified/untracked files in the repository."""
                return await asyncio.to_thread(
                    self._execute_read_tool_sync,
                    "git_status_inspect",
                    {},
                    executed_log,
                    loop_detector,
                )

        if "workspace_list_files" in registered:
            @agent.tool_plain
            async def workspace_list_files(subpath: str = "") -> str:
                """List files and subdirectories inside the AZARK workspace. Pass relative subpath or empty string for root."""
                clean_sub = subpath.strip().lstrip("/")
                args = {"subpath": clean_sub} if clean_sub else {}
                return await asyncio.to_thread(
                    self._execute_read_tool_sync,
                    "workspace_list_files",
                    args,
                    executed_log,
                    loop_detector,
                )

        if "sandbox_read_file" in registered:
            @agent.tool_plain
            async def sandbox_read_file(
                file_path: str, start_line: int = 1, end_line: int = 120
            ) -> str:
                """Read bounded line ranges from a workspace file (relative path, e.g. 'api/server.py')."""
                return await asyncio.to_thread(
                    self._execute_read_tool_sync,
                    "sandbox_read_file",
                    {
                        "file_path": file_path.strip().lstrip("/"),
                        "start_line": max(1, int(start_line)),
                        "end_line": max(1, int(end_line)),
                    },
                    executed_log,
                    loop_detector,
                )

        if "kiwix_search" in registered:
            @agent.tool_plain
            async def kiwix_search(
                query: str, archive_filter: str = "", limit: int = 6
            ) -> str:
                """Search local offline Kiwix/DevDocs ZIM documentation archives for a technical concept or symbol."""
                args: Dict[str, Any] = {"query": query, "limit": max(1, min(int(limit), 10))}
                if archive_filter.strip():
                    args["archive_filter"] = archive_filter.strip()
                return await asyncio.to_thread(
                    self._execute_read_tool_sync,
                    "kiwix_search",
                    args,
                    executed_log,
                    loop_detector,
                )

        if "bounded_pytest_run" in registered:
            @agent.tool_plain
            async def bounded_pytest_run(target_path: str) -> str:
                """Run targeted pytest suite inside the repository (e.g. 'tests/core/test_operator_lite_mvp.py')."""
                return await asyncio.to_thread(
                    self._execute_read_tool_sync,
                    "bounded_pytest_run",
                    {"target_path": target_path},
                    executed_log,
                    loop_detector,
                )

        if "atlas_profile_dataset" in registered:
            @agent.tool_plain
            async def atlas_profile_dataset(
                dataset_path: str, target_column: str = ""
            ) -> str:
                """Profile a tabular dataset CSV/Parquet file for ATLAS ML experiments."""
                args: Dict[str, Any] = {"dataset_path": dataset_path}
                if target_column.strip():
                    args["target_column"] = target_column.strip()
                return await asyncio.to_thread(
                    self._execute_read_tool_sync,
                    "atlas_profile_dataset",
                    args,
                    executed_log,
                    loop_detector,
                )

        if "atlas_summarize_artifact" in registered:
            @agent.tool_plain
            async def atlas_summarize_artifact(experiment_id: str) -> str:
                """Summarize a completed ATLAS ML experiment artifact by experiment_id."""
                return await asyncio.to_thread(
                    self._execute_read_tool_sync,
                    "atlas_summarize_artifact",
                    {"experiment_id": experiment_id},
                    executed_log,
                    loop_detector,
                )

        # Native HITL gated tools: PydanticAI halts execution immediately and returns DeferredToolRequests.
        if "sandbox_propose_patch" in registered:
            @agent.tool_plain(requires_approval=True)
            async def sandbox_propose_patch(
                file_path: str,
                expected_original: str,
                replacement_content: str,
                rationale: str = "Propose safe sandbox patch",
            ) -> str:
                """Propose a patch for a workspace file (requires PolicyGate review)."""
                raise RuntimeError("FAIL-CLOSED: sandbox_propose_patch must never execute directly inside planner.")

        if "sandbox_apply_patch" in registered:
            @agent.tool_plain(requires_approval=True)
            async def sandbox_apply_patch(
                file_path: str,
                expected_original: str,
                replacement_content: str,
                expected_patch_sha256: str = "AUTO_FROM_PROPOSAL",
                rationale: str = "Apply verified sandbox patch",
            ) -> str:
                """Apply a file modification patch (requires explicit PolicyGate human owner approval)."""
                raise RuntimeError("FAIL-CLOSED: sandbox_apply_patch must never execute directly inside planner.")

        if "atlas_run_experiment" in registered:
            @agent.tool_plain(requires_approval=True)
            async def atlas_run_experiment(
                dataset_path: str,
                target_column: str,
                problem_type: str = "auto",
                time_limit_seconds: int = 60,
                rationale: str = "Run ATLAS AutoML experiment",
            ) -> str:
                """Run an ATLAS tabular ML training experiment (requires PolicyGate human owner approval)."""
                raise RuntimeError("FAIL-CLOSED: atlas_run_experiment must never execute directly inside planner.")

        ws_entries = (observation.workspace_listing or {}).get("entries", [])[:50]
        grounded_block = (
            understanding.synthesis[:1600]
            if understanding.retrieval_status == "grounded" and understanding.synthesis
            else "None"
        )
        user_prompt = (
            f"User Instruction: {effective_instruction}\n"
            f"Grounded Knowledge Context:\n{grounded_block}\n"
            f"Current Git Snapshot: {_truncate_json(observation.git_status, 800)}\n"
            f"Workspace Root Preview: {_truncate_json(ws_entries, 1000)}"
        )

        prior_history = self._get_session_history(session_id)
        try:
            run_result = await agent.run(
                user_prompt,
                message_history=prior_history,
                usage_limits=UsageLimits(request_limit=self.max_tool_requests),
            )
        except Exception as deep_exc:
            if active_model_name != fast_model_name and self._model_override is None:
                logger.warning(
                    "Deep model '%s' failed (%s); falling back to fast model '%s'.",
                    active_model_name,
                    deep_exc,
                    fast_model_name,
                )
                active_model_name = fast_model_name
                run_result = await agent.run(
                    user_prompt,
                    model=self._build_model(active_model_name),
                    message_history=prior_history,
                    usage_limits=UsageLimits(request_limit=self.max_tool_requests),
                )
            else:
                raise

        queued_steps: List[ProposedActionStep] = []
        if isinstance(run_result.output, DeferredToolRequests):
            queued_steps = self._extract_deferred_steps(run_result.output)
            tool_list_str = ", ".join(s.tool_name for s in queued_steps) or "gated_action"
            final_summary = (
                f"Gated action(s) ({tool_list_str}) halted prior to execution and queued "
                "for explicit owner approval in PolicyGate."
            )
        else:
            final_summary = strip_think_blocks(str(run_result.output or ""))
            if not final_summary:
                final_summary = "Operational inspection completed."
            # Only persist cleanly completed turns into session message_history
            self._save_session_history(session_id, list(run_result.all_messages()))

        suggest_boost = should_use_deep_model(instruction, raw_instruction) or any(
            kw in combined_guard_text.lower() for kw in ("boost", "27b")
        )
        executed_names = [v["tool_name"] for v in executed_log.values()]
        notes = (
            f"Planned via PydanticAI ({active_model_name}); "
            f"read_tools_executed={executed_names}; "
            f"deferred_policygate_steps={[s.tool_name for s in queued_steps]}; "
            f"loop_guard_events={loop_detector.triggered_events}."
        )

        return PlannerRunResult(
            plan=ProposedTaskPlan(
                summary=final_summary,
                root_cause_hypotheses=[
                    f"Executed read-only tools: {', '.join(executed_names)}"
                    if executed_names
                    else "Answered directly from observed workspace/knowledge context."
                ],
                proposed_steps=queued_steps,
                verification_notes=notes,
                suggest_boost=suggest_boost,
                boost_reason=(
                    "Instruction requested deep multi-constraint analysis suitable for manual Operator Boost (27B)."
                    if suggest_boost
                    else None
                ),
            ),
            executed_read_tools=executed_log,
            model_used=active_model_name,
            deferred_approvals_count=len(queued_steps),
            loop_guard_events=list(loop_detector.triggered_events),
        )
