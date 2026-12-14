"""
AZARK OS — Canonical Control-Plane WebSocket Stream (/ws/stream/{trace_id}).
Provides authenticated handshake, protocol heartbeat (ping/pong), and real-time EventBus fan-out.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from core.communication.ws_manager import ws_manager
from core.communication.telemetry_pulse import ensure_telemetry_pulse_started
from core.security.api_auth import authenticate_websocket

logger = logging.getLogger("AZARK.API.WebSocket")
router = APIRouter()


async def _send_json_if_connected(websocket: WebSocket, payload: Dict[str, Any]) -> bool:
    if (
        websocket.application_state is not WebSocketState.CONNECTED
        or websocket.client_state is not WebSocketState.CONNECTED
    ):
        return False
    try:
        await websocket.send_json(payload)
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


@router.websocket("/ws/stream/{trace_id}")
async def websocket_stream(websocket: WebSocket, trace_id: str):
    """Authenticates and serves a full-duplex EventBus telemetry socket with heartbeat support."""
    client_ip = websocket.client.host if websocket.client else "unknown"
    try:
        await authenticate_websocket(websocket, trace_id=trace_id)
    except WebSocketDisconnect:
        return

    await ws_manager.connect(websocket, trace_id)
    ensure_telemetry_pulse_started()
    logger.info("WS handshake accepted from %s on trace=%s", client_ip, trace_id)
    try:
        sent = await _send_json_if_connected(
            websocket,
            {
                "type": "connection_ack",
                "protocol": "azark-ws-v1",
                "status": "authenticated",
                "trace_id": trace_id,
                "heartbeat_interval_ms": 15000,
                "active_clients": len(ws_manager.active_connections),
                "ts": datetime.now(timezone.utc).isoformat(),
            },
        )
        if not sent:
            return

        while True:
            raw_data = await websocket.receive_text()
            try:
                payload = json.loads(raw_data)
            except json.JSONDecodeError:
                continue

            msg_type = str(payload.get("type") or "").strip().lower()
            if msg_type == "ping":
                sent = await _send_json_if_connected(
                    websocket,
                    {
                        "type": "pong",
                        "trace_id": trace_id,
                        "client_ts": payload.get("ts"),
                        "server_ts": datetime.now(timezone.utc).isoformat(),
                        "active_clients": len(ws_manager.active_connections),
                    },
                )
                if not sent:
                    return
            else:
                logger.debug("WS frame received on trace=%s type=%s", trace_id, msg_type)
    except WebSocketDisconnect:
        logger.info("WS client disconnected cleanly from trace=%s", trace_id)
    except RuntimeError as exc:
        logger.debug("WS stream closed during send/receive on trace=%s: %s", trace_id, exc)
    except Exception as exc:
        logger.error("WS stream fault on trace=%s: %s", trace_id, exc)
    finally:
        ws_manager.disconnect(websocket, trace_id)
