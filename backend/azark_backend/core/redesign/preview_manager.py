"""Bounded localhost preview lifecycle for isolated redesign worktrees."""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import signal
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_SENSITIVE_ENV_RE = re.compile(r"(?:_API_KEY|_TOKEN|_SECRET)$", re.IGNORECASE)


class PreviewManager:
    """Runs at most one local Next.js preview process at a time."""

    def __init__(
        self,
        repo_root: str | Path,
        *,
        port: int | None = None,
        process_launcher: Callable[..., Any] = subprocess.Popen,
    ) -> None:
        configured_port = os.getenv("AZARK_REDESIGN_PREVIEW_PORT", "3001")
        try:
            resolved_port = int(port if port is not None else configured_port)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "AZARK_REDESIGN_PREVIEW_PORT must be a valid TCP port."
            ) from exc
        if not 1024 <= resolved_port <= 65535 or resolved_port == 3000:
            raise ValueError(
                "Redesign preview port must be 1024-65535 and cannot be 3000."
            )
        self.repo_root = Path(repo_root).expanduser().resolve()
        self.port = resolved_port
        self._process_launcher = process_launcher
        self._active: dict[str, Any] | None = None
        self._lock = threading.RLock()

    @staticmethod
    def _safe_environment() -> dict[str, str]:
        if os.name == "nt":
            allowed = {
                "APPDATA",
                "COMSPEC",
                "LOCALAPPDATA",
                "PATH",
                "PATHEXT",
                "SYSTEMROOT",
                "TEMP",
                "TMP",
                "USERPROFILE",
            }
        else:
            allowed = {"HOME", "LANG", "LC_ALL", "PATH", "TMPDIR"}
        return {
            key: value
            for key, value in os.environ.items()
            if key.upper() in allowed and not _SENSITIVE_ENV_RE.search(key)
        }

    @staticmethod
    def _link_or_copy(source: Path, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(source, destination, target_is_directory=source.is_dir())
            return
        except (NotImplementedError, OSError):
            pass

        if os.name == "nt" and source.is_dir():
            create_symbolic_link = getattr(
                ctypes.windll.kernel32, "CreateSymbolicLinkW", None
            )
            if create_symbolic_link is not None:
                flags = 0x1 | 0x2
                if create_symbolic_link(str(destination), str(source), flags):
                    return

        if source.is_dir():
            shutil.copytree(source, destination)
        else:
            shutil.copy2(source, destination)

    def _prepare_frontend(self, worktree_path: Path) -> Path:
        worktree = worktree_path.expanduser().resolve()
        if not worktree.is_dir():
            raise FileNotFoundError("Redesign worktree does not exist.")
        frontend = (worktree / "frontend" / "azark_frontend").resolve()
        if not frontend.is_relative_to(worktree) or not frontend.is_dir():
            raise ValueError("Redesign worktree frontend directory is invalid.")

        source_frontend = self.repo_root / "frontend" / "azark_frontend"
        source_modules = source_frontend / "node_modules"
        target_modules = frontend / "node_modules"
        if not target_modules.exists():
            if not source_modules.is_dir() or not (source_modules / "next").is_dir():
                raise FileNotFoundError(
                    "Repository frontend node_modules with Next.js are unavailable."
                )
            self._link_or_copy(source_modules, target_modules)

        source_env = source_frontend / ".env.local"
        target_env = frontend / ".env.local"
        if not target_env.exists() and source_env.is_file():
            self._link_or_copy(source_env, target_env)
        return frontend

    @staticmethod
    def _record(active: dict[str, Any] | None, port: int) -> dict[str, Any]:
        if active is None:
            return {
                "active": False,
                "url": None,
                "port": None,
                "pid": None,
                "status": "STOPPED",
                "run_id": None,
            }
        process = active["process"]
        running = process.poll() is None
        return {
            "active": running,
            "url": f"http://127.0.0.1:{port}" if running else None,
            "port": port if running else None,
            "pid": getattr(process, "pid", None) if running else None,
            "status": "RUNNING" if running else "STOPPED",
            "run_id": active["run_id"],
        }

    def snapshot(self, run_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            active = self._active
            if active is not None and run_id is not None and active["run_id"] != run_id:
                active = None
            return self._record(active, self.port)

    def _terminate(self, active: dict[str, Any]) -> None:
        process = active["process"]
        try:
            if process.poll() is None:
                if isinstance(process, subprocess.Popen) and os.name != "nt":
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                elif isinstance(process, subprocess.Popen) and os.name == "nt":
                    process.send_signal(
                        getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM)
                    )
                else:
                    process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    if isinstance(process, subprocess.Popen) and os.name != "nt":
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    else:
                        process.kill()
                    process.wait(timeout=5)
        finally:
            log_handle = active.get("log_handle")
            if log_handle is not None:
                log_handle.close()

    def stop_preview(self, run_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            active = self._active
            if active is None:
                return self._record(None, self.port)
            if run_id is not None and active["run_id"] != run_id:
                return self._record(active, self.port)
            self._terminate(active)
            self._active = None
            return self._record(None, self.port)

    def start_preview(self, run_id: str, worktree_path: str | Path) -> dict[str, Any]:
        if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
            raise ValueError("Redesign run ID is invalid.")
        with self._lock:
            self.stop_preview()
            frontend = self._prepare_frontend(Path(worktree_path))
            executable = "npx.cmd" if os.name == "nt" else "npx"
            command = [
                executable,
                "next",
                "dev",
                "--webpack",
                "-H",
                "127.0.0.1",
                "-p",
                str(self.port),
            ]
            log_path = Path(worktree_path).resolve() / ".azark-preview.log"
            log_handle = log_path.open("ab")
            preview_env = self._safe_environment()
            existing_origins = [
                item.strip()
                for item in os.environ.get("AZARK_ALLOWED_ORIGINS", "").split(",")
                if item.strip()
            ]
            preview_origins = [
                f"http://localhost:{self.port}",
                f"http://127.0.0.1:{self.port}",
            ]
            preview_env["AZARK_ALLOWED_ORIGINS"] = ",".join(
                dict.fromkeys([*existing_origins, *preview_origins])
            )
            launch_options: dict[str, Any] = {
                "cwd": str(frontend),
                "env": preview_env,
                "stdout": log_handle,
                "stderr": subprocess.STDOUT,
                "text": True,
            }
            if os.name == "nt":
                launch_options["creationflags"] = getattr(
                    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
                )
            else:
                launch_options["start_new_session"] = True
            try:
                process = self._process_launcher(command, **launch_options)
            except Exception:
                log_handle.close()
                raise
            self._active = {
                "run_id": run_id,
                "process": process,
                "worktree_path": Path(worktree_path).resolve(),
                "log_handle": log_handle,
                "log_path": log_path,
            }
            return self._record(self._active, self.port)


__all__ = ["PreviewManager"]
