#!/usr/bin/env python3
"""AZARK hands-free offline voice daemon (Wake Word + VAD -> STT -> Operator -> TTS).

Pipeline (CPU-only, loopback-only by default, 0% GPU at idle):
    microphone -> wake-word / VAD segmentation -> Speaches STT (English)
    -> AZARK Operator ``POST /api/v1/operator/tasks`` -> Speaches TTS -> speaker

Request/response contract (verified read-only against
``backend/azark_backend/api/v1/operator_router.py``):
    POST /api/v1/operator/tasks   (Role.OPERATOR, header ``X-AZARK-API-KEY``)
    {"instruction": ..., "session_id": ...}
    -> {"status": "ok", "task": {..., "state": ..., "final_response": ...,
                                 "pending_approval_id": ...,
                                 "step_execution_output": {...}},
        "metadata": {"fast_path": true, "latency_ms": ...}}   # Fast-Path only

HARD SECURITY INVARIANT — Voice-No-Approval:
    Voice commands MUST NEVER approve or auto-grant PolicyGate write
    operations. When a task pauses for approval (``PAUSED_FOR_APPROVAL`` /
    ``pending_approval_id`` / ``requires_approval`` / any approval card),
    this daemon speaks ONLY a short notice telling the user to approve in
    the AZARK UI or via hardware key, and NEVER calls any approval,
    decision, resume or grant endpoint.

Configuration is environment-only (see ``VoiceConfig``); the API key is
never hardcoded. Audio packages are imported lazily so ``--dry-run-text``
and unit tests run with no microphone hardware.
"""

from __future__ import annotations

import argparse
import io
import logging
import os
import sys
import wave
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

# Allow running both as a script (``python azark_voice_daemon.py``) and as an
# import from the tests directory without installing a package.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from audio_pipeline import (  # noqa: E402
    BargeInEvent,
    SilenceSegmenter,
    audio_backends_available,
    chunk_sentences,
    clean_text_for_speech,
    import_onnxruntime,
    import_openwakeword,
    import_sounddevice,
    is_silent_frame,
    pcm16_to_wav,
)

logger = logging.getLogger("AZARK.VoiceDaemon")

OPERATOR_TASKS_PATH = "/api/v1/operator/tasks"

APPROVAL_NOTICE = (
    "This needs approval. Please approve it in the AZARK user interface "
    "or with your hardware key. I will not approve it by voice."
)
# Short alias used in docs/tests.
UI_APPROVAL_NOTICE = APPROVAL_NOTICE
APPROVAL_PROMPT = APPROVAL_NOTICE


def _env(name: str, default: str) -> str:
    value = os.environ.get(name, "").strip()
    return value if value else default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


@dataclass
class VoiceConfig:
    """Environment-driven daemon configuration (loopback-safe defaults)."""

    api_url: str = "http://127.0.0.1:8000"
    speaches_url: str = "http://127.0.0.1:18000"
    api_key: str = ""
    wake_model: str = "hey_jarvis"
    wakeword_framework: str = "onnx"
    stt_model: str = "Systran/faster-whisper-small"
    tts_model: str = "speaches-ai/Kokoro-82M-v1.0-ONNX-fp16"
    tts_voice: str = "af_heart"
    session_id: str = "voice-daemon"
    sample_rate: int = 16000
    silence_ms: float = 800.0
    max_record_s: float = 15.0
    http_timeout_s: float = 180.0
    max_spoken_chars: int = 1500

    def __post_init__(self) -> None:
        self.api_url = self.api_url.rstrip("/")
        self.speaches_url = self.speaches_url.rstrip("/")

    @classmethod
    def from_env(cls) -> "VoiceConfig":
        return cls(
            api_url=_env("AZARK_API_URL", "http://127.0.0.1:8000"),
            speaches_url=_env("AZARK_SPEACHES_URL", "http://127.0.0.1:18000"),
            api_key=os.environ.get("AZARK_API_KEY", "").strip(),
            wake_model=_env("AZARK_WAKE_MODEL", "hey_jarvis"),
            wakeword_framework=_env("AZARK_WAKEWORD_FRAMEWORK", "onnx").lower(),
            stt_model=_env("AZARK_STT_MODEL", "Systran/faster-whisper-small"),
            tts_model=_env("AZARK_TTS_MODEL", "speaches-ai/Kokoro-82M-v1.0-ONNX-fp16"),
            tts_voice=_env("AZARK_TTS_VOICE", "af_heart"),
            session_id=_env("AZARK_VOICE_SESSION_ID", "voice-daemon"),
            sample_rate=_env_int("AZARK_VOICE_SAMPLE_RATE", 16000),
            silence_ms=_env_float("AZARK_VOICE_SILENCE_MS", 800.0),
            max_record_s=_env_float("AZARK_VOICE_MAX_RECORD_S", 15.0),
            http_timeout_s=_env_float("AZARK_VOICE_HTTP_TIMEOUT_S", 180.0),
        )

    def operator_headers(self) -> Dict[str, str]:
        headers: Dict[str, str] = {}
        if self.api_key:
            headers["X-AZARK-API-KEY"] = self.api_key
        return headers


# ---------------------------------------------------------------------------
# HTTP helpers (httpx lazily; injectable client for offline tests)
# ---------------------------------------------------------------------------


class VoiceHTTPError(RuntimeError):
    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _default_http_client(timeout: float):
    import httpx

    return httpx.Client(timeout=timeout)


class _LazyClientMixin:
    def __init__(self, http_client: Any = None, timeout: float = 180.0) -> None:
        self._http_client = http_client
        self._timeout = timeout
        self._owned_client = None

    def _client(self):
        if self._http_client is not None:
            return self._http_client
        if self._owned_client is None:
            self._owned_client = _default_http_client(self._timeout)
        return self._owned_client

    def close(self) -> None:
        if self._owned_client is not None:
            try:
                self._owned_client.close()
            except Exception:
                pass
            self._owned_client = None


def _response_json(resp: Any) -> Dict[str, Any]:
    try:
        data = resp.json()
    except Exception as exc:
        raise VoiceHTTPError(f"Non-JSON response: {exc}") from exc
    return data if isinstance(data, dict) else {"value": data}


def _check_status(resp: Any, what: str) -> bool:
    status = getattr(resp, "status_code", None)
    if status != 200:
        detail = ""
        try:
            detail = str(getattr(resp, "text", ""))[:240]
        except Exception:
            detail = ""
        raise VoiceHTTPError(f"{what} failed (HTTP {status}): {detail}", status_code=status)
    return True


# ---------------------------------------------------------------------------
# Approval detection — the Voice-No-Approval invariant starts here.
# ---------------------------------------------------------------------------

_AWAITING_STATES = {
    "PAUSED_FOR_APPROVAL",
    "AWAITING_APPROVAL",
    "WAITING_FOR_APPROVAL",
    "PENDING_APPROVAL",
}
_AWAITING_STATUS_VALUES = {
    "awaiting_approval",
    "waiting_for_approval",
    "pending_approval",
    "paused_for_approval",
    "requires_approval",
}


def _scan_awaiting(obj: Any, depth: int = 0) -> bool:
    if depth > 8:
        return False
    if isinstance(obj, dict):
        for key, value in obj.items():
            lkey = str(key).strip().lower()
            if lkey in ("pending_approval_id", "approval_request_id") and value:
                return True
            if lkey in ("requires_approval", "awaiting_approval", "needs_approval") and value is True:
                return True
            if lkey in ("pending_approval", "approval_card", "pending_approval_card") and value:
                return True
            if lkey == "state" and isinstance(value, str) and value.strip().upper() in _AWAITING_STATES:
                return True
            if lkey == "status" and isinstance(value, str) and value.strip().lower() in _AWAITING_STATUS_VALUES:
                return True
            if _scan_awaiting(value, depth + 1):
                return True
    elif isinstance(obj, (list, tuple)):
        return any(_scan_awaiting(v, depth + 1) for v in obj)
    return False


def is_awaiting_approval(payload: Any) -> bool:
    """True if an Operator response/task indicates a pending PolicyGate approval."""
    return _scan_awaiting(payload)


# Aliases
requires_approval = is_awaiting_approval
is_awaiting_approval_response = is_awaiting_approval


def extract_spoken_reply(payload: Any) -> str:
    """Distil an Operator submit-task JSON response into one speakable reply.

    Awaiting-approval responses ALWAYS yield only ``APPROVAL_NOTICE`` — the
    pending task's own response text is never spoken on that branch.
    """
    if is_awaiting_approval(payload):
        return APPROVAL_NOTICE
    if not isinstance(payload, dict):
        return "AZARK returned an unexpected response."
    task = payload.get("task") if isinstance(payload.get("task"), dict) else {}
    final = task.get("final_response") or payload.get("final_response")
    if isinstance(final, str) and final.strip():
        cleaned = clean_text_for_speech(final)
        if cleaned:
            return cleaned
    error = task.get("error_message") or payload.get("error_message")
    if isinstance(error, str) and error.strip():
        return clean_text_for_speech(f"AZARK reported a problem. {error}") or "AZARK reported a problem."
    state = str(task.get("state") or payload.get("state") or "").strip()
    if state.upper() == "COMPLETED":
        return "Task completed."
    if state:
        return f"Task state: {state.replace('_', ' ').lower()}."
    return "Task submitted."


# Aliases
spoken_reply_from_response = extract_spoken_reply
response_to_spoken_text = extract_spoken_reply


def build_operator_payload(instruction: str, session_id: str = "voice-daemon") -> Dict[str, Any]:
    """Exact request body for POST /api/v1/operator/tasks."""
    return {"instruction": instruction, "session_id": session_id}


# ---------------------------------------------------------------------------
# Operator + Speaches clients
# ---------------------------------------------------------------------------


class OperatorClient(_LazyClientMixin):
    """Thin client for the real Operator submit-task endpoint. Never approves."""

    def __init__(self, config: VoiceConfig, http_client: Any = None) -> None:
        super().__init__(http_client=http_client, timeout=config.http_timeout_s)
        self.config = config

    def submit_task(self, instruction: str) -> Dict[str, Any]:
        url = f"{self.config.api_url}{OPERATOR_TASKS_PATH}"
        resp = self._client().post(
            url,
            json=build_operator_payload(instruction, self.config.session_id),
            headers=self.config.operator_headers(),
        )
        _check_status(resp, "Operator submit-task")
        return _response_json(resp)

    # Alias matching the endpoint name
    submit = submit_task


class SpeachesClient(_LazyClientMixin):
    """Local Speaches STT/TTS client (English-locked STT)."""

    def __init__(self, config: VoiceConfig, http_client: Any = None) -> None:
        super().__init__(http_client=http_client, timeout=config.http_timeout_s)
        self.config = config

    def transcribe(self, wav_bytes: bytes) -> str:
        """Transcribe WAV bytes to English text via Speaches faster-whisper."""
        resp = self._client().post(
            f"{self.config.speaches_url}/v1/audio/transcriptions",
            data={
                "model": self.config.stt_model,
                "language": "en",
                "temperature": "0",
            },
            files={"file": ("command.wav", wav_bytes, "audio/wav")},
        )
        _check_status(resp, "Speaches STT")
        text = str(_response_json(resp).get("text") or "").strip()
        return text

    def synthesize(self, text: str) -> bytes:
        """Synthesize one text chunk to WAV bytes via Speaches Kokoro TTS."""
        resp = self._client().post(
            f"{self.config.speaches_url}/v1/audio/speech",
            json={
                "model": self.config.tts_model,
                "voice": self.config.tts_voice,
                "input": text,
                "response_format": "wav",
                "speed": 1.0,
            },
        )
        _check_status(resp, "Speaches TTS")
        content = getattr(resp, "content", b"") or b""
        return bytes(content)

    # Alias
    speak_text = synthesize

    def check_health(self) -> bool:
        resp = self._client().get(f"{self.config.speaches_url}/health")
        return getattr(resp, "status_code", None) == 200


# Aliases
AzarkOperatorClient = OperatorClient
VoiceEngineClient = SpeachesClient


# ---------------------------------------------------------------------------
# Wake-word / VAD listening (real hardware path; lazily imported, CPU-only)
# ---------------------------------------------------------------------------


class WakeWordDetector:
    """openWakeWord spotter with a pure-energy VAD fallback for recording.

    ``listen_once`` returns one utterance as PCM16 bytes. Without
    openWakeWord (or a microphone), it raises a clear RuntimeError so the
    daemon can fall back to ``--dry-run-text`` instead of crashing mutely.
    """

    def __init__(
        self,
        config: VoiceConfig,
        wake_model_name: str = "hey_jarvis",
        threshold: float = 0.5,
    ) -> None:
        self.config = config
        self.wake_model_name = wake_model_name or config.wake_model
        self.threshold = threshold
        self._model = None
        self._model_tried = False

    def _load_model(self):
        if self._model_tried:
            return self._model
        self._model_tried = True
        module = import_openwakeword()
        if module is None:
            logger.warning("openwakeword not installed; wake-word spotting disabled (VAD-only mode)")
            return None
        try:
            from openwakeword.model import Model  # type: ignore

            framework = self.config.wakeword_framework
            model_options = {"wakeword_models": [self.wake_model_name]}
            try:
                self._model = Model(**model_options, inference_framework=framework)
            except Exception:
                if framework != "onnx" or import_onnxruntime() is not None:
                    raise
                logger.warning("onnxruntime unavailable; trying openWakeWord tflite backend")
                self._model = Model(**model_options, inference_framework="tflite")
        except Exception as exc:  # pragma: no cover - depends on installed version
            logger.warning("Could not load openWakeWord model: %s", exc)
            self._model = None
        return self._model

    def is_wake_frame(self, pcm_frame: bytes) -> bool:
        """Score one 16kHz PCM16 frame against the wake model (False if unavailable)."""
        model = self._load_model()
        if model is None:
            return False
        try:
            import numpy as np  # type: ignore

            samples = np.frombuffer(pcm_frame, dtype=np.int16).astype(np.float32) / 32768.0
            scores = model.predict(samples)
            if isinstance(scores, dict):
                value = scores.get(self.wake_model_name)
                if value is None and scores:
                    value = next(iter(scores.values()))
                return float(value or 0.0) >= self.threshold
            return float(scores or 0.0) >= self.threshold if not hasattr(scores, "__iter__") else False
        except Exception as exc:  # pragma: no cover - hardware/version dependent
            logger.debug("Wake-word scoring failed: %s", exc)
            return False

    def listen_once(self, stream=None) -> bytes:
        """Record one utterance after wake/VAD trigger. Raises without a mic."""
        sd = import_sounddevice()
        if sd is None:
            raise RuntimeError(
                "sounddevice is not installed; install clients/voice/requirements.txt "
                "or use --dry-run-text"
            )
        segmenter = SilenceSegmenter(
            sample_rate=self.config.sample_rate,
            silence_ms=self.config.silence_ms,
            max_record_s=self.config.max_record_s,
        )
        frame_ms = 30
        frame_len = int(self.config.sample_rate * frame_ms / 1000)
        owns_stream = stream is None
        if owns_stream:
            stream = sd.InputStream(
                samplerate=self.config.sample_rate,
                channels=1,
                dtype="int16",
                blocksize=frame_len,
            )
            stream.start()
        try:
            woken = self._load_model() is None  # VAD-only fallback: listen immediately
            while True:
                data, _overflowed = stream.read(frame_len)
                pcm = bytes(data.tobytes() if hasattr(data, "tobytes") else data)
                if not woken and self.is_wake_frame(pcm):
                    woken = True
                if woken:
                    done = segmenter.feed(pcm)
                    if done:
                        return done
        finally:
            if owns_stream:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Daemon core
# ---------------------------------------------------------------------------


@dataclass
class CommandResult:
    instruction: str
    spoken_text: str
    response: Dict[str, Any] = field(default_factory=dict)
    awaiting_approval: bool = False
    spoken_chunks: List[str] = field(default_factory=list)


class VoiceDaemon:
    """Wake/VAD -> STT (en) -> Operator -> TTS loop with barge-in support."""

    def __init__(
        self,
        config: Optional[VoiceConfig] = None,
        http_client: Any = None,
        player: Optional[Callable[[bytes], None]] = None,
        stop_event: Optional[BargeInEvent] = None,
    ) -> None:
        self.config = config or VoiceConfig.from_env()
        self._http_client = http_client
        self.operator = OperatorClient(self.config, http_client=http_client)
        self.speaches = SpeachesClient(self.config, http_client=http_client)
        self._player = player
        self.stop_event = stop_event or BargeInEvent()
        self._played_texts: List[str] = []

    # -- speaking ---------------------------------------------------------
    def _play_audio(self, audio_bytes: bytes) -> None:
        if self._player is not None:
            self._player(audio_bytes)
            return
        sd = import_sounddevice()
        if sd is None:
            logger.debug("sounddevice unavailable; TTS audio not played (%d bytes)", len(audio_bytes))
            return
        try:
            import io
            import wave

            import numpy as np  # type: ignore

            with wave.open(io.BytesIO(audio_bytes), "rb") as wav:
                frames = wav.readframes(wav.getnframes())
                rate = wav.getframerate()
                channels = wav.getnchannels()
            samples = np.frombuffer(frames, dtype=np.int16)
            if channels > 1:
                samples = samples.reshape(-1, channels)
            sd.play(samples, samplerate=rate, blocking=True)
            sd.wait()
        except Exception as exc:  # pragma: no cover - hardware dependent
            logger.warning("Audio playback failed: %s", exc)

    def speak(self, text: str) -> List[str]:
        """Speak ``text`` sentence-by-sentence; returns chunks actually spoken.

        Synthesis is lazy per chunk and the barge-in event is checked before
        every chunk, so pressing the interrupt (mic energy / key) halts the
        remaining queue immediately.
        """
        spoken: List[str] = []
        for chunk in chunk_sentences(text):
            if self.stop_event.is_set():
                break
            audio = self.speaches.synthesize(chunk)
            if self.stop_event.is_set():
                break
            self._play_audio(audio)
            spoken.append(chunk)
            self._played_texts.append(chunk)
        return spoken

    # -- command handling ---------------------------------------------------
    def handle_text_command(
        self,
        text: str,
        speak: bool = True,
    ) -> CommandResult:
        """Dispatch one English text command to Operator and speak the reply.

        PolicyGate invariant: awaiting-approval responses produce ONLY
        ``APPROVAL_NOTICE`` and no approval endpoint is ever contacted.
        """
        instruction = (text or "").strip()
        if not instruction:
            spoken_text = "Please say a command after the wake word."
            chunks = self.speak(spoken_text) if speak else []
            return CommandResult(instruction="", spoken_text=spoken_text, spoken_chunks=chunks)
        if not self.config.api_key:
            logger.warning(
                "AZARK_API_KEY is not configured; Operator call will likely be rejected (401)"
            )
        payload = self.operator.submit_task(instruction)
        awaiting = is_awaiting_approval(payload)
        spoken_text = APPROVAL_NOTICE if awaiting else extract_spoken_reply(payload)
        chunks = self.speak(spoken_text) if speak else []
        return CommandResult(
            instruction=instruction,
            spoken_text=spoken_text,
            response=payload,
            awaiting_approval=awaiting,
            spoken_chunks=chunks,
        )

    # Alias names
    process_text_command = handle_text_command
    handle_command = handle_text_command

    def process_audio(self, wav_bytes: bytes, speak: bool = True) -> CommandResult:
        """Transcribe one WAV utterance (English) and dispatch it."""
        try:
            with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
                pcm = wav.readframes(wav.getnframes())
        except (wave.Error, EOFError):
            pcm = None
        if pcm is not None and is_silent_frame(pcm):
            logger.debug("Ignoring audio below the silence energy threshold")
            return CommandResult(instruction="", spoken_text="")

        text = self.speaches.transcribe(wav_bytes)
        if not text or not any(character.isalnum() for character in text):
            logger.debug("Ignoring empty or punctuation-only STT transcript")
            return CommandResult(instruction="", spoken_text="")
        return self.handle_text_command(text, speak=speak)

    # Alias
    handle_audio = process_audio

    def run_once(self, detector: Optional[WakeWordDetector] = None) -> Optional[CommandResult]:
        """Listen for one wake-triggered utterance and handle it."""
        detector = detector or WakeWordDetector(self.config)
        pcm = detector.listen_once()
        wav = pcm16_to_wav(pcm, sample_rate=self.config.sample_rate)
        return self.process_audio(wav)

    def run_forever(self, detector: Optional[WakeWordDetector] = None) -> None:  # pragma: no cover - interactive loop
        detector = detector or WakeWordDetector(self.config)
        logger.info("AZARK voice daemon listening (wake=%s, api=%s, speaches=%s)",
                    self.config.wake_model, self.config.api_url, self.config.speaches_url)
        while not self.stop_event.is_set():
            try:
                result = self.run_once(detector)
                if result is not None and result.instruction:
                    print(f"[azark-voice] heard: {result.instruction!r} -> {result.spoken_text}")
            except KeyboardInterrupt:
                break
            except Exception as exc:
                logger.warning("Voice loop iteration failed: %s", exc)


# Aliases
AzarkVoiceDaemon = VoiceDaemon
Daemon = VoiceDaemon


def check_reachability(config: Optional[VoiceConfig] = None, http_client: Any = None) -> Dict[str, Any]:
    """Verify AZARK (port 8000) and Speaches loopback reachability via GETs."""
    config = config or VoiceConfig.from_env()
    client = http_client
    owned = None
    if client is None:
        owned = _default_http_client(10.0)
        client = owned
    results: Dict[str, Any] = {}
    try:
        try:
            resp = client.get(f"{config.api_url}/openapi.json")
            results["azark"] = getattr(resp, "status_code", None) == 200
            results["azark_status"] = getattr(resp, "status_code", None)
        except Exception as exc:
            results["azark"] = False
            results["azark_error"] = str(exc)
        try:
            resp = client.get(f"{config.speaches_url}/health")
            results["speaches"] = getattr(resp, "status_code", None) == 200
            results["speaches_status"] = getattr(resp, "status_code", None)
        except Exception as exc:
            results["speaches"] = False
            results["speaches_error"] = str(exc)
    finally:
        if owned is not None:
            try:
                owned.close()
            except Exception:
                pass
    results["ok"] = bool(results.get("azark") and results.get("speaches"))
    return results


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="azark-voice-daemon",
        description="Offline Wake Word voice daemon for AZARK Operator (no voice approvals, ever).",
    )
    parser.add_argument(
        "--dry-run-text",
        metavar="TEXT",
        default=None,
        help="Dispatch TEXT to AZARK Operator without a microphone and print the spoken reply",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify Speaches and AZARK loopback reachability, then exit",
    )
    parser.add_argument(
        "--speak",
        action="store_true",
        help="With --dry-run-text, also synthesize+play the reply (default: print only)",
    )
    parser.add_argument(
        "--listen",
        action="store_true",
        help="Run the live wake-word/VAD listening loop (requires microphone + sounddevice)",
    )
    return parser


def main(argv: Optional[List[str]] = None, daemon: Optional[VoiceDaemon] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    config = VoiceConfig.from_env()

    if args.check:
        results = check_reachability(config, http_client=getattr(daemon, "_http_client", None) if daemon else None)
        print(f"AZARK    {config.api_url}      reachable={results.get('azark')} status={results.get('azark_status', results.get('azark_error', ''))}")
        print(f"Speaches {config.speaches_url} reachable={results.get('speaches')} status={results.get('speaches_status', results.get('speaches_error', ''))}")
        print(f"backends {audio_backends_available()}")
        return 0 if results.get("ok") else 1

    daemon = daemon or VoiceDaemon(config)
    if args.dry_run_text is not None:
        result = daemon.handle_text_command(args.dry_run_text, speak=args.speak)
        print(result.spoken_text)
        return 0

    if args.listen:
        daemon.run_forever()  # pragma: no cover - interactive hardware loop
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
