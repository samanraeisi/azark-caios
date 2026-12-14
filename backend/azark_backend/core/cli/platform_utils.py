"""Cross-platform path, lock and probe helpers for the AZARK CLI.

Standard-library only. No hardcoded user paths: every location is derived
from ``pathlib``, environment variables, or well-known per-OS data dirs
(``%LOCALAPPDATA%`` on Windows, ``~/Library/Application Support`` on macOS,
``$XDG_DATA_HOME``/``~/.local/share`` on Linux).
"""

from __future__ import annotations

import os
import shlex
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Optional

__all__ = [
    "FileLock",
    "LockBusyError",
    "get_runtime_paths",
    "is_lock_held",
    "is_windows",
    "normalize_command_for_platform",
    "probe_tcp_port",
    "resolve_data_dir",
    "resolve_repo_root",
    "resolve_venv_python",
]


def is_windows() -> bool:
    return os.name == "nt"


def _is_repo_root(path: Path) -> bool:
    if not (path / "backend" / "azark_backend").is_dir():
        return False
    return (path / "scripts").is_dir() or (path / ".git").exists()


def resolve_repo_root(start: Optional[Path] = None) -> Path:
    """Walk up from ``start`` (default: cwd) to the AZARK-core repo root.

    A directory qualifies when it contains ``backend/azark_backend`` plus
    ``scripts/`` or ``.git``. Falls back to walking up from this file, then
    to the resolved start directory, so installed checkouts always resolve.
    """
    candidates = []
    if start is not None:
        candidates.append(Path(start))
    candidates.append(Path.cwd())
    # This file lives at <root>/backend/azark_backend/core/cli/platform_utils.py
    candidates.append(Path(__file__).resolve())
    for candidate in candidates:
        current = candidate.expanduser().resolve()
        if current.is_file():
            current = current.parent
        for parent in [current, *current.parents]:
            if _is_repo_root(parent):
                return parent
    return Path(start).expanduser().resolve() if start is not None else Path.cwd().resolve()


def resolve_data_dir() -> Path:
    """Per-user writable data directory, honoring ``AZARK_DATA_DIR``."""
    override = os.environ.get("AZARK_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
        return base / "azark-core"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "azark-core"
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser() / "azark-core"
    return Path.home() / ".local" / "share" / "azark-core"


def resolve_venv_python(repo_root: Path) -> Path:
    """Project venv interpreter (``Scripts/python.exe`` / ``bin/python``)."""
    venv_dir = Path(repo_root) / "backend" / "azark_backend" / ".venv"
    candidates = (
        [venv_dir / "Scripts" / "python.exe", venv_dir / "bin" / "python"]
        if os.name == "nt"
        else [venv_dir / "bin" / "python", venv_dir / "Scripts" / "python.exe"]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return Path(sys.executable)


def get_runtime_paths(repo_root: Optional[Path] = None) -> dict:
    """Resolved runtime paths as plain strings (JSON-friendly)."""
    root = resolve_repo_root(repo_root) if repo_root is not None else resolve_repo_root()
    backend_root = root / "backend" / "azark_backend"
    data_dir = resolve_data_dir()
    return {
        "repo_root": str(root),
        "backend_root": str(backend_root),
        "data_dir": str(data_dir),
        "logs_dir": str(data_dir / "logs"),
        "mcp_config": str(backend_root / "core" / "mcp" / "mcp_servers.json"),
        "env_file": str(backend_root / ".env"),
        "voice_client": str(root / "clients" / "voice"),
    }


# ---------------------------------------------------------------------------
# Cross-platform non-blocking file lock
# ---------------------------------------------------------------------------


class LockBusyError(RuntimeError):
    """Raised when a :class:`FileLock` is already held by another holder."""


def _acquire_fd(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        # Ensure the 1-byte locked region exists, then lock from offset 0.
        size = os.fstat(fd).st_size
        if size == 0:
            os.write(fd, b"0")
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _release_fd(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


class FileLock:
    """Non-blocking exclusive lock (``msvcrt.locking`` / ``fcntl.flock``).

    Usage::

        with FileLock(path):
            ...  # critical section

    Raises :class:`LockBusyError` immediately when another holder owns the
    lock. The lock file is created (with parents) if needed, but never
    deleted on release, and the descriptor is always closed on exit.
    """

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = Path(lock_path)
        self._fd: Optional[int] = None

    def acquire(self) -> "FileLock":
        if self._fd is not None:
            return self
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.lock_path), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            _acquire_fd(fd)
        except OSError as exc:
            os.close(fd)
            raise LockBusyError(f"Lock already held: {self.lock_path}") from exc
        self._fd = fd
        return self

    def release(self) -> None:
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        try:
            _release_fd(fd)
        finally:
            os.close(fd)

    def __enter__(self) -> "FileLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


def is_lock_held(lock_path: Path) -> bool:
    """Read-only probe: True when ``lock_path`` is currently locked elsewhere.

    Never creates, deletes, truncates or writes the lock file.
    """
    path = Path(lock_path)
    if not path.exists():
        return False
    try:
        fd = os.open(str(path), os.O_RDWR)
    except OSError:
        return False
    try:
        try:
            _acquire_fd(fd)
        except OSError:
            return True
        try:
            _release_fd(fd)
        except OSError:
            pass
        return False
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------
# Small platform helpers
# ---------------------------------------------------------------------------


def probe_tcp_port(host: str, port: int, timeout: float = 1.0) -> bool:
    """True when a TCP connect to ``host:port`` succeeds within ``timeout``."""
    try:
        port_int = int(port)
    except (TypeError, ValueError):
        return False
    if not (0 <= port_int <= 65535):
        return False
    sock: Optional[socket.socket] = None
    try:
        sock = socket.create_connection((host, port_int), timeout=timeout)
        return True
    except OSError:
        return False
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def normalize_command_for_platform(cmd: str) -> str:
    """Resolve the executable in a command string for the current platform.

    Maps bare names through ``shutil.which`` (on Windows preferring
    ``.exe`` then ``.cmd``/``.bat`` shims, which ``which`` already handles
    via PATHEXT), preserves arguments with platform-correct quoting, and
    returns the input trimmed-but-unchanged when nothing resolves.
    """
    raw = (cmd or "").strip()
    if not raw:
        return ""
    try:
        parts = shlex.split(raw, posix=os.name != "nt")
    except ValueError:
        return raw
    if not parts:
        return ""
    head, rest = parts[0], parts[1:]
    resolved: Optional[str] = None
    has_path_sep = ("/" in head) or ("\\" in head)
    has_ext = "." in Path(head).name
    if not has_path_sep and not has_ext:
        resolved = shutil.which(head)
        if resolved is None and os.name == "nt":
            for ext in (".exe", ".cmd", ".bat", ".com"):
                resolved = shutil.which(head + ext)
                if resolved:
                    break
    elif os.name == "nt" and not has_ext and not head.lower().endswith((".exe", ".cmd", ".bat", ".com")):
        candidate = shutil.which(head)
        if candidate:
            resolved = candidate
    final_parts = [resolved or head] + rest
    if os.name == "nt":
        return subprocess.list2cmdline(final_parts)
    return shlex.join(final_parts)
