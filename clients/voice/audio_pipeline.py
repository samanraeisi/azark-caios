"""Pure-Python audio helpers for the AZARK offline voice daemon.

Everything in this module is standard-library only so unit tests run on a
machine with no microphone, no PortAudio/WASAPI device and no GPU:

* PCM16 -> WAV encoding for the Speaches STT endpoint
* silence-based VAD segmentation (end-of-speech after ``silence_ms`` of
  quiet, hard cap at ``max_record_s``)
* sentence chunking for low-latency streaming TTS
* a thread-safe barge-in stop event / queued-speech player

Optional hardware packages (``sounddevice``, ``openwakeword``,
``onnxruntime``) are imported lazily and never at module import time.
"""

from __future__ import annotations

import io
import math
import re
import threading
import wave
from array import array
from typing import Callable, List, Optional, Sequence

DEFAULT_SAMPLE_RATE = 16000
DEFAULT_CHANNELS = 1
DEFAULT_SILENCE_MS = 800
DEFAULT_MAX_RECORD_S = 15.0
FRAME_MS = 30


# ---------------------------------------------------------------------------
# Lazy optional imports
# ---------------------------------------------------------------------------


def import_sounddevice():
    """Return the sounddevice module, or None when unavailable (tests/CI)."""
    try:
        import sounddevice  # type: ignore

        return sounddevice
    except Exception:
        return None


def import_openwakeword():
    """Return the openwakeword module, or None when unavailable."""
    try:
        import openwakeword  # type: ignore

        return openwakeword
    except Exception:
        return None


def import_onnxruntime():
    """Return the onnxruntime module, or None when unavailable."""
    try:
        import onnxruntime  # type: ignore

        return onnxruntime
    except Exception:
        return None


def audio_backends_available() -> dict:
    """Report (without importing audio stacks eagerly) what is installed."""
    return {
        "sounddevice": import_sounddevice() is not None,
        "openwakeword": import_openwakeword() is not None,
        "onnxruntime": import_onnxruntime() is not None,
    }


# ---------------------------------------------------------------------------
# PCM16 helpers
# ---------------------------------------------------------------------------


def pcm16_to_wav(
    pcm_bytes: bytes,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    channels: int = DEFAULT_CHANNELS,
) -> bytes:
    """Wrap raw signed-16-bit little-endian PCM in a canonical WAV container."""
    if len(pcm_bytes) % 2:
        pcm_bytes = pcm_bytes[:-1]  # drop a trailing half-sample
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm_bytes)
    return buffer.getvalue()


# Aliases for callers used to other naming conventions.
encode_pcm16_wav = pcm16_to_wav
pcm_to_wav = pcm16_to_wav
encode_wav = pcm16_to_wav


def frame_rms(pcm_bytes: bytes) -> float:
    """RMS amplitude of a PCM16 frame (0.0 for empty/odd-length input)."""
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable <= 0:
        return 0.0
    samples = array("h")
    samples.frombytes(pcm_bytes[:usable])
    return math.sqrt(sum(int(s) * int(s) for s in samples) / len(samples))


def is_silent_frame(pcm_bytes: bytes, threshold: float = 500.0) -> bool:
    """True when the frame RMS is at/below ``threshold`` (speech activity VAD)."""
    return frame_rms(pcm_bytes) <= threshold


# ---------------------------------------------------------------------------
# Silence-based VAD segmentation
# ---------------------------------------------------------------------------


class SilenceSegmenter:
    """Streaming silence VAD: feed PCM16 frames, get a finished utterance.

    A segment is emitted when speech has been seen and ``silence_ms`` of
    consecutive quiet frames follow (end-of-speech), or when the recording
    hits the ``max_record_s`` hard cap. Leading silence before any speech is
    discarded. ``feed`` returns the completed PCM bytes or ``None``.
    """

    def __init__(
        self,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        channels: int = DEFAULT_CHANNELS,
        silence_ms: float = DEFAULT_SILENCE_MS,
        max_record_s: float = DEFAULT_MAX_RECORD_S,
        silence_threshold: float = 500.0,
        frame_ms: int = FRAME_MS,
    ) -> None:
        self.sample_rate = sample_rate
        self.channels = channels
        self.silence_ms = float(silence_ms)
        self.max_record_s = float(max_record_s)
        self.silence_threshold = float(silence_threshold)
        self.frame_ms = int(frame_ms)
        self._buffer = bytearray()
        self._speech_seen = False
        self._silence_ms_run = 0.0

    @property
    def frame_bytes(self) -> int:
        return int(self.sample_rate * self.channels * 2 * self.frame_ms / 1000)

    @property
    def recorded_ms(self) -> float:
        return len(self._buffer) / (self.sample_rate * self.channels * 2) * 1000.0

    def reset(self) -> None:
        self._buffer.clear()
        self._speech_seen = False
        self._silence_ms_run = 0.0

    def flush(self) -> Optional[bytes]:
        """Return buffered speech (if any) and reset, regardless of trailing silence."""
        if not self._speech_seen or not self._buffer:
            self.reset()
            return None
        segment = bytes(self._buffer)
        self.reset()
        return segment

    def feed(self, pcm_bytes: bytes) -> Optional[bytes]:
        """Consume one PCM frame; return a completed segment or ``None``."""
        if not pcm_bytes:
            return None
        silent = is_silent_frame(pcm_bytes, self.silence_threshold)
        if silent and not self._speech_seen:
            return None  # leading silence: discard, keep waiting for speech
        self._buffer.extend(pcm_bytes)
        if silent:
            self._silence_ms_run += self.frame_ms
        else:
            self._speech_seen = True
            self._silence_ms_run = 0.0
        if self._silence_ms_run >= self.silence_ms:
            return self.flush()
        if self.recorded_ms >= self.max_record_s * 1000.0:
            return self.flush()
        return None


# Aliases
VadSegmenter = SilenceSegmenter
VoiceActivityDetector = SilenceSegmenter
SilenceVAD = SilenceSegmenter


def segment_silence(
    frames: Sequence[bytes],
    silence_ms: float = DEFAULT_SILENCE_MS,
    max_record_s: float = DEFAULT_MAX_RECORD_S,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    silence_threshold: float = 500.0,
) -> List[bytes]:
    """Offline helper: segment an iterable of PCM frames into utterances."""
    segmenter = SilenceSegmenter(
        sample_rate=sample_rate,
        silence_ms=silence_ms,
        max_record_s=max_record_s,
        silence_threshold=silence_threshold,
    )
    segments: List[bytes] = []
    for frame in frames:
        done = segmenter.feed(frame)
        if done:
            segments.append(done)
    tail = segmenter.flush()
    if tail:
        segments.append(tail)
    return segments


# ---------------------------------------------------------------------------
# Text preparation + sentence chunking for TTS
# ---------------------------------------------------------------------------

_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```")
_URL_RE = re.compile(r"https?://\S+")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+")


def clean_text_for_speech(text: str, max_chars: int = 1500) -> str:
    """Turn markdown-ish assistant text into concise speakable English.

    Table rows become comma-joined phrases, list markers/bold/headings are
    stripped, URLs/code fences are dropped, and the result is truncated on a
    word boundary. Empty input returns an empty string.
    """
    if not text:
        return ""
    cleaned = _CODE_BLOCK_RE.sub(" ", text)
    cleaned = _MD_LINK_RE.sub(r"\1", cleaned)
    cleaned = _URL_RE.sub("", cleaned)
    lines: List[str] = []
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line or _TABLE_SEPARATOR_RE.match(line):
            continue
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|") if c.strip()]
            line = ", ".join(cells)
        line = re.sub(r"^#{1,6}\s*", "", line)
        line = re.sub(r"^[-*•]\s*", "", line)
        line = re.sub(r"^\d+[.)]\s*", "", line)
        line = line.replace("**", "").replace("__", "").replace("`", "")
        line = re.sub(r"\s+", " ", line).strip()
        if line:
            lines.append(line if line.endswith((".", "!", "?")) else line + ".")
    spoken = re.sub(r"\s+", " ", " ".join(lines)).strip()
    if len(spoken) > max_chars:
        spoken = spoken[:max_chars].rsplit(" ", 1)[0].strip()
    return spoken


def chunk_sentences(text: str, max_chars: int = 240) -> List[str]:
    """Split text into TTS-sized chunks on sentence boundaries.

    Long sentences are further split at clause/space boundaries so every
    chunk is at most ``max_chars`` characters (single over-long words are
    hard-split). Empty text yields an empty list.
    """
    if not text or not text.strip():
        return []
    max_chars = max(1, int(max_chars))
    chunks: List[str] = []
    for sentence in _SENTENCE_END_RE.split(text.strip()):
        rest = sentence.strip()
        while rest:
            if len(rest) <= max_chars:
                chunks.append(rest)
                break
            cut = rest.rfind(" ", 0, max_chars + 1)
            if cut <= 0:
                cut = rest.rfind(",", 0, max_chars + 1)
            if cut <= 0:
                chunks.append(rest[:max_chars])
                rest = rest[max_chars:].strip()
            else:
                chunks.append(rest[:cut].strip())
                rest = rest[cut:].strip()
    return [c for c in chunks if c]


# Aliases
split_sentences = chunk_sentences
sentence_chunks = chunk_sentences


# ---------------------------------------------------------------------------
# Barge-in interruption (thread-safe)
# ---------------------------------------------------------------------------


class BargeInEvent:
    """Thread-safe barge-in flag shared between mic listener and TTS player."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def request_stop(self) -> None:
        self._event.set()

    def clear(self) -> None:
        self._event.clear()

    def is_set(self) -> bool:
        return self._event.is_set()

    # Event-like aliases
    stop = request_stop

    def wait(self, timeout: Optional[float] = None) -> bool:
        return self._event.wait(timeout)

    wait_event = wait


# Aliases
SpeechInterrupt = BargeInEvent
InterruptEvent = BargeInEvent


def speak_chunks(
    chunks: Sequence[bytes],
    play_fn: Callable[[bytes], None],
    stop_event: Optional[threading.Event] = None,
) -> int:
    """Play queued audio chunks until exhausted or ``stop_event`` is set.

    Returns the number of chunks actually played. The stop event is checked
    before every chunk, so a barge-in during playback halts the queue
    immediately (the in-flight chunk itself is owned by ``play_fn``).
    """
    played = 0
    for chunk in chunks:
        if stop_event is not None and stop_event.is_set():
            break
        play_fn(chunk)
        played += 1
        if stop_event is not None and stop_event.is_set():
            break
    return played


class QueuedSpeechPlayer:
    """Synthesis+playback queue honouring a :class:`BargeInEvent`."""

    def __init__(
        self,
        synthesize_fn: Callable[[str], bytes],
        play_fn: Callable[[bytes], None],
        stop_event: Optional[BargeInEvent] = None,
    ) -> None:
        self._synthesize = synthesize_fn
        self._play = play_fn
        self.stop_event = stop_event or BargeInEvent()

    def speak_text(self, text: str, max_chars: int = 240) -> int:
        """Synthesize and play ``text`` sentence-by-sentence unless barged in.

        Returns the number of chunks played. Synthesis is lazy per chunk, so
        a barge-in also prevents synthesizing the remaining queue.
        """
        played = 0
        for chunk in chunk_sentences(text, max_chars=max_chars):
            if self.stop_event.is_set():
                break
            audio = self._synthesize(chunk)
            if self.stop_event.is_set():
                break
            self._play(audio)
            played += 1
        return played

    def speak_chunks(self, chunks: Sequence[bytes]) -> int:
        played = 0
        for chunk in chunks:
            if self.stop_event.is_set():
                break
            self._play(chunk)
            played += 1
        return played


__all__ = [
    "BargeInEvent",
    "DEFAULT_MAX_RECORD_S",
    "DEFAULT_SAMPLE_RATE",
    "DEFAULT_SILENCE_MS",
    "FRAME_MS",
    "InterruptEvent",
    "QueuedSpeechPlayer",
    "SilenceSegmenter",
    "SilenceVAD",
    "SpeechInterrupt",
    "VadSegmenter",
    "VoiceActivityDetector",
    "audio_backends_available",
    "chunk_sentences",
    "clean_text_for_speech",
    "encode_pcm16_wav",
    "encode_wav",
    "frame_rms",
    "import_onnxruntime",
    "import_openwakeword",
    "import_sounddevice",
    "is_silent_frame",
    "pcm16_to_wav",
    "pcm_to_wav",
    "segment_silence",
    "sentence_chunks",
    "speak_chunks",
    "split_sentences",
]
