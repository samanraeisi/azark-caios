"""
AZARK OS — Cross-Process GPU Resource Arbiter.
Serializes GPU inference across FastAPI, Ollama, AirLLM, CLI scripts, and MissionRunner
using a kernel-managed flock queue with bounded timeouts, mutual VRAM eviction, and
process-group termination helpers so no request hangs or collides on the 4GB RTX 2050.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import re
import signal
import subprocess
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import IntEnum
from pathlib import Path
from typing import Any, Callable, Dict, Literal, Optional, cast
from uuid import uuid4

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
    """Compatibility facade over the process-wide priority GPU governor."""

    def __init__(self, lock_path: Optional[str | Path] = None):
        self.governor = get_gpu_governor(lock_path)
        self.lock_path = Path(lock_path) if lock_path else self.governor.lock_path

    def snapshot(self) -> Dict[str, Any]:
        return self.governor.snapshot()

    def status_snapshot(self) -> Dict[str, Any]:
        return self.governor.status_snapshot()

    def acquire(
        self,
        owner: str,
        engine: str,
        timeout_s: float = 45.0,
        poll_s: float = 0.2,
        evict_other: bool = True,
    ) -> GPULease | _ReentrantGPULockLease:
        active_lease = _get_reentrant_gpu_lease()
        if active_lease is not None and active_lease._allow_legacy_reentrancy:
            if evict_other:
                active_lease.handoff_sync(engine)
            return _ReentrantGPULockLease(active_lease)
        lease = self.governor.acquire_sync_lease(
            priority=_legacy_priority(owner),
            caller_id=owner,
            backend_kind=_legacy_backend(engine),
            timeout_s=timeout_s,
            poll_s=poll_s,
            evict_other=evict_other,
            allow_reentrant=False,
        )
        lease._allow_legacy_reentrancy = False
        return lease

    async def async_acquire(
        self,
        owner: str,
        engine: str,
        timeout_s: float = 45.0,
        poll_s: float = 0.2,
        evict_other: bool = True,
    ) -> GPULease | _ReentrantGPULockLease:
        active_lease = _get_reentrant_gpu_lease()
        if active_lease is not None and active_lease._allow_legacy_reentrancy:
            if evict_other:
                await active_lease.handoff_async(engine)
            return _ReentrantGPULockLease(active_lease)
        lease = await self.governor.acquire_async_lease(
            priority=_legacy_priority(owner),
            caller_id=owner,
            backend_kind=_legacy_backend(engine),
            timeout_s=timeout_s,
            poll_s=poll_s,
            evict_other=evict_other,
            allow_reentrant=False,
        )
        lease._allow_legacy_reentrancy = False
        return lease


def _legacy_backend(engine: str) -> BackendKind:
    normalized = engine.strip().lower()
    return cast(BackendKind, normalized if normalized in {"ollama", "airllm", "training"} else "general")


def _legacy_priority(owner: str) -> "Priority":
    lowered = owner.lower()
    if any(marker in lowered for marker in ("distill", "nightly", "background", "evaluation", "eval")):
        return Priority.P3_BACKGROUND
    return Priority.P2_MISSION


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


class GPUAcquireTimeoutError(GPULockTimeoutError):
    """Raised when ``PriorityGPUArbiter.acquire`` cannot grant the GPU within ``timeout_s``."""


class PriorityGPUArbiter:
    """Compatibility facade over the same governor used by legacy GPU callers."""

    def __init__(
        self,
        max_concurrency: int = 1,
        lock_path: Optional[str | Path] = None,
    ):
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        if max_concurrency != 1:
            raise ValueError("The unified GPU governor supports one device lease at a time.")
        self._max_concurrency = int(max_concurrency)
        self.governor = get_gpu_governor(lock_path)
        self._preemption_baseline = self.governor.snapshot()["total_preemptions_or_yields"]

    # ------------------------------------------------------------------ telemetry
    @property
    def max_concurrency(self) -> int:
        return self._max_concurrency

    @property
    def active_priority(self) -> Optional[Priority]:
        """Highest-priority active caller (lowest numeric value), or None."""
        priority = self.governor.snapshot()["active_priority"]
        return Priority(priority) if priority is not None else None

    @property
    def queue_depth_by_priority(self) -> dict[Priority, int]:
        snapshot = self.governor.snapshot()["queue_depth_by_priority"]
        return {priority: snapshot[priority.value] for priority in Priority}

    @property
    def total_preemptions_or_yields(self) -> int:
        """Count of times a lower-priority holder yielded to a higher-priority one."""
        return max(
            0,
            self.governor.snapshot()["total_preemptions_or_yields"] - self._preemption_baseline,
        )

    def snapshot(self) -> dict[str, Any]:
        """Deterministic telemetry snapshot for SleepGate / diagnostics."""
        snapshot = self.governor.snapshot()
        active = snapshot["active_lease"]
        return {
            "max_concurrency": self._max_concurrency,
            "active_priority": snapshot["active_priority"],
            "active_callers": (
                {active["caller_id"]: active["priority"]} if active is not None else {}
            ),
            "queue_depth_by_priority": snapshot["queue_depth_by_priority"],
            "queue_depth": snapshot["queue_depth"],
            "total_preemptions_or_yields": self.total_preemptions_or_yields,
        }

    def status_snapshot(self) -> dict[str, Any]:
        """Return the shared governor telemetry under stable contract names."""
        return self.governor.status_snapshot()

    @asynccontextmanager
    async def acquire(
        self,
        priority: Priority,
        caller_id: str,
        timeout_s: float = 30.0,
    ):
        async with self.governor.acquire(
            priority=Priority(priority),
            caller_id=caller_id,
            backend_kind="general",
            timeout_s=timeout_s,
        ) as lease:
            yield lease


BackendKind = Literal["ollama", "airllm", "training", "general"]
_current_gpu_lease: contextvars.ContextVar[Optional["GPULease"]] = contextvars.ContextVar(
    "azark_current_gpu_lease",
    default=None,
)


@dataclass
class _GovernorRequest:
    priority: Priority
    caller_id: str
    order: int
    task: Optional[asyncio.Task[Any]] = None
    loop: Optional[asyncio.AbstractEventLoop] = None
    granted: bool = False
    preempted: bool = False
    evict_other: bool = True
    yield_requested: threading.Event = field(default_factory=threading.Event)


class _ReentrantGPULockLease:
    """Compatibility handle for legacy arbiter calls inside a governor lease."""

    def __init__(self, lease: "GPULease"):
        self._lease = lease
        self.meta = lease._metadata()

    def release(self) -> None:
        return

    def __enter__(self) -> "_ReentrantGPULockLease":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()

    async def __aenter__(self) -> "_ReentrantGPULockLease":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        self.release()


def _get_reentrant_gpu_lease() -> Optional["GPULease"]:
    lease = _current_gpu_lease.get()
    if lease is None or not lease.is_valid:
        return None
    if lease._execution_task is not None:
        try:
            return lease if asyncio.current_task() is lease._execution_task else None
        except RuntimeError:
            return None
    return lease if lease._thread_id == threading.get_ident() else None


@dataclass
class GPULease:
    """Typed, re-entrant lease for the single shared local GPU device."""

    lease_id: str
    priority: Priority
    caller_id: str
    backend_kind: BackendKind
    pid: int
    acquired_at: datetime
    expires_at: datetime
    _governor: "UnifiedGPUGovernor" = field(repr=False)
    _request: _GovernorRequest = field(repr=False)
    _fd: Optional[int] = field(repr=False)
    _execution_task: Optional[asyncio.Task[Any]] = field(default=None, repr=False)
    _thread_id: int = field(default_factory=threading.get_ident, repr=False)
    _released: bool = field(default=False, repr=False)
    _context_token: Optional[contextvars.Token[Optional["GPULease"]]] = field(default=None, repr=False)
    _allow_legacy_reentrancy: bool = field(default=True, repr=False)

    @property
    def is_valid(self) -> bool:
        return not self._released and self._fd is not None

    @property
    def meta(self) -> dict[str, Any]:
        """Legacy metadata view retained for existing GPUResourceArbiter callers."""
        return self._metadata()

    @property
    def yield_requested(self) -> threading.Event:
        """Signal set when a higher-priority request needs this lease to yield."""
        return self._request.yield_requested

    def _metadata(self) -> dict[str, Any]:
        return {
            "locked": True,
            "lease_id": self.lease_id,
            "priority": self.priority.value,
            "caller_id": self.caller_id,
            "pid": self.pid,
            "acquired_at": self.acquired_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "backend_kind": self.backend_kind,
            "owner": self.caller_id,
            "engine": self.backend_kind,
        }

    def handoff_sync(self, backend_kind: str) -> None:
        self._governor._handoff(self, backend_kind)

    async def handoff_async(self, backend_kind: str) -> None:
        await asyncio.to_thread(self._governor._handoff, self, backend_kind)

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        token, self._context_token = self._context_token, None
        if token is not None:
            try:
                _current_gpu_lease.reset(token)
            except ValueError:
                logger.debug("GPU lease context token was released from a different context.")
        fd, self._fd = self._fd, None
        self._governor._release_lease(self, fd)

    def __enter__(self) -> "GPULease":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()

    async def __aenter__(self) -> "GPULease":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        self.release()


class UnifiedGPUGovernor:
    """Single-device priority scheduler with cross-process, crash-recoverable leases."""

    _BACKEND_KINDS = frozenset({"ollama", "airllm", "training", "general"})

    def __init__(
        self,
        lock_path: Optional[str | Path] = None,
        *,
        max_concurrency: int = 1,
        lease_ttl_s: float = 300.0,
        poll_s: float = 0.02,
        handoff_handler: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        if max_concurrency != 1:
            raise ValueError("UnifiedGPUGovernor requires max_concurrency=1.")
        if lease_ttl_s <= 0 or poll_s <= 0:
            raise ValueError("lease_ttl_s and poll_s must be positive.")
        configured_path = lock_path or os.getenv("AZARK_GPU_LOCK_PATH")
        self.lock_path = Path(configured_path) if configured_path else DEFAULT_GPU_LOCK_PATH
        self.max_concurrency = 1
        self.lease_ttl_s = float(lease_ttl_s)
        self.poll_s = float(poll_s)
        self._handoff_handler = handoff_handler
        self._condition = threading.Condition(threading.RLock())
        self._queue: list[_GovernorRequest] = []
        self._active_request: Optional[_GovernorRequest] = None
        self._active_lease: Optional[GPULease] = None
        self._order = 0
        self._total_preemptions_or_yields = 0
        self._stale_leases_recovered = 0
        self._handoffs = 0
        _register_gpu_governor(self)

    def _validate_backend_kind(self, backend_kind: str) -> BackendKind:
        if backend_kind not in self._BACKEND_KINDS:
            raise ValueError(f"Unsupported GPU backend kind: {backend_kind!r}")
        return cast(BackendKind, backend_kind)

    def _new_request(
        self,
        priority: Priority,
        caller_id: str,
        *,
        async_request: bool,
        evict_other: bool = True,
    ) -> _GovernorRequest:
        if not caller_id.strip():
            raise ValueError("caller_id must not be empty.")
        if async_request:
            task = asyncio.current_task()
            loop = asyncio.get_running_loop()
        else:
            task = None
            loop = None
        with self._condition:
            request = _GovernorRequest(
                priority=Priority(priority),
                caller_id=caller_id,
                order=self._order,
                task=task,
                loop=loop,
                evict_other=evict_other,
            )
            self._order += 1
            self._queue.append(request)
            active = self._active_request
            if (
                active is not None
                and active.priority == Priority.P3_BACKGROUND
                and request.priority in (Priority.P1_INTERACTIVE, Priority.P2_MISSION)
                and not active.preempted
            ):
                active.preempted = True
                active.yield_requested.set()
                self._total_preemptions_or_yields += 1
                if active.task is not None and active.loop is not None:
                    active.loop.call_soon_threadsafe(active.task.cancel)
            self._grant_next_locked()
            self._condition.notify_all()
        return request

    def _grant_next_locked(self) -> None:
        if self._active_request is not None:
            return
        self._queue = [request for request in self._queue if not request.preempted]
        if not self._queue:
            return
        request = min(self._queue, key=lambda item: (item.priority, item.order))
        self._queue.remove(request)
        request.granted = True
        self._active_request = request

    def _drop_request(
        self,
        request: _GovernorRequest,
        lease: Optional[GPULease] = None,
    ) -> None:
        with self._condition:
            self._queue = [item for item in self._queue if item is not request]
            if self._active_request is request:
                self._active_request = None
            if lease is not None and self._active_lease is lease:
                self._active_lease = None
            self._grant_next_locked()
            self._condition.notify_all()

    async def _wait_for_slot_async(self, request: _GovernorRequest, deadline: float) -> None:
        while True:
            with self._condition:
                if request.granted:
                    return
                if request.preempted:
                    raise GPUAcquireTimeoutError(
                        f"GPU request for {request.caller_id!r} was preempted."
                    )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                with self._condition:
                    holder = (
                        self._active_request.caller_id
                        if self._active_request is not None
                        else "unknown"
                    )
                raise GPUAcquireTimeoutError(
                    f"GPU not granted to {request.caller_id!r} at "
                    f"{request.priority.name} within the requested timeout. "
                    f"Active holder: {holder}"
                )
            await asyncio.sleep(min(self.poll_s, remaining))

    def _wait_for_slot_sync(self, request: _GovernorRequest, deadline: float) -> None:
        with self._condition:
            while not request.granted:
                if request.preempted:
                    raise GPUAcquireTimeoutError(
                        f"GPU request for {request.caller_id!r} was preempted."
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    holder = (
                        self._active_request.caller_id
                        if self._active_request is not None
                        else "unknown"
                    )
                    raise GPUAcquireTimeoutError(
                        f"GPU not granted to {request.caller_id!r} at "
                        f"{request.priority.name} within the requested timeout. "
                        f"Active holder: {holder}"
                    )
                self._condition.wait(timeout=remaining)

    @staticmethod
    def _read_metadata_fd(fd: int) -> dict[str, Any]:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            raw = os.read(fd, 8192).decode("utf-8", errors="strict").strip()
            value = json.loads(raw) if raw else {}
            return value if isinstance(value, dict) else {}
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return {}

    @staticmethod
    def _pid_is_alive(pid: Any) -> bool:
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return True

    @classmethod
    def _metadata_is_stale(cls, metadata: dict[str, Any]) -> bool:
        if not metadata.get("locked"):
            return False
        pid_alive = cls._pid_is_alive(metadata.get("pid"))
        raw_expiry = metadata.get("expires_at")
        expired = False
        if isinstance(raw_expiry, str):
            try:
                expiry = datetime.fromisoformat(raw_expiry.replace("Z", "+00:00"))
                if expiry.tzinfo is None:
                    expiry = expiry.replace(tzinfo=timezone.utc)
                expired = datetime.now(timezone.utc) >= expiry
            except ValueError:
                expired = True
        return not pid_alive or expired

    def _lock_fd(self) -> int:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        if _try_lock_exclusive(fd):
            return fd
        os.close(fd)
        return -1

    @staticmethod
    def _write_fd(fd: int, metadata: dict[str, Any]) -> None:
        encoded = (json.dumps(metadata, sort_keys=True) + "\n").encode("utf-8")
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, encoded)
        os.fsync(fd)

    def _default_handoff(self, previous: str, current: str) -> None:
        if self._handoff_handler is not None:
            self._handoff_handler(previous, current)
        elif previous == "ollama" and current == "airllm":
            evict_ollama_models_sync()
        elif previous == "airllm" and current == "ollama":
            terminate_stray_airllm_workers()

    def _finalize_fd(
        self,
        fd: int,
        request: _GovernorRequest,
        backend_kind: BackendKind,
    ) -> tuple[int, dict[str, Any]]:
        previous = self._read_metadata_fd(fd)
        if self._metadata_is_stale(previous):
            with self._condition:
                self._stale_leases_recovered += 1
        previous_backend = str(
            previous.get("backend_kind")
            or previous.get("engine")
            or previous.get("last_backend_kind")
            or previous.get("last_engine")
            or ""
        ).lower()
        try:
            if request.evict_other and previous_backend and previous_backend != backend_kind:
                self._default_handoff(previous_backend, backend_kind)
                with self._condition:
                    self._handoffs += 1
            now = datetime.now(timezone.utc)
            lease_id = uuid4().hex
            metadata = {
                "locked": True,
                "lease_id": lease_id,
                "priority": request.priority.value,
                "caller_id": request.caller_id,
                "pid": os.getpid(),
                "acquired_at": now.isoformat(),
                "expires_at": (now + timedelta(seconds=self.lease_ttl_s)).isoformat(),
                "backend_kind": backend_kind,
                "owner": request.caller_id,
                "engine": backend_kind,
            }
            self._write_fd(fd, metadata)
            return fd, metadata
        except Exception:
            try:
                _unlock(fd)
            finally:
                os.close(fd)
            raise

    def _acquire_file_sync(
        self,
        request: _GovernorRequest,
        backend_kind: BackendKind,
        deadline: float,
        poll_s: Optional[float] = None,
    ) -> tuple[int, dict[str, Any]]:
        while True:
            fd = self._lock_fd()
            if fd >= 0:
                return self._finalize_fd(fd, request, backend_kind)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                holder = read_gpu_lock_holder(self.lock_path)
                raise GPULockTimeoutError(
                    f"Cross-process GPU lease unavailable for {request.caller_id!r}: {holder}"
                )
            time.sleep(min(poll_s or self.poll_s, remaining))

    async def _acquire_file_async(
        self,
        request: _GovernorRequest,
        backend_kind: BackendKind,
        deadline: float,
        poll_s: Optional[float] = None,
    ) -> tuple[int, dict[str, Any]]:
        while True:
            fd = self._lock_fd()
            if fd >= 0:
                return self._finalize_fd(fd, request, backend_kind)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                holder = read_gpu_lock_holder(self.lock_path)
                raise GPULockTimeoutError(
                    f"Cross-process GPU lease unavailable for {request.caller_id!r}: {holder}"
                )
            await asyncio.sleep(min(poll_s or self.poll_s, remaining))

    def _make_lease(
        self,
        request: _GovernorRequest,
        fd: int,
        metadata: dict[str, Any],
        backend_kind: BackendKind,
    ) -> GPULease:
        try:
            task = asyncio.current_task()
        except RuntimeError:
            task = None
        acquired = datetime.fromisoformat(metadata["acquired_at"])
        expires = datetime.fromisoformat(metadata["expires_at"])
        lease = GPULease(
            lease_id=metadata["lease_id"],
            priority=request.priority,
            caller_id=request.caller_id,
            backend_kind=backend_kind,
            pid=os.getpid(),
            acquired_at=acquired,
            expires_at=expires,
            _governor=self,
            _request=request,
            _fd=fd,
            _execution_task=task,
        )
        with self._condition:
            self._active_lease = lease
        return lease

    def _handoff(self, lease: GPULease, backend_kind: str) -> None:
        current = self._validate_backend_kind(backend_kind)
        if not lease.is_valid:
            raise GPULockTimeoutError("Cannot hand off an expired or released GPU lease.")
        previous = lease.backend_kind
        if previous == current:
            return
        self._default_handoff(previous, current)
        lease.backend_kind = current
        fd = lease._fd
        if fd is None:
            raise GPULockTimeoutError("GPU lease was released during backend handoff.")
        try:
            self._write_fd(fd, lease._metadata())
        except Exception:
            lease.backend_kind = previous
            raise
        with self._condition:
            self._handoffs += 1

    def _release_lease(self, lease: GPULease, fd: Optional[int]) -> None:
        try:
            if fd is not None:
                metadata = {
                    "locked": False,
                    "last_lease_id": lease.lease_id,
                    "last_backend_kind": lease.backend_kind,
                    "last_engine": lease.backend_kind,
                    "released_at": datetime.now(timezone.utc).isoformat(),
                }
                try:
                    self._write_fd(fd, metadata)
                except OSError:
                    logger.exception("Could not write released GPU lease metadata.")
                try:
                    _unlock(fd)
                finally:
                    os.close(fd)
        finally:
            self._drop_request(lease._request, lease)

    async def acquire_async_lease(
        self,
        priority: Priority,
        caller_id: str,
        backend_kind: BackendKind,
        *,
        timeout_s: float = 30.0,
        poll_s: Optional[float] = None,
        evict_other: bool = True,
        allow_reentrant: bool = True,
    ) -> GPULease:
        backend = self._validate_backend_kind(backend_kind)
        priority = Priority(priority)
        reentrant = _get_reentrant_gpu_lease()
        if reentrant is not None and allow_reentrant and reentrant._allow_legacy_reentrancy:
            await reentrant.handoff_async(backend)
            return reentrant

        request = self._new_request(
            priority,
            caller_id,
            async_request=True,
            evict_other=evict_other,
        )
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        fd: Optional[int] = None
        try:
            await self._wait_for_slot_async(request, deadline)
            fd, metadata = await self._acquire_file_async(request, backend, deadline, poll_s)
            lease = self._make_lease(request, fd, metadata, backend)
            fd = None
            lease._context_token = _current_gpu_lease.set(lease)
            return lease
        except BaseException:
            if fd is not None:
                try:
                    _unlock(fd)
                finally:
                    os.close(fd)
            self._drop_request(request)
            raise

    def acquire_sync_lease(
        self,
        priority: Priority,
        caller_id: str,
        backend_kind: BackendKind,
        *,
        timeout_s: float = 30.0,
        poll_s: Optional[float] = None,
        evict_other: bool = True,
        allow_reentrant: bool = True,
    ) -> GPULease:
        backend = self._validate_backend_kind(backend_kind)
        priority = Priority(priority)
        reentrant = _get_reentrant_gpu_lease()
        if reentrant is not None and allow_reentrant and reentrant._allow_legacy_reentrancy:
            reentrant.handoff_sync(backend)
            return reentrant

        request = self._new_request(
            priority,
            caller_id,
            async_request=False,
            evict_other=evict_other,
        )
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        fd: Optional[int] = None
        try:
            self._wait_for_slot_sync(request, deadline)
            fd, metadata = self._acquire_file_sync(request, backend, deadline, poll_s)
            lease = self._make_lease(request, fd, metadata, backend)
            fd = None
            lease._context_token = _current_gpu_lease.set(lease)
            return lease
        except BaseException:
            if fd is not None:
                try:
                    _unlock(fd)
                finally:
                    os.close(fd)
            self._drop_request(request)
            raise

    @asynccontextmanager
    async def acquire(
        self,
        priority: Priority,
        caller_id: str,
        backend_kind: BackendKind,
        *,
        timeout_s: float = 30.0,
        evict_other: bool = True,
    ):
        reentrant = _get_reentrant_gpu_lease()
        if reentrant is not None and reentrant._allow_legacy_reentrancy:
            if evict_other:
                await reentrant.handoff_async(backend_kind)
            yield reentrant
            return
        lease = await self.acquire_async_lease(
            priority,
            caller_id,
            backend_kind,
            timeout_s=timeout_s,
            evict_other=evict_other,
        )
        try:
            yield lease
        finally:
            lease.release()

    @contextmanager
    def sync_acquire(
        self,
        priority: Priority,
        caller_id: str,
        backend_kind: BackendKind,
        *,
        timeout_s: float = 30.0,
        evict_other: bool = True,
    ):
        reentrant = _get_reentrant_gpu_lease()
        if reentrant is not None and reentrant._allow_legacy_reentrancy:
            if evict_other:
                reentrant.handoff_sync(backend_kind)
            yield reentrant
            return
        lease = self.acquire_sync_lease(
            priority,
            caller_id,
            backend_kind,
            timeout_s=timeout_s,
            evict_other=evict_other,
        )
        try:
            yield lease
        finally:
            lease.release()

    def snapshot(self) -> dict[str, Any]:
        with self._condition:
            depths = {priority.value: 0 for priority in Priority}
            for request in self._queue:
                depths[request.priority.value] += 1
            lease = self._active_lease
            active = None
            if lease is not None and lease.is_valid:
                active = {
                    "lease_id": lease.lease_id,
                    "priority": lease.priority.value,
                    "caller_id": lease.caller_id,
                    "backend_kind": lease.backend_kind,
                    "pid": lease.pid,
                }
            return {
                "active_lease": active,
                "active_priority": (
                    self._active_request.priority.value
                    if self._active_request is not None
                    else None
                ),
                "queue_depth_by_priority": depths,
                "queue_depth": len(self._queue),
                "total_preemptions_or_yields": self._total_preemptions_or_yields,
                "stale_leases_recovered": self._stale_leases_recovered,
                "handoffs": self._handoffs,
            }

    def status_snapshot(self) -> dict[str, Any]:
        """Return the shared governor telemetry under stable contract names."""
        snapshot = self.snapshot()
        active = snapshot["active_lease"]
        return {
            "active_holder": active["caller_id"] if active is not None else None,
            "active_priority": snapshot["active_priority"],
            "queue_depth_by_priority": snapshot["queue_depth_by_priority"],
            "preemptions": snapshot["total_preemptions_or_yields"],
            "stale_leases_recovered": snapshot["stale_leases_recovered"],
        }


_gpu_governor_lock = threading.RLock()
_gpu_governor: Optional[UnifiedGPUGovernor] = None
_gpu_governors_by_path: dict[str, UnifiedGPUGovernor] = {}


def _governor_path_key(lock_path: Optional[str | Path] = None) -> str:
    configured = lock_path or os.getenv("AZARK_GPU_LOCK_PATH") or DEFAULT_GPU_LOCK_PATH
    return str(Path(configured).expanduser().resolve())


def _register_gpu_governor(governor: UnifiedGPUGovernor) -> None:
    with _gpu_governor_lock:
        _gpu_governors_by_path.setdefault(_governor_path_key(governor.lock_path), governor)


def get_gpu_governor(lock_path: Optional[str | Path] = None) -> UnifiedGPUGovernor:
    """Return the process-wide governor authority for a lockfile path."""
    global _gpu_governor
    key = _governor_path_key(lock_path)
    with _gpu_governor_lock:
        if lock_path is None and _gpu_governor is not None:
            return _gpu_governor
        governor = _gpu_governors_by_path.get(key)
        if governor is None:
            governor = UnifiedGPUGovernor(lock_path=key)
            _gpu_governors_by_path[key] = governor
        if lock_path is None:
            _gpu_governor = governor
        return governor


def set_gpu_governor(governor: Optional[UnifiedGPUGovernor]) -> None:
    """Inject a governor for application wiring and deterministic test isolation."""
    global _gpu_governor
    with _gpu_governor_lock:
        _gpu_governor = governor
        if governor is None:
            _gpu_governors_by_path.pop(_governor_path_key(), None)
        else:
            _gpu_governors_by_path[_governor_path_key(governor.lock_path)] = governor


def reset_gpu_governor(governor: Optional[UnifiedGPUGovernor] = None) -> None:
    """Reset the singleton, optionally replacing it with an injected governor."""
    global _gpu_governor
    with _gpu_governor_lock:
        if governor is None:
            _gpu_governor = None
            _gpu_governors_by_path.clear()
        else:
            _gpu_governor = governor
            _gpu_governors_by_path[_governor_path_key(governor.lock_path)] = governor


__all__ = [
    "BackendKind",
    "GPUAcquireTimeoutError",
    "GPUResourceArbiter",
    "GPULease",
    "GPULockLease",
    "GPULockTimeoutError",
    "Priority",
    "PriorityGPUArbiter",
    "UnifiedGPUGovernor",
    "evict_ollama_models_sync",
    "get_gpu_governor",
    "read_gpu_lock_holder",
    "reset_gpu_governor",
    "set_gpu_governor",
]

