"""
Nexus Application Layer: Execution Engine.
Sanitizes model arguments, enforces agent tool allowlists (anti-escalation),
generates action fingerprints, binds agent-scoped TrustedExecutionContext,
and routes execution to ToolRegistry.
"""

import logging
from typing import Any, Dict, Iterable, Optional, Tuple
from uuid import UUID

from core.security.execution_context import (
    RESERVED_AUTH_FIELDS,
    TrustedExecutionContext,
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from core.tools.registry import ToolRegistry
from core.tools.schemas import ToolResult

logger = logging.getLogger("AZARK.Nexus.ExecutionEngine")


class AsyncExecutionEngine:
    """Orchestrates safe action dispatching with argument sanitization and approval binding."""

    def __init__(
        self,
        tool_registry: ToolRegistry,
        event_bus=None,
        security_registry: Optional[TrustedExecutionRegistry] = None,
    ):
        self.tool_registry = tool_registry
        self.event_bus = event_bus
        self.security_registry = security_registry or TrustedExecutionRegistry()

    def sanitize_arguments(self, raw_arguments: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        """Strips reserved authorization fields injected by LLM and flags security events."""
        sanitized = {}
        injection_detected = False
        for k, v in raw_arguments.items():
            if k in RESERVED_AUTH_FIELDS:
                logger.error(f"SECURITY EVENT: Stripped reserved field '{k}' from LLM arguments.")
                injection_detected = True
            else:
                sanitized[k] = v
        return sanitized, injection_detected

    async def execute_action(
        self,
        task_id: str,
        action_id: str,
        tool_name: str,
        raw_arguments: Dict[str, Any],
        approval_grant_id: Optional[UUID] = None,
        agent_id: Optional[str] = None,
        allowed_tools: Optional[Iterable[str]] = None,
    ) -> ToolResult:
        """
        Executes a tool action with mandatory sanitization, anti-escalation allowlist check,
        and agent-scoped TrustedExecutionContext construction.
        """
        if allowed_tools is not None:
            allow_set = set(allowed_tools)
            if tool_name not in allow_set:
                logger.warning(
                    "SECURITY POLICY GATE: Blocked privilege escalation attempt by agent '%s' for tool '%s'.",
                    agent_id or "unspecified",
                    tool_name,
                )
                return ToolResult(
                    success=False,
                    data=None,
                    evidence="AGENT_TOOL_ESCALATION_BLOCKED",
                    error_message=(
                        f"SECURITY POLICY GATE: Agent '{agent_id or 'unspecified'}' is not authorized "
                        f"to invoke tool '{tool_name}'."
                    ),
                )

        sanitized_args, injection_detected = self.sanitize_arguments(raw_arguments)
        if injection_detected:
            return ToolResult(
                success=False,
                data=None,
                evidence="SECURITY_INJECTION_DETECTED",
                error_message="SECURITY REJECTION: LLM attempted to supply unauthorized approval fields.",
            )

        tool = self.tool_registry.get_tool(tool_name)
        if not tool:
            return ToolResult(
                success=False,
                data=None,
                evidence=None,
                error_message=f"Tool '{tool_name}' not registered in ToolRegistry.",
            )

        fingerprint = generate_action_fingerprint(task_id, action_id, tool_name, sanitized_args)
        context = TrustedExecutionContext(
            task_id=task_id,
            action_id=action_id,
            tool_name=tool_name,
            action_fingerprint=fingerprint,
            agent_id=agent_id,
            approval_grant_id=approval_grant_id,
            registry=self.security_registry,
        )
        return tool.execute(execution_context=context, **sanitized_args)
