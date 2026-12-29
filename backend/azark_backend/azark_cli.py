#!/usr/bin/env python3
"""
AZARK OS — Canonical Unified CLI & On-Demand Stack Control Plane (v4.0)
100% on-demand: nothing auto-starts at boot; the stack runs only when the
operator explicitly runs `azark up` (`start`/`stop` only, never enable).
Supports:
  - `azark up` [--minimal|--full] [--no-docker] [--with-ollama] [--with-voice] [--no-wait]
              [--json] [-d]               : On-demand core/minimal/full stack launch
  - `azark down` / `azark stop` [--keep-db]
              [--battery-save] [--json]   : Zero-footprint stop (services + Docker)
  - `azark restart` [-d]                  : Restart full stack cleanly
  - `azark status` [--json]               : Services, Docker, ports, Ollama, RAM/VRAM
  - `azark logs` [target] [-f] [-n 40]      : View or follow backend/frontend/kiwix logs
  - `azark health`                          : Live /api/v1/overview telemetry (CPU/RAM/AirLLM queue)
  - `azark approvals` / `approve` / `reject`: Inspect & decide PolicyGate HITL requests from CLI
  - `azark tasks` / `boost <task_id>`       : List Operator tasks & escalate to 27B Boost
  - `azark net` [status|<profile>|reset]    : Inspect or override Sentinel network profile
  - `azark ci` [--quick] [--no-push]        : Run Sentinel CI verification gate
  - `azark mode|perception|acie|gpu|distillation|voice|completion` : subsystem control
  - `azark` / `azark cli` [--autostart]     : Interactive Hermes & Operator REPL (FA->EN auto)
  - `azark "<instruction>"` [--autostart]   : One-shot instruction execution via NexusGateway
Exit codes: 0 ok, 1 runtime error, 2 usage/invalid args, 3 auth/policy denied,
4 service/backend unreachable.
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
import inspect
from datetime import datetime, timezone
import json
import re
import shlex
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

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
 /_/ |_|/___//_/ |_/_/|_/_/|_/  \____/___/  {C_MAGENTA}v4.0 On-Demand Control Plane{C_RESET}
{C_GRAY}100% on-demand stack • Hermes • Model Gateway • PolicyGate • FA→EN Auto{C_RESET}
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
        # Stop every AZARK container by name (covers redis, the lazy voice
        # container azark_speaches, and automation containers), tolerating
        # containers that do not exist on this host.
        docker_stopped = _docker_stop_tolerant()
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


# ---------------------------------------------------------------------------
# v2.0 operations surface: systemd-aware lifecycle, status matrix, doctor,
# defense/mission/nightly/skills/memory/code subcommands. All probes go
# through _run_process / shutil.which so offline tests can mock every host
# interaction; nothing here executes without an explicit lifecycle command.
# ---------------------------------------------------------------------------

SYSTEMD_USER_SERVICES = (
    "azark-backend.service",
    "azark-frontend.service",
    "azark-worker.service",
    "azark-kiwix.service",
    "azark-ollama.service",
)
SYSTEMD_TIMER_UNITS = ("azark-nightly.timer",)
SYSTEMD_ALL_UNITS = SYSTEMD_USER_SERVICES + SYSTEMD_TIMER_UNITS
COGD_SYSTEMD_UNIT = "azark-cogd.service"
OLLAMA_SYSTEMD_UNIT = "azark-ollama.service"
KIWIX_SYSTEMD_UNIT = "azark-kiwix.service"
OLLAMA_HOST = "127.0.0.1"
OLLAMA_PORT = 11434
KIWIX_HOST = "127.0.0.1"
KIWIX_PORT = 8090
OPTIONAL_READY_TIMEOUT_S = 8.0
COGD_RELEASE_BINARY = (
    ROOT_DIR
    / "azark-cognitive"
    / "target"
    / "release"
    / ("azark-cogd.exe" if os.name == "nt" else "azark-cogd")
)
BATTERY_PAUSE_UNITS = ("azark-worker.service", "azark-kiwix.service", "azark-nightly.timer")
DOCKER_DB_SERVICES = ("postgres", "qdrant", "neo4j", "speaches")
ARTEMIS_4B_MODEL = "azark-4b-artemis-textonly:latest"

# ---------------------------------------------------------------------------
# v4.0 on-demand stack profiles. Lifecycle is start/stop only: no unit or
# container is ever enabled for boot autostart by this CLI.
# ---------------------------------------------------------------------------
CORE_DOCKER_SERVICES = ("postgres", "neo4j", "qdrant", "redis")
CORE_DOCKER_CONTAINERS = ("azark_postgres", "azark_neo4j", "azark_qdrant", "azark_redis")
FULL_DOCKER_SERVICES = CORE_DOCKER_SERVICES + ("speaches",)
AZARK_DOCKER_CONTAINERS = CORE_DOCKER_CONTAINERS + ("azark_speaches", "azark_n8n")
MINIMAL_SYSTEMD_UNITS = ("azark-backend.service",)
CORE_SYSTEMD_UNITS = (
    "azark-backend.service",
    "azark-worker.service",
    "azark-frontend.service",
)
FULL_SYSTEMD_UNITS = CORE_SYSTEMD_UNITS + ("azark-kiwix.service",)
STACK_PROFILES: Dict[str, Dict[str, Any]] = {
    "core": {
        "systemd_units": CORE_SYSTEMD_UNITS,
        "docker_services": CORE_DOCKER_SERVICES,
        "docker_containers": CORE_DOCKER_CONTAINERS,
        "frontend": True,
    },
    "minimal": {
        "systemd_units": MINIMAL_SYSTEMD_UNITS,
        "docker_services": ("postgres",),
        "docker_containers": ("azark_postgres",),
        "frontend": False,
    },
    "full": {
        "systemd_units": FULL_SYSTEMD_UNITS,
        "docker_services": FULL_DOCKER_SERVICES,
        "docker_containers": AZARK_DOCKER_CONTAINERS,
        "frontend": True,
    },
}


def resolve_stack_profile(profile: str = "core", *, no_docker: bool = False) -> Dict[str, Any]:
    """Resolve a named stack profile into concrete units/services (pure)."""
    name = (profile or "core").strip().lower()
    if name not in STACK_PROFILES:
        raise ValueError(f"Unknown stack profile: {profile!r} (expected core, minimal, or full)")
    spec = dict(STACK_PROFILES[name])
    spec["name"] = name
    if no_docker:
        spec["docker_services"] = ()
        spec["docker_containers"] = ()
    return spec


def profile_lifecycle_commands(
    action: str,
    profile: str = "core",
    *,
    no_docker: bool = False,
) -> List[List[str]]:
    """Pure command generation for a profiled ``up`` (systemd delegation)."""
    if action != "up":
        raise ValueError("profile_lifecycle_commands only supports 'up'")
    spec = resolve_stack_profile(profile, no_docker=no_docker)
    commands: List[List[str]] = []
    if spec["systemd_units"]:
        commands.append(build_systemctl_argv("start", list(spec["systemd_units"])))
    if spec["docker_services"]:
        commands.append(build_docker_compose_argv("up", list(spec["docker_services"])))
    return commands


def down_commands(*, keep_db: bool = False) -> List[List[str]]:
    """Zero-footprint stop commands: all user units (incl. optional cogd) + every AZARK container."""
    commands: List[List[str]] = [
        build_systemctl_argv("stop", [*SYSTEMD_ALL_UNITS, COGD_SYSTEMD_UNIT])
    ]
    if not keep_db:
        commands.append(["docker", "stop", *AZARK_DOCKER_CONTAINERS])
    return commands


def _docker_container_health(container: str) -> str:
    """Best-effort ``docker inspect`` health/status for one container."""
    if not shutil.which("docker"):
        return "unavailable"
    result = _safe_run(
        [
            "docker",
            "inspect",
            "--format",
            "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}",
            container,
        ],
        timeout=5,
    )
    if getattr(result, "returncode", 1) != 0:
        return "unavailable"
    state = (getattr(result, "stdout", "") or "").strip().lower()
    return state or "unknown"


def wait_for_readiness(
    spec: Optional[Dict[str, Any]] = None,
    *,
    timeout_s: Optional[float] = None,
    poll_s: float = 0.5,
) -> Dict[str, Any]:
    """Poll Docker health + backend/frontend HTTP with a bounded deadline.

    Returns a per-component payload; never raises. Under pytest the wait is
    a single probe pass (no real network loop) unless the operator sets
    ``AZARK_CLI_ALLOW_READINESS_WAIT=1`` — offline suites stay fast and
    deterministic while real invocations poll until ready or timeout.
    """
    if spec is None:
        spec = resolve_stack_profile("core")
    if timeout_s is None:
        raw_timeout = os.getenv("AZARK_UP_READINESS_TIMEOUT_S", "").strip()
        try:
            timeout_s = float(raw_timeout) if raw_timeout else 15.0
        except ValueError:
            timeout_s = 15.0
    looping = os.getenv("PYTEST_CURRENT_TEST") is None or os.getenv(
        "AZARK_CLI_ALLOW_READINESS_WAIT"
    ) == "1"
    headers = _backend_auth_headers()
    containers = list(spec.get("docker_containers") or ())
    expect_frontend = bool(spec.get("frontend", True))
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    payload: Dict[str, Any] = {"ready": False, "containers": {}, "backend": False, "frontend": None}
    health_probe_unavailable = False
    while True:
        container_states = {name: _docker_container_health(name) for name in containers}
        backend_endpoint = ""
        ok_gw = False
        if not health_probe_unavailable:
            ok_gw, h_code, _ = _probe_http(
                "http://127.0.0.1:8000/health", timeout=1.5, headers=headers
            )
            if ok_gw:
                backend_endpoint = "/health"
            else:
                ok_gw, v1h_code, _ = _probe_http(
                    "http://127.0.0.1:8000/api/v1/health", timeout=1.5, headers=headers
                )
                if ok_gw:
                    backend_endpoint = "/api/v1/health"
                elif h_code == 404 and v1h_code == 404:
                    health_probe_unavailable = True
        if not ok_gw:
            ok_gw, gw_code, _ = _probe_http(
                "http://127.0.0.1:8000/api/v1/overview",
                timeout=1.5,
                headers=headers,
                ok_codes=(200, 401),
            )
            if ok_gw and gw_code in (200, 401):
                backend_endpoint = "/api/v1/overview"
                health_probe_unavailable = True
            else:
                ok_gw = False
        payload["containers"] = container_states
        payload["backend"] = bool(ok_gw)
        if backend_endpoint:
            payload["backend_endpoint"] = backend_endpoint
        if expect_frontend:
            front_ok, _, _ = _probe_http("http://127.0.0.1:3000/", timeout=1.5)
            payload["frontend"] = bool(front_ok)
        containers_ready = all(
            state in {"healthy", "running"} for state in container_states.values()
        ) if container_states else True
        payload["ready"] = bool(payload["backend"] and containers_ready and payload["frontend"] is not False)
        if payload["ready"] or not looping or time.monotonic() >= deadline:
            break
        time.sleep(poll_s)
    return payload


def print_readiness_payload(payload: Dict[str, Any]) -> None:
    for name, state in sorted((payload.get("containers") or {}).items()):
        print(f"• {C_BOLD}container {name}:{C_RESET} {state}")
    endpoint = str(payload.get("backend_endpoint") or "/health")
    backend_label = (
        f"http://127.0.0.1:8000 ({endpoint})"
        if endpoint != "/health"
        else "http://127.0.0.1:8000/health"
    )
    print(f"• {C_BOLD}backend {backend_label}:{C_RESET} {'ready' if payload.get('backend') else 'not ready'}")
    if payload.get("frontend") is not None:
        print(f"• {C_BOLD}frontend http://127.0.0.1:3000:{C_RESET} {'ready' if payload.get('frontend') else 'not ready'}")


def _read_ollama_unit_env() -> Dict[str, str]:
    """Read Environment= pairs from azark-ollama.service (or system ollama.service)."""
    if os.getenv("PYTEST_CURRENT_TEST") is not None:
        return {}
    if not shutil.which("systemctl"):
        return {}
    candidates = [
        ["systemctl", "--user", "show", "azark-ollama.service", "-p", "Environment", "--value"],
        ["systemctl", "show", "ollama.service", "-p", "Environment", "--value"],
    ]
    for argv in candidates:
        res = _safe_run(argv, timeout=3)
        if getattr(res, "returncode", 1) != 0:
            continue
        raw = (getattr(res, "stdout", "") or "").strip()
        if not raw:
            continue
        parsed: Dict[str, str] = {}
        for token in raw.split():
            if "=" in token:
                key, _, val = token.partition("=")
                parsed[key.strip()] = val.strip().strip('"').strip("'")
        if parsed:
            return parsed
    return {}


def ensure_ollama_on_demand() -> Dict[str, Any]:
    """Start Ollama on demand only when inactive; otherwise print a hint.

    Prefers the user unit ``azark-ollama.service`` (no sudo, 4 GB VRAM profile)
    and falls back to ``ollama.service`` if the user unit is not installed.
    Never enables any service and never blocks on a long wait.
    """
    if _is_port_open("127.0.0.1", 11434):
        print(f"{C_GREEN}[✓] Ollama already reachable on 127.0.0.1:11434.{C_RESET}")
        return {"reachable": True, "started": False}
    if detect_systemd_user() and shutil.which("systemctl"):
        for unit in ("azark-ollama.service", "ollama.service"):
            result = _safe_run(["systemctl", "--user", "start", unit], timeout=5)
            if getattr(result, "returncode", 1) == 0:
                print(
                    f"{C_GREEN}[✓] Ollama start requested ({unit}, systemd-user, on-demand only).{C_RESET}"
                )
                return {"reachable": True, "started": True, "unit": unit}
    print(
        f"{C_YELLOW}[!] Ollama is not running on 127.0.0.1:11434. "
        f"Start it manually with `systemctl --user start azark-ollama.service` or `ollama serve`, "
        f"then re-run `azark up --with-ollama`.{C_RESET}"
    )
    return {"reachable": False, "started": False}


def _run_process(argv: List[str], timeout: Optional[float] = 10) -> subprocess.CompletedProcess:
    return subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout, check=False)


def _safe_run(argv: List[str], timeout: Optional[float] = 10) -> subprocess.CompletedProcess:
    try:
        return _run_process(argv, timeout=timeout)
    except Exception:
        return subprocess.CompletedProcess(list(argv), 127, stdout="", stderr="unavailable")


# Standardized process exit codes (v4.0 contract).
EXIT_OK = 0
EXIT_RUNTIME_ERROR = 1
EXIT_USAGE = 2
EXIT_AUTH_DENIED = 3
EXIT_UNREACHABLE = 4


def detect_systemd_user(platform_name: Optional[str] = None, *, runner=None, which=None) -> bool:
    """True only on Linux hosts with a reachable ``systemctl --user``.

    ``platform_name`` defaults to ``sys.platform``; an explicit value always
    wins over the host ``os.name`` so offline tests can simulate a Linux
    runner on any host. Windows (any ``win*`` platform) and non-systemd
    hosts return False so callers keep the portable subprocess fallback.
    ``runner``/``which`` are injectable for offline tests.
    """
    if platform_name is not None:
        name = str(platform_name)
        if name.startswith("win") or "win" in name or not name.startswith("linux"):
            return False
    else:
        name = sys.platform
        if name.startswith("win") or os.name == "nt" or not name.startswith("linux"):
            return False
    which_fn = which or shutil.which
    if not which_fn("systemctl"):
        return False
    run = runner or _run_process
    try:
        probe = run(["systemctl", "--user", "is-system-running"], timeout=5)
    except Exception:
        return False
    state = (getattr(probe, "stdout", "") or "").strip()
    return bool(getattr(probe, "returncode", 1) == 0 or state in {"running", "degraded"})


def build_systemctl_argv(action: str, units: Sequence[str]) -> List[str]:
    return ["systemctl", "--user", action, *units]


def build_docker_compose_argv(action: str, services: Sequence[str] = DOCKER_DB_SERVICES) -> List[str]:
    argv = ["docker", "compose", "-f", str(BACKEND_DIR / "docker-compose.yml"), action]
    if action == "up":
        argv.append("-d")
    return [*argv, *services]


def battery_save_commands() -> List[List[str]]:
    """Pause heavy services + Docker DBs (battery-friendly quiesce)."""
    return [
        build_systemctl_argv("stop", BATTERY_PAUSE_UNITS),
        build_docker_compose_argv("stop"),
    ]


def resume_commands() -> List[List[str]]:
    """Bring heavy services + Docker DBs back after a battery pause."""
    return [
        build_systemctl_argv("start", BATTERY_PAUSE_UNITS),
        build_docker_compose_argv("up"),
    ]


def lifecycle_commands(action: str, *, include_docker: bool = False) -> List[List[str]]:
    """Pure command generation for up/down/restart (systemd delegation)."""
    if action == "up":
        commands = [build_systemctl_argv("start", SYSTEMD_ALL_UNITS)]
    elif action == "down":
        commands = [build_systemctl_argv("stop", SYSTEMD_ALL_UNITS)]
    elif action == "restart":
        commands = [build_systemctl_argv("restart", SYSTEMD_USER_SERVICES)]
    else:
        raise ValueError(f"Unknown lifecycle action: {action!r}")
    if include_docker:
        commands.append(build_docker_compose_argv("stop" if action == "down" else "up"))
    return commands


def _run_lifecycle_commands(commands: Sequence[Sequence[str]]) -> int:
    for argv in commands:
        result = _safe_run(list(argv), timeout=30)
        if getattr(result, "returncode", 1) != 0:
            detail = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
            print(f"{C_YELLOW}[AZARK] command failed ({' '.join(argv)}): {detail}{C_RESET}")
            return 1
    return 0


# Units that are commonly not installed on a given host. A missing optional
# unit must NEVER abort `azark down` (it previously left the core backend /
# frontend / worker services running).
OPTIONAL_SYSTEMD_UNITS = frozenset(
    {
        "azark-ollama.service",
        "azark-kiwix.service",
        "azark-nightly.timer",
        COGD_SYSTEMD_UNIT,
    }
)


def _is_missing_systemd_unit_output(text: str) -> bool:
    lowered = (text or "").lower()
    return any(
        marker in lowered
        for marker in (
            "not loaded",
            "not found",
            "no such",
            "could not be found",
            "does not exist",
            "failed to load",
        )
    )


def systemd_unit_load_state(unit: str, *, runner=None) -> Optional[str]:
    """Returns "loaded", "not-found", or None when inconclusive.

    Probes ``systemctl --user show <unit> -p LoadState --value`` through the
    injectable runner (defaults to _safe_run/_run_process). An empty
    successful probe (offline fakes) is inconclusive -> None, and callers
    treat the unit as stoppable rather than skipping it.
    """
    run = runner or _safe_run
    try:
        result = run(["systemctl", "--user", "show", unit, "-p", "LoadState", "--value"], timeout=5)
    except Exception:
        return None
    state = (getattr(result, "stdout", "") or "").strip().lower()
    if state == "loaded":
        return "loaded"
    if state in {"not-found", "error"}:
        return "not-found"
    combined = f"{getattr(result, 'stdout', '') or ''} {getattr(result, 'stderr', '') or ''}"
    if getattr(result, "returncode", 1) != 0 and _is_missing_systemd_unit_output(combined):
        return "not-found"
    return None


def loaded_systemd_units(units: Sequence[str], *, runner=None) -> List[str]:
    """Filters to units that are loaded (inconclusive probes are kept)."""
    return [u for u in units if systemd_unit_load_state(u, runner=runner) != "not-found"]


def stop_systemd_units_tolerating_missing(
    units: Sequence[str],
    *,
    runner=None,
) -> Dict[str, List[str]]:
    """Stops each unit individually, tolerating missing optional units.

    Units proven not-loaded are skipped without a stop attempt. A stop
    failure whose output reports a missing unit (or any failure of an
    optional unit) is tolerated and recorded; core-unit failures are
    reported in ``failed`` so the caller can exit nonzero after every
    other unit (and Docker) has been given its chance to stop.
    """
    run = runner or _safe_run
    stopped: List[str] = []
    skipped_missing: List[str] = []
    tolerated_failed: List[str] = []
    failed: List[str] = []
    for unit in units:
        if systemd_unit_load_state(unit, runner=runner) == "not-found":
            skipped_missing.append(unit)
            continue
        result = run(["systemctl", "--user", "stop", unit], timeout=30)
        if getattr(result, "returncode", 1) == 0:
            stopped.append(unit)
            continue
        combined = f"{getattr(result, 'stderr', '') or ''} {getattr(result, 'stdout', '') or ''}"
        if _is_missing_systemd_unit_output(combined):
            skipped_missing.append(unit)
        elif unit in OPTIONAL_SYSTEMD_UNITS:
            tolerated_failed.append(unit)
        else:
            failed.append(unit)
    return {
        "stopped": stopped,
        "skipped_missing": skipped_missing,
        "tolerated_failed": tolerated_failed,
        "failed": failed,
    }


def _run_down_commands_tolerating_missing(
    *,
    keep_db: bool = False,
    units: Sequence[str] = SYSTEMD_ALL_UNITS,
    runner=None,
) -> int:
    """`azark down` execution: bulk stop fast-path, tolerant fallback.

    A single bulk ``systemctl stop`` is tried first (all units installed).
    If it fails -- e.g. azark-ollama.service is not loaded on this host --
    fall back to per-unit stops that skip missing optional units, then
    ALWAYS attempt the Docker stop. Returns nonzero only when a loaded
    core unit (or Docker, when requested) genuinely failed to stop.
    """
    run = runner or _safe_run
    exit_code = 0
    bulk = build_systemctl_argv("stop", list(units))
    bulk_result = run(bulk, timeout=30)
    if getattr(bulk_result, "returncode", 1) != 0:
        detail = stop_systemd_units_tolerating_missing(units, runner=run)
        if detail["skipped_missing"] or detail["tolerated_failed"]:
            print(
                f"{C_YELLOW}[AZARK] Some optional systemd units are not installed/loaded "
                f"({', '.join(detail['skipped_missing'] + detail['tolerated_failed'])}); "
                f"continuing stop of loaded units.{C_RESET}"
            )
        if detail["failed"]:
            print(
                f"{C_YELLOW}[AZARK] Failed to stop units: {', '.join(detail['failed'])}{C_RESET}"
            )
            exit_code = 1
    if not keep_db:
        if not _docker_stop_tolerant(runner=run):
            print(f"{C_YELLOW}[AZARK] docker stop failed for one or more AZARK containers.{C_RESET}")
            exit_code = 1
    return exit_code


def _is_missing_docker_container_output(text: str) -> bool:
    lowered = (text or "").lower()
    return any(
        marker in lowered
        for marker in ("no such container", "no such object", "not found", "no such image")
    )


def _docker_stop_tolerant(*, runner=None) -> bool:
    """Stops every AZARK container (incl. azark_speaches), tolerating absent ones.

    Bulk ``docker stop`` first; on failure, per-container stops retry each
    name so one missing optional container (e.g. azark_speaches never
    created) cannot leave the others running. Returns False only when a
    present container genuinely failed to stop.
    """
    run = runner or _safe_run
    bulk = run(["docker", "stop", *AZARK_DOCKER_CONTAINERS], timeout=30)
    if getattr(bulk, "returncode", 1) == 0:
        return True
    all_ok = True
    for name in AZARK_DOCKER_CONTAINERS:
        result = run(["docker", "stop", name], timeout=30)
        if getattr(result, "returncode", 1) == 0:
            continue
        combined = f"{getattr(result, 'stderr', '') or ''} {getattr(result, 'stdout', '') or ''}"
        if _is_missing_docker_container_output(combined):
            continue
        print(f"{C_YELLOW}[AZARK] docker stop failed for {name}: {combined.strip()}{C_RESET}")
        all_ok = False
    return all_ok


def parse_up_args(args: Sequence[str]) -> Dict[str, Any]:
    """Parse ``azark up`` flags into a lifecycle options dict (pure)."""
    opts: Dict[str, Any] = {
        "background": any(flag in args for flag in ("-d", "--bg", "--daemon")),
        "profile": "core",
        "no_docker": False,
        "with_ollama": False,
        "with_voice": "--with-voice" in args,
        "no_wait": False,
        "json_mode": False,
        "resume": "--resume" in args,
    }
    for token in args:
        if token == "--minimal":
            opts["profile"] = "minimal"
        elif token == "--full":
            opts["profile"] = "full"
        elif token == "--core":
            opts["profile"] = "core"
        elif token.startswith("--profile="):
            opts["profile"] = token.partition("=")[2].strip().lower() or "core"
        elif token == "--no-docker":
            opts["no_docker"] = True
        elif token == "--with-ollama":
            opts["with_ollama"] = True
        elif token == "--with-voice":
            opts["with_voice"] = True
        elif token == "--no-wait":
            opts["no_wait"] = True
        elif token == "--json":
            opts["json_mode"] = True
    return opts


def parse_down_args(args: Sequence[str]) -> Dict[str, Any]:
    """Parse ``azark down`` flags into a lifecycle options dict (pure)."""
    return {
        "battery_save": "--battery-save" in args,
        "keep_db": "--keep-db" in args,
        "json_mode": "--json" in args,
        "include_docker": any(flag in args for flag in ("--all", "-a", "--docker")),
    }


def _env_flag_enabled(name: str) -> bool:
    raw = os.getenv(name, "").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _cogd_enabled_from_env() -> bool:
    return _env_flag_enabled("AZARK_COGD_ENABLED")


def _ollama_enabled_from_env() -> bool:
    return _env_flag_enabled("AZARK_OLLAMA_ENABLED")


def _kiwix_enabled_from_env() -> bool:
    return _env_flag_enabled("AZARK_KIWIX_ENABLED")


def _wait_for_service_ready(
    host: str,
    port: int,
    *,
    http_url: Optional[str] = None,
    timeout_s: float = OPTIONAL_READY_TIMEOUT_S,
    poll_s: float = 0.25,
    no_wait: bool = False,
) -> bool:
    """Bounded readiness probe for a local loopback service (TCP or HTTP).

    Never raises. Under ``no_wait=True`` avoids HTTP polling (single TCP probe
    only). Under pytest performs a single probe pass unless
    ``AZARK_CLI_ALLOW_READINESS_WAIT=1`` is set so offline suites stay fast.
    """
    if no_wait:
        return bool(_is_port_open(host, port))
    looping = os.getenv("PYTEST_CURRENT_TEST") is None or os.getenv(
        "AZARK_CLI_ALLOW_READINESS_WAIT"
    ) == "1"
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    while True:
        if _is_port_open(host, port):
            if not http_url:
                return True
            ok, _, _ = _probe_http(http_url, timeout=1.5)
            if ok:
                return True
        if not looping or time.monotonic() >= deadline:
            return False
        time.sleep(poll_s)


def _ensure_optional_systemd_service(
    *,
    label: str,
    unit: str,
    env_var: str,
    host: str,
    port: int,
    http_url: Optional[str] = None,
    timeout_s: float = OPTIONAL_READY_TIMEOUT_S,
    no_wait: bool = False,
    quiet: bool = False,
) -> Dict[str, Any]:
    """Best-effort auto-start and bounded readiness wait for an optional user unit.

    Starts ``unit`` automatically when installed (``LoadState=loaded``), unless
    ``env_var`` is explicitly set to ``0`` (or another falsy token). Never
    raises and never enables units for boot autostart.
    """
    base_url = f"http://{host}:{port}"
    if not _env_flag_enabled(env_var):
        if not quiet:
            print(f"- {label} {base_url}: skipped ({env_var}=0)")
        return {
            "enabled": False,
            "started": False,
            "ready": False,
            "unit": unit,
            "reason": "disabled_by_env",
        }
    if not detect_systemd_user():
        if not quiet:
            print(f"- {label} {base_url}: skipped (systemd user session unavailable)")
        return {
            "enabled": True,
            "started": False,
            "ready": bool(_is_port_open(host, port)),
            "unit": unit,
            "reason": "no_systemd",
        }
    if systemd_unit_load_state(unit) != "loaded":
        if not quiet:
            unit_file = ROOT_DIR / "deploy" / "systemd" / unit
            hint = f"; install deploy/systemd/{unit}" if unit_file.is_file() else ""
            print(f"- {label} {base_url}: skipped (unit {unit} not installed{hint})")
        return {
            "enabled": True,
            "started": False,
            "ready": bool(_is_port_open(host, port)),
            "unit": unit,
            "reason": "unit_not_installed",
        }
    if _is_port_open(host, port):
        ready = _wait_for_service_ready(
            host, port, http_url=http_url, timeout_s=timeout_s, no_wait=no_wait
        )
        if not quiet:
            state = "ready" if ready else "port open, not ready yet"
            print(f"- {label} {base_url}: {state}")
        return {
            "enabled": True,
            "started": False,
            "ready": ready,
            "unit": unit,
            "reason": "already_running" if ready else "not_ready",
        }
    result = _safe_run(["systemctl", "--user", "start", unit], timeout=10)
    if getattr(result, "returncode", 1) != 0:
        detail = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
        if not quiet:
            print(
                f"- {label} {base_url}: failed to start {unit} "
                f"({detail or 'unknown error'}; try `systemctl --user status {unit}`)"
            )
        return {
            "enabled": True,
            "started": False,
            "ready": False,
            "unit": unit,
            "reason": f"start_failed:{detail or 'unknown'}",
        }
    if no_wait:
        if not quiet:
            print(f"- {label} {base_url}: start requested ({unit})")
        return {
            "enabled": True,
            "started": True,
            "ready": bool(_is_port_open(host, port)),
            "unit": unit,
            "reason": "start_requested",
        }
    ready = _wait_for_service_ready(
        host, port, http_url=http_url, timeout_s=timeout_s, no_wait=False
    )
    if not quiet:
        if ready:
            print(f"- {label} {base_url}: ready")
        else:
            print(
                f"- {label} {base_url}: not ready after {int(timeout_s)}s "
                f"(check `journalctl --user -u {unit} -n 20`)"
            )
    return {
        "enabled": True,
        "started": True,
        "ready": ready,
        "unit": unit,
        "reason": "ready" if ready else "timeout",
    }


def ensure_ollama_service_on_demand(
    *, no_wait: bool = False, quiet: bool = False, timeout_s: float = OPTIONAL_READY_TIMEOUT_S
) -> Dict[str, Any]:
    """Auto-start ``azark-ollama.service`` when installed unless ``AZARK_OLLAMA_ENABLED=0``."""
    return _ensure_optional_systemd_service(
        label="ollama",
        unit=OLLAMA_SYSTEMD_UNIT,
        env_var="AZARK_OLLAMA_ENABLED",
        host=OLLAMA_HOST,
        port=OLLAMA_PORT,
        http_url=f"http://{OLLAMA_HOST}:{OLLAMA_PORT}/api/tags",
        timeout_s=timeout_s,
        no_wait=no_wait,
        quiet=quiet,
    )


def ensure_kiwix_service_on_demand(
    *, no_wait: bool = False, quiet: bool = False, timeout_s: float = OPTIONAL_READY_TIMEOUT_S
) -> Dict[str, Any]:
    """Auto-start ``azark-kiwix.service`` when installed unless ``AZARK_KIWIX_ENABLED=0``."""
    return _ensure_optional_systemd_service(
        label="kiwix",
        unit=KIWIX_SYSTEMD_UNIT,
        env_var="AZARK_KIWIX_ENABLED",
        host=KIWIX_HOST,
        port=KIWIX_PORT,
        http_url=None,
        timeout_s=timeout_s,
        no_wait=no_wait,
        quiet=quiet,
    )


def _ensure_optional_startup_services(
    *,
    profile: str = "core",
    with_ollama: bool = False,
    no_wait: bool = False,
    quiet: bool = False,
) -> Dict[str, Any]:
    """Shared optional-service startup helper for ``azark up`` and ``azark --autostart``."""
    if with_ollama:
        ollama_status = ensure_ollama_on_demand()
        if ollama_status.get("reachable") and not no_wait:
            ready = _wait_for_service_ready(
                OLLAMA_HOST,
                OLLAMA_PORT,
                http_url=f"http://{OLLAMA_HOST}:{OLLAMA_PORT}/api/tags",
                timeout_s=OPTIONAL_READY_TIMEOUT_S,
                no_wait=False,
            )
            ollama_status = {**ollama_status, "ready": ready}
            if not quiet:
                base_url = f"http://{OLLAMA_HOST}:{OLLAMA_PORT}"
                if ready:
                    print(f"- ollama {base_url}: ready")
                else:
                    print(
                        f"- ollama {base_url}: not ready after {int(OPTIONAL_READY_TIMEOUT_S)}s "
                        f"(check `journalctl --user -u {OLLAMA_SYSTEMD_UNIT} -n 20`)"
                    )
    elif profile != "minimal":
        ollama_status = ensure_ollama_service_on_demand(no_wait=no_wait, quiet=quiet)
    else:
        ollama_status = {"enabled": False, "started": False, "ready": False, "unit": OLLAMA_SYSTEMD_UNIT, "reason": "minimal_profile"}

    if profile != "minimal":
        kiwix_status = ensure_kiwix_service_on_demand(no_wait=no_wait, quiet=quiet)
        cogd_status = ensure_cogd_on_demand(quiet=quiet)
    else:
        kiwix_status = {"enabled": False, "started": False, "ready": False, "unit": KIWIX_SYSTEMD_UNIT, "reason": "minimal_profile"}
        cogd_status = {"enabled": False, "started": False, "ready": False, "unit": COGD_SYSTEMD_UNIT, "reason": "minimal_profile"}

    return {
        "ollama": ollama_status,
        "kiwix": kiwix_status,
        "cognitive_engine": cogd_status,
    }


def _default_cogd_socket_path() -> Optional[Path]:
    override = os.getenv("AZARK_COGD_SOCKET", "").strip()
    if override:
        return Path(override)
    if os.name == "nt":
        return None
    runtime_dir = os.getenv("XDG_RUNTIME_DIR", "").strip()
    if not runtime_dir:
        return None
    return Path(runtime_dir) / "azark-core" / "azark-cogd.sock"


def ensure_cogd_on_demand(*, quiet: bool = False) -> Dict[str, Any]:
    """Best-effort start of azark-cogd.service during `azark up`.

    Skips gracefully with a one-line hint when AZARK_COGD_ENABLED=0, the
    release binary has not been built yet, or the unit is not installed so
    v2.1.0 core boot never breaks.
    """
    if not _cogd_enabled_from_env():
        if not quiet:
            print(f"{C_GRAY}• azark-cogd: skipped (AZARK_COGD_ENABLED=0){C_RESET}")
        return {"enabled": False, "started": False, "unit": COGD_SYSTEMD_UNIT, "reason": "disabled_by_env"}
    if not COGD_RELEASE_BINARY.is_file():
        if not quiet:
            print(
                f"{C_GRAY}• azark-cogd: skipped (release binary not built; "
                f"build with: cd azark-cognitive && cargo build --release -p azark-cog-bridge){C_RESET}"
            )
        return {"enabled": True, "started": False, "unit": COGD_SYSTEMD_UNIT, "reason": "binary_missing"}
    if systemd_unit_load_state(COGD_SYSTEMD_UNIT) == "not-found":
        if not quiet:
            print(
                f"{C_GRAY}• azark-cogd: skipped (unit {COGD_SYSTEMD_UNIT} not installed; "
                f"install deploy/systemd/{COGD_SYSTEMD_UNIT}){C_RESET}"
            )
        return {"enabled": True, "started": False, "unit": COGD_SYSTEMD_UNIT, "reason": "unit_not_installed"}
    result = _safe_run(["systemctl", "--user", "start", COGD_SYSTEMD_UNIT], timeout=10)
    if getattr(result, "returncode", 1) == 0:
        if not quiet:
            print(f"{C_GREEN}[✓] Cognitive engine started ({COGD_SYSTEMD_UNIT}, on-demand).{C_RESET}")
        return {"enabled": True, "started": True, "unit": COGD_SYSTEMD_UNIT, "reason": "started"}
    detail = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
    if not quiet:
        print(
            f"{C_YELLOW}[!] azark-cogd: skipped (failed to start {COGD_SYSTEMD_UNIT}: "
            f"{detail or 'unknown error'}){C_RESET}"
        )
    return {
        "enabled": True,
        "started": False,
        "unit": COGD_SYSTEMD_UNIT,
        "reason": f"start_failed:{detail or 'unknown'}",
    }


def _probe_cogd_non_systemd_state() -> Dict[str, Any]:
    tcp_addr = os.getenv("AZARK_COGD_TCP_ADDR", "").strip()
    if tcp_addr and ":" in tcp_addr:
        host, _, port_raw = tcp_addr.rpartition(":")
        host = host.strip("[]") or "127.0.0.1"
        try:
            port = int(port_raw)
        except ValueError:
            port = 0
        if port > 0:
            active = _is_port_open(host, port, timeout=0.05)
            return {
                "unit": COGD_SYSTEMD_UNIT,
                "state": "active" if active else "inactive",
                "main_pid": None,
                "endpoint": tcp_addr,
            }
    sock_path = _default_cogd_socket_path()
    if sock_path is not None:
        return {
            "unit": COGD_SYSTEMD_UNIT,
            "state": "active" if sock_path.exists() else "inactive",
            "main_pid": None,
            "endpoint": str(sock_path),
        }
    return {"unit": COGD_SYSTEMD_UNIT, "state": "unknown", "main_pid": None}


def lifecycle_up(
    *,
    background: bool = False,
    profile: str = "core",
    no_docker: bool = False,
    with_ollama: bool = False,
    with_voice: bool = False,
    no_wait: bool = False,
    json_mode: bool = False,
) -> int:
    spec = resolve_stack_profile(profile, no_docker=no_docker)
    if detect_systemd_user():
        code = _run_lifecycle_commands(
            profile_lifecycle_commands("up", profile, no_docker=no_docker)
        )
        if code != 0:
            if json_mode:
                print(json.dumps({"profile": spec["name"], "started": False, "exit_code": code}, indent=2))
            return code
        if spec["name"] == "full" and not no_docker:
            # Optional automation container: best-effort, never fails the up.
            _safe_run(["docker", "start", "azark_n8n"], timeout=10)
        if with_voice and not no_docker:
            # Optional eager voice wake; default up stays lean (voice wakes
            # lazily on first Record/Speak via /api/v1/voice/ensure).
            _safe_run(["docker", "start", "azark_speaches"], timeout=30)
        optional_status = _ensure_optional_startup_services(
            profile=spec["name"],
            with_ollama=with_ollama,
            no_wait=no_wait,
            quiet=json_mode,
        )
        ollama_status = optional_status["ollama"]
        kiwix_status = optional_status["kiwix"]
        cogd_status = optional_status["cognitive_engine"]
        readiness: Optional[Dict[str, Any]] = None
        if not no_wait:
            readiness = wait_for_readiness(spec)
            if not json_mode:
                print_readiness_payload(readiness)
        if json_mode:
            print(
                json.dumps(
                    {
                        "profile": spec["name"],
                        "started": True,
                        "systemd_units": list(spec["systemd_units"]),
                        "docker_services": list(spec["docker_services"]),
                        "ollama": ollama_status,
                        "kiwix": kiwix_status,
                        "cognitive_engine": cogd_status,
                        "readiness": readiness,
                    },
                    indent=2,
                    default=str,
                )
            )
        else:
            print(f"{C_GREEN}[✓] AZARK {spec['name']} stack started via systemd (on-demand).{C_RESET}")
        return 0
    if (
        spec["name"] == "core"
        and not no_docker
        and not with_ollama
        and not with_voice
        and not no_wait
        and not json_mode
    ):
        return run_fullstack_stack(background=background)
    return run_fullstack_stack(
        background=background,
        profile=spec["name"],
        no_docker=no_docker,
        with_ollama=with_ollama,
        with_voice=with_voice,
        no_wait=no_wait,
        json_mode=json_mode,
    )


def lifecycle_down(
    *, include_docker: bool = True, keep_db: bool = False, json_mode: bool = False
) -> int:
    effective_docker = bool(include_docker and not keep_db)
    if detect_systemd_user():
        code = _run_down_commands_tolerating_missing(
            keep_db=not effective_docker,
            units=(*SYSTEMD_ALL_UNITS, COGD_SYSTEMD_UNIT),
        )
        if json_mode:
            print(
                json.dumps(
                    {
                        "stopped": True,
                        "docker_stopped": effective_docker,
                        "exit_code": code,
                    },
                    indent=2,
                )
            )
        elif code == 0:
            print(f"{C_GREEN}[✓] AZARK user services stopped via systemd.{C_RESET}")
        return code
    res = _stop_stack_detailed(include_docker=effective_docker)
    detail = f" ({', '.join(res['stopped'])})" if res["stopped"] else ""
    if json_mode:
        print(json.dumps({**res, "docker_stopped": effective_docker}, indent=2, default=str))
        return 1 if res["survivors"] or res["open_ports"] else 0
    if res["survivors"] or res["open_ports"]:
        print(f"{C_RED}[✖] Incomplete stop{detail}. Surviving PIDs={res['survivors']} Open ports={res['open_ports']}{C_RESET}")
        return 1
    print(f"{C_GREEN}[✓] AZARK stack stopped cleanly{detail}.{C_RESET}")
    return 0


def lifecycle_restart(
    *,
    background: bool = False,
    profile: str = "core",
    no_docker: bool = False,
    no_wait: bool = False,
    json_mode: bool = False,
) -> int:
    spec = resolve_stack_profile(profile, no_docker=no_docker)
    if detect_systemd_user():
        if spec["name"] == "core" and not no_docker and not json_mode:
            commands = lifecycle_commands("restart")
        else:
            commands = [build_systemctl_argv("restart", list(spec["systemd_units"]))]
            if spec["docker_services"]:
                commands.append(build_docker_compose_argv("up", list(spec["docker_services"])))
        code = _run_lifecycle_commands(commands)
        if json_mode:
            print(json.dumps({"profile": spec["name"], "restarted": code == 0, "exit_code": code}, indent=2))
        elif code == 0:
            print(f"{C_GREEN}[✓] AZARK user services restarted via systemd.{C_RESET}")
        return code
    _stop_stack_processes()
    time.sleep(0.4)
    if spec["name"] == "core" and not no_docker and not no_wait and not json_mode:
        return run_fullstack_stack(background=background)
    return run_fullstack_stack(
        background=background,
        profile=spec["name"],
        no_docker=no_docker,
        with_ollama=False,
        no_wait=no_wait,
        json_mode=json_mode,
    )


def lifecycle_battery_save() -> int:
    """Pause heavy services + Docker DBs without killing tracked PIDs blindly."""
    if detect_systemd_user():
        code = _run_lifecycle_commands(battery_save_commands())
        if code == 0:
            print(f"{C_GREEN}[✓] Battery-save: heavy services + Docker DBs paused.{C_RESET}")
        return code
    code = _run_lifecycle_commands(battery_save_commands()[1:])
    print(f"{C_YELLOW}[AZARK] systemd unavailable; applied Docker battery pause only.{C_RESET}")
    return code


def lifecycle_resume() -> int:
    if detect_systemd_user():
        code = _run_lifecycle_commands(resume_commands())
        if code == 0:
            print(f"{C_GREEN}[✓] Resumed heavy services + Docker DBs.{C_RESET}")
        return code
    code = _run_lifecycle_commands(resume_commands()[1:])
    print(f"{C_YELLOW}[AZARK] systemd unavailable; applied Docker resume only.{C_RESET}")
    return code


def _systemctl_show(unit: str) -> Dict[str, Any]:
    result = _safe_run(
        ["systemctl", "--user", "show", unit, "--property=ActiveState,SubState,MainPID,LoadState"],
        timeout=5,
    )
    fields: Dict[str, str] = {}
    for line in (getattr(result, "stdout", "") or "").splitlines():
        key, _, value = line.partition("=")
        if key:
            fields[key.strip()] = value.strip()
    main_pid = fields.get("MainPID", "0")
    return {
        "unit": unit,
        "state": fields.get("ActiveState") or "unknown",
        "sub_state": fields.get("SubState") or "",
        "load_state": fields.get("LoadState") or "",
        "main_pid": int(main_pid) if str(main_pid).isdigit() and int(main_pid) > 0 else None,
    }


def _docker_running_names() -> List[str]:
    if not shutil.which("docker"):
        return []
    result = _safe_run(["docker", "ps", "--format", "{{.Names}}"], timeout=5)
    if getattr(result, "returncode", 1) != 0:
        return []
    return [line.strip() for line in (getattr(result, "stdout", "") or "").splitlines() if line.strip()]


def _gpu_payload() -> Dict[str, Any]:
    result = _safe_run(
        ["nvidia-smi", "--query-gpu=name,memory.used,memory.total", "--format=csv,noheader,nounits"],
        timeout=5,
    )
    out = (getattr(result, "stdout", "") or "").strip()
    if getattr(result, "returncode", 1) == 0 and out:
        parts = [p.strip() for p in out.splitlines()[0].split(",")]
        if len(parts) == 3:
            def _mib(value: str) -> Optional[int]:
                digits = re.sub(r"[^0-9]", "", value)
                return int(digits) if digits else None

            return {
                "available": True,
                "name": parts[0],
                "used_mib": _mib(parts[1]),
                "total_mib": _mib(parts[2]),
                "raw": out,
            }
    return {"available": False, "name": None, "used_mib": None, "total_mib": None, "raw": out or "Unavailable"}


def _ollama_payload() -> Dict[str, Any]:
    available = shutil.which("ollama") is not None
    models: List[str] = []
    running: List[str] = []
    if available:
        listed = _safe_run(["ollama", "list"], timeout=5)
        for line in (getattr(listed, "stdout", "") or "").splitlines()[1:]:
            tokens = line.split()
            if tokens:
                models.append(tokens[0])
        ps = _safe_run(["ollama", "ps"], timeout=5)
        for line in (getattr(ps, "stdout", "") or "").splitlines()[1:]:
            tokens = line.split()
            if tokens:
                running.append(tokens[0])
    lowered = [m.lower() for m in models]
    return {
        "available": available,
        "reachable": bool(_is_port_open("127.0.0.1", 11434)),
        "models": models,
        "running_models": running,
        "has_artemis_4b": ARTEMIS_4B_MODEL in models,
        "active_4b": any("4b" in m for m in lowered),
        "active_2b": any("2b" in m for m in lowered),
        "active_fast_2b": any("2b" in m for m in lowered),
    }


def _v2_defense_status() -> Dict[str, Any]:
    """Lazy-imported v2.0 defense status (single source of truth)."""
    from core.runtime.v2_wiring import get_v2_defense_status

    return get_v2_defense_status()


def collect_status_payload() -> Dict[str, Any]:
    """Full status payload: systemd services/timer, Docker, Ollama/GPU, defenses."""
    systemd = detect_systemd_user()
    services: Dict[str, Any] = {}
    if systemd:
        for unit in (*SYSTEMD_ALL_UNITS, COGD_SYSTEMD_UNIT):
            services[unit] = _systemctl_show(unit)
    else:
        port_by_unit = {
            "azark-backend.service": 8000,
            "azark-frontend.service": 3000,
            "azark-kiwix.service": 8090,
        }
        for unit in SYSTEMD_ALL_UNITS:
            port = port_by_unit.get(unit)
            if port is None:
                services[unit] = {"unit": unit, "state": "unknown", "main_pid": None}
                continue
            live = _get_port_pids(port)
            services[unit] = {
                "unit": unit,
                "state": "active" if live else "inactive",
                "main_pid": live[0] if live else None,
            }
        services[COGD_SYSTEMD_UNIT] = _probe_cogd_non_systemd_state()
    try:
        defense = _v2_defense_status()
    except Exception as exc:
        defense = {"version": "2.0.0-mit", "defenses": {}, "error": str(exc)}
    free_ram = _free_ram_bytes()
    ports = {
        str(port): bool(_is_port_open("127.0.0.1", port))
        for port in (8000, 3000, 8090, 11434, 18000)
    }
    return {
        "status": "ok",
        "systemd_user": systemd,
        "services": services,
        "docker": {"available": shutil.which("docker") is not None, "running": _docker_running_names()},
        "gpu": _gpu_payload(),
        "ollama": _ollama_payload(),
        "ports": ports,
        "inference_mode": _inference_mode_payload(),
        "ram": {
            "available_mib": (free_ram // (1024 * 1024)) if free_ram is not None else None,
        },
        "defense_status": defense,
        "defenses": defense.get("defenses", {}),
    }


def print_status_payload(payload: Dict[str, Any]) -> None:
    print(f"\n{C_BOLD}=== AZARK OS STATUS (systemd-user={payload.get('systemd_user')}) ==={C_RESET}")
    for unit, info in (payload.get("services") or {}).items():
        pid = (info or {}).get("main_pid")
        suffix = f" [PID {pid}]" if pid else ""
        print(f"• {C_BOLD}{unit}:{C_RESET} {(info or {}).get('state', 'unknown')}{suffix}")
    docker = payload.get("docker") or {}
    print(f"• {C_BOLD}Docker DBs:{C_RESET} {', '.join(docker.get('running') or []) or 'None running'}")
    gpu = payload.get("gpu") or {}
    print(f"• {C_BOLD}GPU / VRAM:{C_RESET} {gpu.get('raw') or 'Unavailable'}")
    ollama = payload.get("ollama") or {}
    print(
        f"• {C_BOLD}Ollama models:{C_RESET} running={ollama.get('running_models') or []} "
        f"4b={ollama.get('active_4b')} 2b={ollama.get('active_2b')} artemis4b={ollama.get('has_artemis_4b')}"
    )
    ports = payload.get("ports") or {}
    if ports:
        print(
            f"• {C_BOLD}Ports:{C_RESET} "
            + ", ".join(f"{port}={'UP' if up else 'DOWN'}" for port, up in sorted(ports.items()))
        )
    inference = payload.get("inference_mode") or {}
    if inference:
        print(
            f"• {C_BOLD}Inference mode:{C_RESET} {inference.get('mode')} "
            f"(external_enabled={inference.get('external_enabled')})"
        )
    ram = payload.get("ram") or {}
    if ram.get("available_mib") is not None:
        print(f"• {C_BOLD}Available RAM:{C_RESET} {ram.get('available_mib')} MiB")
    print(f"{C_BOLD}=== v2.0 Defense Matrix ==={C_RESET}")
    for pillar, detail in sorted((payload.get("defenses") or {}).items()):
        print(f"• {C_BOLD}{pillar}:{C_RESET} {detail}")
    print()


def _free_ram_bytes() -> Optional[int]:
    meminfo = Path("/proc/meminfo")
    try:
        if meminfo.is_file():
            for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("MemAvailable:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        return int(parts[1]) * 1024
    except (OSError, ValueError):
        pass
    try:
        if hasattr(os, "sysconf") and "SC_PAGE_SIZE" in os.sysconf_names and "SC_AVPHYS_PAGES" in os.sysconf_names:  # type: ignore[attr-defined]
            return int(os.sysconf("SC_PAGE_SIZE")) * int(os.sysconf("SC_AVPHYS_PAGES"))  # type: ignore[attr-defined]
    except Exception:
        pass
    return None


def _mcp_pins_path() -> Path:
    override = (os.getenv("AZARK_MCP_TOOL_PINS_PATH") or "").strip()
    if override:
        return Path(override).expanduser()
    from core.mcp.tool_pinning import default_tool_pins_path

    return default_tool_pins_path()


def _mcp_pin_store():
    from core.mcp.tool_pinning import ToolPinStore

    return ToolPinStore(path=_mcp_pins_path(), tofu=True)


def _doctor_check(check_id: str, label: str, status: str, detail: str, hint: str = "") -> Dict[str, Any]:
    return {"id": check_id, "label": label, "status": status, "detail": detail, "hint": hint}


def collect_doctor_payload() -> Dict[str, Any]:
    """Offline-safe doctor checks with actionable fix hints."""
    checks: List[Dict[str, Any]] = []

    bwrap = shutil.which("bwrap")
    checks.append(
        _doctor_check(
            "bwrap", "bubblewrap sandbox", "PASS" if bwrap else "FAIL",
            f"bwrap at {bwrap}" if bwrap else "bwrap not found in PATH",
            "" if bwrap else "Install bubblewrap: dnf install bubblewrap (Fedora) or apt install bubblewrap.",
        )
    )

    expected_env = {
        "OLLAMA_FLASH_ATTENTION": "1",
        "OLLAMA_KV_CACHE_TYPE": "q8_0",
        "OLLAMA_NUM_PARALLEL": "1",
    }
    unit_env = _read_ollama_unit_env()
    env_ok = True
    env_details = []
    for key, expected in expected_env.items():
        actual = (os.getenv(key) or unit_env.get(key) or "").strip()
        ok = actual == expected or (key == "OLLAMA_FLASH_ATTENTION" and actual.lower() in {"1", "true", "yes"})
        env_ok = env_ok and ok
        env_details.append(f"{key}={actual or '<unset>'} (expected {expected})")
    checks.append(
        _doctor_check(
            "ollama_env", "Ollama VRAM environment", "PASS" if env_ok else "WARN",
            "; ".join(env_details),
            "" if env_ok else "Install deploy/systemd/azark-ollama.service or set OLLAMA_FLASH_ATTENTION=1, OLLAMA_KV_CACHE_TYPE=q8_0, OLLAMA_NUM_PARALLEL=1 for the 4 GB profile.",
        )
    )

    ollama = _ollama_payload()
    model_ok = ARTEMIS_4B_MODEL in ollama["models"]
    checks.append(
        _doctor_check(
            "artemis_4b_model", "Artemis 4B text model", "PASS" if model_ok else "WARN",
            f"{ARTEMIS_4B_MODEL} present" if model_ok else f"{ARTEMIS_4B_MODEL} not in `ollama list`",
            "" if model_ok else "Pull/build the 4B text-only model in Ollama, then re-run `azark doctor`.",
        )
    )

    pins_path = _mcp_pins_path()
    try:
        if not pins_path.is_file():
            checks.append(_doctor_check("mcp_pins", "MCP pin store", "WARN", "no pin file yet (TOFU pins on first verified use)", "Pins are created on first verified MCP tool observation."))
        else:
            store = _mcp_pin_store()
            count = sum(len(tools) for tools in store.list_pins().values())
            checks.append(_doctor_check("mcp_pins", "MCP pin store", "PASS", f"{count} pinned tool(s) at {pins_path}"))
    except Exception as exc:
        checks.append(_doctor_check("mcp_pins", "MCP pin store", "FAIL", f"pin store unreadable/corrupt: {exc}", "Quarantine the corrupt pin file, then explicitly re-pin tools with `azark defense repin`."))

    tailscale_bin = shutil.which("tailscale")
    if not tailscale_bin:
        checks.append(_doctor_check("tailscale", "Tailscale readiness", "WARN", "tailscale not found in PATH", "Install Tailscale if remote loopback-only access is desired (optional)."))
    else:
        ts = _safe_run(["tailscale", "status", "--json"], timeout=5)
        ts_ok = getattr(ts, "returncode", 1) == 0
        checks.append(_doctor_check("tailscale", "Tailscale readiness", "PASS" if ts_ok else "WARN", "tailscale status OK" if ts_ok else "tailscale present but not logged in/ready", "" if ts_ok else "Run `tailscale up` to authenticate."))

    try:
        usage = shutil.disk_usage(str(ROOT_DIR))
        free_pct = (usage.free / usage.total * 100) if usage.total else 0.0
        checks.append(_doctor_check("disk", "Disk space", "PASS" if free_pct >= 10 else "WARN", f"{free_pct:.1f}% free at repo root", "" if free_pct >= 10 else "Free at least 10% disk space (models/containers grow quickly)."))
    except Exception as exc:
        checks.append(_doctor_check("disk", "Disk space", "SKIP", f"disk probe unavailable: {exc}"))

    free_ram = _free_ram_bytes()
    checks.append(
        _doctor_check(
            "ram", "Free RAM", "PASS" if free_ram is not None else "SKIP",
            f"{free_ram // (1024 * 1024)} MiB available" if free_ram is not None else "free RAM unavailable on this platform",
            "" if free_ram is not None else "On constrained hosts, prefer the 2B fast model and close heavy apps.",
        )
    )

    statuses = [c["status"] for c in checks]
    overall = "FAIL" if "FAIL" in statuses else ("WARN" if "WARN" in statuses or "SKIP" in statuses else "PASS")
    return {"overall": overall, "checks": checks}


def print_doctor_payload(payload: Dict[str, Any]) -> None:
    print(f"\n{C_BOLD}=== AZARK DOCTOR ({payload.get('overall')}) ==={C_RESET}")
    for item in payload.get("checks") or []:
        color = C_GREEN if item["status"] == "PASS" else (C_RED if item["status"] == "FAIL" else C_YELLOW)
        print(f"• {color}[{item['status']}] {item['label']}:{C_RESET} {item['detail']}")
        if item.get("hint"):
            print(f"    hint: {item['hint']}")
    print()


def _list_mcp_pins() -> Dict[str, Any]:
    try:
        store = _mcp_pin_store()
        grouped = store.list_pins()
    except Exception as exc:
        return {"count": 0, "pins": {}, "error": str(exc)}
    pins: Dict[str, Dict[str, str]] = {}
    count = 0
    for server, tools in grouped.items():
        pins[str(server)] = {}
        for tool, record in tools.items():
            digest = str(getattr(record, "digest", "") or "")
            pins[str(server)][str(tool)] = (digest[:12] + "…") if digest else ""
            count += 1
    return {"count": count, "pins": pins}


def collect_defense_payload() -> Dict[str, Any]:
    status = _v2_defense_status()
    defenses = status.get("defenses") or {}
    return {
        "version": status.get("version"),
        "defenses": defenses,
        "ifc_policy_gate": defenses.get("ifc_policy_gate"),
        "flowsh_sandbox": defenses.get("flowsh_sandbox"),
        "privacy_gate": defenses.get("privacy_gate"),
        "living_memory": defenses.get("living_memory"),
        "mcp_hash_pinning": defenses.get("mcp_hash_pinning"),
        "mcp_pins": _list_mcp_pins(),
    }


def _apply_repin(store: Any, server: str, tool: str, digest: str) -> None:
    from core.mcp.tool_pinning import ToolPinRecord

    record = ToolPinRecord(
        server_name=server,
        tool_name=tool,
        digest=digest,
        pinned_at=datetime.now(timezone.utc).isoformat(),
        last_verified_at=datetime.now(timezone.utc).isoformat(),
    )
    store._pins[(server, tool)] = record  # explicit owner repin path
    store._save_locked()


def cmd_defense(args: List[str]) -> int:
    json_mode = "--json" in args
    rest = [a for a in args if a != "--json"]
    sub = rest[0].lower() if rest else "status"

    if sub == "status":
        payload = collect_defense_payload()
        if json_mode:
            print(json.dumps(payload, indent=2, default=str))
        else:
            print(f"\n{C_BOLD}=== AZARK DEFENSE STATUS ==={C_RESET}")
            for key in ("ifc_policy_gate", "flowsh_sandbox", "privacy_gate", "living_memory", "mcp_hash_pinning"):
                print(f"• {C_BOLD}{key}:{C_RESET} {payload.get(key)}")
            pins = payload.get("mcp_pins") or {}
            print(f"• {C_BOLD}mcp_pins:{C_RESET} count={pins.get('count')} pins={pins.get('pins')}")
            print()
        return 0

    if sub == "mcp-pins":
        payload = {"mcp_hash_pinning": collect_defense_payload()["mcp_hash_pinning"], "mcp_pins": _list_mcp_pins()}
        if json_mode:
            print(json.dumps(payload, indent=2, default=str))
        else:
            print(f"MCP pins: {payload['mcp_pins']}")
        return 0

    if sub == "repin":
        positional = [a for a in rest[1:] if not a.startswith("--")]
        if len(positional) < 2:
            print("usage: azark defense repin <server> <tool> --yes [--digest <sha256>]", file=sys.stderr)
            return 2
        if "--yes" not in rest:
            print(f"{C_RED}[✖] Refusing repin without explicit owner confirmation (--yes).{C_RESET}", file=sys.stderr)
            return 2
        server, tool = positional[0], positional[1]
        digest = ""
        if "--digest" in rest:
            pos = rest.index("--digest")
            if pos + 1 < len(rest):
                digest = rest[pos + 1].strip().lower()
        if digest and not re.fullmatch(r"[0-9a-f]{64}", digest):
            print(f"{C_RED}[✖] --digest must be a 64-char SHA-256 hex string.{C_RESET}", file=sys.stderr)
            return 2
        store = _mcp_pin_store()
        if digest:
            _apply_repin(store, server, tool, digest)
            message = f"Repinned {server}.{tool} to sha256 {digest[:12]}… (explicit owner repin)."
        else:
            removed = bool(store.remove_pin(server, tool))
            message = (
                f"Cleared pin for {server}.{tool}; next verified observation will re-pin (TOFU)."
                if removed
                else f"No pin existed for {server}.{tool}; nothing changed."
            )
        if json_mode:
            print(json.dumps({"server": server, "tool": tool, "message": message}, indent=2))
        else:
            print(f"{C_GREEN}[✓] {message}{C_RESET}")
        return 0

    print(f"Unknown defense subcommand: {sub}", file=sys.stderr)
    return 2


def _mission_worker():
    from core.operator.mission_worker import MissionWorker

    queue_path = (os.getenv("AZARK_MISSION_QUEUE_PATH") or "").strip()
    return MissionWorker(queue_path=queue_path) if queue_path else MissionWorker()


def cmd_mission(args: List[str]) -> int:
    json_mode = "--json" in args
    rest = [a for a in args if a != "--json"]
    sub = rest[0].lower() if rest else "list"
    try:
        worker = _mission_worker()
    except Exception as exc:
        print(f"{C_RED}[✖] Mission queue unavailable: {exc}{C_RESET}", file=sys.stderr)
        return 1

    if sub == "list":
        tasks = [
            {
                "id": t.id,
                "state": t.state,
                "goal": t.spec.goal,
                "target_file": t.spec.target_file,
                "attempts": t.attempts,
            }
            for t in worker.list_tasks()
        ]
        payload: Dict[str, Any] = {"count": len(tasks), "tasks": tasks}
    elif sub == "status":
        payload = dict(worker.status())
    elif sub == "enqueue":
        tail = rest[1:]
        target = "core/operator/example.py"
        if "--target" in tail:
            pos = tail.index("--target")
            if pos + 1 < len(tail):
                target = tail[pos + 1]
            tail = [*tail[:pos], *tail[pos + 2:]]
        goal = " ".join(tail).strip()
        if not goal:
            print("usage: azark mission enqueue [--target <path>] <goal>", file=sys.stderr)
            return 2
        from core.operator.mission_runner import MissionSpec

        record = worker.enqueue(MissionSpec(goal=goal, target_file=target))
        payload = {"id": record.id, "state": record.state, "goal": record.spec.goal, "target_file": record.spec.target_file}
    else:
        print(f"Unknown mission subcommand: {sub}", file=sys.stderr)
        return 2

    if json_mode:
        print(json.dumps(payload, indent=2, default=str))
    elif sub == "list":
        if not payload["tasks"]:
            print("No queued missions.")
        for task in payload["tasks"]:
            print(f"• {task['id']} [{task['state']}] {task['goal']} -> {task['target_file']}")
    else:
        print(json.dumps(payload, indent=2, default=str))
    return 0


def _nightly_preview(sleep_gate: Any = None) -> Dict[str, Any]:
    gate = sleep_gate
    if gate is None:
        from core.evolution.sleep_gate import SleepGate

        gate = SleepGate()
    decision = gate.evaluate()
    enabled = str(os.getenv("AZARK_NIGHTLY_EVOLUTION_ENABLED") or "").strip().lower() in {"1", "true", "yes", "on"}
    return {
        "dry_run": True,
        "enabled": enabled,
        "mode": "dry_run",
        "sleep_gate": {
            "ready": True,
            "allowed": bool(getattr(decision, "allowed", False)),
            "reasons": list(getattr(decision, "reasons", []) or []),
        },
    }


def cmd_nightly(args: List[str], *, sleep_gate: Any = None) -> int:
    json_mode = "--json" in args
    dry_run = "--dry-run" in args
    payload = _nightly_preview(sleep_gate)
    if json_mode:
        print(json.dumps(payload, indent=2, default=str))
    else:
        gate = payload["sleep_gate"]
        print(f"\n{C_BOLD}=== AZARK NIGHTLY (dry-run) ==={C_RESET}")
        print(f"• Enabled (env): {payload['enabled']}  Mode: {payload['mode']}")
        print(f"• SleepGate allowed: {gate['allowed']}")
        for reason in gate["reasons"]:
            print(f"  - {reason}")
        print()
    if not dry_run and not payload["enabled"]:
        print("Refusing to execute nightly evolution: set AZARK_NIGHTLY_EVOLUTION_ENABLED=1 (or use --dry-run).", file=sys.stderr)
        return 2
    return 0


def _default_skill_registry():
    from core.skills.loader import get_default_skill_registry

    return get_default_skill_registry()


def cmd_skills(args: List[str]) -> int:
    json_mode = "--json" in args
    rest = [a for a in args if a != "--json"]
    sub = rest[0].lower() if rest else "list"
    registry = _default_skill_registry()

    if sub == "list":
        skills = [
            {
                "name": s.name,
                "phase": getattr(s, "phase", "general"),
                "conflict_group": getattr(s, "conflict_group", ""),
                "priority": s.priority,
                "tiers": list(s.tiers),
            }
            for s in registry.list_skills()
        ]
        payload: Dict[str, Any] = {"count": len(skills), "max_active": 3, "skills": skills}
    elif sub == "compile":
        from core.skills.skill_compiler import SkillRouter

        query = " ".join(rest[1:]).strip()
        compiled = SkillRouter(registry, max_active=3).compile(query)
        payload = {
            "cache_key": compiled.cache_key,
            "skill_names": list(compiled.skill_names),
            "dropped_skills": list(compiled.dropped_skills),
            "max_active": compiled.max_active,
            "prompt_preview": compiled.prompt[:800],
        }
    else:
        print(f"Unknown skills subcommand: {sub}", file=sys.stderr)
        return 2

    if json_mode:
        print(json.dumps(payload, indent=2, default=str))
    elif sub == "list":
        for skill in payload["skills"]:
            print(f"• {skill['name']} [phase={skill['phase']} group={skill['conflict_group'] or '-'} priority={skill['priority']}]")
    else:
        print(f"Compiled meta-skill: {payload['skill_names']} cache={payload['cache_key'][:16]}…")
    return 0


def cmd_memory(args: List[str]) -> int:
    json_mode = "--json" in args
    try:
        defense = _v2_defense_status()
        living = ((defense.get("defenses") or {}).get("living_memory") or {})
    except Exception as exc:
        living = {"error": str(exc)}
    payload = {
        "living_memory": living,
        "bitemporal_enabled": bool(living.get("bitemporal_enabled", True)) if isinstance(living, dict) else True,
        "amemguard_enabled": True,
        "retrieval_acl_enabled": True,
    }
    if json_mode:
        print(json.dumps(payload, indent=2, default=str))
    else:
        print(f"Living memory: {payload}")
    return 0


def build_code_command(project_dir: Optional[str] = None) -> List[str]:
    project = str(Path(project_dir).expanduser().resolve()) if project_dir else str(Path.cwd())
    compose_file = BACKEND_DIR / "docker-compose.yml"
    try:
        compose_text = compose_file.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        compose_text = ""
    if shutil.which("docker") and "azark-code:" in compose_text:
        return ["docker", "compose", "-f", str(compose_file), "run", "--rm", "azark-code", project]
    opencode_bin = shutil.which("opencode")
    if opencode_bin:
        return [opencode_bin, project]
    return ["opencode", project]


def cmd_code(args: List[str]) -> int:
    positional = [a for a in args if not a.startswith("-")]
    project_dir = positional[0] if positional else None
    argv = build_code_command(project_dir)
    if "--dry-run" in args or "--print-command" in args or "--json" in args:
        if "--json" in args:
            print(json.dumps({"command": argv}, indent=2))
        else:
            print(" ".join(shlex.quote(part) for part in argv))
        return 0
    binary = argv[0]
    if shutil.which(binary) is None and not Path(binary).exists():
        print(f"{C_RED}[✖] AZARK Code launcher not found ({binary}). Install Docker or the opencode TUI.{C_RESET}", file=sys.stderr)
        return 127
    result = _run_process(argv, timeout=None)
    return int(getattr(result, "returncode", 1) or 0)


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


# ---------------------------------------------------------------------------
# v4.0 subsystem wiring: mode / perception / acie / gpu / distillation /
# voice / completion. Backend calls go through _api_request and host probes
# through _safe_run / _probe_http so offline tests can mock every seam.
# ---------------------------------------------------------------------------
ALL_SUBCOMMANDS = (
    "up",
    "down",
    "stop",
    "restart",
    "status",
    "health",
    "logs",
    "approvals",
    "approve",
    "reject",
    "tasks",
    "boost",
    "net",
    "ci",
    "doctor",
    "defense",
    "mission",
    "nightly",
    "skills",
    "memory",
    "code",
    "mode",
    "perception",
    "acie",
    "gpu",
    "distillation",
    "voice",
    "completion",
    "route",
    "cli",
    "autonomous",
    "hw",
)


def _has_api_key() -> bool:
    return bool(
        os.getenv("AZARK_ADMIN_KEY")
        or os.getenv("AZARK_API_KEY")
        or os.getenv("AZARK_VIEWER_KEY")
    )


def _api_error_exit_code(exc: Exception) -> int:
    text = str(exc)
    lowered = text.lower()
    if any(token in text for token in ("401", "403")) or "unauthorized" in lowered or "forbidden" in lowered:
        return EXIT_AUTH_DENIED
    if "unreachable" in lowered or "connection" in lowered or "timed out" in lowered or "urlopen error" in lowered:
        return EXIT_UNREACHABLE
    return EXIT_RUNTIME_ERROR


def _parse_env_file(path: Optional[Path] = None) -> Dict[str, str]:
    target = Path(path) if path is not None else ENV_FILE
    values: Dict[str, str] = {}
    try:
        if target.is_file():
            for raw_line in target.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                values[key.strip()] = val.strip().strip('"').strip("'")
    except OSError:
        pass
    return values


def _inference_mode_payload(env_file: Optional[Path] = None) -> Dict[str, Any]:
    file_values = _parse_env_file(env_file)
    mode = (
        file_values.get("AZARK_INFERENCE_MODE")
        or os.getenv("AZARK_INFERENCE_MODE")
        or "local_only"
    ).strip().lower()
    if mode not in {"local_only", "explicit_cloud_allowed"}:
        mode = "local_only"
    raw_enabled = (
        file_values.get("AZARK_EXTERNAL_INFERENCE_ENABLED")
        or os.getenv("AZARK_EXTERNAL_INFERENCE_ENABLED")
        or "false"
    ).strip().lower()
    external = raw_enabled in {"1", "true", "yes", "on"}
    return {
        "mode": mode,
        "external_enabled": external,
        "AZARK_INFERENCE_MODE": mode,
        "AZARK_EXTERNAL_INFERENCE_ENABLED": "true" if external else "false",
    }


def _write_env_updates(updates: Dict[str, str], env_file: Optional[Path] = None) -> Path:
    target = Path(env_file) if env_file is not None else ENV_FILE
    try:
        lines = (
            target.read_text(encoding="utf-8", errors="ignore").splitlines()
            if target.is_file()
            else []
        )
    except OSError:
        lines = []
    seen: Set[str] = set()
    out_lines: List[str] = []
    for raw_line in lines:
        stripped = raw_line.strip()
        key = stripped.partition("=")[0].strip() if "=" in stripped and not stripped.startswith("#") else ""
        if key and key in updates:
            out_lines.append(f"{key}={updates[key]}")
            seen.add(key)
        else:
            out_lines.append(raw_line)
    for key, value in updates.items():
        if key not in seen:
            out_lines.append(f"{key}={value}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    if os.name != "nt":
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    return target


def cmd_mode(args: List[str], *, env_file: Optional[Path] = None) -> int:
    json_mode = "--json" in args
    rest = [a for a in args if a != "--json"]
    sub = rest[0].lower() if rest else "status"
    if sub in ("local", "cloud"):
        updates = (
            {"AZARK_INFERENCE_MODE": "local_only", "AZARK_EXTERNAL_INFERENCE_ENABLED": "false"}
            if sub == "local"
            else {
                "AZARK_INFERENCE_MODE": "explicit_cloud_allowed",
                "AZARK_EXTERNAL_INFERENCE_ENABLED": "true",
            }
        )
        try:
            _write_env_updates(updates, env_file)
        except OSError as exc:
            print(f"{C_RED}[✖] Could not update env file: {exc}{C_RESET}", file=sys.stderr)
            return EXIT_RUNTIME_ERROR
        for key, value in updates.items():
            os.environ[key] = value
        payload = _inference_mode_payload(env_file)
    elif sub == "status":
        payload = _inference_mode_payload(env_file)
    else:
        print("usage: azark mode [status|local|cloud] [--json]", file=sys.stderr)
        return EXIT_USAGE
    if json_mode:
        print(json.dumps(payload, indent=2))
    else:
        print(f"Inference mode: {payload['mode']} (external_enabled={payload['external_enabled']})")
    return EXIT_OK


def cmd_perception(args: List[str]) -> int:
    json_mode = "--json" in args
    rest = [a for a in args if a != "--json"]
    sub = rest[0].lower() if rest else "status"
    if not _has_api_key():
        print(
            f"{C_RED}[✖] Refusing perception call: no AZARK API key configured "
            f"(fail-closed). Set a key in the backend env file.{C_RESET}",
            file=sys.stderr,
        )
        return EXIT_AUTH_DENIED
    try:
        if sub == "status":
            payload = _api_request("GET", "/api/v1/perception/status")
        elif sub == "kill-switch":
            tail = [a.lower() for a in rest[1:]]
            if not tail or tail[0] not in ("on", "off"):
                print("usage: azark perception kill-switch <on|off>", file=sys.stderr)
                return EXIT_USAGE
            engage = tail[0] == "on"
            payload = _api_request(
                "POST",
                "/api/v1/perception/kill-switch",
                {"engage": engage, "reason": f"azark cli kill-switch {'on' if engage else 'off'}"},
            )
        elif sub == "audit":
            limit = 50
            if "--limit" in rest:
                pos = rest.index("--limit")
                if pos + 1 >= len(rest):
                    print("usage: azark perception audit --limit <N>", file=sys.stderr)
                    return EXIT_USAGE
                try:
                    limit = int(rest[pos + 1])
                except ValueError:
                    print("--limit must be an integer", file=sys.stderr)
                    return EXIT_USAGE
                if not 1 <= limit <= 200:
                    print("--limit must be between 1 and 200", file=sys.stderr)
                    return EXIT_USAGE
            payload = _api_request("GET", f"/api/v1/perception/audit?limit={limit}")
        else:
            print("usage: azark perception [status|kill-switch <on|off>|audit [--limit N]] [--json]", file=sys.stderr)
            return EXIT_USAGE
    except RuntimeError as exc:
        print(f"{C_RED}[✖] {exc}{C_RESET}", file=sys.stderr)
        return _api_error_exit_code(exc)
    if json_mode or sub == "audit":
        print(json.dumps(payload, indent=2, default=str))
    elif sub == "kill-switch":
        print(f"{C_GREEN}[✓] Perception kill-switch updated.{C_RESET}")
        print(json.dumps(payload, indent=2, default=str))
    else:
        print(json.dumps(payload, indent=2, default=str))
    return EXIT_OK


def _grant_file_arg(rest: Sequence[str]) -> Optional[str]:
    for idx, token in enumerate(rest):
        if token == "--grant-file" and idx + 1 < len(rest):
            return rest[idx + 1]
        if token.startswith("--grant-file="):
            return token.partition("=")[2]
    return None


def cmd_acie(args: List[str]) -> int:
    json_mode = "--json" in args
    rest = [a for a in args if a != "--json"]
    sub = rest[0].lower() if rest else "status"
    if not _has_api_key():
        print(
            f"{C_RED}[✖] Refusing ACIE call: no AZARK API key configured (fail-closed).{C_RESET}",
            file=sys.stderr,
        )
        return EXIT_AUTH_DENIED
    try:
        if sub == "status":
            payload = _api_request("GET", "/api/v1/acie/status")
        elif sub == "proposals":
            path = "/api/v1/acie/proposals"
            if "--status" in rest:
                pos = rest.index("--status")
                if pos + 1 >= len(rest):
                    print("usage: azark acie proposals [--status <value>]", file=sys.stderr)
                    return EXIT_USAGE
                path = f"{path}?status={urllib.parse.quote(rest[pos + 1])}"
            payload = _api_request("GET", path)
        elif sub in ("promote", "revoke"):
            positional = [a for a in rest[1:] if not a.startswith("--")]
            grant_file = _grant_file_arg(rest[1:])
            if not positional or not grant_file:
                print(
                    f"usage: azark acie {sub} <proposal_id> --grant-file <path>",
                    file=sys.stderr,
                )
                return EXIT_USAGE
            proposal_id = positional[0]
            try:
                loaded = json.loads(Path(grant_file).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                print(f"{C_RED}[✖] Could not read FounderGate grant file: {exc}{C_RESET}", file=sys.stderr)
                return EXIT_USAGE
            if not isinstance(loaded, dict):
                print("FounderGate grant file must contain a JSON object.", file=sys.stderr)
                return EXIT_USAGE
            artifact = (
                loaded.get("founder_artifact")
                or loaded.get("founder_approval")
                or loaded
            )
            payload = _api_request(
                "POST",
                f"/api/v1/acie/proposals/{urllib.parse.quote(proposal_id)}/{sub}",
                {
                    "founder_artifact": artifact,
                    "owner_approved": False,
                    "reason": f"azark cli acie {sub} {proposal_id}",
                },
            )
        else:
            print(
                "usage: azark acie [status|proposals [--status S]|promote <id> --grant-file <path>|revoke <id> --grant-file <path>] [--json]",
                file=sys.stderr,
            )
            return EXIT_USAGE
    except RuntimeError as exc:
        print(f"{C_RED}[✖] {exc}{C_RESET}", file=sys.stderr)
        return _api_error_exit_code(exc)
    if json_mode:
        print(json.dumps(payload, indent=2, default=str))
    elif sub in ("promote", "revoke"):
        print(f"{C_GREEN}[✓] ACIE proposal {sub}d via FounderGate grant.{C_RESET}")
        print(json.dumps(payload, indent=2, default=str))
    else:
        print(json.dumps(payload, indent=2, default=str))
    return EXIT_OK


def _env_int(name: str, default: int) -> int:
    try:
        return int(str(os.getenv(name, "")).strip())
    except ValueError:
        return default


def collect_gpu_payload() -> Dict[str, Any]:
    governor_payload: Dict[str, Any]
    try:
        from core.llm.gpu_arbiter import get_gpu_governor

        governor_payload = dict(get_gpu_governor().snapshot())
    except Exception as exc:
        governor_payload = {"available": False, "error": str(exc)}
    gpu = _gpu_payload()
    temp_c: Optional[float] = None
    util_pct: Optional[float] = None
    tele = _safe_run(
        [
            "nvidia-smi",
            "--query-gpu=temperature.gpu,utilization.gpu",
            "--format=csv,noheader,nounits",
        ],
        timeout=5,
    )
    tele_out = (getattr(tele, "stdout", "") or "").strip()
    if getattr(tele, "returncode", 1) == 0 and tele_out:
        parts = [p.strip() for p in tele_out.splitlines()[0].split(",")]
        try:
            if len(parts) >= 2:
                temp_match = re.search(r"-?\d+(?:\.\d+)?", parts[0])
                util_match = re.search(r"-?\d+(?:\.\d+)?", parts[1])
                if temp_match and util_match:
                    temp_c = float(temp_match.group(0))
                    util_pct = float(util_match.group(0))
        except ValueError:
            temp_c, util_pct = None, None
    free_ram = _free_ram_bytes()
    ram_mib = (free_ram // (1024 * 1024)) if free_ram is not None else None
    budget = _env_int("AZARK_VRAM_BUDGET_MIB", 3800)
    min_ram = _env_int("AZARK_MIN_FREE_RAM_MIB", 2560)
    max_temp = _env_int("AZARK_MAX_GPU_TEMP_C", 70)
    used = gpu.get("used_mib")
    return {
        "governor": governor_payload,
        "gpu": gpu,
        "gpu_temp_c": temp_c,
        "gpu_util_pct": util_pct,
        "ram_available_mib": ram_mib,
        "guardrails": {
            "AZARK_VRAM_BUDGET_MIB": budget,
            "AZARK_MIN_FREE_RAM_MIB": min_ram,
            "AZARK_MAX_GPU_TEMP_C": max_temp,
        },
        "checks": {
            "vram_within_budget": (used <= budget) if isinstance(used, int) else None,
            "ram_sufficient": (ram_mib >= min_ram) if ram_mib is not None else None,
            "temp_within_limit": (temp_c <= max_temp) if temp_c is not None else None,
        },
    }


def cmd_gpu(args: List[str]) -> int:
    json_mode = "--json" in args
    rest = [a for a in args if a != "--json"]
    sub = rest[0].lower() if rest else "status"
    if sub != "status":
        print("usage: azark gpu [status] [--json]", file=sys.stderr)
        return EXIT_USAGE
    payload = collect_gpu_payload()
    if json_mode:
        print(json.dumps(payload, indent=2, default=str))
    else:
        gpu = payload.get("gpu") or {}
        print(f"• {C_BOLD}GPU:{C_RESET} {gpu.get('raw') or 'Unavailable'}")
        print(f"• {C_BOLD}GPU temp/util:{C_RESET} {payload.get('gpu_temp_c')}C / {payload.get('gpu_util_pct')}%")
        print(f"• {C_BOLD}Available RAM:{C_RESET} {payload.get('ram_available_mib')} MiB")
        print(f"• {C_BOLD}Guardrails:{C_RESET} {payload.get('guardrails')}")
        print(f"• {C_BOLD}Checks:{C_RESET} {payload.get('checks')}")
        print(f"• {C_BOLD}Governor:{C_RESET} {payload.get('governor')}")
    return EXIT_OK


def cmd_distillation(args: List[str]) -> int:
    json_mode = "--json" in args
    rest = [a for a in args if a != "--json"]
    sub = rest[0].lower() if rest else "status"
    if sub != "status":
        print("usage: azark distillation [status] [--json]", file=sys.stderr)
        return EXIT_USAGE
    try:
        payload = _api_request("GET", "/api/v1/distillation/training/runs")
    except RuntimeError as exc:
        print(f"{C_RED}[✖] {exc}{C_RESET}", file=sys.stderr)
        return _api_error_exit_code(exc)
    if json_mode:
        print(json.dumps(payload, indent=2, default=str))
    else:
        runs = payload.get("runs") or []
        print(f"• {C_BOLD}Active student:{C_RESET} {payload.get('active_student')}")
        print(f"• {C_BOLD}Baseline model:{C_RESET} {payload.get('baseline_model')}")
        print(f"• {C_BOLD}Training runs:{C_RESET} {len(runs) if isinstance(runs, list) else runs}")
        print(json.dumps(payload, indent=2, default=str))
    return EXIT_OK


def collect_voice_payload() -> Dict[str, Any]:
    stt_model = (os.getenv("AZARK_STT_MODEL") or "Systran/faster-whisper-small").strip()
    tts_model = (
        os.getenv("AZARK_TTS_MODEL") or "speaches-ai/Kokoro-82M-v1.0-ONNX-fp16"
    ).strip()
    return {
        "container": "azark_speaches",
        "state": _docker_container_health("azark_speaches"),
        "reachable_18000": bool(_is_port_open("127.0.0.1", 18000)),
        "stt_model": stt_model,
        "tts_model": tts_model,
        "tts_voice": (os.getenv("AZARK_TTS_VOICE") or "af_heart").strip(),
        "onnx_configured": "onnx" in tts_model.lower(),
    }


def cmd_voice(args: List[str]) -> int:
    json_mode = "--json" in args
    rest = [a for a in args if a != "--json"]
    sub = rest[0].lower() if rest else "status"
    if sub == "status":
        payload = collect_voice_payload()
        if json_mode:
            print(json.dumps(payload, indent=2))
        else:
            print(f"• {C_BOLD}azark_speaches:{C_RESET} {payload['state']} (18000 open={payload['reachable_18000']})")
            print(f"• {C_BOLD}STT model:{C_RESET} {payload['stt_model']}")
            print(f"• {C_BOLD}TTS model (ONNX):{C_RESET} {payload['tts_model']} configured={payload['onnx_configured']}")
        return EXIT_OK
    if sub in ("start", "stop"):
        if not shutil.which("docker"):
            print(
                f"{C_RED}[✖] Docker CLI unavailable; cannot {sub} azark_speaches. "
                f"Install Docker, then run `azark voice {sub}`.{C_RESET}",
                file=sys.stderr,
            )
            return EXIT_UNREACHABLE
        action = "start" if sub == "start" else "stop"
        result = _safe_run(["docker", action, "azark_speaches"], timeout=30)
        code = EXIT_OK if getattr(result, "returncode", 1) == 0 else EXIT_RUNTIME_ERROR
        payload = {**collect_voice_payload(), "action": action, "exit_code": code}
        if json_mode:
            print(json.dumps(payload, indent=2))
        elif code == 0:
            print(f"{C_GREEN}[✓] Voice container {action} requested (azark_speaches).{C_RESET}")
        else:
            print(f"{C_RED}[✖] docker {action} failed for azark_speaches.{C_RESET}", file=sys.stderr)
        return code
    print("usage: azark voice [status|start|stop] [--json]", file=sys.stderr)
    return EXIT_USAGE


def _completion_bash() -> str:
    commands = " ".join(ALL_SUBCOMMANDS)
    return (
        "# azark bash completion (generated by `azark completion bash`)\n"
        "_azark_completions() {\n"
        "  local cur prev\n"
        "  cur=\"${COMP_WORDS[COMP_CWORD]}\"\n"
        "  prev=\"${COMP_WORDS[COMP_CWORD-1]}\"\n"
        f"  local commands=\"{commands}\"\n"
        "  local flags=\"--json --minimal --full --core --no-docker --with-ollama --no-wait --keep-db --battery-save --resume --autostart --raw --dry-run --quick --help\"\n"
        "  if [ \"$COMP_CWORD\" -eq 1 ]; then\n"
        "    COMPREPLY=( $(compgen -W \"$commands\" -- \"$cur\") )\n"
        "    return 0\n"
        "  fi\n"
        "  case \"$prev\" in\n"
        "    completion) COMPREPLY=( $(compgen -W \"bash zsh\" -- \"$cur\") ); return 0 ;;\n"
        "    mode) COMPREPLY=( $(compgen -W \"status local cloud\" -- \"$cur\") ); return 0 ;;\n"
        "    perception) COMPREPLY=( $(compgen -W \"status kill-switch audit on off\" -- \"$cur\") ); return 0 ;;\n"
        "    acie) COMPREPLY=( $(compgen -W \"status proposals promote revoke\" -- \"$cur\") ); return 0 ;;\n"
        "    voice) COMPREPLY=( $(compgen -W \"status start stop\" -- \"$cur\") ); return 0 ;;\n"
        "  esac\n"
        "  COMPREPLY=( $(compgen -W \"$flags\" -- \"$cur\") )\n"
        "}\n"
        "complete -F _azark_completions azark\n"
    )


def _completion_zsh() -> str:
    commands = " ".join(ALL_SUBCOMMANDS)
    return (
        "#compdef azark\n"
        "# azark zsh completion (generated by `azark completion zsh`)\n"
        "_azark() {\n"
        f"  local -a commands=({commands})\n"
        "  local -a flags=(--json --minimal --full --core --no-docker --with-ollama --with-voice --no-wait --keep-db --battery-save --resume --autostart --raw --dry-run --quick --help)\n"
        "  _arguments '1:command:->cmd' '*::arg:->args'\n"
        "  case $state in\n"
        "    cmd) _values 'azark command' $commands ;;\n"
        "    args)\n"
        "      case ${words[1]} in\n"
        "        completion) _values 'shell' bash zsh ;;\n"
        "        mode) _values 'mode' status local cloud ;;\n"
        "        perception) _values 'perception action' status kill-switch audit on off ;;\n"
        "        acie) _values 'acie action' status proposals promote revoke ;;\n"
        "        voice) _values 'voice action' status start stop ;;\n"
        "        *) _values 'flag' $flags ;;\n"
        "      esac ;;\n"
        "  esac\n"
        "}\n"
        "_azark \"$@\"\n"
    )


def cmd_completion(args: List[str]) -> int:
    positional = [a.lower() for a in args if not a.startswith("-")]
    shell = positional[0] if positional else ""
    if shell == "bash":
        sys.stdout.write(_completion_bash())
        return EXIT_OK
    if shell == "zsh":
        sys.stdout.write(_completion_zsh())
        return EXIT_OK
    print("usage: azark completion <bash|zsh>", file=sys.stderr)
    return EXIT_USAGE


def _backend_online() -> bool:
    headers = _backend_auth_headers()
    ok, _, _ = _probe_http("http://127.0.0.1:8000/health", timeout=1.5, headers=headers)
    if ok:
        return True
    ok, _, _ = _probe_http(
        "http://127.0.0.1:8000/api/v1/overview", timeout=1.5, headers=headers
    )
    if ok:
        return True
    return bool(_is_port_open("127.0.0.1", 8000))


def ensure_backend_for_interactive(args: Sequence[str]) -> Optional[int]:
    """Offline REPL/one-shot guard.

    Returns ``None`` when the session may proceed, otherwise the process
    exit code to use (``4`` backend unreachable, or the ``up`` failure
    code). With ``--autostart`` the core stack is brought up first.
    """
    if _backend_online():
        return None
    if "--autostart" in args:
        opts = parse_up_args([a for a in args if a != "--autostart"])
        code = lifecycle_up(
            background=True,
            profile=str(opts.get("profile") or "core"),
            no_docker=bool(opts.get("no_docker")),
            with_ollama=bool(opts.get("with_ollama")),
                with_voice=bool(opts.get("with_voice")),
            no_wait=bool(opts.get("no_wait")),
        )
        if code != 0:
            return code
        if _backend_online():
            return None
    print(
        f"{C_YELLOW}[AZARK] Backend is offline (127.0.0.1:8000 unreachable). "
        f"Run `azark up` first, or re-run with `azark --autostart ...` "
        f"to start the core stack on demand.{C_RESET}",
        file=sys.stderr,
    )
    return EXIT_UNREACHABLE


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


def _ensure_docker_infra(services: Optional[Sequence[str]] = None) -> None:
    """Ensures core local Docker infrastructure containers are running without conflicting on port 8000."""
    all_ports = (
        ("postgres", 15432),
        ("qdrant", 16333),
        ("neo4j", 17687),
        ("speaches", 18000),
    )
    if services is None:
        required_ports = all_ports
    else:
        wanted = set(services)
        required_ports = tuple(pair for pair in all_ports if pair[0] in wanted)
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


def run_fullstack_stack(
    background: bool = False,
    profile: str = "core",
    no_docker: bool = False,
    with_ollama: bool = False,
    with_voice: bool = False,
    no_wait: bool = False,
    json_mode: bool = False,
) -> int:
    """Starts Docker DBs/Voice, Backend (8000), Frontend (3000), and optional Kiwix (8090) with real HTTP readiness."""
    try:
        spec = resolve_stack_profile(profile, no_docker=no_docker)
    except ValueError as exc:
        print(f"{C_RED}[✖] {exc}{C_RESET}", file=sys.stderr)
        return EXIT_USAGE
    want_frontend = bool(spec.get("frontend", True))
    if no_docker:
        pass
    elif spec["name"] == "minimal":
        _ensure_docker_infra(["postgres"])
    else:
        _ensure_docker_infra()
    if with_ollama:
        ensure_ollama_on_demand()
    if with_voice and not no_docker:
        # Optional eager voice wake (best-effort; lazy wake is the default).
        _safe_run(["docker", "start", "azark_speaches"], timeout=30)

    back_already, _, _ = _probe_http("http://127.0.0.1:8000/api/v1/overview", timeout=1.5, headers=_backend_auth_headers())
    front_already = True
    if want_frontend:
        front_already, _, _ = _probe_http("http://127.0.0.1:3000/", timeout=2.0)
    if back_already and front_already:
        if json_mode:
            print(json.dumps({"profile": spec["name"], "started": True, "already_running": True}, indent=2))
        else:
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
    if spec["name"] == "full" and kiwix_lib.exists() and kiwix_bin:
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
    if want_frontend and not npm_bin:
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

    front_proc = None
    if want_frontend:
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
            "frontend": front_proc.pid if front_proc else None,
            "kiwix": kiwix_proc.pid if kiwix_proc else None,
        }
    )

    if no_wait:
        if json_mode:
            print(json.dumps({"profile": spec["name"], "started": True, "no_wait": True}, indent=2))
        else:
            print(f"{C_GREEN}[✓] AZARK {spec['name']} stack launch requested (readiness wait skipped).{C_RESET}")
        return 0

    deadline = time.time() + 45.0
    back_ready = False
    front_ready = not want_frontend
    back_status = "starting"
    front_status = "starting"

    while time.time() < deadline:
        if back_proc.poll() is not None:
            back_status = f"exited({back_proc.returncode})"
            break
        if front_proc is not None and front_proc.poll() is not None:
            front_status = f"exited({front_proc.returncode})"
            break

        if not back_ready and _is_port_open("127.0.0.1", 8000):
            ok, code, err = _probe_http("http://127.0.0.1:8000/api/v1/overview", timeout=2.0, headers=_backend_auth_headers())
            back_ready = ok
            back_status = f"HTTP {code}" if code else err

        if want_frontend and not front_ready and _is_port_open("127.0.0.1", 3000):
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

    if json_mode:
        print(
            json.dumps(
                {
                    "profile": spec["name"],
                    "started": True,
                    "backend": back_status,
                    "frontend": front_status if want_frontend else "skipped",
                },
                indent=2,
            )
        )
    else:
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
        front_poll = front_proc.poll() if front_proc is not None else None
        if back_proc.poll() is not None or front_poll is not None:
            print(f"{C_RED}[!] A core service exited unexpectedly (backend={back_proc.poll()}, frontend={front_poll}). Cleaning up...{C_RESET}")
            _stop_stack_detailed(include_docker=False)
            return 1
        time.sleep(1.0)


_CLEAN_REPLY_FALLBACK = (
    "I received your request, but no readable reply text was returned. "
    "Use `route <prompt>` (or `--raw <prompt>`) to inspect the raw routing payload."
)


def _extract_human_reply(output: Any) -> str:
    """Extract a clean human reply; never dump internal routing JSON by default."""
    if output is None:
        return _CLEAN_REPLY_FALLBACK
    if isinstance(output, str):
        return output.strip() or _CLEAN_REPLY_FALLBACK
    if isinstance(output, dict):
        for key in ("response", "summary", "message", "text", "content", "answer"):
            value = output.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, dict):
                nested = _extract_human_reply(value)
                if nested != _CLEAN_REPLY_FALLBACK:
                    return nested
        nested_output = output.get("output")
        if isinstance(nested_output, (str, dict)):
            nested = _extract_human_reply(nested_output)
            if nested != _CLEAN_REPLY_FALLBACK:
                return nested
        results = output.get("results")
        if isinstance(results, list) and results:
            nested = _extract_human_reply(results[0])
            if nested != _CLEAN_REPLY_FALLBACK:
                return nested
        error = output.get("error")
        if error:
            return f"Error: {error}"
        return _CLEAN_REPLY_FALLBACK
    if isinstance(output, list) and output:
        return _extract_human_reply(output[0])
    text = str(output).strip()
    return text or _CLEAN_REPLY_FALLBACK


def _iter_closables(root: Any, *, max_depth: int = 3) -> List[Any]:
    """Collect close/aclose/shutdown callables reachable from a gateway graph."""
    seen: Set[int] = set()
    stack: List[Tuple[Any, int]] = [(root, 0)]
    closables: List[Any] = []
    while stack:
        obj, depth = stack.pop()
        if id(obj) in seen or depth > max_depth:
            continue
        seen.add(id(obj))
        if obj is None or isinstance(obj, (str, bytes, int, float, bool, Path, type)):
            continue
        for name in ("close", "aclose", "shutdown", "disconnect", "terminate"):
            attr = getattr(obj, name, None)
            if callable(attr):
                closables.append(attr)
                break
        if depth >= max_depth:
            continue
        children: List[Any] = []
        if isinstance(obj, dict):
            children = list(obj.values())
        elif isinstance(obj, (list, tuple, set, frozenset)):
            children = list(obj)
        else:
            try:
                children = list(vars(obj).values())  # type: ignore[arg-type]
            except TypeError:
                children = []
        for child in reversed(children):
            stack.append((child, depth + 1))
    return closables


async def _close_async_resources(root: Any) -> None:
    """Close subprocess transports/clients while the loop is still running.

    Closing transports first prevents ``BaseSubprocessTransport.__del__``
    from touching an already-closed event loop during interpreter shutdown.
    """
    if root is None:
        return
    for close in _iter_closables(root):
        try:
            result = close()
            if inspect.isawaitable(result):
                await asyncio.wait_for(result, timeout=2.0)
        except Exception:
            continue


async def _run_cli_coro(coro: Any, cli_obj: Any = None) -> None:
    """Run a CLI coroutine, cancel stragglers, then close transports cleanly."""
    try:
        await coro
    finally:
        current = asyncio.current_task()
        pending = [t for t in asyncio.all_tasks() if t is not current and not t.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        root = getattr(cli_obj, "gateway", cli_obj) if cli_obj is not None else None
        await _close_async_resources(root)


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
                "doctor",
                "defense",
                "mission",
                "nightly",
                "skills",
                "memory",
                "code",
                "mode",
                "perception",
                "acie",
                "gpu",
                "distillation",
                "voice",
                "completion",
                "route ",
                "--raw ",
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

    async def execute_instruction(self, instruction: str, *, raw: bool = False) -> None:
        """Sends instruction through NexusGateway and renders a clean reply.

        ``raw=True`` (REPL ``route <prompt>`` / ``--raw <prompt>``) prints the
        full routing payload as JSON for inspection; the default conversational
        path never dumps internal routing structures.
        """
        if instruction.startswith("/op "):
            await self.execute_operator_task(instruction[4:].strip())
            return

        start_time = time.time()
        normalized = self._normalize_prompt(instruction)
        try:
            res = await self.gateway.submit(normalized, context_data={"client": "azark_cli"})
            duration = time.time() - start_time

            if raw:
                print(json.dumps(res, indent=2, default=str))
                return

            print(f"\n{C_CYAN}{C_BOLD}--- AZARK HERMES CORE RESPONSE ---{C_RESET}")
            results = res.get("results", []) if isinstance(res, dict) else []
            if results:
                first_res = results[0]
                output = first_res.get("output", {}) if isinstance(first_res, dict) else first_res
                print(_extract_human_reply(output))
            else:
                print(_extract_human_reply(res))

            print(f"{C_CYAN}-----------------------------------{C_RESET}")
            print(f"{C_GRAY}Execution completed in {duration:.2f}s | Status: {res.get('status') if isinstance(res, dict) else 'unknown'}{C_RESET}\n")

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

                if cmd_lower == "route":
                    raw_prompt = prompt_line[len(parts[0]):].strip()
                    if not raw_prompt:
                        print("Usage: route <prompt>  (inspect raw RAHC routing JSON)")
                        continue
                    await self.execute_instruction(raw_prompt, raw=True)
                    continue

                if cmd_lower == "--raw":
                    raw_prompt = prompt_line[len(parts[0]):].strip()
                    if not raw_prompt:
                        print("Usage: --raw <prompt>  (inspect raw RAHC routing JSON)")
                        continue
                    await self.execute_instruction(raw_prompt, raw=True)
                    continue

                if cmd_lower in ("up", "serve", "start"):
                    up_opts = parse_up_args(parts[1:])
                    if up_opts.get("resume"):
                        lifecycle_resume()
                    else:
                        lifecycle_up(
                            background=True,
                            profile=str(up_opts.get("profile") or "core"),
                            no_docker=bool(up_opts.get("no_docker")),
                            with_ollama=bool(up_opts.get("with_ollama")),
                            with_voice=bool(up_opts.get("with_voice")),
                            no_wait=bool(up_opts.get("no_wait")),
                            json_mode=bool(up_opts.get("json_mode")),
                        )
                    continue

                if cmd_lower in ("down", "stop"):
                    down_opts = parse_down_args(parts[1:])
                    if down_opts.get("battery_save"):
                        lifecycle_battery_save()
                    else:
                        lifecycle_down(
                            include_docker=True,
                            keep_db=bool(down_opts.get("keep_db")),
                            json_mode=bool(down_opts.get("json_mode")),
                        )
                    continue

                if cmd_lower == "restart":
                    restart_opts = parse_up_args(parts[1:])
                    lifecycle_restart(
                        background=True,
                        profile=str(restart_opts.get("profile") or "core"),
                        no_docker=bool(restart_opts.get("no_docker")),
                        no_wait=bool(restart_opts.get("no_wait")),
                        json_mode=bool(restart_opts.get("json_mode")),
                    )
                    continue

                if cmd_lower == "doctor":
                    payload = collect_doctor_payload()
                    if "--json" in parts:
                        print(json.dumps(payload, indent=2, default=str))
                    else:
                        print_doctor_payload(payload)
                    continue

                if cmd_lower == "defense":
                    cmd_defense(parts[1:])
                    continue

                if cmd_lower == "mission":
                    cmd_mission(parts[1:])
                    continue

                if cmd_lower == "nightly":
                    cmd_nightly(parts[1:])
                    continue

                if cmd_lower == "skills":
                    cmd_skills(parts[1:])
                    continue

                if cmd_lower == "memory":
                    cmd_memory(parts[1:])
                    continue

                if cmd_lower == "code":
                    cmd_code(parts[1:])
                    continue

                if cmd_lower == "mode":
                    cmd_mode(parts[1:])
                    continue

                if cmd_lower == "perception":
                    cmd_perception(parts[1:])
                    continue

                if cmd_lower == "acie":
                    cmd_acie(parts[1:])
                    continue

                if cmd_lower == "gpu":
                    cmd_gpu(parts[1:])
                    continue

                if cmd_lower == "distillation":
                    cmd_distillation(parts[1:])
                    continue

                if cmd_lower == "voice":
                    cmd_voice(parts[1:])
                    continue

                if cmd_lower == "completion":
                    cmd_completion(parts[1:])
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
                        "  doctor [--json]            Host diagnostics (bwrap/Ollama/pins/disk/RAM)\n"
                        "  defense [status|mcp-pins|repin <server> <tool>]\n"
                        "  mission [list|status|enqueue]  Durable mission queue\n"
                        "  nightly [--dry-run] [--json]   SleepGate nightly preview\n"
                        "  skills [list|compile] | memory status\n"
                        "  code [--dry-run]           Open AZARK Code TUI container\n"
                        "  mode|perception|acie|gpu|distillation|voice|completion  Subsystem control\n"
                        "  route <prompt> | --raw <p> Inspect raw RAHC routing JSON\n"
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
        "Usage: azark [command] [options]\n"
        "100% on-demand: the stack starts only via `azark up` (never at boot).\n"
        "Exit codes: 0 ok, 1 runtime error, 2 usage, 3 auth/policy denied, 4 backend unreachable.\n\n"
        "Service & Diagnostics:\n"
        "  up [-d] [--minimal|--full] [--no-docker] [--with-ollama] [--with-voice] [--no-wait] [--json]\n"
        "                             On-demand stack (core default backend+worker+frontend+DBs;\n"
        "                             minimal=postgres+backend; full=+kiwix/speaches/n8n)\n"
        "  down | stop [--keep-db] [--battery-save] [--json]\n"
        "                             Zero-footprint stop (services + Docker unless --keep-db)\n"
        "  restart [-d]               Restart all AZARK stack services\n"
        "  status [--json]            Services, Docker, ports 8000/3000/8090, Ollama, RAM/VRAM, mode\n"
        "  health                     Live system telemetry from /api/v1/overview\n"
        "  logs [target] [-f] [-n N]  View or stream logs (backend | frontend | kiwix | all)\n\n"
        "Subsystem Control:\n"
        "  mode [status|local|cloud] [--json]  Inference mode in .env (local_only vs explicit cloud)\n"
        "  perception [status|kill-switch <on|off>|audit [--limit N]] [--json]\n"
        "  acie [status|proposals [--status S]|promote <id> --grant-file <path>|revoke <id> --grant-file <path>] [--json]\n"
        "  gpu [status] [--json]      UnifiedGPUGovernor + VRAM/temp/RAM guardrails\n"
        "  distillation [status] [--json]  Distillation lifecycle (training runs)\n"
        "  voice [status|start|stop] [--json]  azark_speaches container + ONNX voice config\n"
        "  completion <bash|zsh>      Print shell completion script\n\n"
        "Operator & Security Control:\n"
        "  approvals                  List pending PolicyGate HITL approval requests\n"
        "  approve <id> [reason]      Approve a pending PolicyGate request\n"
        "  reject <id> [reason]       Reject a pending PolicyGate request\n"
        "  tasks                      List recent RoadMapOperator tasks\n"
        "  boost <task_id>            Escalate a task to Operator Boost (Qwen3.8-27B)\n"
        "  net [status|<prof>|reset]  Inspect or override Sentinel network egress profile\n"
        "  ci [--quick] [--no-push]   Run Sentinel CI verification gate\n"
        "  doctor [--json]            Diagnostics: bwrap, Ollama 4GB env/model, MCP pins, Tailscale, disk/RAM\n"
        "  defense [status|mcp-pins|repin <server> <tool> --yes [--digest <sha256>]] [--json]\n"
        "  mission [list|status|enqueue [--target <path>] <goal>] [--json]\n"
        "  nightly [--dry-run] [--json] SleepGate-gated nightly evolution preview/execution guard\n"
        "  skills [list|compile <query>] [--json]  Meta-Skill router (max 3 active, conflict groups)\n"
        "  memory [status] [--json]   Bi-temporal living memory + retrieval ACL status\n"
        "  code [--dry-run]           Open/connect AZARK Code TUI container\n"
        "  down --battery-save        Pause heavy services + Docker DBs (systemd-aware)\n"
        "  up --resume                Resume heavy services + Docker DBs after battery-save\n\n"
        "Interactive / One-Shot AI:\n"
        "  azark [--autostart]        Start interactive Hermes & Operator REPL\n"
        "  azark \"<instruction>\" [--autostart]  One-shot instruction (clean reply)\n"
        "  azark route <prompt>       Execute and print raw RAHC routing JSON\n"
        "  azark --raw \"<instruction>\" Execute and print raw RAHC routing JSON\n"
        "  exit | quit                Exit immediately\n"
        "Offline note: with the backend stopped, REPL/one-shot exits 4 with a\n"
        "hint unless --autostart brings the core stack up first.\n"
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
        opts = parse_up_args(args[1:])
        if opts.get("resume"):
            sys.exit(lifecycle_resume())
        try:
            code = lifecycle_up(
                background=bool(opts.get("background")),
                profile=str(opts.get("profile") or "core"),
                no_docker=bool(opts.get("no_docker")),
                with_ollama=bool(opts.get("with_ollama")),
                with_voice=bool(opts.get("with_voice")),
                no_wait=bool(opts.get("no_wait")),
                json_mode=bool(opts.get("json_mode")),
            )
        except ValueError as exc:
            print(f"{exc}", file=sys.stderr)
            code = EXIT_USAGE
        sys.exit(code)

    if cmd == "battery-save":
        sys.exit(lifecycle_battery_save())

    if cmd == "resume":
        sys.exit(lifecycle_resume())

    if cmd in ("down", "stop"):
        down_opts = parse_down_args(args[1:])
        if down_opts.get("battery_save"):
            sys.exit(lifecycle_battery_save())
        sys.exit(
            lifecycle_down(
                include_docker=True,
                keep_db=bool(down_opts.get("keep_db")),
                json_mode=bool(down_opts.get("json_mode")),
            )
        )

    if cmd in ("restart",):
        opts = parse_up_args(args[1:])
        try:
            code = lifecycle_restart(
                background=bool(opts.get("background")),
                profile=str(opts.get("profile") or "core"),
                no_docker=bool(opts.get("no_docker")),
                no_wait=bool(opts.get("no_wait")),
                json_mode=bool(opts.get("json_mode")),
            )
        except ValueError as exc:
            print(f"{exc}", file=sys.stderr)
            code = EXIT_USAGE
        sys.exit(code)

    if cmd == "status":
        payload = collect_status_payload()
        if "--json" in args[1:]:
            print(json.dumps(payload, indent=2, default=str))
        else:
            print_status_payload(payload)
        sys.exit(0)

    if cmd == "doctor":
        payload = collect_doctor_payload()
        if "--json" in args[1:]:
            print(json.dumps(payload, indent=2, default=str))
        else:
            print_doctor_payload(payload)
        sys.exit(1 if payload.get("overall") == "FAIL" else 0)

    if cmd == "defense":
        sys.exit(cmd_defense(args[1:]))

    if cmd == "mission":
        sys.exit(cmd_mission(args[1:]))

    if cmd == "nightly":
        sys.exit(cmd_nightly(args[1:]))

    if cmd == "skills":
        sys.exit(cmd_skills(args[1:]))

    if cmd == "memory":
        sys.exit(cmd_memory(args[1:]))

    if cmd == "code":
        sys.exit(cmd_code(args[1:]))

    if cmd == "mode":
        sys.exit(cmd_mode(args[1:]))

    if cmd == "perception":
        sys.exit(cmd_perception(args[1:]))

    if cmd == "acie":
        sys.exit(cmd_acie(args[1:]))

    if cmd == "gpu":
        sys.exit(cmd_gpu(args[1:]))

    if cmd == "distillation":
        sys.exit(cmd_distillation(args[1:]))

    if cmd == "voice":
        sys.exit(cmd_voice(args[1:]))

    if cmd == "completion":
        sys.exit(cmd_completion(args[1:]))

    if cmd == "route":
        prompt = " ".join(args[1:]).strip()
        if not prompt:
            print("Usage: azark route <prompt>", file=sys.stderr)
            sys.exit(2)
        args = ["--raw", prompt]
        cmd = "--raw"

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

    # Offline-aware guard: REPL / one-shot need a live backend. Fail clean
    # with exit 4 (or autostart the core stack) instead of a raw traceback.
    guard_code = ensure_backend_for_interactive(args)
    if guard_code is not None:
        sys.exit(guard_code)

    cli = AzarkCLI()
    try:
        if not args or cmd == "cli" or args == ["--autostart"]:
            asyncio.run(_run_cli_coro(cli.repl(), cli))
        else:
            raw_mode = "--raw" in args
            instruction = " ".join(a for a in args if a not in ("--raw", "--autostart"))
            asyncio.run(_run_cli_coro(cli.execute_instruction(instruction, raw=raw_mode), cli))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass


if __name__ == "__main__":
    main()
