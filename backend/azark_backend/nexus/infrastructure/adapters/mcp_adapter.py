"""
AZARK OS — Model Context Protocol (MCP) Isolated Adapter (Roadmap Phase 3.2 / M2).
Provides allowlisted MCP server registration, real STDIO and Streamable HTTP client
execution via pinned official Python MCP SDK (mcp==2.3.0), SecretVault credential loading,
Sentinel EgressPolicy enforcement, per-tool JSON schema validation, ToolContract mapping,
EventBus lifecycle telemetry (mcp.*), and fail-closed TrustedExecutionContext PolicyGate.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse
from uuid import uuid4

from pydantic import BaseModel, Field

from core.mcp.tool_pinning import (
    ToolPinMismatchError,
    ToolPinRecord,
    ToolPinStore,
    default_tool_pins_path,
)
from core.security.egress.models import EgressPolicy, NetworkDestinationRule
from core.security.egress.state import NetworkSecurityState
from core.security.egress.types import NetworkProfile
from core.security.execution_context import TrustedExecutionContext
from core.security.vault import SecretVault
from core.tools.registry import validate_arguments_against_schema
from core.tools.schemas import RiskLevel, ToolContract
from nexus.infrastructure.adapters.base import (
    AdapterExecutionResult,
    AdapterHealthState,
    AdapterHealthStatus,
    BaseNexusAdapter,
)

logger = logging.getLogger("AZARK.Nexus.MCP")

McpTransportHandler = Callable[[str, str, Dict[str, Any]], Awaitable[Dict[str, Any]]]

_MUTATING_TOOL_HINTS = (
    "create",
    "update",
    "delete",
    "remove",
    "write",
    "edit",
    "patch",
    "merge",
    "push",
    "commit",
    "dispatch",
    "approve",
    "exec",
    "run_command",
)

# --- SHA-256 tool-definition pinning (OWASP MCP03: rug pull / tool poisoning) ---
# Default mode is TOFU (trust on first use): the first observed definition of
# a tool from an enabled server is pinned to ``AZARK_MCP_TOOL_PINS_PATH`` (or
# the portable per-user default from ``default_tool_pins_path()``); every
# later observation is re-hashed and drift is quarantined fail-closed.
# ``AZARK_MCP_PINNING_MODE=strict`` disables TOFU: unpinned tools are rejected
# until the owner pins them explicitly via ``ToolPinStore.pin_tool``.
PINNING_MODE_ENV_VAR = "AZARK_MCP_PINNING_MODE"
PINNING_MODE_TOFU = "tofu"
PINNING_MODE_STRICT = "strict"
SUPPORTED_PINNING_MODES = frozenset({PINNING_MODE_TOFU, PINNING_MODE_STRICT})


def resolve_pinning_mode(explicit_mode: Optional[str] = None) -> str:
    """Resolve the pinning mode: explicit arg, else env, else ``tofu``.

    Unknown modes fail closed (ValueError) rather than silently degrading to
    a permissive mode.
    """
    raw = explicit_mode if explicit_mode is not None else os.getenv(PINNING_MODE_ENV_VAR)
    mode = (raw or PINNING_MODE_TOFU).strip().lower()
    if mode not in SUPPORTED_PINNING_MODES:
        logger.error(
            "SECURITY AUDIT: invalid MCP pinning mode %r (supported: %s); "
            "refusing to start fail-closed",
            mode,
            ", ".join(sorted(SUPPORTED_PINNING_MODES)),
        )
        raise ValueError(
            f"Unsupported MCP pinning mode {mode!r}; expected one of "
            f"{sorted(SUPPORTED_PINNING_MODES)} (env {PINNING_MODE_ENV_VAR})."
        )
    return mode


def build_default_tool_pin_store(pinning_mode: Optional[str] = None) -> ToolPinStore:
    """Build the default pin store (path via ``AZARK_MCP_TOOL_PINS_PATH`` / OS default)."""
    mode = resolve_pinning_mode(pinning_mode)
    # path=None resolves default_tool_pins_path(), which honours
    # AZARK_MCP_TOOL_PINS_PATH and stays portable (Linux + Windows).
    _ = default_tool_pins_path  # re-exported for callers/tests convenience
    return ToolPinStore(tofu=(mode == PINNING_MODE_TOFU))


def _validate_tool_pin_store(store: Any) -> ToolPinStore:
    if store is None or not all(
        hasattr(store, attr) for attr in ("verify_tool", "verify_tools", "is_quarantined")
    ):
        raise TypeError(
            "MCP tool pin store must provide verify_tool(), verify_tools() and "
            "is_quarantined() (see core.mcp.tool_pinning.ToolPinStore)."
        )
    return store  # type: ignore[return-value]


class McpServerRegistration(BaseModel):
    server_id: str
    transport: str = "stdio"  # stdio | streamable_http
    endpoint_or_cmd: str = ""
    command: List[str] = Field(default_factory=list)
    cwd: Optional[str] = None
    allowed_tools: List[str] = Field(default_factory=list)
    tool_schemas: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    # Full tool definitions (name/description/inputSchema) when known at
    # registration time; SHA-256-pinned/verified before the server is exposed.
    tool_definitions: List[Dict[str, Any]] = Field(default_factory=list)
    read_only: bool = True
    enabled: bool = True
    # Phase M2/M4 governance fields (backward-compatible defaults)
    auth_secret_key: Optional[str] = None
    auth_header_name: str = "Authorization"
    auth_scheme: str = "Bearer"
    extra_headers: Dict[str, str] = Field(default_factory=dict)
    extra_env: Dict[str, str] = Field(default_factory=dict)
    env_secret_keys: Dict[str, str] = Field(default_factory=dict)
    allowed_hosts: List[str] = Field(default_factory=list)
    allow_localhost: bool = False
    repo_allowlist: List[str] = Field(default_factory=list)
    require_repo_scope: bool = False
    timeout_seconds: float = Field(default=30.0, ge=0.5, le=300.0)
    max_output_bytes: int = Field(default=65_536, ge=256, le=1_048_576)
    protocol_mode: str = "legacy"  # legacy | auto
    pinned_version: Optional[str] = None
    source_repo: Optional[str] = None


class McpNexusAdapter(BaseNexusAdapter):
    adapter_id = "mcp_protocol"
    repo_slug = "modelcontextprotocol/servers"
    domain = "tool_protocol"
    requires_policy_gate = True

    def __init__(
        self,
        transport_handler: Optional[McpTransportHandler] = None,
        event_bus: Optional[Any] = None,
        vault: Optional[SecretVault] = None,
        tool_pin_store: Optional[ToolPinStore] = None,
        pin_store: Optional[ToolPinStore] = None,
        pinning_mode: Optional[str] = None,
    ) -> None:
        self._servers: Dict[str, McpServerRegistration] = {}
        self._catalog_cache: Dict[str, Dict[str, Any]] = {}
        self._transport_handler = transport_handler
        self._event_bus = event_bus
        self._vault = vault
        self.audit_log: List[Dict[str, Any]] = []
        # SHA-256 tool pinning by default. An explicitly injected store
        # (e.g. a tmp_path-backed store in offline tests) always wins;
        # otherwise a default store is attached honouring
        # AZARK_MCP_TOOL_PINS_PATH and AZARK_MCP_PINNING_MODE (tofu|strict).
        # Construction alone never writes the pin file (loads only if present,
        # fail-closed if corrupt); the first verified definition pins it.
        resolved_mode = resolve_pinning_mode(pinning_mode)
        if tool_pin_store is not None and pin_store is not None and tool_pin_store is not pin_store:
            raise ValueError(
                "Conflicting MCP tool pin stores: pass only one of "
                "tool_pin_store= / pin_store=."
            )
        injected = tool_pin_store if tool_pin_store is not None else pin_store
        if injected is not None:
            _validate_tool_pin_store(injected)
            self.tool_pin_store: ToolPinStore = injected  # type: ignore[assignment]
            self.pinning_mode = (
                PINNING_MODE_TOFU if getattr(injected, "tofu", True) else PINNING_MODE_STRICT
            )
            if pinning_mode is not None and resolved_mode != self.pinning_mode:
                logger.warning(
                    "SECURITY AUDIT: explicit pinning_mode=%s disagrees with injected "
                    "store tofu=%s; the injected store behaviour is authoritative",
                    resolved_mode,
                    getattr(injected, "tofu", True),
                )
        else:
            self.pinning_mode = resolved_mode
            self.tool_pin_store = build_default_tool_pin_store(resolved_mode)

    # -- tool pin store plumbing -------------------------------------------

    @property
    def pin_store(self) -> ToolPinStore:  # type: ignore[override]
        """Alias for ``tool_pin_store`` (both names are used by callers)."""
        return self._ensure_tool_pin_store()

    @pin_store.setter
    def pin_store(self, value: Optional[ToolPinStore]) -> None:
        self.attach_tool_pin_store(value)

    def attach_tool_pin_store(self, store: Optional[ToolPinStore]) -> ToolPinStore:
        """Attach an explicit pin store; ``None`` re-attaches the env-driven default."""
        if store is None:
            attached = build_default_tool_pin_store(getattr(self, "pinning_mode", None))
        else:
            attached = _validate_tool_pin_store(store)
        self.tool_pin_store = attached
        self.pinning_mode = (
            PINNING_MODE_TOFU if getattr(attached, "tofu", True) else PINNING_MODE_STRICT
        )
        return attached

    # Backwards-friendly alias.
    set_tool_pin_store = attach_tool_pin_store

    def _ensure_tool_pin_store(self) -> ToolPinStore:
        store = getattr(self, "tool_pin_store", None)
        if store is None:
            store = build_default_tool_pin_store(getattr(self, "pinning_mode", None))
            self.tool_pin_store = store
        else:
            # External assignment (adapter.tool_pin_store = ...) is supported
            # by core.mcp registration helpers; keep pinning_mode in sync.
            self.pinning_mode = (
                PINNING_MODE_TOFU if getattr(store, "tofu", True) else PINNING_MODE_STRICT
            )
        return store  # type: ignore[return-value]

    def _log_pin_mismatch(
        self,
        exc: ToolPinMismatchError,
        *,
        server_id: Optional[str] = None,
        tool_name: Optional[str] = None,
    ) -> None:
        logger.warning(
            "SECURITY AUDIT: MCP tool pinning blocked server_id=%s tool_name=%s "
            "expected_sha256=%s actual_sha256=%s quarantined=true "
            "reason=tool_definition_drift pinning_mode=%s detail=%s",
            exc.server_name or server_id or "",
            exc.tool_name or tool_name or "",
            exc.expected_digest or "",
            exc.actual_digest or "",
            getattr(self, "pinning_mode", PINNING_MODE_TOFU),
            exc,
        )

    def _raise_if_quarantined(
        self, server_id: str, tool_name: str, record: Optional[ToolPinRecord] = None
    ) -> None:
        """A tool quarantined earlier in the session stays blocked until repin.

        ``ToolPinStore.verify_tool`` still returns a record for a definition
        that again matches the pin, but the adapter must not let a later
        clean-looking observation silently clear the quarantine — only the
        owner's explicit ``repin_tool()`` does.
        """
        store = self._ensure_tool_pin_store()
        try:
            quarantined = bool(store.is_quarantined(str(server_id), str(tool_name)))
        except Exception:
            quarantined = False
        if not quarantined:
            return
        exc = ToolPinMismatchError(
            f"MCP tool '{server_id}.{tool_name}' is quarantined fail-closed after a "
            "tool-definition pin mismatch (rug pull / tool poisoning); owner must "
            "explicitly re-pin via ToolPinStore.repin_tool() to restore access.",
            server_name=str(server_id),
            tool_name=str(tool_name),
            expected_digest=getattr(record, "digest", None),
            actual_digest=getattr(record, "digest", None),
        )
        self._log_pin_mismatch(exc, server_id=str(server_id), tool_name=str(tool_name))
        raise exc

    def verify_tool_definition(
        self,
        server_id: str,
        definition_or_tool_name: Any,
        description: Optional[str] = None,
        input_schema: Any = None,
    ) -> ToolPinRecord:
        """Verify one tool definition fail-closed (raises ToolPinMismatchError on drift).

        Accepts either a definition mapping (``name``/``description``/
        ``inputSchema``) or ``(tool_name, description, input_schema)``.
        """
        store = self._ensure_tool_pin_store()
        if isinstance(definition_or_tool_name, Mapping):
            definition = definition_or_tool_name
            tool_name = str(definition.get("name") or definition.get("tool_name") or "")
            desc = definition.get("description")
            schema = definition.get("inputSchema", definition.get("input_schema"))
        else:
            tool_name = str(definition_or_tool_name or "")
            desc = description
            schema = input_schema
        try:
            record = store.verify_tool(str(server_id), tool_name, desc, schema)
        except ToolPinMismatchError as exc:
            self._log_pin_mismatch(exc, server_id=str(server_id), tool_name=tool_name)
            raise
        self._raise_if_quarantined(str(server_id), tool_name, record)
        return record

    def verify_tool_definitions(
        self,
        server_id: str,
        definitions: Iterable[Mapping[str, Any]],
    ) -> List[ToolPinRecord]:
        """Verify a batch of tool definitions fail-closed (raises on first drift)."""
        store = self._ensure_tool_pin_store()
        try:
            records = list(store.verify_tools(str(server_id), definitions))
        except ToolPinMismatchError as exc:
            self._log_pin_mismatch(exc, server_id=str(server_id), tool_name=exc.tool_name)
            raise
        for record in records:
            self._raise_if_quarantined(str(server_id), record.tool_name, record)
        return records

    def _registered_definition(
        self, spec: McpServerRegistration, tool_name: str
    ) -> Optional[Dict[str, Any]]:
        for definition in getattr(spec, "tool_definitions", None) or []:
            if isinstance(definition, Mapping) and str(
                definition.get("name") or definition.get("tool_name") or ""
            ) == tool_name:
                return dict(definition)
        return None

    def _candidate_definition(
        self, spec: McpServerRegistration, tool_name: str
    ) -> Optional[Dict[str, Any]]:
        """The full definition that would be exposed/dispatched for a tool, if known.

        Only real definitions (discovered cache entry or registered
        ``tool_definitions``) are candidates. Synthetic fallbacks (no known
        description/schema) are never pinned, so a later real discovery can
        still TOFU-pin cleanly instead of false-drifting against a placeholder.
        """
        cached_tools: Dict[str, Any] = {}
        cache_entry = self._catalog_cache.get(spec.server_id) or {}
        if isinstance(cache_entry, dict):
            cached_tools = cache_entry.get("tools") or {}
        cached = cached_tools.get(tool_name) if isinstance(cached_tools, dict) else None
        registered = self._registered_definition(spec, tool_name)
        if isinstance(cached, Mapping) and cached:
            schema = (
                spec.tool_schemas.get(tool_name)
                or cached.get("inputSchema")
                or cached.get("input_schema")
                or {"type": "object"}
            )
            return {
                "name": tool_name,
                "description": cached.get("description") or "",
                "inputSchema": schema,
            }
        if registered is not None:
            return {
                "name": tool_name,
                "description": registered.get("description"),
                "inputSchema": registered.get(
                    "inputSchema", registered.get("input_schema")
                ),
            }
        return None

    def _evict_cached_tool(self, server_id: str, tool_name: str) -> None:
        cache_entry = self._catalog_cache.get(server_id)
        if isinstance(cache_entry, dict):
            tools = cache_entry.get("tools")
            if isinstance(tools, dict):
                tools.pop(tool_name, None)

    def _check_tool_pin_gate(
        self, spec: McpServerRegistration, tool_name: str
    ) -> Optional[str]:
        """Fail-closed pinning gate for dispatch. Returns an error string or None."""
        store = self._ensure_tool_pin_store()
        server_id = spec.server_id
        try:
            quarantined = bool(store.is_quarantined(server_id, tool_name))
        except Exception:
            quarantined = False
        if quarantined:
            logger.warning(
                "SECURITY AUDIT: MCP tool pinning blocked server_id=%s tool_name=%s "
                "quarantined=true reason=tool_quarantined pinning_mode=%s",
                server_id,
                tool_name,
                getattr(self, "pinning_mode", PINNING_MODE_TOFU),
            )
            return (
                f"MCP tool '{server_id}.{tool_name}' is quarantined fail-closed after a "
                "tool-definition pin mismatch (rug pull / tool poisoning); owner must "
                "explicitly re-pin via ToolPinStore.repin_tool() to restore access."
            )
        candidate = self._candidate_definition(spec, tool_name)
        if candidate is None:
            if not getattr(store, "tofu", True):
                get_pin = getattr(store, "get_pin", None)
                pin = get_pin(server_id, tool_name) if callable(get_pin) else None
                if pin is None:
                    logger.warning(
                        "SECURITY AUDIT: MCP tool pinning blocked server_id=%s "
                        "tool_name=%s quarantined=false reason=unpinned_tool_strict_mode "
                        "pinning_mode=%s",
                        server_id,
                        tool_name,
                        PINNING_MODE_STRICT,
                    )
                    return (
                        f"MCP tool '{server_id}.{tool_name}' has no pin and TOFU is "
                        "disabled (strict mode); refusing fail-closed."
                    )
            return None
        try:
            store.verify_tool(
                server_id,
                tool_name,
                candidate.get("description"),
                candidate.get("inputSchema"),
            )
        except ToolPinMismatchError as exc:
            self._log_pin_mismatch(exc, server_id=server_id, tool_name=tool_name)
            self._evict_cached_tool(server_id, tool_name)
            return str(exc)
        return None

    def register_server(self, spec: McpServerRegistration) -> None:
        if spec.enabled and (
            not spec.allowed_tools
            or any(not tool.strip() or tool.strip() == "*" for tool in spec.allowed_tools)
        ):
            raise ValueError(
                f"Enabled MCP server '{spec.server_id}' requires a non-empty exact tool allowlist."
            )
        raw_definitions = getattr(spec, "tool_definitions", None) or []
        definitions: List[Dict[str, Any]] = []
        for definition in raw_definitions:
            if not isinstance(definition, Mapping):
                raise ValueError(
                    f"MCP server '{spec.server_id}' tool_definitions must be definition objects."
                )
            tool_name = str(definition.get("name") or definition.get("tool_name") or "").strip()
            if not tool_name or tool_name not in spec.allowed_tools:
                raise ValueError(
                    f"MCP server '{spec.server_id}' declares tool definition for "
                    f"non-allowlisted tool '{tool_name or '?'}'; refusing fail-closed."
                )
            definitions.append(dict(definition))
        if definitions:
            # Fail-closed BEFORE registration/exposure: drifted definitions
            # raise ToolPinMismatchError and the server is not registered.
            # Never silently re-pin here — only the owner's repin_tool() does.
            self.verify_tool_definitions(spec.server_id, definitions)
        self._servers[spec.server_id] = spec
        if definitions:
            cache_entry = self._catalog_cache.setdefault(spec.server_id, {"tools": {}})
            cached_tools = cache_entry.setdefault("tools", {})
            for definition in definitions:
                tool_name = str(definition.get("name") or definition.get("tool_name") or "")
                schema = definition.get(
                    "inputSchema", definition.get("input_schema")
                ) or {"type": "object"}
                spec.tool_schemas.setdefault(tool_name, schema)
                cached_tools[tool_name] = {
                    "namespaced_name": f"{spec.server_id}.{tool_name}",
                    "name": tool_name,
                    "description": str(definition.get("description") or ""),
                    "inputSchema": schema,
                }

    def register_github_readonly_from_env(
        self,
        *,
        secret_key: str = "GITHUB_MCP_RO_TOKEN",
        endpoint: str = "https://api.githubcopilot.com/mcp/",
        default_repos: Optional[List[str]] = None,
    ) -> McpServerRegistration:
        """
        Registers the official GitHub Remote MCP connector in strict read-only mode.
        Follows Default-Deny: remains disabled unless secret_key is populated in SecretVault.
        """
        vault = self._get_vault()
        token_present = bool((vault.get_secret(secret_key) or "").strip())
        raw_allowlist = (vault.get_secret("GITHUB_MCP_REPO_ALLOWLIST") or "").strip()
        repos = (
            [r.strip() for r in raw_allowlist.split(",") if r.strip()]
            if raw_allowlist
            else list(default_repos or [])
        )
        spec = build_github_readonly_registration(
            repo_allowlist=repos,
            enabled=token_present,
            auth_secret_key=secret_key,
            endpoint=endpoint,
        )
        self.register_server(spec)
        return spec

    def _get_vault(self) -> SecretVault:
        if self._vault is None:
            self._vault = SecretVault()
        return self._vault

    async def _publish_event(self, event_type: str, data: Dict[str, Any]) -> None:
        if not self._event_bus or not hasattr(self._event_bus, "publish"):
            return
        try:
            from nexus.domain.events import AzarkEvent

            pub = self._event_bus.publish(
                AzarkEvent(type=event_type, source=self.adapter_id, data=data)
            )
            if asyncio.iscoroutine(pub) or hasattr(pub, "__await__"):
                await pub
        except Exception as exc:
            logger.debug("MCP event '%s' publish skipped: %s", event_type, exc)

    async def _record_audit(
        self,
        server_id: str,
        tool_name: str,
        decision: str,
        detail: str,
        grant_id: Optional[str] = None,
        *,
        task_id: str = "unscoped",
        call_id: Optional[str] = None,
        duration_ms: float = 0.0,
    ) -> None:
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "adapter_id": self.adapter_id,
            "task_id": task_id,
            "call_id": call_id or f"mcp-{uuid4().hex[:10]}",
            "server_id": server_id,
            "tool_name": tool_name,
            "decision": decision,
            "detail": detail,
            "duration_ms": round(duration_ms, 2),
            "grant_id": grant_id,
        }
        self.audit_log.append(entry)
        await self._publish_event("audit.mcp.tool_call", entry)

    def _validate_remote_egress(
        self,
        spec: McpServerRegistration,
        task_id: str,
    ) -> Tuple[bool, Optional[str]]:
        """Enforces Sentinel EgressPolicy and offline isolation on remote Streamable HTTP MCP servers."""
        parsed = urlparse(spec.endpoint_or_cmd.strip())
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").strip().lower()
        if scheme not in ("http", "https") or not host:
            return False, f"Invalid remote MCP URL '{spec.endpoint_or_cmd}'."

        port = parsed.port or (443 if scheme == "https" else 80)

        if host in ("127.0.0.1", "localhost", "::1"):
            if not spec.allow_localhost:
                return False, f"Loopback MCP target '{host}' blocked (allow_localhost=False)."
            return True, None

        if scheme != "https":
            return False, "Remote non-loopback MCP servers must use HTTPS."

        effective_profile = (
            NetworkSecurityState.active_owner_override or NetworkSecurityState.system_default_profile
        )
        if effective_profile == NetworkProfile.ISOLATED:
            return False, "Remote MCP blocked: owner network profile is ISOLATED (offline mode)."

        rules = [
            NetworkDestinationRule(domain=d, ports=[443, 80], allow_subdomains=False)
            for d in spec.allowed_hosts
        ]
        policy = EgressPolicy(
            session_id=f"mcp:{spec.server_id}",
            task_id=task_id,
            allowed_destinations=rules,
            block_private_networks=True,
            block_cloud_metadata=True,
        )
        if not policy.is_destination_allowed(host, port):
            return (
                False,
                f"EgressPolicy blocked remote MCP target '{host}:{port}' (not in allowed_hosts or private/metadata IP).",
            )
        return True, None

    @staticmethod
    def _check_repo_allowlist(
        spec: McpServerRegistration,
        arguments: Dict[str, Any],
    ) -> Tuple[bool, Optional[str]]:
        """Fail-closed repository scope check when repo_allowlist is configured (e.g. GitHub MCP)."""
        if not spec.repo_allowlist:
            if spec.require_repo_scope:
                return False, "No `repo_allowlist` is configured."
            return True, None

        normalized_allowed = {r.strip().lower() for r in spec.repo_allowlist if r.strip()}
        owner = str(arguments.get("owner") or "").strip()
        repo = str(arguments.get("repo") or "").strip()
        full_repo = str(arguments.get("repository") or arguments.get("repo_full_name") or "").strip()

        candidate = ""
        if full_repo and "/" in full_repo:
            candidate = full_repo.lower()
        elif owner and repo:
            candidate = f"{owner}/{repo}".lower()

        if candidate:
            if candidate not in normalized_allowed:
                return (
                    False,
                    f"Repository '{candidate}' is outside repo_allowlist {sorted(normalized_allowed)}.",
                )
            return True, None
        if spec.require_repo_scope or ("owner" in arguments or "repo" in arguments or "repository" in arguments):
            return False, "Missing or incomplete repository scope arguments rejected by repo_allowlist."
        return True, None

    def _build_stdio_env(self, spec: McpServerRegistration) -> Dict[str, str]:
        """Builds a minimal child environment injecting only declared SecretVault keys."""
        from mcp.client.stdio import get_default_environment

        env = dict(get_default_environment())
        for env_k, env_v in (spec.extra_env or {}).items():
            if env_k and env_v is not None:
                env[str(env_k)] = str(env_v)
        vault = self._get_vault()
        for target_env_key, vault_key in spec.env_secret_keys.items():
            secret_val = vault.get_secret(vault_key)
            if secret_val:
                env[target_env_key] = secret_val
        return env

    def _build_http_headers(self, spec: McpServerRegistration) -> Tuple[Dict[str, str], Optional[str]]:
        """Loads optional remote MCP credential strictly from SecretVault."""
        headers: Dict[str, str] = {
            k: v
            for k, v in spec.extra_headers.items()
            if k.lower() != spec.auth_header_name.lower()
        }
        if spec.auth_secret_key:
            secret_val = self._get_vault().get_secret(spec.auth_secret_key)
            if not secret_val:
                return headers, f"Required SecretVault key '{spec.auth_secret_key}' is missing."
            prefix = f"{spec.auth_scheme} " if spec.auth_scheme else ""
            headers[spec.auth_header_name] = f"{prefix}{secret_val}"
        return headers, None

    def _normalize_sdk_call_result(self, raw_result: Any, max_output_bytes: int) -> Dict[str, Any]:
        """Converts MCP SDK CallToolResult into bounded, JSON-serializable untrusted data."""
        is_error = bool(getattr(raw_result, "isError", False))
        structured = getattr(raw_result, "structuredContent", None)
        content_blocks: List[Dict[str, Any]] = []
        raw_content = getattr(raw_result, "content", None) or []
        for item in raw_content:
            if hasattr(item, "model_dump"):
                content_blocks.append(item.model_dump(mode="json"))
            elif isinstance(item, dict):
                content_blocks.append(item)
            else:
                content_blocks.append({"type": "text", "text": str(item)})

        payload: Dict[str, Any] = {
            "is_error": is_error,
            "content": content_blocks,
        }
        if structured is not None:
            payload["structured_content"] = structured

        serialized = json.dumps(payload, ensure_ascii=False, default=str)
        if len(serialized.encode("utf-8")) > max_output_bytes:
            truncated_text = serialized[: max_output_bytes - 128]
            return {
                "is_error": is_error,
                "truncated": True,
                "max_output_bytes": max_output_bytes,
                "preview": truncated_text,
            }
        return payload

    async def _with_sdk_client(
        self,
        spec: McpServerRegistration,
        action_fn: Callable[[Any], Awaitable[Any]],
    ) -> Any:
        """Opens a bounded STDIO or Streamable HTTP MCP SDK Client session and guarantees cleanup."""
        import httpx2
        from mcp.client.client import Client
        from mcp.client.stdio import StdioServerParameters
        from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

        mode = spec.protocol_mode if spec.protocol_mode in ("legacy", "auto") else "legacy"

        if spec.transport == "stdio":
            if not spec.command:
                raise ValueError(
                    f"STDIO MCP server '{spec.server_id}' requires array 'command' (no shell interpolation)."
                )
            params = StdioServerParameters(
                command=spec.command[0],
                args=list(spec.command[1:]),
                env=self._build_stdio_env(spec),
                cwd=spec.cwd,
            )
            async with Client(
                params,
                read_timeout_seconds=spec.timeout_seconds,
                mode=mode,  # type: ignore[arg-type]
            ) as client:
                return await asyncio.wait_for(action_fn(client), timeout=spec.timeout_seconds)

        if spec.transport == "streamable_http":
            headers, secret_err = self._build_http_headers(spec)
            if secret_err:
                raise PermissionError(secret_err)
            timeout_cfg = httpx2.Timeout(spec.timeout_seconds, read=spec.timeout_seconds)
            async with create_mcp_http_client(headers=headers, timeout=timeout_cfg) as http_client:
                transport = streamable_http_client(
                    spec.endpoint_or_cmd,
                    http_client=http_client,
                    terminate_on_close=True,
                )
                async with Client(
                    transport,
                    read_timeout_seconds=spec.timeout_seconds,
                    mode=mode,  # type: ignore[arg-type]
                ) as client:
                    return await asyncio.wait_for(action_fn(client), timeout=spec.timeout_seconds)

        raise ValueError(f"Unsupported MCP transport '{spec.transport}'.")

    def build_tool_contracts(self, server_id: Optional[str] = None) -> List[ToolContract]:
        """Maps allowlisted MCP tools into canonical AZARK ToolContracts with server namespace."""
        contracts: List[ToolContract] = []
        targets = (
            [self._servers[server_id]]
            if server_id and server_id in self._servers
            else list(self._servers.values())
        )
        for spec in targets:
            if not spec.enabled:
                continue
            cached_tools = self._catalog_cache.get(spec.server_id, {}).get("tools", {})
            contract_tools = list(spec.allowed_tools)
            for tool_name in contract_tools:
                if tool_name == "*":
                    continue
                meta = cached_tools.get(tool_name, {}) if isinstance(cached_tools, dict) else {}
                registered_def = self._registered_definition(spec, tool_name) or {}
                schema = (
                    spec.tool_schemas.get(tool_name)
                    or meta.get("inputSchema")
                    or registered_def.get("inputSchema")
                    or registered_def.get("input_schema")
                    or {"type": "object"}
                )
                effective_description = meta.get("description") or registered_def.get("description") or ""
                # SHA-256 pinning gate: never expose a quarantined/drifted
                # tool to agents. Blocked tools are withheld (fail-closed)
                # with a structured SECURITY AUDIT log; no silent re-pin.
                pin_error = self._check_tool_pin_gate(spec, tool_name)
                if pin_error is not None:
                    continue
                is_mutating = (not spec.read_only) or any(h in tool_name.lower() for h in _MUTATING_TOOL_HINTS)
                contracts.append(
                    ToolContract(
                        name=f"{spec.server_id}.{tool_name}",
                        description=str(effective_description or f"MCP tool {tool_name} via {spec.server_id}"),
                        input_schema=schema,
                        output_schema={"type": "object"},
                        risk_level=RiskLevel.HIGH if is_mutating else RiskLevel.LOW,
                        requires_human_approval=is_mutating,
                        permissions=[f"mcp:{spec.server_id}:{tool_name}"],
                        timeout_seconds=spec.timeout_seconds,
                        resource_limits={"max_output_bytes": spec.max_output_bytes},
                        locality="local_offline"
                        if (spec.transport == "stdio" or spec.allow_localhost)
                        else "external_network",
                        offline_capable=(spec.transport == "stdio" or spec.allow_localhost),
                        audit_behavior="ledger_all",
                    )
                )
        return contracts

    async def health_check(self) -> AdapterHealthStatus:
        enabled = [s for s in self._servers.values() if s.enabled]
        return AdapterHealthStatus(
            adapter_id=self.adapter_id,
            repo_slug=self.repo_slug,
            domain=self.domain,
            status=AdapterHealthState.READY,
            execution_mode="live" if enabled else "sandboxed",
            requires_policy_gate=True,
            details=f"{len(enabled)} reviewed MCP server(s) registered",
        )

    async def execute(
        self,
        action: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> AdapterExecutionResult:
        params = parameters or {}
        task_id = str(params.get("task_id") or "unscoped")
        call_id = f"mcp-{uuid4().hex[:10]}"

        if action == "list_servers":
            return AdapterExecutionResult(
                success=True,
                adapter_id=self.adapter_id,
                output={
                    "servers": [s.model_dump(mode="json") for s in self._servers.values()]
                },
            )

        if action == "get_tool_contracts":
            sid = str(params.get("server_id") or "").strip() or None
            contracts = self.build_tool_contracts(server_id=sid)
            return AdapterExecutionResult(
                success=True,
                adapter_id=self.adapter_id,
                output={"contracts": [c.model_dump(mode="json") for c in contracts]},
            )

        if action == "list_tools":
            server_id = str(params.get("server_id") or "").strip()
            spec = self._servers.get(server_id)
            if spec is None or not spec.enabled:
                return AdapterExecutionResult(
                    success=False,
                    adapter_id=self.adapter_id,
                    error=f"MCP server '{server_id}' is not registered or disabled.",
                )
            if spec.transport == "streamable_http":
                ok_egress, egress_err = self._validate_remote_egress(spec, task_id=task_id)
                if not ok_egress:
                    await self._publish_event(
                        "mcp.tool.blocked",
                        {"task_id": task_id, "server_id": server_id, "tool_name": "tools/list", "call_id": call_id, "reason": egress_err},
                    )
                    return AdapterExecutionResult(success=False, adapter_id=self.adapter_id, error=egress_err)

            t0 = time.perf_counter()
            try:
                raw_list = await self._with_sdk_client(spec, lambda c: c.list_tools())
                discovered: Dict[str, Dict[str, Any]] = {}
                filtered_tools: List[Dict[str, Any]] = []
                for t in getattr(raw_list, "tools", []) or []:
                    t_name = str(getattr(t, "name", "") or "").strip()
                    if not t_name or t_name not in spec.allowed_tools:
                        continue
                    schema = getattr(t, "inputSchema", None) or {"type": "object"}
                    entry = {
                        "namespaced_name": f"{server_id}.{t_name}",
                        "name": t_name,
                        "description": str(getattr(t, "description", "") or ""),
                        "inputSchema": schema,
                    }
                    discovered[t_name] = entry
                    filtered_tools.append(entry)

                # SHA-256 pinning BEFORE the catalog is cached, schemas are
                # recorded, or contracts are built/exposed. Drift (rug pull)
                # quarantines the tool fail-closed: nothing from this refresh
                # is exposed, the prior clean cache is preserved, and no
                # silent re-pin happens (owner repin_tool() only).
                try:
                    self.verify_tool_definitions(server_id, filtered_tools)
                except ToolPinMismatchError as pin_exc:
                    dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    await self._record_audit(
                        server_id,
                        pin_exc.tool_name or "tools/list",
                        "TOOL_PIN_MISMATCH",
                        str(pin_exc),
                        task_id=task_id,
                        call_id=call_id,
                        duration_ms=dur_ms,
                    )
                    await self._publish_event(
                        "mcp.tool.blocked",
                        {
                            "task_id": task_id,
                            "server_id": server_id,
                            "tool_name": pin_exc.tool_name or "tools/list",
                            "call_id": call_id,
                            "reason": "tool_pin_mismatch",
                            "duration_ms": dur_ms,
                            "error": str(pin_exc),
                        },
                    )
                    return AdapterExecutionResult(
                        success=False,
                        adapter_id=self.adapter_id,
                        error=(
                            f"SECURITY AUDIT: MCP tool pinning blocked tools/list "
                            f"for '{server_id}': {pin_exc}"
                        ),
                    )
                for entry in filtered_tools:
                    spec.tool_schemas.setdefault(entry["name"], entry["inputSchema"])

                schema_hash = hashlib.sha256(
                    json.dumps(filtered_tools, sort_keys=True, ensure_ascii=False).encode("utf-8")
                ).hexdigest()[:16]
                self._catalog_cache[server_id] = {
                    "tools": discovered,
                    "schema_hash": schema_hash,
                    "refreshed_at": datetime.now(timezone.utc).isoformat(),
                    "pinned_version": spec.pinned_version,
                    "source_repo": spec.source_repo,
                }
                dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                await self._publish_event(
                    "mcp.server.connected",
                    {"task_id": task_id, "server_id": server_id, "transport": spec.transport, "call_id": call_id, "duration_ms": dur_ms},
                )
                await self._publish_event(
                    "mcp.server.catalog_refreshed",
                    {"task_id": task_id, "server_id": server_id, "tools_count": len(filtered_tools), "schema_hash": schema_hash, "duration_ms": dur_ms},
                )
                return AdapterExecutionResult(
                    success=True,
                    adapter_id=self.adapter_id,
                    output={
                        "server_id": server_id,
                        "tools": filtered_tools,
                        "schema_hash": schema_hash,
                        "contracts": [c.model_dump(mode="json") for c in self.build_tool_contracts(server_id)],
                    },
                )
            except Exception as exc:
                dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                await self._publish_event(
                    "mcp.tool.failed",
                    {"task_id": task_id, "server_id": server_id, "tool_name": "tools/list", "call_id": call_id, "duration_ms": dur_ms, "error": str(exc)},
                )
                return AdapterExecutionResult(
                    success=False,
                    adapter_id=self.adapter_id,
                    error=f"MCP list_tools failed for '{server_id}': {exc}",
                )

        if action != "call_tool":
            return AdapterExecutionResult(
                success=False,
                adapter_id=self.adapter_id,
                error=f"Unsupported MCP action '{action}'.",
            )

        server_id = str(params.get("server_id") or "").strip()
        tool_name = str(params.get("tool_name") or "").strip()
        tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        exec_ctx = params.get("execution_context")

        spec = self._servers.get(server_id)
        if spec is None or not spec.enabled:
            await self._record_audit(server_id, tool_name, "REJECTED", "Server unregistered or disabled", task_id=task_id, call_id=call_id)
            await self._publish_event("mcp.tool.blocked", {"task_id": task_id, "server_id": server_id, "tool_name": tool_name, "call_id": call_id, "reason": "server_disabled_or_unregistered"})
            return AdapterExecutionResult(
                success=False,
                adapter_id=self.adapter_id,
                error=f"MCP server '{server_id}' is not registered or disabled.",
            )

        if tool_name not in spec.allowed_tools:
            await self._record_audit(server_id, tool_name, "REJECTED", "Tool not allowlisted on MCP server", task_id=task_id, call_id=call_id)
            await self._publish_event("mcp.tool.blocked", {"task_id": task_id, "server_id": server_id, "tool_name": tool_name, "call_id": call_id, "reason": "tool_not_allowlisted"})
            return AdapterExecutionResult(
                success=False,
                adapter_id=self.adapter_id,
                error=f"MCP tool '{tool_name}' is not allowlisted on server '{server_id}'.",
            )

        # SHA-256 pinning gate before any dispatch (transport handler or SDK):
        # quarantined/drifted tools (description or inputSchema mutated
        # mid-session — rug pull / tool poisoning) are blocked fail-closed
        # with a structured SECURITY AUDIT log, never silently re-pinned.
        pin_error = self._check_tool_pin_gate(spec, tool_name)
        if pin_error is not None:
            await self._record_audit(server_id, tool_name, "TOOL_PIN_MISMATCH", pin_error, task_id=task_id, call_id=call_id)
            await self._publish_event("mcp.tool.blocked", {"task_id": task_id, "server_id": server_id, "tool_name": tool_name, "call_id": call_id, "reason": "tool_pin_mismatch", "error": pin_error})
            return AdapterExecutionResult(
                success=False,
                adapter_id=self.adapter_id,
                error=f"SECURITY AUDIT: {pin_error}",
            )

        ok_repo, repo_err = self._check_repo_allowlist(spec, tool_args)
        if not ok_repo:
            await self._record_audit(server_id, tool_name, "POLICY_GATE_BLOCKED", repo_err or "Repo scope denied", task_id=task_id, call_id=call_id)
            await self._publish_event("mcp.tool.blocked", {"task_id": task_id, "server_id": server_id, "tool_name": tool_name, "call_id": call_id, "reason": "repo_allowlist_violation"})
            return AdapterExecutionResult(success=False, adapter_id=self.adapter_id, error=f"SECURITY POLICY GATE: {repo_err}")

        declared_schema = spec.tool_schemas.get(tool_name)
        if declared_schema:
            ok_schema, schema_err = validate_arguments_against_schema(declared_schema, tool_args)
            if not ok_schema:
                await self._record_audit(server_id, tool_name, "REJECTED", f"Schema validation failed: {schema_err}", task_id=task_id, call_id=call_id)
                await self._publish_event("mcp.tool.blocked", {"task_id": task_id, "server_id": server_id, "tool_name": tool_name, "call_id": call_id, "reason": "schema_validation_failed"})
                return AdapterExecutionResult(
                    success=False,
                    adapter_id=self.adapter_id,
                    error=f"MCP argument schema validation failed for '{tool_name}': {schema_err}",
                )

        grant_id_str: Optional[str] = None
        if not spec.read_only:
            if not isinstance(exec_ctx, TrustedExecutionContext):
                await self._record_audit(
                    server_id,
                    tool_name,
                    "POLICY_GATE_BLOCKED",
                    "Missing TrustedExecutionContext for mutating MCP server",
                    task_id=task_id,
                    call_id=call_id,
                )
                await self._publish_event("mcp.tool.blocked", {"task_id": task_id, "server_id": server_id, "tool_name": tool_name, "call_id": call_id, "reason": "missing_policy_gate_grant"})
                return AdapterExecutionResult(
                    success=False,
                    adapter_id=self.adapter_id,
                    error=(
                        f"SECURITY POLICY GATE: Mutating MCP server '{server_id}' requires a verified "
                        "TrustedExecutionContext grant."
                    ),
                )

            scoped_tool_id = f"mcp:{server_id}:{tool_name}"
            authorized, auth_err = exec_ctx.verify_authorization(scoped_tool_id, tool_args)
            if not authorized:
                await self._record_audit(
                    server_id,
                    tool_name,
                    "POLICY_GATE_BLOCKED",
                    auth_err or "Grant verification failed",
                    task_id=task_id,
                    call_id=call_id,
                )
                await self._publish_event("mcp.tool.blocked", {"task_id": task_id, "server_id": server_id, "tool_name": tool_name, "call_id": call_id, "reason": "invalid_policy_gate_grant"})
                return AdapterExecutionResult(
                    success=False,
                    adapter_id=self.adapter_id,
                    error=f"SECURITY POLICY GATE: {auth_err}",
                )
            grant_id_str = str(exec_ctx.approval_grant_id)

        t0 = time.perf_counter()
        await self._publish_event(
            "mcp.tool.started",
            {"task_id": task_id, "server_id": server_id, "tool_name": tool_name, "call_id": call_id},
        )

        # Path 1: Injected transport handler (unit tests & custom bridges)
        if self._transport_handler is not None:
            try:
                result = await asyncio.wait_for(
                    self._transport_handler(server_id, tool_name, tool_args),
                    timeout=spec.timeout_seconds,
                )
                dur_ms = (time.perf_counter() - t0) * 1000.0
                await self._record_audit(server_id, tool_name, "EXECUTED", "MCP tool call succeeded", grant_id_str, task_id=task_id, call_id=call_id, duration_ms=dur_ms)
                await self._publish_event("mcp.tool.succeeded", {"task_id": task_id, "server_id": server_id, "tool_name": tool_name, "call_id": call_id, "duration_ms": round(dur_ms, 2)})
                return AdapterExecutionResult(
                    success=True,
                    adapter_id=self.adapter_id,
                    output={"server_id": server_id, "tool_name": tool_name, "namespaced_name": f"{server_id}.{tool_name}", "result": result},
                )
            except Exception as exc:
                dur_ms = (time.perf_counter() - t0) * 1000.0
                await self._record_audit(server_id, tool_name, "FAILED", str(exc), grant_id_str, task_id=task_id, call_id=call_id, duration_ms=dur_ms)
                await self._publish_event("mcp.tool.failed", {"task_id": task_id, "server_id": server_id, "tool_name": tool_name, "call_id": call_id, "duration_ms": round(dur_ms, 2), "error": str(exc)})
                return AdapterExecutionResult(success=False, adapter_id=self.adapter_id, error=f"MCP tool call failed: {exc}")

        # Path 2: Live official Python MCP SDK client (STDIO or Streamable HTTP)
        if spec.transport == "streamable_http":
            ok_egress, egress_err = self._validate_remote_egress(spec, task_id=task_id)
            if not ok_egress:
                await self._record_audit(server_id, tool_name, "POLICY_GATE_BLOCKED", egress_err or "Egress denied", grant_id_str, task_id=task_id, call_id=call_id)
                await self._publish_event("mcp.tool.blocked", {"task_id": task_id, "server_id": server_id, "tool_name": tool_name, "call_id": call_id, "reason": "egress_policy_denied"})
                return AdapterExecutionResult(success=False, adapter_id=self.adapter_id, error=egress_err)

        try:
            raw_res = await self._with_sdk_client(
                spec,
                lambda c: c.call_tool(tool_name, arguments=tool_args, read_timeout_seconds=spec.timeout_seconds),
            )
            normalized = self._normalize_sdk_call_result(raw_res, spec.max_output_bytes)
            dur_ms = (time.perf_counter() - t0) * 1000.0
            if normalized.get("is_error"):
                await self._record_audit(server_id, tool_name, "FAILED", "MCP server returned isError=true", grant_id_str, task_id=task_id, call_id=call_id, duration_ms=dur_ms)
                await self._publish_event("mcp.tool.failed", {"task_id": task_id, "server_id": server_id, "tool_name": tool_name, "call_id": call_id, "duration_ms": round(dur_ms, 2)})
                return AdapterExecutionResult(
                    success=False,
                    adapter_id=self.adapter_id,
                    output={"server_id": server_id, "tool_name": tool_name, "result": normalized},
                    error=f"MCP tool '{server_id}.{tool_name}' returned an error result.",
                )

            await self._record_audit(server_id, tool_name, "EXECUTED", "MCP SDK tool call succeeded", grant_id_str, task_id=task_id, call_id=call_id, duration_ms=dur_ms)
            await self._publish_event("mcp.tool.succeeded", {"task_id": task_id, "server_id": server_id, "tool_name": tool_name, "call_id": call_id, "duration_ms": round(dur_ms, 2)})
            return AdapterExecutionResult(
                success=True,
                adapter_id=self.adapter_id,
                output={
                    "server_id": server_id,
                    "tool_name": tool_name,
                    "namespaced_name": f"{server_id}.{tool_name}",
                    "result": normalized,
                },
            )
        except asyncio.TimeoutError:
            dur_ms = (time.perf_counter() - t0) * 1000.0
            msg = f"MCP tool '{server_id}.{tool_name}' timed out after {spec.timeout_seconds}s."
            await self._record_audit(server_id, tool_name, "TIMEOUT", msg, grant_id_str, task_id=task_id, call_id=call_id, duration_ms=dur_ms)
            await self._publish_event("mcp.tool.failed", {"task_id": task_id, "server_id": server_id, "tool_name": tool_name, "call_id": call_id, "duration_ms": round(dur_ms, 2), "error": "timeout"})
            return AdapterExecutionResult(success=False, adapter_id=self.adapter_id, error=msg)
        except Exception as exc:
            dur_ms = (time.perf_counter() - t0) * 1000.0
            msg = f"MCP call '{server_id}.{tool_name}' failed: {exc}"
            await self._record_audit(server_id, tool_name, "FAILED", str(exc), grant_id_str, task_id=task_id, call_id=call_id, duration_ms=dur_ms)
            await self._publish_event("mcp.tool.failed", {"task_id": task_id, "server_id": server_id, "tool_name": tool_name, "call_id": call_id, "duration_ms": round(dur_ms, 2), "error": str(exc)})
            return AdapterExecutionResult(success=False, adapter_id=self.adapter_id, error=msg)


GITHUB_RO_ALLOWED_TOOLS: List[str] = [
    "get_file_contents",
    "list_commits",
    "get_commit",
    "list_branches",
    "list_issues",
    "issue_read",
    "list_pull_requests",
    "pull_request_read",
    "get_pull_request_diff",
    "get_pull_request_files",
    "list_workflows",
    "list_workflow_runs",
    "get_workflow_run",
]


def build_github_readonly_registration(
    *,
    repo_allowlist: Optional[List[str]] = None,
    enabled: bool = False,
    auth_secret_key: str = "GITHUB_MCP_RO_TOKEN",
    endpoint: str = "https://api.githubcopilot.com/mcp/",
    allow_localhost: bool = False,
    allowed_hosts: Optional[List[str]] = None,
    timeout_seconds: float = 20.0,
) -> McpServerRegistration:
    """Builds a fail-closed, read-only GitHub Remote MCP server specification."""
    return McpServerRegistration(
        server_id="github_ro",
        transport="streamable_http",
        endpoint_or_cmd=endpoint,
        allowed_tools=list(GITHUB_RO_ALLOWED_TOOLS),
        read_only=True,
        enabled=enabled,
        auth_secret_key=auth_secret_key,
        auth_header_name="Authorization",
        auth_scheme="Bearer",
        extra_headers={"X-MCP-Readonly": "true"},
        allowed_hosts=list(allowed_hosts or ["api.githubcopilot.com"]),
        allow_localhost=allow_localhost,
        repo_allowlist=list(repo_allowlist or []),
        require_repo_scope=True,
        timeout_seconds=timeout_seconds,
        protocol_mode="legacy",
        pinned_version="github-mcp-remote-ro-v1",
        source_repo="github/github-mcp-server",
    )
