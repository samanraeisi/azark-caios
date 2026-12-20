import ast
import json
import os
import platform
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Literal, Mapping


class PerceptionBlockedError(RuntimeError):
    """Raised when privacy policy blocks a sensitive window observation."""


class SensorUnavailableError(RuntimeError):
    """Raised when a desktop perception source cannot be read safely."""


@dataclass(frozen=True)
class WindowSnapshot:
    app_id: str
    title: str
    session_type: Literal["wayland", "x11", "windows", "unknown"]
    focused: bool
    is_sensitive: bool
    sensitivity_reason: str | None
    source_integrity: Literal["UNTRUSTED_EXTERNAL"] = "UNTRUSTED_EXTERNAL"
    confidentiality: Literal["PRIVATE", "SECRET"] = "PRIVATE"
    captured_at_utc: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class SensitiveWindowClassifier:
    _rules = (
        (re.compile(r"keepass|bitwarden|1password|onepassword|\bpass\b|vault", re.I), "password manager"),
        (
            re.compile(
                r"\bbank(?:ing)?\b|\bwallet\b|\bcrypto(?:currency)?\b|\bmetamask\b|"
                r"\bcoinbase\b|\bbinance\b|\bkraken\b|\bledger\b|\btrezor\b",
                re.I,
            ),
            "financial account or wallet",
        ),
        (
            re.compile(r"\bincognito\b|private browsing|\binprivate\b", re.I),
            "private browsing window",
        ),
        (
            re.compile(
                r"\bkeyring\b|\bpolkit\b|authentication required|\bsudo\b|"
                r"authenticate|authorization prompt",
                re.I,
            ),
            "operating system authentication prompt",
        ),
        (
            re.compile(r"(?:^|[/\\])\.env(?:\.[^/\\]*)?(?:$|\s)|secret[-_ ]?key", re.I),
            "secret or environment file",
        ),
    )

    def classify(self, app_id: str, title: str) -> str | None:
        candidate = f"{app_id}\n{title}"
        for pattern, reason in self._rules:
            if pattern.search(candidate):
                return reason
        return None


class WindowContextSensor:
    def __init__(
        self,
        command_runner: Callable[..., object] | None = None,
        provider: Callable[[], Mapping[str, object]] | None = None,
        block_sensitive: bool = False,
        platform_name: str | None = None,
        environment: Mapping[str, str] | None = None,
        classifier: SensitiveWindowClassifier | None = None,
    ) -> None:
        self.command_runner = command_runner or subprocess.run
        self.provider = provider
        self.block_sensitive = block_sensitive
        self.platform_name = platform_name or platform.system()
        self.environment = environment if environment is not None else os.environ
        self.classifier = classifier or SensitiveWindowClassifier()

    def capture(self) -> WindowSnapshot:
        if self.provider is not None:
            try:
                details = self.provider()
            except Exception as exc:
                raise SensorUnavailableError("Window context provider failed") from exc
            session = str(details.get("session_type", "unknown")).lower()
            if session not in ("wayland", "x11", "windows", "unknown"):
                session = "unknown"
        else:
            details, session = self._probe()

        app_id = str(details.get("app_id") or "unknown")
        title = str(details.get("title") or "")
        focused = bool(details.get("focused", True))
        reason = self.classifier.classify(app_id, title)
        if reason and self.block_sensitive:
            raise PerceptionBlockedError("Sensitive window context is blocked by privacy policy")
        return WindowSnapshot(
            app_id=app_id,
            title="[REDACTED_SENSITIVE_WINDOW]" if reason else title,
            session_type=session,  # type: ignore[arg-type]
            focused=focused,
            is_sensitive=reason is not None,
            sensitivity_reason=reason,
            confidentiality="SECRET" if reason else "PRIVATE",
            captured_at_utc=datetime.now(timezone.utc),
        )

    def _probe(self) -> tuple[Mapping[str, object], str]:
        system = self.platform_name.lower()
        try:
            if system == "windows":
                return self._windows_probe(), "windows"
            if system == "linux":
                session = self.environment.get("XDG_SESSION_TYPE", "").lower()
                if session == "wayland":
                    return self._wayland_probe(), "wayland"
                if session == "x11":
                    return self._x11_probe(), "x11"
                raise SensorUnavailableError("Linux desktop session type is unknown")
        except SensorUnavailableError:
            raise
        except (OSError, subprocess.SubprocessError, ValueError, TypeError) as exc:
            raise SensorUnavailableError("Unable to read the focused window") from exc
        raise SensorUnavailableError(f"Unsupported desktop platform: {self.platform_name}")

    def _run(self, *args: str) -> str:
        result = self.command_runner(
            list(args), capture_output=True, text=True, timeout=3, check=False
        )
        returncode = getattr(result, "returncode", 0)
        if returncode != 0:
            raise SensorUnavailableError(f"Desktop probe exited with status {returncode}")
        output = getattr(result, "stdout", result)
        if not isinstance(output, str):
            raise SensorUnavailableError("Desktop probe returned invalid output")
        return output

    def _wayland_probe(self) -> Mapping[str, object]:
        script = (
            "JSON.stringify((()=>{let w=global.display.get_focus_window();"
            "return {app_id:w?.get_wm_class(),title:w?.get_title(),focused:!!w}})())"
        )
        output = self._run(
            "gdbus",
            "call",
            "--session",
            "--dest",
            "org.gnome.Shell",
            "--object-path",
            "/org/gnome/Shell",
            "--method",
            "org.gnome.Shell.Eval",
            script,
        )
        match = re.search(r"'((?:\\.|[^'])*)'", output)
        if match is None:
            raise SensorUnavailableError("GNOME Shell returned no window context")
        try:
            payload = ast.literal_eval("'" + match.group(1) + "'")
            data = json.loads(payload)
        except (SyntaxError, ValueError, json.JSONDecodeError) as exc:
            raise SensorUnavailableError("GNOME Shell returned malformed window context") from exc
        if not isinstance(data, dict):
            raise SensorUnavailableError("GNOME Shell returned malformed window context")
        return data

    def _x11_probe(self) -> Mapping[str, object]:
        root = self._run("xprop", "-root", "_NET_ACTIVE_WINDOW")
        active = re.search(r"0x[0-9a-fA-F]+", root)
        if active is None or active.group(0) == "0x0":
            raise SensorUnavailableError("X11 has no active window")
        props = self._run("xprop", "-id", active.group(0), "WM_NAME", "WM_CLASS")
        title_match = re.search(r'WM_NAME(?:\([^)]*\))?\s*=\s*"((?:\\.|[^"])*)"', props)
        class_match = re.search(r'WM_CLASS(?:\([^)]*\))?\s*=\s*(.+)', props)
        title = title_match.group(1) if title_match else ""
        app_id = class_match.group(1).strip() if class_match else "unknown"
        return {"app_id": app_id, "title": title, "focused": True}

    @staticmethod
    def _windows_probe() -> Mapping[str, object]:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            raise SensorUnavailableError("Windows has no foreground window")
        title_buffer = ctypes.create_unicode_buffer(1024)
        class_buffer = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, title_buffer, len(title_buffer))
        user32.GetClassNameW(hwnd, class_buffer, len(class_buffer))
        if not title_buffer.value and not class_buffer.value:
            raise SensorUnavailableError("Windows returned no foreground window context")
        return {
            "app_id": class_buffer.value or "unknown",
            "title": title_buffer.value,
            "focused": True,
        }
