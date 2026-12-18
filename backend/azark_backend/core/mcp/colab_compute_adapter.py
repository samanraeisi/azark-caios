"""
AZARK OS v2.1 — Privacy-Gated Google Colab Compute Adapter.

Wraps MCP calls to the official Google Colab remote MCP
(https://colaboratory.googleapis.com/mcp, streamable HTTP transport) with
strict AZARK security invariants:

  * Capability & subscription discovery: ``probe_subscription()`` and
    ``list_runtime_specs()`` are Tier 1 read-only, parsing FREE / PRO /
    PRO_PLUS entitlements cleanly.
  * HARD PrivacyGate enforcement before ANY outbound ``execute_code`` or
    payload upload:
      - D3_RESTRICTED secrets/credentials/private keys -> hard-blocked
        (0 bytes egress, raises ColabPrivacyViolationError) even with
        explicit_opt_in=True.
      - D2_CONFIDENTIAL -> blocked by default unless explicitly
        pseudonymized AND explicit_opt_in=True.
      - Only D0_PUBLIC / sanitized D1_INTERNAL compute jobs are allowed
        outbound.
  * PolicyGate + SHA-256 pinning hook: ``create_runtime``, ``create_session``
    and ``execute_code`` require an explicit approval grant
    (TrustedExecutionContext) and verify MCP tool definitions against
    ToolPinStore before dispatch.

100% offline by default: inject a ``transport_handler`` for unit tests; the
live MCP SDK streamable-HTTP path is only reachable when explicitly wired and
never invoked in the offline test suite.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from core.security.data_classification import DataClass, Tier1Scanner
from core.security.execution_context import TrustedExecutionContext
from core.security.privacy_gate import EgressMode, PrivacyEgressBlockedError, PrivacyGate
from core.security.provider_trust import ProviderTrustRecord, ProviderTrustRegistry
from core.mcp.tool_pinning import ToolPinStore, compute_tool_digest


class ColabPrivacyViolationError(PermissionError):
    """Raised fail-closed when Colab egress would violate AZARK privacy invariants."""


class ColabComputeAdapter:
    """Privacy-gated adapter for the Google Colab remote MCP."""

    SERVER_ID = "google_colab"
    ENDPOINT = "https://colaboratory.googleapis.com/mcp"
    PRIVILEGED_TOOLS = frozenset({"create_runtime", "create_session", "execute_code"})
    READ_ONLY_TOOLS = frozenset({"get_subscription", "list_runtime_specs"})

    # Canonical pinned tool definitions (name, description, inputSchema).
    _TOOL_DEFINITIONS: dict[str, tuple[str, dict[str, Any]]] = {
        "get_subscription": (
            "Query the active Colab subscription/entitlement tier.",
            {"type": "object", "properties": {}, "additionalProperties": False},
        ),
        "list_runtime_specs": (
            "List available Colab runtime specifications (Free/Pro/Pro+).",
            {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        ),
        "create_runtime": (
            "Provision a new Colab runtime (mutating, Tier 2+ authorization).",
            {
                "type": "object",
                "properties": {
                    "spec": {"type": "string"},
                    "display_name": {"type": "string"},
                },
                "required": ["spec"],
                "additionalProperties": False,
            },
        ),
        "list_runtimes": (
            "List the user's existing Colab runtimes (read-only).",
            {"type": "object", "properties": {}, "additionalProperties": False},
        ),
        "create_session": (
            "Create a Colab notebook session on a runtime (mutating, Tier 2+).",
            {
                "type": "object",
                "properties": {
                    "runtime_id": {"type": "string"},
                    "session_display_name": {"type": "string"},
                },
                "required": ["runtime_id"],
                "additionalProperties": False,
            },
        ),
        "execute_code": (
            "Execute Python code on a Colab runtime (mutating, privacy-gated).",
            {
                "type": "object",
                "properties": {
                    "code": {"type": "string"},
                    "runtime_id": {"type": "string"},
                },
                "required": ["code"],
                "additionalProperties": False,
            },
        ),
    }

    def __init__(
        self,
        *,
        tool_pin_store: Optional[ToolPinStore] = None,
        transport_handler: Optional[
            Callable[[str, str, dict[str, Any]], Any]
        ] = None,
        privacy_gate: Optional[PrivacyGate] = None,
        registry: Optional[ProviderTrustRegistry] = None,
    ) -> None:
        if tool_pin_store is None:
            tool_pin_store = ToolPinStore(path=None, tofu=True)
        self.tool_pin_store = tool_pin_store
        self.transport_handler = transport_handler
        self.privacy_gate = privacy_gate or PrivacyGate(registry=registry)
        self.audit_log: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ helpers
    def _audit(
        self,
        tool_name: str,
        decision: str,
        detail: str,
        *,
        granted: bool = False,
        preempted: bool = False,
    ) -> None:
        entry = {
            "server_id": self.SERVER_ID,
            "tool_name": tool_name,
            "decision": decision,
            "detail": detail,
            "granted": granted,
            "preempted": preempted,
        }
        self.audit_log.append(entry)

    async def _dispatch(
        self,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> Any:
        if self.transport_handler is not None:
            return await self.transport_handler(self.SERVER_ID, tool_name, arguments)
        raise NotImplementedError(
            "Live Colab MCP streamable-HTTP transport requires network access; "
            "inject a transport_handler for offline operation."
        )

    def _verify_pin(self, tool_name: str) -> None:
        """Verify the pinned tool definition for ``tool_name`` before dispatch."""
        description, schema = self._TOOL_DEFINITIONS[tool_name]
        self.tool_pin_store.verify_tool(
            self.SERVER_ID,
            tool_name,
            description,
            schema,
        )

    def _require_grant(
        self,
        exec_ctx: Optional[TrustedExecutionContext],
        tool_name: str,
        arguments: dict[str, Any],
    ) -> str:
        """Require an explicit approval grant for privileged/mutating tools."""
        if exec_ctx is None:
            self._audit(tool_name, "REJECTED", "Missing explicit approval grant")
            raise ColabPrivacyViolationError(
                f"Colab '{tool_name}' requires an explicit approval grant "
                "(TrustedExecutionContext)."
            )
        scoped_tool_id = f"mcp:{self.SERVER_ID}:{tool_name}"
        authorized, auth_err = exec_ctx.verify_authorization(scoped_tool_id, arguments)
        if not authorized:
            self._audit(tool_name, "REJECTED", auth_err or "Grant verification failed")
            raise ColabPrivacyViolationError(
                f"Colab '{tool_name}' not authorized: {auth_err or 'grant verification failed'}"
            )
        grant_id = getattr(exec_ctx, "approval_grant_id", None)
        self._audit(tool_name, "GRANTED", f"grant_id={grant_id}")
        return str(grant_id) if grant_id is not None else ""

    # ------------------------------------------------------------------ read-only discovery
    async def probe_subscription(self) -> dict[str, Any]:
        """Tier 1 read-only: query the Colab subscription/entitlement tier.

        Parses FREE / PRO / PRO_PLUS cleanly. No privacy gate is required
        because this carries no user compute payload.
        """
        self._verify_pin("get_subscription")
        result = await self._dispatch("get_subscription", {})
        tier = str(
            result.get("tier")
            or result.get("subscription_tier")
            or result.get("plan")
            or "FREE"
        ).upper()
        if tier not in ("FREE", "PRO", "PRO_PLUS"):
            tier = "FREE"
        self._audit("get_subscription", "ALLOWED", f"tier={tier}")
        return {"tier": tier, "entitlements": result.get("entitlements", [])}

    async def list_runtime_specs(self) -> list[dict[str, Any]]:
        """Tier 1 read-only: list available Colab runtime specifications."""
        self._verify_pin("list_runtime_specs")
        result = await self._dispatch("list_runtime_specs", {})
        specs = result.get("specs") or result.get("runtimes") or []
        if not isinstance(specs, list):
            specs = [specs]
        self._audit("list_runtime_specs", "ALLOWED", f"specs={len(specs)}")
        return specs

    # ------------------------------------------------------------------ privileged / mutating
    async def create_runtime(
        self,
        spec: str,
        *,
        exec_ctx: Optional[TrustedExecutionContext] = None,
        display_name: Optional[str] = None,
    ) -> Any:
        """Provision a Colab runtime. Requires grant + pin verification."""
        arguments = {"spec": spec, "display_name": display_name}
        self._require_grant(exec_ctx, "create_runtime", arguments)
        self._verify_pin("create_runtime")
        return await self._dispatch("create_runtime", arguments)

    async def create_session(
        self,
        runtime_id: str,
        *,
        exec_ctx: Optional[TrustedExecutionContext] = None,
        session_display_name: Optional[str] = None,
    ) -> Any:
        """Create a Colab session. Requires grant + pin verification."""
        arguments = {
            "runtime_id": runtime_id,
            "session_display_name": session_display_name,
        }
        self._require_grant(exec_ctx, "create_session", arguments)
        self._verify_pin("create_session")
        return await self._dispatch("create_session", arguments)

    async def execute_code(
        self,
        code: str,
        *,
        explicit_opt_in: bool = False,
        pseudonymized: bool = False,
        exec_ctx: Optional[TrustedExecutionContext] = None,
        runtime_id: Optional[str] = None,
    ) -> Any:
        """Execute Python code on Colab with HARD PrivacyGate enforcement.

        Fail-closed invariants:
          * D3_RESTRICTED -> always blocked (0 bytes egress), even with
            explicit_opt_in=True.
          * D2_CONFIDENTIAL -> blocked unless explicit_opt_in=True AND
            pseudonymized=True.
          * Only D0_PUBLIC / sanitized D1_INTERNAL may egress.
        """
        # --- Hard invariant 1: DataClassifier scan (offline-safe, no registry).
        classifier = Tier1Scanner()
        result = classifier.scan(code)
        data_class = result.data_class

        if data_class == DataClass.D3_RESTRICTED:
            self._audit(
                "execute_code",
                "BLOCKED",
                "D3_RESTRICTED secrets: 0 bytes egress to Colab",
            )
            raise ColabPrivacyViolationError(
                "Colab execute_code: D3_RESTRICTED secrets/credentials/private keys "
                "must never egress (0 bytes), regardless of explicit_opt_in."
            )

        if data_class == DataClass.D2_CONFIDENTIAL:
            if not (explicit_opt_in and pseudonymized):
                self._audit(
                    "execute_code",
                    "BLOCKED",
                    "D2_CONFIDENTIAL requires explicit_opt_in + pseudonymized",
                )
                raise ColabPrivacyViolationError(
                    "Colab execute_code: D2_CONFIDENTIAL requires explicit_opt_in=True "
                    "and pseudonymized=True before remote egress."
                )

        # --- Full PrivacyGate egress enforcement (converts to Colab error).
        try:
            self.privacy_gate.evaluate(
                code,
                self.ENDPOINT,
                EgressMode.APPROVED_REMOTE,
                explicit_opt_in=explicit_opt_in,
                local_available=False,
            )
        except PrivacyEgressBlockedError as exc:
            self._audit("execute_code", "BLOCKED", str(exc))
            raise ColabPrivacyViolationError(str(exc)) from exc

        # --- PolicyGate + SHA-256 pinning hook.
        arguments = {"code": code, "runtime_id": runtime_id}
        grant_id = self._require_grant(exec_ctx, "execute_code", arguments)
        self._verify_pin("execute_code")

        self._audit("execute_code", "ALLOWED", f"grant_id={grant_id}")
        return await self._dispatch("execute_code", arguments)

    # back-compat alias
    async def run_code(self, code: str, **kwargs: Any) -> Any:
        return await self.execute_code(code, **kwargs)
