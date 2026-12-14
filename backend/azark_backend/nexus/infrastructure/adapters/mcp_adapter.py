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
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse
from uuid import uuid4

from pydantic import BaseModel, Field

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


class McpServerRegistration(BaseModel):
    server_id: str
    transport: str = "stdio"  # stdio | streamable_http
    endpoint_or_cmd: str = ""
    command: List[str] = Field(default_factory=list)
    cwd: Optional[str] = None
    allowed_tools: List[str] = Field(default_factory=list)
    tool_schemas: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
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
    ) -> None:
        self._servers: Dict[str, McpServerRegistration] = {}
        self._catalog_cache: Dict[str, Dict[str, Any]] = {}
        self._transport_handler = transport_handler
        self._event_bus = event_bus
        self._vault = vault
        self.audit_log: List[Dict[str, Any]] = []

    def register_server(self, spec: McpServerRegistration) -> None:
        if spec.enabled and (
            not spec.allowed_tools
            or any(not tool.strip() or tool.strip() == "*" for tool in spec.allowed_tools)
        ):
            raise ValueError(
                f"Enabled MCP server '{spec.server_id}' requires a non-empty exact tool allowlist."
            )
        self._servers[spec.server_id] = spec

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
                meta = cached_tools.get(tool_name, {})
                schema = spec.tool_schemas.get(tool_name) or meta.get("inputSchema") or {"type": "object"}
                is_mutating = (not spec.read_only) or any(h in tool_name.lower() for h in _MUTATING_TOOL_HINTS)
                contracts.append(
                    ToolContract(
                        name=f"{spec.server_id}.{tool_name}",
                        description=str(meta.get("description") or f"MCP tool {tool_name} via {spec.server_id}"),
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
                    spec.tool_schemas.setdefault(t_name, schema)
                    filtered_tools.append(entry)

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
