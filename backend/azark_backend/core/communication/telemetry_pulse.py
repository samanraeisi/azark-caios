"""
AZARK OS — On-Demand WebSocket Telemetry Pulse Broadcaster.
Streams host CPU, RAM, NVIDIA GPU/VRAM, and local service port health over
the canonical WebSocket control plane only while at least one client is connected.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import subprocess
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core.communication.ws_manager import ws_manager
from core.hardware.hwctl_bridge import get_hwctl_client

logger = logging.getLogger("AZARK.Communication.TelemetryPulse")

_pulse_task: Optional[asyncio.Task[None]] = None
_PULSE_INTERVAL_SEC = 2.5

_SERVICE_PORTS = (
    ("ollama", "127.0.0.1", 11434),
    ("voice", "127.0.0.1", 18000),
    ("postgres", "127.0.0.1", 15432),
    ("qdrant", "127.0.0.1", 16333),
    ("neo4j", "127.0.0.1", 17687),
    ("kiwix", "127.0.0.1", 8090),
)


def _check_port(host: str, port: int, timeout: float = 0.12) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            return sock.connect_ex((host, port)) == 0
    except OSError:
        return False


def _read_gpu_metrics() -> Dict[str, Any]:
    """Reads NVIDIA GPU utilization, VRAM usage, and temperature without blocking."""
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=1.0,
        ).strip()
        if out:
            line = out.splitlines()[0]
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 5:
                vram_used = int(float(parts[2]))
                vram_total = max(1, int(float(parts[3])))
                return {
                    "available": True,
                    "name": parts[0],
                    "util_percent": int(float(parts[1])),
                    "vram_used_mb": vram_used,
                    "vram_total_mb": vram_total,
                    "vram_percent": round((vram_used / vram_total) * 100.0, 1),
                    "temp_c": int(float(parts[4])),
                }
    except Exception:
        pass
    return {
        "available": False,
        "name": "Unavailable",
        "util_percent": 0,
        "vram_used_mb": 0,
        "vram_total_mb": 0,
        "vram_percent": 0.0,
        "temp_c": 0,
    }


def _collect_pulse_snapshot() -> Dict[str, Any]:
    """Collects 5-subsystem host telemetry via persistent Rust `azark-hwctl` with Python fallback."""
    cpu_percent = 0.0
    try:
        import psutil

        cpu_percent = round(float(psutil.cpu_percent(interval=None)), 1)
    except Exception:
        pass

    native_snap = get_hwctl_client().snapshot()
    if native_snap:
        nv = native_snap.get("nvidia") or {}
        ram = native_snap.get("ram") or {}
        ram_used_gb = round(float(ram.get("used_mib", 0)) / 1024.0, 2)
        ram_total_gb = round(float(ram.get("total_mib", 0)) / 1024.0, 2)
        ram_percent = round(float(ram.get("used_pct", 0.0)), 1)
        gpu = {
            "available": bool(nv.get("available")),
            "name": str(nv.get("name", "Unavailable")),
            "util_percent": int(nv.get("util_pct", 0)),
            "vram_used_mb": int(nv.get("vram_used_mib", 0)),
            "vram_total_mb": int(nv.get("vram_total_mib", 0)),
            "vram_percent": float(nv.get("vram_pct", 0.0)),
            "temp_c": int(nv.get("temp_c", 0)),
            "pstate": str(nv.get("pstate", "unknown")),
            "power_w": float(nv.get("power_w", 0.0)),
            "mem_clock_mhz": int(nv.get("mem_clock_mhz", 0)),
            "sw_power_cap": bool(nv.get("sw_power_cap", False)),
        }
        services = {name: _check_port(host, port) for name, host, port in _SERVICE_PORTS}
        return {
            "type": "telemetry.pulse",
            "source": "host_telemetry",
            "ts": datetime.now(timezone.utc).isoformat(),
            "payload": {
                "telemetry_engine": "azark-hwctl-rust",
                "collect_us": int(native_snap.get("collect_us", 0)),
                "cpu_percent": cpu_percent,
                "cpu": native_snap.get("cpu") or {},
                "ram_used_gb": ram_used_gb,
                "ram_total_gb": ram_total_gb,
                "ram_percent": ram_percent,
                "zram": native_snap.get("zram") or {},
                "gpu": gpu,
                "amd_igpu": native_snap.get("amd_igpu") or {},
                "services": services,
                "active_ws_clients": len(ws_manager.active_connections),
            },
        }

    ram_used_gb = 0.0
    ram_total_gb = 0.0
    ram_percent = 0.0
    try:
        import psutil

        vm = psutil.virtual_memory()
        ram_used_gb = round((vm.total - vm.available) / (1024**3), 2)
        ram_total_gb = round(vm.total / (1024**3), 2)
        ram_percent = round(float(vm.percent), 1)
    except Exception:
        pass

    gpu = _read_gpu_metrics()
    services = {name: _check_port(host, port) for name, host, port in _SERVICE_PORTS}

    return {
        "type": "telemetry.pulse",
        "source": "host_telemetry",
        "ts": datetime.now(timezone.utc).isoformat(),
        "payload": {
            "telemetry_engine": "python-fallback",
            "cpu_percent": cpu_percent,
            "ram_used_gb": ram_used_gb,
            "ram_total_gb": ram_total_gb,
            "ram_percent": ram_percent,
            "gpu": gpu,
            "services": services,
            "active_ws_clients": len(ws_manager.active_connections),
        },
    }


async def _pulse_loop() -> None:
    """Runs only while active WebSocket clients exist; exits cleanly when idle."""
    logger.info("Telemetry pulse loop started (interval=%.1fs)", _PULSE_INTERVAL_SEC)
    try:
        while len(ws_manager.active_connections) > 0:
            snapshot = await asyncio.to_thread(_collect_pulse_snapshot)
            if len(ws_manager.active_connections) > 0:
                await ws_manager.broadcast(snapshot)
            await asyncio.sleep(_PULSE_INTERVAL_SEC)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("Telemetry pulse loop stopped with error: %s", exc)
    finally:
        logger.info("Telemetry pulse loop idle (0 active WS clients)")


def ensure_telemetry_pulse_started() -> None:
    """Idempotently starts the telemetry broadcaster task on the running event loop."""
    global _pulse_task
    if _pulse_task is not None and not _pulse_task.done():
        return
    try:
        loop = asyncio.get_running_loop()
        _pulse_task = loop.create_task(_pulse_loop())
    except RuntimeError:
        pass
