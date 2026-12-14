import logging
from typing import Any, Dict, List, Optional, Tuple
from core.security.execution_context import RESERVED_AUTH_FIELDS, TrustedExecutionContext
from core.tools.base import BaseTool
from core.tools.schemas import RiskLevel, ToolContract, ToolResult

logger = logging.getLogger("ToolRegistry")


def _matches_json_type(value: Any, expected_type: str) -> bool:
    """Validates Python values against JSON Schema primitive/container types."""
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "object":
        return isinstance(value, dict)
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "null":
        return value is None
    return True


def validate_arguments_against_schema(
    schema: Dict[str, Any],
    arguments: Dict[str, Any],
) -> Tuple[bool, Optional[str]]:
    """
    Validates tool call arguments against a ToolContract's JSON input_schema.
    Rejects missing required fields, wrong primitive/container types, invalid enum values,
    and unexpected properties when additionalProperties is False.
    """
    if not isinstance(schema, dict) or not schema:
        return True, None

    # 1. Check required properties
    required_fields = schema.get("required")
    if isinstance(required_fields, list):
        for req_key in required_fields:
            if req_key not in arguments or arguments[req_key] is None:
                return False, f"Missing required argument '{req_key}'."

    # 2. Check declared property types and enums
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for key, val in arguments.items():
            if key not in properties:
                if schema.get("additionalProperties") is False:
                    return False, f"Unexpected argument '{key}' is not allowed by tool schema."
                continue

            prop_spec = properties.get(key)
            if not isinstance(prop_spec, dict):
                continue

            expected_type = prop_spec.get("type")
            if isinstance(expected_type, str):
                if not _matches_json_type(val, expected_type):
                    return (
                        False,
                        f"Malformed argument '{key}': expected type '{expected_type}', got '{type(val).__name__}'.",
                    )
            elif isinstance(expected_type, list):
                if not any(_matches_json_type(val, t) for t in expected_type if isinstance(t, str)):
                    return (
                        False,
                        f"Malformed argument '{key}': expected one of {expected_type}, got '{type(val).__name__}'.",
                    )

            allowed_enum = prop_spec.get("enum")
            if isinstance(allowed_enum, list) and val not in allowed_enum:
                return (
                    False,
                    f"Malformed argument '{key}': value {val!r} not in allowed enum {allowed_enum}.",
                )

    return True, None


class ToolRegistry:
    """
    The Central Registry for all AZARK OS Tools.
    Manages tool registration, contract discovery, schema validation, and secure execution routing.
    """

    def __init__(self):
        self._tools: Dict[str, BaseTool] = {}

    def register(self, tool: BaseTool) -> None:
        """Registers a tool instance into the OS registry."""
        if not isinstance(tool, BaseTool):
            raise TypeError("Only instances inheriting from BaseTool can be registered.")

        tool_name = tool.name
        if tool_name in self._tools:
            logger.warning(f"Tool '{tool_name}' is already registered. Overwriting...")

        self._tools[tool_name] = tool
        logger.info(f"Tool successfully registered: '{tool_name}' (Risk: {tool.contract.risk_level.value})")

    def unregister(self, tool_name: str) -> None:
        """Removes a tool from the registry."""
        if tool_name in self._tools:
            del self._tools[tool_name]
            logger.info(f"Tool unregistered: '{tool_name}'")

    def get_tool(self, tool_name: str) -> Optional[BaseTool]:
        """Retrieves a registered tool instance by its name."""
        return self._tools.get(tool_name)

    def list_tools(self) -> List[str]:
        """Returns a list of all registered tool names."""
        return list(self._tools.keys())

    def get_all_contracts(self) -> List[ToolContract]:
        """Returns the full contracts of all registered tools."""
        return [tool.contract for tool in self._tools.values()]

    def execute_tool(
        self,
        tool_name: str,
        *,
        execution_context: Optional[TrustedExecutionContext] = None,
        **kwargs: Any,
    ) -> ToolResult:
        """Routes execution to the requested tool after strict schema and context validation."""
        if execution_context is not None and not isinstance(execution_context, TrustedExecutionContext):
            logger.error(f"Rejected invalid execution_context type for tool '{tool_name}'.")
            return ToolResult(
                success=False,
                data=None,
                evidence="POLICY_GATE_BLOCKED",
                error_message="SECURITY POLICY GATE: Invalid execution_context type; TrustedExecutionContext required.",
            )

        tool = self.get_tool(tool_name)
        if not tool:
            for bad_key in kwargs:
                if bad_key in RESERVED_AUTH_FIELDS:
                    logger.error(f"Rejected reserved authorization field '{bad_key}' on unknown tool '{tool_name}'.")
                    return ToolResult(
                        success=False,
                        data=None,
                        evidence="SECURITY_INJECTION_DETECTED",
                        error_message=f"SECURITY POLICY GATE: Reserved field '{bad_key}' is forbidden in tool arguments.",
                    )
            logger.error(f"Attempted to execute unregistered tool: '{tool_name}'")
            return ToolResult(
                success=False,
                data=None,
                evidence="UNKNOWN_TOOL_REJECTED",
                error_message=f"Tool '{tool_name}' not found in ToolRegistry.",
            )

        # Route reserved-field injections on registered tools directly to BaseTool.execute
        # so OperatorToolAuditLedger records BLOCKED_INJECTION with redacted secrets before failing closed.
        if any(bad_key in RESERVED_AUTH_FIELDS for bad_key in kwargs):
            return tool.execute(execution_context=execution_context, **kwargs)

        valid_args, schema_err = validate_arguments_against_schema(tool.contract.input_schema, kwargs)
        if not valid_args:
            logger.warning(f"Rejected malformed arguments for tool '{tool_name}': {schema_err}")
            return ToolResult(
                success=False,
                data=None,
                evidence="SCHEMA_VALIDATION_FAILED",
                error_message=f"Argument validation failed for '{tool_name}': {schema_err}",
            )

        logger.info(f"Routing execution to tool: '{tool_name}'")
        return tool.execute(execution_context=execution_context, **kwargs)
