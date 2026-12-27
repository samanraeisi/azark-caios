#!/usr/bin/env python3
"""Opt-in live stack soak and resource-stability check (Phase 4B GA Gate 4).

Credentials are read from the process environment only and are never emitted.
The runner is Linux/systemd-user specific; its offline evaluation helper is
cross-platform and has no process, network, Docker, or systemd side effects.

Usage:
  AZARK_RUN_PHASE4_SOAK=1 AZARK_API_KEY=<exported-key> \
    ./backend/azark_backend/.venv/bin/python scripts/verify_phase4_soak.py
"""

from __future__ import annotations

import json
import math
import os
import platform
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
REPORT_PATH = REPO_ROOT / "data" / "verification" / "phase4_soak_report.json"
GATE_ENV = "AZARK_RUN_PHASE4_SOAK"
PASS, FAIL, SKIPPED = "PASS", "FAIL", "SKIPPED"
BACKEND_BASE = "http://127.0.0.1:8000"
SERVICE_UNITS = (
    "azark-backend.service",
    "azark-frontend.service",
    "azark-worker.service",
)
RSS_GROWTH_LIMIT_MIB = {
    "azark-backend.service": 256.0,
    "azark-frontend.service": 256.0,
    "azark-worker.service": 128.0,
}
FD_GROWTH_LIMIT = 64
DB_CONNECTION_LIMIT = 20
DB_CONNECTION_GROWTH_LIMIT = 5


def _percentile(values: List[float], quantile: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(quantile * len(ordered)) - 1)
    return round(ordered[index], 3)


def evaluate_soak_samples(samples: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Evaluate recorded requests and resource samples without side effects."""
    failures: List[str] = []
    if len(samples) < 2:
        failures.append("soak requires at least two complete samples")

    endpoints = ("overview", "voice_status", "mcp_ping")
    latencies: Dict[str, List[float]] = {name: [] for name in endpoints}
    total_requests = 0
    failed_requests = 0
    for index, sample in enumerate(samples):
        if sample.get("unauth_overview_status") != 401:
            failures.append(f"sample {index}: unauthenticated overview did not return 401")
        requests = sample.get("requests")
        if not isinstance(requests, dict):
            failures.append(f"sample {index}: request metrics are missing")
            continue
        for name in endpoints:
            result = requests.get(name)
            total_requests += 1
            if not isinstance(result, dict):
                failed_requests += 1
                failures.append(f"sample {index}: {name} request is missing")
                continue
            status = result.get("status")
            if not isinstance(status, int) or not 200 <= status < 300:
                failed_requests += 1
                failures.append(f"sample {index}: {name} returned unhealthy status")
            elif status >= 500:
                failures.append(f"sample {index}: {name} returned a 5xx response")
            latency = result.get("latency_ms")
            if isinstance(latency, (int, float)) and math.isfinite(latency) and latency >= 0:
                latencies[name].append(float(latency))
            else:
                failures.append(f"sample {index}: {name} latency is invalid")

    service_metrics: Dict[str, Dict[str, Any]] = {}
    for unit in SERVICE_UNITS:
        first_rss: Optional[float] = None
        max_rss: Optional[float] = None
        first_fds: Optional[int] = None
        max_fds: Optional[int] = None
        restart_values: List[int] = []
        for index, sample in enumerate(samples):
            services = sample.get("services")
            metrics = services.get(unit) if isinstance(services, dict) else None
            if not isinstance(metrics, dict):
                failures.append(f"sample {index}: {unit} metrics are missing")
                continue
            if metrics.get("active_state") != "active":
                failures.append(f"sample {index}: {unit} is not active")
            rss = metrics.get("rss_mib")
            fds = metrics.get("fd_count")
            restarts = metrics.get("n_restarts")
            if isinstance(rss, (int, float)) and math.isfinite(rss) and rss >= 0:
                if first_rss is None:
                    first_rss = float(rss)
                max_rss = max(float(rss), max_rss if max_rss is not None else float(rss))
            else:
                failures.append(f"sample {index}: {unit} RSS is invalid")
            if isinstance(fds, int) and fds >= 0:
                if first_fds is None:
                    first_fds = fds
                max_fds = max(fds, max_fds if max_fds is not None else fds)
            else:
                failures.append(f"sample {index}: {unit} FD count is invalid")
            if isinstance(restarts, int) and restarts >= 0:
                restart_values.append(restarts)
            else:
                failures.append(f"sample {index}: {unit} restart count is invalid")

        rss_growth = (
            round(max_rss - first_rss, 3)
            if first_rss is not None and max_rss is not None
            else None
        )
        fd_growth = max_fds - first_fds if first_fds is not None and max_fds is not None else None
        service_metrics[unit] = {
            "rss_growth_mib": rss_growth,
            "rss_growth_limit_mib": RSS_GROWTH_LIMIT_MIB[unit],
            "fd_growth": fd_growth,
            "fd_growth_limit": FD_GROWTH_LIMIT,
            "restart_count_start": restart_values[0] if restart_values else None,
            "restart_count_end": restart_values[-1] if restart_values else None,
        }
        if rss_growth is not None and rss_growth > RSS_GROWTH_LIMIT_MIB[unit]:
            failures.append(f"{unit} RSS growth exceeded its limit")
        if fd_growth is not None and fd_growth > FD_GROWTH_LIMIT:
            failures.append(f"{unit} FD growth exceeded its limit")
        if unit == "azark-worker.service" and restart_values:
            if any(value != restart_values[0] for value in restart_values):
                failures.append("azark-worker.service restarted during the soak")

    db_counts = [
        value
        for sample in samples
        if isinstance((value := sample.get("db_active_connections")), int)
        and value >= 0
    ]
    if len(db_counts) != len(samples):
        failures.append("one or more PostgreSQL connection samples are missing")
    db_growth = max(db_counts) - db_counts[0] if db_counts else None
    db_metrics = {
        "active_connections_max": max(db_counts) if db_counts else None,
        "active_connection_growth": db_growth,
        "active_connection_limit": DB_CONNECTION_LIMIT,
        "growth_limit": DB_CONNECTION_GROWTH_LIMIT,
    }
    if db_counts and max(db_counts) > DB_CONNECTION_LIMIT:
        failures.append("PostgreSQL active connections exceeded the absolute bound")
    if db_growth is not None and db_growth > DB_CONNECTION_GROWTH_LIMIT:
        failures.append("PostgreSQL active connections grew beyond the leak bound")

    request_metrics = {
        name: {
            "samples": len(latencies[name]),
            "p50_ms": _percentile(latencies[name], 0.50),
            "p95_ms": _percentile(latencies[name], 0.95),
        }
        for name in endpoints
    }
    error_rate = failed_requests / total_requests if total_requests else 1.0
    if error_rate != 0:
        failures.append("authenticated request error rate was not zero")

    return {
        "ok": not failures,
        "failures": failures,
        "sample_count": len(samples),
        "authenticated_request_count": total_requests,
        "authenticated_error_count": failed_requests,
        "authenticated_error_rate": round(error_rate, 6),
        "request_metrics": request_metrics,
        "service_metrics": service_metrics,
        "postgres": db_metrics,
        "thresholds": {
            "rss_growth_mib": RSS_GROWTH_LIMIT_MIB,
            "fd_growth": FD_GROWTH_LIMIT,
            "postgres_active_connections": DB_CONNECTION_LIMIT,
            "postgres_connection_growth": DB_CONNECTION_GROWTH_LIMIT,
        },
    }


def _request(
    path: str,
    *,
    api_key: Optional[str] = None,
    method: str = "GET",
    body: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    headers: Dict[str, str] = {}
    data = None
    if api_key:
        headers["X-AZARK-API-KEY"] = api_key
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        BACKEND_BASE + path, data=data, headers=headers, method=method
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            response.read(2048)
            status = int(response.status)
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
    except (OSError, TimeoutError):
        status = 0
    return {"status": status, "latency_ms": round((time.perf_counter() - started) * 1000, 3)}


def _systemd_properties(unit: str) -> Dict[str, str]:
    result = subprocess.run(
        [
            "systemctl",
            "--user",
            "show",
            unit,
            "--property=ActiveState",
            "--property=MainPID",
            "--property=NRestarts",
            "--no-pager",
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if result.returncode != 0:
        return {}
    return {
        key: value
        for line in result.stdout.splitlines()
        if "=" in line
        for key, value in (line.split("=", 1),)
    }


def _service_sample(psutil: Any, unit: str) -> Dict[str, Any]:
    props = _systemd_properties(unit)
    try:
        pid = int(props.get("MainPID", "0"))
        restart_count = int(props.get("NRestarts", ""))
    except ValueError:
        return {"active_state": props.get("ActiveState"), "n_restarts": None}
    data: Dict[str, Any] = {
        "active_state": props.get("ActiveState"),
        "pid": pid,
        "n_restarts": restart_count,
    }
    if pid <= 0:
        return data
    try:
        process = psutil.Process(pid)
        data["rss_mib"] = round(process.memory_info().rss / (1024 * 1024), 3)
        data["fd_count"] = int(process.num_fds())
    except (OSError, AttributeError, psutil.Error):
        data["rss_mib"] = None
        data["fd_count"] = None
    return data


def _postgres_connections() -> Optional[int]:
    command = (
        'PGPASSWORD="$POSTGRES_PASSWORD" psql -U "$POSTGRES_USER" '
        '-d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -Atc '
        '"SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"'
    )
    try:
        result = subprocess.run(
            ["docker", "exec", "azark_postgres", "sh", "-c", command],
            capture_output=True,
            text=True,
            timeout=12,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    try:
        return int(result.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        return None


def _collect_sample(psutil: Any, api_key: str) -> Dict[str, Any]:
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "unauth_overview_status": _request("/api/v1/overview")["status"],
        "requests": {
            "overview": _request("/api/v1/overview", api_key=api_key),
            "voice_status": _request("/api/v1/voice/status", api_key=api_key),
            "mcp_ping": _request(
                "/api/v1/mcp",
                api_key=api_key,
                method="POST",
                body={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "ping",
                    "params": {},
                },
            ),
        },
        "services": {unit: _service_sample(psutil, unit) for unit in SERVICE_UNITS},
        "db_active_connections": _postgres_connections(),
    }


def _positive_env_number(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    value = float(raw) if raw else default
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive number")
    return value


def _write_report(report: Dict[str, Any]) -> None:
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def _run_soak() -> Dict[str, Any]:
    if platform.system() != "Linux":
        return {"status": FAIL, "failures": ["live soak requires Linux user systemd services"]}
    if not shutil.which("systemctl") or not shutil.which("docker"):
        return {"status": FAIL, "failures": ["systemctl or docker is unavailable"]}
    api_key = os.getenv("AZARK_API_KEY", "").strip()
    if not api_key:
        return {"status": FAIL, "failures": ["AZARK_API_KEY is not set in the process environment"]}
    try:
        duration_s = _positive_env_number("AZARK_SOAK_DURATION_S", 180)
        interval_s = _positive_env_number("AZARK_SOAK_INTERVAL_S", 10)
    except ValueError as exc:
        return {"status": FAIL, "failures": [str(exc)]}

    try:
        import psutil
    except ImportError:
        return {"status": FAIL, "failures": ["psutil is unavailable"]}

    samples: List[Dict[str, Any]] = []
    deadline = time.monotonic() + duration_s
    try:
        while True:
            samples.append(_collect_sample(psutil, api_key))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(interval_s, remaining))
    except Exception as exc:
        return {
            "status": FAIL,
            "failures": [f"soak sampling failed ({type(exc).__name__})"],
            "samples": samples,
            "duration_s": duration_s,
            "interval_s": interval_s,
        }

    evaluation = evaluate_soak_samples(samples)
    return {
        "status": PASS if evaluation["ok"] else FAIL,
        "duration_s": duration_s,
        "interval_s": interval_s,
        "samples": samples,
        "evaluation": evaluation,
    }


def main() -> int:
    if os.getenv(GATE_ENV, "").strip() != "1":
        report = {
            "gate": "phase4_soak",
            "status": SKIPPED,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "detail": f"set {GATE_ENV}=1 to run the opt-in live soak",
        }
        _write_report(report)
        print(f"[phase4-soak] SKIPPED (set {GATE_ENV}=1); report={REPORT_PATH}")
        return 0

    result = _run_soak()
    report = {
        "gate": "phase4_soak",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        **result,
    }
    _write_report(report)
    if "evaluation" in result:
        evaluation = result["evaluation"]
        for name, metrics in evaluation["request_metrics"].items():
            print(f"[phase4-soak] {name}: p50={metrics['p50_ms']}ms p95={metrics['p95_ms']}ms")
        print(
            f"[phase4-soak] samples={evaluation['sample_count']} "
            f"error_rate={evaluation['authenticated_error_rate']:.2%}"
        )
    for failure in result.get("failures", ()):
        print(f"[phase4-soak] FAIL: {failure}")
    print(f"[phase4-soak] overall={report['status']} report={REPORT_PATH}")
    return 1 if report["status"] == FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
