"""
AZARK OS — Cross-Platform Desktop & System Context Adapter.
Supports Windows Desktop (native Win32 GetForegroundWindow via ctypes, zero extra deps)
and Linux Desktop (X11 active window or truthful GNOME Wayland process/port sensing),
combined with real psutil resource metrics and live Git workspace inspection.
"""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import socket
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import psutil
from pydantic import BaseModel, Field


class OSContextSnapshot(BaseModel):
    captured_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    platform_id: str  # windows | linux_wayland | linux_x11 | linux_headless | darwin
    os_name: str
    window_capture: str  # win32_native | x11_native | restricted_wayland | unavailable
    active_window_title: Optional[str] = None
    active_process_name: Optional[str] = None
    active_app_groups: List[str] = Field(default_factory=list)
    primary_app_group: str = "other"
    cpu_pct: float = 0.0
    ram_pct: float = 0.0
    disk_pct: float = 0.0
    git_branch: Optional[str] = None
    git_dirty_count: int = 0
    git_backend_dirty: List[str] = Field(default_factory=list)
    git_frontend_dirty: List[str] = Field(default_factory=list)
    git_other_dirty: List[str] = Field(default_factory=list)
    active_local_ports: List[int] = Field(default_factory=list)
    state_hash: str = ""


_APP_GROUP_KEYWORDS: Dict[str, tuple[str, ...]] = {
    "ide": ("code", "pycharm", "cursor", "antigravity", "windsurf", "nvim", "vim", "idea", "zed"),
    "terminal": ("gnome-terminal", "kitty", "alacritty", "wezterm", "konsole", "wt.exe", "powershell", "cmd.exe", "tmux", "zsh", "bash"),
    "browser": ("chrome", "chromium", "firefox", "brave", "msedge", "edge", "zen"),
    "mt5_trading": ("terminal64", "metatrader", "mt5", "tradingview"),
    "docker": ("dockerd", "containerd", "podman"),
    "database": ("postgres", "qdrant", "neo4j", "redis-server"),
}

_MONITORED_LOCAL_PORTS = (8000, 3000, 11434, 15432, 16333, 17687)


def classify_app_group(name: str) -> str:
    low = (name or "").lower()
    for group, keywords in _APP_GROUP_KEYWORDS.items():
        if any(kw in low for kw in keywords):
            return group
    return "other"


class OSContextAdapter:
    """Read-only, cross-platform sensor feeding the Coco-style Proactive Observer."""

    def __init__(self, repo_root: Optional[Path] = None) -> None:
        self.repo_root = (repo_root or Path(__file__).resolve().parents[4]).resolve()
        psutil.cpu_percent(interval=None)

    def _detect_platform(self) -> tuple[str, str]:
        sys_name = platform.system()
        if sys_name == "Windows":
            return "windows", f"Windows {platform.release()}"
        if sys_name == "Darwin":
            return "darwin", f"macOS {platform.mac_ver()[0]}"
        session = (os.environ.get("XDG_SESSION_TYPE") or "").strip().lower()
        desktop = (os.environ.get("XDG_CURRENT_DESKTOP") or "").strip()
        if session == "wayland":
            return "linux_wayland", f"Linux ({desktop or 'Wayland'})"
        if session == "x11" or os.environ.get("DISPLAY"):
            return "linux_x11", f"Linux ({desktop or 'X11'})"
        return "linux_headless", "Linux (Headless)"

    def _capture_foreground_window(self, platform_id: str) -> tuple[str, Optional[str], Optional[str]]:
        """
        Captures the active desktop window title & process name when OS permits it.
        Never fabricates titles when blocked by Wayland compositor policies.
        """
        if platform_id == "windows" and sys.platform == "win32":
            try:
                import ctypes

                user32 = ctypes.windll.user32
                hwnd = user32.GetForegroundWindow()
                if not hwnd:
                    return "win32_native", None, None
                length = user32.GetWindowTextLengthW(hwnd)
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value.strip() or None

                pid = ctypes.c_ulong()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                proc_name = None
                if pid.value:
                    try:
                        proc_name = psutil.Process(pid.value).name()
                    except Exception:
                        proc_name = None
                return "win32_native", title, proc_name
            except Exception:
                return "unavailable", None, None

        if platform_id == "linux_x11":
            xdotool = shutil.which("xdotool")
            if xdotool:
                try:
                    out = subprocess.run(
                        [xdotool, "getactivewindow", "getwindowname"],
                        capture_output=True,
                        text=True,
                        timeout=0.5,
                        check=False,
                    )
                    title = out.stdout.strip() if out.returncode == 0 else None
                    pid_out = subprocess.run(
                        [xdotool, "getactivewindow", "getwindowpid"],
                        capture_output=True,
                        text=True,
                        timeout=0.5,
                        check=False,
                    )
                    proc_name = None
                    if pid_out.returncode == 0 and pid_out.stdout.strip().isdigit():
                        try:
                            proc_name = psutil.Process(int(pid_out.stdout.strip())).name()
                        except Exception:
                            proc_name = None
                    return "x11_native", title or None, proc_name
                except Exception:
                    return "unavailable", None, None
            return "unavailable", None, None

        if platform_id == "linux_wayland":
            return "restricted_wayland", None, None

        return "unavailable", None, None

    def _scan_active_app_groups(self) -> List[str]:
        groups: set[str] = set()
        try:
            for proc in psutil.process_iter(attrs=["name"]):
                pname = proc.info.get("name") or ""
                grp = classify_app_group(pname)
                if grp != "other":
                    groups.add(grp)
        except Exception:
            pass
        priority = ("mt5_trading", "ide", "terminal", "browser", "docker", "database")
        return [g for g in priority if g in groups]

    def _scan_local_ports(self) -> List[int]:
        active: List[int] = []
        for port in _MONITORED_LOCAL_PORTS:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.08):
                    active.append(port)
            except OSError:
                continue
        return active

    def _inspect_git(self) -> tuple[Optional[str], List[str], List[str], List[str]]:
        if not (self.repo_root / ".git").exists():
            return None, [], [], []
        branch: Optional[str] = None
        backend_dirty: List[str] = []
        frontend_dirty: List[str] = []
        other_dirty: List[str] = []
        try:
            b_res = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=str(self.repo_root),
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if b_res.returncode == 0:
                branch = b_res.stdout.strip() or None

            s_res = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=str(self.repo_root),
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            if s_res.returncode == 0:
                for ln in s_res.stdout.splitlines():
                    if len(ln) < 4:
                        continue
                    rel = ln[3:].strip().split(" -> ")[-1].strip('"')
                    if rel.startswith("backend/"):
                        backend_dirty.append(rel)
                    elif rel.startswith("frontend/"):
                        frontend_dirty.append(rel)
                    else:
                        other_dirty.append(rel)
        except Exception:
            pass
        return branch, backend_dirty, frontend_dirty, other_dirty

    def capture(self) -> OSContextSnapshot:
        platform_id, os_name = self._detect_platform()
        window_capture, win_title, proc_name = self._capture_foreground_window(platform_id)
        app_groups = self._scan_active_app_groups()
        primary_group = (
            classify_app_group(proc_name or win_title or "")
            if (proc_name or win_title)
            else (app_groups[0] if app_groups else "other")
        )
        if primary_group == "other" and app_groups:
            primary_group = app_groups[0]

        cpu_pct = round(float(psutil.cpu_percent(interval=None)), 1)
        ram_pct = round(float(psutil.virtual_memory().percent), 1)
        try:
            disk_pct = round(float(psutil.disk_usage(str(self.repo_root)).percent), 1)
        except Exception:
            disk_pct = 0.0

        branch, be_dirty, fe_dirty, oth_dirty = self._inspect_git()
        dirty_count = len(be_dirty) + len(fe_dirty) + len(oth_dirty)
        ports = self._scan_local_ports()

        # Bucketed state hash prevents unnecessary re-scoring on minor 1% CPU jitter
        sig_payload = "|".join(
            [
                platform_id,
                primary_group,
                (win_title or "")[:80],
                branch or "",
                str(dirty_count),
                ",".join(be_dirty[:3] + fe_dirty[:3]),
                str(int(ram_pct // 10) * 10),
                ",".join(str(p) for p in ports),
            ]
        )
        state_hash = hashlib.sha256(sig_payload.encode("utf-8")).hexdigest()[:16]

        return OSContextSnapshot(
            platform_id=platform_id,
            os_name=os_name,
            window_capture=window_capture,
            active_window_title=win_title,
            active_process_name=proc_name,
            active_app_groups=app_groups,
            primary_app_group=primary_group,
            cpu_pct=cpu_pct,
            ram_pct=ram_pct,
            disk_pct=disk_pct,
            git_branch=branch,
            git_dirty_count=dirty_count,
            git_backend_dirty=be_dirty[:12],
            git_frontend_dirty=fe_dirty[:12],
            git_other_dirty=oth_dirty[:8],
            active_local_ports=ports,
            state_hash=state_hash,
        )
