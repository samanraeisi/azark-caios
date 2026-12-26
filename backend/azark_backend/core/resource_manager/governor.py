"""
Hardware Resource Governor and GPU Lease Manager for AZARK OS.
Enforces strict GPU mutual exclusion between Ollama and AirLLM on constrained VRAM.
Preserves stable inode locks and provides reliable Ollama VRAM eviction.
"""

import os
import ctypes
import asyncio
import logging
import tempfile
import subprocess
from pathlib import Path

try:
    import fcntl  # type: ignore
except ImportError:
    fcntl = None  # Windows fallback uses msvcrt

try:
    import msvcrt  # type: ignore
except ImportError:
    msvcrt = None
from dataclasses import dataclass, field
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

import httpx

from core.llm.rahc_schemas import HardwareSnapshot, ResourceState

logger = logging.getLogger("AZARK.ResourceGovernor")


@dataclass
class ResourceBudgetDecision:
    """Explicit admission decision for CPU/RAM or GPU-bound workloads (e.g., ATLAS)."""
    allowed: bool
    reason: str
    snapshot: HardwareSnapshot
    recommended_cpu_threads: int = 2


@dataclass
class EvictionResult:
    """Explicit result of an Ollama VRAM eviction attempt."""
    success: bool
    message: str
    unloaded_models: List[str] = field(default_factory=list)
    snapshot: Optional[HardwareSnapshot] = None

    def __bool__(self) -> bool:
        return self.success

    def __iter__(self):
        yield self.success
        yield self.message


class ResourceGovernor:
    """
    Monitors hardware resources and grants exclusive, crash-resilient GPU leases.
    """

    def __init__(
        self,
        lock_file_path: str = "/tmp/azark_gpu_lease.lock",
        min_free_vram_for_deep_mib: int = 2500,
        ollama_base_url: str = "http://127.0.0.1:11434",
    ):
        if os.name == "nt" and lock_file_path == "/tmp/azark_gpu_lease.lock":
            self.lock_file_path = Path(tempfile.gettempdir()) / "azark_gpu_lease.lock"
        else:
            self.lock_file_path = Path(lock_file_path)
        self.min_free_vram_for_deep_mib = min_free_vram_for_deep_mib
        self.ollama_base_url = os.getenv("OLLAMA_BASE_URL", ollama_base_url).rstrip("/")
        self._async_lock = asyncio.Lock()

    def is_gpu_lease_active(self) -> bool:
        """
        Tests whether an exclusive flock lock is actively held on lock_file_path.
        CRITICAL INVARIANT: Never deletes or unlinks the lock file.
        A stale file without an active flock returns False and does not cause a deadlock.
        """
        if not self.lock_file_path.exists():
            return False

        fd = None
        try:
            fd = os.open(str(self.lock_file_path), os.O_RDWR)
            if fcntl is not None:
                # Probe lock with non-blocking exclusive acquisition (POSIX)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except Exception as unl_err:
                    logger.debug(f"Error unlocking probe fd: {unl_err}")
                return False
            if msvcrt is not None:
                os.lseek(fd, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                except OSError:
                    return True
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except Exception as unl_err:
                    logger.debug(f"Error unlocking Windows probe fd: {unl_err}")
                return False
            return False
        except BlockingIOError:
            # Lock is actively held by another process
            return True
        except (FileNotFoundError, PermissionError) as fs_err:
            logger.debug(f"Filesystem error during lock probe: {fs_err}")
            return False
        except Exception as exc:
            logger.warning(f"Unexpected error probing lock file: {exc}")
            return False
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except Exception:
                    pass

    def _read_linux_swap_breakdown(self) -> Tuple[int, Optional[int]]:
        """Separates compressed zram swap from real disk-backed swap via /proc/swaps."""
        zram_mib = 0
        disk_mib = 0
        try:
            with open("/proc/swaps", "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
            if not lines or not lines[0].startswith("Filename"):
                return 0, None
            for line in lines[1:]:
                parts = line.split()
                if len(parts) < 4:
                    continue
                used_mib = int(parts[3]) // 1024
                if parts[0].startswith("/dev/zram"):
                    zram_mib += used_mib
                else:
                    disk_mib += used_mib
            return zram_mib, disk_mib
        except Exception:
            return 0, None

    def _query_ollama_evictable_vram_mib(self) -> int:
        """Reads reclaimable VRAM currently held by idle Ollama models via /api/ps."""
        if os.getenv("PYTEST_CURRENT_TEST") and os.getenv("AZARK_TEST_ALLOW_OLLAMA_PROBE") != "1":
            return 0
        try:
            resp = httpx.get(f"{self.ollama_base_url}/api/ps", timeout=0.35)
            if resp.status_code != 200:
                return 0
            models = resp.json().get("models", [])
            total_bytes = sum(
                int(m.get("size_vram", 0) or 0)
                for m in models
                if isinstance(m, dict)
            )
            return total_bytes // (1024 * 1024)
        except Exception:
            return 0

    @staticmethod
    def _effective_free_vram_mib(snap: HardwareSnapshot) -> int:
        """Computes usable VRAM including reclaimable Ollama cache minus a 256 MiB safety margin."""
        if snap.ollama_evictable_vram_mib > 256:
            return snap.vram_free_mib + (snap.ollama_evictable_vram_mib - 256)
        return snap.vram_free_mib

    def get_hardware_snapshot(self) -> HardwareSnapshot:
        """Query real-time GPU and host memory metrics using flock-based lease detection."""
        vram_used = 0
        vram_free = 0
        try:
            cmd = ["nvidia-smi", "--query-gpu=memory.used,memory.free", "--format=csv,noheader,nounits"]
            res = subprocess.check_output(cmd, text=True, timeout=2).strip()
            parts = [int(p.strip()) for p in res.split(",")]
            vram_used, vram_free = parts[0], parts[1]
        except Exception as exc:
            logger.warning(f"Could not read VRAM via nvidia-smi: {exc}")

        ram_avail_mib = 0
        swap_used_mib = 0
        if os.name == "nt":
            try:
                class _MEMORYSTATUSEX(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                    ]

                stat = _MEMORYSTATUSEX()
                stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                    ram_avail_mib = int(stat.ullAvailPhys // (1024 * 1024))
                    page_used = max(0, stat.ullTotalPageFile - stat.ullAvailPageFile)
                    phys_used = max(0, stat.ullTotalPhys - stat.ullAvailPhys)
                    swap_used_mib = int(max(0, page_used - phys_used) // (1024 * 1024))
            except Exception as exc:
                logger.warning(f"Could not read Windows memory status: {exc}")
        else:
            try:
                with open("/proc/meminfo", "r", encoding="utf-8") as f:
                    mem_data = {}
                    for line in f:
                        if ":" in line:
                            k, v = line.split(":", 1)
                            mem_data[k.strip()] = int(v.strip().split()[0])
                    ram_avail_mib = mem_data.get("MemAvailable", 0) // 1024
                    swap_total = mem_data.get("SwapTotal", 0) // 1024
                    swap_free = mem_data.get("SwapFree", 0) // 1024
                    swap_used_mib = swap_total - swap_free
            except Exception as exc:
                logger.warning(f"Could not read /proc/meminfo: {exc}")

        zram_swap_used_mib = 0
        disk_swap_used_mib: Optional[int] = None
        if os.name != "nt":
            zram_swap_used_mib, disk_swap_used_mib = self._read_linux_swap_breakdown()
        ollama_evictable_mib = self._query_ollama_evictable_vram_mib()

        return HardwareSnapshot(
            vram_used_mib=vram_used,
            vram_free_mib=vram_free,
            ram_available_mib=ram_avail_mib,
            swap_used_mib=swap_used_mib,
            gpu_lease_locked=self.is_gpu_lease_active(),
            ollama_evictable_vram_mib=ollama_evictable_mib,
            zram_swap_used_mib=zram_swap_used_mib,
            disk_swap_used_mib=disk_swap_used_mib,
        )

    def evaluate_tabular_budget(
        self,
        required_ram_mib: int = 3072,
        require_gpu: bool = False,
        min_free_vram_mib: int = 1800,
        max_swap_used_mib: int = 4096,
    ) -> ResourceBudgetDecision:
        """
        Evaluates whether a tabular ML job can safely run on the current host without
        starving OS RAM or colliding with the single serialized AirLLM GPU worker.
        """
        snap = self.get_hardware_snapshot()
        cpu_count = os.cpu_count() or 2
        recommended_threads = max(1, min(4, cpu_count - 1))

        if snap.ram_available_mib > 0 and snap.ram_available_mib < required_ram_mib:
            return ResourceBudgetDecision(
                allowed=False,
                reason=(
                    f"Insufficient host RAM for tabular job: {snap.ram_available_mib} MiB available, "
                    f"{required_ram_mib} MiB required."
                ),
                snapshot=snap,
                recommended_cpu_threads=recommended_threads,
            )

        # Linux zram-aware swap guardrail: only block when swap is high AND
        # physical available RAM is actually tight (< 4096 MiB). On Fedora/Linux
        # systems with zram, elevated swap usage with >= 4 GiB free RAM is normal.
        ram_tight = snap.ram_available_mib <= 0 or snap.ram_available_mib < 4096
        if snap.disk_swap_used_mib is not None:
            swap_pressured = (
                snap.disk_swap_used_mib > max_swap_used_mib
                or snap.zram_swap_used_mib > 6144
            )
            reported_swap = snap.disk_swap_used_mib if snap.disk_swap_used_mib > max_swap_used_mib else snap.zram_swap_used_mib
        else:
            swap_pressured = snap.swap_used_mib > max_swap_used_mib
            reported_swap = snap.swap_used_mib

        if swap_pressured and ram_tight:
            return ResourceBudgetDecision(
                allowed=False,
                reason=(
                    f"Host swap pressure too high ({reported_swap} MiB > {max_swap_used_mib} MiB) "
                    f"with tight available RAM ({snap.ram_available_mib} MiB); "
                    "blocking tabular execution to prevent thrashing."
                ),
                snapshot=snap,
                recommended_cpu_threads=recommended_threads,
            )

        if require_gpu:
            if snap.gpu_lease_locked:
                return ResourceBudgetDecision(
                    allowed=False,
                    reason="GPU lease is actively held by another worker (single-GPU-worker invariant).",
                    snapshot=snap,
                    recommended_cpu_threads=recommended_threads,
                )
            if snap.vram_free_mib < min_free_vram_mib:
                return ResourceBudgetDecision(
                    allowed=False,
                    reason=(
                        f"Insufficient free VRAM for GPU tabular adapter: {snap.vram_free_mib} MiB free, "
                        f"{min_free_vram_mib} MiB required."
                    ),
                    snapshot=snap,
                    recommended_cpu_threads=recommended_threads,
                )

        return ResourceBudgetDecision(
            allowed=True,
            reason="Hardware budget satisfied for tabular workload.",
            snapshot=snap,
            recommended_cpu_threads=recommended_threads,
        )

    def evaluate_resource_state(self) -> ResourceState:
        """Determine whether hardware is Available, Constrained, or Unavailable (zram & Ollama-evictable aware)."""
        snap = self.get_hardware_snapshot()
        effective_vram = self._effective_free_vram_mib(snap)
        if snap.gpu_lease_locked or effective_vram < 1000 or snap.ram_available_mib < 1500:
            return ResourceState.UNAVAILABLE
        if snap.disk_swap_used_mib is not None:
            swap_pressured = snap.disk_swap_used_mib > 1024 or snap.zram_swap_used_mib > 6144
        else:
            swap_pressured = snap.swap_used_mib > 1024
        if effective_vram < self.min_free_vram_for_deep_mib or swap_pressured:
            return ResourceState.CONSTRAINED
        return ResourceState.AVAILABLE

    async def evict_ollama_vram(
        self,
        timeout_sec: float = 10.0,
        polling_interval_sec: float = 0.5,
    ) -> EvictionResult:
        """
        Discovers loaded Ollama models via /api/ps and unloads each active model with keep_alive=0.
        Verifies actual VRAM recovery via bounded polling. Never terminates the Ollama daemon.
        """
        # Step 1 & 2: Reuse a single AsyncClient to discover and concurrently unload active Ollama models
        loaded_models: List[str] = []
        unloaded_models: List[str] = []
        unload_errors: List[str] = []
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                res = await client.get(f"{self.ollama_base_url}/api/ps")
                if res.status_code == 200:
                    try:
                        data = res.json()
                        raw_models = data.get("models", [])
                        if isinstance(raw_models, list):
                            for item in raw_models:
                                if isinstance(item, dict):
                                    name = item.get("name") or item.get("model")
                                    if name and isinstance(name, str) and name.strip():
                                        loaded_models.append(name.strip())
                                elif isinstance(item, str) and item.strip():
                                    loaded_models.append(item.strip())
                    except Exception as json_err:
                        msg = f"Malformed JSON response from Ollama /api/ps: {json_err}"
                        logger.warning(msg)
                        snap = await asyncio.to_thread(self.get_hardware_snapshot)
                        return EvictionResult(success=False, message=msg, snapshot=snap)
                else:
                    msg = f"Ollama /api/ps returned HTTP {res.status_code}"
                    logger.warning(msg)
                    snap = await asyncio.to_thread(self.get_hardware_snapshot)
                    return EvictionResult(success=False, message=msg, snapshot=snap)

                if loaded_models:
                    logger.info(f"Discovered {len(loaded_models)} active Ollama models: {loaded_models}")

                    async def _unload_one(m_name: str) -> Tuple[Optional[str], Optional[str]]:
                        try:
                            u_res = await client.post(
                                f"{self.ollama_base_url}/api/generate",
                                json={"model": m_name, "keep_alive": 0},
                            )
                            if u_res.status_code == 200:
                                logger.info(f"Unload signal sent for model '{m_name}'.")
                                return m_name, None
                            return None, f"{m_name}: HTTP {u_res.status_code}"
                        except Exception as unl_exc:
                            return None, f"{m_name}: {unl_exc}"

                    unload_outcomes = await asyncio.gather(*(_unload_one(m) for m in loaded_models))
                    for ok_model, err_msg in unload_outcomes:
                        if ok_model is not None:
                            unloaded_models.append(ok_model)
                        elif err_msg is not None:
                            unload_errors.append(err_msg)

                    if unload_errors and not unloaded_models:
                        msg = f"Failed to unload discovered models: {'; '.join(unload_errors)}"
                        snap = await asyncio.to_thread(self.get_hardware_snapshot)
                        return EvictionResult(success=False, message=msg, snapshot=snap)
                else:
                    logger.info("No active models discovered in Ollama /api/ps.")
        except httpx.TimeoutException as te:
            msg = f"Ollama /api/ps request timed out: {te}"
            logger.warning(msg)
            snap = await asyncio.to_thread(self.get_hardware_snapshot)
            return EvictionResult(success=False, message=msg, snapshot=snap)
        except Exception as exc:
            msg = f"Ollama connection error during model discovery: {exc}"
            logger.warning(msg)
            snap = await asyncio.to_thread(self.get_hardware_snapshot)
            return EvictionResult(success=False, message=msg, snapshot=snap)

        # Step 3: Bounded non-blocking polling for actual VRAM threshold recovery
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_sec

        while True:
            latest_snapshot = await asyncio.to_thread(self.get_hardware_snapshot)
            if latest_snapshot.vram_free_mib >= self.min_free_vram_for_deep_mib:
                msg = (
                    f"VRAM threshold satisfied: {latest_snapshot.vram_free_mib} MiB free "
                    f"(Target: {self.min_free_vram_for_deep_mib} MiB)."
                )
                logger.info(msg)
                return EvictionResult(
                    success=True,
                    message=msg,
                    unloaded_models=unloaded_models,
                    snapshot=latest_snapshot,
                )

            if loop.time() >= deadline:
                break

            await asyncio.sleep(polling_interval_sec)

        # Timeout reached without achieving threshold
        fail_msg = (
            f"VRAM recovery threshold not reached after {timeout_sec:.1f}s. "
            f"Observed free VRAM: {latest_snapshot.vram_free_mib} MiB, "
            f"required threshold: {self.min_free_vram_for_deep_mib} MiB."
        )
        logger.warning(fail_msg)
        return EvictionResult(
            success=False,
            message=fail_msg,
            unloaded_models=unloaded_models,
            snapshot=latest_snapshot,
        )

    @asynccontextmanager
    async def acquire_gpu_lease(
        self,
        worker_name: str = "AirLLM-27B",
        evict_vram: bool = True,
        eviction_timeout_sec: float = 10.0,
    ) -> AsyncIterator[HardwareSnapshot]:
        """
        Async context manager acquiring an exclusive file lock on the GPU.
        Never unlinks the lock file. Releases descriptors and locks cleanly in finally.
        """
        async with self._async_lock:
            # 1. Trigger reliable VRAM eviction if requested
            if evict_vram:
                eviction = await self.evict_ollama_vram(timeout_sec=eviction_timeout_sec)
                if not eviction.success:
                    logger.warning(f"Pre-lease eviction warning: {eviction.message}")

            # 2. Acquire non-blocking exclusive file lock on stable inode (POSIX flock / Windows msvcrt)
            self.lock_file_path.parent.mkdir(parents=True, exist_ok=True)
            lock_fd = os.open(str(self.lock_file_path), os.O_CREAT | os.O_RDWR, 0o666)
            try:
                if fcntl is not None:
                    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                elif msvcrt is not None:
                    if os.fstat(lock_fd).st_size == 0:
                        os.write(lock_fd, b"0")
                    os.lseek(lock_fd, 0, os.SEEK_SET)
                    try:
                        msvcrt.locking(lock_fd, msvcrt.LK_NBLCK, 1)
                    except OSError as exc:
                        raise BlockingIOError("GPU lock active on Windows") from exc
            except BlockingIOError as exc:
                os.close(lock_fd)
                raise RuntimeError("GPU is currently locked by another active process.") from exc
            except Exception:
                os.close(lock_fd)
                raise

            try:
                snapshot = await asyncio.to_thread(self.get_hardware_snapshot)
                logger.info(
                    f"[GPU LEASE GRANTED] Worker: {worker_name} | Free VRAM: {snapshot.vram_free_mib} MiB"
                )
                yield snapshot
            finally:
                # 3. Clean unlock and close. INVARIANT: Lock file is never deleted.
                try:
                    if fcntl is not None:
                        fcntl.flock(lock_fd, fcntl.LOCK_UN)
                    elif msvcrt is not None:
                        os.lseek(lock_fd, 0, os.SEEK_SET)
                        msvcrt.locking(lock_fd, msvcrt.LK_UNLCK, 1)
                except Exception as unlock_exc:
                    logger.error(f"Error unlocking GPU lease: {unlock_exc}")
                finally:
                    try:
                        os.close(lock_fd)
                    except Exception as close_exc:
                        logger.error(f"Error closing GPU lease fd: {close_exc}")
                logger.info(f"[GPU LEASE RELEASED] Worker: {worker_name}")
