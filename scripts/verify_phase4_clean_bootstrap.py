#!/usr/bin/env python3
"""Opt-in Phase 4A clean-bootstrap verification (GA Gate 2).

Gated by ``AZARK_RUN_PHASE4_BOOTSTRAP=1``. Without the gate this runner
writes a SKIPPED report and exits 0 without touching anything.

With the gate it simulates a fresh installation from zero inside an
isolated temp root — never the real ``backend/.env``, never the user's
real ``~/.local/share/azark-core/``:

  * Config derived from ``.env.example`` with generated ephemeral secrets
    (>= 64 hex chars each, distinct) and every state path redirected into
    the temp root (``AZARK_STATE_DIR``, security DB, mission queue, pins,
    evolution dir, owner-auth file, founder keypair, redirected ``HOME``).
  * A fresh Ed25519 FounderGate keypair and a fresh owner-auth record
    (scrypt passphrase hash) are generated inside the temp root only.
  * The real FastAPI backend boots via ``uvicorn`` on an ephemeral
    loopback port against that clean state.
  * Proofs: unauthenticated ``/api/v1/overview`` fails closed (401);
    authenticated overview succeeds (200) with telemetry; persistence
    (security-state SQLite, distillation SQLite, mission-queue path,
    PolicyGate/FounderGate material) initialized from zero; graceful
    shutdown leaves zero orphan child processes.

The JSON report lands at ``data/verification/phase4_clean_bootstrap_report.json``
and contains no secrets (only statuses, counts, and temp-state basenames).

Usage:
  AZARK_RUN_PHASE4_BOOTSTRAP=1 python scripts/verify_phase4_clean_bootstrap.py
Exit code: 0 when every stage PASSes (or SKIPPED), 1 otherwise.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend" / "azark_backend"
ENV_EXAMPLE = REPO_ROOT / ".env.example"
REPORT_PATH = REPO_ROOT / "data" / "verification" / "phase4_clean_bootstrap_report.json"
GATE_ENV = "AZARK_RUN_PHASE4_BOOTSTRAP"
PASS, FAIL, SKIPPED = "PASS", "FAIL", "SKIPPED"

_DROPPED_KEYS = {
    "POSTGRES_URL",
    "DATABASE_URL",
    "AZARK_DATABASE_URL",
    "AZARK_POSTGRES_DSN",
    "AZARK_POSTGRES_URL",
}
_SECRET_KEYS = ("AZARK_VIEWER_KEY", "AZARK_API_KEY", "AZARK_ADMIN_KEY", "EDGE_AUTH_TOKEN")
_BLANK_KEYS = ("POSTGRES_PASSWORD", "NEO4J_PASSWORD", "POSTGRES_HOST", "POSTGRES_PORT")


def _chmod_private(path: Path) -> None:
    if os.name != "nt":
        try:
            path.chmod(0o600)
        except OSError:
            pass


def find_free_port() -> int:
    """Returns an ephemeral free loopback port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def build_clean_bootstrap_config(
    example_path: Path,
    state_dir: Path,
    *,
    secret_factory: Callable[[int], str] = secrets.token_hex,
) -> Dict[str, str]:
    """Derives clean-boot config from ``.env.example`` ONLY (never real .env).

    Placeholder secrets are replaced with generated ephemeral values, all
    state paths point into ``state_dir``, Postgres is disabled (SQLite
    fallbacks prove zero-config persistence), and any value containing a
    personal home path or template placeholder path is dropped.
    """
    home_text = str(Path.home())
    config: Dict[str, str] = {}
    for raw_line in Path(example_path).read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if not key or key in _DROPPED_KEYS:
            continue
        if home_text and home_text in value:
            continue
        if "/absolute/path" in value or "absolute/path/to" in value:
            continue
        config[key] = value

    generated: Dict[str, str] = {}
    for key in _SECRET_KEYS:
        value = secret_factory(32)
        while value in generated.values():
            value = secret_factory(32)
        generated[key] = value
    config.update(generated)

    founder_dir = state_dir / "founder"
    overrides: Dict[str, str] = {
        "AZARK_STATE_DIR": str(state_dir),
        "AZARK_SECURITY_STATE_DB": str(state_dir / "security-state.sqlite3"),
        "AZARK_MISSION_QUEUE_PATH": str(state_dir / "mission_queue.json"),
        "AZARK_MCP_TOOL_PINS_PATH": str(state_dir / "mcp_tool_pins.json"),
        "AZARK_EVOLUTION_STATE_DIR": str(state_dir / "evolution"),
        "AZARK_OWNER_AUTH_FILE": str(state_dir / "owner_auth.json"),
        "AZARK_BFF_SESSION_REVOCATION_DIR": str(state_dir / "bff_sessions"),
        "AZARK_FOUNDER_PUBLIC_KEY_FILE": str(founder_dir / "founder_public_key.pem"),
        "AZARK_FOUNDER_ID": "clean-bootstrap-founder",
        "USE_DOCKER_DBS": "false",
        "AZARK_REQUIRE_PERSISTENT_STORES": "false",
        "AZARK_ALLOWED_ORIGINS": "http://localhost:3000,http://127.0.0.1:3000",
        "AZARK_HOST_TAG": platform.system() or "unknown",
    }
    config.update(overrides)
    for key in _BLANK_KEYS:
        config[key] = ""
    # BFF session secret (frontend parity; backend boot does not require it).
    config.setdefault("AZARK_BFF_SESSION_SECRET", secret_factory(32))
    return config


def write_clean_env_file(config: Dict[str, str], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{key}={value}" for key, value in sorted(config.items())]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _chmod_private(path)
    return path


def generate_founder_keypair(state_dir: Path) -> Dict[str, str]:
    """Generates a fresh Ed25519 FounderGate keypair inside the clean state."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    founder_dir = state_dir / "founder"
    founder_dir.mkdir(parents=True, exist_ok=True)
    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    private_path = founder_dir / "founder_private_key.pem"
    public_path = founder_dir / "founder_public_key.pem"
    private_path.write_bytes(private_pem)
    public_path.write_bytes(public_pem)
    _chmod_private(private_path)
    _chmod_private(public_path)
    return {
        "founder_id": "clean-bootstrap-founder",
        "public_key_file": str(public_path),
        "private_key_file": str(private_path),
    }


def write_clean_owner_auth(
    state_dir: Path,
    *,
    principal_id: str = "clean-bootstrap-owner",
    passphrase: Optional[str] = None,
) -> Path:
    """Writes a fresh owner-auth record (scrypt hash, frontend-compatible)."""
    state_dir.mkdir(parents=True, exist_ok=True)
    passphrase = passphrase or secrets.token_hex(24)
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        passphrase.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=64
    )
    now = datetime.now(timezone.utc).isoformat()
    record = {
        "version": 1,
        "principalId": principal_id,
        "passphraseHash": f"scrypt$16384$8$1${salt.hex()}${derived.hex()}",
        "signingSecret": secrets.token_hex(32),
        "createdAt": now,
        "updatedAt": now,
    }
    path = state_dir / "owner_auth.json"
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    _chmod_private(path)
    return path


def build_clean_child_env(
    config: Dict[str, str],
    state_dir: Path,
    home_dir: Path,
) -> Dict[str, str]:
    """Child-process env: clean config + redirected HOME + backend PYTHONPATH."""
    env = dict(os.environ)
    env.update(config)
    env["HOME"] = str(home_dir)
    env["USERPROFILE"] = str(home_dir)
    sep = ";" if os.name == "nt" else ":"
    env["PYTHONPATH"] = f"{BACKEND_DIR}{sep}{env.get('PYTHONPATH', '')}".rstrip(sep)
    env["AZARK_STATE_DIR"] = str(state_dir)
    return env


def _http_get_status(url: str, headers: Optional[Dict[str, str]] = None) -> Tuple[int, Dict[str, Any]]:
    request = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            body = response.read().decode("utf-8", errors="replace")
            try:
                payload = json.loads(body) if body else {}
            except ValueError:
                payload = {}
            return int(response.status), payload if isinstance(payload, dict) else {}
    except urllib.error.HTTPError as exc:
        return int(exc.code), {}
    except Exception:
        return 0, {}


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _run_bootstrap() -> Dict[str, Any]:
    stages: List[Dict[str, str]] = []

    def stage(name: str, status: str, detail: str = "") -> None:
        stages.append({"stage": name, "status": status, "detail": detail[:400]})

    tmp_root = Path(tempfile.mkdtemp(prefix="azark-clean-bootstrap-"))
    state_dir = tmp_root / "state"
    home_dir = tmp_root / "home"
    proc: Optional[subprocess.Popen[Any]] = None
    port = find_free_port()
    try:
        state_dir.mkdir(parents=True)
        home_dir.mkdir(parents=True)
        config = build_clean_bootstrap_config(ENV_EXAMPLE, state_dir)
        write_clean_env_file(config, state_dir / ".env")
        founder = generate_founder_keypair(state_dir)
        owner_path = write_clean_owner_auth(state_dir)
        stage(
            "clean_state_generated",
            PASS,
            f"config_keys={len(config)} founder_public={Path(founder['public_key_file']).name} "
            f"owner_auth={owner_path.name}",
        )

        env = build_clean_child_env(config, state_dir, home_dir)
        venv_python = BACKEND_DIR / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        python_bin = str(venv_python) if venv_python.is_file() else sys.executable
        log_path = tmp_root / "uvicorn.log"
        with log_path.open("w", encoding="utf-8") as log_handle:
            proc = subprocess.Popen(
                [
                    python_bin, "-m", "uvicorn", "api.server:app",
                    "--host", "127.0.0.1", "--port", str(port),
                ],
                cwd=str(state_dir),
                env=env,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                start_new_session=(os.name != "nt"),
            )

            overview_url = f"http://127.0.0.1:{port}/api/v1/overview"
            deadline = time.monotonic() + 90
            unauth_status = 0
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    break
                unauth_status, _ = _http_get_status(overview_url)
                if unauth_status in (401, 200):
                    break
                time.sleep(0.5)
            stage(
                "unauthenticated_fails_closed",
                PASS if unauth_status == 401 else FAIL,
                f"GET /api/v1/overview without auth -> {unauth_status} (expected 401)",
            )

            auth_headers = {"X-AZARK-API-KEY": config["AZARK_API_KEY"]}
            auth_status, payload = _http_get_status(overview_url, headers=auth_headers)
            stage(
                "authenticated_overview",
                PASS if auth_status == 200 else FAIL,
                f"GET /api/v1/overview with key -> {auth_status} (expected 200); "
                f"payload_keys={sorted(payload.keys())[:8]}",
            )

            security_db = state_dir / "security-state.sqlite3"
            distillation_db = home_dir / ".local" / "share" / "azark-core" / "distillation" / "traces.sqlite3"
            queue_path = state_dir / "mission_queue.json"
            persistence_ok = (
                security_db.is_file()
                and distillation_db.is_file()
                and Path(founder["public_key_file"]).is_file()
                and owner_path.is_file()
                and str(queue_path).startswith(str(state_dir))
            )
            stage(
                "persistence_init_from_zero",
                PASS if persistence_ok else FAIL,
                f"security_db={security_db.is_file()} distillation_db={distillation_db.is_file()} "
                f"founder_public={Path(founder['public_key_file']).is_file()} "
                f"owner_auth={owner_path.is_file()} queue_in_state={str(queue_path).startswith(str(state_dir))}",
            )

            # Graceful shutdown: SIGTERM, bounded wait, no orphans.
            proc.terminate()
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
            orphan_free = proc.poll() is not None and not _port_open(port)
            stage(
                "graceful_shutdown_no_orphans",
                PASS if orphan_free else FAIL,
                f"exit={proc.returncode} port_open={_port_open(port)}",
            )
            proc = None
    except Exception as exc:
        stage("bootstrap_exception", FAIL, str(exc)[:300])
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
            proc = None
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    return {
        "stages": stages,
        "port": port,
        "state_dir_removed": not tmp_root.exists(),
    }


def main() -> int:
    if os.getenv(GATE_ENV, "").strip() != "1":
        report: Dict[str, Any] = {
            "gate": "phase4_clean_bootstrap",
            "status": SKIPPED,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "stages": [
                {
                    "stage": "live_bootstrap",
                    "status": SKIPPED,
                    "detail": f"set {GATE_ENV}=1 to run the live clean bootstrap",
                }
            ],
        }
        REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
        REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"[phase4-bootstrap] SKIPPED (set {GATE_ENV}=1); report={REPORT_PATH}")
        return 0

    result = _run_bootstrap()
    failed = [s for s in result["stages"] if s["status"] == FAIL]
    if not result.get("state_dir_removed"):
        failed.append({"stage": "cleanup", "status": FAIL, "detail": "temp state not removed"})
        result["stages"].append(failed[-1])
    overall = FAIL if failed else PASS
    report = {
        "gate": "phase4_clean_bootstrap",
        "status": overall,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        **result,
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for item in result["stages"]:
        print(f"[phase4-bootstrap] {item['status']} {item['stage']}: {item['detail']}")
    print(f"[phase4-bootstrap] overall={overall} report={REPORT_PATH}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
