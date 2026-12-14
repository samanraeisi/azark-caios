"""
AZARK OS — OS-level non-blocking flock guard for autonomous GPU/Git sessions.
Prevents concurrent execution across manual CLI runs, systemd units, and API calls.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

try:
    import fcntl
except ImportError:  # Windows: fcntl is POSIX-only; msvcrt provides byte-range locking.
    fcntl = None  # type: ignore[assignment]
    import msvcrt


class AutonomousLockError(RuntimeError):
    """Raised when another AZARK autonomous process already holds the execution lock."""


class AutonomousExecutionLock:
    """Kernel-managed advisory file lock (automatically released on process crash)."""

    def __init__(self, lock_path: Optional[str | Path] = None, label: str = "autonomous_runner"):
        default_path = Path(__file__).resolve().parents[2] / "azark_data" / "locks" / "autonomous_gpu.lock"
        self.lock_path = Path(lock_path) if lock_path else default_path
        self.label = label
        self._fd: Optional[int] = None

    @staticmethod
    def _try_lock_exclusive(fd: int) -> bool:
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR, 0o644)
        if not self._try_lock_exclusive(fd):
            holder = ""
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                holder = os.read(fd, 512).decode("utf-8", errors="ignore").strip()
            finally:
                os.close(fd)
            raise AutonomousLockError(
                f"Another AZARK autonomous session is already active ({self.lock_path}). Holder: {holder or 'unknown'}"
            )

        meta = {
            "pid": os.getpid(),
            "label": self.label,
            "acquired_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, (json.dumps(meta) + "\n").encode("utf-8"))
        os.fsync(fd)
        self._fd = fd

    def release(self) -> None:
        if self._fd is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(self._fd, fcntl.LOCK_UN)
                else:
                    try:
                        os.lseek(self._fd, 0, os.SEEK_SET)
                        msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
            finally:
                os.close(self._fd)
                self._fd = None

    def __enter__(self) -> "AutonomousExecutionLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()
