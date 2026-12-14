"""
AZARK OS — Persistent Rust Hardware Bridge (`azark-hwctl`).
Communicates over a thread-safe persistent NDJSON pipe with the zero-dependency
Rust NVML/sysfs daemon for ~2.3ms 5-subsystem telemetry and bounded control.
"""

from __future__ import annotations

import atexit
import getpass
import json
import logging
import os
import subprocess
import threading
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger("AZARK.Hardware.Bridge")


def resolve_hwctl_binary() -> Optional[Path]:
    """Locates the compiled release binary of `azark-hwctl`."""
    env_override = os.getenv("AZARK_HWCTL_BIN", "").strip()
    if env_override:
        p = Path(env_override)
        if p.exists() and os.access(p, os.X_OK):
            return p

    backend_root = Path(__file__).resolve().parents[2]
    candidate = backend_root / "native" / "azark_hwctl" / "target" / "release" / "azark-hwctl"
    if candidate.exists() and os.access(candidate, os.X_OK):
        return candidate
    return None


class NativeHardwareBridge:
    """Thread-safe IPC wrapper around `azark-hwctl serve` with automatic respawn."""

    def __init__(self, binary_path: Optional[Path] = None) -> None:
        self.binary_path = binary_path or resolve_hwctl_binary()
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None

    @property
    def available(self) -> bool:
        return self.binary_path is not None and self.binary_path.exists()

    def _ensure_daemon_locked(self) -> bool:
        if not self.available or self.binary_path is None:
            return False
        if self._proc is not None and self._proc.poll() is None:
            return True
        try:
            self._proc = subprocess.Popen(
                [str(self.binary_path), "serve"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
            return True
        except Exception as exc:
            logger.warning("Failed to launch azark-hwctl serve daemon: %s", exc)
            self._proc = None
            return False

    def _send_command_locked(self, line: str) -> Optional[Dict[str, Any]]:
        for attempt in range(2):
            if not self._ensure_daemon_locked():
                return None
            assert self._proc is not None
            try:
                assert self._proc.stdin is not None and self._proc.stdout is not None
                self._proc.stdin.write(line.strip() + "\n")
                self._proc.stdin.flush()
                raw = self._proc.stdout.readline()
                if not raw:
                    raise BrokenPipeError("azark-hwctl daemon returned EOF")
                return json.loads(raw)
            except Exception as exc:
                logger.debug("azark-hwctl IPC attempt %d failed: %s", attempt + 1, exc)
                self._terminate_locked()
        return None

    def _terminate_locked(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.stdin and not self._proc.stdin.closed:
                    self._proc.stdin.write("quit\n")
                    self._proc.stdin.flush()
            except Exception:
                pass
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.5)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None

    def snapshot(self) -> Optional[Dict[str, Any]]:
        """Collects a live 5-subsystem hardware snapshot (NVIDIA, AMD iGPU, CPU, RAM, ZRAM)."""
        with self._lock:
            return self._send_command_locked("snapshot")

    def get_nvidia_temp_c(self) -> Optional[float]:
        """Reads NVIDIA GPU temperature in Celsius via warm NVML IPC."""
        snap = self.snapshot()
        if not snap:
            return None
        nv = snap.get("nvidia") or {}
        if nv.get("available") and nv.get("temp_c") is not None:
            return float(nv["temp_c"])
        return None

    def apply(
        self,
        target: str,
        value: str = "",
        allow_sudo: bool = False,
    ) -> Dict[str, Any]:
        """
        Applies a bounded hardware control action through `azark-hwctl`.
        If unprivileged sysfs write fails with permission_denied and allow_sudo=True,
        attempts non-interactive `sudo -n` strictly against the compiled binary path.
        """
        if not self.available or self.binary_path is None:
            return {"ok": False, "error": "azark-hwctl binary unavailable"}

        cmd_tokens = [target.strip()]
        if value.strip():
            cmd_tokens.append(value.strip())

        with self._lock:
            res = self._send_command_locked("apply " + " ".join(cmd_tokens))
        if res is None:
            return {"ok": False, "error": "azark-hwctl IPC failed"}

        if (
            not res.get("ok")
            and res.get("permission_denied")
            and allow_sudo
        ):
            try:
                proc = subprocess.run(
                    ["sudo", "-n", str(self.binary_path), "apply", *cmd_tokens],
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                )
                if proc.stdout.strip():
                    return json.loads(proc.stdout.strip().splitlines()[-1])
                return {
                    "ok": False,
                    "permission_denied": True,
                    "error": (proc.stderr or "Non-interactive sudo elevation denied").strip(),
                    "sudoers_hint": f"Add scoped rule: {getpass.getuser()} ALL=(root) NOPASSWD: {self.binary_path} apply *",
                }
            except Exception as exc:
                return {"ok": False, "permission_denied": True, "error": str(exc)}

        return res

    def close(self) -> None:
        with self._lock:
            self._terminate_locked()


_bridge_instance: Optional[NativeHardwareBridge] = None


def get_hwctl_client() -> NativeHardwareBridge:
    global _bridge_instance
    if _bridge_instance is None:
        _bridge_instance = NativeHardwareBridge()
        atexit.register(_bridge_instance.close)
    return _bridge_instance
