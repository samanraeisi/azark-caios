#!/usr/bin/env python3
"""Opt-in production-build Playwright journey for Phase 4B GA Gate 3.

The runner never reads a real owner store or any ``.env`` file. It creates
throwaway owner credentials in a temporary directory and uses the existing
frontend production build. If loopback backend credentials are unavailable,
it starts a clean-bootstrap backend with generated credentials in the same
temporary root.

Usage:
  AZARK_RUN_PHASE4_E2E=1 ./backend/azark_backend/.venv/bin/python \
    scripts/verify_phase4_playwright_e2e.py
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend" / "azark_backend"
FRONTEND_DIR = REPO_ROOT / "frontend" / "azark_frontend"
REPORT_PATH = REPO_ROOT / "data" / "verification" / "phase4_playwright_e2e_report.json"
GATE_ENV = "AZARK_RUN_PHASE4_E2E"
PASS, FAIL, SKIPPED = "PASS", "FAIL", "SKIPPED"


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http_status(url: str, *, headers: Optional[Dict[str, str]] = None, timeout: float = 4) -> int:
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read(1024)
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except (OSError, TimeoutError):
        return 0


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _terminate_process(proc: Optional[subprocess.Popen[Any]]) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            proc.terminate()
        else:
            os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        try:
            if os.name == "nt":
                proc.kill()
            else:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _start_ephemeral_backend(
    temp_root: Path,
) -> Tuple[subprocess.Popen[Any], int, Dict[str, str]]:
    """Start the existing clean-bootstrap backend in isolated temporary state."""
    if str(REPO_ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import verify_phase4_clean_bootstrap as bootstrap

    state_dir = temp_root / "backend-state"
    home_dir = temp_root / "backend-home"
    state_dir.mkdir()
    home_dir.mkdir()
    config = bootstrap.build_clean_bootstrap_config(
        REPO_ROOT / ".env.example", state_dir
    )
    bootstrap.generate_founder_keypair(state_dir)
    port = find_free_port()
    config["AZARK_ALLOWED_ORIGINS"] = "http://127.0.0.1"
    config["AZARK_BIND_HOST"] = "127.0.0.1"
    config["AZARK_BIND_PORT"] = str(port)
    sep = ";" if os.name == "nt" else ":"
    clean_env = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG"}
    }
    clean_env.update(config)
    clean_env["HOME"] = str(home_dir)
    clean_env["USERPROFILE"] = str(home_dir)
    clean_env["PYTHONPATH"] = f"{BACKEND_DIR}{sep}"
    clean_env["AZARK_STATE_DIR"] = str(state_dir)

    python_bin = BACKEND_DIR / ".venv" / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python"
    )
    if not python_bin.is_file():
        python_bin = Path(sys.executable)
    log_handle = (temp_root / "backend.log").open("w", encoding="utf-8")
    try:
        proc = subprocess.Popen(
            [
                str(python_bin),
                "-m",
                "uvicorn",
                "api.server:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            cwd=str(state_dir),
            env=clean_env,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=(os.name != "nt"),
        )
    finally:
        log_handle.close()
    return proc, port, config


def _wait_for_backend(proc: subprocess.Popen[Any], port: int, timeout_s: float = 90) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        if _http_status(f"http://127.0.0.1:{port}/api/v1/overview") in (200, 401):
            return True
        time.sleep(0.25)
    return False


def _wait_for_server(proc: subprocess.Popen[Any], url: str, timeout_s: float = 120) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        if _http_status(url) > 0:
            return True
        time.sleep(0.25)
    return False


def _prepare_isolated_frontend(temp_root: Path) -> Path:
    """Expose only the production build/config, with no frontend ``.env``."""
    app_dir = temp_root / "production-app"
    app_dir.mkdir()
    shutil.copytree(FRONTEND_DIR / ".next", app_dir / ".next")
    for name in ("package.json", "next.config.ts"):
        source = FRONTEND_DIR / name
        if source.is_file():
            shutil.copy2(source, app_dir / name)
    modules = FRONTEND_DIR / "node_modules"
    try:
        (app_dir / "node_modules").symlink_to(modules, target_is_directory=True)
    except OSError:
        shutil.copytree(modules, app_dir / "node_modules")
    public_dir = FRONTEND_DIR / "public"
    if public_dir.is_dir():
        shutil.copytree(public_dir, app_dir / "public")
    return app_dir


def _write_report(report: Dict[str, Any]) -> None:
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def _run_e2e() -> Dict[str, Any]:
    stages: List[Dict[str, Any]] = []
    page_errors: List[str] = []
    server_errors: List[Dict[str, Any]] = []
    bff_proc: Optional[subprocess.Popen[Any]] = None
    backend_proc: Optional[subprocess.Popen[Any]] = None
    backend_port: Optional[int] = None
    active_action = "prerequisites"

    def stage(name: str, ok: bool, detail: str) -> None:
        stages.append({"stage": name, "status": PASS if ok else FAIL, "detail": detail[:300]})

    if not (FRONTEND_DIR / ".next").is_dir():
        stage("production_build_available", False, "frontend .next production build is missing")
        return {"stages": stages, "page_errors": 0, "bff_5xx_count": 0}

    node = shutil.which("node")
    if not node:
        stage("prerequisites", False, "Node.js executable is unavailable")
        return {"stages": stages, "page_errors": 0, "bff_5xx_count": 0}

    temp_root = Path(tempfile.mkdtemp(prefix="azark-phase4-e2e-"))
    bff_port = find_free_port()
    backend_base = "http://127.0.0.1:8000"
    backend_key = os.environ.get("AZARK_API_KEY", "").strip()
    viewer_key = os.environ.get("AZARK_VIEWER_KEY", "").strip()
    admin_key = os.environ.get("AZARK_ADMIN_KEY", "").strip()
    edge_token = os.environ.get("EDGE_AUTH_TOKEN", "").strip()
    backend_kind = "live"
    try:
        # Use the running local backend only when the exported operator key
        # proves it is reachable. No .env file is opened or parsed.
        live_ready = bool(
            backend_key
            and viewer_key
            and admin_key
            and edge_token
            and _http_status(
                f"{backend_base}/api/v1/overview",
                headers={"X-AZARK-API-KEY": backend_key},
            )
            == 200
        )
        if not live_ready:
            backend_proc, backend_port, config = _start_ephemeral_backend(temp_root)
            backend_base = f"http://127.0.0.1:{backend_port}"
            backend_key = config["AZARK_API_KEY"]
            viewer_key = config["AZARK_VIEWER_KEY"]
            admin_key = config["AZARK_ADMIN_KEY"]
            edge_token = config["EDGE_AUTH_TOKEN"]
            backend_kind = "isolated_ephemeral"
            stage(
                "backend_ready",
                _wait_for_backend(backend_proc, backend_port),
                f"backend={backend_kind}; loopback port={backend_port}",
            )
        else:
            stage("backend_ready", True, "authenticated live loopback backend available")

        if stages[-1]["status"] != PASS:
            return {
                "stages": stages,
                "backend": backend_kind,
                "page_errors": 0,
                "bff_5xx_count": 0,
            }

        if str(REPO_ROOT / "scripts") not in sys.path:
            sys.path.insert(0, str(REPO_ROOT / "scripts"))
        import verify_linux_deployment_smoke as smoke
        import verify_phase4_clean_bootstrap as bootstrap

        owner_dir = temp_root / "owner"
        owner_dir.mkdir()
        passphrase = smoke.generate_passphrase()
        owner_path = bootstrap.write_clean_owner_auth(
            owner_dir,
            principal_id="phase4-e2e-owner",
            passphrase=passphrase,
        )
        revocation_dir = temp_root / "revocations"
        # Browsers accept Secure cookies on localhost while retaining HTTP
        # loopback transport for this isolated production-build instance.
        base = f"http://localhost:{bff_port}"
        isolated_frontend = _prepare_isolated_frontend(temp_root)

        frontend_home = temp_root / "frontend-home"
        frontend_tmp = temp_root / "frontend-tmp"
        frontend_home.mkdir()
        frontend_tmp.mkdir()
        bff_env = {
            key: value
            for key, value in os.environ.items()
            if key in {"PATH", "SYSTEMROOT", "WINDIR", "LANG"}
        }
        bff_env.update(
            {
                "NODE_ENV": "production",
                "NEXT_TELEMETRY_DISABLED": "1",
                "HOME": str(frontend_home),
                "USERPROFILE": str(frontend_home),
                "TMPDIR": str(frontend_tmp),
                "TEMP": str(frontend_tmp),
                "TMP": str(frontend_tmp),
                "AZARK_OWNER_AUTH_FILE": str(owner_path),
                "AZARK_BFF_SESSION_REVOCATION_DIR": str(revocation_dir),
                "AZARK_ALLOWED_ORIGINS": base,
                "AZARK_BACKEND_BASE_URL": backend_base,
                "AZARK_API_KEY": backend_key,
                "AZARK_VIEWER_KEY": viewer_key,
                "AZARK_ADMIN_KEY": admin_key,
                "EDGE_AUTH_TOKEN": edge_token,
                "PORT": str(bff_port),
                "HOSTNAME": "127.0.0.1",
            }
        )
        next_cli = FRONTEND_DIR / "node_modules" / "next" / "dist" / "bin" / "next"
        bff_log = (temp_root / "frontend.log").open("w", encoding="utf-8")
        try:
            bff_proc = subprocess.Popen(
                [
                    node,
                    str(next_cli),
                    "start",
                    str(isolated_frontend),
                    "--hostname",
                    "127.0.0.1",
                    "--port",
                    str(bff_port),
                ],
                cwd=str(isolated_frontend),
                env=bff_env,
                stdout=bff_log,
                stderr=subprocess.STDOUT,
                start_new_session=(os.name != "nt"),
            )
        finally:
            bff_log.close()

        ready = _wait_for_server(bff_proc, f"{base}/")
        stage("production_bff_ready", ready, f"isolated production BFF on loopback port {bff_port}")
        if not ready:
            return {
                "stages": stages,
                "backend": backend_kind,
                "page_errors": 0,
                "bff_5xx_count": 0,
            }

        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 1000})
            page = context.new_page()
            page.on("pageerror", lambda _error: page_errors.append("uncaught page error"))
            page.on(
                "response",
                lambda response: server_errors.append(
                    {"path": response.url.split(base, 1)[-1].split("?", 1)[0], "status": response.status}
                )
                if response.url.startswith(base + "/api/") and response.status >= 500
                else None,
            )

            active_action = "initial fail-closed login gate"
            page.goto(base, wait_until="domcontentloaded", timeout=30000)
            page.get_by_role("button", name="EN").click()
            login_visible = page.get_by_role("heading", name="Sign in to AZARK").is_visible()
            unauth_status = page.request.get(f"{base}/api/overview").status
            stage(
                "unauthenticated_fail_closed",
                login_visible and unauth_status == 401,
                f"owner login visible={login_visible}; unauthenticated /api/overview={unauth_status}",
            )

            active_action = "owner login"
            page.get_by_label("Owner passphrase").fill(passphrase)
            page.get_by_role("button", name="Unlock workspace").click()
            page.locator('[data-slot="bottom-dock"]').wait_for(state="visible", timeout=30000)
            authenticated_overview = page.request.get(f"{base}/api/overview").status
            stage(
                "owner_login",
                authenticated_overview == 200,
                f"UI login mounted workspace; authenticated /api/overview={authenticated_overview}",
            )

            active_action = "session persistence reload"
            page.reload(wait_until="domcontentloaded", timeout=30000)
            page.locator('[data-slot="bottom-dock"]').wait_for(state="visible", timeout=30000)
            checking_visible = page.get_by_text("Checking the local owner session…").count() > 0
            persisted_overview = page.request.get(f"{base}/api/overview").status
            stage(
                "session_persistence",
                not checking_visible
                and persisted_overview == 200
                and page.get_by_role("navigation", name="Quick destinations").is_visible(),
                f"reload retained session; overview={persisted_overview}; "
                f"checking-session indicator visible={checking_visible}",
            )

            for tab in ("chat", "overview", "atlas", "offline-sources", "security"):
                active_action = f"workspace navigation {tab}"
                page.goto(f"{base}/?tab={tab}", wait_until="domcontentloaded", timeout=30000)
                page.locator('[data-slot="bottom-dock"]').wait_for(state="visible", timeout=30000)
                checking = page.get_by_text("Checking the local owner session…").count() > 0
                hydrated = page.locator("body").inner_text(timeout=10000).strip() != ""
                stage(
                    f"workspace_{tab}",
                    hydrated and not checking and f"tab={tab}" in page.url,
                    f"URL tab={tab}; workspace shell hydrated={hydrated}; session-checking={checking}",
                )

            active_action = "AZARK Code drawer"
            page.goto(f"{base}/?tab=chat", wait_until="domcontentloaded", timeout=30000)
            page.locator('[data-slot="bottom-dock"]').wait_for(state="visible", timeout=30000)
            drawer_toggle = page.get_by_role(
                "button", name="Toggle AZARK Code terminal (Ctrl+backtick)"
            )
            drawer_toggle.wait_for(state="visible", timeout=15000)
            drawer_toggle.click()
            drawer = page.get_by_role("dialog", name="AZARK Code")
            drawer.wait_for(state="visible", timeout=15000)
            box = drawer.bounding_box()
            within_viewport = bool(
                box
                and box["x"] >= 0
                and box["y"] >= 0
                and box["x"] + box["width"] <= 1440
                and box["y"] + box["height"] <= 1000
            )
            stage(
                "azark_code_drawer",
                within_viewport and drawer.get_by_text("AZARK Code", exact=True).is_visible(),
                f"drawer mounted; contained in viewport={within_viewport}",
            )
            drawer.locator("button").first.click()
            drawer.wait_for(state="hidden", timeout=15000)

            active_action = "clean logout"
            page.locator(
                'button[aria-label="Log out"], button[aria-label="خروج از حساب مالک"]'
            ).click()
            page.get_by_role("heading", name="Sign in to AZARK").wait_for(timeout=20000)
            stage(
                "clean_logout",
                page.request.get(f"{base}/api/overview").status == 401,
                "logout returned to login gate and protected API returned 401",
            )
            context.close()
            browser.close()

        stage("browser_console", not page_errors, f"uncaught pageerror count={len(page_errors)}")
        stage("bff_responses", not server_errors, f"BFF 5xx response count={len(server_errors)}")
    except Exception as exc:
        stage(
            "runner_exception",
            False,
            f"runner failed during {active_action} ({type(exc).__name__})",
        )
    finally:
        _terminate_process(bff_proc)
        _terminate_process(backend_proc)
        shutil.rmtree(temp_root, ignore_errors=True)

    cleanup = {
        "temporary_state_removed": not temp_root.exists(),
        "bff_stopped": bff_proc is None or bff_proc.poll() is not None,
        "ephemeral_backend_stopped": backend_proc is None or backend_proc.poll() is not None,
        "bff_port_closed": not _port_open(bff_port),
        "ephemeral_backend_port_closed": backend_port is None or not _port_open(backend_port),
    }
    cleanup_ok = all(cleanup.values())
    stage(
        "cleanup",
        cleanup_ok,
        "; ".join(f"{name}={value}" for name, value in cleanup.items()),
    )
    return {
        "stages": stages,
        "backend": backend_kind,
        "page_errors": len(page_errors),
        "bff_5xx_count": len(server_errors),
        "bff_5xx_responses": server_errors,
        **cleanup,
    }


def main() -> int:
    if os.getenv(GATE_ENV, "").strip() != "1":
        report = {
            "gate": "phase4_playwright_e2e",
            "status": SKIPPED,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "stages": [
                {
                    "stage": "browser_journey",
                    "status": SKIPPED,
                    "detail": f"set {GATE_ENV}=1 to run the opt-in browser journey",
                }
            ],
        }
        _write_report(report)
        print(f"[phase4-playwright-e2e] SKIPPED (set {GATE_ENV}=1); report={REPORT_PATH}")
        return 0

    result = _run_e2e()
    failed = any(stage["status"] == FAIL for stage in result["stages"])
    report = {
        "gate": "phase4_playwright_e2e",
        "status": FAIL if failed else PASS,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        **result,
    }
    _write_report(report)
    for item in result["stages"]:
        print(f"[phase4-playwright-e2e] {item['status']} {item['stage']}: {item['detail']}")
    print(f"[phase4-playwright-e2e] overall={report['status']} report={REPORT_PATH}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
