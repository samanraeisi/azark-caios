"""
Abstract Base Class for all AZARK OS Tools.
Enforces ToolContract, verify-only execution, human approval gates, and immutable audit logging.
Rejects model-supplied approval parameters and isolates TrustedExecutionContext.
"""

import logging
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional

from core.tools.schemas import ToolContract, ToolResult, RiskLevel
from core.security.execution_context import TrustedExecutionContext, RESERVED_AUTH_FIELDS
from core.security.tool_audit import (
    OperatorToolAuditLedger,
    ToolAuditOutcome,
    ToolExecutionAuditEvent,
    sanitize_tool_arguments,
)


class BaseTool(ABC):
    """The Abstract Base Class for all AZARK Tools."""

    def __init__(self):
        self.logger = logging.getLogger(f"Tool.{self.name}")

    @property
    @abstractmethod
    def name(self) -> str:
        """The unique programmatic name of the tool."""
        pass

    @property
    @abstractmethod
    def contract(self) -> ToolContract:
        """Returns the strict Pydantic contract defining tool risk and approval policy."""
        pass

    def _emit_audit(
        self,
        *,
        start_time: float,
        contract: ToolContract,
        execution_context: Optional[TrustedExecutionContext],
        sanitized_args: Dict[str, Any],
        outcome: ToolAuditOutcome,
        evidence_summary: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> None:
        """Records an immutable audit event for this tool execution attempt."""
        elapsed_ms = round((time.perf_counter() - start_time) * 1000.0, 3)
        task_id = getattr(execution_context, "task_id", None) or "unscoped"
        action_id = getattr(execution_context, "action_id", None) or "unscoped"
        raw_grant_id = getattr(execution_context, "approval_grant_id", None)
        grant_id = str(raw_grant_id) if raw_grant_id is not None else None
        fingerprint = getattr(execution_context, "action_fingerprint", None)

        event = ToolExecutionAuditEvent(
            task_id=task_id,
            action_id=action_id,
            tool_name=self.name,
            risk_level=contract.risk_level.value,
            outcome=outcome,
            requires_human_approval=contract.requires_human_approval,
            approval_grant_id=grant_id,
            action_fingerprint=fingerprint,
            latency_ms=elapsed_ms,
            sanitized_args=sanitized_args,
            evidence_summary=evidence_summary[:500] if evidence_summary else None,
            error_message=error_message[:1000] if error_message else None,
        )
        OperatorToolAuditLedger.record(event)

    def execute(
        self,
        *,
        execution_context: Optional[TrustedExecutionContext] = None,
        **kwargs: Any
    ) -> ToolResult:
        """
        The main execution wrapper enforcing permission checks and immutable audit trails.
        Never trusts user_approved from kwargs. Isolates execution_context from _run().
        """
        start_time = time.perf_counter()
        contract = self.contract
        sanitized_args = sanitize_tool_arguments(kwargs)
        self.logger.info(f"Executing tool '{self.name}' with Risk Level: {contract.risk_level.value}")

        # 1. LLM Approval Injection Defense: Reject reserved fields in model kwargs
        injected_fields = [k for k in kwargs if k in RESERVED_AUTH_FIELDS]
        if injected_fields:
            msg = (
                f"SECURITY ALERT: Reserved authorization fields {injected_fields} detected in "
                f"tool arguments. Execution BLOCKED."
            )
            self.logger.error(msg)
            self._emit_audit(
                start_time=start_time,
                contract=contract,
                execution_context=execution_context,
                sanitized_args=sanitized_args,
                outcome=ToolAuditOutcome.BLOCKED_INJECTION,
                evidence_summary="POLICY_GATE_BLOCKED",
                error_message=msg,
            )
            return ToolResult(
                success=False,
                data=None,
                evidence="POLICY_GATE_BLOCKED",
                error_message=msg,
            )

        # 2. Enforce Policy Gate: Check if human approval is mandated by risk or contract
        is_high_risk = contract.risk_level in (RiskLevel.MEDIUM, RiskLevel.HIGH, RiskLevel.CRITICAL)
        requires_approval = contract.requires_human_approval or is_high_risk

        if requires_approval:
            if not execution_context:
                from core.security.ambient_trust import evaluate_ambient_trust_policy

                _, ambient_reason = evaluate_ambient_trust_policy()
                msg = (
                    f"SECURITY POLICY GATE: Execution of tool '{self.name}' with Risk '{contract.risk_level.value}' "
                    f"is BLOCKED. Missing TrustedExecutionContext. ({ambient_reason})"
                )
                self.logger.warning(msg)
                self._emit_audit(
                    start_time=start_time,
                    contract=contract,
                    execution_context=execution_context,
                    sanitized_args=sanitized_args,
                    outcome=ToolAuditOutcome.BLOCKED_POLICY,
                    evidence_summary="POLICY_GATE_BLOCKED",
                    error_message=msg,
                )
                return ToolResult(
                    success=False,
                    data=None,
                    evidence="POLICY_GATE_BLOCKED",
                    error_message=msg,
                )

            valid, reason = execution_context.verify_authorization(self.name, kwargs)
            if not valid:
                msg = (
                    f"SECURITY POLICY GATE: Execution of tool '{self.name}' with Risk '{contract.risk_level.value}' "
                    f"is BLOCKED. {reason}"
                )
                self.logger.warning(msg)
                self._emit_audit(
                    start_time=start_time,
                    contract=contract,
                    execution_context=execution_context,
                    sanitized_args=sanitized_args,
                    outcome=ToolAuditOutcome.BLOCKED_POLICY,
                    evidence_summary="POLICY_GATE_BLOCKED",
                    error_message=msg,
                )
                return ToolResult(
                    success=False,
                    data=None,
                    evidence="POLICY_GATE_BLOCKED",
                    error_message=msg,
                )

        try:
            # Note: execution_context is strictly isolated and NEVER forwarded to _run()
            result = self._run(**kwargs)
            if not isinstance(result, ToolResult):
                raise ValueError(f"Tool '{self.name}' did not return a valid ToolResult object.")

            outcome = ToolAuditOutcome.ALLOWED if result.success else ToolAuditOutcome.FAILED_EXECUTION
            evidence_str = str(result.evidence) if result.evidence is not None else None
            self._emit_audit(
                start_time=start_time,
                contract=contract,
                execution_context=execution_context,
                sanitized_args=sanitized_args,
                outcome=outcome,
                evidence_summary=evidence_str,
                error_message=result.error_message,
            )
            return result
        except Exception as exc:
            self.logger.error(f"Execution failed for tool '{self.name}': {str(exc)}")
            self._emit_audit(
                start_time=start_time,
                contract=contract,
                execution_context=execution_context,
                sanitized_args=sanitized_args,
                outcome=ToolAuditOutcome.FAILED_EXECUTION,
                evidence_summary=None,
                error_message=str(exc),
            )
            return ToolResult(
                success=False,
                data=None,
                evidence=None,
                error_message=str(exc),
            )

    @abstractmethod
    def _run(self, **kwargs: Any) -> ToolResult:
        """Underlying tool execution logic implemented by child classes."""
        pass
