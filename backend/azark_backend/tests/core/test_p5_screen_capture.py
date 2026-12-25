"""Offline tests for Phase 5 on-demand screen capture, redaction & IFC tagging."""

from __future__ import annotations

import hashlib
import io
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

import core.perception.screen_capture as screen_capture
from core.perception.screen_capture import (
    CaptureArtifact,
    CaptureConsentError,
    CapturePolicyError,
    CaptureRequest,
    CaptureUnavailableError,
    RawCapture,
    RedactionRegion,
    ScreenCaptureGuard,
)
from core.security.ifc import (
    Confidentiality,
    DataLineageGraph,
    FlowLabel,
    InformationFlowPolicy,
    Integrity,
    SinkDescriptor,
)


def _png_bytes(width: int = 32, height: int = 24, color=(255, 255, 255)) -> bytes:
    image = Image.new("RGB", (width, height), color)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _request(**overrides) -> CaptureRequest:
    kwargs = {
        "consent_granted": True,
        "purpose": "ui_debug_snapshot",
        "actor_id": "tester",
    }
    kwargs.update(overrides)
    return CaptureRequest(**kwargs)


class _Recorder:
    """Callable test double recording invocations (capture_fn seam)."""

    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = 0
        self.seen_requests = []

    def __call__(self, *args, **kwargs):
        self.calls += 1
        self.seen_requests.append((args, kwargs))
        if self.error is not None:
            raise self.error
        return self.result


def _pil_blackout_redactor(data, regions, width, height):
    image = Image.open(io.BytesIO(data))
    image.load()
    draw = ImageDraw.Draw(image)
    for region in regions:
        x2 = min(width, region.x + region.w) - 1
        y2 = min(height, region.y + region.h) - 1
        if x2 >= region.x and y2 >= region.y:
            draw.rectangle([region.x, region.y, x2, y2], fill=(0, 0, 0))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class _RecordingRedactor:
    def __init__(self, fn=None):
        self.fn = fn or _pil_blackout_redactor
        self.calls = []

    def __call__(self, data, regions, width, height):
        self.calls.append((data, list(regions), width, height))
        return self.fn(data, regions, width, height)


def test_missing_consent_fails_closed_without_calling_capture_fn() -> None:
    recorder = _Recorder(result=RawCapture(_png_bytes(), 32, 24, "image/png"))
    guard = ScreenCaptureGuard(capture_fn=recorder)
    with pytest.raises(CaptureConsentError):
        guard.capture(_request(consent_granted=False))
    assert recorder.calls == 0


@pytest.mark.parametrize("consent", [False, None, 1, "yes", 0])
def test_non_explicit_true_consent_fails_closed(consent) -> None:
    recorder = _Recorder(result=RawCapture(_png_bytes(), 32, 24, "image/png"))
    guard = ScreenCaptureGuard(capture_fn=recorder)
    with pytest.raises(CaptureConsentError):
        guard.capture(_request(consent_granted=consent))
    assert recorder.calls == 0


@pytest.mark.parametrize("purpose", ["", "   ", None, 42])
def test_blank_purpose_fails_closed_without_capture(purpose) -> None:
    recorder = _Recorder(result=RawCapture(_png_bytes(), 32, 24, "image/png"))
    guard = ScreenCaptureGuard(capture_fn=recorder)
    with pytest.raises(CaptureConsentError):
        guard.capture(_request(purpose=purpose))
    assert recorder.calls == 0


@pytest.mark.parametrize("actor_id", ["", "  ", None])
def test_blank_actor_id_fails_closed_without_capture(actor_id) -> None:
    recorder = _Recorder(result=RawCapture(_png_bytes(), 32, 24, "image/png"))
    guard = ScreenCaptureGuard(capture_fn=recorder)
    with pytest.raises(CaptureConsentError):
        guard.capture(_request(actor_id=actor_id))
    assert recorder.calls == 0


def test_missing_backend_fails_closed_with_unavailable() -> None:
    guard = ScreenCaptureGuard(use_default_backend=False)
    assert guard.available is False
    with pytest.raises(CaptureUnavailableError):
        guard.capture(_request())


def test_missing_backend_when_host_probe_finds_nothing(monkeypatch) -> None:
    monkeypatch.setattr(screen_capture.sys, "platform", "linux")
    monkeypatch.setattr(
        "core.perception.screen_capture.shutil.which", lambda name, **kw: None
    )
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)
    guard = ScreenCaptureGuard()
    assert guard.available is False
    with pytest.raises(CaptureUnavailableError):
        guard.capture(_request())


def test_windows_imagegrab_backend_detection_is_preserved(monkeypatch) -> None:
    monkeypatch.setattr(screen_capture.sys, "platform", "win32")

    assert screen_capture._detect_default_capture_fn() is screen_capture._windows_pil_capture


def test_construction_does_not_capture_and_capture_is_single_shot() -> None:
    recorder = _Recorder(result=RawCapture(_png_bytes(), 32, 24, "image/png"))
    threads_before = threading.active_count()
    guard = ScreenCaptureGuard(capture_fn=recorder)
    assert recorder.calls == 0
    assert threading.active_count() == threads_before

    artifact = guard.capture(_request())
    assert recorder.calls == 1
    assert threading.active_count() == threads_before
    assert artifact.artifact_id


def test_valid_capture_tags_private_untrusted_external() -> None:
    png = _png_bytes(32, 24)
    recorder = _Recorder(result=RawCapture(png, 32, 24, "image/png"))
    guard = ScreenCaptureGuard(capture_fn=recorder)
    artifact = guard.capture(_request())

    assert artifact.mime_type == "image/png"
    assert artifact.width == 32
    assert artifact.height == 24
    assert artifact.byte_size == len(png)
    assert artifact.sha256 == _sha256(png)
    assert artifact.data == png
    assert artifact.redaction_applied is False
    assert artifact.redacted_regions == []
    assert artifact.flow_label.confidentiality is Confidentiality.PRIVATE
    assert artifact.flow_label.integrity is Integrity.UNTRUSTED_EXTERNAL
    assert artifact.flow_label.compartments == frozenset({"desktop_screen"})
    assert artifact.is_sensitive is False
    assert artifact.captured_at_utc.tzinfo is not None
    assert artifact.captured_at_utc.utcoffset() is not None


def test_sensitive_context_elevates_to_secret() -> None:
    png = _png_bytes(32, 24)
    regions = [RedactionRegion(2, 2, 6, 4, "password_field")]
    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(png, 32, 24, "image/png"),
        redactor_fn=_pil_blackout_redactor,
    )
    artifact = guard.capture(
        _request(is_sensitive_context=True, redaction_regions=regions)
    )
    assert artifact.flow_label.confidentiality is Confidentiality.SECRET
    assert artifact.flow_label.integrity is Integrity.UNTRUSTED_EXTERNAL
    assert artifact.is_sensitive is True
    assert artifact.redaction_applied is True
    assert artifact.redacted_regions == regions
    assert artifact.sha256 != _sha256(png)


def test_sensitive_without_regions_redacts_full_frame() -> None:
    png = _png_bytes(20, 12)
    redactor = _RecordingRedactor()
    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(png, 20, 12, "image/png"),
        redactor_fn=redactor,
    )
    artifact = guard.capture(_request(is_sensitive_context=True))
    assert len(redactor.calls) == 1
    seen_data, seen_regions, seen_w, seen_h = redactor.calls[0]
    assert seen_data == png
    assert (seen_w, seen_h) == (20, 12)
    assert seen_regions == [
        RedactionRegion(0, 0, 20, 12, "sensitive_context_full_frame")
    ]
    assert artifact.redacted_regions == seen_regions
    assert artifact.redaction_applied is True
    assert artifact.flow_label.confidentiality is Confidentiality.SECRET


def test_redaction_runs_before_hashing_and_raw_never_written_to_disk(tmp_path: Path) -> None:
    png = _png_bytes(24, 16)
    regions = [RedactionRegion(1, 1, 5, 5, "secret_token")]
    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(png, 24, 16, "image/png"),
        redactor_fn=_pil_blackout_redactor,
    )
    artifact = guard.capture(
        _request(redaction_regions=regions), output_dir=tmp_path
    )

    expected_redacted = _pil_blackout_redactor(png, regions, 24, 16)
    assert artifact.sha256 == _sha256(expected_redacted)
    assert artifact.sha256 != _sha256(png)
    assert artifact.data == expected_redacted
    assert artifact.output_path is not None

    written = sorted(p for p in tmp_path.rglob("*") if p.is_file())
    assert len(written) == 1
    on_disk = written[0].read_bytes()
    assert on_disk == expected_redacted
    assert on_disk != png
    assert _sha256(on_disk) == artifact.sha256
    assert Path(artifact.output_path) == written[0]
    assert written[0].parent == tmp_path.resolve()
    assert written[0].name == f"{artifact.artifact_id}.png"


def test_default_pillow_redactor_blacks_region_pixels() -> None:
    png = _png_bytes(40, 30)
    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(png, 40, 30, "image/png")
    )
    regions = [RedactionRegion(5, 5, 10, 8, "credit_card")]
    artifact = guard.capture(_request(redaction_regions=regions))
    assert artifact.redaction_applied is True

    redacted = Image.open(io.BytesIO(artifact.data))
    redacted.load()
    assert redacted.getpixel((7, 7)) == (0, 0, 0)
    assert redacted.getpixel((14, 12)) == (0, 0, 0)
    assert redacted.getpixel((30, 20)) == (255, 255, 255)
    assert artifact.sha256 == _sha256(artifact.data)


def test_oversized_payload_rejected_and_boundary_allowed() -> None:
    oversized = b"x" * 128
    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(oversized, 10, 10, "image/png"),
        max_bytes=64,
    )
    with pytest.raises(CapturePolicyError):
        guard.capture(_request())

    exact = b"x" * 64
    ok_guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(exact, 10, 10, "image/png"),
        max_bytes=64,
    )
    artifact = ok_guard.capture(_request())
    assert artifact.byte_size == 64
    assert artifact.sha256 == _sha256(exact)


@pytest.mark.parametrize("mime_type", ["image/gif", "text/plain", "image/svg+xml", ""])
def test_disallowed_mime_rejected(mime_type) -> None:
    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(b"payload-bytes", 8, 8, mime_type)
    )
    with pytest.raises(CapturePolicyError):
        guard.capture(_request())


@pytest.mark.parametrize("mime_type", ["image/png", "image/jpeg", "image/webp"])
def test_allowed_mime_types_accepted(mime_type) -> None:
    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(b"payload-bytes", 8, 8, mime_type)
    )
    artifact = guard.capture(_request())
    assert artifact.mime_type == mime_type
    assert artifact.byte_size == len(b"payload-bytes")


def test_redactor_exception_fails_closed_for_sensitive_capture() -> None:
    def boom(data, regions, width, height):
        raise RuntimeError("redactor exploded")

    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(_png_bytes(), 32, 24, "image/png"),
        redactor_fn=boom,
    )
    regions = [RedactionRegion(0, 0, 4, 4, "api_key")]
    with pytest.raises(CapturePolicyError):
        guard.capture(_request(is_sensitive_context=True, redaction_regions=regions))
    with pytest.raises(CapturePolicyError):
        guard.capture(_request(redaction_regions=regions))


def test_redactor_returning_unchanged_bytes_fails_closed() -> None:
    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(_png_bytes(), 32, 24, "image/png"),
        redactor_fn=lambda data, regions, width, height: data,
    )
    regions = [RedactionRegion(0, 0, 4, 4, "ssn")]
    with pytest.raises(CapturePolicyError):
        guard.capture(_request(redaction_regions=regions))


def test_redactor_returning_empty_or_nonbytes_fails_closed() -> None:
    regions = [RedactionRegion(0, 0, 4, 4, "ssn")]
    empty_guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(_png_bytes(), 32, 24, "image/png"),
        redactor_fn=lambda data, regs, width, height: b"",
    )
    with pytest.raises(CapturePolicyError):
        empty_guard.capture(_request(redaction_regions=regions))

    text_guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(_png_bytes(), 32, 24, "image/png"),
        redactor_fn=lambda data, regs, width, height: "not-bytes",
    )
    with pytest.raises(CapturePolicyError):
        text_guard.capture(_request(redaction_regions=regions))


def test_redacted_oversized_rejected() -> None:
    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(_png_bytes(8, 8), 8, 8, "image/png"),
        redactor_fn=lambda data, regions, width, height: b"y" * 4096,
        max_bytes=128,
    )
    regions = [RedactionRegion(0, 0, 2, 2, "token")]
    with pytest.raises(CapturePolicyError):
        guard.capture(_request(redaction_regions=regions))


def test_capture_backend_exception_wrapped_as_unavailable() -> None:
    guard = ScreenCaptureGuard(capture_fn=_Recorder(error=RuntimeError("no display")))
    with pytest.raises(CaptureUnavailableError):
        guard.capture(_request())

    direct = ScreenCaptureGuard(
        capture_fn=_Recorder(error=CaptureUnavailableError("portal denied"))
    )
    with pytest.raises(CaptureUnavailableError):
        direct.capture(_request())


@pytest.mark.parametrize(
    "bad_result",
    [
        None,
        "a-string-not-an-image",
        12345,
        b"not-an-image-at-all",
    ],
)
def test_malformed_capture_result_fails_closed(bad_result) -> None:
    guard = ScreenCaptureGuard(capture_fn=lambda: bad_result)
    with pytest.raises(CapturePolicyError):
        guard.capture(_request())


def test_capture_fn_returning_bare_png_bytes_is_sniffed() -> None:
    png = _png_bytes(18, 10)
    guard = ScreenCaptureGuard(capture_fn=lambda: png)
    artifact = guard.capture(_request())
    assert artifact.mime_type == "image/png"
    assert artifact.width == 18
    assert artifact.height == 10
    assert artifact.sha256 == _sha256(png)


@pytest.mark.parametrize("width,height", [(0, 10), (10, 0), (-1, 10), (10, -5), (True, 10)])
def test_invalid_frame_geometry_rejected(width, height) -> None:
    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(_png_bytes(), width, height, "image/png")
    )
    with pytest.raises(CapturePolicyError):
        guard.capture(_request())


def test_empty_capture_payload_rejected() -> None:
    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(b"", 10, 10, "image/png")
    )
    with pytest.raises(CapturePolicyError):
        guard.capture(_request())


@pytest.mark.parametrize(
    "kwargs",
    [
        {"x": -1, "y": 0, "w": 5, "h": 5, "reason": "ok"},
        {"x": 0, "y": -3, "w": 5, "h": 5, "reason": "ok"},
        {"x": 0, "y": 0, "w": 0, "h": 5, "reason": "ok"},
        {"x": 0, "y": 0, "w": 5, "h": 0, "reason": "ok"},
        {"x": 0, "y": 0, "w": -2, "h": 5, "reason": "ok"},
        {"x": 0, "y": 0, "w": 5, "h": 5, "reason": ""},
        {"x": 0, "y": 0, "w": 5, "h": 5, "reason": "   "},
        {"x": 1.5, "y": 0, "w": 5, "h": 5, "reason": "ok"},
        {"x": True, "y": 0, "w": 5, "h": 5, "reason": "ok"},
    ],
)
def test_redaction_region_validation(kwargs) -> None:
    with pytest.raises(ValueError):
        RedactionRegion(**kwargs)


def test_redaction_region_valid_and_reason_stripped() -> None:
    region = RedactionRegion(0, 0, 1, 1, "  password  ")
    assert region.reason == "password"
    assert (region.x, region.y, region.w, region.h) == (0, 0, 1, 1)


def test_output_dir_validation_fails_before_capture(tmp_path: Path) -> None:
    recorder = _Recorder(result=RawCapture(_png_bytes(), 32, 24, "image/png"))
    guard = ScreenCaptureGuard(capture_fn=recorder)

    not_a_dir = tmp_path / "a_file.txt"
    not_a_dir.write_bytes(b"occupied")
    with pytest.raises(CapturePolicyError):
        guard.capture(_request(), output_dir=not_a_dir)
    assert recorder.calls == 0

    with pytest.raises(CapturePolicyError):
        guard.capture(_request(), output_dir="")
    assert recorder.calls == 0


def test_output_dir_traversal_segments_resolved_inside_target(tmp_path: Path) -> None:
    png = _png_bytes(16, 16)
    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(png, 16, 16, "image/png")
    )
    nested = tmp_path / "level1" / ".." / "level1" / "out"
    artifact = guard.capture(_request(), output_dir=nested)
    written_path = Path(artifact.output_path)
    assert written_path.is_file()
    assert written_path.read_bytes() == png
    assert written_path.parent == (tmp_path / "level1" / "out").resolve()
    assert ".." not in written_path.parts


def test_failed_capture_writes_nothing(tmp_path: Path) -> None:
    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(b"x" * 999, 10, 10, "image/png"),
        max_bytes=16,
    )
    with pytest.raises(CapturePolicyError):
        guard.capture(_request(), output_dir=tmp_path)
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert files == []


def test_to_ifc_envelope_compatible_with_information_flow_policy() -> None:
    png = _png_bytes(24, 24)
    regions = [RedactionRegion(0, 0, 6, 6, "internal_note")]
    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(png, 24, 24, "image/png"),
        redactor_fn=_pil_blackout_redactor,
    )
    artifact = guard.capture(_request(redaction_regions=regions))

    lineage = DataLineageGraph()
    policy = InformationFlowPolicy(lineage)
    node = lineage.record_ingestion(
        artifact.flow_label,
        payload_sha256=artifact.sha256,
        operation="screen_capture",
    )
    envelope = artifact.to_ifc_envelope(node.node_id)
    assert envelope.label == artifact.flow_label
    assert envelope.payload_sha256 == artifact.sha256
    assert envelope.payload_ref == artifact.artifact_id
    assert envelope.payload is None

    permissive_sink = SinkDescriptor(
        sink_id="local_review",
        max_confidentiality=Confidentiality.PRIVATE,
        min_integrity=Integrity.UNTRUSTED_EXTERNAL,
        allowed_compartments=frozenset({"desktop_screen"}),
    )
    allowed_decision = policy.check_flow(envelope, permissive_sink)
    assert allowed_decision.allowed is True
    assert allowed_decision.action == "ALLOW"

    public_sink = SinkDescriptor(
        sink_id="public_export",
        max_confidentiality=Confidentiality.PUBLIC,
        min_integrity=Integrity.UNTRUSTED_EXTERNAL,
        allowed_compartments=frozenset({"desktop_screen"}),
    )
    denied_decision = policy.check_flow(envelope, public_sink)
    assert denied_decision.allowed is False
    assert denied_decision.action == "DENY"
    assert any(
        "confidentiality_exceeds_sink_max" in v for v in denied_decision.violations
    )
    assert lineage.verify_chain() is True


def test_sensitive_envelope_denied_to_private_sink() -> None:
    png = _png_bytes(16, 16)
    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(png, 16, 16, "image/png"),
        redactor_fn=_pil_blackout_redactor,
    )
    regions = [RedactionRegion(0, 0, 4, 4, "vault_ui")]
    artifact = guard.capture(
        _request(is_sensitive_context=True, redaction_regions=regions)
    )
    lineage = DataLineageGraph()
    policy = InformationFlowPolicy(lineage)
    node = lineage.record_ingestion(
        artifact.flow_label, payload_sha256=artifact.sha256, operation="screen_capture"
    )
    envelope = artifact.to_ifc_envelope(node.node_id)
    private_sink = SinkDescriptor(
        sink_id="private_review",
        max_confidentiality=Confidentiality.PRIVATE,
        min_integrity=Integrity.UNTRUSTED_EXTERNAL,
        allowed_compartments=frozenset({"desktop_screen"}),
    )
    decision = policy.check_flow(envelope, private_sink)
    assert decision.allowed is False
    assert decision.action == "DENY"


def test_to_ifc_envelope_rejects_blank_lineage_node() -> None:
    png = _png_bytes(8, 8)
    guard = ScreenCaptureGuard(capture_fn=lambda: RawCapture(png, 8, 8, "image/png"))
    artifact = guard.capture(_request())
    with pytest.raises(ValueError):
        artifact.to_ifc_envelope("")
    with pytest.raises(ValueError):
        artifact.to_ifc_envelope("   ")


def _artifact_kwargs(**overrides):
    png = _png_bytes(10, 10)
    kwargs = {
        "artifact_id": "capture-test",
        "sha256": _sha256(png),
        "byte_size": len(png),
        "width": 10,
        "height": 10,
        "mime_type": "image/png",
        "redacted_regions": [],
        "redaction_applied": False,
        "flow_label": FlowLabel(
            confidentiality=Confidentiality.PRIVATE,
            integrity=Integrity.UNTRUSTED_EXTERNAL,
            compartments=frozenset({"desktop_screen"}),
            source_id="screen_capture:capture-test",
        ),
        "captured_at_utc": datetime(2026, 1, 1, tzinfo=UTC),
        "data": png,
    }
    kwargs.update(overrides)
    return kwargs


def test_artifact_invariants_enforced() -> None:
    CaptureArtifact(**_artifact_kwargs())

    with pytest.raises(ValueError):
        CaptureArtifact(
            **_artifact_kwargs(
                flow_label=FlowLabel(
                    confidentiality=Confidentiality.PRIVATE,
                    integrity=Integrity.VERIFIED_LOCAL,
                )
            )
        )
    with pytest.raises(ValueError):
        CaptureArtifact(
            **_artifact_kwargs(
                flow_label=FlowLabel(
                    confidentiality=Confidentiality.PUBLIC,
                    integrity=Integrity.UNTRUSTED_EXTERNAL,
                )
            )
        )
    with pytest.raises(ValueError):
        CaptureArtifact(**_artifact_kwargs(sha256="not-a-digest"))
    with pytest.raises(ValueError):
        CaptureArtifact(**_artifact_kwargs(sha256=_sha256(b"different-bytes")))
    with pytest.raises(ValueError):
        CaptureArtifact(**_artifact_kwargs(mime_type="image/gif"))
    with pytest.raises(ValueError):
        CaptureArtifact(**_artifact_kwargs(byte_size=999))


def test_custom_compartments_propagate_to_flow_label() -> None:
    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(_png_bytes(), 32, 24, "image/png")
    )
    artifact = guard.capture(
        _request(compartments=frozenset({"desktop_screen", "vault"}))
    )
    assert artifact.flow_label.compartments == frozenset({"desktop_screen", "vault"})


def test_injected_clock_controls_captured_at_utc() -> None:
    fixed = datetime(2026, 6, 1, 12, 30, 0, tzinfo=UTC)
    guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(_png_bytes(), 32, 24, "image/png"),
        clock=lambda: fixed,
    )
    artifact = guard.capture(_request())
    assert artifact.captured_at_utc == fixed


def test_capture_once_alias_single_shot() -> None:
    recorder = _Recorder(result=RawCapture(_png_bytes(), 32, 24, "image/png"))
    guard = ScreenCaptureGuard(capture_fn=recorder)
    artifact = guard.capture_once(_request())
    assert recorder.calls == 1
    assert artifact.byte_size == len(_png_bytes())


def test_invalid_region_entry_rejected_before_capture() -> None:
    request = _request()
    request.redaction_regions.append("not-a-region")  # type: ignore[arg-type]
    recorder = _Recorder(result=RawCapture(_png_bytes(), 32, 24, "image/png"))
    guard = ScreenCaptureGuard(capture_fn=recorder)
    with pytest.raises(CapturePolicyError):
        guard.capture(request)
    assert recorder.calls == 0
