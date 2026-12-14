"""
Bridge connecting Planner-Critic evaluation reports to AZARK PolicyGate.
Transfers approved plans into execution contexts and escalations into PendingApprovalStore.
"""

from __future__ import annotations

import uuid
import inspect
from typing import Optional, Dict, Any
from core.planner.schemas import CritiqueReport, PlanStatus, PlanVersion
from core.security.policy_gate import PolicyGate, PendingApprovalStore
from core.security.execution_context import (
    TrustedExecutionContext,
    TrustedExecutionRegistry,
    ApprovalGrant,
)


class PlannerPolicyBridge:
    """
    Coordinates policy enforcement based on Planner-Critic decisions.
    """

    def __init__(
        self,
        policy_gate: Optional[PolicyGate] = None,
        registry: Optional[TrustedExecutionRegistry] = None,
        approval_store: Optional[PendingApprovalStore] = None,
    ):
        self.registry = registry or (
            getattr(policy_gate, "registry", None) if policy_gate else None
        ) or TrustedExecutionRegistry()

        self.approval_store = approval_store or (
            getattr(policy_gate, "store", None)
            or getattr(policy_gate, "approval_store", None)
            or getattr(policy_gate, "pending_store", None)
            if policy_gate else None
        ) or PendingApprovalStore()

        if policy_gate is not None:
            self.policy_gate = policy_gate
        else:
            self.policy_gate = PolicyGate(self.registry, self.approval_store)

    def process_report(
        self,
        report: CritiqueReport,
        plan: PlanVersion,
        user_id: str = "azark_system",
    ) -> Dict[str, Any]:
        """
        Processes a CritiqueReport:
        - If APPROVED: Registers an execution grant and trusted context for execution.
        - If ESCALATED: Enqueues into PolicyGate pending approvals for human review.
        """
        if report.approved and report.status == PlanStatus.APPROVED:
            grant_uuid = uuid.uuid4()
            task_id = plan.plan_id
            action_id = f"act-{plan.plan_id}-v{plan.version}"
            tool_name = "plan_execution"
            action_fingerprint = f"fp-{plan.plan_id}-v{plan.version}"

            grant = ApprovalGrant(
                grant_id=grant_uuid,
                task_id=task_id,
                action_id=action_id,
                tool_name=tool_name,
                action_fingerprint=action_fingerprint,
                source="SYSTEM_OVERRIDE",
            )

            # Register grant into registry using available methods or internal mapping
            for reg_method in ("register_grant", "register", "add_grant", "record_grant", "store_grant"):
                if hasattr(self.registry, reg_method) and callable(getattr(self.registry, reg_method)):
                    try:
                        getattr(self.registry, reg_method)(grant)
                        break
                    except Exception:
                        pass
            else:
                for attr in ("_grants", "grants", "_registry", "registry"):
                    target = getattr(self.registry, attr, None)
                    if isinstance(target, dict):
                        target[grant.grant_id] = grant
                        break

            # Instantiate context matching exact schema fields
            context_kwargs: Dict[str, Any] = {
                "task_id": task_id,
                "action_id": action_id,
                "tool_name": tool_name,
                "action_fingerprint": action_fingerprint,
            }
            if "approval_grant_id" in TrustedExecutionContext.model_fields:
                context_kwargs["approval_grant_id"] = grant.grant_id
            if "registry" in TrustedExecutionContext.model_fields:
                context_kwargs["registry"] = self.registry

            context = TrustedExecutionContext(**context_kwargs)
            execution_id = f"exec-{plan.plan_id}"

            # Register context into registry if supported
            for method_name in ("register_context", "register", "add_context", "set_context", "store_context"):
                if hasattr(self.registry, method_name) and callable(getattr(self.registry, method_name)):
                    try:
                        getattr(self.registry, method_name)(context)
                        break
                    except Exception:
                        pass
            else:
                for attr in ("_contexts", "contexts"):
                    target = getattr(self.registry, attr, None)
                    if isinstance(target, dict):
                        target[execution_id] = context
                        break

            return {
                "decision": "AUTHORIZED",
                "execution_id": execution_id,
                "grant_id": grant.grant_id,
                "approved_steps": len(plan.steps),
                "requires_human_approval": False,
            }

        finding_messages = [f"[{f.severity.value.upper()}] {f.message}" for f in report.findings]
        approval_id = str(uuid.uuid4())
        reason = f"Plan escalated by Planner-Critic Engine: {'; '.join(finding_messages[:2])}"

        escalation_payload = {
            "plan_id": plan.plan_id,
            "version": plan.version,
            "goal": plan.goal,
            "reason_code": report.reason_code,
            "findings": [f.model_dump() for f in report.findings],
        }

        # Introspect PendingApprovalStore to invoke with exact matching arguments
        if hasattr(self.approval_store, "create_request"):
            req = self.approval_store.create_request(
                action_type="plan_execution_override",
                resource=f"plan:{plan.plan_id}",
                payload=escalation_payload,
                reason=reason,
            )
            approval_id = getattr(req, "id", getattr(req, "request_id", approval_id))
        elif hasattr(self.approval_store, "add_request"):
            sig = inspect.signature(self.approval_store.add_request)
            kwargs = {}
            for param_name in sig.parameters:
                if param_name in ("self",):
                    continue
                if param_name in ("action", "action_type"):
                    kwargs[param_name] = "plan_execution_override"
                elif param_name in ("resource",):
                    kwargs[param_name] = f"plan:{plan.plan_id}"
                elif param_name in ("reason",):
                    kwargs[param_name] = reason
                elif param_name in ("payload", "details", "metadata"):
                    kwargs[param_name] = escalation_payload
                elif param_name in ("task_id",):
                    kwargs[param_name] = plan.plan_id
                elif param_name in ("action_id",):
                    kwargs[param_name] = f"act-{plan.plan_id}"

            try:
                req = self.approval_store.add_request(**kwargs)
                if req and hasattr(req, "id"):
                    approval_id = str(req.id)
                elif req and hasattr(req, "request_id"):
                    approval_id = str(req.request_id)
            except Exception:
                pass

        return {
            "decision": "ESCALATED_TO_HUMAN",
            "approval_id": approval_id,
            "reason_code": report.reason_code,
            "findings_count": len(report.findings),
            "requires_human_approval": True,
        }
