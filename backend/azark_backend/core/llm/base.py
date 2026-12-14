from abc import ABC, abstractmethod
from typing import Optional , AsyncGenerator

class LLMProvider(ABC):
    """
    Abstract Base Class defining the strict contract for all AI language models in AZARK OS.
    Ensures the OS remains vendor-agnostic and fully functional in offline environments.
    """
    
    @abstractmethod
    async def generate(
        self, 
        prompt: str, 
        system_prompt: Optional[str] = None, 
        temperature: float = 0.7,
        json_mode: bool = False
    ) -> AsyncGenerator[str, None]:
        """
        Executes a generation request against the underlying LLM.
        
        Args:
            prompt (str): The main user instruction or task context.
            system_prompt (Optional[str]): The system-level instructions dictating agent behavior.
            temperature (float): The creativity/randomness of the response (0.0 to 1.0).
            json_mode (bool): If True, forces the LLM to return a parseable JSON object string.
            
        Returns:
            str: The raw generated text or JSON string from the model.
        """
        pass
# Backward compatibility alias
BaseLLMProvider = LLMProvider
