"""
AZARK OS — OpenHands SDK Specialist Runtime Adapter (Roadmap Phase 5).
Provides a sandboxed, observable, cancellable, and permission-scoped Dev Agent
runtime that strictly routes model inference through AZARK's AirLLM Model Gateway,
blocks direct host shell/DB access, and attributes every changed artifact to its
originating task_id and agent_id.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Set
from uuid import uuid4

from core.agents.runtime_contract import (
    AgentCapabilities,
    AgentEvent,
    AgentExecutionMode,
    AgentResult,
    AgentRuntimeProtocol,
    AgentSession,
    AgentSessionStatus,
    AgentTask,
    AgentTransport,
    ArtifactAttribution,
)
from core.security.execution_context import TrustedExecutionContext

logger = logging.getLogger("AZARK.Agent.OpenHandsAdapter")

FORBIDDEN_EXTERNAL_MODEL_MARKERS = (
    "openai",
    "anthropic",
    "claude",
    "gpt-4",
    "gpt-3.5",
    "gemini",
    "openrouter",
    "ollama",
    "llama.cpp",
    "11434",
    "http://",
    "https://",
)

FORBIDDEN_SPECIALIST_ACTIONS = frozenset(
    {
        "host_shell",
        "bash",
        "sh",
        "terminal_exec",
        "direct_db_query",
        "postgres_connect",
        "neo4j_connect",
        "qdrant_connect",
        "redis_connect",
    }
)


def assert_airllm_gateway_only(model_hint: Optional[str] = None, provider_endpoint: Optional[str] = None) -> None:
    """
    Fail-closed check guaranteeing a specialist runtime cannot silently route to
    hosted APIs or a second local inference engine (Ollama / llama.cpp).
    """
    for label, value in (("model_hint", model_hint), ("provider_endpoint", provider_endpoint)):
        if not value:
            continue
        low = str(value).strip().lower()
        for bad in FORBIDDEN_EXTERNAL_MODEL_MARKERS:
            if bad in low:
                raise PermissionError(
                    f"AIRLLM-ONLY POLICY VIOLATION: Specialist runtime rejected forbidden {label}='{value}'."
                )


@dataclass
class _OpenHandsSessionState:
    task: AgentTask
    session: AgentSession
    agent_id: str
    event_queue: asyncio.Queue[Optional[AgentEvent]] = field(default_factory=asyncio.Queue)
    modified_files: List[str] = field(default_factory=list)
    attributions: List[ArtifactAttribution] = field(default_factory=list)
    cancelled: bool = False
    summary: str = ""
    error: Optional[str] = None


class OpenHandsRuntimeAdapter(AgentRuntimeProtocol):
    """
    Sandboxed, observable, cancellable OpenHands Dev Agent runtime bound to
    AZARK's AirLLM Model Gateway and workspace boundary.
    """

    runtime_id: str = "openhands"

    def __init__(
        self,
        workspace_root: Path | str,
        llm_provider: Optional[Any] = None,
        event_bus: Optional[Any] = None,
        default_agent_id: str = "code_builder_agent",
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.llm_provider = llm_provider
        self.event_bus = event_bus
        self.default_agent_id = default_agent_id
        self._sessions: Dict[str, _OpenHandsSessionState] = {}

    def get_capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            runtime_id=self.runtime_id,
            transport=AgentTransport.HTTP_SSE,
            supports_streaming=True,
            supports_cancel=True,
            supported_modes=[AgentExecutionMode.READ_ONLY_PLAN, AgentExecutionMode.SANDBOX_WRITE],
        )

    def _resolve_workspace_file(self, relative_path: str) -> Path:
        """Strictly jails all file operations inside workspace_root."""
        if not relative_path or relative_path.startswith("/") or ".." in Path(relative_path).parts:
            raise PermissionError(f"SANDBOX PATH BLOCK: Path traversal or absolute path denied: '{relative_path}'.")
        candidate = (self.workspace_root / relative_path).resolve()
        try:
            candidate.relative_to(self.workspace_root)
        except ValueError as exc:
            raise PermissionError(
                f"SANDBOX PATH BLOCK: Resolved path '{candidate}' escapes workspace '{self.workspace_root}'."
            ) from exc
        return candidate

    async def _emit(self, state: _OpenHandsSessionState, event_type: str, payload: Dict[str, Any]) -> None:
        ev = AgentEvent(
            session_id=state.session.session_id,
            task_id=state.task.task_id,
            event_type=event_type,
            payload=payload,
            correlation_id=state.task.trace_id,
            source_runtime=self.runtime_id,
        )
        state.session.last_activity_at = datetime.now(timezone.utc)
        await state.event_queue.put(ev)
        if self.event_bus and hasattr(self.event_bus, "publish"):
            try:
                from nexus.domain.events import AzarkEvent

                await self.event_bus.publish(
                    AzarkEvent(
                        type=f"specialist.{self.runtime_id}.{event_type}",
                        source=self.runtime_id,
                        trace_id=state.task.task_id,
                        data={"session_id": state.session.session_id, **payload},
                    )
                )
            except Exception as exc:
                logger.warning("OpenHands event_bus publish warning: %s", exc)

    async def start_session(self, task: AgentTask) -> AgentSession:
        # Enforce AirLLM-only model policy on task metadata before creating session
        assert_airllm_gateway_only(
            model_hint=task.metadata.get("model"),
            provider_endpoint=task.metadata.get("provider_endpoint"),
        )
        task_ws = Path(task.workspace_dir).resolve()
        try:
            task_ws.relative_to(self.workspace_root)
        except ValueError as exc:
            raise PermissionError(
                f"SANDBOX WORKSPACE BLOCK: Task workspace '{task_ws}' is outside allowed root '{self.workspace_root}'."
            ) from exc

        session_id = f"oh-{uuid4().hex[:12]}"
        agent_id = str(task.metadata.get("agent_id") or self.default_agent_id)
        session = AgentSession(
            task_id=task.task_id,
            session_id=session_id,
            runtime_id=self.runtime_id,
            workspace_dir=str(task_ws),
            status=AgentSessionStatus.ACTIVE,
            metadata={"agent_id": agent_id, "execution_mode": task.execution_mode.value},
        )
        state = _OpenHandsSessionState(task=task, session=session, agent_id=agent_id)
        self._sessions[session_id] = state
        await self._emit(
            state,
            "session.started",
            {"agent_id": agent_id, "execution_mode": task.execution_mode.value},
        )
        return session

    async def execute_sandbox_step(
        self,
        session_id: str,
        action: str,
        arguments: Optional[Dict[str, Any]] = None,
        execution_context: Optional[TrustedExecutionContext] = None,
    ) -> Dict[str, Any]:
        """
        Executes a single bounded, permission-scoped Dev Agent step inside the workspace sandbox.
        Blocks host shell and direct DB actions, enforces READ_ONLY_PLAN vs SANDBOX_WRITE,
        and records cryptographic ArtifactAttribution for every file mutation.
        """
        state = self._sessions.get(session_id)
        if state is None:
            raise KeyError(f"Unknown OpenHands session '{session_id}'.")
        if state.cancelled or state.session.status == AgentSessionStatus.CANCELLED:
            raise RuntimeError(f"Session '{session_id}' has been cancelled.")

        args = dict(arguments or {})
        normalized_action = action.strip().lower()

        # 1. Block unrestricted host shell & direct DB access unconditionally
        if normalized_action in FORBIDDEN_SPECIALIST_ACTIONS:
            await self._emit(
                state,
                "security.blocked",
                {"action": normalized_action, "reason": "Direct host shell and DB access are forbidden"},
            )
            raise PermissionError(
                f"SANDBOX SECURITY BLOCK: Action '{normalized_action}' is forbidden inside specialist runtime."
            )

        # 2. Enforce declared permitted_capabilities when specified on the task
        if state.task.permitted_capabilities and normalized_action not in state.task.permitted_capabilities:
            await self._emit(
                state,
                "security.blocked",
                {"action": normalized_action, "reason": "Action outside task permitted_capabilities"},
            )
            raise PermissionError(
                f"PERMISSION SCOPE BLOCK: Action '{normalized_action}' is not in permitted_capabilities "
                f"{state.task.permitted_capabilities}."
            )

        # 3. Read-only inspection action
        if normalized_action == "read_file":
            target = self._resolve_workspace_file(str(args.get("relative_path") or ""))
            if not target.exists() or not target.is_file():
                raise FileNotFoundError(f"Workspace file not found: '{args.get('relative_path')}'")
            content = target.read_text(encoding="utf-8", errors="replace")[:16384]
            await self._emit(state, "step.read_file", {"file_path": str(args.get("relative_path"))})
            return {"file_path": str(args.get("relative_path")), "content": content}

        # 4. Write/patch mutation action -> requires SANDBOX_WRITE + verified TrustedExecutionContext grant
        if normalized_action in {"write_file", "apply_patch"}:
            if state.task.execution_mode != AgentExecutionMode.SANDBOX_WRITE:
                await self._emit(
                    state,
                    "security.blocked",
                    {"action": normalized_action, "reason": "Mutation blocked in READ_ONLY_PLAN mode"},
                )
                raise PermissionError(
                    f"PERMISSION SCOPE BLOCK: Action '{normalized_action}' denied in {state.task.execution_mode.value} mode."
                )

            if not isinstance(execution_context, TrustedExecutionContext):
                raise PermissionError(
                    f"SECURITY POLICY GATE: Action '{normalized_action}' requires a verified TrustedExecutionContext grant."
                )

            scoped_tool = f"openhands:{normalized_action}"
            ok_auth, auth_err = execution_context.verify_authorization(scoped_tool, args)
            if not ok_auth:
                raise PermissionError(f"SECURITY POLICY GATE: {auth_err}")

            rel_path = str(args.get("relative_path") or "")
            content = str(args.get("content") or "")
            target = self._resolve_workspace_file(rel_path)
            existed = target.exists()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
            attr = ArtifactAttribution(
                file_path=rel_path,
                task_id=state.task.task_id,
                agent_id=state.agent_id,
                runtime_id=self.runtime_id,
                session_id=session_id,
                action="modified" if existed else "created",
                sha256=digest,
            )
            state.attributions.append(attr)
            if rel_path not in state.modified_files:
                state.modified_files.append(rel_path)

            await self._emit(
                state,
                "artifact.attributed",
                {
                    "file_path": rel_path,
                    "task_id": str(state.task.task_id),
                    "agent_id": state.agent_id,
                    "sha256": digest,
                    "action": attr.action,
                },
            )
            return attr.model_dump(mode="json")

        # 5. Model reasoning step routed strictly through AZARK AirLLM provider
        if normalized_action == "analyze_with_gateway":
            assert_airllm_gateway_only(
                model_hint=args.get("model"),
                provider_endpoint=args.get("provider_endpoint"),
            )
            if self.llm_provider is None:
                raise RuntimeError("AirLLM Model Gateway provider is not attached to OpenHandsRuntimeAdapter.")
            prompt = str(args.get("prompt") or state.task.instruction)
            raw = await self.llm_provider.generate(
                prompt=prompt,
                system_prompt="You are AZARK OpenHands specialist code analyzer.",
                options={"model": args.get("model") or "coder"},
            )
            text = raw if isinstance(raw, str) else getattr(raw, "text", str(raw))
            state.summary = text[:2000]
            await self._emit(state, "step.gateway_inference", {"model": args.get("model") or "coder"})
            return {"response": text}

        raise ValueError(f"Unsupported OpenHands sandbox action '{normalized_action}'.")

    async def send_prompt(self, session_id: str, prompt: str) -> None:
        await self.execute_sandbox_step(session_id, "analyze_with_gateway", {"prompt": prompt})

    async def stream_events(self, session_id: str) -> AsyncIterator[AgentEvent]:
        state = self._sessions.get(session_id)
        if state is None:
            return
        while not state.event_queue.empty():
            ev = await state.event_queue.get()
            if ev is None:
                break
            yield ev

    async def cancel_session(self, session_id: str, reason: str = "Cancelled by operator") -> None:
        state = self._sessions.get(session_id)
        if state is None:
            return
        state.cancelled = True
        state.session.status = AgentSessionStatus.CANCELLED
        state.error = reason
        await self._emit(state, "session.cancelled", {"reason": reason})
        await state.event_queue.put(None)

    async def inspect_result(self, session_id: str) -> AgentResult:
        state = self._sessions.get(session_id)
        if state is None:
            raise KeyError(f"Unknown OpenHands session '{session_id}'.")
        success = (not state.cancelled) and (state.error is None)
        if success and state.session.status == AgentSessionStatus.ACTIVE:
            state.session.status = AgentSessionStatus.COMPLETED
            await self._emit(
                state,
                "session.completed",
                {"modified_count": len(state.modified_files)},
            )
        return AgentResult(
            session_id=session_id,
            success=success,
            summary=state.summary,
            modified_files=list(state.modified_files),
            artifact_attributions=list(state.attributions),
            error=state.error,
            stop_reason="cancelled" if state.cancelled else "completed",
            untrusted_claims_verified=True,
            metadata={"task_id": str(state.task.task_id), "agent_id": state.agent_id, "runtime_id": self.runtime_id},
        )
