"""
AZARK OS — Cross-Process GPU Resource Arbiter.
Serializes GPU inference across FastAPI, Ollama, AirLLM, CLI scripts, and MissionRunner
using a kernel-managed flock queue with bounded timeouts, mutual VRAM eviction, and
process-group termination helpers so no request hangs or collides on the 4GB RTX 2050.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import httpx

try:
    import fcntl
except ImportError:  # Windows: fcntl is POSIX-only; msvcrt provides byte-range locking.
    fcntl = None  # type: ignore[assignment]
    import msvcrt

logger = logging.getLogger("AZARK.LLM.GPUArbiter")

DEFAULT_GPU_LOCK_PATH = (
    Path(__file__).resolve().parents[2] / "azark_data" / "locks" / "gpu_compute.lock"
)
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")


class GPULockTimeoutError(TimeoutError):
    """Raised when waiting for exclusive GPU access exceeds timeout_s."""


def kill_process_group(pid: int, grace_s: float = 2.0) -> None:
    """Terminates an entire process group (SIGTERM -> SIGKILL) to prevent orphan CUDA workers."""
    if pid <= 0:
        return
    try:
        pgid = os.getpgid(pid)
    except ProcessLookupError:
        return
    except Exception as exc:
        pgid = pid

    sigterm = getattr(signal, "SIGTERM", None)
    sigkill = getattr(signal, "SIGKILL", None)
    for sig in (s for s in (sigterm, sigkill) if s is not None):
        try:
            if hasattr(os, "killpg"):
                os.killpg(pgid, sig)
            else:  # Windows: no process groups; terminate the single process.
                os.kill(pid, sig)
        except (ProcessLookupError, AttributeError):
            return
        except PermissionError:
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                return
        if sig == sigterm and grace_s > 0:
            deadline = time.monotonic() + grace_s
            while time.monotonic() < deadline:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    return
                time.sleep(0.1)


def evict_ollama_models_sync(ollama_url: str = OLLAMA_BASE_URL, timeout_s: float = 5.0) -> int:
    """Unloads all currently loaded Ollama models from VRAM (keep_alive=0). Returns count unloaded."""
    unloaded = 0
    try:
        with httpx.Client(trust_env=False, timeout=timeout_s) as cli:
            ps_resp = cli.get(f"{ollama_url}/api/ps")
            if ps_resp.status_code != 200:
                return 0
            models = (ps_resp.json() or {}).get("models") or []
            for m in models:
                name = m.get("name") or m.get("model")
                if not name:
                    continue
                cli.post(
                    f"{ollama_url}/api/generate",
                    json={"model": name, "prompt": "", "keep_alive": 0},
                )
                unloaded += 1
    except Exception as exc:
        logger.debug("Ollama VRAM eviction skipped/failed: %s", exc)
    return unloaded


def terminate_stray_airllm_workers(exclude_pid: Optional[int] = None) -> int:
    """Kills any lingering airllm_worker.py processes holding VRAM before switching to Ollama."""
    killed = 0
    my_pid = os.getpid()
    try:
        out = subprocess.check_output(["pgrep", "-f", "airllm_worker.py"], text=True, timeout=3.0)
    except subprocess.CalledProcessError:
        return 0
    except Exception:
        return 0

    for raw in out.splitlines():
        raw = raw.strip()
        if not raw.isdigit():
            continue
        pid = int(raw)
        if pid == my_pid or (exclude_pid is not None and pid == exclude_pid):
            continue
        kill_process_group(pid, grace_s=1.5)
        killed += 1
    return killed


def read_gpu_lock_holder(lock_path: Path = DEFAULT_GPU_LOCK_PATH) -> Dict[str, Any]:
    """Reads the current lock metadata file (informational snapshot)."""
    if not lock_path.exists():
        return {"locked": False}
    try:
        raw = lock_path.read_text(encoding="utf-8").strip()
        return json.loads(raw) if raw else {"locked": False}
    except Exception:
        return {"locked": False}


def _try_lock_exclusive(fd: int) -> bool:
    """Try to lock ``fd`` exclusively without blocking; False if held elsewhere."""
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        return True
    except OSError:
        return False


def _unlock(fd: int) -> None:
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    except OSError:
        pass


class GPULockLease:
    """Active exclusive GPU lock lease. Must be released via context manager or release()."""

    def __init__(self, fd: int, lock_path: Path, meta: Dict[str, Any]):
        self._fd: Optional[int] = fd
        self.lock_path = lock_path
        self.meta = meta

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            idle_meta = {
                "locked": False,
                "last_engine": self.meta.get("engine"),
                "last_owner": self.meta.get("owner"),
                "released_at_utc": datetime.now(timezone.utc).isoformat(),
            }
            os.ftruncate(self._fd, 0)
            os.lseek(self._fd, 0, os.SEEK_SET)
            os.write(self._fd, (json.dumps(idle_meta) + "\n").encode("utf-8"))
            os.fsync(self._fd)
        except Exception:
            pass
        try:
            _unlock(self._fd)
        finally:
            os.close(self._fd)
            self._fd = None

    def __enter__(self) -> "GPULockLease":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()

    async def __aenter__(self) -> "GPULockLease":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        self.release()


class GPUResourceArbiter:
    """Coordinates exclusive GPU access and mutual engine eviction across all AZARK processes."""

    def __init__(self, lock_path: Optional[str | Path] = None):
        self.lock_path = Path(lock_path) if lock_path else DEFAULT_GPU_LOCK_PATH

    def _try_open_and_lock(self) -> Optional[int]:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR, 0o644)
        if _try_lock_exclusive(fd):
            return fd
        os.close(fd)
        return None

    def _prepare_engine_handoff(self, engine: str, prev_engine: Optional[str], evict_other: bool) -> None:
        if not evict_other:
            return
        eng = engine.strip().lower()
        if eng == "airllm":
            evict_ollama_models_sync()
        elif eng == "ollama" and prev_engine == "airllm":
            terminate_stray_airllm_workers()

    def _finalize_lease(self, fd: int, owner: str, engine: str, evict_other: bool) -> GPULockLease:
        prev_engine: Optional[str] = None
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            raw = os.read(fd, 1024).decode("utf-8", errors="ignore").strip()
            if raw:
                prev = json.loads(raw)
                prev_engine = prev.get("engine") or prev.get("last_engine")
        except Exception:
            pass

        self._prepare_engine_handoff(engine=engine, prev_engine=prev_engine, evict_other=evict_other)

        meta = {
            "locked": True,
            "pid": os.getpid(),
            "owner": owner,
            "engine": engine.strip().lower(),
            "acquired_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, (json.dumps(meta) + "\n").encode("utf-8"))
        os.fsync(fd)
        return GPULockLease(fd=fd, lock_path=self.lock_path, meta=meta)

    def acquire(
        self,
        owner: str,
        engine: str,
        timeout_s: float = 45.0,
        poll_s: float = 0.2,
        evict_other: bool = True,
    ) -> GPULockLease:
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        while True:
            fd = self._try_open_and_lock()
            if fd is not None:
                return self._finalize_lease(fd, owner=owner, engine=engine, evict_other=evict_other)
            if time.monotonic() >= deadline:
                holder = read_gpu_lock_holder(self.lock_path)
                raise GPULockTimeoutError(
                    f"GPU busy for >{timeout_s:.1f}s while waiting for {owner}/{engine}. Active holder: {holder}"
                )
            time.sleep(poll_s)

    async def async_acquire(
        self,
        owner: str,
        engine: str,
        timeout_s: float = 45.0,
        poll_s: float = 0.2,
        evict_other: bool = True,
    ) -> GPULockLease:
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        while True:
            fd = self._try_open_and_lock()
            if fd is not None:
                return await asyncio.to_thread(self._finalize_lease, fd, owner, engine, evict_other)
            if time.monotonic() >= deadline:
                holder = read_gpu_lock_holder(self.lock_path)
                raise GPULockTimeoutError(
                    f"GPU busy for >{timeout_s:.1f}s while waiting for {owner}/{engine}. Active holder: {holder}"
                )
            await asyncio.sleep(poll_s)
def check_gpu_power_health() -> Dict[str, Any]:
    """Reads live GPU pstate/power/mem-clock to detect HP Linux P5/17W/780MHz power-cap lock."""
    info: Dict[str, Any] = {
        "healthy": True,
        "pstate": "unknown",
        "power_w": -1.0,
        "mem_clock_mhz": -1.0,
        "sw_power_cap_active": False,
        "reason": "ok",
    }
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=pstate,power.draw,clocks.mem,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=5.0,
        ).strip().splitlines()[0]
        pstate, pwr, mem_clk, util = [x.strip() for x in out.split(",")[:4]]
        info["pstate"] = pstate
        info["power_w"] = float(pwr)
        info["mem_clock_mhz"] = float(mem_clk)
        util_f = float(util)

        perf = subprocess.check_output(["nvidia-smi", "-q", "-d", "PERFORMANCE"], text=True, timeout=5.0)
        sw_cap = bool(re.search(r"SW Power Cap\s*:\s*Active", perf))
        info["sw_power_cap_active"] = sw_cap

        if util_f >= 20.0 and (pstate == "P5" or info["mem_clock_mhz"] < 1500.0 or (sw_cap and info["power_w"] < 22.0)):
            info["healthy"] = False
            info["reason"] = f"gpu_power_capped(pstate={pstate},power={info['power_w']}W,mem={info['mem_clock_mhz']}MHz)"
    except Exception as exc:
        info["reason"] = f"probe_unavailable:{exc}"
    return info
