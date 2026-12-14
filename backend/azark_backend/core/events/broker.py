import asyncio
import logging
from typing import Callable, Dict, List, Optional

from redis.asyncio import Redis, from_url
from pydantic import ValidationError

from nexus.domain.events import AzarkEvent, EventPriority
from .exceptions import BrokerConnectionError, EventRoutingError

logger = logging.getLogger(__name__)


class RedisEventBroker:
    """
    Asynchronous Event Broker utilizing Redis Lists and BRPOP for prioritized task execution.
    """

    def __init__(self, redis_url: str = "redis://localhost:6379/0"):
        self.redis_url = redis_url
        self.redis: Optional[Redis] = None
        self._handlers: Dict[str, List[Callable]] = {}
        self._is_consuming: bool = False
        
        # Queues ordered strictly by priority (CRITICAL to LOW)
        # BRPOP will evaluate these keys in the exact order provided.
        self._queues: List[str] = [
            f"azark:queue:{EventPriority.CRITICAL.name}",
            f"azark:queue:{EventPriority.HIGH.name}",
            f"azark:queue:{EventPriority.NORMAL.name}",
            f"azark:queue:{EventPriority.LOW.name}",
        ]

    async def connect(self) -> None:
        """Establishes an asynchronous connection to the Redis instance."""
        try:
            self.redis = from_url(self.redis_url, decode_responses=True)
            await self.ping()
            logger.info("Connected to AZARK Redis Event Broker successfully.")
        except Exception as e:
            logger.critical(f"Redis connection failure: {e}")
            raise BrokerConnectionError(f"Failed to connect to Redis: {str(e)}")

    async def disconnect(self) -> None:
        """Gracefully terminates the consumer loop and closes the Redis connection."""
        self._is_consuming = False
        if self.redis:
            # Replaced the deprecated close() method with aclose() for redis 5.0.1+
            await self.redis.aclose()
            logger.info("Disconnected from AZARK Redis Event Broker.")
    async def ping(self) -> bool:
        """Pings the Redis server to verify connection health."""
        if not self.redis:
            raise BrokerConnectionError("Redis client is not initialized.")
        return await self.redis.ping()

    def subscribe(self, event_type: str, handler: Callable) -> None:
        """
        Registers an asynchronous handler for a specific event type.
        
        Args:
            event_type (str): The type string of the event (e.g., 'azark.auth.login').
            handler (Callable): An async function expecting an AzarkEvent parameter.
        """
        if event_type not in self._handlers:
            self._handlers[event_type] = []
        self._handlers[event_type].append(handler)
        logger.debug(f"Subscribed handler '{handler.__name__}' to event type '{event_type}'.")

    async def publish(self, event: AzarkEvent) -> None:
        """
        Serializes and pushes an event to the corresponding Redis queue based on its priority.
        Uses LPUSH so that BRPOP (which pops from the right) creates a FIFO processing order.
        """
        if not self.redis:
            raise BrokerConnectionError("Cannot publish event; Redis is not connected.")
        
        queue_name = f"azark:queue:{event.priority.name}"
        payload = event.model_dump_json()
        
        await self.redis.lpush(queue_name, payload)
        logger.debug(f"Published event {event.id} ({event.type}) to {queue_name}.")

    async def start_consuming(self) -> None:
        """
        Starts the infinite loop to consume events using BRPOP.
        Blocks for a maximum of 1 second per iteration to allow graceful shutdown checking.
        """
        if not self.redis:
            raise BrokerConnectionError("Redis client is not initialized. Call connect() first.")
        
        self._is_consuming = True
        logger.info("AZARK Event Broker is now consuming events across all priority queues.")

        while self._is_consuming:
            try:
                # BRPOP checks keys in the provided order (CRITICAL -> HIGH -> NORMAL -> LOW)
                result = await self.redis.brpop(self._queues, timeout=1)
                if result:
                    queue_name, payload = result
                    # Spawn a non-blocking background task for processing the event
                    asyncio.create_task(self._process_payload(payload))
            except asyncio.CancelledError:
                logger.info("Event consuming task was cancelled.")
                self._is_consuming = False
                break
            except Exception as e:
                logger.error(f"Unexpected error during event consumption loop: {str(e)}")
                # Brief sleep to prevent a tight crash loop on persistent infrastructure failures
                await asyncio.sleep(1)

    async def _process_payload(self, payload: str) -> None:
        """
        Deserializes the payload, finds corresponding handlers, and executes them concurrently.
        """
        try:
            event = AzarkEvent.model_validate_json(payload)
            handlers = self._handlers.get(event.type, [])
            
            if not handlers:
                logger.warning(f"Dead letter: No handlers registered for event type '{event.type}'.")
                return

            # Execute all matching handlers concurrently
            tasks = [handler(event) for handler in handlers]
            await asyncio.gather(*tasks, return_exceptions=True)

        except ValidationError as e:
            logger.error(f"Malformed event payload dropped. Validation Error: {str(e)}")
        except Exception as e:
            logger.error(f"Execution failure during event processing: {str(e)}")
            raise EventRoutingError(f"Failed to route event: {str(e)}")