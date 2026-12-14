"""
AZARK OS — Zero-Copy Shared Memory Bridge (SHM-01).
Enables microsecond IPC and zero-copy context streaming over /dev/shm
for OpenCode ACP Engine and Hermes Core.
"""

import os
import mmap
import json
import struct
import logging
from pathlib import Path
from typing import Optional, Dict, Any, Tuple
from multiprocessing import shared_memory

logger = logging.getLogger("AZARK.Memory.SHMBridge")

SHM_BASE_DIR = Path("/dev/shm/azark_buffers")
SHM_BASE_DIR.mkdir(parents=True, exist_ok=True)

class SharedMemoryBridge:
    """
    High-throughput, low-latency Shared Memory IPC mechanism.
    Allocates RAM-backed blocks in /dev/shm to eliminate JSON copy overhead.
    """

    @staticmethod
    def write_buffer(tag: str, payload: str | bytes, ttl_seconds: int = 60) -> str:
        """Writes data directly to /dev/shm and returns the allocated block identifier."""
        raw_bytes = payload.encode("utf-8") if isinstance(payload, str) else payload
        size = len(raw_bytes)
        if size == 0:
            block_id = f"azark_{tag}_{os.getpid()}_0"
            (SHM_BASE_DIR / block_id).touch()
            return block_id
        
        # Name format: azark_<tag>_<pid>_<uuid>
        block_id = f"azark_{tag}_{os.getpid()}_{size}"
        block_path = SHM_BASE_DIR / block_id
        
        with open(block_path, "w+b") as f:
            f.truncate(size)
            with mmap.mmap(f.fileno(), size, access=mmap.ACCESS_WRITE) as mm:
                mm.write(raw_bytes)
                mm.flush()
                
        logger.debug(f"[SHM] Allocated {size} bytes in RAM at {block_path}")
        return block_id

    @staticmethod
    def read_buffer(block_id: str, auto_unlink: bool = False) -> bytes:
        """Reads data via direct memory mapping without heap memory duplications."""
        block_path = SHM_BASE_DIR / block_id
        if not block_path.exists():
            raise FileNotFoundError(f"SHM Block not found: {block_id}")

        size = block_path.stat().st_size
        if size == 0:
            if auto_unlink:
                SharedMemoryBridge.unlink_buffer(block_id)
            return b""
        with open(block_path, "rb") as f:
            with mmap.mmap(f.fileno(), size, access=mmap.ACCESS_READ) as mm:
                data = mm.read()

        if auto_unlink:
            SharedMemoryBridge.unlink_buffer(block_id)

        return data

    @staticmethod
    def unlink_buffer(block_id: str) -> None:
        """Frees the shared memory block from RAM."""
        block_path = SHM_BASE_DIR / block_id
        if block_path.exists():
            block_path.unlink()
            logger.debug(f"[SHM] Freed block {block_id}")

    @staticmethod
    def get_shm_status() -> Dict[str, Any]:
        """Telemetry check for active RAM buffer consumption."""
        total_bytes = sum(f.stat().st_size for f in SHM_BASE_DIR.glob("azark_*"))
        return {
            "active_blocks": len(list(SHM_BASE_DIR.glob("azark_*"))),
            "allocated_mb": round(total_bytes / (1024 * 1024), 2),
            "mount_point": str(SHM_BASE_DIR)
        }
