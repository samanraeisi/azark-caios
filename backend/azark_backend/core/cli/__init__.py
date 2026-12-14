"""AZARK cross-platform CLI package (stdlib-only, fast cold start)."""

from core.cli.platform_utils import (
    FileLock,
    LockBusyError,
    get_runtime_paths,
    is_lock_held,
    probe_tcp_port,
    resolve_data_dir,
    resolve_repo_root,
    resolve_venv_python,
)

__all__ = [
    "FileLock",
    "LockBusyError",
    "get_runtime_paths",
    "is_lock_held",
    "probe_tcp_port",
    "resolve_data_dir",
    "resolve_repo_root",
    "resolve_venv_python",
]
