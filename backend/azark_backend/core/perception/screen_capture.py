"""On-demand screen capture with consent gating, privacy redaction, and IFC tagging.

This module is strictly on-demand: capturing happens only when a caller invokes
:meth:`ScreenCaptureGuard.capture` with an explicit, consent-bearing request.
There is no background loop, polling thread, or timer anywhere in this module.

Safety invariants (all fail-closed):

* Consent must be explicitly granted (``consent_granted is True``) together with
  a non-blank ``purpose`` and a non-blank ``actor_id``; otherwise the capture
  backend is never invoked and :class:`CaptureConsentError` is raised.
* When no capture backend is available on the host (no injected ``capture_fn``
  and no detectable platform backend), :class:`CaptureUnavailableError` is
  raised instead of fabricating pixels.
* Payloads are size-capped (``max_bytes``, default 10 MiB) and MIME-allowlisted
  to ``image/png`` / ``image/jpeg`` / ``image/webp``; violations raise
  :class:`CapturePolicyError`.
* Privacy redaction (when regions are supplied or the context is sensitive)
  always runs *before* the SHA-256 digest is computed, and any redaction
  failure (backend error, empty result, or bytes identical to the raw capture)
  raises :class:`CapturePolicyError` rather than leaking an unredacted frame.
* Every artifact is tagged :data:`Integrity.UNTRUSTED_EXTERNAL` with
  ``Confidentiality.SECRET`` for sensitive contexts and
  ``Confidentiality.PRIVATE`` otherwise, so downstream IFC policy
  (``InformationFlowPolicy``) can gate any further flow.
* Raw (unredacted) bytes are never written to disk. The optional
  ``output_dir`` write persists only the final redacted bytes, under a
  guard-generated filename validated against path traversal.

Platform backends (used only when no ``capture_fn`` is injected):

* Linux (GNOME/Wayland): XDG Desktop Portal via the ``gdbus`` CLI seam. The
  portal presents the system consent dialog; this module does not assume
  ``grim``/``slurp`` or any other external screenshot tool exists.
* Windows 11: Pillow ``ImageGrab`` where available.

For 100% offline testing, both the capture step (``capture_fn``) and the
redaction step (``redactor_fn``) are injectable seams.
"""

from __future__ import annotations

import hashlib
import inspect
import io
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.security.ifc.labels import (
    Confidentiality,
    FlowLabel,
    Integrity,
    TaintEnvelope,
    _normalize_compartments,
    compute_payload_sha256,
)

__all__ = [
    "ALLOWED_MIME_TYPES",
    "DEFAULT_COMPARTMENTS",
    "DEFAULT_MAX_BYTES",
    "CaptureArtifact",
    "CaptureConsentError",
    "CapturePolicyError",
    "CaptureRequest",
    "CaptureUnavailableError",
    "RawCapture",
    "RedactionRegion",
    "ScreenCaptureGuard",
]

ALLOWED_MIME_TYPES: frozenset[str] = frozenset({"image/png", "image/jpeg", "image/webp"})
DEFAULT_MAX_BYTES: int = 10 * 1024 * 1024
DEFAULT_COMPARTMENTS: frozenset[str] = frozenset({"desktop_screen"})

_MIME_TO_EXTENSION: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}
_MIME_TO_PIL_FORMAT: dict[str, str] = {
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "image/webp": "WEBP",
}
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_FILE_URI_RE = re.compile(r"file://[^\s'\"<>\]\)]+")
_PORTAL_RESPONSE_TIMEOUT_SECONDS = 20.0
_PORTAL_CALL_TIMEOUT_SECONDS = 10.0


class CaptureConsentError(PermissionError):
    """Raised fail-closed when explicit consent/purpose/actor validation fails."""


class CaptureUnavailableError(RuntimeError):
    """Raised fail-closed when no usable capture backend is available."""


class CapturePolicyError(RuntimeError):
    """Raised fail-closed when a capture violates size, MIME, or redaction policy."""


def _is_plain_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _validate_positive_int(name: str, value: Any) -> int:
    if not _is_plain_int(value) or value <= 0:
        raise ValueError(f"{name} must be a positive integer, got {value!r}.")
    return int(value)


@dataclass(frozen=True)
class RedactionRegion:
    """Axis-aligned rectangle to redact from a captured frame (pixels)."""

    x: int
    y: int
    w: int
    h: int
    reason: str

    def __post_init__(self) -> None:
        for name in ("x", "y"):
            val = getattr(self, name)
            if not _is_plain_int(val) or val < 0:
                raise ValueError(f"{name} must be a non-negative integer, got {val!r}.")
        for name in ("w", "h"):
            val = getattr(self, name)
            if not _is_plain_int(val) or val <= 0:
                raise ValueError(f"{name} must be a positive integer, got {val!r}.")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("reason must be a non-empty string.")
        object.__setattr__(self, "reason", self.reason.strip())


@dataclass(frozen=True)
class CaptureRequest:
    """Explicit, on-demand capture request.

    Consent semantics are enforced by :class:`ScreenCaptureGuard` (not at
    construction time) so that a request object can be built and inspected
    before the guard rejects it fail-closed with :class:`CaptureConsentError`
    without ever invoking the capture backend.
    """

    consent_granted: bool
    purpose: str
    actor_id: str
    is_sensitive_context: bool = False
    redaction_regions: list[RedactionRegion] = field(default_factory=list)
    compartments: frozenset[str] = DEFAULT_COMPARTMENTS

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "compartments", _normalize_compartments(self.compartments)
        )
        regions = self.redaction_regions
        if regions is None:
            object.__setattr__(self, "redaction_regions", [])
            return
        if isinstance(regions, (str, bytes)) or not isinstance(
            regions, (list, tuple)
        ):
            raise ValueError("redaction_regions must be a list of RedactionRegion.")
        normalized: list[RedactionRegion] = []
        for entry in regions:
            if not isinstance(entry, RedactionRegion):
                raise ValueError(
                    "redaction_regions entries must be RedactionRegion instances."
                )
            normalized.append(entry)
        object.__setattr__(self, "redaction_regions", normalized)


@dataclass(frozen=True)
class RawCapture:
    """Transport payload returned by a ``capture_fn`` seam.

    This type is intentionally permissive at construction time (it only coerces
    bytes-like ``data`` to ``bytes``); :class:`ScreenCaptureGuard` performs the
    strict size/MIME/dimension policy validation and raises
    :class:`CapturePolicyError` on violations.
    """

    data: bytes
    width: int
    height: int
    mime_type: str

    def __post_init__(self) -> None:
        data = self.data
        if isinstance(data, (bytearray, memoryview)):
            object.__setattr__(self, "data", bytes(data))
        elif not isinstance(data, bytes):
            raise TypeError("RawCapture.data must be bytes-like.")


@dataclass(frozen=True)
class CaptureArtifact:
    """Redacted, IFC-tagged result of a single on-demand capture.

    ``sha256`` and ``byte_size`` always describe the final redacted bytes only.
    ``data`` (when present) holds those same final redacted bytes in memory;
    raw unredacted bytes are never stored on the artifact. ``flow_label`` is
    always ``Integrity.UNTRUSTED_EXTERNAL`` with ``Confidentiality.SECRET``
    for sensitive contexts and ``Confidentiality.PRIVATE`` otherwise.
    """

    artifact_id: str
    sha256: str
    byte_size: int
    width: int
    height: int
    mime_type: str
    redacted_regions: list[RedactionRegion]
    redaction_applied: bool
    flow_label: FlowLabel
    captured_at_utc: datetime
    data: bytes | None = field(default=None, repr=False, compare=False)
    output_path: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.artifact_id, str) or not self.artifact_id.strip():
            raise ValueError("artifact_id must be a non-empty string.")
        if not isinstance(self.sha256, str) or not _SHA256_RE.match(self.sha256):
            raise ValueError("sha256 must be a lowercase 64-char hex digest.")
        if not _is_plain_int(self.byte_size) or self.byte_size < 0:
            raise ValueError("byte_size must be a non-negative integer.")
        _validate_positive_int("width", self.width)
        _validate_positive_int("height", self.height)
        if not isinstance(self.mime_type, str) or self.mime_type not in ALLOWED_MIME_TYPES:
            raise ValueError(
                f"mime_type must be one of {sorted(ALLOWED_MIME_TYPES)}, got {self.mime_type!r}."
            )
        regions = self.redacted_regions
        if regions is None:
            regions = []
        if not isinstance(regions, (list, tuple)):
            raise ValueError("redacted_regions must be a list of RedactionRegion.")
        normalized_regions: list[RedactionRegion] = []
        for entry in regions:
            if not isinstance(entry, RedactionRegion):
                raise ValueError("redacted_regions entries must be RedactionRegion instances.")
            normalized_regions.append(entry)
        object.__setattr__(self, "redacted_regions", normalized_regions)
        if not isinstance(self.redaction_applied, bool):
            raise ValueError("redaction_applied must be a bool.")
        if self.redaction_applied != bool(normalized_regions):
            raise ValueError(
                "redaction_applied must be True exactly when redacted_regions is non-empty."
            )
        if not isinstance(self.flow_label, FlowLabel):
            raise ValueError("flow_label must be a FlowLabel instance.")
        if self.flow_label.integrity is not Integrity.UNTRUSTED_EXTERNAL:
            raise ValueError(
                "flow_label.integrity must always be Integrity.UNTRUSTED_EXTERNAL."
            )
        if self.flow_label.confidentiality not in (
            Confidentiality.PRIVATE,
            Confidentiality.SECRET,
        ):
            raise ValueError(
                "flow_label.confidentiality must be PRIVATE (or SECRET when sensitive)."
            )
        if not isinstance(self.captured_at_utc, datetime):
            raise ValueError("captured_at_utc must be a datetime.")
        object.__setattr__(self, "captured_at_utc", _to_utc(self.captured_at_utc))
        data = self.data
        if data is not None:
            if isinstance(data, (bytearray, memoryview)):
                data = bytes(data)
                object.__setattr__(self, "data", data)
            if not isinstance(data, bytes):
                raise ValueError("data must be bytes or None.")
            if len(data) != self.byte_size:
                raise ValueError("byte_size must equal len(data) when data is present.")
            if hashlib.sha256(data).hexdigest() != self.sha256:
                raise ValueError("sha256 must digest the final redacted bytes in data.")
        if self.output_path is not None:
            if not isinstance(self.output_path, str) or not self.output_path.strip():
                raise ValueError("output_path must be a non-empty string or None.")

    @property
    def is_sensitive(self) -> bool:
        """True when this artifact was tagged with SECRET confidentiality."""
        return self.flow_label.confidentiality is Confidentiality.SECRET

    def to_ifc_envelope(self, lineage_node_id: str) -> TaintEnvelope:
        """Return a metadata/digest-only :class:`TaintEnvelope` for IFC policy checks.

        The envelope carries the artifact digest and flow label but never the
        payload bytes, so unredacted image data cannot leak through the IFC
        lineage/policy path. It is directly consumable by
        ``InformationFlowPolicy.check_flow`` / ``enforce_flow``.
        """
        if not isinstance(lineage_node_id, str) or not lineage_node_id.strip():
            raise ValueError("lineage_node_id must be a non-empty string.")
        return TaintEnvelope(
            label=self.flow_label,
            lineage_node_id=lineage_node_id.strip(),
            payload_sha256=self.sha256,
            payload_ref=self.artifact_id,
            payload=None,
        )


def _sniff_image(data: bytes) -> tuple[str | None, int | None, int | None]:
    """Best-effort magic-byte sniffing for PNG/JPEG/WebP dimension recovery."""
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
        return "image/png", width, height
    if len(data) >= 4 and data[:3] == b"\xff\xd8\xff":
        idx = 2
        while idx + 9 <= len(data):
            if data[idx] != 0xFF:
                idx += 1
                continue
            marker = data[idx + 1]
            if marker in (0xC0, 0xC1, 0xC2):
                height = int.from_bytes(data[idx + 5 : idx + 7], "big")
                width = int.from_bytes(data[idx + 7 : idx + 9], "big")
                return "image/jpeg", width, height
            if marker == 0xD8 or marker == 0x01 or 0xD0 <= marker <= 0xD7:
                idx += 2
                continue
            if idx + 4 > len(data):
                break
            seg_len = int.from_bytes(data[idx + 2 : idx + 4], "big")
            if seg_len < 2:
                break
            idx += 2 + seg_len
        return "image/jpeg", None, None
    if len(data) >= 30 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        if data[12:16] == b"VP8X":
            width = int.from_bytes(data[24:27], "little") + 1
            height = int.from_bytes(data[27:30], "little") + 1
            return "image/webp", width, height
        return "image/webp", None, None
    return None, None, None


def _coerce_raw_capture(result: Any) -> RawCapture:
    """Coerce a ``capture_fn`` return value into :class:`RawCapture` (fail-closed)."""
    if isinstance(result, RawCapture):
        return result
    if isinstance(result, (bytes, bytearray, memoryview)):
        data = bytes(result)
        mime_type, width, height = _sniff_image(data)
        if mime_type is None:
            raise CapturePolicyError(
                "capture_fn returned unrecognized image bytes; return a RawCapture "
                "with explicit data, width, height, and mime_type."
            )
        if width is None or height is None:
            raise CapturePolicyError(
                "capture_fn returned bare image bytes without recoverable "
                "dimensions; return a RawCapture with explicit width/height."
            )
        return RawCapture(data=data, width=width, height=height, mime_type=mime_type)
    if isinstance(result, (tuple, list)) and len(result) == 4:
        data, width, height, mime_type = result
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise CapturePolicyError(
                "capture_fn returned a malformed tuple; data must be bytes-like."
            )
        return RawCapture(
            data=bytes(data), width=width, height=height, mime_type=mime_type
        )
    raise CapturePolicyError(
        "capture_fn must return a RawCapture, image bytes, or a "
        "(data, width, height, mime_type) tuple."
    )


def _positional_arity(fn: Callable[..., Any]) -> tuple[int, bool] | None:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return None
    count = 0
    variadic = False
    for param in sig.parameters.values():
        if param.kind is inspect.Parameter.VAR_POSITIONAL:
            variadic = True
        elif param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            count += 1
    return count, variadic


def _invoke_capture_fn(fn: Callable[..., Any], request: CaptureRequest) -> Any:
    arity = _positional_arity(fn)
    if arity is None:
        return fn()
    count, variadic = arity
    if variadic or count >= 1:
        return fn(request)
    return fn()


def _invoke_redactor_fn(
    fn: Callable[..., Any],
    data: bytes,
    regions: list[RedactionRegion],
    width: int,
    height: int,
) -> Any:
    """Invoke a redactor seam: ``(data, regions, width, height)`` preferred.

    Shorter ``(data, regions)`` / ``(data,)`` callables are also accepted so
    simple test doubles and lightweight adapters do not need pixel geometry.
    """
    arity = _positional_arity(fn)
    if arity is None:
        return fn(data, regions, width, height)
    count, variadic = arity
    if variadic or count >= 4:
        return fn(data, regions, width, height)
    if count == 3:
        return fn(data, regions, width)
    if count == 2:
        return fn(data, regions)
    if count == 1:
        return fn(data)
    return fn(data, regions, width, height)


def _pillow_redact(
    data: bytes,
    regions: list[RedactionRegion],
    width: int,
    height: int,
    mime_type: str,
) -> bytes:
    """Default PIL-backed redactor: paint each region opaque black."""
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:  # pragma: no cover - exercised only without Pillow
        raise CapturePolicyError(
            "redaction requires Pillow, which is not available on this host."
        ) from exc
    pil_format = _MIME_TO_PIL_FORMAT.get(mime_type)
    if pil_format is None:
        raise CapturePolicyError(f"unsupported mime_type for redaction: {mime_type!r}.")
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
        if image.mode not in ("RGB", "RGBA", "L"):
            image = image.convert("RGB")
        draw = ImageDraw.Draw(image)
        fill: Any = (0, 0, 0, 255) if image.mode == "RGBA" else (0, 0, 0)
        for region in regions:
            x2 = min(width, region.x + region.w) - 1
            y2 = min(height, region.y + region.h) - 1
            if x2 < region.x or y2 < region.y:
                continue
            draw.rectangle([region.x, region.y, x2, y2], fill=fill)
        buffer = io.BytesIO()
        image.save(buffer, format=pil_format)
        return buffer.getvalue()
    except CapturePolicyError:
        raise
    except Exception as exc:
        raise CapturePolicyError("default image redaction failed.") from exc


def _windows_pil_capture() -> RawCapture:
    try:
        from PIL import ImageGrab
    except Exception as exc:
        raise CaptureUnavailableError(
            "Windows screen capture requires Pillow ImageGrab."
        ) from exc
    try:
        image = ImageGrab.grab()
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return RawCapture(
            data=buffer.getvalue(),
            width=int(image.width),
            height=int(image.height),
            mime_type="image/png",
        )
    except CaptureUnavailableError:
        raise
    except Exception as exc:
        raise CaptureUnavailableError("Windows screen capture failed.") from exc


def _portal_gdbus_capture() -> RawCapture:
    """Linux GNOME/Wayland capture via the XDG Desktop Portal (``gdbus`` seam).

    The portal shows the system authorization dialog; on any failure (no
    ``gdbus``, no session bus, user denial, timeout, unreadable result) this
    raises :class:`CaptureUnavailableError` and never fabricates a frame.
    """
    gdbus = shutil.which("gdbus")
    if gdbus is None:
        raise CaptureUnavailableError(
            "XDG Desktop Portal capture requires the gdbus CLI, which is unavailable."
        )
    token = "azark" + uuid4().hex[:12]
    try:
        monitor = subprocess.Popen(
            [gdbus, "monitor", "--session"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise CaptureUnavailableError("failed to start gdbus portal monitor.") from exc

    lines: queue.Queue[str] = queue.Queue()

    def _pump() -> None:
        try:
            if monitor.stdout is None:
                return
            for line in monitor.stdout:
                lines.put(line)
        except Exception:
            return

    threading.Thread(target=_pump, daemon=True).start()
    screenshot_path: str | None = None
    try:
        time.sleep(0.25)
        options = "{'handle_token': <'" + token + "'>, 'modal': <false>}"
        try:
            result = subprocess.run(
                [
                    gdbus,
                    "call",
                    "--session",
                    "--dest",
                    "org.freedesktop.portal.Desktop",
                    "--object-path",
                    "/org/freedesktop/portal/desktop",
                    "--method",
                    "org.freedesktop.portal.Screenshot.Screenshot",
                    "",
                    options,
                ],
                capture_output=True,
                text=True,
                timeout=_PORTAL_CALL_TIMEOUT_SECONDS,
                encoding="utf-8",
                errors="replace",
            )
        except subprocess.TimeoutExpired as exc:
            raise CaptureUnavailableError(
                "XDG Desktop Portal Screenshot call timed out."
            ) from exc
        except OSError as exc:
            raise CaptureUnavailableError(
                "failed to invoke XDG Desktop Portal Screenshot."
            ) from exc
        if result.returncode != 0:
            raise CaptureUnavailableError(
                f"XDG Desktop Portal Screenshot call failed (exit {result.returncode})."
            )
        deadline = time.monotonic() + _PORTAL_RESPONSE_TIMEOUT_SECONDS
        seen_token = False
        while time.monotonic() < deadline:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                line = lines.get(timeout=min(remaining, 0.5))
            except queue.Empty:
                continue
            if token in line:
                seen_token = True
            match = _FILE_URI_RE.search(line)
            if match and (seen_token or "uri" in line.lower()):
                screenshot_path = urllib.parse.unquote(
                    urllib.parse.urlparse(match.group(0)).path
                )
                break
        if screenshot_path is None:
            raise CaptureUnavailableError(
                "timed out waiting for the XDG Desktop Portal Screenshot response."
            )
    finally:
        monitor.terminate()
        try:
            monitor.wait(timeout=2)
        except Exception:
            monitor.kill()

    path = Path(screenshot_path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise CaptureUnavailableError(
            "portal screenshot file could not be read."
        ) from exc
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        from PIL import Image
    except Exception as exc:
        raise CaptureUnavailableError(
            "portal screenshot decoding requires Pillow."
        ) from exc
    try:
        with Image.open(io.BytesIO(data)) as image:
            width, height = int(image.width), int(image.height)
    except Exception as exc:
        raise CaptureUnavailableError("portal screenshot is not a decodable image.") from exc
    return RawCapture(data=data, width=width, height=height, mime_type="image/png")


def _detect_default_capture_fn() -> Callable[..., Any] | None:
    """Return the host-default capture callable, or ``None`` when unavailable."""
    if sys.platform.startswith("win"):
        try:
            from PIL import ImageGrab  # noqa: F401
        except Exception:
            return None
        return _windows_pil_capture
    if sys.platform.startswith("linux"):
        if shutil.which("gdbus") is None:
            return None
        if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
            return None
        return _portal_gdbus_capture
    return None


class ScreenCaptureGuard:
    """On-demand, consent-gated screen capture with redaction and IFC tagging.

    Parameters:
        capture_fn: Injectable seam returning a :class:`RawCapture` (or bare
            image bytes / a ``(data, width, height, mime_type)`` tuple). It may
            accept zero arguments or the :class:`CaptureRequest`. When omitted,
            the host-default backend (Linux XDG portal via ``gdbus`` / Windows
            Pillow ``ImageGrab``) is detected; if none is available the guard
            fails closed with :class:`CaptureUnavailableError`.
        redactor_fn: Optional seam ``(data, regions, width, height) -> bytes``
            (shorter arities accepted). When omitted, a Pillow-backed default
            redactor paints regions opaque black.
        max_bytes: Hard payload ceiling enforced on both the raw capture and
            the final redacted bytes. Defaults to 10 MiB.
        use_default_backend: When ``False`` and no ``capture_fn`` is given, no
            host backend is probed and capture always fails closed as
            unavailable (useful for locked-down deployments and tests).
        clock: Injectable UTC clock for deterministic ``captured_at_utc``.
    """

    def __init__(
        self,
        capture_fn: Callable[..., Any] | None = None,
        redactor_fn: Callable[..., Any] | None = None,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        use_default_backend: bool = True,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not _is_plain_int(max_bytes) or max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer.")
        self._max_bytes = int(max_bytes)
        self._redactor_fn = redactor_fn
        self._clock = clock or (lambda: datetime.now(UTC))
        if capture_fn is not None:
            self._capture_fn: Callable[..., Any] | None = capture_fn
        elif use_default_backend:
            self._capture_fn = _detect_default_capture_fn()
        else:
            self._capture_fn = None

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    @property
    def available(self) -> bool:
        """True when a capture backend (injected or host-default) is usable."""
        return self._capture_fn is not None

    def capture(
        self,
        request: CaptureRequest,
        *,
        output_dir: Path | str | None = None,
    ) -> CaptureArtifact:
        """Perform exactly one on-demand capture for ``request``.

        Raises:
            CaptureConsentError: consent is not explicitly ``True``, or
                ``purpose``/``actor_id`` is blank. The backend is not invoked.
            CaptureUnavailableError: no capture backend is available, or the
                backend failed.
            CapturePolicyError: oversized payload, disallowed MIME type,
                invalid frame geometry, redaction failure, or an invalid
                ``output_dir``.
        """
        if not isinstance(request, CaptureRequest):
            raise CapturePolicyError("capture() requires a CaptureRequest.")
        if request.consent_granted is not True:
            raise CaptureConsentError(
                "screen capture requires consent_granted to be explicitly True."
            )
        if not isinstance(request.purpose, str) or not request.purpose.strip():
            raise CaptureConsentError(
                "screen capture requires a non-empty purpose describing the capture."
            )
        if not isinstance(request.actor_id, str) or not request.actor_id.strip():
            raise CaptureConsentError(
                "screen capture requires a non-empty actor_id for consent auditing."
            )
        regions = list(request.redaction_regions)
        for entry in regions:
            if not isinstance(entry, RedactionRegion):
                raise CapturePolicyError(
                    "redaction_regions entries must be RedactionRegion instances."
                )
        is_sensitive = request.is_sensitive_context is True

        artifact_id = f"capture-{uuid4().hex}"
        resolved_output_path: Path | None = None
        if output_dir is not None:
            # Validate (but do not create) the destination before any capture.
            resolved_output_path = self._resolve_output_path(
                output_dir, artifact_id, None, create=False
            )

        if self._capture_fn is None:
            raise CaptureUnavailableError(
                "no screen capture backend is available on this host; "
                "inject capture_fn or run under a supported desktop session."
            )
        try:
            raw_result = _invoke_capture_fn(self._capture_fn, request)
        except (CaptureConsentError, CaptureUnavailableError, CapturePolicyError):
            raise
        except Exception as exc:
            raise CaptureUnavailableError("screen capture backend failed.") from exc

        raw = _coerce_raw_capture(raw_result)
        if not isinstance(raw.data, (bytes, bytearray, memoryview)):
            raise CapturePolicyError("capture_fn returned non-bytes image data.")
        raw_data = bytes(raw.data)
        if not raw_data:
            raise CapturePolicyError("capture_fn returned an empty payload.")
        if len(raw_data) > self._max_bytes:
            raise CapturePolicyError(
                f"capture payload of {len(raw_data)} bytes exceeds the "
                f"{self._max_bytes}-byte policy ceiling."
            )
        mime_type = raw.mime_type.strip().lower() if isinstance(raw.mime_type, str) else ""
        if mime_type not in ALLOWED_MIME_TYPES:
            raise CapturePolicyError(
                f"disallowed MIME type {raw.mime_type!r}; only "
                f"{sorted(ALLOWED_MIME_TYPES)} are permitted."
            )
        if not _is_plain_int(raw.width) or int(raw.width) <= 0:
            raise CapturePolicyError("capture width must be a positive integer.")
        if not _is_plain_int(raw.height) or int(raw.height) <= 0:
            raise CapturePolicyError("capture height must be a positive integer.")
        width, height = int(raw.width), int(raw.height)

        redaction_required = bool(regions) or is_sensitive
        effective_regions = list(regions)
        final_data = raw_data
        if redaction_required:
            if is_sensitive and not effective_regions:
                effective_regions = [
                    RedactionRegion(
                        x=0,
                        y=0,
                        w=width,
                        h=height,
                        reason="sensitive_context_full_frame",
                    )
                ]
            final_data = self._apply_redaction(
                raw_data, effective_regions, width, height, mime_type
            )
            if not final_data:
                raise CapturePolicyError("redaction produced an empty payload.")
            if len(final_data) > self._max_bytes:
                raise CapturePolicyError(
                    f"redacted payload of {len(final_data)} bytes exceeds the "
                    f"{self._max_bytes}-byte policy ceiling."
                )
            if final_data == raw_data:
                raise CapturePolicyError(
                    "redaction left the capture byte-identical to the raw frame; "
                    "refusing to emit a potentially unredacted sensitive capture."
                )

        digest = compute_payload_sha256(final_data)
        confidentiality = (
            Confidentiality.SECRET if is_sensitive else Confidentiality.PRIVATE
        )
        flow_label = FlowLabel(
            confidentiality=confidentiality,
            integrity=Integrity.UNTRUSTED_EXTERNAL,
            compartments=request.compartments,
            source_id=f"screen_capture:{artifact_id}",
        )
        captured_at = self._clock()
        if not isinstance(captured_at, datetime):
            raise CapturePolicyError("guard clock must return a datetime.")
        try:
            captured_utc = _to_utc(captured_at)
        except Exception as exc:
            raise CapturePolicyError("guard clock returned an invalid datetime.") from exc

        if output_dir is not None:
            # Re-check containment now that the MIME-derived extension is known.
            resolved_output_path = self._resolve_output_path(
                output_dir, artifact_id, mime_type
            )

        artifact = CaptureArtifact(
            artifact_id=artifact_id,
            sha256=digest,
            byte_size=len(final_data),
            width=width,
            height=height,
            mime_type=mime_type,
            redacted_regions=effective_regions if redaction_required else [],
            redaction_applied=redaction_required,
            flow_label=flow_label,
            captured_at_utc=captured_utc,
            data=final_data,
            output_path=str(resolved_output_path) if resolved_output_path else None,
        )

        if resolved_output_path is not None:
            self._write_redacted_file(resolved_output_path.parent, artifact, final_data)
        return artifact

    def capture_once(
        self,
        request: CaptureRequest,
        *,
        output_dir: Path | str | None = None,
    ) -> CaptureArtifact:
        """Alias for :meth:`capture`; emphasizes single-shot, on-demand semantics."""
        return self.capture(request, output_dir=output_dir)

    def _apply_redaction(
        self,
        data: bytes,
        regions: list[RedactionRegion],
        width: int,
        height: int,
        mime_type: str,
    ) -> bytes:
        try:
            if self._redactor_fn is not None:
                result = _invoke_redactor_fn(
                    self._redactor_fn, data, list(regions), width, height
                )
            else:
                result = _pillow_redact(data, list(regions), width, height, mime_type)
        except CapturePolicyError:
            raise
        except Exception as exc:
            raise CapturePolicyError(
                "redaction failed; refusing to emit an unredacted capture."
            ) from exc
        if isinstance(result, (bytearray, memoryview)):
            result = bytes(result)
        if not isinstance(result, bytes):
            raise CapturePolicyError(
                "redactor_fn must return bytes; refusing to emit the capture."
            )
        return result

    def _resolve_output_path(
        self,
        output_dir: Path | str,
        artifact_id: str,
        mime_type: str | None,
        *,
        create: bool = True,
    ) -> Path:
        if isinstance(output_dir, str) and not output_dir.strip():
            raise CapturePolicyError("output_dir must be a non-empty path.")
        try:
            base = Path(output_dir).expanduser()
        except (TypeError, ValueError) as exc:
            raise CapturePolicyError("output_dir must be a filesystem path.") from exc
        if isinstance(output_dir, (str, Path)) and str(output_dir).strip() == "":
            raise CapturePolicyError("output_dir must be a non-empty path.")
        try:
            resolved_dir = base.resolve()
        except (OSError, RuntimeError) as exc:
            raise CapturePolicyError("output_dir could not be resolved safely.") from exc
        if resolved_dir.exists() and not resolved_dir.is_dir():
            raise CapturePolicyError("output_dir exists and is not a directory.")
        if create:
            try:
                resolved_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise CapturePolicyError(
                    "output_dir could not be created."
                ) from exc
        extension = _MIME_TO_EXTENSION.get(mime_type or "", ".png")
        filename = f"{artifact_id}{extension}"
        if "/" in filename or "\\" in filename or filename in (".", ".."):
            raise CapturePolicyError("generated artifact filename is unsafe.")
        try:
            target = (resolved_dir / filename).resolve()
        except (OSError, RuntimeError) as exc:
            raise CapturePolicyError("artifact output path is unsafe.") from exc
        if not target.is_relative_to(resolved_dir) or target.parent != resolved_dir:
            raise CapturePolicyError(
                "artifact output path escapes the caller-provided output_dir."
            )
        return target

    def _write_redacted_file(
        self, resolved_dir: Path, artifact: CaptureArtifact, final_data: bytes
    ) -> None:
        extension = _MIME_TO_EXTENSION[artifact.mime_type]
        target = (resolved_dir / f"{artifact.artifact_id}{extension}").resolve()
        if target.parent != resolved_dir:
            raise CapturePolicyError(
                "artifact output path escapes the caller-provided output_dir."
            )
        try:
            with target.open("xb") as handle:
                handle.write(final_data)
        except FileExistsError as exc:
            raise CapturePolicyError(
                "artifact output file already exists; refusing to overwrite."
            ) from exc
        except OSError as exc:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            raise CapturePolicyError("failed to write the redacted artifact.") from exc
