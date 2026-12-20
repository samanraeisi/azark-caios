import json
import subprocess

import pytest

from core.perception.accessibility_tree import (
    AccessibilityExtractor,
    AccessibilityLimits,
)
from core.perception.window_context import (
    PerceptionBlockedError,
    SensorUnavailableError,
    WindowContextSensor,
)


def test_wayland_gnome_gdbus_output_is_parsed_and_marked_untrusted():
    response = "(true, " + repr(json.dumps({
        "app_id": "org.example.Editor",
        "title": "Notes",
        "focused": True,
    })) + ")"
    calls = []

    def runner(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, response, "")

    snapshot = WindowContextSensor(
        command_runner=runner,
        platform_name="Linux",
        environment={"XDG_SESSION_TYPE": "wayland"},
    ).capture()

    assert snapshot.app_id == "org.example.Editor"
    assert snapshot.title == "Notes"
    assert snapshot.session_type == "wayland"
    assert snapshot.source_integrity == "UNTRUSTED_EXTERNAL"
    assert calls[0][0][0] == "gdbus"
    assert calls[0][1]["timeout"] == 3


def test_windows_provider_seam_returns_untrusted_snapshot():
    snapshot = WindowContextSensor(
        provider=lambda: {
            "app_id": "EditorWindow",
            "title": "Draft",
            "focused": True,
            "session_type": "windows",
        }
    ).capture()

    assert snapshot.session_type == "windows"
    assert snapshot.title == "Draft"
    assert snapshot.source_integrity == "UNTRUSTED_EXTERNAL"


def test_x11_active_window_properties_are_parsed():
    outputs = iter(
        [
            "_NET_ACTIVE_WINDOW(WINDOW): window id # 0x2400007",
            'WM_NAME(STRING) = "Terminal"\nWM_CLASS(STRING) = "terminal", "XTerm"',
        ]
    )

    def runner(args, **kwargs):
        return subprocess.CompletedProcess(args, 0, next(outputs), "")

    snapshot = WindowContextSensor(
        command_runner=runner,
        platform_name="Linux",
        environment={"XDG_SESSION_TYPE": "x11"},
    ).capture()

    assert snapshot.session_type == "x11"
    assert snapshot.title == "Terminal"
    assert "XTerm" in snapshot.app_id
    assert snapshot.source_integrity == "UNTRUSTED_EXTERNAL"


def test_unavailable_platform_probe_fails_closed():
    def missing_runner(*args, **kwargs):
        raise FileNotFoundError("gdbus not installed")

    sensor = WindowContextSensor(
        command_runner=missing_runner,
        platform_name="Linux",
        environment={"XDG_SESSION_TYPE": "wayland"},
    )

    with pytest.raises(SensorUnavailableError):
        sensor.capture()


@pytest.mark.parametrize(
    ("app_id", "title"),
    [
        ("com.bitwarden.desktop", "Bitwarden"),
        ("org.mozilla.firefox", "Private Browsing - Firefox"),
        ("browser", "My Banking account"),
        ("org.gnome.keyring", "Unlock Keyring"),
        ("editor", "Editing /project/.env"),
    ],
)
def test_sensitive_window_is_redacted(app_id, title):
    snapshot = WindowContextSensor(
        provider=lambda: {
            "app_id": app_id,
            "title": title,
            "session_type": "x11",
        }
    ).capture()

    assert snapshot.title == "[REDACTED_SENSITIVE_WINDOW]"
    assert snapshot.is_sensitive is True
    assert snapshot.sensitivity_reason
    assert snapshot.confidentiality == "SECRET"
    assert snapshot.source_integrity == "UNTRUSTED_EXTERNAL"


def test_sensitive_window_can_be_blocked():
    sensor = WindowContextSensor(
        provider=lambda: {
            "app_id": "wallet",
            "title": "Account",
            "session_type": "windows",
        },
        block_sensitive=True,
    )

    with pytest.raises(PerceptionBlockedError):
        sensor.capture()


def test_accessibility_depth_and_node_caps_truncate_tree():
    tree = {
        "role": "window",
        "name": "root",
        "children": [
            {"role": "panel", "name": "first", "children": [
                {"role": "button", "name": "too deep"},
            ]},
            {"role": "button", "name": "over node cap"},
        ],
    }

    snapshot = AccessibilityExtractor(
        tree_provider=lambda _: tree,
        limits=AccessibilityLimits(max_depth=1, max_nodes=2),
    ).extract("app")

    assert snapshot.node_count == 2
    assert snapshot.truncated is True
    assert len(snapshot.root.children) == 1
    assert snapshot.source_integrity == "UNTRUSTED_EXTERNAL"


def test_accessibility_character_cap_truncates_captured_text():
    snapshot = AccessibilityExtractor(
        tree_provider=lambda _: {
            "role": "window",
            "name": "abcdefgh",
            "value": "ijklmnop",
        },
        limits=AccessibilityLimits(max_text_chars=16),
    ).extract("app")

    assert snapshot.root.name == "abcdefgh"
    assert snapshot.root.value == "ij"
    assert len(snapshot.root.role + snapshot.root.name + snapshot.root.value) == 16
    assert snapshot.truncated is True


def test_accessibility_sensitive_fields_are_redacted_and_secret():
    snapshot = AccessibilityExtractor(
        tree_provider=lambda _: {
            "role": "window",
            "name": "Login",
            "children": [
                {"role": "password text field", "name": "Password", "value": "swordfish"},
                {"role": "text field", "name": "OTP code", "value": "123456"},
                {"role": "text field", "name": "API token", "value": "secret-token"},
            ],
        }
    ).extract("app")

    fields = snapshot.root.children
    assert [field.value for field in fields] == ["[REDACTED]"] * 3
    assert all(field.value_redacted for field in fields)
    assert snapshot.redacted_field_count == 3
    assert snapshot.confidentiality == "SECRET"
    assert snapshot.source_integrity == "UNTRUSTED_EXTERNAL"


def test_accessibility_default_confidentiality_and_integrity():
    snapshot = AccessibilityExtractor(
        tree_provider=lambda _: {"role": "button", "name": "Continue"}
    ).extract("app")

    assert snapshot.source_integrity == "UNTRUSTED_EXTERNAL"
    assert snapshot.confidentiality == "PRIVATE"


def test_accessibility_limits_reject_values_above_hard_caps():
    with pytest.raises(ValueError):
        AccessibilityLimits(max_nodes=513)
