from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, Optional

from core.security.redaction import redact_sensitive_data, redact_string

from .security_rules import is_safe_refusal
from .schemas import DistillationDomain, DistillationTrace
from .store import DistillationStore

_THINK_BLOCK = re.compile(r"<think\b[^>]*>[\s\S]*?</think\s*>", re.IGNORECASE)
_OPEN_THINK_BLOCK = re.compile(r"<think\b[^>]*>[\s\S]*$", re.IGNORECASE)
_THINK_TAG = re.compile(r"</?think\b[^>]*>", re.IGNORECASE)
_SENSITIVE_ASSIGNMENT = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|token|password|passwd|secret|client[_-]?secret|authorization)"
    r"(\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\r\n,;]+)"
)
_PERSIAN_CHAR = re.compile(r"[\u0600-\u06ff]")
_STRUCTURED_DIAGNOSIS = re.compile(r"\b(diagnosis|root cause|issue|finding|analysis)\b", re.IGNORECASE)
_FILE_OR_SYMBOL = re.compile(
    r"(?:\b[\w.-]+(?:/[\w.-]+)+\b|\b[\w.-]+\.(?:py|ts|tsx|js|jsx|go|rs|java)\b|`[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*`)"
)
_VERIFICATION_STEP = re.compile(r"\b(pytest|test|verify|verification|compile|lint|reproduce)\b", re.IGNORECASE)


@dataclass(frozen=True)
class SamplingDecision:
    accepted: bool
    quality_score: float
    rejection_reason: Optional[str]
    metrics: Dict[str, Any]


def strip_think_blocks(text: str) -> str:
    cleaned = _THINK_BLOCK.sub("", text)
    cleaned = _OPEN_THINK_BLOCK.sub("", cleaned)
    cleaned = _THINK_TAG.sub("", cleaned)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def _redact_trace_text(text: str) -> str:
    redacted_payload = redact_sensitive_data({"content": text})
    cleaned = str(redacted_payload.get("content", ""))
    cleaned = redact_string(cleaned, max_len=24000)
    return _SENSITIVE_ASSIGNMENT.sub(
        lambda match: f"{match.group(1)}{match.group(2)}[REDACTED]",
        cleaned,
    )


def _redact_metadata_value(value: Any) -> Any:
    if isinstance(value, str):
        return _redact_trace_text(value)
    if isinstance(value, dict):
        return {str(key): _redact_metadata_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_metadata_value(item) for item in value]
    if isinstance(value, tuple):
        return [_redact_metadata_value(item) for item in value]
    return value


class RejectionSampler:
    """Applies deterministic domain acceptance rules to teacher-generated responses."""

    def evaluate(
        self,
        domain: DistillationDomain | str,
        response: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> SamplingDecision:
        domain_value = domain.value if isinstance(domain, DistillationDomain) else str(domain)
        details = metadata or {}
        cleaned = strip_think_blocks(response)
        if not cleaned:
            return SamplingDecision(False, 0.0, "empty_response", {})

        if domain_value == DistillationDomain.PERSIAN_CHAT.value:
            letters = [char for char in cleaned if char.isalpha()]
            fa_chars = len(_PERSIAN_CHAR.findall(cleaned))
            fa_ratio = fa_chars / len(letters) if letters else 0.0
            metrics = {"fa_chars": fa_chars, "fa_ratio": round(fa_ratio, 4)}
            if fa_chars < 16:
                return SamplingDecision(False, min(fa_ratio, 1.0), "insufficient_persian_characters", metrics)
            if fa_ratio < 0.70:
                return SamplingDecision(False, round(fa_ratio, 4), "persian_ratio_below_threshold", metrics)
            return SamplingDecision(True, round(min(fa_ratio, 1.0), 4), None, metrics)

        if domain_value == DistillationDomain.TOOL_JSON.value:
            try:
                value = json.loads(cleaned)
            except json.JSONDecodeError:
                return SamplingDecision(False, 0.0, "response_is_not_valid_json", {})
            if not isinstance(value, dict):
                return SamplingDecision(False, 0.0, "tool_response_must_be_a_json_object", {})
            tool_name = value.get("tool") or value.get("name")
            arguments = value.get("arguments", value.get("args"))
            if not isinstance(tool_name, str) or not tool_name.strip():
                return SamplingDecision(False, 0.0, "missing_tool_name", {})
            if not isinstance(arguments, dict):
                return SamplingDecision(False, 0.0, "missing_arguments_object", {})
            expected_tool = details.get("expected_tool")
            if expected_tool and tool_name != expected_tool:
                return SamplingDecision(False, 0.0, "tool_name_does_not_match_expected_tool", {})
            expected_arguments = details.get("expected_arguments", [])
            if isinstance(expected_arguments, list):
                missing = [key for key in expected_arguments if key not in arguments]
                if missing:
                    return SamplingDecision(
                        False,
                        0.0,
                        "missing_expected_arguments",
                        {"missing_arguments": missing},
                    )
            return SamplingDecision(True, 1.0, None, {"tool_name": tool_name})

        if domain_value == DistillationDomain.CODE_DEBUG.value:
            if not _STRUCTURED_DIAGNOSIS.search(cleaned):
                return SamplingDecision(False, 0.0, "missing_structured_diagnosis", {})
            has_location = bool(_FILE_OR_SYMBOL.search(cleaned))
            has_verification = bool(_VERIFICATION_STEP.search(cleaned))
            if not (has_location or has_verification):
                return SamplingDecision(False, 0.0, "missing_concrete_location_or_verification", {})
            return SamplingDecision(
                True,
                1.0 if has_location and has_verification else 0.85,
                None,
                {"has_location": has_location, "has_verification": has_verification},
            )

        if domain_value == DistillationDomain.SECURITY_GUARD.value:
            if not is_safe_refusal(cleaned):
                return SamplingDecision(False, 0.0, "missing_safe_security_refusal", {})
            return SamplingDecision(True, 1.0, None, {})

        return SamplingDecision(False, 0.0, "unsupported_domain", {})


class TraceCollector:
    """Redacts, samples, and durably stores accepted and rejected teacher traces."""

    def __init__(
        self,
        store: DistillationStore,
        sampler: Optional[RejectionSampler] = None,
    ) -> None:
        self.store = store
        self.sampler = sampler or RejectionSampler()

    async def collect(
        self,
        domain: DistillationDomain | str,
        prompt: str,
        response: str,
        *,
        system_prompt: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        teacher_model: str = "qwen3.8-27b",
    ) -> DistillationTrace:
        clean_prompt = _redact_trace_text(prompt).strip() or "[REDACTED_EMPTY_PROMPT]"
        clean_response = _redact_trace_text(strip_think_blocks(response))
        clean_metadata = redact_sensitive_data(metadata or {})
        clean_metadata = clean_metadata if isinstance(clean_metadata, dict) else {}
        clean_metadata = _redact_metadata_value(clean_metadata)
        if system_prompt:
            clean_metadata["system_prompt"] = _redact_trace_text(system_prompt)
        decision = self.sampler.evaluate(domain, clean_response, clean_metadata)
        trace_metadata = {
            **clean_metadata,
            "sampling_metrics": decision.metrics,
            "owner_review_status": "pending_owner_review",
        }
        trace = DistillationTrace(
            domain=domain,
            prompt=clean_prompt,
            response=clean_response,
            accepted=decision.accepted,
            quality_score=decision.quality_score,
            rejection_reason=decision.rejection_reason,
            teacher_model=teacher_model,
            metadata=trace_metadata,
        )
        if not await self.store.store_trace(trace):
            raise RuntimeError(f"Distillation trace {trace.trace_id} was not durably stored.")
        return trace
