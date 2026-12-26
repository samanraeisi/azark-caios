"""
AZARK OS — Bilingual (FA/EN Only) Hybrid Voice Interface API.
- STT: Strictly restricted to Persian (fa) and English (en) via local Faster-Whisper.
       Any non-FA/EN detection (Arabic, Turkish, etc.) triggers an automatic forced FA/EN re-transcription.
- TTS:
    * English (en): Fast local Kokoro-82M by default (or ElevenLabs if explicitly opted in).
    * Persian (fa): ElevenLabs (when configured & online) -> Edge Neural TTS (fa-IR-FaridNeural, online)
                    -> Local Piper FA (100% offline guaranteed failover).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, Tuple

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile, status
from pydantic import BaseModel, Field

from core.security.api_auth import AuthPrincipal, Role, require_role

logger = logging.getLogger("AZARK.API.Voice")
router = APIRouter(prefix="/api/v1/voice", tags=["AZARK Brain Voice (Strict FA/EN)"])

DEFAULT_SPEACHES_URL = os.getenv("AZARK_SPEACHES_URL", "http://127.0.0.1:18000").rstrip("/")
DEFAULT_STT_MODEL = os.getenv("AZARK_STT_MODEL", "Systran/faster-whisper-small")
DEFAULT_TTS_EN_MODEL = os.getenv("AZARK_TTS_EN_MODEL", "speaches-ai/Kokoro-82M-v1.0-ONNX-fp16")
DEFAULT_TTS_EN_VOICE = os.getenv("AZARK_TTS_EN_VOICE", "af_heart")
DEFAULT_TTS_FA_MODEL = os.getenv("AZARK_TTS_FA_MODEL", "speaches-ai/piper-fa_IR-amir-medium")
DEFAULT_TTS_FA_VOICE = os.getenv("AZARK_TTS_FA_VOICE", "amir")

DEFAULT_VOICE_PROVIDER = os.getenv("AZARK_VOICE_PROVIDER", "auto").strip().lower()
DEFAULT_EDGE_FA_VOICE = os.getenv("AZARK_EDGE_TTS_FA_VOICE", "fa-IR-FaridNeural")
DEFAULT_EDGE_EN_VOICE = os.getenv("AZARK_EDGE_TTS_EN_VOICE", "en-US-AndrewNeural")
DEFAULT_ELEVENLABS_BASE_URL = os.getenv("ELEVENLABS_BASE_URL", "https://api.elevenlabs.io").rstrip("/")
DEFAULT_ELEVENLABS_MODEL = os.getenv("ELEVENLABS_MODEL_ID", "eleven_flash_v2_5")
DEFAULT_ELEVENLABS_FALLBACK_VOICE_ID = "JBFqnCBsd6RMkjVDRZzb"

_MAX_AUDIO_BYTES = 25 * 1024 * 1024  # 25 MiB
_PERSIAN_CHAR_RE = re.compile(r"[\u0600-\u06FF]")
_LATIN_CHAR_RE = re.compile(r"[A-Za-z]")
_NON_EN_LATIN_RE = re.compile(r"[çğıöşüÇĞİÖŞÜñéàèêëîïôùûüä]")
_ARABIC_HARAKAT_RE = re.compile(r"[\u064B-\u065F\u0670]")
_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```", re.MULTILINE)
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL_RE = re.compile(r"https?://\S+")
_MD_SYMBOL_RE = re.compile(r"[#*_~>|]+")

_FA_PROMPT = "سلام، حالت چطوره؟ این یک گفتگوی فارسی و انگلیسی با دستیار هوشمند آزارک است."
_EN_PROMPT = "Hello AZARK. This is an English voice command for AZARK Brain."
_AUTO_FA_EN_PROMPT = "سلام آزارک، چطوری؟ Hello AZARK, how are you?"

_ARABIC_TO_PERSIAN_TABLE = str.maketrans(
    {
        "ي": "ی",
        "ى": "ی",
        "ئ": "ی",
        "ك": "ک",
        "ة": "ه",
        "أ": "ا",
        "إ": "ا",
        "ؤ": "و",
    }
)

_LANG_ALIAS_TO_CODE = {
    "fa": "fa",
    "persian": "fa",
    "farsi": "fa",
    "en": "en",
    "english": "en",
    "ar": "ar",
    "arabic": "ar",
    "tr": "tr",
    "turkish": "tr",
    "ur": "ur",
    "urdu": "ur",
    "az": "az",
    "azerbaijani": "az",
    "ps": "ps",
    "pashto": "ps",
}


def _normalize_persian_text(text: str) -> str:
    """Normalizes stray Arabic characters/diacritics into standard Persian orthography."""
    cleaned = _ARABIC_HARAKAT_RE.sub("", text or "")
    cleaned = cleaned.translate(_ARABIC_TO_PERSIAN_TABLE)
    return re.sub(r"\s+", " ", cleaned).strip()


def _clean_text_for_tts(raw_text: str, max_chars: int = 1800) -> str:
    """Strips markdown syntax, fenced code blocks, and URLs for natural speech output."""
    txt = _CODE_BLOCK_RE.sub(" ", raw_text or "")
    txt = _MD_LINK_RE.sub(r"\1", txt)
    txt = _INLINE_CODE_RE.sub(r"\1", txt)
    txt = _URL_RE.sub("", txt)
    txt = _MD_SYMBOL_RE.sub(" ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if len(txt) > max_chars:
        txt = txt[:max_chars].rsplit(" ", 1)[0].strip()
    return txt


def _detect_language(text: str) -> Literal["fa", "en"]:
    """Detects whether the cleaned utterance is predominantly Persian or English."""
    fa_chars = len(_PERSIAN_CHAR_RE.findall(text))
    return "fa" if fa_chars >= 4 else "en"


def _get_elevenlabs_config() -> Tuple[str, str, str, str, bool]:
    """Reads ElevenLabs runtime configuration from environment variables."""
    api_key = os.getenv("ELEVENLABS_API_KEY", "").strip()
    custom_voice = os.getenv("ELEVENLABS_VOICE_ID", "").strip()
    voice_id = custom_voice or DEFAULT_ELEVENLABS_FALLBACK_VOICE_ID
    model_id = os.getenv("ELEVENLABS_MODEL_ID", DEFAULT_ELEVENLABS_MODEL).strip() or DEFAULT_ELEVENLABS_MODEL
    base_url = os.getenv("ELEVENLABS_BASE_URL", DEFAULT_ELEVENLABS_BASE_URL).rstrip("/")
    return api_key, voice_id, model_id, base_url, bool(custom_voice)


def _is_network_isolated(request: Request) -> bool:
    """Checks Sentinel egress posture so isolated mode strictly avoids external cloud sockets."""
    if os.getenv("AZARK_NETWORK_PROFILE", "").strip().lower() == "isolated":
        return True
    if os.getenv("AZARK_NETWORK_ISOLATED", "").strip().lower() in {"1", "true", "yes", "on"}:
        return True
    nexus = getattr(request.app.state, "nexus", None)
    sentinel = getattr(nexus, "sentinel", None) if nexus is not None else None
    if sentinel is not None:
        for attr in ("active_profile", "network_profile", "current_profile"):
            val = getattr(sentinel, attr, None)
            if isinstance(val, str) and val.strip().lower() == "isolated":
                return True
            if hasattr(val, "value") and str(getattr(val, "value", "")).strip().lower() == "isolated":
                return True
    return False


def _edge_tts_available() -> bool:
    """Returns True if the edge_tts package is installed in the backend environment."""
    try:
        import edge_tts  # noqa: F401
        return True
    except Exception:
        return False


SPEACHES_CONTAINER_NAME = "azark_speaches"
VOICE_AUTOSTART_ENV = "AZARK_VOICE_AUTOSTART"
_VOICE_WAKE_DEFAULT_TIMEOUT_SECONDS = 20.0
_VOICE_WAKE_DEFAULT_POLL_SECONDS = 0.5

# Serializes lazy container wake-ups so concurrent Record/Speak clicks can
# never race `docker start` or double-poll the readiness probe.
_SPEACHES_WAKE_LOCK = asyncio.Lock()


def _voice_autostart_enabled(env: Optional[Dict[str, str]] = None) -> bool:
    """Lazy voice autostart gate: enabled by default, disabled only explicitly.

    ``AZARK_VOICE_AUTOSTART=0`` (or false/no/off) turns the on-demand wake
    into a fail-closed no-op, which is how tests/CI keep Docker untouched.
    """
    source = os.environ if env is None else env
    raw = str(source.get(VOICE_AUTOSTART_ENV, "") or "").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _voice_wake_timeout_seconds(env: Optional[Dict[str, str]] = None) -> float:
    source = os.environ if env is None else env
    raw = str(source.get("AZARK_VOICE_WAKE_TIMEOUT_SECONDS", "") or "").strip()
    try:
        value = float(raw) if raw else _VOICE_WAKE_DEFAULT_TIMEOUT_SECONDS
    except ValueError:
        value = _VOICE_WAKE_DEFAULT_TIMEOUT_SECONDS
    return max(0.1, min(value, 60.0))


def _voice_wake_poll_seconds(env: Optional[Dict[str, str]] = None) -> float:
    source = os.environ if env is None else env
    raw = str(source.get("AZARK_VOICE_WAKE_POLL_SECONDS", "") or "").strip()
    try:
        value = float(raw) if raw else _VOICE_WAKE_DEFAULT_POLL_SECONDS
    except ValueError:
        value = _VOICE_WAKE_DEFAULT_POLL_SECONDS
    return max(0.05, min(value, 5.0))


async def _fetch_speaches_snapshot(
    base_url: str,
) -> Tuple[bool, List[str], Optional[str]]:
    """Probes Speaches /health + /v1/models. Returns (healthy, models, error)."""
    installed_models: List[str] = []
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            h = await client.get(f"{base_url}/health")
            healthy = h.status_code == 200
            if healthy:
                m = await client.get(f"{base_url}/v1/models")
                if m.status_code == 200:
                    payload = m.json()
                    installed_models = [
                        item["id"]
                        for item in (payload.get("data") or [])
                        if isinstance(item, dict) and item.get("id")
                    ]
            return healthy, installed_models, None
    except Exception as exc:
        return False, installed_models, str(exc)


async def _start_speaches_container() -> Tuple[bool, str]:
    """Runs `docker start azark_speaches` (bounded). Returns (ok, detail)."""
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return False, "docker binary unavailable"
    try:
        proc = await asyncio.create_subprocess_exec(
            docker_bin,
            "start",
            SPEACHES_CONTAINER_NAME,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=15.0)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            return False, "docker start timed out"
        if proc.returncode != 0:
            detail = (stderr or b"").decode("utf-8", errors="replace").strip()
            return False, detail[:300] or f"docker start exited {proc.returncode}"
        return True, ""
    except Exception as exc:
        return False, str(exc)[:300]


async def _ensure_speaches_running(base_url: str, *, isolated: bool) -> Dict[str, Any]:
    """Lazily wakes azark_speaches when down, serialized and fail-closed.

    Never invokes Docker when autostart is disabled, when the network is
    isolated, or when the Docker binary is unavailable; the returned
    ``skipped_reason`` says which gate applied. On a wake attempt it polls
    the health endpoint until ready or the bounded wake timeout expires.
    """
    wake: Dict[str, Any] = {
        "attempted": False,
        "started": False,
        "healthy": False,
        "skipped_reason": None,
        "detail": None,
    }
    healthy, _, _ = await _fetch_speaches_snapshot(base_url)
    if healthy:
        wake["healthy"] = True
        return wake
    if isolated:
        wake["skipped_reason"] = "network_isolated"
        return wake
    if not _voice_autostart_enabled():
        wake["skipped_reason"] = "autostart_disabled"
        return wake
    if shutil.which("docker") is None:
        wake["skipped_reason"] = "docker_unavailable"
        wake["detail"] = "Docker CLI is not available; start azark_speaches manually."
        return wake

    timeout = _voice_wake_timeout_seconds()
    poll = _voice_wake_poll_seconds()
    async with _SPEACHES_WAKE_LOCK:
        # Re-check inside the lock: a concurrent click may have woken it.
        healthy, _, _ = await _fetch_speaches_snapshot(base_url)
        if healthy:
            wake["healthy"] = True
            return wake
        wake["attempted"] = True
        started, detail = await _start_speaches_container()
        wake["started"] = started
        if not started:
            wake["skipped_reason"] = "docker_start_failed"
            wake["detail"] = detail or "docker start failed"
            return wake
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            await asyncio.sleep(poll)
            healthy, _, _ = await _fetch_speaches_snapshot(base_url)
            if healthy:
                wake["healthy"] = True
                return wake
        wake["skipped_reason"] = "wake_timeout"
        wake["detail"] = (
            f"Local voice engine (speaches) did not become ready within {timeout:g}s "
            f"after `docker start {SPEACHES_CONTAINER_NAME}`; check "
            "`docker logs azark_speaches`."
        )
        return wake


class SpeakRequestPayload(BaseModel):
    text: str = Field(..., min_length=1, max_length=12000)
    language: Literal["auto", "fa", "en"] = "auto"
    provider: Literal["auto", "elevenlabs", "edge", "local"] = "auto"
    model: Optional[str] = None
    voice: Optional[str] = None
    response_format: Literal["wav", "mp3"] = "wav"
    speed: float = Field(default=1.0, ge=0.5, le=2.0)


def _build_voice_status_payload(
    request: Request,
    base_url: str,
    healthy: bool,
    installed_models: List[str],
    error_msg: Optional[str],
) -> Dict[str, Any]:
    """Builds the truthful voice status payload from a Speaches snapshot.

    ``ready`` is end-to-end local readiness (the speaches engine answering
    with its STT/TTS models installed) -- a cloud TTS fallback alone never
    reports the conversation voiceUI as ready. When the engine is down but
    lazy autostart is enabled, ``on_demand_standby`` distinguishes the
    honest standby state from a hard failure so the UI can auto-wake.
    """
    el_key, el_voice, el_model, _, el_custom_voice = _get_elevenlabs_config()
    isolated = _is_network_isolated(request)
    elevenlabs_ready = bool(el_key) and not isolated
    edge_ready = _edge_tts_available() and not isolated
    autostart_enabled = _voice_autostart_enabled()

    stt_ready = healthy and (DEFAULT_STT_MODEL in installed_models)
    tts_en_ready = healthy and (DEFAULT_TTS_EN_MODEL in installed_models)
    tts_fa_ready = healthy and (DEFAULT_TTS_FA_MODEL in installed_models)
    local_voice_ready = bool(stt_ready or tts_en_ready or tts_fa_ready)
    on_demand_standby = bool(not healthy and autostart_enabled and not isolated)

    return {
        "status": "ok",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "data_state": "real" if (healthy or elevenlabs_ready or edge_ready) else "degraded",
        "ready": local_voice_ready,
        "local_voice_ready": local_voice_ready,
        "on_demand_standby": on_demand_standby,
        "voice_autostart_enabled": autostart_enabled,
        "allowed_languages": ["fa", "en"],
        "base_url": base_url,
        "installed_models": installed_models,
        "stt_ready": stt_ready,
        "tts_en_ready": tts_en_ready,
        "tts_fa_ready": tts_fa_ready,
        "elevenlabs_ready": elevenlabs_ready,
        "elevenlabs_custom_voice": el_custom_voice,
        "edge_tts_ready": edge_ready,
        "speaches_healthy": healthy,
        "network_isolated": isolated,
        "active_tts_provider": (
            "elevenlabs"
            if elevenlabs_ready
            else ("edge" if edge_ready else ("speaches" if (tts_en_ready or tts_fa_ready) else "unavailable"))
        ),
        "defaults": {
            "stt_model": DEFAULT_STT_MODEL,
            "tts_en_model": DEFAULT_TTS_EN_MODEL,
            "tts_en_voice": DEFAULT_TTS_EN_VOICE,
            "tts_fa_model": DEFAULT_TTS_FA_MODEL,
            "tts_fa_voice": DEFAULT_TTS_FA_VOICE,
            "edge_fa_voice": DEFAULT_EDGE_FA_VOICE,
            "elevenlabs_model": el_model,
            "elevenlabs_voice_configured": el_custom_voice,
            "elevenlabs_voice_id_preview": f"{el_voice[:6]}..." if el_voice else "",
        },
        "error": error_msg,
    }


async def _current_voice_status_payload(request: Request) -> Dict[str, Any]:
    base_url = os.getenv("AZARK_SPEACHES_URL", DEFAULT_SPEACHES_URL).rstrip("/")
    healthy, installed_models, error_msg = await _fetch_speaches_snapshot(base_url)
    return _build_voice_status_payload(request, base_url, healthy, installed_models, error_msg)


@router.get("/status")
async def get_voice_status(
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Returns truthful readiness for strict FA/EN STT and hybrid FA/EN TTS engines."""
    return await _current_voice_status_payload(request)


@router.post("/ensure")
async def ensure_voice_engine(
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """Lazily wakes the local azark_speaches container and returns fresh status.

    Idempotent and serialized: concurrent Record/Speak clicks share one
    wake attempt. Fail-closed (no Docker invocation) when AZARK_VOICE_AUTOSTART
    disables it, when the network is isolated, or when Docker is unavailable;
    the reason is reported in ``voice_wake.skipped_reason``.
    """
    base_url = os.getenv("AZARK_SPEACHES_URL", DEFAULT_SPEACHES_URL).rstrip("/")
    wake = await _ensure_speaches_running(base_url, isolated=_is_network_isolated(request))
    payload = await _current_voice_status_payload(request)
    payload["voice_wake"] = wake
    return payload


async def _call_speaches_stt(
    client: httpx.AsyncClient,
    base_url: str,
    stt_model: str,
    filename: str,
    audio_bytes: bytes,
    content_type: str,
    language: Optional[str],
    prompt: str,
    verbose: bool = False,
) -> Dict[str, Any]:
    """Issues a single transcription request to local Speaches Faster-Whisper."""
    form_data: Dict[str, str] = {
        "model": stt_model,
        "temperature": "0",
        "prompt": prompt,
    }
    if language in ("fa", "en"):
        form_data["language"] = language
    if verbose:
        form_data["response_format"] = "verbose_json"

    resp = await client.post(
        f"{base_url}/v1/audio/transcriptions",
        data=form_data,
        files={"file": (filename, audio_bytes, content_type)},
    )
    if resp.status_code != 200 and verbose:
        # Retry without verbose_json if server build only supports default json format
        form_data.pop("response_format", None)
        resp = await client.post(
            f"{base_url}/v1/audio/transcriptions",
            data=form_data,
            files={"file": (filename, audio_bytes, content_type)},
        )

    if resp.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Speaches STT failed ({resp.status_code}): {resp.text[:240]}",
        )
    return resp.json()


@router.post("/transcribe")
async def transcribe_audio(
    request: Request,
    file: UploadFile = File(...),
    language: Optional[str] = Form(default="auto"),
    model: Optional[str] = Form(default=None),
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """
    Transcribes audio strictly locally via Faster-Whisper, locked exclusively to Persian (fa) and English (en).
    In 'auto' mode, any detection outside {fa, en} (e.g., Arabic, Turkish, Urdu) is immediately re-decoded
    with a forced 'fa' or 'en' language lock.
    """
    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Audio file is empty.")
    if len(audio_bytes) > _MAX_AUDIO_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Audio payload exceeds 25 MiB limit.",
        )

    requested_lang = (language or "auto").strip().lower()
    if requested_lang not in ("auto", "fa", "en"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Only Persian ('fa'), English ('en'), or bilingual 'auto' (FA/EN) are permitted.",
        )

    base_url = os.getenv("AZARK_SPEACHES_URL", DEFAULT_SPEACHES_URL).rstrip("/")
    # Lazy on-demand wake: first Record click starts azark_speaches if down.
    await _ensure_speaches_running(base_url, isolated=_is_network_isolated(request))
    stt_model = (model or DEFAULT_STT_MODEL).strip()
    filename = file.filename or "recording.webm"
    content_type = file.content_type or "audio/webm"
    t0 = time.perf_counter()
    retranscribed = False

    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            if requested_lang in ("fa", "en"):
                prompt = _FA_PROMPT if requested_lang == "fa" else _EN_PROMPT
                data = await _call_speaches_stt(
                    client, base_url, stt_model, filename, audio_bytes, content_type,
                    language=requested_lang, prompt=prompt, verbose=False,
                )
                resolved_lang: Literal["fa", "en"] = requested_lang  # type: ignore[assignment]
                text = str(data.get("text") or "").strip()
            else:
                # Bilingual FA/EN auto-probe with strict post-gate blocking Arabic/Turkish/other languages
                probe = await _call_speaches_stt(
                    client, base_url, stt_model, filename, audio_bytes, content_type,
                    language=None, prompt=_AUTO_FA_EN_PROMPT, verbose=True,
                )
                raw_text = str(probe.get("text") or "").strip()
                raw_detected = str(probe.get("language") or "").strip().lower()
                mapped_detected = _LANG_ALIAS_TO_CODE.get(raw_detected, raw_detected)

                has_persian_script = bool(_PERSIAN_CHAR_RE.search(raw_text))
                has_non_en_latin = bool(_NON_EN_LATIN_RE.search(raw_text))
                has_latin = bool(_LATIN_CHAR_RE.search(raw_text))

                # Detect misclassifications (e.g., Arabic, Turkish, Urdu, or non-English European scripts)
                if mapped_detected == "en" and not has_non_en_latin and not has_persian_script:
                    resolved_lang = "en"
                    text = raw_text
                elif mapped_detected == "fa" and not has_non_en_latin:
                    resolved_lang = "fa"
                    text = raw_text
                else:
                    # Force strictly into Persian or English
                    likely_fa = (
                        mapped_detected in ("ar", "ur", "ps", "tr", "az", "fa", "ku", "sd")
                        or has_persian_script
                        or has_non_en_latin
                        or not has_latin
                    )
                    forced_lang: Literal["fa", "en"] = "fa" if likely_fa else "en"
                    logger.info(
                        "STT FA/EN gate intercepted '%s' -> forcing '%s'",
                        raw_detected or "unknown",
                        forced_lang,
                    )
                    forced = await _call_speaches_stt(
                        client,
                        base_url,
                        stt_model,
                        filename,
                        audio_bytes,
                        content_type,
                        language=forced_lang,
                        prompt=_FA_PROMPT if forced_lang == "fa" else _EN_PROMPT,
                        verbose=False,
                    )
                    retranscribed = True
                    resolved_lang = forced_lang
                    text = str(forced.get("text") or "").strip()
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Speaches STT unreachable: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Local voice engine (speaches) unavailable: {exc}",
        )

    if resolved_lang == "fa":
        text = _normalize_persian_text(text)

    return {
        "status": "ok",
        "text": text,
        "model": stt_model,
        "language": resolved_lang,
        "requested_language": requested_lang,
        "retranscribed_to_fa_en": retranscribed,
        "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
    }


async def _synthesize_via_elevenlabs(
    cleaned: str,
    speed: float,
    explicit_model: Optional[str],
    explicit_voice: Optional[str],
) -> Tuple[bytes, str]:
    """Synthesizes speech using ElevenLabs API and returns (mp3_bytes, model_id)."""
    api_key, default_voice, default_model, base_url, _ = _get_elevenlabs_config()
    if not api_key:
        raise RuntimeError("ELEVENLABS_API_KEY is not configured.")

    voice_id = (explicit_voice or default_voice).strip()
    model_id = (explicit_model or default_model).strip()
    clamped_speed = round(max(0.7, min(1.2, speed)), 2)

    payload = {
        "text": cleaned,
        "model_id": model_id,
        "voice_settings": {
            "stability": 0.5,
            "similarity_boost": 0.78,
            "speed": clamped_speed,
        },
    }

    async with httpx.AsyncClient(timeout=18.0) as client:
        resp = await client.post(
            f"{base_url}/v1/text-to-speech/{voice_id}",
            params={"output_format": "mp3_44100_128"},
            headers={
                "xi-api-key": api_key,
                "Content-Type": "application/json",
                "Accept": "audio/mpeg",
            },
            json=payload,
        )

    if resp.status_code != 200 or not resp.content:
        raise RuntimeError(f"ElevenLabs HTTP {resp.status_code}: {resp.text[:200]}")

    return resp.content, model_id


async def _synthesize_via_edge_tts(
    cleaned: str,
    lang: Literal["fa", "en"],
    speed: float,
    explicit_voice: Optional[str],
) -> Tuple[bytes, str]:
    """Synthesizes natural neural Persian/English speech via Edge TTS (online free tier)."""
    import edge_tts

    voice = (explicit_voice or (DEFAULT_EDGE_FA_VOICE if lang == "fa" else DEFAULT_EDGE_EN_VOICE)).strip()
    rate_pct = int(round((max(0.5, min(2.0, speed)) - 1.0) * 100))
    rate_str = f"+{rate_pct}%" if rate_pct >= 0 else f"{rate_pct}%"

    async def _run() -> bytes:
        comm = edge_tts.Communicate(cleaned, voice=voice, rate=rate_str)
        chunks: list[bytes] = []
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                chunks.append(chunk["data"])
        return b"".join(chunks)

    audio_bytes = await asyncio.wait_for(_run(), timeout=12.0)
    if not audio_bytes:
        raise RuntimeError("Edge TTS returned empty audio.")
    return audio_bytes, voice


@router.post("/speak")
async def synthesize_speech(
    body: SpeakRequestPayload,
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Response:
    """
    Bilingual FA/EN TTS routing:
    - English (en): Local Kokoro-82M by default (fast, crisp, offline), unless provider='elevenlabs'.
    - Persian (fa): ElevenLabs (if key configured & online) -> Edge Neural Persian (fa-IR-FaridNeural, online)
                    -> Local Piper FA (offline guaranteed fallback).
    """
    cleaned = _clean_text_for_tts(body.text)
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No speakable text remained after stripping code/markdown.",
        )

    lang: Literal["fa", "en"] = _detect_language(cleaned) if body.language == "auto" else body.language
    el_key, _, _, _, _ = _get_elevenlabs_config()
    isolated = _is_network_isolated(request)
    env_provider = os.getenv("AZARK_VOICE_PROVIDER", DEFAULT_VOICE_PROVIDER).strip().lower()
    fallback_chain: list[str] = []

    # 1) ElevenLabs path: explicit request, OR Persian online when key is configured, OR global opt-in
    want_elevenlabs = body.provider == "elevenlabs" or (
        body.provider == "auto"
        and not isolated
        and bool(el_key)
        and (lang == "fa" or env_provider == "elevenlabs")
        and env_provider != "local"
    )
    if want_elevenlabs:
        if isolated and body.provider == "elevenlabs":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Sentinel network profile is ISOLATED; external ElevenLabs egress is blocked.",
            )
        try:
            mp3_bytes, el_model = await _synthesize_via_elevenlabs(
                cleaned=cleaned,
                speed=body.speed,
                explicit_model=body.model,
                explicit_voice=body.voice,
            )
            return Response(
                content=mp3_bytes,
                media_type="audio/mpeg",
                headers={
                    "Cache-Control": "no-store",
                    "X-AZARK-Voice-Provider": "elevenlabs",
                    "X-AZARK-Voice-Model": el_model,
                    "X-AZARK-Voice-Lang": lang,
                },
            )
        except Exception as exc:
            logger.warning("ElevenLabs TTS failed; cascading to next provider: %s", exc)
            if body.provider == "elevenlabs":
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"ElevenLabs TTS failed: {exc}",
                )
            fallback_chain.append("elevenlabs")

    # 2) Edge Neural TTS path: natural Persian voice online (fa-IR-FaridNeural) before local Piper
    want_edge = body.provider == "edge" or (
        body.provider == "auto"
        and not isolated
        and lang == "fa"
        and env_provider != "local"
        and _edge_tts_available()
    )
    if want_edge:
        try:
            mp3_bytes, edge_voice = await _synthesize_via_edge_tts(
                cleaned=cleaned,
                lang=lang,
                speed=body.speed,
                explicit_voice=body.voice,
            )
            headers = {
                "Cache-Control": "no-store",
                "X-AZARK-Voice-Provider": "edge-neural",
                "X-AZARK-Voice-Model": edge_voice,
                "X-AZARK-Voice-Lang": lang,
            }
            if fallback_chain:
                headers["X-AZARK-Voice-Fallback"] = "->".join(fallback_chain + ["edge-neural"])
            return Response(content=mp3_bytes, media_type="audio/mpeg", headers=headers)
        except Exception as exc:
            logger.warning("Edge Neural TTS failed; falling back to local Speaches: %s", exc)
            if body.provider == "edge":
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"Edge Neural TTS failed: {exc}",
                )
            fallback_chain.append("edge-neural")

    # 3) Local Speaches path (Kokoro EN default / Piper FA offline guaranteed fallback)
    if lang == "fa":
        tts_model = (body.model or DEFAULT_TTS_FA_MODEL).strip()
        tts_voice = (body.voice or DEFAULT_TTS_FA_VOICE).strip()
    else:
        tts_model = (body.model or DEFAULT_TTS_EN_MODEL).strip()
        tts_voice = (body.voice or DEFAULT_TTS_EN_VOICE).strip()

    base_url = os.getenv("AZARK_SPEACHES_URL", DEFAULT_SPEACHES_URL).rstrip("/")
    # Local Speaches TTS selected: lazily wake the engine if it is down.
    await _ensure_speaches_running(base_url, isolated=isolated)
    payload: Dict[str, Any] = {
        "model": tts_model,
        "voice": tts_voice,
        "input": cleaned,
        "response_format": body.response_format,
        "speed": body.speed,
    }

    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            resp = await client.post(f"{base_url}/v1/audio/speech", json=payload)
    except Exception as exc:
        logger.warning("Speaches TTS unreachable: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Local voice engine (speaches) unavailable: {exc}",
        )

    if resp.status_code != 200 or not resp.content:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Speaches TTS failed ({resp.status_code}): {resp.text[:240]}",
        )

    media_type = "audio/mpeg" if body.response_format == "mp3" else "audio/wav"
    headers = {
        "Cache-Control": "no-store",
        "X-AZARK-Voice-Provider": "speaches",
        "X-AZARK-Voice-Model": tts_model,
        "X-AZARK-Voice-Lang": lang,
    }
    if fallback_chain:
        headers["X-AZARK-Voice-Fallback"] = "->".join(fallback_chain + ["speaches"])

    return Response(content=resp.content, media_type=media_type, headers=headers)
