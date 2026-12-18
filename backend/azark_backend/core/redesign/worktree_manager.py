"""Isolated Git worktree, preview-port, and public-only environment lifecycle."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import tempfile
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

_REF_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
_ENV_KEY_RE = re.compile(r"^(?:NEXT_PUBLIC_[A-Z0-9_]+|NODE_ENV|PORT)$")
_SAFE_ENV_VALUE_RE = re.compile(r"^[A-Za-z0-9._:/-]*$")
_MARKER_NAME = ".azark-redesign-worktree.json"


@dataclass
class WorktreeHandle:
    worktree_id: str
    repo_root: Path
    worktree_path: Path
    base_ref: str
    preview_port: int
    env_path: Path
    state: str = "ACTIVE"


class WorktreeManager:
    """Creates disposable detached worktrees without writing to the main tree."""

    def __init__(
        self,
        repo_root: str | Path,
        worktree_root: str | Path,
        *,
        git_executable: str = "git",
        run_command: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    ) -> None:
        self.repo_root = Path(repo_root).expanduser().resolve()
        self.worktree_root = Path(worktree_root).expanduser().resolve()
        if not self.repo_root.is_dir():
            raise ValueError("Repository root must be an existing directory.")
        if not (self.repo_root / ".git").exists():
            raise ValueError("Repository root must be a Git worktree.")
        if self.worktree_root == self.repo_root or self.worktree_root.is_relative_to(self.repo_root):
            raise ValueError("Redesign worktrees must be outside the main repository directory.")
        self.git_executable = git_executable
        self._run_command = run_command
        self._handles: dict[str, WorktreeHandle] = {}
        self._reserved_ports: set[int] = set()
        self._lock = threading.RLock()

    def _allocate_preview_port(self) -> int:
        with self._lock:
            reserved = set(self._reserved_ports)
        for port in range(49152, 65536):
            if port in reserved:
                continue
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                    listener.bind(("127.0.0.1", port))
            except OSError:
                continue
            with self._lock:
                if port not in self._reserved_ports:
                    self._reserved_ports.add(port)
                    return port
        raise RuntimeError("No available dedicated preview port could be reserved.")

    def create_worktree(self, *, base_ref: str = "HEAD") -> WorktreeHandle:
        if (
            not isinstance(base_ref, str)
            or not _REF_RE.fullmatch(base_ref)
            or base_ref.startswith("-")
            or ".." in base_ref
            or "@{" in base_ref
        ):
            raise ValueError("Base ref contains unsafe Git ref characters.")
        self.worktree_root.mkdir(parents=True, exist_ok=True)
        worktree_id = uuid4().hex
        path = (self.worktree_root / worktree_id).resolve()
        if not path.is_relative_to(self.worktree_root):
            raise PermissionError("Resolved worktree path escaped its configured root.")
        port = self._allocate_preview_port()
        command = [
            self.git_executable,
            "-C",
            str(self.repo_root),
            "worktree",
            "add",
            "--detach",
            str(path),
            base_ref,
        ]
        try:
            self._run_command(
                command,
                check=True,
                capture_output=True,
                text=True,
                shell=False,
            )
            if not path.is_dir():
                raise RuntimeError("Git reported success but the worktree directory is missing.")
            handle = WorktreeHandle(
                worktree_id=worktree_id,
                repo_root=self.repo_root,
                worktree_path=path,
                base_ref=base_ref,
                preview_port=port,
                env_path=path / ".env",
            )
            with self._lock:
                self._handles[worktree_id] = handle
            marker = {
                "worktree_id": worktree_id,
                "repo_root": str(self.repo_root),
                "base_ref": base_ref,
                "preview_port": port,
            }
            self._atomic_write(path / _MARKER_NAME, json.dumps(marker, sort_keys=True) + "\n")
            self.write_isolated_env(handle, {"PORT": str(port), "NODE_ENV": "development"})
            return handle
        except Exception:
            with self._lock:
                self._handles.pop(worktree_id, None)
                self._reserved_ports.discard(port)
            if path.is_dir():
                self._run_command(
                    [
                        self.git_executable,
                        "-C",
                        str(self.repo_root),
                        "worktree",
                        "remove",
                        "--force",
                        str(path),
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                    shell=False,
                )
            raise

    @staticmethod
    def _atomic_write(path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as output:
                output.write(content)
                output.flush()
                os.fsync(output.fileno())
            os.chmod(temporary_path, 0o600)
            os.replace(temporary_path, path)
        except Exception:
            temporary_path.unlink(missing_ok=True)
            raise

    def write_isolated_env(
        self,
        handle: WorktreeHandle,
        values: Mapping[str, str],
    ) -> Path:
        self._assert_active_handle(handle)
        lines: list[str] = []
        for key, value in sorted(values.items()):
            if not isinstance(key, str) or not _ENV_KEY_RE.fullmatch(key):
                raise PermissionError(f"Environment key is not permitted in a preview: {key!r}")
            if not isinstance(value, str) or not _SAFE_ENV_VALUE_RE.fullmatch(value):
                raise ValueError(f"Environment value for {key!r} contains unsupported characters.")
            lines.append(f"{key}={value}")
        self._atomic_write(handle.env_path, "\n".join(lines) + "\n")
        return handle.env_path

    def clear_isolated_env(self, handle: WorktreeHandle) -> None:
        self._assert_active_handle(handle)
        self._atomic_write(handle.env_path, "")

    def _assert_active_handle(self, handle: WorktreeHandle) -> None:
        with self._lock:
            registered = self._handles.get(handle.worktree_id)
        if registered is not handle or handle.state != "ACTIVE":
            raise PermissionError("Worktree handle is unknown or no longer active.")
        resolved = handle.worktree_path.resolve()
        if not resolved.is_relative_to(self.worktree_root):
            raise PermissionError("Worktree handle escaped its configured root.")

    def rollback_worktree(self, handle: WorktreeHandle) -> None:
        """Remove only a manager-owned worktree after validating its marker."""
        self._assert_active_handle(handle)
        marker_path = handle.worktree_path / _MARKER_NAME
        if not marker_path.is_file():
            raise PermissionError("Rollback marker is missing; refusing to remove this worktree.")
        try:
            marker = json.loads(marker_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise PermissionError("Rollback marker is invalid; refusing to remove this worktree.") from exc
        if marker.get("worktree_id") != handle.worktree_id or marker.get("repo_root") != str(self.repo_root):
            raise PermissionError("Rollback marker does not match the registered worktree.")
        self._run_command(
            [
                self.git_executable,
                "-C",
                str(self.repo_root),
                "worktree",
                "remove",
                "--force",
                str(handle.worktree_path),
            ],
            check=True,
            capture_output=True,
            text=True,
            shell=False,
        )
        if handle.worktree_path.exists():
            raise RuntimeError("Git worktree removal completed but the isolated path remains.")
        handle.state = "ROLLED_BACK"
        with self._lock:
            self._handles.pop(handle.worktree_id, None)
            self._reserved_ports.discard(handle.preview_port)


__all__ = ["WorktreeHandle", "WorktreeManager"]
