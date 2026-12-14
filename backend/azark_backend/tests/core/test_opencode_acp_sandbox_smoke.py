import asyncio
import json
import os
import shutil
from pathlib import Path
from uuid import uuid4
import pytest

from core.agents.sandbox.docker_backend import DockerSandboxBackend
from core.agents.sandbox.launcher import SandboxProcessLauncher
from core.agents.runtime_contract import AgentExecutionMode, AgentTask
from core.security.sandbox_readiness import SandboxReadinessChecker

INTEGRATION_FLAG = os.environ.get("AZARK_RUN_SANDBOX_INTEGRATION") == "1"
pytestmark = pytest.mark.skipif(
    not INTEGRATION_FLAG,
    reason="OpenCode ACP sandbox smoke test requires AZARK_RUN_SANDBOX_INTEGRATION=1"
)

WORKSPACE_ROOT = (Path(__file__).resolve().parents[2] / "azark_workspace").resolve()


@pytest.fixture
def smoke_workspace():
    ws_dir = WORKSPACE_ROOT / f".ag03-smoke-{uuid4().hex[:8]}"
    ws_dir.mkdir(parents=True, exist_ok=True)
    yield ws_dir
    shutil.rmtree(ws_dir, ignore_errors=True)


@pytest.mark.asyncio
async def test_live_opencode_acp_handshake_inside_sandbox(smoke_workspace):
    """
    برقراری ارتباط واقعی JSON-RPC بر بستر استریم stdin/stdout کانتینر داکر
    و مذاکره موفق پروتکل ACP v1.
    """
    checker = SandboxReadinessChecker()
    report = checker.check_readiness()
    if not report.image_verified:
        pytest.skip("Sandbox image not ready")

    backend = DockerSandboxBackend(readiness_checker=checker)
    launcher = SandboxProcessLauncher(backend=backend, readiness_checker=checker)

    task = AgentTask(
        task_id=uuid4(),
        trace_id="smoke-acp-01",
        instruction="Verify ACP handshake in container",
        workspace_dir=str(smoke_workspace),
        execution_mode=AgentExecutionMode.READ_ONLY_PLAN
    )
    session_id = f"smoke-{uuid4().hex[:8]}"

    # اجرای کانتینر با دستورات پیش‌فرض ACP
    handle = await launcher.launch(
        task=task,
        session_id=session_id,
        workspace_path=smoke_workspace,
        command_args=[]
    )
    container_id = handle.container_id

    try:
        # ارسال پیام استاندارد initialize از طریق stdin کانتینر
        init_req = {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {
                "protocolVersion": 1,
                "clientCapabilities": {},
                "clientInfo": {"name": "AZARK OS Sandbox Smoke", "version": "AG-03.1"}
            }
        }
        msg = json.dumps(init_req) + "\n"
        handle.stdin.write(msg.encode("utf-8"))
        await handle.stdin.drain()

        # خواندن پاسخ JSON-RPC از stdout با فیلتر خطوط خالی
        response_payload = None
        for _ in range(20):
            line_bytes = await asyncio.wait_for(handle.stdout.readline(), timeout=10.0)
            if not line_bytes:
                break
            line_str = line_bytes.decode("utf-8", errors="replace").strip()
            if not line_str:
                continue
            if line_str.startswith("{") and line_str.endswith("}"):
                try:
                    parsed = json.loads(line_str)
                    if parsed.get("id") == 0:
                        response_payload = parsed
                        break
                except json.JSONDecodeError:
                    pass

        if not response_payload:
            err_output = await handle.stderr.read()
            pytest.fail(f"Empty or invalid response. Container STDERR: {err_output.decode('utf-8', errors='replace')}")

        payload = response_payload
        assert payload.get("id") == 0, f"Mismatched response ID: {payload}"
        assert "result" in payload, f"ACP returned error: {payload}"

        result = payload["result"]
        proto_ver = result.get("protocolVersion")
        assert proto_ver == 1, f"Expected ACP v1, negotiated: {proto_ver}"

        agent_info = result.get("agentInfo", {})
        assert "opencode" in str(agent_info.get("name", "")).lower() or "version" in agent_info

    finally:
        await handle.cleanup()

        # اطمینان از اتمام پروسه و پاکسازی کانتینر
        await asyncio.sleep(0.5)
        check_proc = await asyncio.create_subprocess_exec(
            "docker", "inspect", container_id,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        _, _ = await check_proc.communicate()
        assert check_proc.returncode != 0, f"Container {container_id} still exists after smoke test cleanup"
