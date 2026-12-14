import logging 
from typing import Optional, Dict , AsyncGenerator
from core.llm.base import LLMProvider

logger = logging.getLogger("AZARK.LLM.Gateway")

class LLMManager:
    """
    The central AI Gateway. Responsible for routing agent requests to the active LLM Provider.
    Implements the Strategy Pattern to swap AI engines seamlessly.
    """
    
    def __init__(self) -> None:
        """Initializes the manager with no active provider."""
        self._active_provider: Optional[LLMProvider] = None
        self.event_bus = None
        
    def set_provider(self, provider: LLMProvider) -> None:
        """
        Injects a specific LLM execution engine into the OS Gateway.
        
        Args:
            provider (LLMProvider): An instantiated class inheriting from LLMProvider.
        """
        self._active_provider = provider
        logger.info(f"AI Gateway provider set to: {provider.__class__.__name__}")

    # --- Kernel Lifecycle Contracts (متدهای جدید) ---
    def initialize(self, event_bus) -> None:
        """Kernel lifecycle hook: binds the event bus to the manager."""
        self.event_bus = event_bus
        logger.info("LLMManager successfully initialized and bound to Event Bus.")

    def shutdown(self) -> None:
        """Kernel lifecycle hook: performs cleanup during OS shutdown."""
        logger.info("LLMManager is shutting down.")
    # ------------------------------------------------
        
    async def ask(
        self, 
        prompt: str, 
        system_prompt: Optional[str] = None, 
        temperature: float = 0.7,
        json_mode: bool = False
    ) -> str:
        """
        Routes the prompt to the active AI engine.
        
        Raises:
            RuntimeError: If no provider is configured.
        """
        if not self._active_provider:
            logger.critical("Agents attempted to think, but no LLM provider is configured.")
            raise RuntimeError("AI Gateway has no active LLM Provider configured.")
            
        return await self._active_provider.generate(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            json_mode=json_mode
        )
    async def stream(
        self, 
        prompt: str, 
        system_prompt: Optional[str] = None, 
        temperature: float = 0.7
    ) -> AsyncGenerator[str, None]:
        """
        Routes the streaming request to the active AI engine.
        """
        if not self._active_provider:
            raise RuntimeError("AI Gateway has no active LLM Provider configured.")
            
        async for token in self._active_provider.stream(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=temperature
        ):
            yield token