"""Unit tests for OS-level flock concurrency prevention."""

from pathlib import Path
import pytest
from core.operator.execution_lock import AutonomousExecutionLock, AutonomousLockError


def test_execution_lock_prevents_concurrent_acquisition(tmp_path: Path):
    lock_file = tmp_path / "azark_test.lock"
    first = AutonomousExecutionLock(lock_path=lock_file, label="systemd-nightly")
    second = AutonomousExecutionLock(lock_path=lock_file, label="manual-cli")

    with first:
        assert lock_file.exists()
        with pytest.raises(AutonomousLockError) as exc_info:
            second.acquire()
        assert "systemd-nightly" in str(exc_info.value)

    # Succeeds immediately after first releases
    with second:
        assert "manual-cli" in lock_file.read_text(encoding="utf-8")
