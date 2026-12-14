"""
AZARK AIOS — Authenticated Interactive PTY Shell Router (/api/v1/shell/* & /ws/shell/{session_id}).
Spawns isolated AZARK Shell Terminal (azark-shell-tui:v1 via scripts/azark-opencode.sh) inside a
real POSIX PTY, streams terminal I/O over Edge-authenticated WebSockets, and exposes bounded
session inspection & lifecycle controls for App Shell 9 Dashboard.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import errno
import json
import logging
import os
from pathlib import Path
import select
import signal
import struct
import subprocess
from typing import Any, Dict, List, Optional, Tuple

try:
    import fcntl
    import pty
    import termios
except ImportError:  # Windows: POSIX PTY support is unavailable; router still imports.
    fcntl = None  # type: ignore[assignment]
    pty = None  # type: ignore[assignment]
    termios = None  # type: ignore[assignment]
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel, Field

from api.v1.mcp_router import collect_mcp_servers_telemetry
from core.security.api_auth import AuthPrincipal, Role, authenticate_websocket, require_role

logger = logging.getLogger("AZARK.API.Shell")

router = APIRouter(tags=["AZARK AIOS Shell PTY"])

ALLOWED_MODELS = frozenset({"azark-auto", "azark-fast", "azark-deep"})
MAX_CONCURRENT_SESSIONS = 4
SCROLLBACK_CHUNK_LIMIT = 120


def _repo_root() -> Path:
    return Path(os.getenv("AZARK_WORKSPACE_ROOT", str(Path(__file__).resolve().parents[4]))).resolve()


def _validate_project_dir(raw_path: Optional[str]) -> Path:
    """Restricts shell sessions to existing directories under the user's home or AZARK workspace."""
    root = _repo_root()
    if not raw_path or not raw_path.strip():
        return root
    candidate = Path(raw_path.strip()).expanduser().resolve()
    home_root = Path.home().resolve()
    if not (candidate.is_relative_to(root) or candidate.is_relative_to(home_root)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Requested project_dir is outside permitted workspace/home boundary.",
        )
    if not candidate.exists() or not candidate.is_dir():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Directory does not exist: '{candidate}'",
        )
    return candidate


def _check_shell_image_ready() -> Tuple[bool, str]:
    for img in ("azark-shell-tui:v1", "azark-opencode-sandbox:v2.2.6"):
        try:
            res = subprocess.run(
                ["docker", "image", "inspect", img, "--format", "{{.Id}}"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if res.returncode == 0 and res.stdout.strip():
                return True, img
        except Exception:
            pass
    return False, "azark-shell-tui:v1"


async def _record_shell_session_event(
    nexus: Any,
    *,
    event_type: str,
    sess: "ShellPtySession",
    detail: str = "",
    persist_memory: bool = False,
) -> None:
    """Publishes shell.session.* lifecycle events to EventBus and optionally persists a session summary to MemoryService."""
    if nexus is None:
        return

    payload: Dict[str, Any] = {
        "session_id": sess.session_id,
        "project_dir": sess.project_dir,
        "model_id": sess.model_id,
        "created_by": sess.created_by,
        "status": sess.status,
        "exit_code": sess.exit_code,
        "bytes_in": sess.bytes_in,
        "bytes_out": sess.bytes_out,
        "detail": detail[:400],
    }

    bus = getattr(nexus, "event_bus", None)
    if bus is not None and hasattr(bus, "publish"):
        try:
            from nexus.domain.events import AzarkEvent

            ev_kwargs: Dict[str, Any] = {
                "event_type": event_type,
                "source": "azark_shell_pty",
                "payload": payload,
            }
            fields = getattr(AzarkEvent, "model_fields", None) or {}
            if fields:
                filtered = {k: v for k, v in ev_kwargs.items() if k in fields}
                if "type" in fields and "type" not in filtered:
                    filtered["type"] = event_type
                if "data" in fields and "data" not in filtered:
                    filtered["data"] = payload
                ev_kwargs = filtered
            pub = bus.publish(AzarkEvent(**ev_kwargs))
            if asyncio.iscoroutine(pub):
                await pub
        except Exception as exc:
            logger.debug("EventBus publish skipped in shell_router: %s", exc)

    if not persist_memory:
        return

    mem = getattr(nexus, "memory_service", None) or getattr(nexus, "memory_manager", None)
    if mem is None:
        return

    tail_preview = "".join(list(sess.scrollback)[-6:]).strip().replace("\r", "")
    if len(tail_preview) > 400:
        tail_preview = tail_preview[-400:]
    summary = (
        f"AZARK Shell PTY session {sess.session_id} ({sess.status}, exit_code={sess.exit_code}) "
        f"model={sess.model_id} dir={sess.project_dir} in={sess.bytes_in}B out={sess.bytes_out}B"
    )
    if detail:
        summary += f" | {detail[:200]}"
    if tail_preview:
        summary += f" | tail: {tail_preview}"

    try:
        if hasattr(mem, "store"):
            res = mem.store(
                content=summary,
                memory_type="episodic",
                importance=0.7 if sess.exit_code not in (None, 0) else 0.45,
                metadata=payload,
            )
            if asyncio.iscoroutine(res):
                await res
        elif hasattr(mem, "add_memory"):
            res = mem.add_memory(summary, metadata=payload)
            if asyncio.iscoroutine(res):
                await res
    except Exception as exc:
        logger.debug("MemoryService persist skipped in shell_router: %s", exc)


@dataclass
class ShellPtySession:
    session_id: str
    project_dir: str
    model_id: str
    created_by: str
    cols: int
    rows: int
    master_fd: int
    process: subprocess.Popen[bytes]
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    last_activity_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    status: str = "RUNNING"
    exit_code: Optional[int] = None
    bytes_in: int = 0
    bytes_out: int = 0
    scrollback: deque[str] = field(default_factory=lambda: deque(maxlen=SCROLLBACK_CHUNK_LIMIT))
    clients: set[WebSocket] = field(default_factory=set)
    reader_task: Optional[asyncio.Task[None]] = None
    wait_task: Optional[asyncio.Task[None]] = None
    nexus: Optional[Any] = None
    finalized: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "project_dir": self.project_dir,
            "model_id": self.model_id,
            "created_by": self.created_by,
            "cols": self.cols,
            "rows": self.rows,
            "pid": self.process.pid,
            "status": self.status,
            "exit_code": self.exit_code,
            "attached_clients": len(self.clients),
            "bytes_in": self.bytes_in,
            "bytes_out": self.bytes_out,
            "created_at": self.created_at,
            "last_activity_at": self.last_activity_at,
        }


class ShellSessionManager:
    """In-process lifecycle registry for interactive POSIX PTY shell sessions."""

    def __init__(self) -> None:
        self._sessions: Dict[str, ShellPtySession] = {}
        self._lock = asyncio.Lock()

    def _set_winsize(self, fd: int, rows: int, cols: int) -> None:
        if fcntl is None or termios is None:
            return
        clamped_rows = max(10, min(int(rows), 200))
        clamped_cols = max(40, min(int(cols), 400))
        try:
            winsize = struct.pack("HHHH", clamped_rows, clamped_cols, 0, 0)
            fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)
        except OSError:
            pass

    def _build_command(self, project_dir: Path, model_id: str) -> List[str]:
        launcher = _repo_root() / "scripts" / "azark-opencode.sh"
        if launcher.exists() and os.access(launcher, os.X_OK):
            return [str(launcher), str(project_dir), model_id]
        return ["/bin/bash", "-l"]

    async def create_session(
        self,
        *,
        project_dir: Path,
        model_id: str,
        created_by: str,
        cols: int = 120,
        rows: int = 34,
        command_override: Optional[List[str]] = None,
        nexus: Optional[Any] = None,
    ) -> ShellPtySession:
        async with self._lock:
            active = [s for s in self._sessions.values() if s.status == "RUNNING"]
            if len(active) >= MAX_CONCURRENT_SESSIONS:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=f"Maximum concurrent AZARK Shell sessions ({MAX_CONCURRENT_SESSIONS}) reached.",
                )

            if pty is None:
                raise HTTPException(
                    status_code=status.HTTP_501_NOT_IMPLEMENTED,
                    detail="Interactive PTY shell sessions are not supported on this platform.",
                )
            master_fd, slave_fd = pty.openpty()
            self._set_winsize(slave_fd, rows, cols)

            cmd = command_override or self._build_command(project_dir, model_id)
            env = os.environ.copy()
            env.setdefault("TERM", "xterm-256color")
            env.setdefault("COLORTERM", "truecolor")
            env.setdefault("LANG", "C.UTF-8")

            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=slave_fd,
                    stdout=slave_fd,
                    stderr=slave_fd,
                    cwd=str(project_dir),
                    env=env,
                    start_new_session=True,
                    close_fds=True,
                )
            except Exception as exc:
                os.close(master_fd)
                os.close(slave_fd)
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=f"Failed to spawn AZARK Shell PTY: {exc}",
                ) from exc
            finally:
                try:
                    os.close(slave_fd)
                except OSError:
                    pass

            session_id = f"sh-{uuid4().hex[:10]}"
            sess = ShellPtySession(
                session_id=session_id,
                project_dir=str(project_dir),
                model_id=model_id,
                created_by=created_by,
                cols=cols,
                rows=rows,
                master_fd=master_fd,
                process=proc,
                nexus=nexus,
            )
            self._sessions[session_id] = sess
            sess.reader_task = asyncio.create_task(self._read_pty_loop(sess))
            sess.wait_task = asyncio.create_task(self._wait_process(sess))
            logger.info("Spawned AZARK Shell PTY session=%s pid=%s model=%s dir=%s", session_id, proc.pid, model_id, project_dir)
            await _record_shell_session_event(
                nexus,
                event_type="shell.session.started",
                sess=sess,
                detail=f"pid={proc.pid}",
                persist_memory=False,
            )
            return sess

    @staticmethod
    def _read_fd_nonblocking(fd: int) -> Optional[bytes]:
        try:
            ready, _, _ = select.select([fd], [], [], 0.2)
        except (OSError, ValueError):
            return b""
        if not ready:
            return None
        return os.read(fd, 4096)

    async def _read_pty_loop(self, sess: ShellPtySession) -> None:
        loop = asyncio.get_running_loop()
        while True:
            try:
                chunk = await loop.run_in_executor(None, self._read_fd_nonblocking, sess.master_fd)
                if chunk is None:
                    if sess.status != "RUNNING" and sess.process.poll() is not None:
                        break
                    continue
                if not chunk:
                    break
                text = chunk.decode("utf-8", errors="replace")
                sess.bytes_out += len(chunk)
                sess.last_activity_at = datetime.now(timezone.utc).isoformat()
                sess.scrollback.append(text)
                dead: List[WebSocket] = []
                for ws in list(sess.clients):
                    try:
                        await ws.send_json({"type": "output", "data": text})
                    except Exception:
                        dead.append(ws)
                for ws in dead:
                    sess.clients.discard(ws)
            except OSError as exc:
                if exc.errno in (errno.EIO, errno.EBADF):
                    break
                break
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("PTY read ended for %s: %s", sess.session_id, exc)
                break

    async def _wait_process(self, sess: ShellPtySession) -> None:
        try:
            rc = await asyncio.to_thread(sess.process.wait)
            sess.exit_code = rc
            if sess.status == "RUNNING":
                sess.status = "EXITED"
            sess.last_activity_at = datetime.now(timezone.utc).isoformat()
            if not sess.finalized:
                sess.finalized = True
                ev_type = "shell.session.error" if rc not in (None, 0) else "shell.session.exited"
                await _record_shell_session_event(
                    sess.nexus,
                    event_type=ev_type,
                    sess=sess,
                    detail=f"process exited with code {rc}",
                    persist_memory=True,
                )
            for ws in list(sess.clients):
                try:
                    await ws.send_json({"type": "exit", "exit_code": rc, "status": sess.status})
                except Exception:
                    pass
        except asyncio.CancelledError:
            pass
        finally:
            try:
                os.close(sess.master_fd)
            except OSError:
                pass

    def get(self, session_id: str) -> Optional[ShellPtySession]:
        return self._sessions.get(session_id)

    def list_sessions(self) -> List[Dict[str, Any]]:
        items = [s.to_dict() for s in self._sessions.values()]
        items.sort(key=lambda x: x["created_at"], reverse=True)
        return items

    def write_input(self, sess: ShellPtySession, data: str) -> None:
        if sess.status != "RUNNING":
            return
        raw = data.encode("utf-8", errors="ignore")
        if not raw:
            return
        try:
            os.write(sess.master_fd, raw)
            sess.bytes_in += len(raw)
            sess.last_activity_at = datetime.now(timezone.utc).isoformat()
        except OSError as exc:
            logger.debug("PTY write failed for %s: %s", sess.session_id, exc)

    def resize(self, sess: ShellPtySession, cols: int, rows: int) -> None:
        sess.cols = max(40, min(int(cols), 400))
        sess.rows = max(10, min(int(rows), 200))
        self._set_winsize(sess.master_fd, sess.rows, sess.cols)
        if sess.process.poll() is None and sess.process.pid:
            try:
                os.killpg(os.getpgid(sess.process.pid), signal.SIGWINCH)
            except OSError:
                pass

    async def terminate_session(self, session_id: str, *, nexus: Optional[Any] = None) -> Optional[Dict[str, Any]]:
        sess = self._sessions.get(session_id)
        if sess is None:
            return None
        sess.status = "TERMINATED"
        if sess.process.poll() is None and sess.process.pid:
            try:
                os.killpg(os.getpgid(sess.process.pid), signal.SIGTERM)
            except OSError:
                try:
                    sess.process.terminate()
                except ProcessLookupError:
                    pass
            try:
                await asyncio.to_thread(sess.process.wait, 2.0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(sess.process.pid), signal.SIGKILL)
                except OSError:
                    try:
                        sess.process.kill()
                    except ProcessLookupError:
                        pass
        sess.exit_code = sess.process.poll()
        if sess.reader_task and not sess.reader_task.done():
            sess.reader_task.cancel()
        try:
            os.close(sess.master_fd)
        except OSError:
            pass
        for ws in list(sess.clients):
            try:
                await ws.send_json({"type": "exit", "exit_code": sess.exit_code, "status": sess.status})
            except Exception:
                pass
        if not sess.finalized:
            sess.finalized = True
            await _record_shell_session_event(
                nexus or sess.nexus,
                event_type="shell.session.terminated",
                sess=sess,
                detail=f"terminated by operator (exit_code={sess.exit_code})",
                persist_memory=True,
            )
        return sess.to_dict()

    def overview_snapshot(self) -> Dict[str, Any]:
        image_ready, image_name = _check_shell_image_ready()
        all_sessions = list(self._sessions.values())
        active = [s for s in all_sessions if s.status == "RUNNING"]
        return {
            "data_state": "real",
            "image": image_name,
            "image_ready": image_ready,
            "active_sessions": len(active),
            "total_sessions": len(all_sessions),
            "max_sessions": MAX_CONCURRENT_SESSIONS,
            "mcp_bridge_enabled": True,
            "default_model": "azark-auto",
        }


shell_manager = ShellSessionManager()


class CreateShellSessionRequest(BaseModel):
    project_dir: Optional[str] = Field(default=None, max_length=512)
    model_id: str = Field(default="azark-auto", max_length=64)
    cols: int = Field(default=120, ge=40, le=400)
    rows: int = Field(default=34, ge=10, le=200)


@router.get("/api/v1/shell/status")
async def get_shell_status(
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Returns truthful readiness, active session metrics, and safe MCP connector status."""
    nexus = getattr(request.app.state, "nexus", None)
    return {
        "status": "ok",
        "shell": shell_manager.overview_snapshot(),
        "mcp_servers": collect_mcp_servers_telemetry(nexus),
        "default_workspace": str(_repo_root()),
        "models": sorted(ALLOWED_MODELS),
    }


@router.get("/api/v1/shell/sessions")
async def list_shell_sessions(
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    sessions = shell_manager.list_sessions()
    return {
        "status": "ok",
        "count": len(sessions),
        "sessions": sessions,
    }


@router.post("/api/v1/shell/sessions")
async def create_shell_session(
    payload: CreateShellSessionRequest,
    request: Request,
    principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    model_id = payload.model_id.strip()
    if model_id not in ALLOWED_MODELS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported model '{model_id}'. Allowed: {sorted(ALLOWED_MODELS)}",
        )
    project_dir = _validate_project_dir(payload.project_dir)
    sess = await shell_manager.create_session(
        project_dir=project_dir,
        model_id=model_id,
        created_by=principal.actor,
        cols=payload.cols,
        rows=payload.rows,
        nexus=getattr(request.app.state, "nexus", None),
    )
    return {
        "status": "ok",
        "session": sess.to_dict(),
    }


@router.delete("/api/v1/shell/sessions/{session_id}")
async def delete_shell_session(
    session_id: str,
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    terminated = await shell_manager.terminate_session(
        session_id,
        nexus=getattr(request.app.state, "nexus", None),
    )
    if terminated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Shell session '{session_id}' not found.",
        )
    return {
        "status": "ok",
        "session": terminated,
    }


@router.websocket("/ws/shell/{session_id}")
async def websocket_shell_pty(websocket: WebSocket, session_id: str):
    """
    Authenticated bidirectional PTY WebSocket stream (requires EDGE_AUTH_TOKEN & allowed Origin).
    Accepts JSON frames: {"type": "input", "data": "..."} or {"type": "resize", "cols": 120, "rows": 34}.
    """
    try:
        await authenticate_websocket(websocket, trace_id=f"shell:{session_id}")
    except WebSocketDisconnect:
        return

    sess = shell_manager.get(session_id)
    if sess is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await websocket.accept()
    sess.clients.add(websocket)
    try:
        await websocket.send_json({"type": "session_ack", "session": sess.to_dict()})
        # Replay bounded scrollback so tab switches preserve terminal output
        if sess.scrollback:
            await websocket.send_json({"type": "output", "data": "".join(sess.scrollback)})
        if sess.status != "RUNNING":
            await websocket.send_json({"type": "exit", "exit_code": sess.exit_code, "status": sess.status})

        while True:
            raw_msg = await websocket.receive_text()
            try:
                frame = json.loads(raw_msg)
            except json.JSONDecodeError:
                shell_manager.write_input(sess, raw_msg)
                continue

            if not isinstance(frame, dict):
                continue
            msg_type = frame.get("type")
            if msg_type == "input" and isinstance(frame.get("data"), str):
                shell_manager.write_input(sess, frame["data"])
            elif msg_type == "resize":
                cols = frame.get("cols")
                rows = frame.get("rows")
                if isinstance(cols, int) and isinstance(rows, int):
                    shell_manager.resize(sess, cols, rows)
            elif msg_type == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.debug("Shell WebSocket closed for %s: %s", session_id, exc)
    finally:
        sess.clients.discard(websocket)
