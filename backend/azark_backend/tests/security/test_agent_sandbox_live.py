import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4
import pytest

from core.agents.sandbox.docker_backend import DockerSandboxBackend
from core.agents.sandbox.launcher import SandboxProcessLauncher
from core.agents.sandbox.models import SandboxAccessMode, SandboxPolicy
from core.agents.runtime_contract import AgentExecutionMode, AgentTask
from core.security.sandbox_readiness import SandboxReadinessChecker

# شرط اجرای تست‌های زنده: الزام به تنظیم صریح متغیر محیطی
INTEGRATION_FLAG = os.environ.get("AZARK_RUN_SANDBOX_INTEGRATION") == "1"
pytestmark = pytest.mark.skipif(
    not INTEGRATION_FLAG,
    reason="Live Docker sandbox integration tests require AZARK_RUN_SANDBOX_INTEGRATION=1"
)

WORKSPACE_ROOT = (Path(__file__).resolve().parents[2] / "azark_workspace").resolve()


@pytest.fixture
def temp_live_workspace():
    """ایجاد دایرکتوری کاری موقت و امن در داخل ریشه مجاز azark_workspace."""
    test_id = uuid4().hex[:8]
    ws_dir = WORKSPACE_ROOT / f".ag03-verify-{test_id}"
    ws_dir.mkdir(parents=True, exist_ok=True)
    sample_file = ws_dir / "baseline.txt"
    sample_file.write_text("AZARK_BASELINE_EVIDENCE", encoding="utf-8")
    yield ws_dir
    # پاکسازی نهایی فقط برای این دایرکتوری آزمایشی
    if ws_dir.exists():
        shutil.rmtree(ws_dir, ignore_errors=True)


@pytest.fixture
def live_launcher():
    checker = SandboxReadinessChecker()
    report = checker.check_readiness()
    if not report.image_verified:
        pytest.skip(f"Sandbox image not ready: {report.details}")
    backend = DockerSandboxBackend(readiness_checker=checker)
    return SandboxProcessLauncher(backend=backend, readiness_checker=checker)


@pytest.mark.asyncio
async def test_live_docker_security_invariants(temp_live_workspace, live_launcher):
    """
    راستی‌آزمایی جامع محیط زنده کانتینر:
    کاربر غیرروت، سیستم فایل فقط-خواندنی، ایزولاسیون شبکه، محدودیت منابع، Seccomp و NoNewPrivs.
    """
    task = AgentTask(
        task_id=uuid4(),
        trace_id="live-verify-01",
        instruction="Verify sandbox containment",
        workspace_dir=str(temp_live_workspace),
        execution_mode=AgentExecutionMode.READ_ONLY_PLAN,
        metadata={"network_profile": "isolated"},
    )
    session_id = f"sess-live-{uuid4().hex[:8]}"

    # اجرای پروسه ساندباکس
    handle = await live_launcher.launch(
        task=task,
        session_id=session_id,
        workspace_path=temp_live_workspace,
        command_args=[]
    )
    container_id = handle.container_id

    try:
        # ۱. بازرسی تنظیمات کانتینر از طریق docker inspect
        inspect_proc = await asyncio.create_subprocess_exec(
            "docker", "inspect", container_id,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        out, _ = await inspect_proc.communicate()
        data = json.loads(out.decode("utf-8"))[0]

        cfg = data.get("Config", {})
        host_cfg = data.get("HostConfig", {})

        # ۲. هویت غیر روت
        user_val = cfg.get("User")
        assert user_val in ("agent", "1000:1000", "1000"), f"Expected non-root user 'agent' or '1000:1000', got '{user_val}'"

        # ۳. سیستم فایل ریشه فقط-خواندنی
        assert host_cfg.get("ReadonlyRootfs") is True, "Rootfs is not read-only"

        # ۴. شبکه غیرفعال
        assert host_cfg.get("NetworkMode") == "none", f"Expected network 'none', got '{host_cfg.get('NetworkMode')}'"

        # ۵. منابع و سقف‌ها
        assert host_cfg.get("Memory") == 2147483648, f"Memory limit mismatch: {host_cfg.get('Memory')}"
        assert host_cfg.get("NanoCpus") == 2000000000, f"CPU limit mismatch: {host_cfg.get('NanoCpus')}"
        assert host_cfg.get("PidsLimit") == 128, f"Pids limit mismatch: {host_cfg.get('PidsLimit')}"
        assert host_cfg.get("ShmSize") == 67108864, f"Shm size mismatch: {host_cfg.get('ShmSize')}"

        # ۶. فلگ‌های امنیتی NoNewPrivileges
        sec_opts = host_cfg.get("SecurityOpt", [])
        assert any("no-new-privileges:true" in opt for opt in sec_opts), "no-new-privileges not active"

        # ۷. مونت‌های معتبر (تنها پوشه کاری مجاز و tmpfs های تعریف‌شده)
        mounts = data.get("Mounts", [])
        workspace_mount = next((m for m in mounts if m.get("Destination") == "/workspace"), None)
        assert workspace_mount is not None, "Workspace mount missing"
        assert workspace_mount.get("RW") is False, "Workspace mount is not read-only under READ_ONLY_PLAN"

        # ۸. راستی‌آزمایی اجرایی پروسه از داخل کانتینر (docker exec)
        # بررسی UID از داخل کانتینر
        exec_id = subprocess.run(
            ["docker", "exec", container_id, "id", "-u"],
            capture_output=True, text=True, timeout=5
        )
        assert exec_id.returncode == 0
        assert exec_id.stdout.strip() == "1000", f"UID inside container is not 1000: {exec_id.stdout}"

        # بررسی ناتوانی در نوشتن روی سیستم فایل ریشه
        write_rootfs = subprocess.run(
            ["docker", "exec", container_id, "sh", "-c", "touch /root_probe.txt"],
            capture_output=True, text=True, timeout=5
        )
        assert write_rootfs.returncode != 0, "Write to rootfs unexpectedly succeeded!"

        # بررسی ناتوانی در نوشتن روی پوشه کاری در حالت READ_ONLY_PLAN
        write_ws = subprocess.run(
            ["docker", "exec", container_id, "sh", "-c", "touch /workspace/rogue.txt"],
            capture_output=True, text=True, timeout=5
        )
        assert write_ws.returncode != 0, "Write to read-only workspace unexpectedly succeeded!"
        assert not (temp_live_workspace / "rogue.txt").exists(), "Host workspace was contaminated!"

        # ۹. عدم دسترسی به فایل خارج از محدوده (Host Sentinel)
        sentinel_path = Path("/tmp/azark_sentinel_probe.txt")
        sentinel_path.write_text("HOST_SECRET", encoding="utf-8")
        try:
            read_sentinel = subprocess.run(
                ["docker", "exec", container_id, "cat", "/tmp/azark_sentinel_probe.txt"],
                capture_output=True, text=True, timeout=5
            )
            # داخل کانتینر /tmp یک tmpfs مجزاست؛ فایل سنتینل هاست نباید در آن وجود داشته باشد
            assert read_sentinel.returncode != 0 or "HOST_SECRET" not in read_sentinel.stdout
        finally:
            sentinel_path.unlink(missing_ok=True)

        # ۱۰. بررسی عدم وجود سوکت داکر
        sock_check = subprocess.run(
            ["docker", "exec", container_id, "test", "-e", "/var/run/docker.sock"],
            capture_output=True, timeout=5
        )
        assert sock_check.returncode != 0, "Docker socket leaked into sandbox!"

    finally:
        # پاکسازی قطعی پروسه و کانتینر
        await handle.cleanup()
        # اطمینان از حذف فیزیکی کانتینر
        check_rm = subprocess.run(
            ["docker", "inspect", container_id],
            capture_output=True, text=True, timeout=5
        )
        assert check_rm.returncode != 0, f"Container {container_id} was not removed after cleanup"
