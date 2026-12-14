"""
AZARK OS — Multi-Protocol External Inference Gateway & Fail-Closed Policy Gate.

Supported protocols behind the unified InferenceAdapter boundary:
- openai_compat : OpenAI, Chabokan, OpenRouter, DeepSeek, Groq, xAI, vLLM/LiteLLM
- anthropic     : Direct Anthropic Messages API (/v1/messages)
- google_gemini : Direct Google Gemini Developer API (:generateContent / :streamGenerateContent)

Security invariants (fail-closed by default):
- Disabled unless AZARK_INFERENCE_MODE=explicit_cloud_allowed AND AZARK_EXTERNAL_INFERENCE_ENABLED=true.
- Never replaces AirLLM/Ollama and never silently falls back between local and cloud.
- Enforces HTTPS, host allowlisting, model allowlisting, Sentinel Egress profile checks
  (ISOLATED -> hard block; SENTINEL_EGRESS -> requires approved proxy), outbound secret scanning,
  and strict API-key scrubbing from logs, exceptions, URLs, and metadata.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from core.llm.providers.contracts import InferenceAdapter, InferenceRequest, InferenceResponse
from core.security.egress.audit import NetworkAuditLedger, NetworkPolicyAuditEvent
from core.security.egress.state import NetworkSecurityState
from core.security.egress.types import NetworkProfile
from core.security.redaction import REDACTED, redact_string

logger = logging.getLogger("AZARK.LLM.ExternalGateway")

SUPPORTED_EXTERNAL_PROTOCOLS = ("openai_compat", "anthropic", "google_gemini")

_OUTBOUND_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:sk-ant-[A-Za-z0-9_\-]{16,}|sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z\-_]{20,})\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]{16,}"),
    re.compile(r"(?i)\b(?:AZARK_API_KEY|AZARK_ADMIN_KEY|EDGE_AUTH_TOKEN|AZARK_LLM_[A-Z0-9_]+_API_KEY)\s*="),
)

_PROVIDER_PRESETS: Dict[str, Dict[str, Any]] = {
    "chabokan": {
        "protocol": "openai_compat",
        "base_url": "https://ai.chabokan.net/v1",
        "allowed_hosts": ("ai.chabokan.net",),
        "allowed_models": ("openai/gpt-4o-mini",),
    },
    "openai": {
        "protocol": "openai_compat",
        "base_url": "https://api.openai.com/v1",
        "allowed_hosts": ("api.openai.com",),
        "allowed_models": ("gpt-4.1-mini", "gpt-5-mini"),
    },
    "anthropic": {
        "protocol": "anthropic",
        "base_url": "https://api.anthropic.com",
        "allowed_hosts": ("api.anthropic.com",),
        "allowed_models": ("claude-sonnet-4-5", "claude-haiku-4-5"),
    },
    "google": {
        "protocol": "google_gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "allowed_hosts": ("generativelanguage.googleapis.com",),
        "allowed_models": ("gemini-2.5-flash", "gemini-2.5-pro"),
    },
    "gemini": {
        "protocol": "google_gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "allowed_hosts": ("generativelanguage.googleapis.com",),
        "allowed_models": ("gemini-2.5-flash", "gemini-2.5-pro"),
    },
    "openrouter": {
        "protocol": "openai_compat",
        "base_url": "https://openrouter.ai/api/v1",
        "allowed_hosts": ("openrouter.ai",),
        "allowed_models": ("openai/gpt-4.1-mini",),
    },
    "deepseek": {
        "protocol": "openai_compat",
        "base_url": "https://api.deepseek.com/v1",
        "allowed_hosts": ("api.deepseek.com",),
        "allowed_models": ("deepseek-chat",),
    },
    "groq": {
        "protocol": "openai_compat",
        "base_url": "https://api.groq.com/openai/v1",
        "allowed_hosts": ("api.groq.com",),
        "allowed_models": ("llama-3.3-70b-versatile",),
    },
    "xai": {
        "protocol": "openai_compat",
        "base_url": "https://api.x.ai/v1",
        "allowed_hosts": ("api.x.ai",),
        "allowed_models": ("grok-3-mini",),
    },
}


class ExternalProviderPolicyError(PermissionError):
    """Raised fail-closed when provider policy, Sentinel egress, or data policy blocks a cloud call."""


@dataclass(frozen=True)
class ExternalOpenAICompatConfig:
    """Configuration for any external inference provider (OpenAI-compat, Anthropic, or Gemini)."""

    provider_id: str = "chabokan"
    inference_mode: str = "local_only"
    enabled: bool = False
    api_key: str = ""
    base_url: str = "https://ai.chabokan.net/v1"
    allowed_hosts: Tuple[str, ...] = ("ai.chabokan.net",)
    allowed_models: Tuple[str, ...] = ("openai/gpt-4o-mini",)
    timeout_s: float = 30.0
    max_tokens: int = 2048
    sentinel_proxy_url: Optional[str] = None
    allow_sensitive_prompts: bool = False
    protocol: str = "openai_compat"
    anthropic_version: str = "2023-06-01"

    @classmethod
    def from_env(cls, provider_id: str = "chabokan") -> "ExternalOpenAICompatConfig":
        pid = (provider_id or "chabokan").strip().lower()
        preset = _PROVIDER_PRESETS.get(pid, {})
        prefix = f"AZARK_LLM_{pid.upper()}_"

        mode = os.getenv("AZARK_INFERENCE_MODE", "local_only").strip().lower()
        enabled = os.getenv("AZARK_EXTERNAL_INFERENCE_ENABLED", "false").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        api_key = os.getenv(f"{prefix}API_KEY", "").strip()

        raw_proto = os.getenv(f"{prefix}PROTOCOL")
        protocol = (preset.get("protocol", "openai_compat") if raw_proto is None else raw_proto).strip().lower()

        raw_base = os.getenv(f"{prefix}BASE_URL")
        base_url = (preset.get("base_url", "") if raw_base is None else raw_base).strip().rstrip("/")

        raw_hosts = os.getenv(f"{prefix}ALLOWED_HOSTS")
        if raw_hosts is None:
            allowed_hosts = tuple(preset.get("allowed_hosts", ()))
        else:
            allowed_hosts = tuple(h.strip().lower() for h in raw_hosts.split(",") if h.strip())

        raw_models = os.getenv(f"{prefix}MODELS")
        if raw_models is None:
            allowed_models = tuple(preset.get("allowed_models", ()))
        else:
            allowed_models = tuple(m.strip() for m in raw_models.split(",") if m.strip())

        timeout_s = float(os.getenv(f"{prefix}TIMEOUT_S", "30"))
        max_tokens = int(os.getenv(f"{prefix}MAX_TOKENS", "2048"))
        anthropic_version = os.getenv(f"{prefix}ANTHROPIC_VERSION", "2023-06-01").strip() or "2023-06-01"
        proxy_url = (
            os.getenv("AZARK_SENTINEL_PROXY_URL", "").strip()
            or os.getenv(f"{prefix}PROXY_URL", "").strip()
            or None
        )
        return cls(
            provider_id=pid,
            inference_mode=mode,
            enabled=enabled,
            api_key=api_key,
            base_url=base_url,
            allowed_hosts=allowed_hosts,
            allowed_models=allowed_models,
            timeout_s=max(1.0, min(timeout_s, 180.0)),
            max_tokens=max(16, min(max_tokens, 8192)),
            sentinel_proxy_url=proxy_url,
            protocol=protocol,
            anthropic_version=anthropic_version,
        )

    def parsed_host(self) -> Tuple[str, str]:
        parsed = urlparse(self.base_url)
        return parsed.scheme.lower(), (parsed.hostname or "").lower()


class ProviderPolicyGate:
    """Authoritative fail-closed policy gate for outbound cloud inference across all protocols."""

    def __init__(self, config: ExternalOpenAICompatConfig):
        self.config = config

    def _emit_audit(self, profile: NetworkProfile, host: str, allowed: bool, reason: str) -> None:
        try:
            authorized = profile if allowed else NetworkProfile.ISOLATED
            effective_mode = (
                "blocked"
                if not allowed
                else ("proxy" if profile == NetworkProfile.SENTINEL_EGRESS else "direct")
            )
            NetworkAuditLedger.record(
                NetworkPolicyAuditEvent(
                    session_id=f"llm_gateway:{self.config.provider_id}",
                    task_id=f"llm_egress:{self.config.provider_id}",
                    requested_profile=profile,
                    authorized_profile=authorized,
                    effective_network_mode=effective_mode,
                    decision_source="ProviderPolicyGate",
                    reason=f"{'ALLOWED' if allowed else 'BLOCKED'} | {host}: {reason}",
                    is_unrestricted=bool(allowed and profile == NetworkProfile.OPEN_BRIDGE),
                    injected_destinations_count=1 if allowed else 0,
                )
            )
        except Exception as exc:
            logger.warning("Failed to record LLM egress audit event: %s", exc)

    @staticmethod
    def _collect_strings(obj: Any, out: List[str], depth: int = 0) -> None:
        if depth > 12 or obj is None:
            return
        if isinstance(obj, str):
            out.append(obj)
        elif isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(k, str):
                    out.append(k)
                ProviderPolicyGate._collect_strings(v, out, depth + 1)
        elif isinstance(obj, (list, tuple)):
            for item in obj:
                ProviderPolicyGate._collect_strings(item, out, depth + 1)

    @staticmethod
    def _flatten_outbound_text(
        prompt: str,
        system_prompt: Optional[str],
        messages: Optional[List[Dict[str, Any]]],
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        parts: List[str] = [system_prompt or "", prompt or ""]
        ProviderPolicyGate._collect_strings(messages, parts)
        ProviderPolicyGate._collect_strings(tools, parts)
        return "\n".join(parts)

    def validate_call(
        self,
        *,
        model: str,
        prompt: str,
        system_prompt: Optional[str] = None,
        messages: Optional[List[Dict[str, Any]]] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        network_profile: Optional[NetworkProfile] = None,
    ) -> Dict[str, Any]:
        profile = network_profile or NetworkSecurityState.get_effective_profile()
        scheme, host = self.config.parsed_host()

        if self.config.protocol not in SUPPORTED_EXTERNAL_PROTOCOLS:
            self._emit_audit(profile, host or "unknown", False, f"unsupported protocol '{self.config.protocol}'")
            raise ExternalProviderPolicyError(
                f"Unsupported external protocol '{self.config.protocol}' for provider '{self.config.provider_id}'."
            )

        if not self.config.enabled or self.config.inference_mode != "explicit_cloud_allowed":
            self._emit_audit(profile, host or "unknown", False, "external inference disabled or local_only")
            raise ExternalProviderPolicyError(
                f"External provider '{self.config.provider_id}' is disabled "
                f"(AZARK_INFERENCE_MODE={self.config.inference_mode}, "
                f"AZARK_EXTERNAL_INFERENCE_ENABLED={self.config.enabled})."
            )

        if not self.config.api_key:
            self._emit_audit(profile, host or "unknown", False, "missing vendor API key")
            raise ExternalProviderPolicyError(
                f"External provider '{self.config.provider_id}' API key is not configured."
            )

        if scheme != "https" or not host:
            self._emit_audit(profile, host or "invalid", False, "HTTPS required for external provider")
            raise ExternalProviderPolicyError(
                f"External provider '{self.config.provider_id}' requires an HTTPS base URL."
            )

        if host not in self.config.allowed_hosts:
            self._emit_audit(profile, host, False, "host not in provider allowlist")
            raise ExternalProviderPolicyError(
                f"Destination host '{host}' is not in allowed hosts {self.config.allowed_hosts}."
            )

        if profile == NetworkProfile.ISOLATED:
            self._emit_audit(profile, host, False, "blocked under Sentinel ISOLATED profile")
            raise ExternalProviderPolicyError(
                "External cloud inference blocked by Sentinel network profile 'ISOLATED'."
            )

        proxy_url: Optional[str] = None
        if profile == NetworkProfile.SENTINEL_EGRESS:
            if not self.config.sentinel_proxy_url:
                self._emit_audit(profile, host, False, "SENTINEL_EGRESS requires mediated proxy URL")
                raise ExternalProviderPolicyError(
                    "Sentinel profile 'SENTINEL_EGRESS' requires AZARK_SENTINEL_PROXY_URL for external inference."
                )
            proxy_url = self.config.sentinel_proxy_url

        if model not in self.config.allowed_models:
            self._emit_audit(profile, host, False, f"model '{model}' not allowlisted")
            raise ExternalProviderPolicyError(
                f"Model '{model}' is not in allowlisted models for provider '{self.config.provider_id}'."
            )

        if not self.config.allow_sensitive_prompts:
            combined = self._flatten_outbound_text(prompt, system_prompt, messages, tools)
            if self.config.api_key and self.config.api_key in combined:
                self._emit_audit(profile, host, False, "blocked vendor secret in outbound prompt")
                raise ExternalProviderPolicyError(
                    "Outbound cloud prompt blocked by data policy: contains configured vendor secret."
                )
            for pat in _OUTBOUND_SECRET_PATTERNS:
                if pat.search(combined):
                    self._emit_audit(profile, host, False, "blocked sensitive secret pattern in prompt")
                    raise ExternalProviderPolicyError(
                        "Outbound cloud prompt blocked by data policy: sensitive credential/key pattern detected."
                    )

        self._emit_audit(profile, host, True, f"authorized protocol={self.config.protocol} model={model}")
        return {
            "provider_id": self.config.provider_id,
            "protocol": self.config.protocol,
            "host": host,
            "model": model,
            "network_profile": profile.value,
            "proxy_url": proxy_url,
        }


class _BaseExternalHTTPProvider(InferenceAdapter):
    """Shared fail-closed HTTP scaffolding, secret scrubbing, and health reporting for cloud adapters."""

    def __init__(
        self,
        config: Optional[ExternalOpenAICompatConfig] = None,
        *,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.config = config or ExternalOpenAICompatConfig.from_env("chabokan")
        self.policy_gate = ProviderPolicyGate(self.config)
        self._transport = transport

    def _scrub(self, text: str) -> str:
        cleaned = redact_string(text or "", max_len=600)
        if self.config.api_key:
            cleaned = cleaned.replace(self.config.api_key, REDACTED)
        return cleaned

    def _resolve_max_tokens(self, request: InferenceRequest) -> int:
        opts = request.options or {}
        requested = int(opts.get("max_new_tokens") or opts.get("max_tokens") or self.config.max_tokens)
        return max(1, min(requested, self.config.max_tokens))

    def _resolve_timeout(self, request: InferenceRequest) -> float:
        return min(float(request.timeout or self.config.timeout_s), self.config.timeout_s)

    def _build_client(self, timeout_s: float, proxy_url: Optional[str]) -> httpx.AsyncClient:
        kwargs: Dict[str, Any] = {
            "timeout": httpx.Timeout(timeout_s, connect=min(10.0, timeout_s)),
            "follow_redirects": False,
        }
        if proxy_url:
            kwargs["proxy"] = proxy_url
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.AsyncClient(**kwargs)

    def validate_request(self, request: InferenceRequest) -> Dict[str, Any]:
        return self.policy_gate.validate_call(
            model=request.model,
            prompt=request.prompt,
            system_prompt=request.system_prompt,
            messages=request.messages,
            tools=request.tools,
        )

    async def health(self) -> Dict[str, Any]:
        scheme, host = self.config.parsed_host()
        profile = NetworkSecurityState.get_effective_profile()
        return {
            "provider": f"external:{self.config.provider_id}",
            "protocol": self.config.protocol,
            "enabled": self.config.enabled,
            "inference_mode": self.config.inference_mode,
            "api_key_configured": bool(self.config.api_key),
            "https_valid": scheme == "https",
            "host": host,
            "host_allowlisted": host in self.config.allowed_hosts,
            "allowed_models": list(self.config.allowed_models),
            "network_profile": profile.value,
            "ready": (
                self.config.protocol in SUPPORTED_EXTERNAL_PROTOCOLS
                and self.config.enabled
                and self.config.inference_mode == "explicit_cloud_allowed"
                and bool(self.config.api_key)
                and scheme == "https"
                and host in self.config.allowed_hosts
                and profile != NetworkProfile.ISOLATED
            ),
        }

    def _error_response(
        self,
        request: InferenceRequest,
        decision: Dict[str, Any],
        elapsed_ms: float,
        error: str,
        http_status: Optional[int] = None,
    ) -> InferenceResponse:
        meta: Dict[str, Any] = {
            "provider_id": self.config.provider_id,
            "protocol": self.config.protocol,
            "host": decision["host"],
            "network_profile": decision["network_profile"],
            "elapsed_ms": elapsed_ms,
            "request_id": request.request_id,
        }
        if http_status is not None:
            meta["http_status"] = http_status
        return InferenceResponse(
            text="",
            model=request.model,
            provider=f"external:{self.config.provider_id}",
            status="error",
            error=error,
            metadata=meta,
        )

    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        json_mode: bool = False,
    ) -> str:
        default_model = self.config.allowed_models[0] if self.config.allowed_models else "openai/gpt-4o-mini"
        res = await self.generate_unified(
            InferenceRequest(
                prompt=prompt,
                model=default_model,
                system_prompt=system_prompt,
                options={"temperature": temperature},
                json_mode=json_mode,
            )
        )
        if res.status != "success":
            raise RuntimeError(res.error or "External inference failed.")
        return res.text

    async def stream(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
    ) -> AsyncGenerator[str, None]:
        default_model = self.config.allowed_models[0] if self.config.allowed_models else "openai/gpt-4o-mini"
        async for token in self.stream_unified(
            InferenceRequest(
                prompt=prompt,
                model=default_model,
                system_prompt=system_prompt,
                options={"temperature": temperature},
            )
        ):
            yield token


class ExternalOpenAICompatProvider(_BaseExternalHTTPProvider):
    """OpenAI-compatible external adapter (OpenAI, Chabokan, OpenRouter, DeepSeek, Groq, xAI, vLLM)."""

    @staticmethod
    def _supports_custom_temperature(model: str) -> bool:
        leaf = (model or "").split("/", 1)[-1].strip().lower()
        return not leaf.startswith(("gpt-5", "o1", "o3", "o4"))

    def _build_messages(self, request: InferenceRequest) -> List[Dict[str, Any]]:
        if request.messages:
            msgs = [dict(m) for m in request.messages]
            if request.system_prompt and not any(m.get("role") == "system" for m in msgs):
                msgs.insert(0, {"role": "system", "content": request.system_prompt})
            return msgs
        msgs = []
        if request.system_prompt:
            msgs.append({"role": "system", "content": request.system_prompt})
        msgs.append({"role": "user", "content": request.prompt})
        return msgs

    def _build_payload(self, request: InferenceRequest, *, stream: bool) -> Dict[str, Any]:
        opts = request.options or {}
        payload: Dict[str, Any] = {
            "model": request.model,
            "messages": self._build_messages(request),
            "max_tokens": self._resolve_max_tokens(request),
        }
        if stream:
            payload["stream"] = True
        if (
            "temperature" in opts
            and opts["temperature"] is not None
            and (self._supports_custom_temperature(request.model) or opts.get("force_temperature"))
        ):
            payload["temperature"] = float(opts["temperature"])
        if request.json_mode and not stream:
            payload["response_format"] = {"type": "json_object"}
        if request.tools:
            payload["tools"] = request.tools
            payload["tool_choice"] = request.tool_choice if request.tool_choice is not None else "auto"
        return payload

    async def generate_unified(self, request: InferenceRequest) -> InferenceResponse:
        t0 = time.perf_counter()
        decision = self.validate_request(request)
        payload = self._build_payload(request, stream=False)
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self.config.base_url}/chat/completions"

        try:
            async with self._build_client(self._resolve_timeout(request), decision["proxy_url"]) as client:
                resp = await client.post(url, headers=headers, json=payload)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            if resp.status_code >= 300:
                err_msg = self._scrub(f"HTTP {resp.status_code} from {decision['host']}: {resp.text[:300]}")
                logger.warning("External provider '%s' failed (%s) in %.1fms", self.config.provider_id, resp.status_code, elapsed_ms)
                return self._error_response(request, decision, elapsed_ms, err_msg, http_status=resp.status_code)

            data = resp.json()
            choices = data.get("choices") or []
            content = ""
            tool_calls: List[Dict[str, Any]] = []
            finish_reason = None
            if choices:
                msg = choices[0].get("message") or {}
                content = str(msg.get("content") or "")
                tool_calls = list(msg.get("tool_calls") or [])
                finish_reason = choices[0].get("finish_reason")
            usage = data.get("usage") or {}

            logger.info(
                "External inference ok | provider=%s protocol=openai_compat host=%s model=%s profile=%s elapsed_ms=%.1f",
                self.config.provider_id,
                decision["host"],
                request.model,
                decision["network_profile"],
                elapsed_ms,
            )
            return InferenceResponse(
                text=content,
                model=str(data.get("model") or request.model),
                provider=f"external:{self.config.provider_id}",
                status="success",
                tool_calls=tool_calls,
                finish_reason=finish_reason,
                usage=usage,
                metadata={
                    "provider_id": self.config.provider_id,
                    "protocol": self.config.protocol,
                    "host": decision["host"],
                    "network_profile": decision["network_profile"],
                    "elapsed_ms": elapsed_ms,
                    "finish_reason": finish_reason,
                    "usage": usage,
                    "tool_calls": tool_calls,
                    "request_id": request.request_id,
                },
            )
        except ExternalProviderPolicyError:
            raise
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            safe_err = self._scrub(f"{type(exc).__name__}: {exc}")
            logger.warning("External provider '%s' transport error in %.1fms: %s", self.config.provider_id, elapsed_ms, safe_err)
            return self._error_response(request, decision, elapsed_ms, safe_err)

    async def stream_unified(self, request: InferenceRequest) -> AsyncGenerator[str, None]:
        decision = self.validate_request(request)
        payload = self._build_payload(request, stream=True)
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self.config.base_url}/chat/completions"

        async with self._build_client(self._resolve_timeout(request), decision["proxy_url"]) as client:
            async with client.stream("POST", url, headers=headers, json=payload) as resp:
                if resp.status_code >= 300:
                    body = await resp.aread()
                    raise RuntimeError(
                        self._scrub(f"HTTP {resp.status_code} from {decision['host']}: {body.decode('utf-8', 'replace')[:300]}")
                    )
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw or raw == "[DONE]":
                        break
                    try:
                        chunk = json.loads(raw)
                        delta = ((chunk.get("choices") or [{}])[0].get("delta") or {}).get("content")
                        if delta:
                            yield str(delta)
                    except json.JSONDecodeError:
                        continue


class ExternalAnthropicProvider(_BaseExternalHTTPProvider):
    """Native Anthropic Messages API adapter (/v1/messages) behind ProviderPolicyGate."""

    def _endpoint_url(self) -> str:
        base = self.config.base_url.rstrip("/")
        return f"{base}/messages" if base.endswith("/v1") else f"{base}/v1/messages"

    def _headers(self) -> Dict[str, str]:
        return {
            "x-api-key": self.config.api_key,
            "anthropic-version": self.config.anthropic_version,
            "content-type": "application/json",
        }

    @staticmethod
    def _convert_tools(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        converted: List[Dict[str, Any]] = []
        for tool in tools:
            if tool.get("type") == "function" and isinstance(tool.get("function"), dict):
                fn = tool["function"]
                converted.append(
                    {
                        "name": fn.get("name", ""),
                        "description": fn.get("description", ""),
                        "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
                    }
                )
            elif "name" in tool and "input_schema" in tool:
                converted.append(tool)
        return converted

    def _build_payload(self, request: InferenceRequest, *, stream: bool) -> Dict[str, Any]:
        opts = request.options or {}
        system_parts: List[str] = []
        if request.system_prompt:
            system_parts.append(request.system_prompt)
        if request.json_mode:
            system_parts.append("Return strictly valid JSON only with no markdown fences or extra commentary.")

        messages: List[Dict[str, Any]] = []
        if request.messages:
            for msg in request.messages:
                role = str(msg.get("role") or "user").lower()
                content = msg.get("content") or ""
                if role == "system":
                    if isinstance(content, str) and content.strip():
                        system_parts.append(content)
                elif role == "tool":
                    messages.append(
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": str(msg.get("tool_call_id") or "tool_call"),
                                    "content": str(content),
                                }
                            ],
                        }
                    )
                else:
                    messages.append({"role": "assistant" if role == "assistant" else "user", "content": content})
        else:
            messages.append({"role": "user", "content": request.prompt})

        payload: Dict[str, Any] = {
            "model": request.model,
            "max_tokens": self._resolve_max_tokens(request),
            "messages": messages,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        if "temperature" in opts and opts["temperature"] is not None:
            payload["temperature"] = float(opts["temperature"])
        if request.tools:
            payload["tools"] = self._convert_tools(request.tools)
        if stream:
            payload["stream"] = True
        return payload

    async def generate_unified(self, request: InferenceRequest) -> InferenceResponse:
        t0 = time.perf_counter()
        decision = self.validate_request(request)
        payload = self._build_payload(request, stream=False)

        try:
            async with self._build_client(self._resolve_timeout(request), decision["proxy_url"]) as client:
                resp = await client.post(self._endpoint_url(), headers=self._headers(), json=payload)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            if resp.status_code >= 300:
                err_msg = self._scrub(f"HTTP {resp.status_code} from {decision['host']}: {resp.text[:300]}")
                return self._error_response(request, decision, elapsed_ms, err_msg, http_status=resp.status_code)

            data = resp.json()
            text_chunks: List[str] = []
            tool_calls: List[Dict[str, Any]] = []
            for block in data.get("content") or []:
                btype = block.get("type")
                if btype == "text" and block.get("text"):
                    text_chunks.append(str(block["text"]))
                elif btype == "tool_use":
                    tool_calls.append(
                        {
                            "id": str(block.get("id") or ""),
                            "type": "function",
                            "function": {
                                "name": str(block.get("name") or ""),
                                "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False),
                            },
                        }
                    )

            raw_usage = data.get("usage") or {}
            prompt_tokens = int(raw_usage.get("input_tokens") or 0)
            completion_tokens = int(raw_usage.get("output_tokens") or 0)
            usage = {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
                **raw_usage,
            }
            finish_reason = data.get("stop_reason")

            return InferenceResponse(
                text="".join(text_chunks),
                model=str(data.get("model") or request.model),
                provider=f"external:{self.config.provider_id}",
                status="success",
                tool_calls=tool_calls,
                finish_reason=finish_reason,
                usage=usage,
                metadata={
                    "provider_id": self.config.provider_id,
                    "protocol": self.config.protocol,
                    "host": decision["host"],
                    "network_profile": decision["network_profile"],
                    "elapsed_ms": elapsed_ms,
                    "finish_reason": finish_reason,
                    "usage": usage,
                    "tool_calls": tool_calls,
                    "request_id": request.request_id,
                },
            )
        except ExternalProviderPolicyError:
            raise
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return self._error_response(request, decision, elapsed_ms, self._scrub(f"{type(exc).__name__}: {exc}"))

    async def stream_unified(self, request: InferenceRequest) -> AsyncGenerator[str, None]:
        decision = self.validate_request(request)
        payload = self._build_payload(request, stream=True)

        async with self._build_client(self._resolve_timeout(request), decision["proxy_url"]) as client:
            async with client.stream("POST", self._endpoint_url(), headers=self._headers(), json=payload) as resp:
                if resp.status_code >= 300:
                    body = await resp.aread()
                    raise RuntimeError(
                        self._scrub(f"HTTP {resp.status_code} from {decision['host']}: {body.decode('utf-8', 'replace')[:300]}")
                    )
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw or raw == "[DONE]":
                        continue
                    try:
                        event = json.loads(raw)
                        if event.get("type") == "content_block_delta":
                            delta = event.get("delta") or {}
                            if delta.get("type") == "text_delta" and delta.get("text"):
                                yield str(delta["text"])
                    except json.JSONDecodeError:
                        continue


class ExternalGeminiProvider(_BaseExternalHTTPProvider):
    """Native Google Gemini Developer API adapter using x-goog-api-key header (never URL query key)."""

    def _endpoint_url(self, model: str, *, stream: bool) -> str:
        clean_model = (model or "").strip()
        if clean_model.startswith("models/"):
            clean_model = clean_model[len("models/"):]
        if not clean_model or any(bad in clean_model for bad in ("..", "?", "#", "&", " ")):
            raise ExternalProviderPolicyError(f"Invalid Gemini model identifier '{model}'.")
        action = "streamGenerateContent?alt=sse" if stream else "generateContent"
        return f"{self.config.base_url.rstrip('/')}/models/{clean_model}:{action}"

    def _headers(self) -> Dict[str, str]:
        return {
            "x-goog-api-key": self.config.api_key,
            "Content-Type": "application/json",
        }

    @staticmethod
    def _convert_tools(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        declarations: List[Dict[str, Any]] = []
        for tool in tools:
            if tool.get("type") == "function" and isinstance(tool.get("function"), dict):
                fn = tool["function"]
                decl: Dict[str, Any] = {
                    "name": fn.get("name", ""),
                    "description": fn.get("description", ""),
                }
                if fn.get("parameters"):
                    decl["parameters"] = fn["parameters"]
                declarations.append(decl)
        return [{"functionDeclarations": declarations}] if declarations else []

    def _build_payload(self, request: InferenceRequest) -> Dict[str, Any]:
        opts = request.options or {}
        system_parts: List[str] = []
        if request.system_prompt:
            system_parts.append(request.system_prompt)

        contents: List[Dict[str, Any]] = []
        if request.messages:
            for msg in request.messages:
                role = str(msg.get("role") or "user").lower()
                text = str(msg.get("content") or "")
                if role == "system":
                    if text.strip():
                        system_parts.append(text)
                else:
                    gemini_role = "model" if role == "assistant" else "user"
                    contents.append({"role": gemini_role, "parts": [{"text": text}]})
        else:
            contents.append({"role": "user", "parts": [{"text": request.prompt}]})

        gen_cfg: Dict[str, Any] = {"maxOutputTokens": self._resolve_max_tokens(request)}
        if "temperature" in opts and opts["temperature"] is not None:
            gen_cfg["temperature"] = float(opts["temperature"])
        if request.json_mode:
            gen_cfg["responseMimeType"] = "application/json"

        payload: Dict[str, Any] = {
            "contents": contents,
            "generationConfig": gen_cfg,
        }
        if system_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
        if request.tools:
            converted = self._convert_tools(request.tools)
            if converted:
                payload["tools"] = converted
        return payload

    async def generate_unified(self, request: InferenceRequest) -> InferenceResponse:
        t0 = time.perf_counter()
        decision = self.validate_request(request)
        payload = self._build_payload(request)
        url = self._endpoint_url(request.model, stream=False)

        try:
            async with self._build_client(self._resolve_timeout(request), decision["proxy_url"]) as client:
                resp = await client.post(url, headers=self._headers(), json=payload)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            if resp.status_code >= 300:
                err_msg = self._scrub(f"HTTP {resp.status_code} from {decision['host']}: {resp.text[:300]}")
                return self._error_response(request, decision, elapsed_ms, err_msg, http_status=resp.status_code)

            data = resp.json()
            candidates = data.get("candidates") or []
            text_chunks: List[str] = []
            tool_calls: List[Dict[str, Any]] = []
            finish_reason = None
            if candidates:
                cand = candidates[0]
                finish_reason = cand.get("finishReason")
                parts = (cand.get("content") or {}).get("parts") or []
                for idx, part in enumerate(parts):
                    if part.get("text"):
                        text_chunks.append(str(part["text"]))
                    if isinstance(part.get("functionCall"), dict):
                        fc = part["functionCall"]
                        tool_calls.append(
                            {
                                "id": f"gemini_call_{idx}",
                                "type": "function",
                                "function": {
                                    "name": str(fc.get("name") or ""),
                                    "arguments": json.dumps(fc.get("args") or {}, ensure_ascii=False),
                                },
                            }
                        )

            raw_usage = data.get("usageMetadata") or {}
            prompt_tokens = int(raw_usage.get("promptTokenCount") or 0)
            completion_tokens = int(raw_usage.get("candidatesTokenCount") or 0)
            total_tokens = int(raw_usage.get("totalTokenCount") or (prompt_tokens + completion_tokens))
            usage = {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
                **raw_usage,
            }

            return InferenceResponse(
                text="".join(text_chunks),
                model=str(data.get("modelVersion") or request.model),
                provider=f"external:{self.config.provider_id}",
                status="success",
                tool_calls=tool_calls,
                finish_reason=finish_reason,
                usage=usage,
                metadata={
                    "provider_id": self.config.provider_id,
                    "protocol": self.config.protocol,
                    "host": decision["host"],
                    "network_profile": decision["network_profile"],
                    "elapsed_ms": elapsed_ms,
                    "finish_reason": finish_reason,
                    "usage": usage,
                    "tool_calls": tool_calls,
                    "request_id": request.request_id,
                },
            )
        except ExternalProviderPolicyError:
            raise
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return self._error_response(request, decision, elapsed_ms, self._scrub(f"{type(exc).__name__}: {exc}"))

    async def stream_unified(self, request: InferenceRequest) -> AsyncGenerator[str, None]:
        decision = self.validate_request(request)
        payload = self._build_payload(request)
        url = self._endpoint_url(request.model, stream=True)

        async with self._build_client(self._resolve_timeout(request), decision["proxy_url"]) as client:
            async with client.stream("POST", url, headers=self._headers(), json=payload) as resp:
                if resp.status_code >= 300:
                    body = await resp.aread()
                    raise RuntimeError(
                        self._scrub(f"HTTP {resp.status_code} from {decision['host']}: {body.decode('utf-8', 'replace')[:300]}")
                    )
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw or raw == "[DONE]":
                        continue
                    try:
                        chunk = json.loads(raw)
                        candidates = chunk.get("candidates") or []
                        if not candidates:
                            continue
                        parts = (candidates[0].get("content") or {}).get("parts") or []
                        for part in parts:
                            if part.get("text"):
                                yield str(part["text"])
                    except json.JSONDecodeError:
                        continue


def create_external_provider(
    config: ExternalOpenAICompatConfig,
    *,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> _BaseExternalHTTPProvider:
    """Instantiates the matching protocol adapter for the supplied provider configuration."""
    if config.protocol == "anthropic":
        return ExternalAnthropicProvider(config, transport=transport)
    if config.protocol == "google_gemini":
        return ExternalGeminiProvider(config, transport=transport)
    return ExternalOpenAICompatProvider(config, transport=transport)


def build_external_providers_from_env() -> Dict[str, _BaseExternalHTTPProvider]:
    """
    Explicitly registers external providers from environment configuration.
    Always registers 'chabokan' (fail-closed unless enabled), plus any provider listed in
    AZARK_LLM_EXTERNAL_PROVIDERS or any built-in preset whose AZARK_LLM_<ID>_API_KEY is set.
    """
    provider_ids: List[str] = ["chabokan"]

    raw_list = os.getenv("AZARK_LLM_EXTERNAL_PROVIDERS", "")
    for item in raw_list.split(","):
        pid = item.strip().lower()
        if pid and pid not in provider_ids:
            provider_ids.append(pid)

    for preset_id in _PROVIDER_PRESETS:
        if preset_id not in provider_ids and os.getenv(f"AZARK_LLM_{preset_id.upper()}_API_KEY", "").strip():
            provider_ids.append(preset_id)

    return {
        pid: create_external_provider(ExternalOpenAICompatConfig.from_env(pid))
        for pid in provider_ids
    }


def resolve_cloud_model_alias(
    requested_model: str,
    providers: Dict[str, Any],
    _depth: int = 0,
) -> Optional[Tuple[Any, str, str]]:
    """
    Resolves explicit cloud aliases such as:
      - azark-cloud-chabokan-gpt4o-mini          -> (chabokan, "openai/gpt-4o-mini", "cloud:chabokan")
      - azark-cloud-<provider>/<remote_model>    -> (provider, "<remote_model>", "cloud:<provider>")
      - azark-cloud-<role> via AZARK_CLOUD_ALIAS_<ROLE> env mapping (e.g. azark-cloud-agent)
    Returns None if requested_model is not a valid explicit cloud alias.
    """
    if _depth > 2:
        return None

    raw = (requested_model or "").strip()
    low = raw.lower()
    if not low.startswith("azark-cloud-"):
        return None

    # Backward-compatible shorthand alias
    if low == "azark-cloud-chabokan-gpt4o-mini":
        prov = providers.get("chabokan")
        if prov is not None:
            return prov, "openai/gpt-4o-mini", "cloud:chabokan"
        return None

    rest = raw[len("azark-cloud-"):]

    # Direct provider/model format: azark-cloud-anthropic/claude-sonnet-4-5
    if "/" in rest:
        provider_id, remote_model = rest.split("/", 1)
        pid = provider_id.strip().lower()
        prov = providers.get(pid)
        if prov is not None and remote_model.strip():
            return prov, remote_model.strip(), f"cloud:{pid}"
        return None

    # Curated role alias lookup: azark-cloud-agent -> AZARK_CLOUD_ALIAS_AGENT
    role_key = re.sub(r"[^A-Z0-9]+", "_", rest.upper()).strip("_")
    if role_key:
        target = os.getenv(f"AZARK_CLOUD_ALIAS_{role_key}", "").strip()
        if target:
            normalized_target = target if target.lower().startswith("azark-cloud-") else f"azark-cloud-{target}"
            return resolve_cloud_model_alias(normalized_target, providers, _depth=_depth + 1)

    return None
