"""
Offline unit tests for the AZARK voice daemon (no microphone, no GPU).

All HTTP traffic is served by an in-memory fake client that records every
call, which is how the PolicyGate tests prove the daemon makes ZERO calls
to any approval/decision/resume endpoint.
"""

from __future__ import annotations

import io
import sys
import threading
import types
import wave
from pathlib import Path

import pytest

VOICE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(VOICE_DIR))

import azark_voice_daemon as daemon_mod  # noqa: E402
from audio_pipeline import (  # noqa: E402
    BargeInEvent,
    QueuedSpeechPlayer,
    chunk_sentences,
    clean_text_for_speech,
    pcm16_to_wav,
    segment_silence,
    speak_chunks,
)
from azark_voice_daemon import (  # noqa: E402
    APPROVAL_NOTICE,
    VoiceConfig,
    VoiceDaemon,
    extract_spoken_reply,
    is_awaiting_approval,
)

DUMMY_KEY = "dummy-operator-key-for-tests"


class FakeResponse:
    def __init__(self, status_code=200, json_data=None, content=b""):
        self.status_code = status_code
        self._json = json_data
        self.content = content
        self.text = "" if json_data is None else str(json_data)

    def json(self):
        return self._json


class FakeHTTPClient:
    """Records every call and routes Operator/Speaches requests in-memory."""

    def __init__(self, operator_payload=None, stt_text="system status"):
        self.calls = []
        self.operator_payload = operator_payload or {}
        self.stt_text = stt_text

    def post(self, url, json=None, data=None, files=None, headers=None, **kwargs):
        self.calls.append(
            {"method": "POST", "url": url, "json": json, "data": data, "files": files, "headers": headers}
        )
        if url.endswith("/v1/audio/speech"):
            return FakeResponse(200, content=b"FAKE-WAV:" + str(json["input"]).encode())
        if url.endswith("/v1/audio/transcriptions"):
            return FakeResponse(200, json_data={"text": self.stt_text})
        if "/api/v1/operator/tasks" in url:
            return FakeResponse(200, json_data=self.operator_payload)
        return FakeResponse(404, json_data={"detail": "not found"})

    def get(self, url, **kwargs):
        self.calls.append({"method": "GET", "url": url})
        return FakeResponse(200, json_data={})

    def urls(self):
        return [c["url"] for c in self.calls]

    def speech_inputs(self):
        return [c["json"]["input"] for c in self.calls if "/v1/audio/speech" in c["url"]]

    def operator_calls(self):
        return [c for c in self.calls if "/api/v1/operator/tasks" in c["url"]]


def make_daemon(operator_payload, player=None, stt_text="system status"):
    http = FakeHTTPClient(operator_payload=operator_payload, stt_text=stt_text)
    config = VoiceConfig(api_key=DUMMY_KEY)
    played: list[bytes] = []
    daemon = VoiceDaemon(config=config, http_client=http, player=player or played.append)
    return daemon, http, played


FAST_PATH_PAYLOAD = {
    "status": "ok",
    "task": {
        "task_id": "task-fast-1",
        "state": "COMPLETED",
        "final_response": (
            "## Enabled MCP servers\n\n"
            "| Server | Read-only | Allowed tools |\n"
            "|---|---|---|\n"
            "| serena_ro | yes | 5 |\n"
            "| context7_ro | yes | 3 |"
        ),
        "pending_approval_id": None,
        "step_execution_output": {
            "fast_path": True,
            "read_only": True,
            "intent": "mcp_servers",
            "latency_ms": 4.2,
        },
    },
    "metadata": {"fast_path": True, "latency_ms": 4.2},
}


# ---------------------------------------------------------------------------
# PCM16 WAV + sentence chunking + VAD
# ---------------------------------------------------------------------------


def test_pcm16_wav_header_is_valid():
    pcm = b"\x01\x00\xff\x7f" * 400  # 800 samples (1600 bytes)
    wav_bytes = pcm16_to_wav(pcm, sample_rate=16000, channels=1)
    assert wav_bytes[:4] == b"RIFF" and wav_bytes[8:12] == b"WAVE"
    with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == 16000
        assert wav.getnframes() == 800
        assert wav.readframes(800) == pcm


def test_pcm16_wav_drops_trailing_half_sample():
    wav_bytes = pcm16_to_wav(b"\x00\x00\x01", sample_rate=16000)
    with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
        assert wav.getnframes() == 1


def test_sentence_chunking_splits_and_caps_length():
    text = "Hello world. This is a test! Is three going? " + ("word " * 80)
    chunks = chunk_sentences(text, max_chars=120)
    assert chunks[0] == "Hello world."
    assert chunks[1] == "This is a test!"
    assert chunks[2] == "Is three going?"
    assert all(len(c) <= 120 for c in chunks)
    assert chunk_sentences("") == []
    assert chunk_sentences("   ") == []


def test_clean_text_for_speech_strips_markdown():
    spoken = clean_text_for_speech(FAST_PATH_PAYLOAD["task"]["final_response"])
    assert "serena_ro" in spoken and "context7_ro" in spoken
    for token in ("|", "##", "**", "---"):
        assert token not in spoken


def test_silence_vad_segments_on_silence_and_caps_length():
    loud = b"\x10\x27" * 480  # 30ms frame at 16kHz, loud
    quiet = b"\x00\x00" * 480
    segments = segment_silence([quiet, loud, loud, quiet, quiet], silence_ms=60)
    assert len(segments) == 1
    assert len(segments[0]) == 4 * 480 * 2  # 2 loud + leading-trailing captured frames
    # Hard cap: continuous speech is flushed at max_record_s even without silence.
    capped = segment_silence([loud] * 10, silence_ms=100000, max_record_s=0.09)
    assert capped and len(capped[0]) == 3 * 480 * 2


# ---------------------------------------------------------------------------
# Config / payload contract
# ---------------------------------------------------------------------------


def test_config_defaults_and_env_overrides(monkeypatch):
    for name in (
        "AZARK_API_URL", "AZARK_SPEACHES_URL", "AZARK_API_KEY", "AZARK_WAKE_MODEL",
        "AZARK_WAKEWORD_FRAMEWORK", "AZARK_STT_MODEL", "AZARK_TTS_MODEL", "AZARK_TTS_VOICE",
    ):
        monkeypatch.delenv(name, raising=False)
    cfg = VoiceConfig.from_env()
    assert cfg.api_url == "http://127.0.0.1:8000"
    assert cfg.speaches_url == "http://127.0.0.1:18000"
    assert cfg.api_key == ""
    assert cfg.wake_model == "hey_jarvis"
    assert cfg.wakeword_framework == "onnx"
    assert cfg.stt_model == "Systran/faster-whisper-small"
    assert cfg.tts_model == "speaches-ai/Kokoro-82M-v1.0-ONNX-fp16"
    assert cfg.tts_voice == "af_heart"

    monkeypatch.setenv("AZARK_API_KEY", DUMMY_KEY)
    monkeypatch.setenv("AZARK_SPEACHES_URL", "http://127.0.0.1:18000")
    monkeypatch.setenv("AZARK_WAKEWORD_FRAMEWORK", "tflite")
    cfg2 = VoiceConfig.from_env()
    assert cfg2.api_key == DUMMY_KEY
    assert cfg2.speaches_url == "http://127.0.0.1:18000"
    assert cfg2.wakeword_framework == "tflite"
    assert daemon_mod.build_operator_payload("list mcp servers") == {
        "instruction": "list mcp servers",
        "session_id": "voice-daemon",
    }


def test_wakeword_model_explicitly_uses_onnx_by_default(monkeypatch):
    calls = []

    class FakeModel:
        def __init__(self, **kwargs):
            calls.append(kwargs)

    monkeypatch.setattr(daemon_mod, "import_openwakeword", lambda: object())
    monkeypatch.setitem(sys.modules, "openwakeword.model", types.SimpleNamespace(Model=FakeModel))

    detector = daemon_mod.WakeWordDetector(VoiceConfig())
    assert detector._load_model() is not None
    assert calls == [{"wakeword_models": ["hey_jarvis"], "inference_framework": "onnx"}]


# ---------------------------------------------------------------------------
# Fast-Path reply spoken cleanly, exact Operator payload/header
# ---------------------------------------------------------------------------


def test_fast_path_response_is_spoken_cleanly():
    daemon, http, played = make_daemon(FAST_PATH_PAYLOAD)
    result = daemon.handle_text_command("list mcp servers")

    assert not result.awaiting_approval
    assert "serena_ro" in result.spoken_text
    assert "context7_ro" in result.spoken_text
    for token in ("|", "##", "**"):
        assert token not in result.spoken_text

    # Spoken audio chunks are exactly the cleaned sentences, in order.
    assert http.speech_inputs() == result.spoken_chunks
    assert len(played) == len(result.spoken_chunks) >= 1
    assert " ".join(result.spoken_chunks) == result.spoken_text

    # Exact real Operator contract: one POST, correct path/payload/header.
    ops = http.operator_calls()
    assert len(ops) == 1
    assert ops[0]["url"] == "http://127.0.0.1:8000/api/v1/operator/tasks"
    assert ops[0]["json"] == {"instruction": "list mcp servers", "session_id": "voice-daemon"}
    assert ops[0]["headers"] == {"X-AZARK-API-KEY": DUMMY_KEY}


def test_process_audio_enforces_english_stt():
    daemon, http, played = make_daemon(FAST_PATH_PAYLOAD, stt_text="list mcp servers")
    wav_bytes = pcm16_to_wav(b"\x10\x27" * 1600)
    result = daemon.process_audio(wav_bytes)

    stt_calls = [c for c in http.calls if "/v1/audio/transcriptions" in c["url"]]
    assert len(stt_calls) == 1
    assert stt_calls[0]["data"]["language"] == "en"
    assert stt_calls[0]["data"]["model"] == "Systran/faster-whisper-small"
    filename, body, content_type = stt_calls[0]["files"]["file"]
    assert filename == "command.wav" and content_type == "audio/wav"
    assert body[:4] == b"RIFF"
    assert result.instruction == "list mcp servers"
    assert len(played) >= 1


@pytest.mark.parametrize("transcript", ["", "  \t\n", "...?!", "—"])
def test_empty_or_punctuation_transcript_is_silently_ignored(transcript):
    daemon, http, played = make_daemon(FAST_PATH_PAYLOAD, stt_text=transcript)
    wav_bytes = pcm16_to_wav(b"\x10\x27" * 1600)

    result = daemon.process_audio(wav_bytes)

    assert result.instruction == ""
    assert result.spoken_text == ""
    assert http.speech_inputs() == []
    assert http.operator_calls() == []
    assert played == []


def test_silent_audio_is_ignored_before_stt_tts_and_operator():
    daemon, http, played = make_daemon(FAST_PATH_PAYLOAD, stt_text="list mcp servers")
    wav_bytes = pcm16_to_wav(b"\x00\x00" * 1600)

    result = daemon.process_audio(wav_bytes)

    assert result.instruction == ""
    assert result.spoken_text == ""
    assert http.urls() == []
    assert played == []


# ---------------------------------------------------------------------------
# HARD INVARIANT: awaiting-approval => ONLY the UI notice, ZERO approval calls
# ---------------------------------------------------------------------------

AWAITING_PAYLOADS = [
    {
        "status": "ok",
        "task": {
            "state": "PAUSED_FOR_APPROVAL",
            "pending_approval_id": "req-dummy-1",
            "final_response": "SECRET-WRITE-PLAN must never be spoken by voice",
        },
    },
    {
        "status": "ok",
        "task": {"state": "PAUSED_FOR_APPROVAL", "requires_approval": True},
        "metadata": {"requires_approval": True},
    },
    {
        "status": "awaiting_approval",
        "task": {"state": "AWAITING_APPROVAL", "approval_request_id": "req-dummy-3"},
    },
]


@pytest.mark.parametrize("payload", AWAITING_PAYLOADS)
def test_awaiting_approval_speaks_only_ui_notice_and_never_approves(payload):
    daemon, http, played = make_daemon(payload)
    result = daemon.handle_text_command("create a workflow")

    assert result.awaiting_approval is True
    # ONLY the short UI-approval notice is spoken — nothing from the task.
    assert result.spoken_text == APPROVAL_NOTICE
    assert http.speech_inputs() == chunk_sentences(APPROVAL_NOTICE)
    assert "SECRET-WRITE-PLAN" not in " ".join(http.speech_inputs())
    assert "approve it in the AZARK user interface" in APPROVAL_NOTICE
    assert "hardware key" in APPROVAL_NOTICE

    # ZERO approval/decision/resume/grant calls of any kind.
    joined_urls = " ".join(http.urls()).lower()
    for forbidden in ("decision", "/resume", "approve", "permissions", "grant", "/boost"):
        assert forbidden not in joined_urls, forbidden
    # The only Operator call ever made is the initial submit-task POST.
    assert len(http.operator_calls()) == 1
    assert "/api/v1/operator/tasks" in http.operator_calls()[0]["url"]


def test_awaiting_approval_detection_negatives():
    assert is_awaiting_approval(FAST_PATH_PAYLOAD) is False
    assert is_awaiting_approval({"task": {"state": "COMPLETED", "pending_approval_id": None}}) is False
    assert extract_spoken_reply(FAST_PATH_PAYLOAD).startswith("Enabled MCP servers")


# ---------------------------------------------------------------------------
# Barge-in halts queued TTS immediately
# ---------------------------------------------------------------------------


def test_barge_in_event_halts_queued_speech_player():
    event = BargeInEvent()
    synthesized: list[str] = []
    played: list[bytes] = []

    def synthesize(text):
        synthesized.append(text)
        return text.encode()

    def play(audio):
        played.append(audio)
        event.request_stop()  # user barges in during first sentence

    player = QueuedSpeechPlayer(synthesize, play, event)
    count = player.speak_text("First sentence. Second sentence. Third sentence. Fourth.")
    assert count == 1
    assert played == [b"First sentence."]
    assert synthesized == ["First sentence."]  # lazy: rest never synthesized


def test_barge_in_stop_event_halts_daemon_speech():
    holder: dict = {}
    played: list[bytes] = []

    def player(audio):
        played.append(audio)
        holder["daemon"].stop_event.request_stop()

    daemon, http, _unused = make_daemon(FAST_PATH_PAYLOAD, player=player)
    holder["daemon"] = daemon
    result = daemon.handle_text_command("list mcp servers", speak=True)

    assert len(result.spoken_chunks) == 1
    assert len(played) == 1
    assert len(http.speech_inputs()) == 1  # remaining queue never synthesized


def test_speak_chunks_respects_preset_stop_event():
    event = threading.Event()
    event.set()
    played: list[bytes] = []
    assert speak_chunks([b"a", b"b"], played.append, event) == 0
    assert played == []


# ---------------------------------------------------------------------------
# CLI: --dry-run-text dispatch (print-only) and --check reachability
# ---------------------------------------------------------------------------


def test_cli_dry_run_text_dispatches_without_speaking(capsys):
    daemon, http, played = make_daemon(FAST_PATH_PAYLOAD)
    rc = daemon_mod.main(["--dry-run-text", "list mcp servers"], daemon=daemon)
    assert rc == 0
    out = capsys.readouterr().out
    assert "serena_ro" in out
    assert len(http.operator_calls()) == 1
    assert http.speech_inputs() == []  # print-only unless --speak
    assert played == []


def test_cli_check_reports_reachability(capsys):
    daemon, http, _played = make_daemon(FAST_PATH_PAYLOAD)
    rc = daemon_mod.main(["--check"], daemon=daemon)
    assert rc == 0
    out = capsys.readouterr().out
    assert "reachable=True" in out
    urls = http.urls()
    assert any(u.endswith("/openapi.json") for u in urls)
    assert any(u.endswith("/health") for u in urls)
