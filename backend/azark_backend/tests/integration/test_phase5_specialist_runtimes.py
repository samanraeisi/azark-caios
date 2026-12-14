"""
Phase 5 Specialist Agent Runtimes Regression Suite:
Verifies all 4 acceptance criteria from Section 8 (Phase 5) of the Roadmap:
1. Each runtime is sandboxed, observable, cancellable, and permission-scoped.
2. External agent model calls cannot silently route to hosted providers or a second local engine.
3. No agent has direct unrestricted host shell or database access.
4. Every changed artifact is attributable to a task and agent execution.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from core.agents.adapters.openhands_adapter import OpenHandsRuntimeAdapter
from core.agents.runtime_contract import AgentExecutionMode, AgentSessionStatus, AgentTask
from core.agents.sandbox.docker_backend import sanitize_sandbox_env
from core.security.execution_context import (
    ApprovalSource,
    TrustedExecutionContext,
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from nexus.infrastructure.adapters.opencode_acp_adapter import OpenCodeNexusAdapter
from nexus.infrastructure.adapters.openhands_adapter import OpenHandsNexusAdapter


@pytest.mark.asyncio
async def test_p5_criterion_1_sandboxed_observable_cancellable_permission_scoped(tmp_path: Path):
    sample_file = tmp_path / "hello.py"
    sample_file.write_text("print('azark')\n", encoding="utf-8")

    runtime = OpenHandsRuntimeAdapter(workspace_root=tmp_path)
    task = AgentTask(
        trace_id="trace-p5-1",
        instruction="Inspect hello.py in read-only mode",
        workspace_dir=str(tmp_path),
        runtime_id="openhands",
        execution_mode=AgentExecutionMode.READ_ONLY_PLAN,
        permitted_capabilities=["read_file", "write_file"],
        metadata={"agent_id": "architect_agent"},
    )
    session = await runtime.start_session(task)
    assert session.status == AgentSessionStatus.ACTIVE

    # 1. Sandboxed read inside workspace succeeds
    read_out = await runtime.execute_sandbox_step(
        session.session_id,
        "read_file",
        {"relative_path": "hello.py"},
    )
    assert "azark" in read_out["content"]

    # 2. Path traversal outside workspace is blocked
    with pytest.raises(PermissionError, match="SANDBOX PATH BLOCK"):
        await runtime.execute_sandbox_step(
            session.session_id,
            "read_file",
            {"relative_path": "../../etc/passwd"},
        )

    # 3. Write blocked in READ_ONLY_PLAN mode (permission-scoped)
    with pytest.raises(PermissionError, match="PERMISSION SCOPE BLOCK"):
        await runtime.execute_sandbox_step(
            session.session_id,
            "write_file",
            {"relative_path": "hello.py", "content": "mutated"},
        )

    # 4. Cancellable & observable
    await runtime.cancel_session(session.session_id, reason="Operator stop")
    events = [ev async for ev in runtime.stream_events(session.session_id)]
    event_types = [e.event_type for e in events]
    assert "session.started" in event_types
    assert "step.read_file" in event_types
    assert "session.cancelled" in event_types

    with pytest.raises(RuntimeError, match="cancelled"):
        await runtime.execute_sandbox_step(session.session_id, "read_file", {"relative_path": "hello.py"})


@pytest.mark.asyncio
async def test_p5_criterion_2_no_hosted_providers_or_second_local_engine(tmp_path: Path):
    # 1. OpenHands rejects hosted models and Ollama/llama.cpp endpoints
    oh_adapter = OpenHandsNexusAdapter(workspace_root=str(tmp_path))
    for bad_params in (
        {"model": "gpt-4o", "instruction": "code"},
        {"model": "claude-3-5-sonnet", "instruction": "code"},
        {"provider_endpoint": "http://127.0.0.1:11434/api/generate", "instruction": "code"},
        {"model": "llama.cpp-local", "instruction": "code"},
    ):
        res = await oh_adapter.execute("start_session", bad_params)
        assert res.success is False
        assert "AIRLLM-ONLY POLICY VIOLATION" in (res.error or "")

    # 2. Non-compliant OpenCode runtime is isolated/disabled fail-closed
    disabled_oc = OpenCodeNexusAdapter(workspace_root=str(tmp_path), airllm_compliant=False)
    health = await disabled_oc.health_check()
    assert health.status.value == "UNAVAILABLE"
    assert health.execution_mode == "isolated_disabled"
    blocked = await disabled_oc.execute("run_task", {"instruction": "fix bug"})
    assert blocked.success is False
    assert "AIRLLM-ONLY POLICY BLOCK" in (blocked.error or "")

    # 3. DockerSandboxBackend env filter blocks hosted keys & secondary local engines
    for bad_env in (
        {"OPENAI_API_KEY": "sk-secret"},
        {"ANTHROPIC_API_KEY": "sk-ant"},
        {"OLLAMA_HOST": "http://127.0.0.1:11434"},
        {"CUSTOM_LLM_URL": "https://api.openai.com/v1"},
    ):
        with pytest.raises(PermissionError, match="SANDBOX SECURITY BLOCK"):
            sanitize_sandbox_env(bad_env)


@pytest.mark.asyncio
async def test_p5_criterion_3_no_unrestricted_host_shell_or_direct_db_access(tmp_path: Path):
    runtime = OpenHandsRuntimeAdapter(workspace_root=tmp_path)
    task = AgentTask(
        trace_id="trace-p5-3",
        instruction="Attempt forbidden actions",
        workspace_dir=str(tmp_path),
        runtime_id="openhands",
        execution_mode=AgentExecutionMode.SANDBOX_WRITE,
    )
    session = await runtime.start_session(task)

    for forbidden in ("host_shell", "bash", "terminal_exec", "direct_db_query", "postgres_connect", "neo4j_connect"):
        with pytest.raises(PermissionError, match="SANDBOX SECURITY BLOCK"):
            await runtime.execute_sandbox_step(session.session_id, forbidden, {"cmd": "id"})

    # Docker sandbox env filter blocks direct DB credentials
    for db_env in (
        {"POSTGRES_URL": "postgresql://azark:pass@localhost:15432/azark_db"},
        {"NEO4J_PASSWORD": "secret"},
        {"QDRANT_URL": "http://localhost:16333"},
        {"REDIS_URL": "redis://localhost:6379/0"},
    ):
        with pytest.raises(PermissionError, match="SANDBOX SECURITY BLOCK"):
            sanitize_sandbox_env(db_env)

    safe_env = sanitize_sandbox_env({"PYTHONUNBUFFERED": "1"})
    assert safe_env["AZARK_LLM_GATEWAY_POLICY"] == "airllm_only"
    assert safe_env["AZARK_DIRECT_DB_ACCESS"] == "denied"


@pytest.mark.asyncio
async def test_p5_criterion_4_every_changed_artifact_attributable_to_task_and_agent(tmp_path: Path):
    runtime = OpenHandsRuntimeAdapter(workspace_root=tmp_path)
    sec_reg = TrustedExecutionRegistry()

    task = AgentTask(
        trace_id="trace-p5-4",
        instruction="Create verified patch artifact",
        workspace_dir=str(tmp_path),
        runtime_id="openhands",
        execution_mode=AgentExecutionMode.SANDBOX_WRITE,
        permitted_capabilities=["write_file"],
        metadata={"agent_id": "code_builder_agent"},
    )
    session = await runtime.start_session(task)

    write_args = {"relative_path": "src/service.py", "content": "def ping() -> str:\n    return 'pong'\n"}

    # Without PolicyGate grant, write is rejected
    with pytest.raises(PermissionError, match="SECURITY POLICY GATE"):
        await runtime.execute_sandbox_step(session.session_id, "write_file", write_args)

    # Issue agent-scoped PolicyGate grant
    fp = generate_action_fingerprint(str(task.task_id), "act-oh-1", "openhands:write_file", write_args)
    grant = sec_reg.issue_grant(
        tool_name="openhands:write_file",
        task_id=str(task.task_id),
        action_id="act-oh-1",
        fingerprint=fp,
        source=ApprovalSource.DASHBOARD_CONFIRMATION,
        agent_id="code_builder_agent",
    )
    ctx = TrustedExecutionContext(
        task_id=str(task.task_id),
        action_id="act-oh-1",
        tool_name="openhands:write_file",
        action_fingerprint=fp,
        agent_id="code_builder_agent",
        approval_grant_id=grant.grant_id,
        registry=sec_reg,
    )

    await runtime.execute_sandbox_step(session.session_id, "write_file", write_args, execution_context=ctx)
    result = await runtime.inspect_result(session.session_id)

    assert result.success is True
    assert result.modified_files == ["src/service.py"]
    assert len(result.artifact_attributions) == 1

    attr = result.artifact_attributions[0]
    expected_sha = hashlib.sha256(write_args["content"].encode("utf-8")).hexdigest()
    assert attr.file_path == "src/service.py"
    assert attr.task_id == task.task_id
    assert attr.agent_id == "code_builder_agent"
    assert attr.runtime_id == "openhands"
    assert attr.session_id == session.session_id
    assert attr.action == "created"
    assert attr.sha256 == expected_sha
