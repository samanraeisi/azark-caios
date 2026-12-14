import asyncio
import logging
from typing import Optional

from .events.broker import RedisEventBroker
from nexus.domain.events import AzarkEvent, EventPriority

logger = logging.getLogger(__name__)


class AzarkKernel:
    """
    Core OS lifecycle manager for AZARK Backend.
    Orchestrates subsystem initialization and grace shutdowns.
    """

    def __init__(self, redis_url: str = "redis://localhost:6379/0"):
        self.event_broker = RedisEventBroker(redis_url=redis_url)
        self._consumer_task: Optional[asyncio.Task] = None

    async def startup(self) -> None:
        """
        Boot sequence for the kernel. 
        Initializes the event broker, starts the consumer, and emits the boot event.
        """
        logger.info("Initiating AZARK OS Kernel boot sequence...")
        
        # 1. Connect the event broker to Redis
        await self.event_broker.connect()
        
        # 2. Launch the event consumer task in the background
        self._consumer_task = asyncio.create_task(self.event_broker.start_consuming())

        # 3. Formulate and publish the system boot event
        boot_event = AzarkEvent(
            type="azark.system.booted",
            source="kernel:startup",
            priority=EventPriority.CRITICAL,
            data={
                "status": "running",
                "version": "v3.0.0",
                "environment": "production"
            }
        )
        await self.event_broker.publish(boot_event)
        
        logger.info("AZARK OS Kernel booted successfully and is fully operational.")

    async def shutdown(self) -> None:
        """
        Graceful shutdown sequence.
        Cancels the background tasks and cleanly disconnects the broker.
        """
        logger.info("Initiating AZARK OS Kernel shutdown sequence...")
        
        if self._consumer_task:
            self._consumer_task.cancel()
            try:
                await self._consumer_task
            except asyncio.CancelledError:
                logger.debug("Consumer task cleanly cancelled.")
                
        await self.event_broker.disconnect()
        logger.info("AZARK OS Kernel shutdown sequence completed.")
