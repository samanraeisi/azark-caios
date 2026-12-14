"""
AZARK OS — OpenCode ACP Adapter (AG-02 / AG-03).
Implements the AgentRuntimeProtocol for OpenCode v2.2.6 over Agent Client Protocol v1 (JSON-RPC 2.0 stdio).
Hardened in AG-03 to execute inside an isolated Docker Sandbox.
"""

import asyncio
import json
import logging
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Set, Tuple, Union
from uuid import UUID, uuid4

from core.agents.runtime_contract import (
    AgentCapabilities,
    AgentEvent,
    AgentExecutionMode,
    AgentPermissionRequest,
    AgentResult,
    AgentRuntimeProtocol,
    AgentSession,
    AgentSessionStatus,
    AgentTask,
    AgentTransport,
)
from core.agents.sandbox.launcher import SandboxProcessLauncher
from core.agents.sandbox.models import SandboxProcessHandle
from core.security.execution_context import (
    ApprovalGrant,
    ApprovalSource,
    TrustedExecutionContext,
    TrustedExecutionRegistry,
    generate_action_fingerprint,
    RESERVED_AUTH_FIELDS,
)
from core.tools.schemas import ToolResult
from nexus.domain.events import AzarkEvent, EventPriority

logger = logging.getLogger("AZARK.Agent.OpenCodeACPAdapter")


READ_ONLY_SAFE_TOOLS: Set[str] = {
    "read_file",
    "grep_search",
    "find_files",
    "list_dir",
    "view",
    "search",
    "inspect",
    "read",
}

DANGEROUS_WRITE_TOOLS: Set[str] = {
    "write_file",
    "edit_file",
    "patch_file",
    "delete_file",
    "create_file",
    "terminal_exec",
    "bash",
    "sh",
    "exec",
    "git",
    "modify",
}


@dataclass
class _ManagedSessionContext:
    """Internal lifecycle context for an isolated OpenCode ACP session."""
    task: AgentTask
    session: AgentSession
    process: Optional[Any]
    external_session_id: Optional[str]
    stdin_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pending_requests: Dict[Union[str, int], asyncio.Future] = field(default_factory=dict)
    pending_permissions: Dict[Union[str, int], AgentPermissionRequest] = field(default_factory=dict)
    trusted_contexts: Dict[Union[str, int], TrustedExecutionContext] = field(default_factory=dict)
    permission_tasks: Dict[Union[str, int], asyncio.Task] = field(default_factory=dict)
    event_queue: asyncio.Queue[Optional[AgentEvent]] = field(default_factory=asyncio.Queue)
    stdout_task: Optional[asyncio.Task] = None
    stderr_task: Optional[asyncio.Task] = None
    initial_workspace_snapshot: Dict[str, float] = field(default_factory=dict)
    observed_modified_files: List[str] = field(default_factory=list)
    completed_event: asyncio.Event = field(default_factory=asyncio.Event)
    result_summary: str = ""
    error_message: Optional[str] = None
    stop_reason: Optional[str] = None
    is_cleaned_up: bool = False


class OpenCodeACPAdapter(AgentRuntimeProtocol):
    """
    Adapter connecting OpenCode v2.2.6 to the AZARK Agent Runtime Contract via ACP v1.
    Production execution is strictly sandboxed inside a Docker container.
    """

    DEFAULT_EXECUTABLE = (
        shutil.which("opencode")
        or str(Path.home() / ".opencode" / "bin" / ("opencode.exe" if os.name == "nt" else "opencode"))
    )
    DEFAULT_WORKSPACE_ROOT = str(Path(__file__).resolve().parents[4])

    def __init__(
        self,
        executable: Optional[str] = None,
        workspace_root: Optional[Union[str, Path]] = None,
        event_bus: Optional[Any] = None,
        security_registry: Optional[TrustedExecutionRegistry] = None,
        permission_bridge: Optional[Any] = None,
        tool_registry: Optional[Any] = None,
        concurrency_limit: int = 1,
        startup_timeout_seconds: float = 15.0,
        shutdown_grace_seconds: float = 2.0,
        acp_args: Optional[List[str]] = None,
        process_factory: Optional[Callable[..., Any]] = None,
        sandbox_launcher: Optional[SandboxProcessLauncher] = None,
        enable_host_execution_test_only: bool = False,
    ):
        self.executable = executable or self.DEFAULT_EXECUTABLE
        self.workspace_root = Path(workspace_root or self.DEFAULT_WORKSPACE_ROOT).resolve()
        self.event_bus = event_bus
        self.permission_bridge = permission_bridge
        self.tool_registry = tool_registry
        self.security_registry = (
            security_registry
            or (getattr(permission_bridge, "registry", None) if permission_bridge else None)
            or TrustedExecutionRegistry()
        )
        self.concurrency_limit = concurrency_limit
        self.startup_timeout_seconds = startup_timeout_seconds
        self.shutdown_grace_seconds = shutdown_grace_seconds
        self.acp_args = acp_args if acp_args is not None else ["acp"]
        self.process_factory = process_factory
        self.sandbox_launcher = sandbox_launcher
        self.enable_host_execution_test_only = enable_host_execution_test_only

        self._sessions: Dict[str, _ManagedSessionContext] = {}
        self._global_lock = asyncio.Lock()
        self._cached_capabilities: Optional[AgentCapabilities] = None
        self._request_counter = 0

    async def capabilities(self) -> AgentCapabilities:
        if self._cached_capabilities:
            return self._cached_capabilities

        return AgentCapabilities(
            transport=AgentTransport.ACP_STDIO,
            protocol_version=1,
            available_session_operations=["session/new", "session/prompt", "session/cancel"],
            supports_load_session=False,
            prompt_capabilities={"text": True, "embedded_context": True},
            image_capabilities={"supported": False},
            mcp_capabilities={"servers_advertised": False},
            auth_methods=[],
            other_features={"concurrency_limit": self.concurrency_limit, "sandboxed": True},
            raw_metadata={"adapter": "AZARK-AG03", "runtime": "OpenCode v2.2.6 Sandbox"},
        )

    def _validate_workspace(self, requested_path: str) -> Path:
        if not requested_path or not os.path.isabs(requested_path):
            raise ValueError(f"Workspace path must be an absolute path: '{requested_path}'")

        resolved_target = Path(requested_path).resolve()
        resolved_root = self.workspace_root.resolve()

        try:
            resolved_target.relative_to(resolved_root)
        except ValueError:
            raise PermissionError(
                f"SECURITY REJECTION: Workspace '{resolved_target}' escapes authorized root '{resolved_root}'."
            )

        resolved_posix = resolved_target.as_posix()
        root_posix = resolved_root.as_posix()
        forbidden_markers = [".env", ".git", ".ssh", "azark_backend/core", "azark_backend/nexus"]
        for marker in forbidden_markers:
            if marker in resolved_posix and resolved_posix != root_posix:
                raise PermissionError(f"SECURITY REJECTION: Target path contains forbidden marker '{marker}'.")

        if resolved_target.is_symlink():
            real_target = resolved_target.readlink().resolve()
            if not real_target.is_relative_to(resolved_root):
                raise PermissionError("SECURITY REJECTION: Symlink points outside authorized workspace.")

        resolved_target.mkdir(parents=True, exist_ok=True)
        return resolved_target

    @staticmethod
    def _snapshot_workspace(target_dir: Path) -> Dict[str, float]:
        import os
        snapshot: Dict[str, float] = {}
        if not target_dir.exists():
            return snapshot
        ignored = {".git", ".venv", "venv", "node_modules", "models", "runtime", "__pycache__", "dist", "build"}
        for root, dirs, files in os.walk(str(target_dir)):
            dirs[:] = [d for d in dirs if d not in ignored]
            for f in files:
                full_p = Path(root) / f
                if not full_p.is_symlink():
                    try:
                        rel_p = str(full_p.relative_to(target_dir))
                        snapshot[rel_p] = full_p.stat().st_mtime
                    except OSError:
                        pass
        return snapshot

    async def _spawn_process(
        self,
        workspace_path: Path,
        task: Optional[AgentTask] = None,
        session_id: Optional[str] = None,
    ) -> Any:
        """
        Spawns the ACP process. Enforces Docker Sandbox in production.
        Never executes directly on host unless explicitly mocked for unit testing.
        """
        # Test-only hook: Mocked process factory
        if self.process_factory:
            res = self.process_factory(
                self.executable,
                *self.acp_args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(workspace_path),
            )
            if asyncio.iscoroutine(res) or hasattr(res, "__await__"):
                return await res
            return res

        # If executable is explicitly custom or test-only host execution is requested, validate path
        if self.enable_host_execution_test_only or (self.executable != self.DEFAULT_EXECUTABLE and not self.process_factory):
            exe_path = Path(self.executable)
            if not exe_path.exists() or not os.access(exe_path, os.X_OK):
                raise FileNotFoundError(f"OpenCode executable not found or not executable at: {self.executable}")

        # Explicit test-only direct host execution
        if self.enable_host_execution_test_only:
            safe_env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": str(Path.home()),
                "USERPROFILE": str(Path.home()),
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
                "PYTHONIOENCODING": "utf-8",
                "NO_COLOR": "1",
            }
            if os.name == "nt":
                for win_key in ("SYSTEMROOT", "COMSPEC", "TEMP", "TMP"):
                    if os.environ.get(win_key):
                        safe_env[win_key] = os.environ[win_key]
            return await asyncio.create_subprocess_exec(
                self.executable,
                *self.acp_args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(workspace_path),
                env=safe_env,
            )

        # Fail-closed production path: Docker sandbox launcher
        launcher = self.sandbox_launcher or SandboxProcessLauncher()
        effective_task = task or AgentTask(
            task_id=uuid4(),
            trace_id="system-direct",
            instruction="",
            workspace_dir=str(workspace_path),
        )
        effective_session_id = session_id or f"opencode-{uuid4().hex[:8]}"

        return await launcher.launch(
            task=effective_task,
            session_id=effective_session_id,
            workspace_path=workspace_path,
            command_args=self.acp_args,
        )

    def _next_request_id(self) -> int:
        self._request_counter += 1
        return self._request_counter

    async def _send_jsonrpc_request(
        self,
        ctx: _ManagedSessionContext,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        req_id: Optional[Union[str, int]] = None,
        timeout: Optional[float] = None,
    ) -> Any:
        if not ctx.process or ctx.process.returncode is not None:
            raise RuntimeError("ACP process is not running.")

        if req_id is None:
            req_id = self._next_request_id()

        loop = asyncio.get_running_loop()
        future = loop.create_future()
        ctx.pending_requests[req_id] = future

        payload = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params or {},
        }
        message_bytes = (json.dumps(payload) + "\n").encode("utf-8")

        async with ctx.stdin_lock:
            try:
                ctx.process.stdin.write(message_bytes)
                await ctx.process.stdin.drain()
            except Exception as exc:
                ctx.pending_requests.pop(req_id, None)
                raise RuntimeError(f"Failed to write JSON-RPC request to stdin: {exc}") from exc

        try:
            effective_timeout = timeout or self.startup_timeout_seconds
            return await asyncio.wait_for(future, timeout=effective_timeout)
        except asyncio.TimeoutError:
            ctx.pending_requests.pop(req_id, None)
            raise TimeoutError(f"ACP request '{method}' timed out after {effective_timeout}s.")
        except Exception:
            ctx.pending_requests.pop(req_id, None)
            raise

    async def _send_jsonrpc_notification(
        self,
        ctx: _ManagedSessionContext,
        method: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> None:
        if not ctx.process or ctx.process.returncode is not None:
            return

        payload = {
            "jsonrpc": "2.0",
            "method": method,
            "params": params or {},
        }
        message_bytes = (json.dumps(payload) + "\n").encode("utf-8")
        async with ctx.stdin_lock:
            try:
                ctx.process.stdin.write(message_bytes)
                await ctx.process.stdin.drain()
            except Exception as exc:
                logger.warning(f"Failed to send ACP notification '{method}': {exc}")

    async def _send_jsonrpc_response(
        self,
        ctx: _ManagedSessionContext,
        req_id: Union[str, int],
        result: Optional[Any] = None,
        error: Optional[Dict[str, Any]] = None,
    ) -> None:
        if not ctx.process or ctx.process.returncode is not None:
            return

        payload: Dict[str, Any] = {"jsonrpc": "2.0", "id": req_id}
        if error is not None:
            payload["error"] = error
        else:
            payload["result"] = result or {}

        message_bytes = (json.dumps(payload) + "\n").encode("utf-8")
        async with ctx.stdin_lock:
            try:
                ctx.process.stdin.write(message_bytes)
                await ctx.process.stdin.drain()
            except Exception as exc:
                logger.error(f"Failed to send JSON-RPC response for ID '{req_id}': {exc}")

    async def _stdout_reader_loop(self, ctx: _ManagedSessionContext) -> None:
        stdout = ctx.process.stdout
        while True:
            try:
                line = await stdout.readline()
                if not line:
                    break

                raw_line = line.decode("utf-8", errors="replace").strip()
                if not raw_line:
                    continue

                try:
                    msg = json.loads(raw_line)
                except Exception:
                    logger.error(f"Protocol Violation: Received non-JSON stdout line: {raw_line[:120]}")
                    continue

                await self._route_incoming_message(ctx, msg)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error(f"Unexpected error in ACP stdout reader: {exc}")
                break

        for req_id, fut in list(ctx.pending_requests.items()):
            if not fut.done():
                fut.set_exception(RuntimeError("ACP subprocess terminated unexpectedly with pending requests."))
        ctx.pending_requests.clear()

        if ctx.session.status in (AgentSessionStatus.ACTIVE, AgentSessionStatus.INITIALIZING):
            ctx.session.status = AgentSessionStatus.FAILED
            ctx.error_message = "Subprocess exited prematurely."
            await self._emit_event(
                ctx,
                "agent.failed",
                {"error": ctx.error_message, "exit_code": ctx.process.returncode},
            )
        ctx.completed_event.set()
        await ctx.event_queue.put(None)

    async def _stderr_reader_loop(self, ctx: _ManagedSessionContext) -> None:
        stderr = ctx.process.stderr
        while True:
            try:
                line = await stderr.readline()
                if not line:
                    break
                decoded = line.decode("utf-8", errors="replace").strip()
                if decoded:
                    logger.debug(f"[OpenCode stderr] {decoded}")
            except (asyncio.CancelledError, Exception):
                break

    async def _route_incoming_message(self, ctx: _ManagedSessionContext, msg: Dict[str, Any]) -> None:
        if "id" in msg and ("result" in msg or "error" in msg):
            req_id = msg["id"]
            fut = ctx.pending_requests.pop(req_id, None)
            if fut and not fut.done():
                if "error" in msg:
                    fut.set_exception(RuntimeError(f"ACP Error from agent: {msg['error']}"))
                else:
                    fut.set_result(msg.get("result", {}))
            return

        if "id" in msg and "method" in msg:
            asyncio.create_task(self._handle_agent_incoming_request(ctx, msg))
            return

        if "method" in msg and "id" not in msg:
            await self._handle_agent_incoming_notification(ctx, msg)

    async def _handle_agent_incoming_request(self, ctx: _ManagedSessionContext, msg: Dict[str, Any]) -> None:
        req_id = msg["id"]
        method = msg["method"]
        params = msg.get("params", {})

        if method in ("session/requestPermission", "permission/request", "tools/call"):
            tool_call = params.get("toolCall", params)
            tool_name = (
                tool_call.get("tool")
                or tool_call.get("tool_name")
                or tool_call.get("name")
                or "unknown_tool"
            )
            raw_args = tool_call.get("arguments") or tool_call.get("parameters") or {}
            sanitized_args = {k: v for k, v in raw_args.items() if k not in RESERVED_AUTH_FIELDS}

            fingerprint = generate_action_fingerprint(
                str(ctx.task.task_id),
                str(req_id),
                tool_name,
                sanitized_args,
            )

            perm_req = AgentPermissionRequest(
                session_id=ctx.session.session_id,
                transport_request_id=req_id,
                tool_call_id=tool_call.get("id"),
                tool_name=tool_name,
                tool_arguments=sanitized_args,
                available_options=["allow_once", "deny"],
                action_fingerprint=fingerprint,
                metadata={"raw_params": params},
            )

            ctx.pending_permissions[req_id] = perm_req
            ctx.session.status = AgentSessionStatus.PAUSED_FOR_APPROVAL

            if ctx.task.execution_mode == AgentExecutionMode.READ_ONLY_PLAN:
                if tool_name in DANGEROUS_WRITE_TOOLS or tool_name not in READ_ONLY_SAFE_TOOLS:
                    logger.warning(
                        f"SECURITY POLICY GATE: Auto-denying dangerous tool '{tool_name}' in READ_ONLY_PLAN mode."
                    )
                    await self.respond_permission(
                        session_id=ctx.session.session_id,
                        transport_request_id=req_id,
                        approved=False,
                    )
                    return

            await self._emit_event(
                ctx,
                "agent.permission.requested",
                {
                    "transport_request_id": req_id,
                    "tool_name": tool_name,
                    "arguments": sanitized_args,
                    "action_fingerprint": fingerprint,
                },
            )
            if self.permission_bridge is not None:
                perm_task = asyncio.create_task(
                    self._evaluate_and_respond_permission(ctx, req_id, perm_req)
                )
                ctx.permission_tasks[req_id] = perm_task
        else:
            await self._send_jsonrpc_response(
                ctx,
                req_id,
                error={"code": -32601, "message": f"Method '{method}' is not supported by AZARK ACP client."},
            )

    async def _handle_agent_incoming_notification(self, ctx: _ManagedSessionContext, msg: Dict[str, Any]) -> None:
        method = msg["method"]
        params = msg.get("params", {})

        if method in ("session/update", "agent/progress"):
            update = params.get("update", params)
            text_chunk = update.get("text") or update.get("content") or ""
            if text_chunk:
                ctx.result_summary += str(text_chunk)

            await self._emit_event(ctx, "agent.progress", {"content": text_chunk, "raw": update})

            if update.get("status") == "completed":
                ctx.session.status = AgentSessionStatus.COMPLETED
                ctx.completed_event.set()
                await self._emit_event(ctx, "agent.completed", {"summary": ctx.result_summary})
        elif method == "session/ready":
            await self._emit_event(ctx, "agent.session.ready", {"session_id": ctx.session.session_id})

    async def _emit_event(self, ctx: _ManagedSessionContext, event_type: str, payload: Dict[str, Any]) -> None:
        event = AgentEvent(
            session_id=ctx.session.session_id,
            task_id=ctx.task.task_id,
            event_type=event_type,
            payload=payload,
            source_runtime="opencode",
        )
        await ctx.event_queue.put(event)

        if self.event_bus and hasattr(self.event_bus, "publish"):
            try:
                azark_event = AzarkEvent(
                    type=event_type,
                    source="agent:opencode_acp",
                    trace_id=ctx.task.trace_id,
                    priority=EventPriority.NORMAL,
                    data={"session_id": ctx.session.session_id, **payload},
                )
                await self.event_bus.publish(azark_event)
            except Exception as exc:
                logger.debug(f"EventBus publish skipped/failed: {exc}")

    async def start_session(self, task: AgentTask) -> AgentSession:
        async with self._global_lock:
            active_count = sum(
                1 for s in self._sessions.values()
                if s.session.status in (AgentSessionStatus.ACTIVE, AgentSessionStatus.INITIALIZING)
            )
            if active_count >= self.concurrency_limit:
                raise RuntimeError(
                    f"Concurrency limit ({self.concurrency_limit}) reached for OpenCode ACP Adapter."
                )

        workspace_path = self._validate_workspace(task.workspace_dir)
        initial_snapshot = await asyncio.to_thread(self._snapshot_workspace, workspace_path)
        session_id = f"opencode-{uuid4()}"

        # 1. Spawn Process (Docker Sandbox in production)
        proc = await self._spawn_process(workspace_path, task=task, session_id=session_id)

        session = AgentSession(
            task_id=task.task_id,
            session_id=session_id,
            runtime_id="opencode",
            workspace_dir=str(workspace_path),
            status=AgentSessionStatus.INITIALIZING,
            negotiated_protocol_version=1,
        )

        ctx = _ManagedSessionContext(
            task=task,
            session=session,
            process=proc,
            external_session_id=None,
            initial_workspace_snapshot=initial_snapshot,
        )

        # 2. Start reader tasks
        ctx.stdout_task = asyncio.create_task(self._stdout_reader_loop(ctx))
        ctx.stderr_task = asyncio.create_task(self._stderr_reader_loop(ctx))

        self._sessions[session_id] = ctx

        # 3. Initialize ACP v1 Handshake
        init_req = {
            "protocolVersion": 1,
            "clientCapabilities": {},
            "clientInfo": {"name": "AZARK OS", "version": "AG-03"},
        }
        try:
            init_res = await self._send_jsonrpc_request(ctx, "initialize", init_req, timeout=self.startup_timeout_seconds)
            negotiated_version = init_res.get("protocolVersion")
            if negotiated_version != 1:
                raise ValueError(f"Incompatible ACP protocol version negotiated: {negotiated_version}")

            self._cached_capabilities = AgentCapabilities(
                transport=AgentTransport.ACP_STDIO,
                protocol_version=1,
                available_session_operations=["session/new", "session/prompt", "session/cancel"],
                prompt_capabilities=init_res.get("capabilities", {}).get("prompts", {}),
                raw_metadata=init_res,
            )
        except Exception as exc:
            await self._cleanup_session(ctx)
            raise RuntimeError(f"ACP initialization handshake failed: {exc}") from exc

        # 4. Create external ACP session
        try:
            session_new_params = {"cwd": str(workspace_path), "mcpServers": []}
            new_res = await self._send_jsonrpc_request(ctx, "session/new", session_new_params)
            ctx.external_session_id = new_res.get("sessionId") or new_res.get("session_id") or str(uuid4())
            if ctx.session.status == AgentSessionStatus.INITIALIZING:
                ctx.session.status = AgentSessionStatus.ACTIVE
            await self._emit_event(ctx, "agent.session.started", {"session_id": session_id})
        except Exception as exc:
            await self._cleanup_session(ctx)
            raise RuntimeError(f"ACP session/new creation failed: {exc}") from exc

        return session

    async def send_message(self, session_id: str, message: str) -> None:
        ctx = self._sessions.get(session_id)
        if not ctx or ctx.session.status not in (AgentSessionStatus.ACTIVE, AgentSessionStatus.PAUSED_FOR_APPROVAL):
            raise ValueError(f"Session '{session_id}' is not in an active operational state.")

        prompt_payload = {
            "sessionId": ctx.external_session_id,
            "prompt": [{"type": "text", "text": message}],
        }
        await self._send_jsonrpc_request(ctx, "session/prompt", prompt_payload, timeout=ctx.task.timeout_seconds)

    async def stream_events(self, session_id: str) -> AsyncIterator[AgentEvent]:
        ctx = self._sessions.get(session_id)
        if not ctx:
            raise ValueError(f"Session '{session_id}' not found.")

        while True:
            try:
                event = await ctx.event_queue.get()
                if event is None:
                    break
                yield event
                if event.event_type in ("agent.completed", "agent.failed", "agent.cancelled"):
                    break
            except asyncio.CancelledError:
                break

    async def respond_permission(
        self,
        session_id: str,
        transport_request_id: Union[str, int],
        approved: bool,
        grant_id: Optional[UUID] = None,
    ) -> None:
        ctx = self._sessions.get(session_id)
        if not ctx:
            raise ValueError(f"Session '{session_id}' not found.")

        perm_req = ctx.pending_permissions.pop(transport_request_id, None)
        if not perm_req:
            if isinstance(transport_request_id, int):
                perm_req = ctx.pending_permissions.pop(str(transport_request_id), None)
            elif isinstance(transport_request_id, str) and transport_request_id.isdigit():
                perm_req = ctx.pending_permissions.pop(int(transport_request_id), None)
        if not perm_req:
            raise ValueError(f"No pending permission request matching ID '{transport_request_id}'.")

        if approved:
            if ctx.task.execution_mode == AgentExecutionMode.READ_ONLY_PLAN:
                if perm_req.tool_name in DANGEROUS_WRITE_TOOLS or perm_req.tool_name not in READ_ONLY_SAFE_TOOLS:
                    raise PermissionError(
                        f"SECURITY REJECTION: Tool '{perm_req.tool_name}' cannot be approved in READ_ONLY_PLAN mode."
                    )

            if grant_id:
                perm_req.bind_security_grant(grant_id, perm_req.action_fingerprint or "")
                trusted_ctx = self.build_trusted_execution_context(
                    task_id=str(ctx.task.task_id),
                    action_id=str(transport_request_id),
                    tool_name=perm_req.tool_name,
                    arguments=perm_req.tool_arguments,
                    grant_id=grant_id,
                    action_fingerprint=perm_req.action_fingerprint,
                )
                ctx.trusted_contexts[transport_request_id] = trusted_ctx
                ctx.trusted_contexts[str(transport_request_id)] = trusted_ctx

            await self._send_jsonrpc_response(ctx, transport_request_id, result={"outcome": "allow_once"})
            decision_label = "allow_once"
        else:
            await self._send_jsonrpc_response(ctx, transport_request_id, result={"outcome": "deny"})
            decision_label = "deny"

        ctx.session.status = AgentSessionStatus.ACTIVE
        await self._emit_event(
            ctx,
            "agent.permission.resolved",
            {"transport_request_id": transport_request_id, "outcome": decision_label},
        )

    async def _evaluate_and_respond_permission(
        self,
        ctx: _ManagedSessionContext,
        req_id: Union[str, int],
        perm_req: AgentPermissionRequest,
    ) -> None:
        try:
            approved, grant_id, _ = await self.permission_bridge.evaluate_request(
                ctx.task,
                ctx.session.session_id,
                perm_req,
            )
            if not ctx.is_cleaned_up and (
                req_id in ctx.pending_permissions or str(req_id) in ctx.pending_permissions
            ):
                await self.respond_permission(
                    session_id=ctx.session.session_id,
                    transport_request_id=req_id,
                    approved=bool(approved),
                    grant_id=grant_id if approved else None,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(f"PermissionBridge evaluation failed for request '{req_id}': {exc}")
            if not ctx.is_cleaned_up and (
                req_id in ctx.pending_permissions or str(req_id) in ctx.pending_permissions
            ):
                await self.respond_permission(
                    session_id=ctx.session.session_id,
                    transport_request_id=req_id,
                    approved=False,
                )
        finally:
            ctx.permission_tasks.pop(req_id, None)

    def build_trusted_execution_context(
        self,
        task_id: str,
        action_id: Union[str, int],
        tool_name: str,
        arguments: Dict[str, Any],
        grant_id: Optional[UUID],
        action_fingerprint: Optional[str] = None,
    ) -> TrustedExecutionContext:
        sanitized_args = {k: v for k, v in arguments.items() if k not in RESERVED_AUTH_FIELDS}
        fp = action_fingerprint or generate_action_fingerprint(
            str(task_id),
            str(action_id),
            tool_name,
            sanitized_args,
        )
        return TrustedExecutionContext(
            task_id=str(task_id),
            action_id=str(action_id),
            tool_name=tool_name,
            action_fingerprint=fp,
            approval_grant_id=grant_id,
            registry=self.security_registry,
        )

    async def execute_authorized_tool_call(
        self,
        session_id: str,
        transport_request_id: Union[str, int],
        tool_name: str,
        raw_arguments: Dict[str, Any],
        grant_id: Optional[UUID] = None,
    ) -> ToolResult:
        if self.tool_registry is None:
            raise RuntimeError("SECURITY POLICY GATE: ToolRegistry is not wired to OpenCodeACPAdapter.")

        ctx = self._sessions.get(session_id)
        if not ctx:
            raise ValueError(f"Session '{session_id}' not found.")

        sanitized_args = {k: v for k, v in raw_arguments.items() if k not in RESERVED_AUTH_FIELDS}
        if len(sanitized_args) != len(raw_arguments):
            return ToolResult(
                success=False,
                data=None,
                evidence="SECURITY_INJECTION_DETECTED",
                error_message="SECURITY REJECTION: Untrusted reserved authorization fields supplied in arguments.",
            )

        if ctx.task.execution_mode == AgentExecutionMode.READ_ONLY_PLAN:
            if tool_name in DANGEROUS_WRITE_TOOLS or tool_name not in READ_ONLY_SAFE_TOOLS:
                return ToolResult(
                    success=False,
                    data=None,
                    evidence="POLICY_GATE_BLOCKED",
                    error_message=f"SECURITY POLICY GATE: Tool '{tool_name}' blocked in READ_ONLY_PLAN mode.",
                )

        resolved_grant_id = grant_id
        exec_ctx = ctx.trusted_contexts.get(transport_request_id) or ctx.trusted_contexts.get(str(transport_request_id))

        if resolved_grant_id is None and exec_ctx is not None:
            resolved_grant_id = exec_ctx.approval_grant_id

        if resolved_grant_id is None and self.permission_bridge is not None:
            _, fp = self.permission_bridge.normalize_and_fingerprint(
                ctx.task,
                transport_request_id,
                tool_name,
                sanitized_args,
            )
            perm_req = AgentPermissionRequest(
                session_id=session_id,
                transport_request_id=transport_request_id,
                tool_name=tool_name,
                tool_arguments=sanitized_args,
                action_fingerprint=fp,
                metadata={"task_id": str(ctx.task.task_id)},
            )
            approved, evaluated_grant_id, _ = await self.permission_bridge.evaluate_request(
                ctx.task,
                session_id,
                perm_req,
            )
            if not approved:
                return ToolResult(
                    success=False,
                    data=None,
                    evidence="POLICY_GATE_BLOCKED",
                    error_message=f"SECURITY POLICY GATE: Operator or policy denied tool '{tool_name}'.",
                )
            resolved_grant_id = evaluated_grant_id

        if exec_ctx is None or (resolved_grant_id and exec_ctx.approval_grant_id != resolved_grant_id):
            exec_ctx = self.build_trusted_execution_context(
                task_id=str(ctx.task.task_id),
                action_id=str(transport_request_id),
                tool_name=tool_name,
                arguments=sanitized_args,
                grant_id=resolved_grant_id,
            )
            ctx.trusted_contexts[transport_request_id] = exec_ctx
            ctx.trusted_contexts[str(transport_request_id)] = exec_ctx

        return self.tool_registry.execute_tool(
            tool_name,
            execution_context=exec_ctx,
            **sanitized_args,
        )

    async def cancel_session(self, session_id: str) -> None:
        ctx = self._sessions.get(session_id)
        if not ctx or ctx.is_cleaned_up:
            return

        ctx.session.status = AgentSessionStatus.CANCELLED
        if ctx.external_session_id:
            await self._send_jsonrpc_notification(ctx, "session/cancel", {"sessionId": ctx.external_session_id})

        for req_id in list(ctx.pending_permissions.keys()):
            try:
                await self.respond_permission(session_id, req_id, approved=False)
            except Exception:
                pass

        await self._emit_event(ctx, "agent.cancelled", {"session_id": session_id})
        await self._cleanup_session(ctx)

    async def inspect_result(self, session_id: str) -> AgentResult:
        ctx = self._sessions.get(session_id)
        if not ctx:
            raise ValueError(f"Session '{session_id}' not found.")

        target_dir = Path(ctx.session.workspace_dir)
        current_snapshot = await asyncio.to_thread(self._snapshot_workspace, target_dir)

        modified_files: List[str] = []
        for path_str, current_mtime in current_snapshot.items():
            if path_str not in ctx.initial_workspace_snapshot:
                modified_files.append(path_str)
            elif current_mtime > ctx.initial_workspace_snapshot[path_str]:
                modified_files.append(path_str)

        ctx.observed_modified_files = modified_files

        is_success = (ctx.session.status == AgentSessionStatus.COMPLETED or ctx.completed_event.is_set())
        err_msg = ctx.error_message

        if ctx.task.execution_mode == AgentExecutionMode.READ_ONLY_PLAN and modified_files:
            is_success = False
            err_msg = (
                f"SECURITY VIOLATION: READ_ONLY_PLAN breached. Modified files detected: {modified_files}"
            )

        return AgentResult(
            session_id=session_id,
            success=is_success,
            summary=ctx.result_summary or ("Task completed" if is_success else "Task failed/cancelled"),
            modified_files=modified_files,
            error=err_msg,
            stop_reason=ctx.stop_reason or ("completed" if is_success else "terminated"),
            untrusted_claims_verified=True,
            metadata={"external_session_id": ctx.external_session_id},
        )

    async def _cleanup_session(self, ctx: _ManagedSessionContext) -> None:
        if ctx.is_cleaned_up:
            return
        ctx.is_cleaned_up = True

        for t in list(ctx.permission_tasks.values()) + [ctx.stdout_task, ctx.stderr_task]:
            if t and not t.done():
                t.cancel()

        proc = ctx.process
        if proc:
            if hasattr(proc, "cleanup"):
                try:
                    await proc.cleanup()
                except Exception as exc:
                    logger.warning(f"Error calling proc.cleanup: {exc}")
            elif hasattr(proc, "terminate") and proc.returncode is None:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=self.shutdown_grace_seconds)
                except (asyncio.TimeoutError, Exception):
                    try:
                        proc.kill()
                        await proc.wait()
                    except Exception:
                        pass

        if proc:
            for stream in (getattr(proc, "stdin", None), getattr(proc, "stdout", None), getattr(proc, "stderr", None)):
                if stream:
                    try:
                        if hasattr(stream, "close"):
                            stream.close()
                    except Exception:
                        pass
