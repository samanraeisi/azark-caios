#!/usr/bin/env python3
"""``azark_ctl`` — cross-platform, read-only AZARK CLI foundation.

Usage (from repo root, or via scripts/azark.{ps1,cmd,sh})::

    python -m core.cli.azark_ctl paths [--json]
    python -m core.cli.azark_ctl status [--json] [--no-network]
    python -m core.cli.azark_ctl doctor [--json] [--no-network]

Startup is stdlib-only and fast (<150ms offline): the full diagnostics
engine (``core.cli.doctor``, owned by the doctor workstream) is imported
lazily only for the ``doctor`` subcommand. This CLI never spawns or kills
daemons; every subcommand is strictly read-only.

Exit codes: 0 = success, 1 = doctor reported FAIL, 2 = doctor unavailable.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
from typing import Any, Dict, List, Optional

from core.cli.platform_utils import (
    get_runtime_paths,
    is_lock_held,
    is_windows,
    probe_tcp_port,
    resolve_repo_root,
    resolve_venv_python,
)

# Loopback service ports probed by `status` when network checks are enabled:
# 8000 AZARK API, 11434 Ollama, 18000 Speaches (compose), 5432 PostgreSQL,
# 6333 Qdrant, 7687 Neo4j (bolt).
STATUS_PORTS = (8000, 11434, 18000, 5432, 6333, 7687)
STATUS_LOCK_NAME = "azark-core.lock"


def _paths_payload() -> Dict[str, Any]:
    repo_root = resolve_repo_root()
    paths = get_runtime_paths(repo_root)
    paths["venv_python"] = str(resolve_venv_python(repo_root))
    paths["python_executable"] = sys.executable
    paths["platform"] = {
        "os_name": os.name,
        "sys_platform": sys.platform,
        "is_windows": is_windows(),
    }
    return paths


def _status_payload(check_network: bool) -> Dict[str, Any]:
    repo_root = resolve_repo_root()
    paths = get_runtime_paths(repo_root)
    venv_python = resolve_venv_python(repo_root)
    lock_path = os.path.join(paths["data_dir"], STATUS_LOCK_NAME)
    ports: Dict[str, bool] = {}
    if check_network:
        ports = {str(port): probe_tcp_port("127.0.0.1", port) for port in STATUS_PORTS}
    return {
        "status": "ok",
        "network_checked": check_network,
        "os": {
            "name": os.name,
            "platform": sys.platform,
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "is_windows": is_windows(),
        },
        "python": {
            "version": platform.python_version(),
            "executable": sys.executable,
            "venv_python": str(venv_python),
            "in_venv": sys.prefix != getattr(sys, "base_prefix", sys.prefix),
        },
        "repo_root": paths["repo_root"],
        "backend_root": paths["backend_root"],
        "data_dir": paths["data_dir"],
        "logs_dir": paths["logs_dir"],
        "mcp_config": paths["mcp_config"],
        "env_file": paths["env_file"],
        "voice_client": paths["voice_client"],
        "lock_path": lock_path,
        "lock_held": is_lock_held(lock_path),
        "ports": ports,
    }


def _print_kv(payload: Dict[str, Any]) -> None:
    for key in sorted(payload):
        value = payload[key]
        if isinstance(value, dict):
            print(f"{key}:")
            for sub_key in sorted(value):
                print(f"  {sub_key}: {value[sub_key]}")
        else:
            print(f"{key}: {value}")


def _run_doctor(args: argparse.Namespace) -> int:
    """Delegate to core.cli.doctor (frozen contract; lazy import only here)."""
    try:
        from core.cli.doctor import format_doctor_report, run_doctor
    except ImportError as exc:
        missing = getattr(exc, "name", None) or ""
        if missing.startswith("core.cli.doctor") or "doctor" in str(exc):
            print(
                "error: core.cli.doctor is not available yet. "
                "Install/provide the doctor module (core/cli/doctor.py) and retry; "
                "meanwhile `azark_ctl paths` and `azark_ctl status` work standalone.",
                file=sys.stderr,
            )
            return 2
        raise
    repo_root = resolve_repo_root()
    report = run_doctor(repo_root=repo_root, check_network=not args.no_network)
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        rendered = format_doctor_report(report)
        print(rendered if isinstance(rendered, str) else str(rendered))
    try:
        return int(report.get("exit_code", 0))
    except Exception:
        return 0


def _add_json_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="azark_ctl",
        description="AZARK cross-platform CLI (read-only paths/status/doctor).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    paths_parser = sub.add_parser("paths", help="Print resolved cross-platform paths")
    _add_json_flag(paths_parser)

    status_parser = sub.add_parser("status", help="Read-only runtime status snapshot")
    _add_json_flag(status_parser)
    status_parser.add_argument(
        "--no-network", action="store_true", help="Skip loopback TCP port probes"
    )

    doctor_parser = sub.add_parser("doctor", help="Run the full AZARK diagnostics (core.cli.doctor)")
    _add_json_flag(doctor_parser)
    doctor_parser.add_argument(
        "--no-network", action="store_true", help="Skip network-dependent doctor checks"
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "paths":
        payload = _paths_payload()
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            _print_kv(payload)
        return 0
    if args.command == "status":
        payload = _status_payload(check_network=not args.no_network)
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            _print_kv(payload)
        return 0
    if args.command == "doctor":
        return _run_doctor(args)
    return 2  # pragma: no cover - argparse enforces a valid subcommand


if __name__ == "__main__":
    raise SystemExit(main())
