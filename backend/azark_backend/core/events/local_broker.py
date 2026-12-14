import asyncio
import logging
from typing import Callable, Dict, List
from nexus.domain.events import AzarkEvent, EventBus

logger = logging.getLogger(__name__)

class LocalEventBroker(EventBus):
    def __init__(self):
        self._handlers: Dict[str, List[Callable]] = {}

    async def publish(self, event: AzarkEvent) -> None:
        handlers = self._handlers.get(str(event.type), [])
        handlers_all = self._handlers.get("*", [])
        for handler in handlers + handlers_all:
            if asyncio.iscoroutinefunction(handler):
                await handler(event)
            else:
                handler(event)

    def subscribe(self, event_type: str, handler: Callable) -> None:
        if event_type not in self._handlers:
            self._handlers[event_type] = []
        self._handlers[event_type].append(handler)
