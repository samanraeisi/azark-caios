"""
Phase 0 Security & Runtime Convergence Regression Suite:
- Verifies duplicate core/llm/resource_governor.py is removed.
- Verifies UniversalLLMProvider is strictly locked to local AirLLM (no cloud/Ollama).
- Verifies OpenCodeTool blocks host shell exec and path traversal.
- Verifies SystemTerminalTool enforces requires_human_approval=True and rejects shell chaining / disallowed binaries.
- Verifies LocalWorkspaceAdapter.exec fails closed without invoking host shell.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from core.llm.gateway import UniversalLLMProvider
from core.llm.providers.airllm_provider import AirLLMProfileProvider
from core.security.execution_context import (
    ApprovalSource,
    TrustedExecutionContext,
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from core.tools.opencode_tool import OpenCodeTool
from core.tools.system_tools import SystemTerminalTool
from nexus.infrastructure.adapters.local_workspace import LocalWorkspaceAdapter


def test_duplicate_llm_resource_governor_removed():
    repo_backend = Path(__file__).resolve().parents[2]
    assert not (repo_backend / "core" / "llm" / "resource_governor.py").exists()


def test_universal_llm_provider_locked_to_airllm_only():
    gw = UniversalLLMProvider()
    assert gw.engine == "airllm"
    assert isinstance(gw.llm, AirLLMProfileProvider)


def test_opencode_tool_blocks_host_exec_and_path_traversal(tmp_path):
    tool = OpenCodeTool(workspace_root=str(tmp_path))
    assert tool.contract.requires_human_approval is True

    exec_res = tool._run(action="exec", command="whoami")
    assert exec_res.success is False
    assert exec_res.evidence.get("blocked_by") == "p0_host_shell_policy"

    trav_read = tool._run(action="read", target_path="../../etc/passwd")
    assert trav_read.success is False
    assert "traversal" in str(trav_read.data).lower()

    trav_write = tool._run(action="write", target_path="../escaped.txt", content="x")
    assert trav_write.success is False
    assert "traversal" in str(trav_write.data).lower()


def test_system_terminal_tool_enforces_approval_and_blocks_shell_injection(monkeypatch):
    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    tool = SystemTerminalTool()
    assert tool.contract.requires_human_approval is True

    registry = TrustedExecutionRegistry()

    def _run_with_grant(cmd: str):
        task_id = str(uuid4())
        action_id = str(uuid4())
        args = {"command": cmd}
        fp = generate_action_fingerprint(
            task_id=task_id,
            action_id=action_id,
            tool_name=tool.name,
            arguments=args,
        )
        grant = registry.issue_grant(
            tool_name=tool.name,
            task_id=task_id,
            action_id=action_id,
            fingerprint=fp,
            source=ApprovalSource.USER_CLI,
            ttl_seconds=300,
        )
        ctx = TrustedExecutionContext(
            task_id=task_id,
            action_id=action_id,
            tool_name=tool.name,
            action_fingerprint=fp,
            approval_grant_id=grant.grant_id,
            registry=registry,
        )
        return tool.execute(execution_context=ctx, **args)

    chained = _run_with_grant("echo ok && whoami")
    assert chained.success is False
    assert chained.evidence.get("blocked_by") == "p0_shell_metacharacter_guard"

    disallowed = _run_with_grant("rm -rf /tmp/fake")
    assert disallowed.success is False
    assert disallowed.evidence.get("blocked_by") == "p0_binary_allowlist"

    allowed = _run_with_grant("echo phase0_ok")
    assert allowed.success is True
    assert "phase0_ok" in allowed.evidence["stdout"]


def test_local_workspace_adapter_exec_fails_closed(tmp_path):
    adapter = LocalWorkspaceAdapter(base_path=str(tmp_path))
    out = adapter.exec("whoami")
    assert out.startswith("ERROR:")
    assert "disabled" in out.lower()
