"""Dedicated local OpenAI-compatible adapter for the Colibri deep endpoint.

This provider talks to a local OpenAI-compatible chat-completions server
(default ``http://127.0.0.1:8088/v1``) that fronts the ``qwen3.8-27b-colibri``
model. It is intentionally isolated from the AirLLM worker path so the gateway
can fail closed (never silently fall back to the fast/1.7B or AirLLM providers).

Configuration is entirely non-secret and env-driven with safe defaults:

* ``AZARK_COLIBRI_BASE_URL``       -> ``http://127.0.0.1:8088/v1``
* ``AZARK_COLIBRI_MODEL``          -> ``qwen3.8-27b-colibri``
* ``AZARK_COLIBRI_ENABLE_THINKING`` -> ``false``

Optional bounded timeout overrides (all non-secret):

* ``AZARK_COLIBRI_CONNECT_TIMEOUT`` -> ``5.0`` seconds
* ``AZARK_COLIBRI_READ_TIMEOUT``    -> ``300.0`` seconds
* ``AZARK_COLIBRI_HEALTH_TIMEOUT``  -> ``5.0`` seconds
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, AsyncGenerator, Dict, List, Optional

import httpx

from core.llm.base import LLMProvider
from core.llm.providers.contracts import InferenceRequest, InferenceResponse
from core.llm.providers.ollama import strip_think_blocks

logger = logging.getLogger("AZARK.LLM.Colibri")

DEFAULT_BASE_URL = "http://127.0.0.1:8088/v1"
DEFAULT_MODEL = "qwen3.8-27b-colibri"
DEFAULT_CONNECT_TIMEOUT = 5.0
DEFAULT_READ_TIMEOUT = 300.0
DEFAULT_HEALTH_TIMEOUT = 5.0

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning("Ignoring non-numeric %s=%r; using default %.1f.", name, raw, default)
        return default
    return value if value > 0 else default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in _TRUE_VALUES


def colibri_base_url() -> str:
    """Returns the configured Colibri base URL (without a trailing slash)."""
    return (
        os.getenv("AZARK_COLIBRI_BASE_URL", "").strip() or DEFAULT_BASE_URL
    ).rstrip("/")


def colibri_model() -> str:
    """Returns the configured Colibri model identifier."""
    return os.getenv("AZARK_COLIBRI_MODEL", "").strip() or DEFAULT_MODEL


def derive_health_url(base_url: str) -> str:
    """Derives the upstream ``/health`` URL from an OpenAI ``/v1`` base URL."""
    cleaned = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
    if cleaned.endswith("/v1"):
        cleaned = cleaned[: -len("/v1")]
    return f"{cleaned}/health"


class ColibriProvider(LLMProvider):
    """Bounded, fail-closed OpenAI-compatible client for the Colibri deep endpoint."""

    provider_name = "colibri"

    def __init__(
        self,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        enable_thinking: Optional[bool] = None,
        connect_timeout: Optional[float] = None,
        read_timeout: Optional[float] = None,
        health_timeout: Optional[float] = None,
    ) -> None:
        self.base_url = (
            base_url.strip().rstrip("/") if isinstance(base_url, str) and base_url.strip() else colibri_base_url()
        )
        configured_model = model.strip() if isinstance(model, str) and model.strip() else colibri_model()
        self.model = configured_model or DEFAULT_MODEL
        self.enable_thinking = (
            _env_bool("AZARK_COLIBRI_ENABLE_THINKING", False)
            if enable_thinking is None
            else bool(enable_thinking)
        )
        self.connect_timeout = (
            float(connect_timeout)
            if isinstance(connect_timeout, (int, float)) and connect_timeout > 0
            else _env_float("AZARK_COLIBRI_CONNECT_TIMEOUT", DEFAULT_CONNECT_TIMEOUT)
        )
        self.read_timeout = (
            float(read_timeout)
            if isinstance(read_timeout, (int, float)) and read_timeout > 0
            else _env_float("AZARK_COLIBRI_READ_TIMEOUT", DEFAULT_READ_TIMEOUT)
        )
        self.health_timeout = (
            float(health_timeout)
            if isinstance(health_timeout, (int, float)) and health_timeout > 0
            else _env_float("AZARK_COLIBRI_HEALTH_TIMEOUT", DEFAULT_HEALTH_TIMEOUT)
        )
        self.chat_url = f"{self.base_url}/chat/completions"
        self.health_url = derive_health_url(self.base_url)

    # ------------------------------------------------------------------ helpers
    def _read_timeout_for(self, request: Optional[InferenceRequest]) -> float:
        """Bounded read timeout: honors request timeout but never exceeds configured max."""
        requested = getattr(request, "timeout", None)
        if isinstance(requested, (int, float)) and requested > 0:
            return min(float(requested), self.read_timeout)
        return self.read_timeout

    @staticmethod
    def _messages_from_request(request: InferenceRequest) -> List[Dict[str, Any]]:
        if request.messages:
            messages = [
                dict(message)
                for message in request.messages
                if isinstance(message, dict)
            ]
            if messages:
                has_system = any(
                    str(message.get("role", "")).lower() in ("system", "developer")
                    for message in messages
                )
                if request.system_prompt and not has_system:
                    messages.insert(0, {"role": "system", "content": request.system_prompt})
                return messages

        messages: List[Dict[str, Any]] = []
        if request.system_prompt:
            messages.append({"role": "system", "content": request.system_prompt})
        messages.append({"role": "user", "content": request.prompt or ""})
        return messages

    @staticmethod
    def _error_response(
        *,
        message: str,
        error_type: str,
        model: str,
        http_status: Optional[int] = None,
    ) -> InferenceResponse:
        metadata: Dict[str, Any] = {"error_type": error_type}
        if http_status is not None:
            metadata["http_status"] = http_status
        return InferenceResponse(
            text="",
            model=model,
            provider="colibri",
            status="error",
            error=message,
            metadata=metadata,
        )

    # ------------------------------------------------------------------- public
    def build_chat_payload(
        self,
        request: InferenceRequest,
        *,
        stream: bool = False,
    ) -> Dict[str, Any]:
        """Builds the OpenAI-compatible chat payload (including ``chat_template_kwargs``)."""
        options = dict(request.options or {})
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": self._messages_from_request(request),
            "stream": bool(stream),
        }

        enable_thinking = options.get("enable_thinking", self.enable_thinking)
        payload["chat_template_kwargs"] = {"enable_thinking": bool(enable_thinking)}

        temperature = options.get("temperature", 0.3)
        if isinstance(temperature, (int, float)) and not isinstance(temperature, bool):
            payload["temperature"] = float(temperature)

        max_tokens = options.get("max_tokens", options.get("max_new_tokens"))
        if isinstance(max_tokens, (int, float)) and not isinstance(max_tokens, bool) and max_tokens > 0:
            payload["max_tokens"] = int(max_tokens)

        top_p = options.get("top_p")
        if isinstance(top_p, (int, float)) and not isinstance(top_p, bool):
            payload["top_p"] = float(top_p)

        if request.json_mode and not stream:
            payload["response_format"] = {"type": "json_object"}

        return payload

    async def health(self) -> Dict[str, Any]:
        """Checks upstream ``/health`` and returns structured readiness metadata."""
        base_meta: Dict[str, Any] = {
            "provider": "colibri",
            "base_url": self.base_url,
            "health_url": self.health_url,
            "model": self.model,
        }
        timeout = httpx.Timeout(self.health_timeout, connect=self.connect_timeout)
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                response = await client.get(self.health_url)
                response.raise_for_status()
                try:
                    upstream_payload: Any = response.json()
                except ValueError:
                    upstream_payload = {"raw": response.text[:200]}
                return {
                    **base_meta,
                    "status": "healthy",
                    "http_status": response.status_code,
                    "upstream": upstream_payload,
                }
        except httpx.TimeoutException as exc:
            return {
                **base_meta,
                "status": "unhealthy",
                "error_type": "timeout",
                "error": f"Colibri health check timed out: {exc}",
            }
        except httpx.ConnectError as exc:
            return {
                **base_meta,
                "status": "unhealthy",
                "error_type": "connection",
                "error": f"Colibri health check connection failed: {exc}",
            }
        except httpx.HTTPStatusError as exc:
            return {
                **base_meta,
                "status": "unhealthy",
                "error_type": "upstream",
                "http_status": exc.response.status_code if exc.response is not None else None,
                "error": f"Colibri health endpoint returned HTTP {exc.response.status_code if exc.response is not None else 'error'}.",
            }
        except Exception as exc:  # pragma: no cover - defensive
            return {
                **base_meta,
                "status": "unhealthy",
                "error_type": "connection",
                "error": str(exc),
            }

    def _parse_chat_response(self, data: Dict[str, Any]) -> InferenceResponse:
        choices = data.get("choices") if isinstance(data, dict) else None
        choice = choices[0] if isinstance(choices, list) and choices else {}
        message = choice.get("message") if isinstance(choice, dict) else {}
        if not isinstance(message, dict):
            message = {}

        content = message.get("content")
        if content is None:
            content = ""
        if not isinstance(content, str):
            content = str(content)

        reasoning = (
            message.get("reasoning_content")
            or message.get("thinking")
            or message.get("reasoning")
            or ""
        )
        if not isinstance(reasoning, str):
            reasoning = str(reasoning)

        text = strip_think_blocks(content)
        finish_reason = choice.get("finish_reason") if isinstance(choice, dict) else None
        usage = data.get("usage") if isinstance(data, dict) else None
        metadata: Dict[str, Any] = {
            "enable_thinking": self.enable_thinking,
            "model": data.get("model", self.model) if isinstance(data, dict) else self.model,
            "finish_reason": finish_reason,
            "usage": usage if isinstance(usage, dict) else {},
            "reasoning_len": len(reasoning),
            "thinking_present": bool(reasoning),
            "raw_content_len": len(content),
        }
        return InferenceResponse(
            text=text,
            model=str(metadata["model"]),
            provider="colibri",
            status="success",
            metadata=metadata,
            finish_reason=finish_reason,
        )

    async def generate_unified(self, request: InferenceRequest) -> InferenceResponse:
        payload = self.build_chat_payload(request, stream=False)
        timeout = httpx.Timeout(self._read_timeout_for(request), connect=self.connect_timeout)
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                response = await client.post(self.chat_url, json=payload)
                response.raise_for_status()
                data = response.json()
        except httpx.TimeoutException as exc:
            logger.warning("Colibri chat completion timed out: %s", exc)
            return self._error_response(
                message=f"Colibri inference timed out after {self._read_timeout_for(request):.0f}s.",
                error_type="timeout",
                model=self.model,
            )
        except httpx.ConnectError as exc:
            logger.error("Colibri endpoint unavailable: %s", exc)
            return self._error_response(
                message="Colibri endpoint is unavailable (connection failed).",
                error_type="connection",
                model=self.model,
            )
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code if exc.response is not None else None
            body_snippet = exc.response.text[:300] if exc.response is not None else ""
            logger.error("Colibri upstream error HTTP %s: %s", status_code, body_snippet)
            return self._error_response(
                message=f"Colibri upstream returned HTTP {status_code}: {body_snippet}".strip(),
                error_type="upstream",
                model=self.model,
                http_status=status_code,
            )
        except (ValueError, json.JSONDecodeError) as exc:
            logger.error("Colibri returned an invalid JSON payload: %s", exc)
            return self._error_response(
                message=f"Colibri returned an invalid JSON payload: {exc}",
                error_type="upstream",
                model=self.model,
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.error("Unexpected Colibri inference error: %s", exc)
            return self._error_response(
                message=str(exc),
                error_type="upstream",
                model=self.model,
            )

        return self._parse_chat_response(data if isinstance(data, dict) else {})

    async def stream_unified(self, request: InferenceRequest) -> AsyncGenerator[str, None]:
        payload = self.build_chat_payload(request, stream=True)
        timeout = httpx.Timeout(self._read_timeout_for(request), connect=self.connect_timeout)
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                async with client.stream("POST", self.chat_url, json=payload) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data_str = line[len("data:") :].strip()
                        if not data_str or data_str == "[DONE]":
                            if data_str == "[DONE]":
                                break
                            continue
                        try:
                            chunk = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue
                        choices = chunk.get("choices") if isinstance(chunk, dict) else None
                        if not isinstance(choices, list) or not choices:
                            continue
                        delta = choices[0].get("delta") if isinstance(choices[0], dict) else None
                        if not isinstance(delta, dict):
                            continue
                        piece = delta.get("content")
                        if piece:
                            yield piece
        except Exception as exc:
            logger.error("Colibri streaming failed: %s", exc)
            raise RuntimeError(f"Colibri streaming error: {exc}") from exc

    # Backward-compatible LLMProvider surface
    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        json_mode: bool = False,
        options: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> str:
        opts = dict(options or {})
        opts.setdefault("temperature", temperature)
        request = InferenceRequest(
            prompt=prompt,
            model=kwargs.get("model", self.model),
            system_prompt=system_prompt,
            options=opts,
            json_mode=json_mode,
            timeout=kwargs.get("timeout", int(self.read_timeout)),
        )
        result = await self.generate_unified(request)
        if result.status == "error":
            raise RuntimeError(result.error or "Colibri inference failed.")
        return result.text

    async def stream(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
    ) -> AsyncGenerator[str, None]:
        request = InferenceRequest(
            prompt=prompt,
            model=self.model,
            system_prompt=system_prompt,
            options={"temperature": temperature, "enable_thinking": self.enable_thinking},
            timeout=int(self.read_timeout),
        )
        async for chunk in self.stream_unified(request):
            yield chunk
