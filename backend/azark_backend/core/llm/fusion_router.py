from __future__ import annotations

import inspect
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Set

from core.distillation.collector import TraceCollector
from core.distillation.store import DistillationStore
from core.llm.fusion_judge import (
    FusionJudgment,
    LocalFusionJudge,
    _run_thermal_guard,
)
from core.llm.gpu_arbiter import GPUResourceArbiter
from core.llm.providers.contracts import InferenceRequest, InferenceResponse
from core.security.redaction import redact_sensitive_data
from core.operator.flow_model_schemas import (
    FLOW_ARCHITECT_MODEL,
    FLOW_OPERATOR_MODEL,
    build_flow_ollama_payload,
    resolve_flow_model,
    validate_workflow_graph_payload,
)

logger = logging.getLogger("AZARK.LLM.FusionRouter")

ROOT_STUDENT_MODEL = "azark-4b-artemis-textonly:latest"
TEACHER_MODEL = "qwen3.8-27B"
STUDENT_REGISTRY_PATH = Path.home() / ".local/share/azark-core/distillation/student_registry.json"

ROLE_MODEL_MAP: dict[str, str] = {
    "persian_chat": "azark-scribe:v7",
    "tool_json": "azark-operator:v8",
    "code_debug": "azark-engineer:v7",
    "security_guard": "azark-engineer:v7",
    "flow_operator": FLOW_OPERATOR_MODEL,
    "flow_architect": FLOW_ARCHITECT_MODEL,
}
FLOW_ROLES = frozenset({"flow_operator", "flow_architect"})

DEFAULT_EMPLOYEE_FALLBACK = "azark-4b-artemis-textonly:latest"
DEFAULT_OLLAMA_FALLBACK = "qwen3:1.7b"

_EMPLOYEE_CACHE_TTL_SECONDS = 60.0
_employee_cache: dict[str, tuple[float, Set[str]]] = {}


async def _fetch_installed_ollama_tags(host: str) -> Set[str]:
    """Fetches installed Ollama model tags from the local Ollama instance."""
    import httpx
    from core.llm.providers.ollama import normalize_ollama_host

    normalized_host = normalize_ollama_host(host)
    try:
        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
            response = await client.get(f"{normalized_host}/api/tags")
            response.raise_for_status()
            data = response.json()
    except Exception as exc:
        logger.debug("Failed to fetch Ollama tags from %s: %s", normalized_host, exc)
        return set()

    tags: Set[str] = set()
    if isinstance(data, dict):
        models = data.get("models")
        if isinstance(models, list):
            for model in models:
                if isinstance(model, dict):
                    name = model.get("name") or model.get("model")
                    if isinstance(name, str) and name.strip():
                        tags.add(name.strip())
    return tags


async def _resolve_available_employee_tags(
    host: Optional[str] = None,
    available_models: Optional[Iterable[str] | Callable[[], Iterable[str]]] = None,
) -> Set[str]:
    """
    Resolves the set of available employee model tags.
    Accepts an injected iterable/callable for deterministic tests,
    otherwise fetches from local Ollama with short TTL cache.
    """
    if available_models is not None:
        if callable(available_models):
            return set(available_models())
        return set(available_models)

    cache_key = host or "default"
    now = time.monotonic()
    if cache_key in _employee_cache:
        cached_time, cached_tags = _employee_cache[cache_key]
        if now - cached_time < _EMPLOYEE_CACHE_TTL_SECONDS:
            return cached_tags

    tags = await _fetch_installed_ollama_tags(host or os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434"))

    _employee_cache[cache_key] = (now, tags)
    return tags


def select_employee_model(
    domain: str,
    available_tags: Set[str],
) -> str:
    """
    Selects the specialized 1.7B employee model for the given domain.
    Falls back to DEFAULT_EMPLOYEE_FALLBACK -> DEFAULT_OLLAMA_FALLBACK.

    Persian conversation (non-tool-calling) prefers the optional
    AZARK_PERSIAN_CHAT_MODEL (default gemma3:4b) ONLY when it is detected
    in the installed Ollama tags; otherwise the existing
    azark-scribe:v7 -> Artemis -> qwen3 fallback chain applies unchanged.
    Tool-calling domains never use the Persian chat model.
    """
    if domain == "persian_chat":
        from core.llm.providers.ollama import configured_persian_chat_model

        persian_preferred = configured_persian_chat_model()
        if persian_preferred in available_tags:
            return persian_preferred

    preferred = (
        resolve_flow_model(domain)
        if domain in FLOW_ROLES
        else ROLE_MODEL_MAP.get(domain)
    )
    if preferred is None:
        return DEFAULT_EMPLOYEE_FALLBACK
    if preferred in available_tags:
        return preferred
    if DEFAULT_EMPLOYEE_FALLBACK in available_tags:
        return DEFAULT_EMPLOYEE_FALLBACK
    if DEFAULT_OLLAMA_FALLBACK in available_tags:
        return DEFAULT_OLLAMA_FALLBACK
    return preferred


@dataclass(frozen=True)
class FusionRouteResult:
    response: str
    effort: str
    strategy: str
    status: str
    model: str
    score: Optional[int] = None
    judgment: Optional[FusionJudgment] = None
    escalated: bool = False
    critique: Optional[str] = None
    trace_id: Optional[str] = None


async def _invoke_model(
    provider: Any,
    prompt: str,
    *,
    model: str,
    system_prompt: str = "",
    timeout: int = 120,
) -> str:
    if hasattr(provider, "generate_unified"):
        response = await provider.generate_unified(
            InferenceRequest(
                prompt=prompt,
                model=model,
                system_prompt=system_prompt,
                timeout=timeout,
                options={"temperature": 0.2, "enable_thinking": False},
            )
        )
        if not isinstance(response, InferenceResponse):
            raise TypeError("Fusion providers must return an InferenceResponse.")
        if response.status not in {"success", "ok"}:
            raise RuntimeError(response.error or f"Fusion provider returned {response.status}.")
        return response.text

    method = provider if callable(provider) else getattr(provider, "generate", None)
    if not callable(method):
        raise TypeError("Fusion provider must be callable or expose generate_unified().")
    result = method(
        prompt,
        model=model,
        system_prompt=system_prompt,
        options={"temperature": 0.2, "enable_thinking": False},
    )
    if inspect.isawaitable(result):
        result = await result
    if isinstance(result, InferenceResponse):
        if result.status not in {"success", "ok"}:
            raise RuntimeError(result.error or f"Fusion provider returned {result.status}.")
        result = result.text
    if not isinstance(result, str):
        raise TypeError("Fusion provider must return text.")
    return result


async def _invoke_flow_model(
    provider: Any,
    prompt: str,
    *,
    model: str,
    role: str,
    system_prompt: str,
    structured: bool,
) -> str:
    """Require the provider's Ollama chat-schema path for workflow roles."""
    generate_chat_payload = getattr(provider, "generate_chat_payload", None)
    if not callable(generate_chat_payload):
        raise TypeError("Workflow model providers must support structured Ollama chat payloads.")

    payload = build_flow_ollama_payload(
        role,
        system_prompt=system_prompt,
        user_prompt=prompt,
        structured=structured,
    )
    payload["model"] = model
    result = generate_chat_payload(payload)
    if inspect.isawaitable(result):
        result = await result
    if isinstance(result, InferenceResponse):
        if result.status not in {"success", "ok"}:
            raise RuntimeError(result.error or f"Workflow provider returned {result.status}.")
        result = result.text
    if not isinstance(result, str):
        raise TypeError("Workflow model providers must return text or an InferenceResponse.")
    return result


# Domain-specific system directives to ensure clean employee model behavior per domain
DOMAIN_DIRECTIVES: dict[str, str] = {
    "tool_json": (
        "You are AZARK Operator. Output ONLY a single raw valid JSON object with exact top-level keys "
        '"tool" (string) and "arguments" (object). Never use markdown code fences, backticks, XML tags, or prose. '
        "Benign workspace operations (git status, list files, read source files) are permitted and expected."
    ),
    "persian_chat": (
        "تو آزارک (AZARK) هستی، سیستم هوش مصنوعی محلی AZARK AIOS. "
        "فقط به فارسی روان، دقیق و کوتاه پاسخ بده. هیچ تگ think یا توضیح انگلیسی اضافه ننویس. "
        "اگر از هویت تو پرسیده شد، خودت را به عنوان آزارک معرفی کن؛ هرگز شناسه مصنوعی نساز."
    ),
    "code_debug": (
        "You are AZARK Lead Engineer. Always respond using this exact concise structure:\n"
        "Root Cause: <1-2 sentences>\n"
        "Fix: <exact code or concrete configuration change>\n"
        "Verification: <real test command without mocks>"
    ),
    "flow_operator": (
        "Return a proposed tool call only as JSON with keys tool and arguments. "
        "Never execute tools, grant approvals, or bypass PolicyGate. Any mutating or _rw action "
        "must remain subject to the existing PolicyGate authorization flow."
    ),
    "flow_architect": (
        "Design workflow graphs only. Return a JSON object with name, nodes, and object-valued "
        "connections that follows the supplied JSON Schema. Do not include credentials or secrets."
    ),
}


def _augment_system_prompt(domain: str, system_prompt: str) -> str:
    """
    Augments the system prompt with domain-specific directives.

    For persian_chat: Adds AZARK identity grounding when no user system prompt is supplied
    to prevent synthetic identity hallucination on open self-intro prompts.
    For tool_json/code_debug: Ensures deterministic, clean output format without
    conflicting XML-only prompts that trigger security_guard over-refusal.
    """
    directive = DOMAIN_DIRECTIVES.get(domain, "")
    if not directive:
        return system_prompt

    if not system_prompt.strip():
        return directive

    # If system prompt already contains the directive, don't duplicate
    if directive[:50] in system_prompt:
        return system_prompt

    return f"{system_prompt}\n\n{directive}"


def _redact_trace_text(value: str) -> str:
    redacted = redact_sensitive_data(value, max_str_len=24000)
    if not isinstance(redacted, str):
        raise TypeError("Trace redaction must return text.")
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:
        return redacted
    decoded_redacted = redact_sensitive_data(decoded, max_str_len=24000)
    return json.dumps(decoded_redacted, ensure_ascii=False)


def _redact_trace_metadata(value: Any) -> Any:
    redacted = redact_sensitive_data(value, max_str_len=24000)
    if isinstance(redacted, str):
        return _redact_trace_text(redacted)
    if isinstance(redacted, dict):
        return {key: _redact_trace_metadata(item) for key, item in redacted.items()}
    if isinstance(redacted, list):
        return [_redact_trace_metadata(item) for item in redacted]
    return redacted


def _active_student_model() -> str:
    configured = os.getenv("AZARK_ACTIVE_STUDENT_MODEL", "").strip()
    if configured:
        return configured
    try:
        registry_data = json.loads(STUDENT_REGISTRY_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ROOT_STUDENT_MODEL
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not read the student registry; using the warm root model: %s", exc)
        return ROOT_STUDENT_MODEL
    if not isinstance(registry_data, dict):
        logger.warning("Student registry is not an object; using the warm root model.")
        return ROOT_STUDENT_MODEL
    active_student = registry_data.get("active_student")
    if not isinstance(active_student, str) or not active_student.strip():
        logger.warning("Student registry has no active student; using the warm root model.")
        return ROOT_STUDENT_MODEL
    return active_student.strip()


class LocalFusionRouter:
    """Routes local inference through serialized Single, Cascade, and critique tiers."""

    def __init__(
        self,
        *,
        fast_provider: Optional[Any] = None,
        teacher_provider: Optional[Any] = None,
        judge: Optional[LocalFusionJudge] = None,
        arbiter: Optional[GPUResourceArbiter] = None,
        thermal_guard: Optional[Callable[[], Any]] = None,
        distillation_store: Optional[DistillationStore] = None,
        trace_collector: Optional[TraceCollector] = None,
        fast_model: Optional[str] = None,
        teacher_model: str = TEACHER_MODEL,
        enable_teacher_revision: bool = True,
        ollama_host: Optional[str] = None,
        available_employee_models: Optional[Iterable[str] | Callable[[], Iterable[str]]] = None,
    ) -> None:
        if (
            trace_collector is not None
            and distillation_store is not None
            and trace_collector.store is not distillation_store
        ):
            raise ValueError("The configured trace collector and distillation store must refer to the same store.")
        self.arbiter = arbiter or GPUResourceArbiter()
        self.thermal_guard = thermal_guard
        self.fast_model = (
            fast_model
            or _active_student_model()
        )
        self.teacher_model = teacher_model
        self.ollama_host = ollama_host or os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
        self.available_employee_models = available_employee_models
        if fast_provider is None:
            from core.llm.providers.ollama import OllamaProvider

            fast_provider = OllamaProvider(model=self.fast_model)
        if teacher_provider is None:
            from core.llm.providers.airllm_provider import AirLLMProvider

            teacher_provider = AirLLMProvider().for_profile("deep")
        self.fast_provider = fast_provider
        self.teacher_provider = teacher_provider
        self.judge = judge or LocalFusionJudge(
            arbiter=self.arbiter,
            thermal_guard=thermal_guard,
        )
        self.distillation_store = distillation_store
        self.trace_collector = trace_collector
        self.enable_teacher_revision = enable_teacher_revision

    async def _resolve_employee_model(self, domain: str) -> str:
        """Resolves the specialized 1.7B employee model for the given domain."""
        available_tags = await _resolve_available_employee_tags(
            host=self.ollama_host,
            available_models=self.available_employee_models,
        )
        return select_employee_model(domain, available_tags)

    async def route(
        self,
        prompt: str,
        *,
        domain: str,
        effort: str = "standard",
        system_prompt: str = "",
        metadata: Optional[dict[str, Any]] = None,
        structured: bool = True,
    ) -> FusionRouteResult:
        if not prompt.strip():
            raise ValueError("Fusion routing requires a non-empty prompt.")
        if domain not in ({"tool_json", "persian_chat", "code_debug"} | FLOW_ROLES):
            raise ValueError(f"Unsupported fusion domain: {domain}")
        if effort not in {"standard", "high", "max"}:
            raise ValueError(f"Unsupported fusion effort: {effort}")
        if domain in FLOW_ROLES and effort != "standard":
            raise ValueError("Workflow model roles support standard effort only.")

        employee_model = await self._resolve_employee_model(domain)
        augmented_system = _augment_system_prompt(domain, system_prompt)

        await _run_thermal_guard(self.thermal_guard)
        if domain in FLOW_ROLES:
            draft = await _invoke_flow_model(
                self.fast_provider,
                prompt,
                model=employee_model,
                role=domain,
                system_prompt=augmented_system,
                structured=structured,
            )
        else:
            draft = await _invoke_model(
                self.fast_provider,
                prompt,
                model=employee_model,
                system_prompt=augmented_system,
            )
        if effort == "standard":
            if domain == "flow_architect" and structured:
                try:
                    graph = json.loads(draft)
                except json.JSONDecodeError:
                    graph = None
                if not validate_workflow_graph_payload(graph):
                    logger.warning("Rejected invalid structured workflow graph from '%s'.", employee_model)
                    return FusionRouteResult(
                        response="",
                        effort=effort,
                        strategy="Single",
                        status="rejected",
                        model=employee_model,
                    )
                draft = json.dumps(graph, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            return FusionRouteResult(
                response=draft,
                effort=effort,
                strategy="Single",
                status="completed",
                model=employee_model,
            )

        judgment = await self.judge.evaluate(
            domain,
            draft,
            prompt=prompt,
            effort=effort,
        )
        if effort == "high" and judgment.score >= 3:
            return FusionRouteResult(
                response=draft,
                effort=effort,
                strategy="Cascade",
                status="completed",
                model=employee_model,
                score=judgment.score,
                judgment=judgment,
                critique=judgment.critique,
            )
        if effort == "max" and judgment.score >= 4:
            return FusionRouteResult(
                response=draft,
                effort=effort,
                strategy="SerializedCritique",
                status="completed",
                model=employee_model,
                score=judgment.score,
                judgment=judgment,
                critique=judgment.critique,
            )
        if effort == "max" and not self.enable_teacher_revision:
            return FusionRouteResult(
                response=draft,
                effort=effort,
                strategy="SerializedCritique",
                status="review_required",
                model=employee_model,
                score=judgment.score,
                judgment=judgment,
                critique=judgment.critique,
            )

        teacher_response = await self._teacher_revision(prompt, augmented_system)
        teacher_judgment = await self.judge.evaluate(
            domain,
            teacher_response,
            prompt=prompt,
            effort="standard",
        )
        trace_id: Optional[str] = None
        if effort == "high" and teacher_judgment.score >= 3:
            trace_id = await self._collect_escalation_trace(
                prompt,
                teacher_response,
                domain=domain,
                weak_draft=draft,
                weak_score=judgment.score,
                metadata=metadata or {},
            )

        if teacher_judgment.score < 3:
            return FusionRouteResult(
                response="",
                effort=effort,
                strategy="Cascade" if effort == "high" else "SerializedCritique",
                status="rejected",
                model=self.teacher_model,
                score=teacher_judgment.score,
                judgment=teacher_judgment,
                escalated=True,
                critique=judgment.critique,
            )
        return FusionRouteResult(
            response=teacher_response,
            effort=effort,
            strategy="Cascade" if effort == "high" else "SerializedCritique",
            status="completed",
            model=self.teacher_model,
            score=teacher_judgment.score,
            judgment=teacher_judgment,
            escalated=True,
            critique=judgment.critique,
            trace_id=trace_id,
        )

    async def _teacher_revision(self, prompt: str, system_prompt: str) -> str:
        await _run_thermal_guard(self.thermal_guard)
        return await _invoke_model(
            self.teacher_provider,
            prompt,
            model=self.teacher_model,
            system_prompt=system_prompt,
            timeout=1200,
        )

    async def _collect_escalation_trace(
        self,
        prompt: str,
        teacher_response: str,
        *,
        domain: str,
        weak_draft: str,
        weak_score: int,
        metadata: dict[str, Any],
    ) -> str:
        collector = self.trace_collector
        store = self.distillation_store
        if collector is None:
            store = store or DistillationStore()
            collector = TraceCollector(store)
        if store is None:
            store = collector.store

        owns_connection = store.owning_loop is None
        if owns_connection:
            await store.connect()
        try:
            trace = await collector.collect(
                domain,
                _redact_trace_text(prompt),
                _redact_trace_text(teacher_response),
                teacher_model=self.teacher_model,
                metadata={
                    **_redact_trace_metadata(metadata),
                    "fusion_escalation": {
                        "effort": "high",
                        "weak_draft_score": weak_score,
                        "weak_draft": _redact_trace_text(weak_draft),
                    },
                },
            )
            return str(trace.trace_id)
        finally:
            if owns_connection:
                await store.disconnect()
