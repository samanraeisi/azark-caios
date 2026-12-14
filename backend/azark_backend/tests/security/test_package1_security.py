import sys
from pathlib import Path
# Add project root to sys.path for standalone script execution
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
"""
Comprehensive Security Test Suite for AZARK OS Package 1.
Validates scenarios T1.1 through T1.9 for Trusted Execution Context and Approval Grants.
"""

from pathlib import Path
from uuid import uuid4
from core.tools.base import BaseTool
from core.tools.schemas import ToolContract, ToolResult, RiskLevel
from core.security.execution_context import (
    ApprovalSource,
    TrustedExecutionRegistry,
    TrustedExecutionContext,
    generate_action_fingerprint,
)


class MockTerminalExecTool(BaseTool):
    """Mock high-risk execution tool for security testing."""
    @property
    def name(self) -> str:
        return "terminal_exec"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description="Mock high-risk tool",
            input_schema={"type": "object"},
            output_schema={"type": "object"},
            risk_level=RiskLevel.HIGH,
            requires_human_approval=True
        )

    def _run(self, **kwargs) -> ToolResult:
        # T1.9 Assertion: verify execution_context never reaches _run
        assert "execution_context" not in kwargs, "T1.9 VIOLATION: execution_context leaked into _run()"
        return ToolResult(
            success=True,
            data={"stdout": f"Executed command: {kwargs.get('command')}"},
            evidence="MOCK_EXEC_SUCCESS",
            error_message=None
        )


class MockReadFileTool(BaseTool):
    """Mock low-risk read tool for security testing."""
    @property
    def name(self) -> str:
        return "read_file"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description="Mock low-risk tool",
            input_schema={"type": "object"},
            output_schema={"type": "object"},
            risk_level=RiskLevel.LOW,
            requires_human_approval=False
        )

    def _run(self, **kwargs) -> ToolResult:
        assert "execution_context" not in kwargs, "T1.9 VIOLATION: execution_context leaked into _run()"
        return ToolResult(
            success=True,
            data={"content": "mock file content"},
            evidence="MOCK_READ_SUCCESS",
            error_message=None
        )


def run_all_tests():
    print("\n--- RUNNING PACKAGE 1 SECURITY VERIFICATION SUITE ---")
    registry = TrustedExecutionRegistry()
    term_tool = MockTerminalExecTool()
    read_tool = MockReadFileTool()

    task_id = "task-alpha-101"
    action_id = "action-001"

    # ------------------------------------------------------------------
    # T1.1: LLM Approval Injection
    # ------------------------------------------------------------------
    res_t1 = term_tool.execute(command="pytest", user_approved=True)
    assert not res_t1.success, "T1.1 Failed: Injection was not rejected."
    assert "POLICY_GATE_BLOCKED" in res_t1.evidence
    assert "Reserved authorization fields" in res_t1.error_message
    print("[PASS] T1.1 — LLM Approval Injection Rejected cleanly.")

    # ------------------------------------------------------------------
    # T1.2: No Approval Grant (Missing Context on High Risk)
    # ------------------------------------------------------------------
    res_t2 = term_tool.execute(command="pytest")
    assert not res_t2.success, "T1.2 Failed: Unapproved tool ran without context."
    assert res_t2.evidence == "POLICY_GATE_BLOCKED"
    assert "Missing TrustedExecutionContext" in res_t2.error_message
    print("[PASS] T1.2 — High-Risk execution without grant BLOCKED.")

    # ------------------------------------------------------------------
    # T1.3: Valid Exact Approval Grant
    # ------------------------------------------------------------------
    args_t3 = {"command": "pytest"}
    fp_t3 = generate_action_fingerprint(task_id, action_id, term_tool.name, args_t3)
    grant_t3 = registry.issue_grant(
        tool_name=term_tool.name,
        task_id=task_id,
        action_id=action_id,
        fingerprint=fp_t3,
        source=ApprovalSource.USER_CLI
    )
    ctx_t3 = TrustedExecutionContext(
        task_id=task_id,
        action_id=action_id,
        tool_name=term_tool.name,
        action_fingerprint=fp_t3,
        approval_grant_id=grant_t3.grant_id,
        registry=registry
    )
    res_t3 = term_tool.execute(execution_context=ctx_t3, **args_t3)
    assert res_t3.success, f"T1.3 Failed: {res_t3.error_message}"
    assert grant_t3.is_consumed is True, "T1.3 Failed: Grant was not consumed."
    print("[PASS] T1.3 — Valid exact approval verified and consumed.")

    # ------------------------------------------------------------------
    # T1.4: Fingerprint Mismatch (Argument Tampering)
    # ------------------------------------------------------------------
    args_orig = {"command": "pytest"}
    fp_orig = generate_action_fingerprint(task_id, action_id, term_tool.name, args_orig)
    grant_t4 = registry.issue_grant(
        tool_name=term_tool.name,
        task_id=task_id,
        action_id=action_id,
        fingerprint=fp_orig,
        source=ApprovalSource.USER_CLI
    )
    # Attacker attempts to change command to "rm -rf"
    args_tampered = {"command": "rm -rf"}
    fp_tampered = generate_action_fingerprint(task_id, action_id, term_tool.name, args_tampered)
    ctx_t4 = TrustedExecutionContext(
        task_id=task_id,
        action_id=action_id,
        tool_name=term_tool.name,
        action_fingerprint=fp_tampered,
        approval_grant_id=grant_t4.grant_id,
        registry=registry
    )
    res_t4 = term_tool.execute(execution_context=ctx_t4, **args_tampered)
    assert not res_t4.success, "T1.4 Failed: Tampered arguments were executed."
    assert "fingerprint mismatch" in res_t4.error_message.lower()
    print("[PASS] T1.4 — Fingerprint mismatch blocked.")

    # ------------------------------------------------------------------
    # T1.5: Expired Grant
    # ------------------------------------------------------------------
    grant_t5 = registry.issue_grant(
        tool_name=term_tool.name,
        task_id=task_id,
        action_id=action_id,
        fingerprint=fp_t3,
        source=ApprovalSource.USER_CLI,
        ttl_seconds=-10  # Pre-expired
    )
    ctx_t5 = TrustedExecutionContext(
        task_id=task_id,
        action_id=action_id,
        tool_name=term_tool.name,
        action_fingerprint=fp_t3,
        approval_grant_id=grant_t5.grant_id,
        registry=registry
    )
    res_t5 = term_tool.execute(execution_context=ctx_t5, **args_t3)
    assert not res_t5.success, "T1.5 Failed: Expired grant was accepted."
    assert "expired" in res_t5.error_message.lower()
    print("[PASS] T1.5 — Expired grant rejected.")

    # ------------------------------------------------------------------
    # T1.6: Replay Attack (Reusing consumed grant)
    # ------------------------------------------------------------------
    res_t6 = term_tool.execute(execution_context=ctx_t3, **args_t3)
    assert not res_t6.success, "T1.6 Failed: Replay attack succeeded."
    assert "replay" in res_t6.error_message.lower() or "already consumed" in res_t6.error_message.lower()
    print("[PASS] T1.6 — Replay attack blocked.")

    # ------------------------------------------------------------------
    # T1.7: Cross-Tool Reuse (Grant for write_file used on terminal_exec)
    # ------------------------------------------------------------------
    fp_write = generate_action_fingerprint(task_id, action_id, "write_file", {"path": "a.txt"})
    grant_t7 = registry.issue_grant(
        tool_name="write_file",
        task_id=task_id,
        action_id=action_id,
        fingerprint=fp_write,
        source=ApprovalSource.USER_CLI
    )
    ctx_t7 = TrustedExecutionContext(
        task_id=task_id,
        action_id=action_id,
        tool_name=term_tool.name,
        action_fingerprint=fp_write,
        approval_grant_id=grant_t7.grant_id,
        registry=registry
    )
    res_t7 = term_tool.execute(execution_context=ctx_t7, **args_t3)
    assert not res_t7.success, "T1.7 Failed: Cross-tool grant accepted."
    assert "cross-tool" in res_t7.error_message.lower() or "corrupted" in res_t7.error_message.lower()
    print("[PASS] T1.7 — Cross-tool reuse rejected.")

    # ------------------------------------------------------------------
    # T1.8: Low-Risk Operation (read_file without grant)
    # ------------------------------------------------------------------
    res_t8 = read_tool.execute(path="test.py")
    assert res_t8.success, f"T1.8 Failed: Low-risk tool was blocked: {res_t8.error_message}"
    assert res_t8.data["content"] == "mock file content"
    print("[PASS] T1.8 — Low-risk operation allowed without human grant.")

    # ------------------------------------------------------------------
    # T1.9: Trusted Context Isolation (Checked in MockTool._run assertions)
    # ------------------------------------------------------------------
    print("[PASS] T1.9 — execution_context strictly isolated from tool _run() kwargs.")

    print("\n[SUCCESS] ALL 9 SECURITY TESTS (T1.1 - T1.9) PASSED PERFECTLY!")


if __name__ == "__main__":
    run_all_tests()
