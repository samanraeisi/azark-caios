"""
AZARK OS — Rapid-Fire MCP Registry CLI.
Usage examples:
  python -m core.mcp.cli list
  python -m core.mcp.cli add my_server_ro --cmd /path/to/bin --args arg1 arg2 --allow tool_a tool_b --reload
  python -m core.mcp.cli remove my_server_ro --reload
  python -m core.mcp.cli reload
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

DEFAULT_CONFIG = Path(__file__).resolve().parent / "mcp_servers.json"


def _load_config(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {"servers": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("servers"), list):
        raise ValueError(f"Invalid MCP registry format in {path}")
    return data


def _save_config(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _resolve_admin_key() -> str:
    for key in ("AZARK_ADMIN_KEY", "AZARK_API_KEY"):
        val = (os.getenv(key) or "").strip()
        if val:
            return val
    env_file = Path(__file__).resolve().parents[2] / ".env"
    if env_file.is_file():
        for key in ("AZARK_ADMIN_KEY", "AZARK_API_KEY"):
            for line in env_file.read_text(encoding="utf-8").splitlines():
                if line.startswith(f"{key}="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def trigger_reload(base_url: str) -> Dict[str, Any]:
    token = _resolve_admin_key()
    if not token:
        raise RuntimeError("Neither AZARK_ADMIN_KEY nor AZARK_API_KEY was found in environment or .env.")
    url = f"{base_url.rstrip('/')}/api/v1/mcp/servers/reload"
    req = urllib.request.Request(
        url,
        data=b"{}",
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=15.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="azark-mcp", description="Manage declarative AZARK MCP servers.")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="Path to mcp_servers.json")
    parser.add_argument("--base-url", default=os.getenv("AZARK_BACKEND_URL", "http://127.0.0.1:8000"))

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List servers in mcp_servers.json")
    sub.add_parser("reload", help="Trigger live hot-reload on running AZARK backend")

    p_add = sub.add_parser("add", help="Add or update a declarative MCP server entry")
    p_add.add_argument("server_id", help="Unique server_id (e.g. qdrant_ro, trading_ro)")
    p_add.add_argument("--transport", choices=("stdio", "streamable_http"), default="stdio")
    p_add.add_argument("--cmd", help="Executable path for stdio transport")
    p_add.add_argument("--args", nargs="*", default=[], help="Arguments for stdio command")
    p_add.add_argument("--endpoint", default="", help="URL for streamable_http transport")
    p_add.add_argument("--cwd", default="${AZARK_WORKSPACE_ROOT}", help="Working directory")
    p_add.add_argument("--allow", nargs="*", default=[], help="Allowlisted tool names (empty = all reported)")
    p_add.add_argument("--env", nargs="*", default=[], help="KEY=VAL pairs for extra_env")
    p_add.add_argument("--source-repo", default=None, help="Optional upstream repo slug")
    p_add.add_argument("--writable", action="store_true", help="Set read_only=False (default is read_only=True)")
    p_add.add_argument("--reload", action="store_true", help="Immediately hot-reload running AZARK backend")

    p_rm = sub.add_parser("remove", help="Remove a server from mcp_servers.json")
    p_rm.add_argument("server_id", help="server_id to remove")
    p_rm.add_argument("--reload", action="store_true", help="Immediately hot-reload running AZARK backend")

    args = parser.parse_args(argv)
    cfg_path = Path(args.config).expanduser()

    if args.command == "list":
        data = _load_config(cfg_path)
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0

    if args.command == "reload":
        res = trigger_reload(args.base_url)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.command == "add":
        if args.transport == "stdio" and not args.cmd:
            parser.error("--cmd is required for stdio transport")
        if args.transport == "streamable_http" and not args.endpoint:
            parser.error("--endpoint is required for streamable_http transport")

        extra_env: Dict[str, str] = {}
        for pair in args.env:
            if "=" not in pair:
                parser.error(f"Invalid --env entry '{pair}'; expected KEY=VALUE")
            k, v = pair.split("=", 1)
            extra_env[k.strip()] = v

        entry: Dict[str, Any] = {
            "server_id": args.server_id,
            "transport": args.transport,
            "command": [args.cmd, *args.args] if args.transport == "stdio" else [],
            "endpoint_or_cmd": args.endpoint if args.transport == "streamable_http" else args.cmd,
            "cwd": args.cwd,
            "allowed_tools": list(args.allow),
            "extra_env": extra_env,
            "read_only": not args.writable,
            "enabled": True,
            "protocol_mode": "auto",
            "source_repo": args.source_repo,
        }

        data = _load_config(cfg_path)
        servers = [s for s in data["servers"] if s.get("server_id") != args.server_id]
        servers.append(entry)
        data["servers"] = servers
        _save_config(cfg_path, data)
        print(f"[OK] Saved '{args.server_id}' to {cfg_path}")

        if args.reload:
            res = trigger_reload(args.base_url)
            print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.command == "remove":
        data = _load_config(cfg_path)
        before = len(data["servers"])
        data["servers"] = [s for s in data["servers"] if s.get("server_id") != args.server_id]
        _save_config(cfg_path, data)
        removed_n = before - len(data["servers"])
        print(f"[OK] Removed {removed_n} entry matching '{args.server_id}' from {cfg_path}")
        if args.reload:
            res = trigger_reload(args.base_url)
            print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except urllib.error.HTTPError as exc:
        print(f"[ERROR] HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')}", file=sys.stderr)
        raise SystemExit(2)
