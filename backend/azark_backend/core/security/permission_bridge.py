"""
AZARK OS — Agent Permission Bridge (AG-04 / AZK-R6B).
Coordinates ACP permission interception, argument normalization,
PolicyGate evaluation, and asynchronous dashboard operator decisions.
"""
import asyncio
import inspect
import logging
from typing import Any, Dict, Optional, Set, Tuple, Union
from uuid import UUID

from core.agents.runtime_contract import (
    AgentExecutionMode,
    AgentPermissionRequest,
    AgentTask,
)
from core.security.execution_context import (
    TrustedExecutionRegistry,
    generate_action_fingerprint,
    RESERVED_AUTH_FIELDS,
)
from core.security.policy_gate import ApprovalStatus, PolicyGate, PendingApprovalStore

logger = logging.getLogger("AZARK.Security.PermissionBridge")


class AgentPermissionBridge:
    """
    Decoupled coordination layer mediating external agent tool permissions.
    Enforces Fail-Closed security: Any uncertain or unapproved action defaults to DENY.
    """

    READ_ONLY_SAFE_TOOLS = {
        "read_file", "grep_search", "find_files", "list_dir",
        "view", "search", "inspect", "read"
    }

    DANGEROUS_WRITE_TOOLS = {
        "write_file", "edit_file", "patch_file", "delete_file",
        "create_file", "terminal_exec", "bash", "sh", "exec", "git", "modify"
    }

    def __init__(
        self,
        policy_gate: PolicyGate,
        default_timeout_seconds: float = 120.0,
    ):
        self.policy_gate = policy_gate
        self.registry = policy_gate.registry
        self.store = policy_gate.store
        self.default_timeout_seconds = default_timeout_seconds
        self._resolution_futures: Dict[str, asyncio.Future] = {}
        self._aborted_requests: Set[str] = set()
        self._lock = asyncio.Lock()

    def normalize_and_fingerprint(
        self,
        task: AgentTask,
        transport_request_id: Union[str, int],
        tool_name: str,
        raw_arguments: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], str]:
        """Strips reserved model-injected authorization keys and computes authoritative fingerprint."""
        sanitized_args = {k: v for k, v in raw_arguments.items() if k not in RESERVED_AUTH_FIELDS}
        fingerprint = generate_action_fingerprint(
            str(task.task_id),
            str(transport_request_id),
            tool_name,
            sanitized_args
        )
        return sanitized_args, fingerprint

    async def _enqueue_store_request(self, task: AgentTask, perm_req: AgentPermissionRequest) -> None:
        if not perm_req.action_fingerprint:
            sanitized_args, fp = self.normalize_and_fingerprint(
                task,
                perm_req.transport_request_id,
                perm_req.tool_name,
                perm_req.tool_arguments,
            )
            perm_req = perm_req.model_copy(
                update={"tool_arguments": sanitized_args, "action_fingerprint": fp}
            )

        sig = inspect.signature(self.store.add_request)
        if "task_id" in sig.parameters:
            await self.store.add_request(perm_req, task_id=str(task.task_id))
        else:
            await self.store.add_request(perm_req)

        if hasattr(self.policy_gate, "emit_approval_event"):
            await self.policy_gate.emit_approval_event(
                "security.approval_required",
                {
                    "request_id": str(perm_req.transport_request_id),
                    "task_id": str(task.task_id),
                    "session_id": perm_req.session_id,
                    "tool_name": perm_req.tool_name,
                    "action_fingerprint": perm_req.action_fingerprint,
                },
            )

    async def _cleanup_aborted_request(
        self,
        req_id_str: str,
        target_status: ApprovalStatus,
        decided_by: str,
        reason: str,
        resolution_future: Optional[asyncio.Future] = None,
    ) -> None:
        async with self._lock:
            self._aborted_requests.add(req_id_str)
            self._resolution_futures.pop(req_id_str, None)

        transitioned = await self.store.transition_state(
            request_id=req_id_str,
            target_status=target_status,
            decided_by=decided_by,
            reason=reason,
        )
        if transitioned is None:
            await self.store.pop_request(req_id_str)

        if resolution_future is not None and resolution_future.done() and not resolution_future.cancelled():
            late_grant = resolution_future.result()
            if late_grant is not None and getattr(late_grant, "grant_id", None):
                self.registry.revoke_grant(late_grant.grant_id, reason=reason)

    async def evaluate_request(
        self,
        task: AgentTask,
        session_id: str,
        perm_req: AgentPermissionRequest
    ) -> Tuple[bool, Optional[UUID], str]:
        """
        Evaluates incoming ACP permission request.
        Returns: (approved: bool, grant_id: Optional[UUID], outcome_label: str)
        """
        tool_name = perm_req.tool_name
        req_id_str = str(perm_req.transport_request_id)

        # 1. READ_ONLY_PLAN Mode Enforcement
        if task.execution_mode == AgentExecutionMode.READ_ONLY_PLAN:
            if tool_name in self.DANGEROUS_WRITE_TOOLS or tool_name not in self.READ_ONLY_SAFE_TOOLS:
                logger.warning(
                    f"POLICY GATE AUTO-DENY: Tool '{tool_name}' blocked under READ_ONLY_PLAN for session '{session_id}'."
                )
                return False, None, "deny"
            # Safe read-only inspection can proceed directly
            return True, None, "allow_once"

        # 2. SANDBOX_WRITE Mode: Sensitive operations require explicit operator approval
        await self._enqueue_store_request(task, perm_req)

        loop = asyncio.get_running_loop()
        resolution_future = loop.create_future()
        async with self._lock:
            self._aborted_requests.discard(req_id_str)
            self._resolution_futures[req_id_str] = resolution_future

        logger.info(f"PermissionBridge: Queued request '{req_id_str}' for operator approval.")

        try:
            grant = await asyncio.wait_for(resolution_future, timeout=self.default_timeout_seconds)
            if grant and not getattr(grant, "is_consumed", False):
                return True, grant.grant_id, "allow_once"
            return False, None, "deny"
        except asyncio.TimeoutError:
            logger.warning(f"PermissionBridge: Request '{req_id_str}' timed out awaiting operator decision. Denying.")
            await self._cleanup_aborted_request(
                req_id_str=req_id_str,
                target_status=ApprovalStatus.EXPIRED,
                decided_by="system_timeout",
                reason="Operator approval timed out",
                resolution_future=resolution_future,
            )
            return False, None, "deny"
        except asyncio.CancelledError:
            logger.warning(f"PermissionBridge: Request '{req_id_str}' cancelled while awaiting operator decision.")
            await self._cleanup_aborted_request(
                req_id_str=req_id_str,
                target_status=ApprovalStatus.FAILED,
                decided_by="system_cancel",
                reason="Approval request cancelled",
                resolution_future=resolution_future,
            )
            raise
        finally:
            async with self._lock:
                self._resolution_futures.pop(req_id_str, None)

    async def resolve_pending_request(
        self,
        request_id: str,
        action: str,
        task_id: Optional[str] = None,
        decided_by: str = "operator",
        reason: Optional[str] = None,
    ) -> Optional[Any]:
        """Invoked by Dashboard API to resolve a pending approval request atomically."""
        req_id_str = str(request_id)
        async with self._lock:
            if req_id_str in self._aborted_requests:
                logger.warning(f"PermissionBridge: Ignoring late decision for aborted request '{req_id_str}'.")
                return None

        grant = await self.policy_gate.process_dashboard_decision(
            request_id=req_id_str,
            action=action,
            task_id=task_id,
            decided_by=decided_by,
            reason=reason,
        )

        async with self._lock:
            if req_id_str in self._aborted_requests:
                if grant is not None and getattr(grant, "grant_id", None):
                    self.registry.revoke_grant(
                        grant.grant_id,
                        reason="Request timed out or cancelled during operator resolution",
                    )
                return None

            fut = self._resolution_futures.get(req_id_str)
            if fut and not fut.done():
                fut.set_result(grant)

        return grant
