"""Offline integration tests for Phase 5 desktop perception wiring.

Covers package exports, default fail-closed guard wiring, router mounting in
the live ``create_app()``, the additive ``desktop_perception`` defense-status
key, and an end-to-end offline flow: real ``WindowContextSensor`` /
``AccessibilityExtractor`` / ``ScreenCaptureGuard`` behind ``PerceptionGuard``
with a real ``IFCRuntimeGuard``. No live desktop, DB, or network is touched.
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import asdict
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from api.v1.perception_router import router as perception_router
from api.v1.system_router import router as system_router
from core.perception.accessibility_tree import AccessibilityExtractor
from core.perception.perception_guard import (
    PerceptionGuard,
    get_perception_guard,
    reset_perception_guard,
    set_perception_guard,
)
from core.perception.screen_capture import (
    CaptureRequest,
    RawCapture,
    RedactionRegion,
    ScreenCaptureGuard,
)
from core.perception.window_context import WindowContextSensor
from core.runtime.v2_wiring import (
    V2DefenseRuntime,
    get_v2_defense_runtime,
    reset_v2_defense_runtime,
    set_v2_defense_runtime,
)
from core.security.api_auth import (
    ENV_ADMIN_KEY,
    ENV_OPERATOR_KEY,
    ENV_VIEWER_KEY,
)
from core.security.ifc import (
    Confidentiality,
    IFCRuntimeGuard,
    Integrity,
    reset_ifc_runtime_guard,
)
from core.skills.loader import SkillRegistry

VIEWER_TOKEN = "viewer-credential-5544-integration"
OPERATOR_TOKEN = "operator-credential-6655-integration"
ADMIN_TOKEN = "admin-credential-7766-integration"
SECRET_FIELD_VALUE = "swordfish-offline-secret-value"


@pytest.fixture(autouse=True)
def _isolate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for name in (
        "AZARK_PERCEPTION_ENABLED",
        "AZARK_ADMIN_KEY",
        "AZARK_API_KEY",
        "EDGE_AUTH_TOKEN",
        "AZARK_MCP_PINNING_MODE",
        "AZARK_NIGHTLY_EVOLUTION_ENABLED",
        "AZARK_NIGHTLY_EVOLUTION_MODE",
        "AZARK_BITEMPORAL_BACKEND",
        "AZARK_BITEMPORAL_SQLITE_PATH",
        "AZARK_BITEMPORAL_MEMORY_SQLITE_PATH",
        "AZARK_NEO4J_URI",
        "NEO4J_URI",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(ENV_VIEWER_KEY, VIEWER_TOKEN)
    monkeypatch.setenv(ENV_OPERATOR_KEY, OPERATOR_TOKEN)
    monkeypatch.setenv(ENV_ADMIN_KEY, ADMIN_TOKEN)
    monkeypatch.setenv("AZARK_MCP_TOOL_PINS_PATH", str(tmp_path / "mcp_tool_pins.json"))
    monkeypatch.setenv("AZARK_EVOLUTION_STATE_DIR", str(tmp_path / "evolution"))
    reset_perception_guard()
    reset_v2_defense_runtime()
    reset_ifc_runtime_guard()
    yield
    reset_perception_guard()
    reset_v2_defense_runtime()
    reset_ifc_runtime_guard()


@pytest.fixture()
def client() -> TestClient:
    app = FastAPI()
    app.include_router(perception_router)
    app.include_router(system_router)
    return TestClient(app)


def _headers(token: str) -> dict[str, str]:
    return {"X-AZARK-API-KEY": token}


def _png_bytes(width: int = 32, height: int = 24) -> bytes:
    image = Image.new("RGB", (width, height), (255, 255, 255))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _window_adapter(sensor: WindowContextSensor):
    def invoke(*, actor_id: str, purpose: str, extra: dict):
        return asdict(sensor.capture())

    return invoke


def _accessibility_adapter(extractor: AccessibilityExtractor):
    def invoke(*, actor_id: str, purpose: str, extra: dict):
        return asdict(extractor.extract(str(extra.get("app_id", "unknown"))))

    return invoke


def _screen_adapter(capture_guard: ScreenCaptureGuard):
    def invoke(*, actor_id: str, purpose: str, extra: dict):
        artifact = capture_guard.capture(
            CaptureRequest(
                consent_granted=True,
                purpose=purpose,
                actor_id=actor_id,
                is_sensitive_context=extra.get("is_sensitive_context") is True,
                redaction_regions=list(extra.get("redaction_regions") or []),
            )
        )
        return {
            "artifact_id": artifact.artifact_id,
            "sha256": artifact.sha256,
            "byte_size": artifact.byte_size,
            "width": artifact.width,
            "height": artifact.height,
            "mime_type": artifact.mime_type,
            "redaction_applied": artifact.redaction_applied,
            "redacted_regions": [
                {"x": r.x, "y": r.y, "w": r.w, "h": r.h, "reason": r.reason}
                for r in artifact.redacted_regions
            ],
            "confidentiality": artifact.flow_label.confidentiality.name,
            "source_integrity": artifact.flow_label.integrity.name,
            "is_sensitive": artifact.is_sensitive,
        }

    return invoke


def _offline_window_sensor(calls: list | None = None) -> WindowContextSensor:
    def provider() -> dict:
        if calls is not None:
            calls.append("window")
        return {
            "app_id": "org.mozilla.firefox",
            "title": "My Banking account",
            "focused": True,
            "session_type": "x11",
        }

    return WindowContextSensor(provider=provider)


def _offline_accessibility_extractor() -> AccessibilityExtractor:
    return AccessibilityExtractor(
        tree_provider=lambda _app_id: {
            "role": "window",
            "name": "Login",
            "children": [
                {
                    "role": "password text field",
                    "name": "Password",
                    "value": SECRET_FIELD_VALUE,
                },
                {"role": "button", "name": "Continue", "value": "Sign in"},
            ],
        }
    )


def _offline_capture_guard() -> ScreenCaptureGuard:
    png = _png_bytes()
    return ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(png, 32, 24, "image/png")
    )


def _runtime(tmp_path: Path, **kwargs) -> V2DefenseRuntime:
    kwargs.setdefault("workspace", tmp_path)
    kwargs.setdefault("tool_pins_path", tmp_path / "mcp_tool_pins.json")
    kwargs.setdefault("skill_registry", SkillRegistry([]))
    kwargs.setdefault("env", {})
    return V2DefenseRuntime(**kwargs)


class _ExplodingStatusGuard:
    def status_snapshot(self):
        raise RuntimeError("status backend exploded")


class _StatusStubGuard:
    def __init__(self, snapshot: dict) -> None:
        self._snapshot = snapshot

    def status_snapshot(self) -> dict:
        return dict(self._snapshot)


def test_package_exports_and_legacy_submodules() -> None:
    import core.perception as perception_package
    from core.perception.engine import PerceptionEngine

    for symbol in (
        "WindowContextSensor",
        "WindowSnapshot",
        "PerceptionBlockedError",
        "SensorUnavailableError",
        "SensitiveWindowClassifier",
        "AccessibilityExtractor",
        "AccessibilityLimits",
        "AccessibilitySnapshot",
        "ScreenCaptureGuard",
        "CaptureRequest",
        "CaptureArtifact",
        "RedactionRegion",
        "PerceptionGuard",
        "PerceptionAuditLedger",
        "ObservationDeniedError",
        "get_perception_guard",
        "set_perception_guard",
        "reset_perception_guard",
    ):
        assert hasattr(perception_package, symbol), symbol
        assert symbol in perception_package.__all__
    assert PerceptionEngine is not None


def test_create_app_registers_perception_routes() -> None:
    from api.server import create_app

    app = create_app()
    paths = set(app.openapi()["paths"].keys())
    expected = {
        "/api/v1/perception/status",
        "/api/v1/perception/kill-switch",
        "/api/v1/perception/observe",
        "/api/v1/perception/audit",
    }
    missing = sorted(expected - paths)
    assert not missing, f"Missing perception routes on live app: {missing}"


def test_default_guard_disabled_and_offline_safe() -> None:
    guard = get_perception_guard()
    assert guard.enabled is False
    snapshot = guard.status_snapshot()
    assert snapshot["enabled"] is False
    assert snapshot["chain_valid"] is True
    assert set(snapshot["providers_configured"].keys()) == {
        "window",
        "accessibility",
        "screen",
    }
    assert all(
        isinstance(value, bool) for value in snapshot["providers_configured"].values()
    )


def test_defense_status_desktop_perception_disabled_by_default(
    client: TestClient, tmp_path: Path
) -> None:
    runtime = _runtime(tmp_path)
    set_v2_defense_runtime(runtime)

    unauthenticated = client.get("/api/v1/system/v2-defense-status")
    assert unauthenticated.status_code in (401, 403)

    response = client.get(
        "/api/v1/system/v2-defense-status", headers=_headers(VIEWER_TOKEN)
    )
    assert response.status_code == 200
    body = response.json()

    # Original v2 contract preserved exactly.
    assert body["version"] == "2.0.0-mit"
    assert set(body["defenses"].keys()) == {
        "mcp_hash_pinning",
        "privacy_gate",
        "ifc_policy_gate",
        "flowsh_sandbox",
        "living_memory",
        "skill_router",
        "nightly_evolution",
    }
    assert "phase3_4_engines" in body

    desktop = body["desktop_perception"]
    assert desktop["available"] is True
    assert desktop["enabled"] is False
    assert desktop["chain_valid"] is True
    assert desktop["kill_switch_engaged"] is False


def test_defense_status_degraded_when_perception_guard_raises(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, perception_guard=_ExplodingStatusGuard())
    status = runtime.defense_status()["desktop_perception"]
    assert status["available"] is False
    assert status["degraded"] is True
    assert status["enabled"] is False
    assert status["chain_valid"] is False
    assert status["error"] == "RuntimeError"

    runtime.perception_guard = None
    missing = runtime.defense_status()["desktop_perception"]
    assert missing["available"] is False
    assert missing["degraded"] is True
    assert missing["enabled"] is False
    assert missing["chain_valid"] is False


def test_get_v2_defense_runtime_perception_override(tmp_path: Path) -> None:
    stub = _StatusStubGuard(
        {
            "enabled": True,
            "kill_switch_engaged": False,
            "chain_valid": True,
            "total_observations": 3,
            "denied_count": 1,
            "audit_entries": 4,
            "max_observations_per_minute": 12,
            "providers_configured": {"window": True, "screen": True},
        }
    )
    runtime = get_v2_defense_runtime(
        workspace=tmp_path,
        tool_pins_path=tmp_path / "mcp_tool_pins.json",
        skill_registry=SkillRegistry([]),
        env={},
        perception_guard=stub,
    )
    assert runtime.perception_guard is stub
    desktop = runtime.defense_status()["desktop_perception"]
    assert desktop["available"] is True
    assert desktop["enabled"] is True
    assert desktop["total_observations"] == 3
    assert desktop["providers_configured"] == {"window": True, "screen": True}


def test_default_off_observe_403_and_audit_deny(client: TestClient) -> None:
    calls: list = []
    guard = PerceptionGuard(
        enabled=False,
        providers={"window": _window_adapter(_offline_window_sensor(calls))},
        provider_resolver=lambda _: None,
    )
    set_perception_guard(guard)
    try:
        response = client.post(
            "/api/v1/perception/observe",
            json={"kind": "window", "purpose": "context check"},
            headers=_headers(ADMIN_TOKEN),
        )
        assert response.status_code == 403
        assert calls == []

        audit = client.get("/api/v1/perception/audit", headers=_headers(VIEWER_TOKEN))
        assert audit.status_code == 200
        body = audit.json()
        assert body["chain_valid"] is True
        assert body["entries"][-1]["decision"] == "DENY"
        assert body["entries"][-1]["reason"] == "guard_disabled"
    finally:
        reset_perception_guard()


def test_enabled_offline_flow_redacts_tags_and_blocks_ifc_exfiltration(
    client: TestClient,
) -> None:
    ifc_guard = IFCRuntimeGuard()
    png = _png_bytes()
    capture_guard = ScreenCaptureGuard(
        capture_fn=lambda: RawCapture(png, 32, 24, "image/png")
    )
    guard = PerceptionGuard(
        enabled=True,
        providers={
            "window": _window_adapter(_offline_window_sensor()),
            "accessibility": _accessibility_adapter(_offline_accessibility_extractor()),
            "screen": _screen_adapter(capture_guard),
        },
        provider_resolver=lambda _: None,
        ifc_guard=ifc_guard,
    )
    set_perception_guard(guard)
    try:
        # --- Sensitive window: title redacted, SECRET lineage ---------------
        window_resp = client.post(
            "/api/v1/perception/observe",
            json={"kind": "window", "purpose": "focus context"},
            headers=_headers(ADMIN_TOKEN),
        )
        assert window_resp.status_code == 200
        window_body = window_resp.json()
        window_result = window_body["result"]
        assert window_result["title"] == "[REDACTED_SENSITIVE_WINDOW]"
        assert window_result["is_sensitive"] is True
        assert window_result["confidentiality"] == "SECRET"
        assert window_result["source_integrity"] == "UNTRUSTED_EXTERNAL"

        window_node = ifc_guard.lineage.get_node(window_body["lineage_node_id"])
        assert window_node is not None
        assert window_node.label.integrity is Integrity.UNTRUSTED_EXTERNAL
        assert window_node.label.confidentiality is Confidentiality.SECRET
        assert window_node.operation == "perception.observe.window"

        # --- Accessibility: sensitive field values redacted ------------------
        a11y_resp = client.post(
            "/api/v1/perception/observe",
            json={"kind": "accessibility", "purpose": "form inspection"},
            headers=_headers(ADMIN_TOKEN),
        )
        assert a11y_resp.status_code == 200
        assert SECRET_FIELD_VALUE not in a11y_resp.text
        a11y_result = a11y_resp.json()["result"]
        assert a11y_result["confidentiality"] == "SECRET"
        assert a11y_result["redacted_field_count"] == 1
        values = [child["value"] for child in a11y_result["root"]["children"]]
        assert values[0] == "[REDACTED]"

        a11y_node_id = a11y_resp.json()["lineage_node_id"]
        a11y_node = ifc_guard.lineage.get_node(a11y_node_id)
        assert a11y_node is not None
        assert a11y_node.label.confidentiality is Confidentiality.SECRET
        assert a11y_node.label.integrity is Integrity.UNTRUSTED_EXTERNAL

        # --- Screen: consent gate, then PRIVATE capture ----------------------
        denied_screen = client.post(
            "/api/v1/perception/observe",
            json={"kind": "screen", "purpose": "ui check"},
            headers=_headers(ADMIN_TOKEN),
        )
        assert denied_screen.status_code == 403

        screen_resp = client.post(
            "/api/v1/perception/observe",
            json={
                "kind": "screen",
                "purpose": "ui check",
                "consent_granted": True,
            },
            headers=_headers(ADMIN_TOKEN),
        )
        assert screen_resp.status_code == 200
        screen_body = screen_resp.json()
        screen_result = screen_body["result"]
        assert screen_result["mime_type"] == "image/png"
        assert screen_result["confidentiality"] == "PRIVATE"
        assert screen_result["source_integrity"] == "UNTRUSTED_EXTERNAL"
        assert screen_result["sha256"] == hashlib.sha256(png).hexdigest()

        # --- Sensitive screen via direct guard call: redaction + SECRET -----
        direct = guard.observe(
            kind="screen",
            actor_id="operator-1",
            purpose="credential prompt check",
            consent_granted=True,
            extra={
                "is_sensitive_context": True,
                "redaction_regions": [RedactionRegion(0, 0, 8, 8, "password_box")],
            },
        )
        assert direct["result"]["redaction_applied"] is True
        assert direct["result"]["is_sensitive"] is True
        assert direct["result"]["sha256"] != hashlib.sha256(png).hexdigest()
        direct_node = ifc_guard.lineage.get_node(direct["lineage_node_id"])
        assert direct_node is not None
        assert direct_node.label.confidentiality is Confidentiality.SECRET
        assert direct_node.label.integrity is Integrity.UNTRUSTED_EXTERNAL

        # --- IFC blocks exfiltration and privileged-shell flow ---------------
        for node_id in (window_body["lineage_node_id"], a11y_node_id):
            egress = ifc_guard.evaluate_sink(node_id, "public_egress")
            assert egress.allowed is False
            assert egress.action == "DENY"
            shell = ifc_guard.evaluate_sink(node_id, "local_shell_tool")
            assert shell.allowed is False
            assert shell.action == "DENY"

        private_egress = ifc_guard.evaluate_sink(
            screen_body["lineage_node_id"], "public_egress"
        )
        assert private_egress.allowed is False
        private_shell = ifc_guard.evaluate_sink(
            screen_body["lineage_node_id"], "local_shell_tool"
        )
        assert private_shell.allowed is False

        assert guard.ledger.verify_chain() is True
        assert ifc_guard.lineage.verify_chain() is True
    finally:
        reset_perception_guard()


def test_kill_switch_blocks_until_released(client: TestClient) -> None:
    guard = PerceptionGuard(
        enabled=True,
        providers={"window": _window_adapter(_offline_window_sensor())},
        provider_resolver=lambda _: None,
    )
    set_perception_guard(guard)
    observe_body = {"kind": "window", "purpose": "context check"}
    try:
        ok = client.post(
            "/api/v1/perception/observe",
            json=observe_body,
            headers=_headers(ADMIN_TOKEN),
        )
        assert ok.status_code == 200

        engaged = client.post(
            "/api/v1/perception/kill-switch",
            json={"engage": True, "reason": "privacy incident drill"},
            headers=_headers(ADMIN_TOKEN),
        )
        assert engaged.status_code == 200
        assert engaged.json()["status"]["kill_switch_engaged"] is True

        blocked = client.post(
            "/api/v1/perception/observe",
            json=observe_body,
            headers=_headers(ADMIN_TOKEN),
        )
        assert blocked.status_code == 403

        audit = client.get("/api/v1/perception/audit", headers=_headers(VIEWER_TOKEN))
        assert audit.status_code == 200
        assert audit.json()["entries"][-1]["decision"] == "DENY"
        assert audit.json()["entries"][-1]["reason"] == "kill_switch_engaged"

        viewer_attempt = client.post(
            "/api/v1/perception/kill-switch",
            json={"engage": False, "reason": "viewer must not release"},
            headers=_headers(VIEWER_TOKEN),
        )
        assert viewer_attempt.status_code == 403

        released = client.post(
            "/api/v1/perception/kill-switch",
            json={"engage": False, "reason": "incident cleared"},
            headers=_headers(ADMIN_TOKEN),
        )
        assert released.status_code == 200
        assert released.json()["status"]["kill_switch_engaged"] is False

        restored = client.post(
            "/api/v1/perception/observe",
            json=observe_body,
            headers=_headers(ADMIN_TOKEN),
        )
        assert restored.status_code == 200
        assert guard.ledger.verify_chain() is True
    finally:
        reset_perception_guard()
