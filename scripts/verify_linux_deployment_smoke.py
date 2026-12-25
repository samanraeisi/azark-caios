#!/usr/bin/env python3
"""Opt-in Linux deployment smoke verification for AZARK CAIOS (Audit P2 #10).

Runs a structured, fail-closed checklist against the *live* local stack:

  1. stack startup + API health + unauthenticated fail-closed check
  2. BFF owner auth lifecycle on an ISOLATED temp owner store
     (setup -> session -> protected route -> logout -> revoked)
  3. model/route contract (overview contract + Ollama state, no cloud keys)
  4. memory persistence across re-instantiation (isolated SQLite file)
  5. real hardened sandbox probe (WorkspaceMountGuard + bubblewrap)
  6. approval-gated mission dry-run + FounderGate enforcement + rollback
     on an isolated temporary git repository
  7. clean shutdown verification (only with ``--shutdown``)

Safety invariants:
  * Nothing is enabled for boot autostart; the stack is started/stopped
    only via the on-demand ``azark up`` / ``azark down`` commands.
  * Real owner credentials and ``.env`` secrets are never printed, logged,
    or written to the report. Report output is recursively redacted.
  * All scratch state (auth store, memory DB, mission repo, security DB)
    lives under one temporary directory that is removed in ``finally``.

Usage:
  verify_linux_deployment_smoke.py [--shutdown] [--skip-start]
      [--startup-timeout-s N] [--json] [--output PATH]
Exit code: 0 when no stage FAILs (SKIPPED allowed), 1 otherwise.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib
import json
import os
import re
import secrets
import signal
import socket
import string
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend" / "azark_backend"
FRONTEND_DIR = REPO_ROOT / "frontend" / "azark_frontend"
CLI_PATH = BACKEND_DIR / "azark_cli.py"
VENV_PYTHON = BACKEND_DIR / ".venv" / "bin" / "python"
BACKEND_ENV_FILE = BACKEND_DIR / ".env"

PASS = "PASS"
FAIL = "FAIL"
SKIPPED = "SKIPPED"

STAGE_STARTUP = "stack_startup"
STAGE_BFF_AUTH = "bff_owner_auth"
STAGE_MODEL_ROUTE = "model_route_contract"
STAGE_MEMORY = "memory_persistence"
STAGE_SANDBOX = "sandbox_isolation"
STAGE_MISSION = "mission_foundergate_dry_run"
STAGE_SHUTDOWN = "clean_shutdown"

_SENSITIVE_KEY_RE = re.compile(
    r"(key|token|secret|passphrase|password|cookie|authorization|credential)",
    re.IGNORECASE,
)
_SECRET_VALUE_RES = (
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"ghp_[A-Za-z0-9]{8,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{8,}"),
)


def redact_text(text: Any) -> str:
    """Scrub paths and token-shaped values from free-form evidence text."""
    out = str(text)
    for secret_path in (str(REPO_ROOT), str(Path.home())):
        if secret_path and secret_path != "/":
            out = out.replace(secret_path, "<repo>")
    for pattern in _SECRET_VALUE_RES:
        out = pattern.sub("<redacted>", out)
    return out[:500]


def redact(obj: Any) -> Any:
    """Recursively redact sensitive keys/values for safe report emission.

    Only string values under sensitive-looking keys are masked; booleans,
    counts, and ``None`` are preserved so evidence stays informative.
    """
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for key, value in obj.items():
            key_text = str(key)
            if _SENSITIVE_KEY_RE.search(key_text) and isinstance(value, str) and value:
                out[key_text] = "<redacted>"
            else:
                out[key_text] = redact(value)
        return out
    if isinstance(obj, (list, tuple)):
        return [redact(value) for value in obj]
    if isinstance(obj, str):
        return redact_text(obj)
    return obj


def http_request(
    method: str,
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    json_body: Optional[Dict[str, Any]] = None,
    timeout: float = 5.0,
) -> Dict[str, Any]:
    """JSON HTTP helper returning status/headers/body; never raises on HTTP errors."""
    body_bytes: Optional[bytes] = None
    req_headers = {"Accept": "application/json", **(headers or {})}
    if json_body is not None:
        req_headers["Content-Type"] = "application/json"
        body_bytes = json.dumps(json_body).encode("utf-8")
    req = urllib.request.Request(url, data=body_bytes, headers=req_headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return {
                "status": int(getattr(resp, "status", 200)),
                "headers": {str(k).lower(): str(v) for k, v in resp.headers.items()},
                "set_cookie": list(resp.headers.get_all("Set-Cookie") or []),
                "body": raw,
            }
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read()
        except Exception:
            raw = b""
        hdrs = {}
        try:
            hdrs = {str(k).lower(): str(v) for k, v in exc.headers.items()}
        except Exception:
            hdrs = {}
        return {"status": int(exc.code), "headers": hdrs, "set_cookie": [], "body": raw}
    except Exception as exc:  # connection failures are evidence, not crashes
        return {
            "status": 0,
            "headers": {},
            "set_cookie": [],
            "body": b"",
            "error": f"{type(exc).__name__}: {exc}",
        }


def parse_json_body(resp: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        parsed = json.loads((resp.get("body") or b"").decode("utf-8", errors="replace"))
        return parsed if isinstance(parsed, dict) else None
    except (ValueError, UnicodeDecodeError):
        return None


def run_process(
    argv: List[str],
    *,
    timeout: float = 120.0,
    cwd: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
) -> subprocess.CompletedProcess:
    """Subprocess seam (mockable in offline tests). Never uses a shell."""
    return subprocess.run(
        list(argv),
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=cwd,
        env=env,
        shell=False,
        check=False,
    )


def spawn_process(
    argv: List[str],
    *,
    cwd: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
) -> subprocess.Popen:
    """Spawn a detached child-process group (mockable seam for the BFF server)."""
    return subprocess.Popen(
        list(argv),
        cwd=cwd,
        env=env,
        shell=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def terminate_process(proc: subprocess.Popen) -> None:
    try:
        if proc.poll() is not None:
            return
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass


def port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            return sock.connect_ex((host, port)) == 0
    except OSError:
        return False


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def load_env_values(path: Path = BACKEND_ENV_FILE) -> Dict[str, str]:
    """Load .env values into memory only (never printed by this script)."""
    values: Dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return values
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        values[key.strip()] = val.strip().strip('"').strip("'")
    return values


def backend_api_key(env_values: Dict[str, str]) -> str:
    for name in ("AZARK_VIEWER_KEY", "AZARK_API_KEY", "AZARK_ADMIN_KEY"):
        value = (env_values.get(name) or "").strip()
        if value:
            return value
    return ""


@dataclass
class StageResult:
    name: str
    status: str
    elapsed_ms: int
    evidence: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return redact(
            {
                "name": self.name,
                "status": self.status,
                "elapsed_ms": self.elapsed_ms,
                "evidence": self.evidence,
                "error": self.error,
            }
        )


@dataclass
class SmokeContext:
    tmp_root: Path
    backend_base: str = "http://127.0.0.1:8000"
    frontend_base: str = "http://127.0.0.1:3000"
    skip_start: bool = False
    shutdown: bool = False
    startup_timeout_s: float = 180.0
    poll_interval_s: float = 0.5
    _env_values: Optional[Dict[str, str]] = None

    def env_values(self) -> Dict[str, str]:
        if self._env_values is None:
            self._env_values = load_env_values()
        return self._env_values

    def ensure_backend_path(self) -> None:
        backend = str(BACKEND_DIR)
        if backend not in sys.path:
            sys.path.insert(0, backend)


def _timed(name: str) -> Callable[[Callable[[SmokeContext], StageResult]], Callable[[SmokeContext], StageResult]]:
    def decorator(fn: Callable[[SmokeContext], StageResult]) -> Callable[[SmokeContext], StageResult]:
        def wrapper(ctx: SmokeContext) -> StageResult:
            start = time.monotonic()
            try:
                result = fn(ctx)
            except Exception as exc:  # fail-closed: any unexpected error is a FAIL
                result = StageResult(
                    name=name, status=FAIL, elapsed_ms=0, error=redact_text(f"{type(exc).__name__}: {exc}")
                )
            result.elapsed_ms = int((time.monotonic() - start) * 1000)
            result.evidence = redact(result.evidence)
            if result.error:
                result.error = redact_text(result.error)
            return result

        wrapper.__name__ = fn.__name__
        return wrapper

    return decorator


# ---------------------------------------------------------------------------
# Stage 1: stack startup + health + unauthenticated fail-closed
# ---------------------------------------------------------------------------


@_timed(STAGE_STARTUP)
def stage_stack_startup(ctx: SmokeContext) -> StageResult:
    evidence: Dict[str, Any] = {"start_requested": not ctx.skip_start}
    if not ctx.skip_start:
        res = run_process(
            [str(VENV_PYTHON), str(CLI_PATH), "up", "--no-wait"], timeout=300.0
        )
        evidence["up_returncode"] = int(getattr(res, "returncode", 1))

    key = backend_api_key(ctx.env_values())
    auth_headers = {"X-AZARK-API-KEY": key} if key else {}
    deadline = time.monotonic() + max(1.0, float(ctx.startup_timeout_s))
    backend_status = 0
    backend_overview_status = 0
    backend_ok = False
    backend_probe = "health"
    frontend_status = 0
    while True:
        backend_status = int(
            http_request("GET", f"{ctx.backend_base}/health", timeout=3.0).get("status", 0)
        )
        backend_ok = backend_status == 200
        backend_probe = "health"
        if not backend_ok and key:
            # Some deployments expose no /health route (404 while the API is
            # live); fall back to the authenticated overview contract.
            backend_overview_status = int(
                http_request(
                    "GET", f"{ctx.backend_base}/api/v1/overview", headers=auth_headers, timeout=3.0
                ).get("status", 0)
            )
            backend_ok = backend_overview_status == 200
            backend_probe = "overview_with_key"
        if frontend_status == 0:
            frontend_status = int(
                http_request("GET", f"{ctx.frontend_base}/", timeout=3.0).get("status", 0)
            )
        if (backend_ok and frontend_status > 0) or time.monotonic() >= deadline:
            break
        time.sleep(ctx.poll_interval_s)

    unauth = http_request("GET", f"{ctx.backend_base}/api/v1/overview", timeout=5.0)
    unauth_status = int(unauth.get("status", 0))
    evidence.update(
        {
            "backend_probe": backend_probe,
            "backend_health_status": backend_status,
            "backend_overview_status": backend_overview_status,
            "frontend_status": frontend_status,
            "unauth_overview_status": unauth_status,
            "api_key_configured": bool(key),
        }
    )
    ok = backend_ok and frontend_status > 0 and unauth_status in (401, 403)
    return StageResult(
        name=STAGE_STARTUP,
        status=PASS if ok else FAIL,
        elapsed_ms=0,
        evidence=evidence,
        error=None if ok else "backend/frontend health or unauthenticated fail-closed check failed",
    )


# ---------------------------------------------------------------------------
# Stage 2: BFF owner auth lifecycle on an isolated temp owner store
# ---------------------------------------------------------------------------

_OWNER_ENV_KEYS = (
    "AZARK_OWNER_PRINCIPAL_ID",
    "AZARK_OWNER_PASSPHRASE",
    "AZARK_BFF_SESSION_SECRET",
)
_BFF_COOKIE_NAME = "azark_operator_session"
_BANNED_PASSPHRASE_WORDS = (
    "replace", "placeholder", "change-me", "changeme", "example", "sample",
    "dev", "development", "test", "password",
)


def generate_passphrase() -> str:
    """Generate a policy-compliant throwaway passphrase (never printed)."""
    alphabet = string.ascii_letters + string.digits + "!#$%&*+-_=?"
    for _ in range(200):
        candidate = "".join(secrets.choice(alphabet) for _ in range(28))
        lowered = candidate.lower()
        if len(set(candidate)) < 10:
            continue
        if any(word in lowered for word in _BANNED_PASSPHRASE_WORDS):
            continue
        sequential = False
        for start in range(len(candidate) - 5):
            diffs = [
                ord(candidate[start + i + 1]) - ord(candidate[start + i]) for i in range(5)
            ]
            if all(d == 1 for d in diffs) or all(d == -1 for d in diffs):
                sequential = True
                break
        if sequential:
            continue
        return candidate
    raise RuntimeError("could not generate a policy-compliant smoke passphrase")


def _extract_session_cookie(resp: Dict[str, Any]) -> str:
    for header_value in resp.get("set_cookie") or []:
        first = str(header_value).split(";", 1)[0].strip()
        if first.startswith(f"{_BFF_COOKIE_NAME}="):
            return first
    return ""


@_timed(STAGE_BFF_AUTH)
def stage_bff_auth(ctx: SmokeContext) -> StageResult:
    npm = os.environ.get("npm", "") or _which("npm")
    if not npm:
        return StageResult(STAGE_BFF_AUTH, FAIL, 0, {"npm_found": False}, "npm not found in PATH")
    auth_tmp = ctx.tmp_root / "bff-auth"
    auth_tmp.mkdir(parents=True, exist_ok=True)
    store_path = auth_tmp / "owner_auth.json"
    revocation_dir = auth_tmp / "revocations"
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    child_env = {k: v for k, v in os.environ.items() if k not in _OWNER_ENV_KEYS}
    child_env.update(
        {
            "AZARK_OWNER_AUTH_FILE": str(store_path),
            "AZARK_BFF_SESSION_REVOCATION_DIR": str(revocation_dir),
            "AZARK_ALLOWED_ORIGINS": base,
        }
    )
    evidence: Dict[str, Any] = {"isolated_store": True, "port": port}
    proc = spawn_process(
        [npm, "run", "dev", "--", "-H", "127.0.0.1", "-p", str(port)],
        cwd=str(FRONTEND_DIR),
        env=child_env,
    )
    origin = {"Origin": base}
    csrf = {"x-azark-requested-with": "AzarkStudioBFF"}
    try:
        # Wait until the dev server answers (any HTTP status means it is up).
        deadline = time.monotonic() + 120.0
        up_status = 0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            up_status = int(
                http_request("GET", f"{base}/api/auth/session", headers=origin, timeout=5.0).get(
                    "status", 0
                )
            )
            if up_status > 0:
                break
            time.sleep(ctx.poll_interval_s)
        evidence["server_ready_status"] = up_status
        if up_status == 0:
            return StageResult(
                STAGE_BFF_AUTH, FAIL, 0, evidence, "isolated BFF dev server did not respond"
            )
        evidence["unauth_before_setup_status"] = up_status

        passphrase = generate_passphrase()
        setup = http_request(
            "POST",
            f"{base}/api/auth/setup",
            headers={**origin, **csrf},
            json_body={
                "principalId": "smokeowner1",
                "passphrase": passphrase,
                "confirmPassphrase": passphrase,
            },
            timeout=15.0,
        )
        evidence["setup_status"] = int(setup.get("status", 0))
        cookie = _extract_session_cookie(setup)
        evidence["setup_cookie_issued"] = bool(cookie)
        if evidence["setup_status"] != 201 or not cookie:
            return StageResult(STAGE_BFF_AUTH, FAIL, 0, evidence, "isolated owner setup failed")

        session = http_request(
            "GET", f"{base}/api/auth/session", headers={**origin, "Cookie": cookie}, timeout=10.0
        )
        session_body = parse_json_body(session) or {}
        evidence["session_status"] = int(session.get("status", 0))
        evidence["session_authenticated"] = session_body.get("authenticated") is True

        protected = http_request(
            "GET",
            f"{base}/api/overview",
            headers={**origin, **csrf, "Cookie": cookie},
            timeout=15.0,
        )
        evidence["protected_route_status"] = int(protected.get("status", 0))

        logout = http_request(
            "POST",
            f"{base}/api/auth/logout",
            headers={**origin, **csrf, "Cookie": cookie},
            timeout=15.0,
        )
        evidence["logout_status"] = int(logout.get("status", 0))

        revoked = http_request(
            "GET", f"{base}/api/auth/session", headers={**origin, "Cookie": cookie}, timeout=10.0
        )
        evidence["revoked_session_status"] = int(revoked.get("status", 0))

        ok = (
            evidence["unauth_before_setup_status"] in (401, 503)
            and evidence["setup_status"] == 201
            and evidence["session_status"] == 200
            and evidence["session_authenticated"] is True
            and evidence["protected_route_status"] == 200
            and evidence["logout_status"] == 200
            and evidence["revoked_session_status"] == 401
        )
        return StageResult(
            STAGE_BFF_AUTH,
            PASS if ok else FAIL,
            0,
            evidence,
            None if ok else "isolated BFF owner lifecycle check failed",
        )
    finally:
        terminate_process(proc)


def _which(name: str) -> str:
    import shutil

    return shutil.which(name) or ""


# ---------------------------------------------------------------------------
# Stage 3: model / route contract
# ---------------------------------------------------------------------------


@_timed(STAGE_MODEL_ROUTE)
def stage_model_route(ctx: SmokeContext) -> StageResult:
    key = backend_api_key(ctx.env_values())
    headers = {"X-AZARK-API-KEY": key} if key else {}
    resp = http_request(
        "GET", f"{ctx.backend_base}/api/v1/overview", headers=headers, timeout=10.0
    )
    status = int(resp.get("status", 0))
    body = parse_json_body(resp) or {}
    ai_core = body.get("ai_core") if isinstance(body.get("ai_core"), dict) else None

    ollama_reachable = port_open("127.0.0.1", 11434, timeout=1.0)
    ollama_models: Optional[int] = None
    if ollama_reachable:
        tags = http_request("GET", "http://127.0.0.1:11434/api/tags", timeout=3.0)
        tags_body = parse_json_body(tags) or {}
        models = tags_body.get("models")
        ollama_models = len(models) if isinstance(models, list) else 0
        ollama_reachable = int(tags.get("status", 0)) == 200

    env_values = ctx.env_values()
    mode = (env_values.get("AZARK_INFERENCE_MODE") or "local_only").strip().lower()
    if mode not in {"local_only", "explicit_cloud_allowed"}:
        mode = "local_only"
    external_raw = (
        env_values.get("AZARK_EXTERNAL_INFERENCE_ENABLED") or "false"
    ).strip().lower()
    evidence: Dict[str, Any] = {
        "overview_status": status,
        "ai_core_present": ai_core is not None,
        "ai_core_state": str(ai_core.get("state")) if ai_core else None,
        "ollama_reachable": bool(ollama_reachable),
        "ollama_model_count": ollama_models,
        "ollama_state": "reachable" if ollama_reachable else "stopped",
        "inference_mode": mode,
        "external_inference_enabled": external_raw in {"1", "true", "yes", "on"},
    }
    ok = status == 200 and ai_core is not None
    return StageResult(
        STAGE_MODEL_ROUTE,
        PASS if ok else FAIL,
        0,
        evidence,
        None if ok else "backend overview/model-route contract unavailable",
    )


# ---------------------------------------------------------------------------
# Stage 4: memory persistence across re-instantiation (isolated SQLite)
# ---------------------------------------------------------------------------


@_timed(STAGE_MEMORY)
def stage_memory_persistence(ctx: SmokeContext) -> StageResult:
    ctx.ensure_backend_path()
    from core.memory.stores import SQLiteLongTermMemory

    mem_dir = ctx.tmp_root / "memory"
    mem_dir.mkdir(parents=True, exist_ok=True)
    db_path = mem_dir / "ltm.sqlite3"
    marker_key = f"azark-smoke-{uuid.uuid4().hex[:12]}"
    marker_value = f"smoke-marker-{uuid.uuid4().hex}"

    first = SQLiteLongTermMemory(str(db_path))
    try:
        first.store(marker_key, marker_value, {"smoke": True})
    finally:
        first.close()

    second = SQLiteLongTermMemory(str(db_path))
    try:
        rows = second.retrieve(marker_key, limit=5)
    finally:
        second.close()
    found = any(
        isinstance(row, dict)
        and row.get("key") == marker_key
        and marker_value in str(row.get("content", ""))
        for row in rows
    )
    evidence = {
        "persisted_across_reinstantiation": bool(found),
        "retrieved_count": len(rows),
        "store_under_tmp": True,
        "prefixed_record": True,
    }
    return StageResult(
        STAGE_MEMORY,
        PASS if found else FAIL,
        0,
        evidence,
        None if found else "isolated memory record not found after re-instantiation",
    )


# ---------------------------------------------------------------------------
# Stage 5: hardened sandbox creation + isolation probe
# ---------------------------------------------------------------------------


class _LocalProbeListener:
    """Ephemeral 127.0.0.1:0 TCP listener for proving real bwrap --unshare-net isolation."""

    def __init__(self) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name != "nt":
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self._sock.settimeout(0.2)
        self.host = "127.0.0.1"
        self.port = int(self._sock.getsockname()[1])
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._serve, name="azark-smoke-tcp-probe", daemon=True
        )

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.sendall(b"AZARK_HOST_LISTENER\n")
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def start(self) -> "_LocalProbeListener":
        self._thread.start()
        return self

    def close(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=1.0)

    def __enter__(self) -> "_LocalProbeListener":
        return self.start()

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        self.close()


def probe_tcp_host_reachable(host: str, port: int, timeout: float = 1.0) -> bool:
    """Pre-sandbox control check: confirm the host can reach its live listener."""
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            banner = sock.recv(64)
            return b"AZARK_HOST_LISTENER" in banner
    except OSError:
        return False


@_timed(STAGE_SANDBOX)
def stage_sandbox_isolation(ctx: SmokeContext) -> StageResult:
    ctx.ensure_backend_path()
    from core.agents.sandbox.hardening import SandboxPolicyError, WorkspaceMountGuard
    from core.security.sandbox import ExecutionSandbox

    ws = ctx.tmp_root / "sandbox-ws"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "probe.txt").write_text("probe\n", encoding="utf-8")

    guard = WorkspaceMountGuard(ws)
    guard_allowed = False
    guard_blocked = False
    try:
        guard.validate(str(ws / "probe.txt"))
        guard_allowed = True
    except SandboxPolicyError:
        guard_allowed = False
    try:
        guard.validate(str(ws / ".env"))
    except SandboxPolicyError:
        guard_blocked = True

    python_bin = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable
    with _LocalProbeListener() as listener:
        # Step A: pre-sandbox control check from host process outside bwrap.
        host_listener_reachable = bool(
            probe_tcp_host_reachable(listener.host, listener.port, timeout=1.0)
        )
        if not host_listener_reachable:
            evidence = {
                "guard_allowed_workspace_file": bool(guard_allowed),
                "guard_blocked_env": bool(guard_blocked),
                "sensitive_path_blocked": bool(guard_blocked),
                "bwrap_used": False,
                "bwrap_executed": False,
                "network_isolated": False,
                "unshare_net_flag": False,
                "unshare_net_present": False,
                "host_listener_port": listener.port,
                "host_listener_reachable": False,
                "secret_env_scrubbed": False,
                "run_returncode": None,
                "marker_seen": False,
                "network_probe_blocked": False,
            }
            return StageResult(
                STAGE_SANDBOX,
                FAIL,
                0,
                evidence,
                "pre-sandbox control check failed: live host TCP listener unreachable",
            )

        # Step B: probe live host listener + secret canary from inside real bwrap.
        probe_code = (
            "import os, socket; print('AZARK_SMOKE_OK');"
            "print('SECRET_LEAKED' if 'AZARK_SMOKE_SECRET' in os.environ else 'SECRET_SCRUBBED');"
            "s=socket.socket(socket.AF_INET, socket.SOCK_STREAM); s.settimeout(2);"
            f"rc=s.connect_ex(('127.0.0.1', {listener.port})); s.close();"
            "print('NET_BLOCKED' if rc != 0 else 'NET_OPEN')"
        )
        sandbox = ExecutionSandbox(
            ws, environ={"AZARK_SMOKE_SECRET": "smoke-value", "SMOKE_SAFE": "1"}
        )
        command = list(sandbox.build_command([python_bin, "-c", probe_code]))
        metadata = sandbox.last_command_metadata or {}
        scrubbed_env = sandbox.build_environment()
        bwrap_in_argv = bool(command) and Path(str(command[0])).name.lower() in {
            "bwrap",
            "bwrap.exe",
        }
        unshare_net_present = "--unshare-net" in command
        secret_env_present_before = "AZARK_SMOKE_SECRET" not in scrubbed_env

        if not bwrap_in_argv:
            evidence = {
                "guard_allowed_workspace_file": bool(guard_allowed),
                "guard_blocked_env": bool(guard_blocked),
                "sensitive_path_blocked": bool(guard_blocked),
                "bwrap_used": False,
                "bwrap_executed": False,
                "network_isolated": bool(metadata.get("network_isolated")),
                "unshare_net_flag": unshare_net_present,
                "unshare_net_present": unshare_net_present,
                "host_listener_port": listener.port,
                "host_listener_reachable": True,
                "secret_env_scrubbed": secret_env_present_before,
                "run_returncode": None,
                "marker_seen": False,
                "network_probe_blocked": False,
            }
            return StageResult(
                STAGE_SANDBOX,
                FAIL,
                0,
                evidence,
                "hardened sandbox did not execute via bubblewrap",
            )

        res = run_process(command, timeout=30.0, cwd=str(ws), env=scrubbed_env)

    stdout = getattr(res, "stdout", "") or ""
    returncode = int(getattr(res, "returncode", 1))
    marker_seen = "AZARK_SMOKE_OK" in stdout
    net_blocked = "NET_BLOCKED" in stdout and "NET_OPEN" not in stdout
    secret_scrubbed = secret_env_present_before and "SECRET_LEAKED" not in stdout
    bwrap_executed = bool(bwrap_in_argv and returncode == 0 and marker_seen)
    evidence = {
        "guard_allowed_workspace_file": bool(guard_allowed),
        "guard_blocked_env": bool(guard_blocked),
        "sensitive_path_blocked": bool(guard_blocked),
        "bwrap_used": bool(bwrap_in_argv),
        "bwrap_executed": bool(bwrap_executed),
        "network_isolated": bool(metadata.get("network_isolated")),
        "unshare_net_flag": bool(unshare_net_present),
        "unshare_net_present": bool(unshare_net_present),
        "host_listener_port": listener.port,
        "host_listener_reachable": bool(host_listener_reachable),
        "secret_env_scrubbed": bool(secret_scrubbed),
        "run_returncode": returncode,
        "marker_seen": bool(marker_seen),
        "network_probe_blocked": bool(net_blocked),
    }
    # Step C: strict fail-closed PASS condition.
    ok = (
        evidence["guard_allowed_workspace_file"] is True
        and evidence["sensitive_path_blocked"] is True
        and evidence["bwrap_executed"] is True
        and evidence["unshare_net_present"] is True
        and evidence["host_listener_reachable"] is True
        and evidence["network_probe_blocked"] is True
        and evidence["secret_env_scrubbed"] is True
        and evidence["marker_seen"] is True
        and evidence["run_returncode"] == 0
    )
    return StageResult(
        STAGE_SANDBOX,
        PASS if ok else FAIL,
        0,
        evidence,
        None if ok else "hardened sandbox isolation probe failed",
    )


# ---------------------------------------------------------------------------
# Stage 6: approval-gated mission dry-run + FounderGate + rollback (temp git)
# ---------------------------------------------------------------------------


def _git(repo: Path, *args: str, timeout: float = 30.0) -> subprocess.CompletedProcess:
    return run_process(["git", "-C", str(repo), *args], timeout=timeout)


@_timed(STAGE_MISSION)
def stage_mission_foundergate(ctx: SmokeContext) -> StageResult:
    ctx.ensure_backend_path()
    mission_runner_module = sys.modules.get("core.operator.mission_runner")
    if mission_runner_module is None:
        mission_runner_module = importlib.import_module("core.operator.mission_runner")
    AutonomousMissionRunner = mission_runner_module.AutonomousMissionRunner
    MissionSpec = mission_runner_module.MissionSpec
    from core.security.founder_gate import (
        FOUNDER_ID_ENV,
        FOUNDER_PUBLIC_KEY_ENV,
        FounderApprovalArtifact,
        founder_action_fingerprint,
    )
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    repo = ctx.tmp_root / "mission-repo"
    repo.mkdir(parents=True, exist_ok=True)
    target_rel = "core/operator/mission_runner.py"
    target = repo / target_rel
    target.parent.mkdir(parents=True, exist_ok=True)
    seed = b"VALUE = 1\n"
    target.write_bytes(seed)

    saved_env = {
        name: os.environ.get(name)
        for name in ("AZARK_SECURITY_STATE_DB", FOUNDER_ID_ENV, FOUNDER_PUBLIC_KEY_ENV)
    }
    original_datetime = mission_runner_module.datetime
    try:
        os.environ["AZARK_SECURITY_STATE_DB"] = str(ctx.tmp_root / "security-state.sqlite3")
        private_key = Ed25519PrivateKey.generate()
        pem_path = ctx.tmp_root / "founder-public.pem"
        pem_path.write_bytes(
            private_key.public_key().public_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        )
        os.environ[FOUNDER_PUBLIC_KEY_ENV] = str(pem_path)
        os.environ[FOUNDER_ID_ENV] = "smoke-founder"

        init_res = run_process(["git", "-C", str(repo), "init", "-b", "main"], timeout=30.0)
        if int(getattr(init_res, "returncode", 1)) != 0:
            return StageResult(
                STAGE_MISSION, FAIL, 0, {"git_init_returncode": int(getattr(init_res, "returncode", 1))},
                "temporary git repository init failed",
            )
        for cmd in (
            ["git", "-C", str(repo), "config", "user.email", "smoke@local"],
            ["git", "-C", str(repo), "config", "user.name", "AZARK Smoke"],
            ["git", "-C", str(repo), "add", target_rel],
            ["git", "-C", str(repo), "commit", "-m", "chore: seed smoke target"],
            ["git", "-C", str(repo), "checkout", "-b", "azark/mission-smoke"],
        ):
            res = run_process(cmd, timeout=30.0)
            if int(getattr(res, "returncode", 1)) != 0:
                return StageResult(
                    STAGE_MISSION, FAIL, 0, {"git_setup_failed_arg": cmd[-1]},
                    "temporary git repository setup failed",
                )

        fixed_now = datetime.now(timezone.utc)

        class FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_now if tz else fixed_now.replace(tzinfo=None)

        mission_runner_module.datetime = FixedDatetime
        mission_id = fixed_now.strftime("msn-%Y%m%d-%H%M%S")
        candidate = "VALUE = 2\n"
        arguments = {
            "file_path": target_rel,
            "operation": "mission_dry_run",
            "branch": "azark/mission-smoke",
            "task_id": mission_id,
            "candidate_sha256": hashlib.sha256(candidate.encode("utf-8")).hexdigest(),
        }
        unsigned = FounderApprovalArtifact(
            grant_id=uuid.uuid4(),
            founder_id="smoke-founder",
            action="mission_dry_run",
            target_scope=target_rel,
            action_fingerprint=founder_action_fingerprint("mission_dry_run", target_rel, arguments),
            manifest_hash=hashlib.sha256(candidate.encode("utf-8")).hexdigest(),
            issued_at=fixed_now,
            expires_at=fixed_now + timedelta(minutes=5),
            signature=base64.b64encode(b"placeholder").decode("ascii"),
        )
        approval = unsigned.model_copy(
            update={
                "signature": base64.b64encode(
                    private_key.sign(unsigned.signing_payload())
                ).decode("ascii")
            }
        )
        deadline = fixed_now + timedelta(minutes=10)

        def make_runner() -> Any:
            return AutonomousMissionRunner(
                repo_root=repo,
                backend_root=repo,
                lock_path=ctx.tmp_root / "mission.lock",
                llm_caller=lambda _model, _prompt: ("```python\nVALUE = 2\n```", 50.0),
                gpu_temp_override_c=55.0,
            )

        runner = make_runner()
        try:
            dry_report = runner.execute_mission(
                MissionSpec(
                    goal="Smoke dry-run update",
                    target_file=target_rel,
                    dry_run=True,
                    founder_approval=approval.model_dump(mode="json"),
                ),
                deadline,
            )
        finally:
            try:
                runner.gate.registry.close()
            except Exception:
                pass
        dry_ok = getattr(dry_report, "status", "") == "dry_run_passed"
        restored = target.read_bytes() == seed

        denied_runner = make_runner()
        try:
            denied_report = denied_runner.execute_mission(
                MissionSpec(goal="Smoke denied update", target_file=target_rel, dry_run=True),
                deadline,
            )
        finally:
            try:
                denied_runner.gate.registry.close()
            except Exception:
                pass
        denied_reason = str(getattr(denied_report, "reason", ""))
        denied_blocked = (
            getattr(denied_report, "status", "") == "blocked" and "Founder" in denied_reason
        )
        evidence = {
            "dry_run_status": str(getattr(dry_report, "status", "")),
            "rollback_restored_seed": bool(restored),
            "unapproved_status": str(getattr(denied_report, "status", "")),
            "unapproved_founder_blocked": bool(denied_blocked),
            "isolated_temp_repo": True,
            "isolated_security_db": True,
        }
        ok = dry_ok and restored and denied_blocked
        return StageResult(
            STAGE_MISSION,
            PASS if ok else FAIL,
            0,
            evidence,
            None if ok else "approval-gated mission dry-run/rollback check failed",
        )
    finally:
        mission_runner_module.datetime = original_datetime
        for name, old_value in saved_env.items():
            if old_value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old_value


# ---------------------------------------------------------------------------
# Stage 7: clean shutdown (only with --shutdown)
# ---------------------------------------------------------------------------


@_timed(STAGE_SHUTDOWN)
def stage_clean_shutdown(ctx: SmokeContext) -> StageResult:
    if not ctx.shutdown:
        return StageResult(
            STAGE_SHUTDOWN, SKIPPED, 0, {"shutdown_requested": False}, None
        )
    res = run_process([str(VENV_PYTHON), str(CLI_PATH), "down"], timeout=300.0)
    down_rc = int(getattr(res, "returncode", 1))
    deadline = time.monotonic() + 30.0
    ports_open: Dict[str, bool] = {}
    running_count: Optional[int] = None
    docker_status = 0
    while True:
        ports_open = {
            "8000": port_open("127.0.0.1", 8000),
            "3000": port_open("127.0.0.1", 3000),
        }
        docker_res = run_process(["docker", "ps", "--format", "{{.Names}}"], timeout=15.0)
        docker_status = int(getattr(docker_res, "returncode", 1))
        if docker_status == 0:
            names = [
                line.strip()
                for line in (getattr(docker_res, "stdout", "") or "").splitlines()
                if line.strip().startswith("azark")
            ]
            running_count = len(names)
        if (not any(ports_open.values()) and (docker_status != 0 or running_count == 0)) or (
            time.monotonic() >= deadline
        ):
            break
        time.sleep(ctx.poll_interval_s)
    evidence = {
        "down_returncode": down_rc,
        "ports_8000_open": ports_open.get("8000"),
        "ports_3000_open": ports_open.get("3000"),
        "docker_ps_status": docker_status,
        "running_azark_containers": running_count,
    }
    ok = (
        not any(ports_open.values())
        and (docker_status != 0 or running_count == 0)
    )
    return StageResult(
        STAGE_SHUTDOWN,
        PASS if ok else FAIL,
        0,
        evidence,
        None if ok else "AZARK processes/containers still running after down",
    )


STAGE_FUNCTIONS: List[Callable[[SmokeContext], StageResult]] = [
    stage_stack_startup,
    stage_bff_auth,
    stage_model_route,
    stage_memory_persistence,
    stage_sandbox_isolation,
    stage_mission_foundergate,
    stage_clean_shutdown,
]


def compute_overall(stages: List[StageResult]) -> str:
    return FAIL if any(s.status == FAIL for s in stages) else PASS


def build_report(stages: List[StageResult], started_at: str, finished_at: str) -> Dict[str, Any]:
    return redact(
        {
            "tool": "verify_linux_deployment_smoke",
            "overall": compute_overall(stages),
            "started_at": started_at,
            "finished_at": finished_at,
            "stages": [s.to_dict() for s in stages],
        }
    )


def run_smoke(
    *,
    skip_start: bool = False,
    shutdown: bool = False,
    startup_timeout_s: float = 180.0,
    poll_interval_s: float = 0.5,
    backend_base: str = "http://127.0.0.1:8000",
    frontend_base: str = "http://127.0.0.1:3000",
) -> Dict[str, Any]:
    started_at = datetime.now(timezone.utc).isoformat()
    stages: List[StageResult] = []
    with tempfile.TemporaryDirectory(prefix="azark-smoke-") as tmp:
        ctx = SmokeContext(
            tmp_root=Path(tmp),
            backend_base=backend_base,
            frontend_base=frontend_base,
            skip_start=skip_start,
            shutdown=shutdown,
            startup_timeout_s=startup_timeout_s,
            poll_interval_s=poll_interval_s,
        )
        for stage_fn in STAGE_FUNCTIONS:
            # Resolve by name at call time so tests can substitute stages.
            resolved = globals().get(stage_fn.__name__, stage_fn)
            stages.append(resolved(ctx))
    finished_at = datetime.now(timezone.utc).isoformat()
    return build_report(stages, started_at, finished_at)


def _print_human(report: Dict[str, Any]) -> None:
    print(f"AZARK deployment smoke: {report.get('overall')}")
    for stage in report.get("stages") or []:
        evidence = stage.get("evidence") or {}
        suffix = json.dumps(evidence, sort_keys=True, default=str)
        if len(suffix) > 600:
            suffix = suffix[:600] + "…"
        print(f"[{stage.get('status')}] {stage.get('name')} ({stage.get('elapsed_ms')}ms) {suffix}")
        if stage.get("error"):
            print(f"  error: {stage.get('error')}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Opt-in live Linux deployment smoke verification (fail-closed, redacted)."
    )
    parser.add_argument("--shutdown", action="store_true", help="Run `azark down` and verify zero footprint at the end.")
    parser.add_argument("--skip-start", action="store_true", help="Assume the stack is already running; do not run `azark up`.")
    parser.add_argument("--startup-timeout-s", type=float, default=180.0, help="Stage-1 readiness deadline in seconds.")
    parser.add_argument("--json", action="store_true", help="Print the machine-readable report as JSON.")
    parser.add_argument("--output", default="", help="Also write the redacted JSON report to this path.")
    args = parser.parse_args(argv)

    report = run_smoke(
        skip_start=bool(args.skip_start),
        shutdown=bool(args.shutdown),
        startup_timeout_s=float(args.startup_timeout_s),
    )
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        _print_human(report)
    return 0 if report.get("overall") == PASS else 1


if __name__ == "__main__":
    raise SystemExit(main())
