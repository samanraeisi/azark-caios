import json
import logging
from channels.generic.websocket import AsyncWebsocketConsumer

logger = logging.getLogger(__name__)


class NexusCycleConsumer(AsyncWebsocketConsumer):
    """
    WebSocket consumer for real-time updates on a specific Cognitive Cycle.
    Clients connect to /ws/nexus/cycles/{cycle_id}/ to receive event streams.
    """

    async def connect(self):
        """Handles incoming WebSocket connection requests with strict token verification (SEC-04)."""
        import os
        from urllib.parse import parse_qs

        # 1. Token Verification
        expected_token = os.getenv("AZARK_WS_TOKEN", os.getenv("EDGE_AUTH_TOKEN", "dev_secret_edge_token_2026"))
        query_string = self.scope.get("query_string", b"").decode("utf-8")
        query_params = parse_qs(query_string)
        token = query_params.get("token", [None])[0]

        # Check headers if token wasn't in query
        if not token:
            headers = dict(self.scope.get("headers", []))
            token = headers.get(b"x-azark-token", b"").decode("utf-8") or None

        if not token or token != expected_token:
            client_ip = self.scope.get("client", ["unknown"])[0]
            logger.warning(f"Unauthorized WebSocket attempt rejected from {client_ip} on NexusCycleConsumer.")
            # 4003 / 1008: Policy Violation
            await self.close(code=4003)
            return

        # 2. Extract cycle_id from URL route
        self.cycle_id = self.scope['url_route']['kwargs']['cycle_id']
        self.group_name = f"nexus_cycle_{self.cycle_id}"

        # Join the cycle-specific channel layer group
        await self.channel_layer.group_add(
            self.group_name,
            self.channel_name
        )

        await self.accept()
        logger.info(f"Authorized WebSocket connected: Client joined group {self.group_name}")

    async def disconnect(self, close_code):
        """Handles WebSocket disconnection and group cleanup."""
        await self.channel_layer.group_discard(
            self.group_name,
            self.channel_name
        )
        logger.info(f"WebSocket disconnected from group {self.group_name}")

    async def nexus_event(self, event):
        """
        Event handler for messages dispatched to this group by the Nexus EventBus.
        Translates internal domain events into JSON for the frontend UI.
        """
        payload = event.get('payload', {})
        event_type = event.get('event_type', 'unknown')
        
        # Dispatch the message payload down to the connected WebSocket client
        await self.send(text_data=json.dumps({
            'type': event_type,
            'cycle_id': str(self.cycle_id),
            'payload': payload
        }))