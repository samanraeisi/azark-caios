import json
import logging
import os
import re
from typing import Any, AsyncGenerator, Dict, Iterable, Optional

import httpx

from core.llm.base import LLMProvider
from core.llm.gpu_arbiter import (
    GPULockTimeoutError,
    Priority,
    get_gpu_governor,
)
from core.llm.providers.contracts import InferenceRequest, InferenceResponse

logger = logging.getLogger("AZARK.LLM.Ollama")

DEFAULT_FAST_MODEL = "azark-4b-artemis-textonly:latest"
_THINK_BLOCK_RE = re.compile(
    r"<think\b[^>]*>[\s\S]*?(?:</think\s*>|$)",
    flags=re.IGNORECASE,
)
_THINK_TAG_RE = re.compile(r"</?think\b[^>]*>", flags=re.IGNORECASE)
FAST_MODEL_FALLBACKS = (
    "qwen3:1.7b",
    "azark-4b-artemis-textonly:latest",
    "granite4.2:3b",
)
FAST_MODEL_ALIASES = frozenset(
    {
        "azark-fast",
        "azark-local-fast",
        "fast",
        "qwen3-1.7b",
        "azark-auto",
        "azark-local-auto",
        "auto",
        "azark-tiny",
        "azark-local-tiny",
        "tiny",
        "qwen3-0.6b",
    }
)

# Optional Persian-optimized conversational model (non-tool-calling replies
# only). The gemma3:4b preference is used ONLY when detected in Ollama tags;
# otherwise routing safely falls back to the Artemis 4B / scribe models.
PERSIAN_CHAT_MODEL_ENV = "AZARK_PERSIAN_CHAT_MODEL"
DEFAULT_PERSIAN_CHAT_MODEL = "gemma3:4b"
PERSIAN_CHAT_FALLBACK_MODELS = (
    DEFAULT_FAST_MODEL,
    "azark-scribe:v7",
    "qwen3:1.7b",
)
_PERSIAN_SCRIPT_RE = re.compile(r"[\u0600-\u06FF]")


def configured_persian_chat_model(env: Optional[Dict[str, Any]] = None) -> str:
    """Returns the preferred Persian chat model (env override or gemma3:4b)."""
    source = os.environ if env is None else env
    value = str(source.get(PERSIAN_CHAT_MODEL_ENV, "") or "").strip()
    return value or DEFAULT_PERSIAN_CHAT_MODEL


def looks_like_persian_text(text: str) -> bool:
    """True when the text contains Persian/Arabic-script characters."""
    return bool(text and _PERSIAN_SCRIPT_RE.search(text))


def _available_ollama_tag_sizes(tags: Iterable[Dict[str, Any]]) -> Dict[str, int]:
    available: Dict[str, int] = {}
    for tag in tags:
        if not isinstance(tag, dict):
            continue
        name = str(tag.get("name") or tag.get("model") or "").strip()
        if not name or "embed" in name.lower() or "rerank" in name.lower():
            continue
        capabilities = tag.get("capabilities")
        if isinstance(capabilities, list) and capabilities and "completion" not in capabilities:
            continue
        size = tag.get("size")
        available[name] = size if isinstance(size, int) and size >= 0 else 0
    return available


def select_available_persian_chat_model(
    tags: Iterable[Dict[str, Any]],
    preferred: Optional[str] = None,
) -> str:
    """Selects the Persian chat model from installed tags with safe fallback.

    The preferred model (default gemma3:4b) is returned only when actually
    installed; otherwise the Artemis 4B / azark-scribe:v7 / qwen3 fallbacks
    win. With no installed tags at all the Artemis default is returned --
    an undetected model is never requested.
    """
    available = _available_ollama_tag_sizes(tags)
    wanted = (preferred or "").strip() or configured_persian_chat_model()
    for candidate in (wanted, *PERSIAN_CHAT_FALLBACK_MODELS):
        if candidate in available:
            return candidate
    if available:
        return min(available, key=lambda name: (available[name], name))
    return PERSIAN_CHAT_FALLBACK_MODELS[0]


async def resolve_available_persian_chat_model(
    host: str,
    preferred: Optional[str] = None,
) -> str:
    """Resolves the Persian chat model against live Ollama tags (fail-safe)."""
    wanted = (preferred or "").strip() or configured_persian_chat_model()
    try:
        async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
            response = await client.get(f"{normalize_ollama_host(host)}/api/tags")
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError):
        # gemma3:4b is preferred ONLY when detected installed; when tags are
        # unreachable fall back to the always-safe Artemis default.
        return PERSIAN_CHAT_FALLBACK_MODELS[0]

    models = payload.get("models") if isinstance(payload, dict) else None
    selected = select_available_persian_chat_model(
        models if isinstance(models, list) else [], wanted
    )
    if selected != wanted:
        logger.warning(
            "Preferred Persian chat model '%s' is not installed; using fallback '%s'.",
            wanted,
            selected,
        )
    return selected


def default_fast_model() -> str:
    return (
        os.getenv("AZARK_FAST_MODEL", "").strip()
        or DEFAULT_FAST_MODEL
    )


# Edge 4 GB VRAM model profiles (Apache-2.0, overridable via env).
EDGE_4B_MODEL_ENV = "AZARK_EDGE_4B_MODEL"
FAST_MODEL_ENV = "AZARK_FAST_MODEL"
DEFAULT_EDGE_4B_MODEL = "azark-4b-artemis-textonly:latest"
DEFAULT_FAST_MODEL_FALLBACK = "qwen3:1.7b"

# 4 GB VRAM context caps. Hybrid-attention Qwen3.5-4B / Artemis models safely
# address up to 32K; full-GQA / unknown models use a tighter cap.
EDGE_4B_NUM_CTX_CAP = 32768
EDGE_FULL_GQA_NUM_CTX_CAP = 4096


def resolve_edge_4b_model() -> str:
    """Canonical primary 4B agentic/coding model (Apache-2.0), overridable via env."""
    return os.getenv(EDGE_4B_MODEL_ENV, "").strip() or DEFAULT_EDGE_4B_MODEL


def resolve_fast_model() -> str:
    """Canonical fast routing model, overridable via env (qwen3:1.7b fallback)."""
    return os.getenv(FAST_MODEL_ENV, "").strip() or DEFAULT_FAST_MODEL_FALLBACK


def build_ollama_edge_options(
    model_name: str,
    *,
    structured_json: bool = False,
    num_ctx: Optional[int] = None,
    temperature: float = 0.3,
    seed: Optional[int] = None,
) -> dict[str, Any]:
    """Build 4 GB VRAM-safe Ollama options for edge models.

    Caps ``num_ctx`` for 4 GB VRAM (up to 32768 for hybrid-attention Qwen3.5-4B
    / edge models; tighter for full-GQA models) and disables the thinking
    preamble when ``structured_json=True`` so constrained JSON tool-call schemas
    are never corrupted by reasoning output.
    """
    model_lower = (model_name or "").strip().lower()
    is_qwen3_family = is_qwen3_family_model(model_name)
    is_small_edge = (
        "artemis" in model_lower
        or "qwen3.5" in model_lower
        or "qwen3:1.7b" in model_lower
        or "qwen3:2b" in model_lower
        or "4b" in model_lower
        or "2b" in model_lower
    )

    if num_ctx is None:
        num_ctx = EDGE_4B_NUM_CTX_CAP if (is_qwen3_family and is_small_edge) else EDGE_FULL_GQA_NUM_CTX_CAP
    num_ctx = max(256, min(int(num_ctx), EDGE_4B_NUM_CTX_CAP))

    options: dict[str, Any] = {
        "num_ctx": num_ctx,
        "temperature": float(temperature),
    }
    if seed is not None:
        options["seed"] = int(seed)

    if structured_json:
        # Disable reasoning preambles so strict JSON tool-call schemas are intact.
        options["think"] = False
        options.setdefault("num_predict", 512)

    return options


def normalize_ollama_host(host: Optional[str] = None) -> str:
    value = (
        host
        or os.getenv("AZARK_OLLAMA_URL")
        or os.getenv("OLLAMA_HOST")
        or "http://localhost:11434"
    ).strip().rstrip("/")
    return value if value.startswith(("http://", "https://")) else f"http://{value}"


def is_qwen3_family_model(model: str) -> bool:
    lowered = model.strip().lower()
    return "qwen3" in lowered or lowered.startswith("azark-4b-artemis-textonly")


def strip_think_blocks(text: str) -> str:
    without_blocks = _THINK_BLOCK_RE.sub("", text or "")
    return _THINK_TAG_RE.sub("", without_blocks).strip()


class _ThinkBlockStreamFilter:
    def __init__(self) -> None:
        self._buffer = ""
        self._inside_think = False

    @staticmethod
    def _trailing_prefix_length(text: str, marker: str) -> int:
        limit = min(len(text), len(marker) - 1)
        for size in range(limit, 0, -1):
            if text.endswith(marker[:size]):
                return size
        return 0

    def feed(self, chunk: str) -> str:
        self._buffer += chunk
        output = []

        while self._buffer:
            lowered = self._buffer.lower()
            if self._inside_think:
                close_index = lowered.find("</think>")
                if close_index < 0:
                    keep = self._trailing_prefix_length(self._buffer, "</think>")
                    self._buffer = self._buffer[-keep:] if keep else ""
                    break
                self._buffer = self._buffer[close_index + len("</think>") :]
                self._inside_think = False
                continue

            open_index = lowered.find("<think>")
            close_index = lowered.find("</think>")
            if close_index >= 0 and (open_index < 0 or close_index < open_index):
                output.append(self._buffer[:close_index])
                self._buffer = self._buffer[close_index + len("</think>") :]
                continue
            if open_index < 0:
                keep = max(
                    self._trailing_prefix_length(self._buffer, "<think>"),
                    self._trailing_prefix_length(self._buffer, "</think>"),
                )
                output.append(self._buffer[:-keep] if keep else self._buffer)
                self._buffer = self._buffer[-keep:] if keep else ""
                break

            output.append(self._buffer[:open_index])
            self._buffer = self._buffer[open_index + len("<think>") :]
            self._inside_think = True

        return "".join(output)

    def flush(self) -> str:
        if self._inside_think:
            self._buffer = ""
            return ""
        keep = max(
            self._trailing_prefix_length(self._buffer, "<think>"),
            self._trailing_prefix_length(self._buffer, "</think>"),
        )
        output = self._buffer[:-keep] if keep else self._buffer
        self._buffer = ""
        return output


def _ollama_options(options: Dict[str, Any], model: str = "") -> Dict[str, Any]:
    normalized = dict(options)
    max_new_tokens = normalized.pop("max_new_tokens", None)
    max_input_tokens = normalized.pop("max_input_tokens", None)
    normalized.pop("enable_thinking", None)
    normalized.pop("azark_persian_chat", None)
    if is_qwen3_family_model(model):
        temperature = normalized.get("temperature", 0.3)
        if not isinstance(temperature, (int, float)) or isinstance(temperature, bool):
            temperature = 0.3
        normalized["temperature"] = min(0.35, max(0.25, float(temperature)))
        normalized.setdefault("repeat_penalty", 1.12)
        normalized.setdefault("top_p", 0.85)
    if max_new_tokens is not None:
        normalized.setdefault("num_predict", max_new_tokens)
    if max_input_tokens is not None:
        normalized.setdefault(
            "num_ctx",
            max_input_tokens + (max_new_tokens if isinstance(max_new_tokens, int) else 256),
        )
    return normalized


def _build_ollama_payload(
    request: InferenceRequest,
    model: str,
    keep_alive: str,
    *,
    stream: bool,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "model": model,
        "prompt": request.prompt,
        "stream": stream,
        "keep_alive": keep_alive,
    }
    if request.system_prompt:
        payload["system"] = request.system_prompt
    if request.json_mode and not stream:
        payload["format"] = "json"
    if is_qwen3_family_model(model):
        payload["think"] = False
    elif "enable_thinking" in request.options:
        payload["think"] = bool(request.options["enable_thinking"])

    options = _ollama_options(request.options, model)
    if "temperature" not in options:
        options["temperature"] = 0.7
    payload["options"] = options
    return payload


def select_available_fast_model(preferred: str, tags: Iterable[Dict[str, Any]]) -> Optional[str]:
    available = _available_ollama_tag_sizes(tags)

    if preferred in available:
        return preferred
    for candidate in FAST_MODEL_FALLBACKS:
        if candidate in available:
            return candidate
    if available:
        return min(available, key=lambda name: (available[name], name))
    return None


async def resolve_available_fast_model(host: str, preferred: str) -> str:
    """Uses the configured local model when installed, otherwise selects an installed text model."""
    try:
        async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
            response = await client.get(f"{normalize_ollama_host(host)}/api/tags")
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError):
        return preferred

    models = payload.get("models") if isinstance(payload, dict) else None
    selected = select_available_fast_model(preferred, models if isinstance(models, list) else [])
    if selected is None:
        raise RuntimeError("No locally installed Ollama text-generation model is available.")
    if selected != preferred:
        logger.warning(
            "Configured local fast model '%s' is not installed; using available Ollama model '%s'.",
            preferred,
            selected,
        )
    return selected


def _is_virtual_ollama_alias(model_name: str) -> bool:
    cleaned = (model_name or "").strip().lower()
    if not cleaned:
        return True
    if cleaned in FAST_MODEL_ALIASES:
        return True
    # Virtual router aliases like "azark-auto" / "azark-fast" have no ":" tag.
    if cleaned.startswith("azark-") and ":" not in cleaned:
        return True
    return False


async def resolve_ollama_request_model(
    host: str,
    requested_model: str,
    preferred_default: str,
    *,
    persian_chat: bool = False,
) -> str:
    """Resolve virtual/hyphenated router aliases to a real installed Ollama tag.

    With ``persian_chat=True`` (non-tool-calling Persian conversation only)
    the optional Persian chat model wins when installed, with safe fallback
    to Artemis/scribe; tool-calling and AZARK Code paths never set this.
    """
    if persian_chat:
        return await resolve_available_persian_chat_model(host)
    cleaned = (requested_model or preferred_default).strip()
    if _is_virtual_ollama_alias(cleaned) or cleaned == preferred_default:
        return await resolve_available_fast_model(host, preferred_default)
    return cleaned


class OllamaProvider(LLMProvider):
    """
    Ollama integration for AZARK OS.
    Serializes GPU access across all processes via GPUResourceArbiter and enforces
    bounded keep_alive so idle models never stay pinned in VRAM indefinitely.
    """

    def __init__(
        self,
        host: Optional[str] = None,
        model: Optional[str] = None,
        timeout: int = 120,
    ):
        self.host = normalize_ollama_host(host)
        self.model = (model or default_fast_model()).strip()
        self.timeout = timeout
        self.keep_alive = os.getenv("AZARK_OLLAMA_KEEP_ALIVE", "60s")

    async def health(self) -> Dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
                res = await client.get(f"{self.host}/api/version")
                res.raise_for_status()
                return {"provider": "ollama", "status": "healthy", "version": res.json().get("version")}
        except Exception as e:
            return {"provider": "ollama", "status": "unhealthy", "error": str(e)}

    async def generate_unified(self, request: InferenceRequest) -> InferenceResponse:
        endpoint = f"{self.host}/api/generate"
        requested_model = (request.model or self.model).strip()
        try:
            model_name = await resolve_ollama_request_model(
                self.host,
                requested_model,
                self.model,
                persian_chat=bool((request.options or {}).get("azark_persian_chat")),
            )
        except RuntimeError as exc:
            return InferenceResponse(
                text="",
                model=self.model,
                provider="ollama",
                status="error",
                error=str(exc),
            )
        payload = _build_ollama_payload(
            request,
            model_name,
            self.keep_alive,
            stream=False,
        )

        lock_wait = min(float(request.timeout), 60.0)
        try:
            async with get_gpu_governor().acquire(
                priority=Priority.P1_INTERACTIVE,
                caller_id="ollama_generate",
                backend_kind="ollama",
                timeout_s=lock_wait,
            ):
                async with httpx.AsyncClient(timeout=request.timeout, trust_env=False) as client:
                    response = await client.post(endpoint, json=payload)
                    response.raise_for_status()
                    data = response.json()
                    return InferenceResponse(
                        text=strip_think_blocks(data.get("response", "")),
                        model=payload["model"],
                        provider="ollama",
                        metadata={"eval_count": data.get("eval_count", 0)},
                    )
        except GPULockTimeoutError as e:
            logger.warning("GPU busy timeout in OllamaProvider: %s", e)
            return InferenceResponse(text="", model=payload["model"], provider="ollama", status="error", error=str(e))
        except httpx.ConnectError:
            logger.critical("Connection to local AI engine failed. Is Ollama running?")
            return InferenceResponse(text="", model=payload["model"], provider="ollama", status="error", error="Connection failed")
        except httpx.TimeoutException:
            logger.warning("Local AI engine timed out.")
            return InferenceResponse(text="", model=payload["model"], provider="ollama", status="error", error="Timeout")
        except Exception as e:
            logger.error("Unexpected generation error: %s", e)
            return InferenceResponse(text="", model=payload["model"], provider="ollama", status="error", error=str(e))

    async def generate_chat_payload(self, payload: Dict[str, Any]) -> InferenceResponse:
        """Send an explicit Ollama ``/api/chat`` payload without weakening its format."""
        raw_model = str(payload.get("model") or self.model)
        try:
            payload_options = payload.get("options") if isinstance(payload.get("options"), dict) else {}
            model_name = await resolve_ollama_request_model(
                self.host,
                raw_model,
                self.model,
                persian_chat=bool(payload_options.get("azark_persian_chat")),
            )
        except RuntimeError as exc:
            return InferenceResponse(
                text="",
                model=self.model,
                provider="ollama",
                status="error",
                error=str(exc),
            )
        if model_name != raw_model:
            payload = {**payload, "model": model_name}
        lock_wait = min(float(self.timeout), 60.0)
        try:
            async with get_gpu_governor().acquire(
                priority=Priority.P1_INTERACTIVE,
                caller_id="ollama_structured_chat",
                backend_kind="ollama",
                timeout_s=lock_wait,
            ):
                async with httpx.AsyncClient(timeout=self.timeout, trust_env=False) as client:
                    response = await client.post(f"{self.host}/api/chat", json=payload)
                    response.raise_for_status()
                    data = response.json()
            message = data.get("message") if isinstance(data, dict) else None
            content = message.get("content", "") if isinstance(message, dict) else ""
            return InferenceResponse(
                text=strip_think_blocks(content),
                model=model_name,
                provider="ollama",
                metadata={"eval_count": data.get("eval_count", 0) if isinstance(data, dict) else 0},
            )
        except GPULockTimeoutError as exc:
            logger.warning("GPU busy timeout in structured Ollama chat: %s", exc)
            return InferenceResponse(
                text="",
                model=model_name,
                provider="ollama",
                status="error",
                error=str(exc),
            )
        except httpx.ConnectError:
            logger.error("Connection to local AI engine failed during structured chat.")
            return InferenceResponse(
                text="",
                model=model_name,
                provider="ollama",
                status="error",
                error="Connection failed",
            )
        except httpx.TimeoutException:
            logger.warning("Structured Ollama chat timed out.")
            return InferenceResponse(
                text="",
                model=model_name,
                provider="ollama",
                status="error",
                error="Timeout",
            )
        except Exception as exc:
            logger.error("Structured Ollama chat failed: %s", exc)
            return InferenceResponse(
                text="",
                model=model_name,
                provider="ollama",
                status="error",
                error=str(exc),
            )

    async def stream_unified(self, request: InferenceRequest) -> AsyncGenerator[str, None]:
        endpoint = f"{self.host}/api/generate"
        requested_model = (request.model or self.model).strip()
        model_name = await resolve_ollama_request_model(
            self.host,
            requested_model,
            self.model,
            persian_chat=bool((request.options or {}).get("azark_persian_chat")),
        )
        payload = _build_ollama_payload(
            request,
            model_name,
            self.keep_alive,
            stream=True,
        )

        lock_wait = min(float(request.timeout), 60.0)
        try:
            async with get_gpu_governor().acquire(
                priority=Priority.P1_INTERACTIVE,
                caller_id="ollama_stream",
                backend_kind="ollama",
                timeout_s=lock_wait,
            ):
                async with httpx.AsyncClient(timeout=request.timeout, trust_env=False) as client:
                    async with client.stream("POST", endpoint, json=payload) as response:
                        response.raise_for_status()
                        think_filter = _ThinkBlockStreamFilter()
                        async for line in response.aiter_lines():
                            if line:
                                try:
                                    data = json.loads(line)
                                    safe_chunk = think_filter.feed(data.get("response", ""))
                                    if safe_chunk:
                                        yield safe_chunk
                                    if data.get("done"):
                                        tail = think_filter.flush()
                                        if tail:
                                            yield tail
                                        break
                                except json.JSONDecodeError:
                                    pass
        except Exception as e:
            logger.error("Streaming failed: %s", e)
            raise RuntimeError(f"Ollama streaming error: {str(e)}")

    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        json_mode: bool = False,
        options: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> str:
        opts = options.copy() if options else {}
        if "temperature" not in opts:
            opts["temperature"] = temperature
        model = kwargs.get("model", self.model)
        timeout = kwargs.get("timeout", self.timeout)
        req = InferenceRequest(
            prompt=prompt,
            model=model,
            system_prompt=system_prompt,
            options=opts,
            json_mode=json_mode,
            timeout=timeout,
        )
        res = await self.generate_unified(req)
        if res.status == "error":
            raise RuntimeError(res.error)
        return res.text

    async def stream(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
    ) -> AsyncGenerator[str, None]:
        req = InferenceRequest(
            prompt=prompt,
            model=self.model,
            system_prompt=system_prompt,
            options={"temperature": temperature},
            timeout=self.timeout,
        )
        async for chunk in self.stream_unified(req):
            yield chunk
