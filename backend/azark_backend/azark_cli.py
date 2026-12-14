#!/usr/bin/env python3
"""
AZARK OS — Canonical Unified CLI & Full-Stack Service Launcher (v3.2 Cross-Platform)
Supports:
  - `azark up` / `azark serve` [-d]         : Launch Backend (8000) + Frontend (3000) + Kiwix (8090)
  - `azark down` / `azark stop`             : Cleanly stop Backend, Frontend & Kiwix process trees
  - `azark restart` [-d]                    : Restart full stack cleanly
  - `azark status`                          : Fast <50ms check of ports, Docker DBs, VRAM & local models
  - `azark logs` [target] [-f] [-n 40]      : View or follow backend/frontend/kiwix logs
  - `azark health`                          : Live /api/v1/overview telemetry (CPU/RAM/AirLLM queue)
  - `azark approvals` / `approve` / `reject`: Inspect & decide PolicyGate HITL requests from CLI
  - `azark tasks` / `boost <task_id>`       : List Operator tasks & escalate to 27B Boost
  - `azark net` [status|<profile>|reset]    : Inspect or override Sentinel network profile
  - `azark ci` [--quick] [--no-push]        : Run Sentinel CI verification gate
  - `azark` / `azark cli`                   : Interactive Hermes & Operator REPL (FA->EN auto)
  - `azark "<instruction>"`                 : One-shot instruction execution via NexusGateway
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Resolve symlinks so ~/.local/bin/azark points cleanly to backend/azark_backend/azark_cli.py
SCRIPT_PATH = Path(__file__).resolve()
BACKEND_DIR = SCRIPT_PATH.parent
ROOT_DIR = BACKEND_DIR.parents[1]
FRONTEND_DIR = ROOT_DIR / "frontend" / "azark_frontend"
VENV_PYTHON = (
    BACKEND_DIR / ".venv" / "Scripts" / "python.exe"
    if os.name == "nt"
    else BACKEND_DIR / ".venv" / "bin" / "python"
)
ENV_FILE = BACKEND_DIR / ".env"

# Auto-switch into backend .venv interpreter if invoked from global PATH
if VENV_PYTHON.exists() and Path(sys.executable).resolve() != VENV_PYTHON.resolve():
    if os.name == "nt":
        import subprocess as _sp

        sys.exit(_sp.call([str(VENV_PYTHON), str(SCRIPT_PATH), *sys.argv[1:]]))
    os.execv(str(VENV_PYTHON), [str(VENV_PYTHON), str(SCRIPT_PATH), *sys.argv[1:]])

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _load_dotenv_if_present() -> None:
    if not ENV_FILE.exists():
        return
    for raw_line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, val)


_load_dotenv_if_present()

import asyncio
from collections import deque
import json
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Set, Tuple

LOG_DIR = Path(tempfile.gettempdir())
PID_STATE_FILE = LOG_DIR / "azark_stack_pids.json"
LOG_FILES: Dict[str, Path] = {
    "backend": LOG_DIR / "azark_backend.log",
    "frontend": LOG_DIR / "azark_frontend.log",
    "kiwix": LOG_DIR / "azark_kiwix.log",
}

# Terminal Styling & ANSI Palette
C_RESET = "\033[0m"
C_BOLD = "\033[1m"
C_DIM = "\033[2m"
C_CYAN = "\033[1;36m"
C_GREEN = "\033[1;32m"
C_YELLOW = "\033[1;33m"
C_RED = "\033[1;31m"
C_MAGENTA = "\033[1;35m"
C_BLUE = "\033[1;34m"
C_GRAY = "\033[90m"

BANNER = rf"""{C_CYAN}
   ___  _____  ___  ___  _  __  ____  ____
  / _ \/_  /  / _ |/ _ \/ |/ / / __ \/ __/
 / __ | / /_ / __ / , _/    / / /_/ /\ \\  
/_/ |_|/___//_/ |_/_/|_/_/|_/  \____/___/  {C_MAGENTA}v3.2 Unified Studio{C_RESET}
{C_GRAY}Hermes Control Plane • AirLLM / Model Gateway • PolicyGate • FA→EN Auto{C_RESET}
"""


def _clear_screen() -> None:
    os.system("cls" if os.name == "nt" else "clear")


def _is_port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def _backend_auth_headers() -> Dict[str, str]:
    api_key = (
        os.getenv("AZARK_ADMIN_KEY")
        or os.getenv("AZARK_API_KEY")
        or os.getenv("AZARK_VIEWER_KEY")
        or ""
    )
    headers = {"Accept": "application/json"}
    if api_key:
        headers["X-AZARK-API-KEY"] = api_key
    return headers


def _probe_http(
    url: str,
    timeout: float = 2.0,
    headers: Optional[Dict[str, str]] = None,
    ok_codes: Tuple[int, ...] = (200, 204, 301, 302, 307, 308),
) -> Tuple[bool, int, str]:
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = getattr(resp, "status", 200)
            return (code in ok_codes, code, "ok" if code in ok_codes else f"HTTP {code}")
    except urllib.error.HTTPError as exc:
        return (exc.code in ok_codes, exc.code, f"HTTP {exc.code}")
    except Exception as exc:
        return (False, 0, str(exc))


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            out = subprocess.check_output(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2,
            )
            return str(pid) in out
        except Exception:
            return False
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.exists():
        try:
            raw = stat_path.read_text(encoding="utf-8", errors="ignore")
            rparen = raw.rfind(")")
            if rparen != -1:
                state = raw[rparen + 2 : rparen + 3]
                if state == "Z":
                    return False
        except Exception:
            pass
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _get_ancestor_pids() -> Set[int]:
    ancestors: Set[int] = {os.getpid(), os.getppid()}
    if os.name == "nt":
        return ancestors
    cur = os.getppid()
    for _ in range(16):
        if cur <= 1:
            break
        stat_path = Path(f"/proc/{cur}/stat")
        if not stat_path.exists():
            break
        try:
            raw = stat_path.read_text(encoding="utf-8", errors="ignore")
            rparen = raw.rfind(")")
            fields = raw[rparen + 2 :].split()
            ppid = int(fields[1])
            if ppid in ancestors:
                break
            ancestors.add(ppid)
            cur = ppid
        except Exception:
            break
    return ancestors


def _get_port_pids(port: int) -> List[int]:
    if os.name == "nt":
        return []
    pids: Set[int] = set()
    if shutil.which("ss"):
        try:
            out = subprocess.check_output(
                ["ss", "-H", "-tlnp", f"sport = :{port}"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2,
            )
            for m in re.findall(r"pid=(\d+)", out):
                pids.add(int(m))
        except Exception:
            pass
    elif shutil.which("fuser"):
        try:
            out = subprocess.check_output(
                ["fuser", f"{port}/tcp"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2,
            )
            for m in re.findall(r"\b(\d+)\b", out):
                pids.add(int(m))
        except Exception:
            pass
    safe = _get_ancestor_pids()
    return sorted(pid for pid in pids if pid > 1 and pid not in safe)


def _get_descendant_pids(root_pids: List[int]) -> Set[int]:
    if os.name == "nt" or not root_pids:
        return set()
    children_map: Dict[int, List[int]] = {}
    try:
        out = subprocess.check_output(
            ["ps", "-eo", "pid=,ppid="],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
        )
        for line in out.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                c_pid, p_pid = int(parts[0]), int(parts[1])
                children_map.setdefault(p_pid, []).append(c_pid)
    except Exception:
        return set()

    found: Set[int] = set()
    queue = deque(root_pids)
    while queue:
        cur = queue.popleft()
        for child in children_map.get(cur, []):
            if child not in found:
                found.add(child)
                queue.append(child)
    return found - _get_ancestor_pids()


def _find_azark_worker_pids() -> List[Tuple[str, int]]:
    if os.name == "nt":
        return []
    safe = _get_ancestor_pids()
    results: List[Tuple[str, int]] = []
    try:
        out = subprocess.check_output(
            ["ps", "-eo", "pid=,args="],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
        )
    except Exception:
        return []

    frontend_str = str(FRONTEND_DIR)
    backend_str = str(BACKEND_DIR)
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        cmd = parts[1]
        if pid <= 1 or pid in safe or "azark_cli.py" in cmd:
            continue
        if "uvicorn api.server:app" in cmd:
            results.append(("backend", pid))
        elif "next-server" in cmd or (frontend_str in cmd and ("next" in cmd or "npm run dev" in cmd)):
            results.append(("frontend", pid))
        elif "kiwix-serve" in cmd and ("8090" in cmd or "kiwix_zim" in cmd):
            results.append(("kiwix", pid))
        elif backend_str in cmd and ("mcp" in cmd.lower() and ("python" in cmd or "node" in cmd)):
            results.append(("mcp-worker", pid))
    return results


def _kill_targets_gracefully(target_pids: Set[int], grace_timeout: float = 4.0) -> Tuple[List[int], List[int]]:
    safe = _get_ancestor_pids()
    roots = {p for p in target_pids if p > 1 and p not in safe and _pid_alive(p)}
    if not roots:
        return ([], [])

    if os.name == "nt":
        for pid in sorted(roots):
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        time.sleep(0.5)
        survivors = sorted(p for p in roots if _pid_alive(p))
        killed = sorted(p for p in roots if p not in survivors)
        return (killed, survivors)

    all_pids = (roots | _get_descendant_pids(list(roots))) - safe
    my_pgid = os.getpgrp()
    pgids: Set[int] = set()
    for p in list(all_pids):
        try:
            pg = os.getpgid(p)
            if pg > 1 and pg != my_pgid:
                pgids.add(pg)
        except OSError:
            pass

    for pg in pgids:
        try:
            os.killpg(pg, signal.SIGTERM)
        except OSError:
            pass
    for p in all_pids:
        try:
            os.kill(p, signal.SIGTERM)
        except OSError:
            pass

    deadline = time.time() + grace_timeout
    while time.time() < deadline:
        alive = {p for p in all_pids if _pid_alive(p)}
        if not alive:
            break
        time.sleep(0.15)

    alive = {p for p in all_pids if _pid_alive(p)}
    if alive:
        extra = _get_descendant_pids(list(alive)) - safe
        alive |= {p for p in extra if _pid_alive(p)}
        for p in list(alive):
            try:
                pg = os.getpgid(p)
                if pg > 1 and pg != my_pgid:
                    os.killpg(pg, signal.SIGKILL)
            except OSError:
                pass
        for p in alive:
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass

        kill_deadline = time.time() + 1.5
        while time.time() < kill_deadline:
            if not any(_pid_alive(p) for p in alive):
                break
            time.sleep(0.1)

    survivors = sorted(p for p in all_pids if _pid_alive(p))
    killed = sorted(p for p in all_pids if p not in survivors)
    return (killed, survivors)


def _kill_pid_tree(pid: int) -> None:
    if pid > 0:
        _kill_targets_gracefully({pid})


def _save_stack_pids(pids: Dict[str, Optional[int]]) -> None:
    clean = {k: v for k, v in pids.items() if isinstance(v, int) and v > 0}
    try:
        PID_STATE_FILE.write_text(json.dumps(clean), encoding="utf-8")
    except Exception:
        pass


def _load_stack_pids() -> Dict[str, int]:
    if not PID_STATE_FILE.exists():
        return {}
    try:
        data = json.loads(PID_STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): int(v) for k, v in data.items() if isinstance(v, int)}
    except Exception:
        pass
    return {}


def _stop_stack_detailed(include_docker: bool = False) -> Dict[str, Any]:
    stopped_labels: List[str] = []
    target_pids: Set[int] = set()

    tracked = _load_stack_pids()
    for name, pid in tracked.items():
        if _pid_alive(pid):
            target_pids.add(pid)
            stopped_labels.append(f"{name} (PID {pid})")

    for label, port in (("backend", 8000), ("frontend", 3000), ("kiwix", 8090)):
        for pid in _get_port_pids(port):
            if pid not in target_pids:
                target_pids.add(pid)
                stopped_labels.append(f"{label}:{port} (PID {pid})")

    for label, pid in _find_azark_worker_pids():
        if pid not in target_pids:
            target_pids.add(pid)
            stopped_labels.append(f"{label} (PID {pid})")

    killed, survivors = _kill_targets_gracefully(target_pids)

    # Final port verification sweep in case a supervisor respawned a child
    lingering_ports: List[int] = []
    for port in (8000, 3000, 8090):
        rem = _get_port_pids(port)
        if rem:
            _, port_surv = _kill_targets_gracefully(set(rem), grace_timeout=1.5)
            survivors = sorted(set(survivors) | set(port_surv))
        if _is_port_open("127.0.0.1", port, timeout=0.2):
            lingering_ports.append(port)

    docker_stopped = False
    if include_docker and shutil.which("docker"):
        compose_file = BACKEND_DIR / "docker-compose.yml"
        if compose_file.exists():
            res = subprocess.run(
                ["docker", "compose", "-f", str(compose_file), "stop", "postgres", "qdrant", "neo4j", "speaches"],
                cwd=str(BACKEND_DIR),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            docker_stopped = res.returncode == 0
            if docker_stopped:
                stopped_labels.append("docker-infra")

    if not survivors and not lingering_ports:
        try:
            PID_STATE_FILE.unlink(missing_ok=True)
        except Exception:
            pass

    return {
        "stopped": stopped_labels,
        "killed_pids": killed,
        "survivors": survivors,
        "open_ports": lingering_ports,
        "docker_stopped": docker_stopped,
    }


def _stop_stack_processes() -> List[str]:
    return _stop_stack_detailed(include_docker=False)["stopped"]


def _query_gpu_vram() -> str:
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,memory.used,memory.total", "--format=csv,noheader,nounits"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
        ).strip()
        if out:
            parts = [p.strip() for p in out.split(",")]
            if len(parts) == 3:
                return f"{parts[0]} ({parts[1]} / {parts[2]} MiB)"
    except Exception:
        pass
    return "Unavailable"


def _query_docker_dbs() -> str:
    if not shutil.which("docker"):
        return "Docker CLI not installed"
    try:
        out = subprocess.check_output(
            ["docker", "ps", "--format", "{{.Names}}"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
        )
        names = [n.strip() for n in out.splitlines() if any(k in n.lower() for k in ("azark", "qdrant", "neo4j", "postgres"))]
        return ", ".join(names) if names else "None running"
    except Exception:
        return "Docker daemon offline"


def _api_request(
    method: str,
    path: str,
    payload: Optional[Dict[str, Any]] = None,
    timeout: float = 5.0,
) -> Dict[str, Any]:
    """Lightweight stdlib HTTP helper against local AZARK API using keys from .env."""
    base_url = os.getenv("AZARK_API_URL", "http://127.0.0.1:8000").rstrip("/")
    url = f"{base_url}{path}"
    api_key = (
        os.getenv("AZARK_ADMIN_KEY")
        or os.getenv("AZARK_API_KEY")
        or os.getenv("AZARK_VIEWER_KEY")
        or ""
    )
    headers = {"Accept": "application/json"}
    if api_key:
        headers["X-AZARK-API-KEY"] = api_key

    body_bytes: Optional[bytes] = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body_bytes = json.dumps(payload).encode("utf-8")

    req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw else {"status": "ok"}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Backend unreachable at {base_url} ({exc.reason}). Run `azark up -d` first.") from exc


def print_fast_status() -> None:
    """Fast runtime check of HTTP readiness, ports, tracked PIDs, Docker DBs & VRAM."""
    back_port = _is_port_open("127.0.0.1", 8000)
    front_port = _is_port_open("127.0.0.1", 3000)
    back_ok, back_code, _ = _probe_http("http://127.0.0.1:8000/api/v1/overview", timeout=1.5, headers=_backend_auth_headers()) if back_port else (False, 0, "closed")
    front_ok, front_code, _ = _probe_http("http://127.0.0.1:3000/", timeout=2.0) if front_port else (False, 0, "closed")
    voice_up = _is_port_open("127.0.0.1", 18000)
    ollama_up = _is_port_open("127.0.0.1", 11434)
    kiwix_up = _is_port_open("127.0.0.1", 8090)
    pids = _load_stack_pids()
    models_dir = ROOT_DIR / "models"
    cached_models = (
        sorted(d.name for d in models_dir.iterdir() if d.is_dir() and not d.name.endswith("-cache"))
        if models_dir.exists()
        else []
    )

    def _fmt_http(port_up: bool, ok: bool, code: int, name: str, port: int) -> str:
        if ok:
            pid_info = f" [PID {pids[name]}]" if name in pids and _pid_alive(pids[name]) else ""
            if not pid_info:
                live = _get_port_pids(port)
                if live:
                    pid_info = f" [untracked PID {live[0]}]"
            return f"{C_GREEN}ONLINE (HTTP {code}){pid_info}{C_RESET}"
        if port_up:
            return f"{C_YELLOW}DEGRADED (port open, HTTP {code or 'timeout'}){C_RESET}"
        return f"{C_RED}OFFLINE{C_RESET}"

    kiwix_pid_str = f" [PID {pids['kiwix']}]" if "kiwix" in pids and _pid_alive(pids["kiwix"]) and kiwix_up else ""

    print(f"\n{C_BOLD}=== AZARK OS DAILY RUNTIME STATUS ==={C_RESET}")
    print(f"• {C_BOLD}Backend API (127.0.0.1:8000):{C_RESET} {_fmt_http(back_port, back_ok, back_code, 'backend', 8000)}")
    print(f"• {C_BOLD}Frontend UI (localhost:3000):{C_RESET} {_fmt_http(front_port, front_ok, front_code, 'frontend', 3000)}")
    print(f"• {C_BOLD}Voice Engine (127.0.0.1:18000):{C_RESET} {C_GREEN + 'ONLINE' if voice_up else C_YELLOW + 'OFFLINE'}{C_RESET}")
    print(f"• {C_BOLD}Ollama LLM  (127.0.0.1:11434):{C_RESET} {C_GREEN + 'ONLINE' if ollama_up else C_YELLOW + 'OFFLINE'}{C_RESET}")
    print(f"• {C_BOLD}Kiwix Vault (127.0.0.1:8090):{C_RESET} {C_GREEN + 'ONLINE' + kiwix_pid_str if kiwix_up else C_YELLOW + 'OFFLINE'}{C_RESET}")
    print(f"• {C_BOLD}GPU / VRAM Telemetry:{C_RESET}         {_query_gpu_vram()}")
    print(f"• {C_BOLD}Docker Databases:{C_RESET}             {_query_docker_dbs()} (USE_DOCKER_DBS={os.getenv('USE_DOCKER_DBS', 'false')})")
    print(f"• {C_BOLD}Offline Models Ready:{C_RESET}         {', '.join(cached_models) if cached_models else 'None'}")
    print(f"• {C_BOLD}Log Directory:{C_RESET}                {LOG_DIR}")
    print(f"{C_BOLD}====================================={C_RESET}\n")


def _tail_lines(path: Path, count: int) -> List[str]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", errors="replace") as f:
        return list(deque(f, maxlen=max(1, count)))


def handle_logs_command(args: List[str]) -> int:
    target = "backend"
    follow = False
    lines = 40

    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok in ("-f", "--follow"):
            follow = True
        elif tok in ("-n", "--lines") and idx + 1 < len(args):
            lines = max(1, int(args[idx + 1]))
            idx += 1
        elif tok.startswith("-n") and tok[2:].isdigit():
            lines = max(1, int(tok[2:]))
        elif tok.lower() in ("backend", "frontend", "kiwix", "all"):
            target = tok.lower()
        idx += 1

    selected = list(LOG_FILES.keys()) if target == "all" else [target]
    for name in selected:
        p = LOG_FILES[name]
        print(f"{C_CYAN}=== {name.upper()} LOG ({p}) ==={C_RESET}")
        if not p.exists():
            print(f"{C_GRAY}(No log file found yet. Start services with `azark up -d`){C_RESET}\n")
            continue
        tail = _tail_lines(p, lines)
        if tail:
            sys.stdout.write("".join(tail))
            if not tail[-1].endswith("\n"):
                sys.stdout.write("\n")
        else:
            print(f"{C_GRAY}(Log file is empty){C_RESET}")
        print()

    if not follow:
        return 0

    print(f"{C_DIM}[Streaming {target} logs... Press Ctrl+C to stop]{C_RESET}")
    positions: Dict[str, int] = {}
    for name in selected:
        p = LOG_FILES[name]
        positions[name] = p.stat().st_size if p.exists() else 0

    try:
        while True:
            had_output = False
            for name in selected:
                p = LOG_FILES[name]
                if not p.exists():
                    continue
                size = p.stat().st_size
                pos = positions.get(name, 0)
                if size < pos:
                    pos = 0
                if size > pos:
                    with p.open("r", encoding="utf-8", errors="replace") as f:
                        f.seek(pos)
                        chunk = f.read()
                        positions[name] = f.tell()
                    if chunk:
                        prefix = f"{C_MAGENTA}[{name}]{C_RESET} " if len(selected) > 1 else ""
                        for line in chunk.splitlines():
                            print(f"{prefix}{line}")
                        had_output = True
            if not had_output:
                time.sleep(0.25)
    except KeyboardInterrupt:
        print(f"\n{C_DIM}[Log stream stopped]{C_RESET}")
        return 0


def cmd_health() -> int:
    unhealthy = False
    data: Optional[Dict[str, Any]] = None
    back_err = ""
    try:
        data = _api_request("GET", "/api/v1/overview", timeout=4.0)
    except RuntimeError as exc:
        unhealthy = True
        back_err = str(exc)

    front_ok, front_code, front_err = _probe_http("http://127.0.0.1:3000/", timeout=3.0)
    if not front_ok:
        unhealthy = True

    ollama_ok, ollama_code, _ = _probe_http("http://127.0.0.1:11434/api/tags", timeout=1.5)
    infra_ports = (
        ("postgres", 15432),
        ("qdrant", 16333),
        ("neo4j", 17687),
        ("speaches", 18000),
    )
    infra_summary = [
        f"{name}={'UP' if _is_port_open('127.0.0.1', port) else 'DOWN'}"
        for name, port in infra_ports
    ]

    print(f"\n{C_BOLD}=== AZARK OS LIVE SYSTEM HEALTH ==={C_RESET}")
    if data is not None:
        hw = data.get("hardware", {})
        ai = data.get("ai_core", {})
        q = ai.get("queue", {})
        tasks = data.get("tasks", {})
        approvals = data.get("approvals", {})
        sec = data.get("security", {})
        print(f"• {C_BOLD}Backend API:{C_RESET}      {C_GREEN}HEALTHY{C_RESET} | {data.get('runtime')} ({data.get('status')})")
        print(f"• {C_BOLD}AI Core State:{C_RESET}    {C_CYAN}{ai.get('state')}{C_RESET} | Warm Worker: {q.get('warm_worker_active')} | Queue: {q.get('active_jobs')}/{q.get('max_queue_size')} (waiting={q.get('waiting_jobs')})")
        if hw.get("data_state") == "real":
            print(
                f"• {C_BOLD}Host Hardware:{C_RESET}    CPU {hw.get('cpu_percent')}% ({hw.get('cpu_cores')} cores) | "
                f"RAM {hw.get('ram_used_mb')}/{hw.get('ram_total_mb')} MB ({hw.get('ram_percent')}%) | "
                f"Disk {hw.get('disk_percent')}% | Uptime {hw.get('uptime_seconds')}s"
            )
        print(f"• {C_BOLD}Tasks & Errors:{C_RESET}   Active: {tasks.get('active_count', 0)} | Recent Errors: {tasks.get('recent_errors_count', 0)}")
        print(f"• {C_BOLD}PolicyGate Queue:{C_RESET} {C_YELLOW if approvals.get('pending_count', 0) else C_GREEN}{approvals.get('pending_count', 0)} pending approval(s){C_RESET}")
        print(f"• {C_BOLD}Sentinel Egress:{C_RESET}  {sec.get('effective_profile')} (default={sec.get('default_profile')}, override={sec.get('owner_override')})")
    else:
        print(f"• {C_BOLD}Backend API:{C_RESET}      {C_RED}UNHEALTHY{C_RESET} ({back_err})")

    front_status = (
        f"{C_GREEN}HEALTHY (HTTP {front_code}){C_RESET}"
        if front_ok
        else f"{C_RED}UNHEALTHY ({front_err or f'HTTP {front_code}'}){C_RESET}"
    )
    ollama_status = (
        f"{C_GREEN}ONLINE (HTTP {ollama_code}){C_RESET}"
        if ollama_ok
        else f"{C_YELLOW}OFFLINE{C_RESET}"
    )
    print(f"• {C_BOLD}Frontend UI:{C_RESET}      {front_status}")
    print(f"• {C_BOLD}Ollama LLM:{C_RESET}       {ollama_status}")
    print(f"• {C_BOLD}Docker Infra:{C_RESET}     {', '.join(infra_summary)}")
    print(f"• {C_BOLD}GPU / VRAM:{C_RESET}       {_query_gpu_vram()}")
    print(f"• {C_BOLD}Overall Verdict:{C_RESET}  {C_RED + 'DEGRADED' if unhealthy else C_GREEN + 'ALL CORE SERVICES HEALTHY'}{C_RESET}")
    print(f"{C_BOLD}==================================={C_RESET}\n")
    return 1 if unhealthy else 0


def cmd_approvals(args: List[str]) -> int:
    try:
        if not args or args[0].lower() in ("list", "pending"):
            res = _api_request("GET", "/api/v1/security/permissions/pending")
            reqs = res.get("pending_requests", [])
            if not reqs:
                print(f"{C_GREEN}[✓] No pending PolicyGate approvals.{C_RESET}")
                return 0
            print(f"\n{C_BOLD}=== PENDING POLICYGATE APPROVALS ({len(reqs)}) ==={C_RESET}")
            for item in reqs:
                print(
                    f"• {C_YELLOW}{item['request_id']}{C_RESET} | Tool: {C_BOLD}{item['tool_name']}{C_RESET} "
                    f"[{item.get('risk_level', 'HIGH')}] | Task: {item.get('task_id')}"
                )
                print(f"  Args: {json.dumps(item.get('tool_arguments', {}), ensure_ascii=False)}")
                print(f"  Expires: {item.get('expires_at')}")
            print(f"\nUse `azark approve <request_id>` or `azark reject <request_id> [reason]`.\n")
            return 0

        action = args[0].lower()
        if action in ("approve", "reject", "deny") and len(args) >= 2:
            req_id = args[1]
            reason = " ".join(args[2:]).strip() or f"Decided via azark CLI ({action})"
            out = _api_request(
                "POST",
                "/api/v1/security/permissions/decision",
                {"request_id": req_id, "decision": action, "reason": reason},
            )
            print(f"{C_GREEN}[✓] {out.get('status')}:{C_RESET} {out.get('message')} (request={req_id})")
            return 0

        print("Usage: azark approvals | azark approve <request_id> [reason] | azark reject <request_id> [reason]")
        return 1
    except RuntimeError as exc:
        print(f"{C_RED}[✖] {exc}{C_RESET}")
        return 1


def cmd_tasks(args: List[str]) -> int:
    try:
        if args and args[0].lower() == "boost" and len(args) >= 2:
            task_id = args[1]
            print(f"{C_MAGENTA}[AZARK]{C_RESET} Escalating task '{task_id}' to Operator Boost (27B)...")
            out = _api_request("POST", f"/api/v1/operator/tasks/{task_id}/boost", {}, timeout=1200.0)
            task = out.get("task", {})
            print(f"{C_GREEN}[✓] Boost finished:{C_RESET} state={task.get('state')}")
            if task.get("final_response"):
                print(f"\n{task['final_response']}\n")
            return 0

        res = _api_request("GET", "/api/v1/operator/tasks?limit=15")
        tasks = res.get("tasks", [])
        if not tasks:
            print(f"{C_GRAY}No Operator tasks recorded yet.{C_RESET}")
            return 0
        print(f"\n{C_BOLD}=== RECENT OPERATOR TASKS ({len(tasks)}) ==={C_RESET}")
        for t in tasks:
            tid = t.get("task_id", "")
            st = t.get("state", "")
            instr = str(t.get("instruction", "")).replace("\n", " ")[:70]
            color = C_GREEN if st == "COMPLETED" else (C_YELLOW if "PAUSED" in st else C_CYAN)
            print(f"• {C_BOLD}{tid}{C_RESET} | {color}{st:<20}{C_RESET} | {instr}")
        print(f"\nTip: Escalate a task to 27B with `azark boost <task_id>`.\n")
        return 0
    except RuntimeError as exc:
        print(f"{C_RED}[✖] {exc}{C_RESET}")
        return 1


def cmd_network(args: List[str]) -> int:
    try:
        if not args or args[0].lower() == "status":
            res = _api_request("GET", "/api/nexus/security/network/status")
            print(
                f"{C_BOLD}Sentinel Egress:{C_RESET} default={res.get('current_default_profile')} | "
                f"override={res.get('owner_override')} | available={res.get('available_profiles')}"
            )
            return 0

        mode = args[0].lower()
        payload = {"clear_override": True} if mode in ("reset", "clear", "default") else {"override_profile": mode}
        res = _api_request("POST", "/api/nexus/security/network/override", payload)
        print(f"{C_GREEN}[✓] Sentinel override updated:{C_RESET} active_override={res.get('active_owner_override')}")
        return 0
    except RuntimeError as exc:
        print(f"{C_RED}[✖] {exc}{C_RESET}")
        return 1


def _parse_minutes_flag(raw: str) -> int:
    """Parses duration specs like '45m', '1.5h', or plain minutes into an integer minute budget."""
    text = raw.strip().lower()
    if text.endswith("h"):
        return max(1, int(round(float(text[:-1]) * 60)))
    if text.endswith("m"):
        return max(1, int(round(float(text[:-1]))))
    return max(1, int(round(float(text))))


def cmd_hardware(args: List[str]) -> int:
    """Native 5-subsystem hardware telemetry, capability matrix, control, and Rust benchmark."""
    usage = (
        f"{C_BOLD}Usage:{C_RESET}\n"
        f"  azark hw [status]                                   # Live 5-subsystem Rust snapshot\n"
        f"  azark hw capabilities                               # Show 3-profile PolicyGate matrix\n"
        f"  azark hw apply <action> [value] [--profile admin]   # Execute bounded hardware control\n"
        f"  azark hw bench [iters]                              # Run native Rust NVML+sysfs benchmark"
    )
    if args and args[0].lower() in ("-h", "--help", "help"):
        print(usage)
        return 0

    sub = args[0].lower() if args else "status"
    rest = args[1:] if args else []

    from core.hardware.hwctl_bridge import get_hwctl_client
    from core.security.execution_context import TrustedExecutionRegistry
    from core.security.policy_gate import ExecutionProfile, PendingApprovalStore, PolicyGate
    from core.tools.hardware_tools import HardwareControlTool

    client = get_hwctl_client()

    if sub in ("status", "snapshot"):
        snap = client.snapshot()
        if not snap:
            print(f"{C_RED}[✖] azark-hwctl Rust binary unavailable.{C_RESET}")
            return 1
        nv = snap.get("nvidia") or {}
        amd = snap.get("amd_igpu") or {}
        cpu = snap.get("cpu") or {}
        ram = snap.get("ram") or {}
        zram = snap.get("zram") or {}
        print(f"\n{C_BOLD}=== AZARK NATIVE HARDWARE ({snap.get('engine')} · {snap.get('collect_us')}us) ==={C_RESET}")
        print(
            f"• {C_GREEN}NVIDIA{C_RESET}   : {nv.get('name')} | {nv.get('pstate')} | "
            f"{nv.get('temp_c')}C | {nv.get('power_w')}W | "
            f"VRAM {nv.get('vram_used_mib')}/{nv.get('vram_total_mib')} MiB ({nv.get('vram_pct')}%) | "
            f"MemClk {nv.get('mem_clock_mhz')} MHz | SWCap={nv.get('sw_power_cap')}"
        )
        print(
            f"• {C_CYAN}AMD iGPU{C_RESET} : {amd.get('driver')} | DPM={amd.get('dpm_level')} | "
            f"{amd.get('temp_c')}C | {amd.get('power_w')}W | Busy={amd.get('busy_pct')}% | "
            f"VRAM {amd.get('vram_used_mib')}/{amd.get('vram_total_mib')} MiB | "
            f"GTT {amd.get('gtt_used_mib')}/{amd.get('gtt_total_mib')} MiB"
        )
        print(
            f"• {C_YELLOW}CPU{C_RESET}      : {cpu.get('cores')} cores | gov={cpu.get('governor')} | "
            f"epp={cpu.get('epp')} | avg={cpu.get('avg_freq_mhz')} MHz | load={cpu.get('load_1m')}"
        )
        print(
            f"• {C_MAGENTA}RAM{C_RESET}      : {ram.get('used_mib')}/{ram.get('total_mib')} MiB ({ram.get('used_pct')}%) | "
            f"avail={ram.get('available_mib')} MiB | cached={ram.get('cached_mib')} MiB"
        )
        print(
            f"• {C_CYAN}ZRAM{C_RESET}     : {zram.get('device')} ({zram.get('algorithm')}) | "
            f"disk={zram.get('disksize_mib')} MiB | orig={zram.get('orig_data_mib')} MiB -> "
            f"mem={zram.get('mem_used_mib')} MiB (ratio {zram.get('compression_ratio')}x)\n"
        )
        return 0

    if sub in ("capabilities", "caps", "matrix"):
        gate = PolicyGate(registry=TrustedExecutionRegistry(), store=PendingApprovalStore())
        matrix = gate.get_capability_matrix()
        print(f"\n{C_BOLD}=== AZARK POLICYGATE CAPABILITY MATRIX ==={C_RESET}")
        for prof, spec in matrix.items():
            print(f"• {C_CYAN}{prof}{C_RESET} ({spec['mode']})")
            print(f"    Thermal guard : {spec['thermal_guard_c']}C | Branch lock: {spec['branch_isolation_required']}")
            print(f"    HW actions    : {', '.join(spec['hardware_actions'])}")
            print(f"    Tools         : {len(spec['allowed_tools'])} ({', '.join(spec['allowed_tools'][:6])}...)")
        print()
        return 0

    if sub == "bench":
        if not client.available or client.binary_path is None:
            print(f"{C_RED}[✖] azark-hwctl binary unavailable.{C_RESET}")
            return 1
        iters = rest[0] if rest and rest[0].isdigit() else "50"
        out = subprocess.check_output([str(client.binary_path), "bench", iters], text=True).strip()
        print(f"{C_GREEN}[✓] Rust Hardware Benchmark:{C_RESET} {out}")
        return 0

    if sub == "apply":
        if not rest:
            print(f"{C_RED}[✖] Missing hardware action.{C_RESET}\n{usage}")
            return 1
        profile_name = ExecutionProfile.INTERACTIVE_ADMIN.value
        positional: List[str] = []
        idx = 0
        while idx < len(rest):
            if rest[idx] in ("--profile", "-p") and idx + 1 < len(rest):
                raw_p = rest[idx + 1].strip().lower()
                profile_name = {
                    "autonomous": ExecutionProfile.AUTONOMOUS_SANDBOX.value,
                    "sandbox": ExecutionProfile.AUTONOMOUS_SANDBOX.value,
                    "operator": ExecutionProfile.OPERATOR_REALTIME.value,
                    "admin": ExecutionProfile.INTERACTIVE_ADMIN.value,
                }.get(raw_p, rest[idx + 1].strip().upper())
                idx += 2
            else:
                positional.append(rest[idx])
                idx += 1
        action = positional[0]
        value = positional[1] if len(positional) > 1 else ""
        tool = HardwareControlTool()
        res = tool._run(action=action, value=value, profile=profile_name, allow_sudo=True)
        if res.success:
            print(f"{C_GREEN}[✓] {res.evidence}{C_RESET}")
            return 0
        print(f"{C_RED}[✖] {res.error_message}{C_RESET}")
        hint = ((res.data or {}).get("result") or {}).get("sudoers_hint")
        if hint:
            print(f"{C_YELLOW}    Hint: {hint}{C_RESET}")
        return 1

    print(f"{C_RED}[✖] Unknown hw subcommand '{sub}'.{C_RESET}\n{usage}")
    return 1


def cmd_autonomous(args: List[str]) -> int:
    """Controls live AUTONOMOUS_SANDBOX runs via /api/v1/autonomous (parity with Autonomous Lab)."""
    usage = (
        f"{C_BOLD}Usage:{C_RESET}\n"
        f"  azark autonomous [list]\n"
        f"  azark autonomous start [--duration 30m] [--cycles 8] [--branch azark/nightly-...] \"<prompt>\"\n"
        f"  azark autonomous status <run_id>\n"
        f"  azark autonomous attach <run_id>\n"
        f"  azark autonomous pause <run_id> [reason]\n"
        f"  azark autonomous resume <run_id> [--extend 15]\n"
        f"  azark autonomous stop <run_id> [--cleanup]\n"
        f"  azark autonomous rollback <run_id> [--to <sha|base>]\n"
        f"  azark autonomous commits <run_id> [--diff]"
    )
    if args and args[0].lower() in ("-h", "--help", "help"):
        print(usage)
        return 0

    sub = args[0].lower() if args else "list"
    rest = args[1:] if args else []

    try:
        if sub in ("list", "ls"):
            res = _api_request("GET", "/api/v1/autonomous/runs?limit=20")
            runs = res.get("runs", [])
            if not runs:
                print(f"{C_GRAY}No autonomous sandbox runs recorded yet.{C_RESET}")
                return 0
            print(f"\n{C_BOLD}=== AUTONOMOUS SANDBOX RUNS ({len(runs)}) ==={C_RESET}")
            for r in runs:
                st = str(r.get("status", ""))
                color = C_GREEN if st in ("RUNNING", "COMPLETED") else (C_YELLOW if "PAUSED" in st else C_RED)
                gpu = r.get("gpu") or {}
                temp = f"{gpu.get('temp_c')}C" if gpu.get("temp_c") is not None else "N/A"
                print(
                    f"• {C_BOLD}{r.get('run_id')}{C_RESET} | {color}{st:<14}{C_RESET} | "
                    f"cycle {r.get('current_cycle')}/{r.get('max_cycles')} | gpu={temp} | {r.get('branch')}"
                )
            print()
            return 0

        if sub == "start":
            duration_min = 30
            max_cycles = 8
            branch_name = None
            prompt_parts: List[str] = []
            idx = 0
            while idx < len(rest):
                tok = rest[idx]
                if tok in ("--duration", "-d") and idx + 1 < len(rest):
                    duration_min = _parse_minutes_flag(rest[idx + 1])
                    idx += 2
                elif tok in ("--cycles", "-c") and idx + 1 < len(rest):
                    max_cycles = max(1, int(rest[idx + 1]))
                    idx += 2
                elif tok in ("--branch", "-b") and idx + 1 < len(rest):
                    branch_name = rest[idx + 1].strip()
                    idx += 2
                else:
                    prompt_parts.append(tok)
                    idx += 1
            prompt = " ".join(prompt_parts).strip()
            if not prompt:
                print(f"{C_RED}[✖] Missing mission prompt.{C_RESET}\n{usage}")
                return 1
            payload: Dict[str, Any] = {
                "prompt": prompt,
                "duration_minutes": duration_min,
                "max_cycles": max_cycles,
                "origin": "shell",
                "isolation": {"base_branch": "main", "use_git_worktree": True},
            }
            if branch_name:
                payload["isolation"]["branch_name"] = branch_name
            res = _api_request("POST", "/api/v1/autonomous/runs", payload)
            run = res.get("run", {})
            print(
                f"{C_GREEN}[✓] Launched:{C_RESET} {C_BOLD}{run.get('run_id')}{C_RESET} "
                f"| branch={run.get('branch')} | budget={duration_min}m | cycles={max_cycles}"
            )
            print(f"    Attach live: {C_CYAN}azark autonomous attach {run.get('run_id')}{C_RESET}")
            return 0

        if not rest:
            print(f"{C_RED}[✖] Missing <run_id>.{C_RESET}\n{usage}")
            return 1

        run_id = rest[0]
        extra = rest[1:]

        if sub == "status":
            res = _api_request("GET", f"/api/v1/autonomous/runs/{run_id}?after_seq=0")
            run = res.get("run", {})
            gpu = run.get("gpu") or {}
            print(
                f"{C_BOLD}{run.get('run_id')}{C_RESET} | status={run.get('status')} | "
                f"branch={run.get('branch')} ({run.get('base_commit')} -> {run.get('head_commit')})\n"
                f"  cycle={run.get('current_cycle')}/{run.get('max_cycles')} | "
                f"rollbacks={run.get('rollback_count')} | gpu={gpu.get('temp_c')}C ({gpu.get('thermal_state')}) | "
                f"remaining={run.get('remaining_seconds')}s"
            )
            return 0

        if sub == "pause":
            reason = " ".join(extra).strip() or "owner_cli_pause"
            res = _api_request("POST", f"/api/v1/autonomous/runs/{run_id}/pause", {"reason": reason})
            print(f"{C_YELLOW}[⏸] Paused:{C_RESET} {run_id} -> {res.get('run', {}).get('status')}")
            return 0

        if sub == "resume":
            extend_min = None
            if "--extend" in extra:
                i = extra.index("--extend")
                if i + 1 < len(extra):
                    extend_min = _parse_minutes_flag(extra[i + 1])
            body = {"extend_minutes": extend_min} if extend_min else {}
            res = _api_request("POST", f"/api/v1/autonomous/runs/{run_id}/resume", body)
            print(f"{C_GREEN}[▶] Resumed:{C_RESET} {run_id} -> {res.get('run', {}).get('status')}")
            return 0

        if sub == "stop":
            cleanup = "--cleanup" in extra
            res = _api_request("POST", f"/api/v1/autonomous/runs/{run_id}/stop", {"cleanup_worktree": cleanup})
            print(f"{C_RED}[■] Stopped:{C_RESET} {run_id} -> {res.get('run', {}).get('status')}")
            return 0

        if sub == "rollback":
            target = "base"
            if "--to" in extra:
                i = extra.index("--to")
                if i + 1 < len(extra):
                    target = extra[i + 1].strip()
            res = _api_request(
                "POST",
                f"/api/v1/autonomous/runs/{run_id}/rollback",
                {"target_commit": target, "reason": "owner_manual"},
            )
            run = res.get("run", {})
            print(
                f"{C_YELLOW}[↺] Rolled back:{C_RESET} {run_id} -> head={run.get('head_commit')} "
                f"(rollbacks={run.get('rollback_count')})"
            )
            return 0

        if sub == "commits":
            include_diff = "--diff" in extra
            qs = "?include_diff=true" if include_diff else ""
            res = _api_request("GET", f"/api/v1/autonomous/runs/{run_id}/commits{qs}")
            commits = res.get("commits", [])
            print(f"{C_BOLD}Branch:{C_RESET} {res.get('branch')} ({res.get('base_commit')} -> {res.get('head_commit')})")
            if not commits:
                print(f"{C_GRAY}No commits on isolated branch yet.{C_RESET}")
            for c in commits:
                print(
                    f"  • {C_CYAN}{c.get('commit_hash')}{C_RESET} | "
                    f"+{c.get('insertions', 0)}/-{c.get('deletions', 0)} | {c.get('message')}"
                )
            if include_diff and res.get("diff"):
                print(f"\n{res['diff']}")
            return 0

        if sub == "attach":
            print(f"{C_CYAN}[AZARK]{C_RESET} Attaching to {run_id} (Ctrl+C to detach)...")
            last_seq = 0
            try:
                while True:
                    res = _api_request("GET", f"/api/v1/autonomous/runs/{run_id}?after_seq={last_seq}")
                    run = res.get("run", {})
                    for ev in res.get("events", []):
                        seq = int(ev.get("seq", 0))
                        last_seq = max(last_seq, seq)
                        print(f"  #{seq:<3} [{ev.get('event_type')}] {ev.get('payload')}")
                    if run.get("status") in ("COMPLETED", "FAILED", "STOPPED"):
                        print(f"{C_BOLD}[END]{C_RESET} Run finished with status={run.get('status')}")
                        return 0
                    time.sleep(1.5)
            except KeyboardInterrupt:
                print(f"\n{C_GRAY}Detached from {run_id}.{C_RESET}")
                return 0

        print(f"{C_RED}[✖] Unknown autonomous subcommand '{sub}'.{C_RESET}\n{usage}")
        return 1
    except (RuntimeError, ValueError) as exc:
        print(f"{C_RED}[✖] {exc}{C_RESET}")
        return 1


def cmd_ci(args: List[str]) -> int:
    ci_script = BACKEND_DIR / "azark_ci_push.sh"
    if os.name != "nt" and ci_script.exists() and shutil.which("bash"):
        return subprocess.call(["bash", str(ci_script), *args], cwd=str(BACKEND_DIR))
    pytest_args = ["tests/core/test_operator_sandbox_patch_flow.py", "tests/api/test_operator_router.py"] if ("--quick" in args or "-q" in args) else ["tests/core/", "tests/security/", "tests/hermes/"]
    return subprocess.call([str(VENV_PYTHON), "-m", "pytest", *pytest_args, "-v"], cwd=str(BACKEND_DIR))


def _ensure_docker_infra() -> None:
    """Ensures core local Docker infrastructure containers are running without conflicting on port 8000."""
    required_ports = (
        ("postgres", 15432),
        ("qdrant", 16333),
        ("neo4j", 17687),
        ("speaches", 18000),
    )
    missing = [name for name, port in required_ports if not _is_port_open("127.0.0.1", port)]
    if not missing:
        return
    if not shutil.which("docker"):
        print(f"{C_YELLOW}[!] Docker CLI not found; skipping auto-start for: {', '.join(missing)}{C_RESET}")
        return

    compose_file = BACKEND_DIR / "docker-compose.yml"
    if not compose_file.exists():
        return

    print(f"{C_CYAN}[AZARK]{C_RESET} Starting Docker infrastructure ({', '.join(missing)})...")
    res = subprocess.run(
        ["docker", "compose", "-f", str(compose_file), "up", "-d", *missing],
        cwd=str(BACKEND_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if res.returncode != 0:
        print(f"{C_YELLOW}[!] Docker compose returned {res.returncode}: {(res.stdout or '').strip()[:240]}{C_RESET}")
        return

    deadline = time.time() + 15.0
    while time.time() < deadline:
        if all(_is_port_open("127.0.0.1", port) for _, port in required_ports):
            break
        time.sleep(0.4)


def run_fullstack_stack(background: bool = False) -> int:
    """Starts Docker DBs/Voice, Backend (8000), Frontend (3000), and optional Kiwix (8090) with real HTTP readiness."""
    _ensure_docker_infra()

    back_already, _, _ = _probe_http("http://127.0.0.1:8000/api/v1/overview", timeout=1.5, headers=_backend_auth_headers())
    front_already, _, _ = _probe_http("http://127.0.0.1:3000/", timeout=2.0)
    if back_already and front_already:
        print(f"{C_GREEN}[✓] AZARK OS is already running and healthy:{C_RESET} Dashboard -> http://localhost:3000 | API -> http://127.0.0.1:8000")
        return 0

    print(f"{C_CYAN}[AZARK]{C_RESET} Cleaning stale backend/frontend/worker listeners...")
    cleanup = _stop_stack_detailed(include_docker=False)
    if cleanup["open_ports"]:
        print(f"{C_RED}[✖] Could not free ports {cleanup['open_ports']} (surviving PIDs: {cleanup['survivors']}). Aborting launch.{C_RESET}")
        return 1

    popen_kwargs: Dict[str, Any] = {"stdin": subprocess.DEVNULL}
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    kiwix_lib = ROOT_DIR / "data" / "kiwix_zim" / "library.xml"
    kiwix_proc = None
    kiwix_bin = shutil.which("kiwix-serve")
    if kiwix_lib.exists() and kiwix_bin:
        with LOG_FILES["kiwix"].open("w", encoding="utf-8") as k_log:
            kiwix_proc = subprocess.Popen(
                [kiwix_bin, "--address=127.0.0.1", "--port=8090", "--library", str(kiwix_lib)],
                cwd=str(ROOT_DIR),
                stdout=k_log,
                stderr=subprocess.STDOUT,
                **popen_kwargs,
            )

    env = os.environ.copy()
    sep = ";" if os.name == "nt" else ":"
    env["PYTHONPATH"] = f"{BACKEND_DIR}{sep}{env.get('PYTHONPATH', '')}".rstrip(sep)

    npm_bin = shutil.which("npm")
    if not npm_bin:
        print(f"{C_RED}[✖] `npm` was not found in PATH. Cannot start Next.js frontend.{C_RESET}")
        _stop_stack_detailed(include_docker=False)
        return 1

    print(f"{C_CYAN}[AZARK]{C_RESET} Launching Backend (127.0.0.1:8000) + Frontend (localhost:3000)...")
    with LOG_FILES["backend"].open("w", encoding="utf-8") as b_log:
        back_proc = subprocess.Popen(
            [str(VENV_PYTHON), "-m", "uvicorn", "api.server:app", "--host", "127.0.0.1", "--port", "8000"],
            cwd=str(BACKEND_DIR),
            env=env,
            stdout=b_log,
            stderr=subprocess.STDOUT,
            **popen_kwargs,
        )

    with LOG_FILES["frontend"].open("w", encoding="utf-8") as f_log:
        front_proc = subprocess.Popen(
            [npm_bin, "run", "dev", "--", "-p", "3000"],
            cwd=str(FRONTEND_DIR),
            env=env,
            stdout=f_log,
            stderr=subprocess.STDOUT,
            **popen_kwargs,
        )

    _save_stack_pids(
        {
            "backend": back_proc.pid,
            "frontend": front_proc.pid,
            "kiwix": kiwix_proc.pid if kiwix_proc else None,
        }
    )

    deadline = time.time() + 45.0
    back_ready = False
    front_ready = False
    back_status = "starting"
    front_status = "starting"

    while time.time() < deadline:
        if back_proc.poll() is not None:
            back_status = f"exited({back_proc.returncode})"
            break
        if front_proc.poll() is not None:
            front_status = f"exited({front_proc.returncode})"
            break

        if not back_ready and _is_port_open("127.0.0.1", 8000):
            ok, code, err = _probe_http("http://127.0.0.1:8000/api/v1/overview", timeout=2.0, headers=_backend_auth_headers())
            back_ready = ok
            back_status = f"HTTP {code}" if code else err

        if not front_ready and _is_port_open("127.0.0.1", 3000):
            ok, code, err = _probe_http("http://127.0.0.1:3000/", timeout=3.0)
            front_ready = ok
            front_status = f"HTTP {code}" if code else err

        if back_ready and front_ready:
            break
        time.sleep(0.4)

    if not (back_ready and front_ready):
        print(f"{C_RED}[✖] Startup failed (Backend={back_status}, Frontend={front_status}). Rolling back half-started services...{C_RESET}")
        if not back_ready:
            print(f"{C_YELLOW}--- Last backend log lines ---{C_RESET}")
            for line in _tail_lines(LOG_FILES["backend"], 15):
                sys.stdout.write(f"    {line}")
        if not front_ready:
            print(f"{C_YELLOW}--- Last frontend log lines ---{C_RESET}")
            for line in _tail_lines(LOG_FILES["frontend"], 15):
                sys.stdout.write(f"    {line}")
        _stop_stack_detailed(include_docker=False)
        return 1

    print(f"{C_GREEN}[✓] AZARK OS Live & Verified:{C_RESET} Dashboard -> {C_BOLD}http://localhost:3000{C_RESET} | API -> {C_BOLD}http://127.0.0.1:8000{C_RESET}")
    print(f"{C_GRAY}    Logs: `azark logs backend` or `azark logs -f` | Health: `azark health` | Stop: `azark down`{C_RESET}")

    if background:
        return 0

    print(f"{C_DIM}    Running in foreground (use `azark up -d` for background). Press Ctrl+C to stop cleanly.{C_RESET}\n")
    shutting_down = False

    def _shutdown(_sig: int, _frame: Any) -> None:
        nonlocal shutting_down
        if shutting_down:
            return
        shutting_down = True
        print(f"\n{C_YELLOW}[AZARK]{C_RESET} Shutting down all services and worker trees...")
        res = _stop_stack_detailed(include_docker=False)
        for proc in (back_proc, front_proc, kiwix_proc):
            if proc is not None:
                try:
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
        if res["survivors"] or res["open_ports"]:
            print(f"{C_RED}[!] Warning: survivors={res['survivors']} open_ports={res['open_ports']}{C_RESET}")
            sys.exit(1)
        print(f"{C_GREEN}[✓] All AZARK processes stopped cleanly.{C_RESET}")
        sys.exit(0)

    signal.signal(signal.SIGINT, _shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _shutdown)

    while True:
        if back_proc.poll() is not None or front_proc.poll() is not None:
            print(f"{C_RED}[!] A core service exited unexpectedly (backend={back_proc.poll()}, frontend={front_proc.poll()}). Cleaning up...{C_RESET}")
            _stop_stack_detailed(include_docker=False)
            return 1
        time.sleep(1.0)


class AzarkCLI:
    def __init__(self) -> None:
        os.environ.setdefault("COLUMNS", str(max(110, shutil.get_terminal_size((120, 30)).columns)))
        from nexus.application.gateway import NexusGateway

        print(f"{C_DIM}[*] Initializing AZARK Nexus Runtime & Composition Root...{C_RESET}")
        self.gateway = NexusGateway()
        self._setup_event_listeners()
        self._setup_readline()
        print(f"{C_GREEN}[✓] Nexus Gateway, PolicyGate & Canonical EventBus Ready.{C_RESET}\n")

    def _setup_readline(self) -> None:
        try:
            import readline

            hist_path = Path.home() / ".azark_cli_history"
            if hist_path.exists():
                readline.read_history_file(str(hist_path))
            readline.set_history_length(500)

            commands = [
                "status",
                "health",
                "up",
                "down",
                "stop",
                "restart",
                "logs",
                "approvals",
                "approve",
                "reject",
                "tasks",
                "boost",
                "net",
                "ci",
                "clear",
                "help",
                "exit",
                "/op ",
            ]

            def _completer(text: str, state: int) -> Optional[str]:
                matches = [c for c in commands if c.startswith(text)]
                return matches[state] if state < len(matches) else None

            readline.set_completer(_completer)
            readline.parse_and_bind("tab: complete")
            self._hist_path: Optional[Path] = hist_path
        except Exception:
            self._hist_path = None

    def _save_history(self) -> None:
        if getattr(self, "_hist_path", None):
            try:
                import readline

                readline.write_history_file(str(self._hist_path))
            except Exception:
                pass

    def _setup_event_listeners(self) -> None:
        """Subscribes CLI logger to the unified Canonical EventBus."""
        from nexus.domain.events import AzarkEvent
        from core.security.redaction import redact_sensitive_data

        def handle_event(event: AzarkEvent) -> None:
            t_str = event.time.strftime("%H:%M:%S")
            ev_type = str(event.type)
            data = redact_sensitive_data(event.data or {})

            if ev_type == "request.received":
                print(f"{C_GRAY}[{t_str}]{C_RESET} {C_BLUE}▶ REQUEST RECEIVED{C_RESET} | '{data.get('instruction', '')[:120]}'")
            elif ev_type == "routing.started":
                print(f"{C_GRAY}[{t_str}]{C_RESET} {C_YELLOW}⚙ RAHC ROUTING{C_RESET}   | Evaluating 3-Axis EV Matrix...")
            elif ev_type == "routing.completed":
                route = data.get("route", "UNKNOWN")
                provider = data.get("provider", "UNKNOWN")
                route_color = C_GREEN if route == "D0" else (C_CYAN if route in ("D1", "D2") else C_MAGENTA)
                print(f"{C_GRAY}[{t_str}]{C_RESET} {route_color}✔ ROUTE SELECTED{C_RESET} | {route_color}{C_BOLD}[{route}]{C_RESET} via {C_BOLD}{provider}{C_RESET}")
            elif ev_type == "inference.started":
                provider = data.get("provider", "local")
                print(f"{C_GRAY}[{t_str}]{C_RESET} {C_CYAN}⚡ INFERENCE{C_RESET}      | Dispatching to {provider}...")
            elif ev_type == "inference.completed":
                print(f"{C_GRAY}[{t_str}]{C_RESET} {C_GREEN}✔ INFERENCE DONE{C_RESET} | Synthesis completed.")
            elif ev_type in ("policy.approval_required", "security.approval_required"):
                tool = data.get("tool_name", "tool")
                fp = str(data.get("action_fingerprint", data.get("request_id", "")))[:16]
                print(f"\n{C_RED}{C_BOLD}[!] POLICY GATE INTERCEPT{C_RESET} | High-risk tool: {C_YELLOW}{tool}{C_RESET} | ID/FP: {fp}")
            elif ev_type == "task.completed":
                print(f"{C_GRAY}[{t_str}]{C_RESET} {C_GREEN}✔ TASK COMPLETED{C_RESET} | Execution cycle finished.")
            elif "failed" in ev_type:
                err = data.get("error", "Unknown error")
                print(f"{C_GRAY}[{t_str}]{C_RESET} {C_RED}✖ FAILURE{C_RESET}        | {err}")

        self.gateway.event_bus.subscribe("*", handle_event)

    def print_status(self) -> None:
        """Displays real-time hardware telemetry and provider state."""
        print_fast_status()
        print(f"{C_BOLD}=== NEXUS COMPOSITION ROOT ==={C_RESET}")
        vram_info = "N/A"
        if hasattr(self.gateway, "governor") and hasattr(self.gateway.governor, "get_hardware_snapshot"):
            snap = self.gateway.governor.get_hardware_snapshot()
            vram_info = f"{snap.vram_used_mib} MiB used / {snap.vram_free_mib} MiB free"

        print(f"• {C_BOLD}Hardware Governor:{C_RESET} Active ({vram_info})")
        print(f"• {C_BOLD}Fast Provider:{C_RESET}     {getattr(self.gateway.fast_provider, 'model_name', getattr(self.gateway.fast_provider, 'model', 'qwen3-1.7b'))}")
        print(f"• {C_BOLD}Deep Provider:{C_RESET}     AirLLM (Qwen3.8-27B Single Serialized Worker)")
        print(f"• {C_BOLD}EventBus Engine:{C_RESET}   {self.gateway.event_bus.__class__.__name__} (Singleton)")
        print(f"• {C_BOLD}Security Gate:{C_RESET}     PolicyGate + TrustedExecutionContext (SHA-256)")
        print(f"{C_BOLD}=============================={C_RESET}\n")

    def _normalize_prompt(self, instruction: str) -> str:
        try:
            from core.llm.translation_normalizer import normalize_instruction_to_english

            norm = normalize_instruction_to_english(instruction)
            if norm.translation_applied:
                print(f"{C_CYAN}[FA→EN]{C_RESET} {C_DIM}{norm.english_text}{C_RESET}")
                return norm.english_text
        except Exception:
            pass
        return instruction

    async def execute_operator_task(self, instruction: str) -> None:
        """Runs a bounded RoadMapOperator task directly from the terminal."""
        start_time = time.time()
        record = await self.gateway.operator.submit_task(
            instruction=instruction,
            session_id="azark-cli-session",
        )
        duration = time.time() - start_time
        print(f"\n{C_MAGENTA}{C_BOLD}--- ROADMAP OPERATOR RESULT ---{C_RESET}")
        print(f"Task ID : {record.task_id}")
        print(f"State   : {record.state.value}")
        if record.pending_approval_id:
            print(
                f"{C_YELLOW}Approval Required (ID: {record.pending_approval_id}) — "
                f"Run `approve {record.pending_approval_id}` or approve in UI{C_RESET}"
            )
        if record.final_response:
            print(f"Result  :\n{record.final_response}")
        elif record.validated_plan and record.validated_plan.summary:
            print(f"Summary : {record.validated_plan.summary}")
        elif record.error_message:
            print(f"{C_RED}Error   : {record.error_message}{C_RESET}")
        print(f"{C_MAGENTA}-------------------------------{C_RESET}")
        print(f"{C_GRAY}Completed in {duration:.2f}s{C_RESET}\n")

    async def execute_instruction(self, instruction: str) -> None:
        """Sends instruction through NexusGateway and renders formatted response."""
        if instruction.startswith("/op "):
            await self.execute_operator_task(instruction[4:].strip())
            return

        start_time = time.time()
        normalized = self._normalize_prompt(instruction)
        try:
            res = await self.gateway.submit(normalized, context_data={"client": "azark_cli"})
            duration = time.time() - start_time

            print(f"\n{C_CYAN}{C_BOLD}--- AZARK HERMES CORE RESPONSE ---{C_RESET}")
            results = res.get("results", [])
            if results:
                first_res = results[0]
                output = first_res.get("output", {})
                if isinstance(output, dict):
                    reply = output.get("response") or output.get("summary") or output.get("message") or output.get("error") or json.dumps(output, indent=2)
                else:
                    reply = str(output)
                print(reply.strip())
            else:
                print(f"{C_YELLOW}No explicit task output returned.{C_RESET}")

            print(f"{C_CYAN}-----------------------------------{C_RESET}")
            print(f"{C_GRAY}Execution completed in {duration:.2f}s | Status: {res.get('status')}{C_RESET}\n")

        except Exception as e:
            print(f"\n{C_RED}[ERROR] Execution failed: {str(e)}{C_RESET}\n")

    async def repl(self) -> None:
        """Runs the interactive command loop."""
        print(BANNER)
        print(
            f"Commands: {C_CYAN}status{C_RESET}, {C_CYAN}health{C_RESET}, {C_CYAN}up{C_RESET}, {C_CYAN}down{C_RESET}, "
            f"{C_CYAN}logs{C_RESET}, {C_CYAN}approvals{C_RESET}, {C_CYAN}tasks{C_RESET}, {C_CYAN}/op <task>{C_RESET}, "
            f"{C_CYAN}clear{C_RESET}, {C_CYAN}exit{C_RESET}\n"
        )

        while True:
            try:
                prompt_line = input(f"{C_BOLD}{C_GREEN}azark@nexus{C_RESET}:{C_BLUE}~$ {C_RESET}").strip()
                if not prompt_line:
                    continue

                parts = prompt_line.split()
                cmd_lower = parts[0].lower()

                if cmd_lower in ("exit", "quit", "q"):
                    print(f"{C_DIM}Shutting down AZARK CLI session. Goodbye!{C_RESET}")
                    break

                if cmd_lower == "clear":
                    _clear_screen()
                    print(BANNER)
                    continue

                if cmd_lower == "status":
                    self.print_status()
                    continue

                if cmd_lower == "health":
                    cmd_health()
                    continue

                if cmd_lower in ("up", "serve", "start"):
                    run_fullstack_stack(background=True)
                    continue

                if cmd_lower in ("down", "stop"):
                    stopped = _stop_stack_processes()
                    detail = f" ({', '.join(stopped)})" if stopped else ""
                    print(f"{C_YELLOW}[AZARK]{C_RESET} Backend, Frontend and Kiwix stopped{detail}.\n")
                    continue

                if cmd_lower == "restart":
                    _stop_stack_processes()
                    time.sleep(0.4)
                    run_fullstack_stack(background=True)
                    continue

                if cmd_lower == "logs":
                    handle_logs_command(parts[1:])
                    continue

                if cmd_lower == "approvals":
                    cmd_approvals(parts[1:])
                    continue

                if cmd_lower in ("approve", "reject", "deny"):
                    cmd_approvals([cmd_lower, *parts[1:]])
                    continue

                if cmd_lower == "tasks":
                    cmd_tasks(parts[1:])
                    continue

                if cmd_lower == "boost":
                    cmd_tasks(["boost", *parts[1:]])
                    continue

                if cmd_lower == "net":
                    cmd_network(parts[1:])
                    continue

                if cmd_lower == "ci":
                    cmd_ci(parts[1:])
                    continue

                if cmd_lower == "help":
                    print(
                        f"\nBuilt-in Commands:\n"
                        f"  status | health            Fast runtime status or live /api/v1/overview telemetry\n"
                        f"  up | down | restart        Start, stop, or restart Backend + Frontend + Kiwix\n"
                        f"  logs [target] [-f] [-n N]  Inspect backend/frontend/kiwix/all logs\n"
                        f"  approvals | approve <id>   Inspect or decide PolicyGate approvals\n"
                        f"  tasks | boost <task_id>    List Operator tasks or escalate to 27B Boost\n"
                        f"  net [status|<profile>]     Inspect or set Sentinel network override\n"
                        f"  ci [--quick] [--no-push]   Run Sentinel CI verification gate\n"
                        f"  /op <task>                 Run bounded RoadMapOperator task\n"
                        f"  clear | exit               Clear screen or quit CLI\n"
                    )
                    continue

                await self.execute_instruction(prompt_line)

            except (KeyboardInterrupt, EOFError):
                print(f"\n{C_DIM}Session interrupted. Exiting...{C_RESET}")
                break

        self._save_history()


def _print_cli_help() -> None:
    print(BANNER)
    print(
        "Usage: azark [command] [options]\n\n"
        "Service & Diagnostics:\n"
        "  up [-d]                    Start Backend (8000), Frontend (3000) & Kiwix (8090)\n"
        "  down | stop                Stop all running AZARK stack services\n"
        "  restart [-d]               Restart all AZARK stack services\n"
        "  status                     Instant <50ms check of ports, VRAM, Docker DBs & models\n"
        "  health                     Live system telemetry from /api/v1/overview\n"
        "  logs [target] [-f] [-n N]  View or stream logs (backend | frontend | kiwix | all)\n\n"
        "Operator & Security Control:\n"
        "  approvals                  List pending PolicyGate HITL approval requests\n"
        "  approve <id> [reason]      Approve a pending PolicyGate request\n"
        "  reject <id> [reason]       Reject a pending PolicyGate request\n"
        "  tasks                      List recent RoadMapOperator tasks\n"
        "  boost <task_id>            Escalate a task to Operator Boost (Qwen3.8-27B)\n"
        "  net [status|<prof>|reset]  Inspect or override Sentinel network egress profile\n"
        "  ci [--quick] [--no-push]   Run Sentinel CI verification gate\n\n"
        "Interactive / One-Shot AI:\n"
        "  azark                      Start interactive Hermes & Operator REPL\n"
        "  azark \"<instruction>\"      Execute a single Persian/English instruction\n"
        "  exit | quit                Exit immediately\n"
    )


def main() -> None:
    args = sys.argv[1:]
    cmd = args[0].lower() if args else ""

    if cmd in ("-h", "--help", "help"):
        _print_cli_help()
        sys.exit(0)

    if cmd in ("exit", "quit"):
        sys.exit(0)

    # Fast service & control commands (zero heavy ML import)
    if cmd in ("up", "serve", "start"):
        bg = any(flag in args[1:] for flag in ("-d", "--bg", "--daemon"))
        sys.exit(run_fullstack_stack(background=bg))

    if cmd in ("down", "stop"):
        inc_docker = any(flag in args[1:] for flag in ("--all", "-a", "--docker"))
        res = _stop_stack_detailed(include_docker=inc_docker)
        detail = f" ({', '.join(res['stopped'])})" if res["stopped"] else " (none running)"
        if res["survivors"] or res["open_ports"]:
            print(f"{C_RED}[✖] Incomplete stop{detail}. Surviving PIDs={res['survivors']} Open ports={res['open_ports']}{C_RESET}")
            sys.exit(1)
        print(f"{C_GREEN}[✓] AZARK stack stopped cleanly{detail}.{C_RESET}")
        if not inc_docker:
            print(f"{C_GRAY}    Tip: Docker DBs stay up for fast restarts; use `azark down --all` to stop Docker containers too.{C_RESET}")
        sys.exit(0)

    if cmd == "restart":
        _stop_stack_processes()
        time.sleep(0.4)
        bg = any(flag in args[1:] for flag in ("-d", "--bg", "--daemon"))
        sys.exit(run_fullstack_stack(background=bg))

    if cmd == "status":
        print_fast_status()
        sys.exit(0)

    if cmd == "logs":
        sys.exit(handle_logs_command(args[1:]))

    if cmd == "health":
        sys.exit(cmd_health())

    if cmd == "approvals":
        sys.exit(cmd_approvals(args[1:]))

    if cmd in ("approve", "reject", "deny"):
        sys.exit(cmd_approvals([cmd, *args[1:]]))

    if cmd == "tasks":
        sys.exit(cmd_tasks(args[1:]))

    if cmd == "boost":
        sys.exit(cmd_tasks(["boost", *args[1:]]))

    if cmd == "net":
        sys.exit(cmd_network(args[1:]))

    if cmd == "ci":
        sys.exit(cmd_ci(args[1:]))

    if cmd in ("autonomous", "sandbox"):
        sys.exit(cmd_autonomous(args[1:]))

    if cmd in ("hw", "hardware"):
        sys.exit(cmd_hardware(args[1:]))

    async def _run_clean(coro: Any) -> None:
        try:
            await coro
        finally:
            current = asyncio.current_task()
            pending = [t for t in asyncio.all_tasks() if t is not current and not t.done()]
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

    cli = AzarkCLI()
    try:
        if not args or cmd == "cli":
            asyncio.run(_run_clean(cli.repl()))
        else:
            instruction = " ".join(args)
            asyncio.run(_run_clean(cli.execute_instruction(instruction)))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass


if __name__ == "__main__":
    main()
