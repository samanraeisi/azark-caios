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
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import IntEnum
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


class Priority(IntEnum):
    """GPU scheduling priority. Lower numeric value = higher scheduling priority."""

    P1_INTERACTIVE = 1  # live user chat & voice (highest)
    P2_MISSION = 2  # durable mission worker & operator tasks
    P3_BACKGROUND = 3  # idle sleep-time consolidation & nightly evolution (yields to P1/P2)


class GPUAcquireTimeoutError(TimeoutError):
    """Raised when ``PriorityGPUArbiter.acquire`` cannot grant the GPU within ``timeout_s``."""


@dataclass
class _PriorityRequest:
    priority: Priority
    caller_id: str
    order: int
    event: asyncio.Event = field(default_factory=asyncio.Event)
    granted: bool = False
    preempted: bool = False
    task: Optional[asyncio.Task[Any]] = None


class PriorityGPUArbiter:
    """In-process async priority arbiter for the single 4 GB VRAM Ollama runtime.

    Serializes GPU access (``max_concurrency=1``) and serves callers in priority
    order. ``P3_BACKGROUND`` defers whenever ``P1_INTERACTIVE`` or ``P2_MISSION``
    is active or queued, and is preempted if P1/P2 arrives while it holds the
    slot. Telemetry snapshots are deterministic and safe for ``SleepGate`` /
    diagnostics to inspect without touching the GPU.
    """

    def __init__(self, max_concurrency: int = 1):
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        self._max_concurrency = int(max_concurrency)
        self._lock = asyncio.Lock()
        # caller_id -> _PriorityRequest for currently granted (active) holders.
        self._active: dict[str, _PriorityRequest] = {}
        self._queue: list[_PriorityRequest] = []
        self._counter = 0
        self._total_preemptions_or_yields = 0

    # ------------------------------------------------------------------ telemetry
    @property
    def max_concurrency(self) -> int:
        return self._max_concurrency

    @property
    def active_priority(self) -> Optional[Priority]:
        """Highest-priority active caller (lowest numeric value), or None."""
        if not self._active:
            return None
        return min(req.priority for req in self._active.values())

    @property
    def queue_depth_by_priority(self) -> dict[Priority, int]:
        depths = {p: 0 for p in Priority}
        for req in self._queue:
            depths[req.priority] += 1
        return depths

    @property
    def total_preemptions_or_yields(self) -> int:
        """Count of times a lower-priority holder yielded to a higher-priority one."""
        return self._total_preemptions_or_yields

    def snapshot(self) -> dict[str, Any]:
        """Deterministic telemetry snapshot for SleepGate / diagnostics."""
        return {
            "max_concurrency": self._max_concurrency,
            "active_priority": self.active_priority.value if self.active_priority is not None else None,
            "active_callers": {cid: req.priority.value for cid, req in self._active.items()},
            "queue_depth_by_priority": {p.value: v for p, v in self.queue_depth_by_priority.items()},
            "queue_depth": len(self._queue),
            "total_preemptions_or_yields": self._total_preemptions_or_yields,
        }

    # ------------------------------------------------------------------ grant logic
    def _highest_priority_waiting(self) -> Optional[_PriorityRequest]:
        """Next request to grant, honoring priority and the P3 deferral rule."""
        if len(self._active) >= self._max_concurrency:
            return None
        p1p2_active = any(
            req.priority in (Priority.P1_INTERACTIVE, Priority.P2_MISSION)
            for req in self._active.values()
        )
        best: Optional[_PriorityRequest] = None
        for req in self._queue:
            # P3 defers while any P1/P2 is active or queued ahead.
            if req.priority == Priority.P3_BACKGROUND and p1p2_active:
                continue
            if best is None or (req.priority, req.order) < (best.priority, best.order):
                best = req
        return best

    def _grant_locked(self, req: _PriorityRequest) -> None:
        # Remove from the wait queue so a released caller cannot be re-granted
        # ahead of other waiters.
        self._queue = [r for r in self._queue if r is not req]
        req.granted = True
        self._active[req.caller_id] = req
        req.event.set()

    def _revoke_locked(self, caller_id: str) -> None:
        self._active.pop(caller_id, None)

    def _preempt_p3_locked(self) -> None:
        """Preempt one active P3_BACKGROUND holder so a P1/P2 caller can take the slot."""
        for caller_id, active_req in list(self._active.items()):
            if active_req.priority == Priority.P3_BACKGROUND:
                self._revoke_locked(caller_id)
                active_req.preempted = True
                if active_req.task is not None and not active_req.task.done():
                    active_req.task.cancel()
                self._total_preemptions_or_yields += 1
                break

    def _try_grant_locked(self) -> None:
        while len(self._active) < self._max_concurrency:
            req = self._highest_priority_waiting()
            if req is None:
                return
            self._grant_locked(req)

    # ------------------------------------------------------------------ public API
    @asynccontextmanager
    async def acquire(
        self,
        priority: Priority,
        caller_id: str,
        timeout_s: float = 30.0,
    ):
        """Async context manager granting serialized GPU access by priority.

        Usage::

            async with arbiter.acquire(Priority.P1_INTERACTIVE, caller_id="chat-1"):
                # run inference on the 4 GB VRAM runtime
                ...
        """
        priority = Priority(priority)
        req = _PriorityRequest(
            priority=priority, caller_id=caller_id, order=self._counter
        )
        self._counter += 1
        req.task = asyncio.current_task()

        async with self._lock:
            self._queue.append(req)
            # A P1/P2 caller preempts an active P3_BACKGROUND holder.
            if req.priority in (Priority.P1_INTERACTIVE, Priority.P2_MISSION):
                self._preempt_p3_locked()
            self._try_grant_locked()

        try:
            await asyncio.wait_for(req.event.wait(), timeout=max(0.0, float(timeout_s)))
        except asyncio.TimeoutError as exc:
            async with self._lock:
                if not req.granted:
                    self._queue = [r for r in self._queue if r is not req]
                    self._try_grant_locked()
            raise GPUAcquireTimeoutError(
                f"GPU not granted to {caller_id!r} at {priority.name} within {timeout_s}s"
            ) from exc

        if req.preempted:
            async with self._lock:
                self._revoke_locked(caller_id)
                self._try_grant_locked()
            raise GPUAcquireTimeoutError(
                f"GPU slot for {caller_id!r} at {priority.name} was preempted by higher priority"
            )

        try:
            yield
        finally:
            async with self._lock:
                self._revoke_locked(caller_id)
                for r in self._queue:
                    if r.caller_id == caller_id:
                        r.granted = False
                self._try_grant_locked()

