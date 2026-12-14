"""
AZARK OS — Canonical WebSocket Connection Manager.
Handles global broadcasts, trace-scoped streams, cross-thread dispatch, and leak-free disconnect cleanup.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

from fastapi import WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from core.security.redaction import redact_sensitive_data

logger = logging.getLogger("AZARK.Communication.WSManager")


class WebSocketManager:
    """Manages active WebSocket connections with leak-free trace cleanup."""

    def __init__(self) -> None:
        self.active_connections: List[WebSocket] = []
        self.trace_connections: Dict[str, List[WebSocket]] = {}
        self.loop: Optional[asyncio.AbstractEventLoop] = None

    async def connect(self, websocket: WebSocket, trace_id: Optional[str] = None) -> None:
        await websocket.accept()
        if websocket not in self.active_connections:
            self.active_connections.append(websocket)
        try:
            self.loop = asyncio.get_running_loop()
        except RuntimeError:
            pass

        if trace_id:
            bucket = self.trace_connections.setdefault(trace_id, [])
            if websocket not in bucket:
                bucket.append(websocket)

        logger.info("WS connected: trace=%s active=%d", trace_id, len(self.active_connections))

    def disconnect(self, websocket: WebSocket, trace_id: Optional[str] = None) -> None:
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

        if trace_id and trace_id in self.trace_connections:
            bucket = self.trace_connections[trace_id]
            if websocket in bucket:
                bucket.remove(websocket)
            if not bucket:
                del self.trace_connections[trace_id]
        else:
            # Sweep all trace buckets when disconnecting dead sockets discovered during broadcast
            for tid in list(self.trace_connections.keys()):
                bucket = self.trace_connections[tid]
                if websocket in bucket:
                    bucket.remove(websocket)
                if not bucket:
                    del self.trace_connections[tid]

        logger.info("WS disconnected: trace=%s active=%d", trace_id, len(self.active_connections))

    async def broadcast(self, message: Dict[str, Any]) -> None:
        dead_connections: List[WebSocket] = []
        safe_message = redact_sensitive_data(message)
        for connection in list(self.active_connections):
            if (
                connection.application_state is not WebSocketState.CONNECTED
                or connection.client_state is not WebSocketState.CONNECTED
            ):
                dead_connections.append(connection)
                continue
            try:
                await connection.send_json(safe_message)
            except (RuntimeError, WebSocketDisconnect):
                logger.debug("WS broadcast skipped a closed connection.")
                dead_connections.append(connection)
            except Exception as exc:
                logger.warning("WS broadcast drop: %s", exc)
                dead_connections.append(connection)

        for dead_conn in dead_connections:
            self.disconnect(dead_conn)

    def broadcast_sync(self, message: Dict[str, Any]) -> None:
        """Thread-safe and event-loop-safe broadcast dispatcher."""
        try:
            loop = asyncio.get_running_loop()
            if loop.is_running():
                loop.create_task(self.broadcast(message))
                return
        except RuntimeError:
            pass

        if self.loop and self.loop.is_running():
            future = asyncio.run_coroutine_threadsafe(self.broadcast(message), self.loop)
            try:
                future.result(timeout=2.0)
            except Exception as exc:
                logger.warning("WS cross-thread broadcast timeout: %s", exc)


ws_manager = WebSocketManager()
