"""
Package 2 Focused Test Suite: ResourceGovernor Hardening & GPU Lease Reliability.
Validates scenarios T2.1 through T2.10 using mocks and temporary isolated paths.
"""

import sys
import os
import fcntl
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch, MagicMock

# Inject project root for module resolution
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from core.llm.rahc_schemas import HardwareSnapshot, ResourceState
from core.resource_manager.governor import ResourceGovernor, EvictionResult


def mock_snapshot(free_vram: int = 3000, lease_locked: bool = False) -> HardwareSnapshot:
    return HardwareSnapshot(
        vram_used_mib=1000,
        vram_free_mib=free_vram,
        ram_available_mib=8000,
        swap_used_mib=100,
        gpu_lease_locked=lease_locked,
    )


async def run_tests():
    print("\n--- RUNNING PACKAGE 2 GOVERNOR VERIFICATION SUITE ---")
    tmp_dir = Path("/tmp/azark_test_p2")
    tmp_dir.mkdir(parents=True, exist_ok=True)
    lock_path = tmp_dir / "gpu_test.lock"
    if lock_path.exists():
        lock_path.unlink()

    gov = ResourceGovernor(lock_file_path=str(lock_path), min_free_vram_for_deep_mib=2500)

    # ------------------------------------------------------------------
    # T2.1: Empty Ollama Model List
    # ------------------------------------------------------------------
    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get, \
         patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post, \
         patch.object(gov, "get_hardware_snapshot", return_value=mock_snapshot(free_vram=3000)):
        
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"models": []}
        mock_get.return_value = mock_resp

        res = await gov.evict_ollama_vram(timeout_sec=0.1)
        assert res.success is True, f"T2.1 Failed: {res.message}"
        assert len(res.unloaded_models) == 0
        mock_post.assert_not_called()
        print("[PASS] T2.1 — Empty Ollama model list handled as successful no-op.")

    # ------------------------------------------------------------------
    # T2.2: Unload Multiple Models
    # ------------------------------------------------------------------
    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get, \
         patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post, \
         patch.object(gov, "get_hardware_snapshot", return_value=mock_snapshot(free_vram=3000)):

        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {"models": [{"name": "qwen2.5-coder:3b"}, {"name": "llama3:8b"}]}
        )
        mock_post.return_value = MagicMock(status_code=200)

        res = await gov.evict_ollama_vram(timeout_sec=0.1)
        assert res.success is True
        assert res.unloaded_models == ["qwen2.5-coder:3b", "llama3:8b"]
        assert mock_post.call_count == 2
        calls = [c.kwargs["json"] for c in mock_post.call_args_list]
        assert calls == [
            {"model": "qwen2.5-coder:3b", "keep_alive": 0},
            {"model": "llama3:8b", "keep_alive": 0}
        ]
        print("[PASS] T2.2 — Multiple models unloaded with explicit keep_alive=0.")

    # ------------------------------------------------------------------
    # T2.3: Empty Model Name Rejection
    # ------------------------------------------------------------------
    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get, \
         patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post, \
         patch.object(gov, "get_hardware_snapshot", return_value=mock_snapshot(free_vram=3000)):

        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {"models": [{"name": ""}, {"name": "   "}, {"model": None}]}
        )
        res = await gov.evict_ollama_vram(timeout_sec=0.1)
        assert res.success is True
        assert len(res.unloaded_models) == 0
        mock_post.assert_not_called()
        print("[PASS] T2.3 — Empty and malformed model names rejected cleanly.")

    # ------------------------------------------------------------------
    # T2.4: Ollama API Failure
    # ------------------------------------------------------------------
    with patch("httpx.AsyncClient.get", side_effect=Exception("Connection refused")), \
         patch.object(gov, "get_hardware_snapshot", return_value=mock_snapshot(free_vram=1000)):
        res = await gov.evict_ollama_vram(timeout_sec=0.1)
        assert res.success is False
        assert "Connection refused" in res.message or "connection error" in res.message.lower()

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get, \
         patch.object(gov, "get_hardware_snapshot", return_value=mock_snapshot(free_vram=1000)):
        mock_get.return_value = MagicMock(status_code=500)
        res = await gov.evict_ollama_vram(timeout_sec=0.1)
        assert res.success is False
        assert "HTTP 500" in res.message

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get, \
         patch.object(gov, "get_hardware_snapshot", return_value=mock_snapshot(free_vram=1000)):
        resp = MagicMock(status_code=200)
        resp.json.side_effect = ValueError("Invalid JSON")
        mock_get.return_value = resp
        res = await gov.evict_ollama_vram(timeout_sec=0.1)
        assert res.success is False
        assert "Malformed JSON" in res.message
    print("[PASS] T2.4 — Connection failure, HTTP 500, and malformed JSON reported without false success.")

    # ------------------------------------------------------------------
    # T2.5: VRAM Threshold Not Reached
    # ------------------------------------------------------------------
    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get, \
         patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post, \
         patch.object(gov, "get_hardware_snapshot", return_value=mock_snapshot(free_vram=1800)):
        mock_get.return_value = MagicMock(status_code=200, json=lambda: {"models": []})
        res = await gov.evict_ollama_vram(timeout_sec=0.15, polling_interval_sec=0.05)
        assert res.success is False
        assert "threshold not reached" in res.message
        assert "1800" in res.message
        assert "2500" in res.message
        print("[PASS] T2.5 — VRAM threshold not reached handled with bounded polling and telemetry.")

    # ------------------------------------------------------------------
    # T2.6: Active GPU Lease Detection
    # ------------------------------------------------------------------
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    external_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR)
    fcntl.flock(external_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        assert gov.is_gpu_lease_active() is True, "T2.6 Failed: Active flock not detected."
        print("[PASS] T2.6 — Active flock lease detected as True.")
    finally:
        fcntl.flock(external_fd, fcntl.LOCK_UN)
        os.close(external_fd)

    # ------------------------------------------------------------------
    # T2.7: Stale Lock File (File exists without flock)
    # ------------------------------------------------------------------
    assert lock_path.exists() is True
    assert gov.is_gpu_lease_active() is False, "T2.7 Failed: Stale file treated as active lock."
    assert lock_path.exists() is True, "T2.7 Invariant Violated: Lock file was unlinked."
    print("[PASS] T2.7 — Stale lock file correctly evaluated as False without deletion.")

    # ------------------------------------------------------------------
    # T2.8: Lease Release and Inode Preservation
    # ------------------------------------------------------------------
    with patch.object(gov, "evict_ollama_vram", new_callable=AsyncMock) as mock_evict, \
         patch.object(gov, "get_hardware_snapshot", return_value=mock_snapshot(free_vram=3000)):
        mock_evict.return_value = EvictionResult(success=True, message="OK")
        async with gov.acquire_gpu_lease("Worker-A", evict_vram=False) as snap:
            assert gov.is_gpu_lease_active() is True
            assert snap.vram_free_mib == 3000

        # After exiting context
        assert gov.is_gpu_lease_active() is False
        assert lock_path.exists() is True, "T2.8 Invariant Violated: Lock file deleted on release."
        print("[PASS] T2.8 — Lease released, descriptor closed, lock file preserved.")

    # ------------------------------------------------------------------
    # T2.9: Exception During Lease
    # ------------------------------------------------------------------
    try:
        async with gov.acquire_gpu_lease("Worker-Crash", evict_vram=False):
            assert gov.is_gpu_lease_active() is True
            raise RuntimeError("Simulated worker unhandled exception")
    except RuntimeError:
        pass

    assert gov.is_gpu_lease_active() is False
    assert lock_path.exists() is True
    # Verify subsequent acquisition succeeds
    async with gov.acquire_gpu_lease("Worker-Recovery", evict_vram=False):
        assert gov.is_gpu_lease_active() is True
    print("[PASS] T2.9 — Exception during lease safely released lock for subsequent worker.")

    # ------------------------------------------------------------------
    # T2.10: Hardware Snapshot Integration
    # ------------------------------------------------------------------
    with patch("subprocess.check_output", return_value="1000, 3200"):
        # Without lock
        snap_unlocked = gov.get_hardware_snapshot()
        assert snap_unlocked.gpu_lease_locked is False

        # With lock held
        holder_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR)
        fcntl.flock(holder_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            snap_locked = gov.get_hardware_snapshot()
            assert snap_locked.gpu_lease_locked is True
        finally:
            fcntl.flock(holder_fd, fcntl.LOCK_UN)
            os.close(holder_fd)
    print("[PASS] T2.10 — HardwareSnapshot reflects real flock status rather than file existence.")

    print("\n[SUCCESS] ALL 10 GOVERNOR TESTS (T2.1 - T2.10) PASSED PERFECTLY!")


if __name__ == "__main__":
    asyncio.run(run_tests())
