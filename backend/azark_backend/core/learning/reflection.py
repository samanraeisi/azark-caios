import logging
import json
from typing import Any, Dict, List

from nexus.domain.events import AzarkEvent
from core.learning.schemas import StructuredReflection
from core.learning.interfaces import ReflectionEngineProtocol

# Assuming BaseLLMProvider is the abstract class for your LLM Gateway
# Adjust the import path based on your actual LLM module structure
from core.llm.base import BaseLLMProvider 

class ReflectionEngine(ReflectionEngineProtocol):
    """
    The Concrete Implementation of the Reflection Engine.
    Leverages the LLM Gateway to objectively analyze execution outcomes 
    and produce a StructuredReflection artifact.
    """

    def __init__(self, llm_provider: BaseLLMProvider):
        """
        Initializes the Reflection Engine.
        
        Args:
            llm_provider: The AI gateway used to perform the cognitive reflection.
        """
        self.llm_provider = llm_provider
        self.logger = logging.getLogger("ReflectionEngine")

    async def reflect(
        self, 
        execution_event: AzarkEvent, 
        task_goal: str, 
        tool_results: List[Dict[str, Any]]
    ) -> StructuredReflection:
        """
        Executes the reflection cognitive phase.
        Translates raw execution logs and tool results into structured analytical insights.
        """
        self.logger.info(f"Initiating Reflection Phase for Task Goal: '{task_goal}'")
        
        # 1. Construct the analytical prompt for the LLM
        reflection_prompt = self._build_reflection_prompt(execution_event, task_goal, tool_results)
        
        try:
            # 2. Request structured JSON output from the LLM Gateway
            # Note: The underlying LLM provider must be configured to enforce JSON schema output
            raw_response = await self.llm_provider.generate_response(
                system_prompt=(
                    "You are the Reflection Engine of an autonomous OS. Your sole purpose is to "
                    "analyze execution results objectively, identify differences between intended "
                    "goals and actual outcomes, and extract structured, actionable insights. "
                    "You MUST output valid JSON strictly matching the requested schema."
                ),
                context=reflection_prompt
            )
            
            # 3. Parse and validate the response into our Pydantic model
            # Depending on your LLM provider's return type, you might need to parse a JSON string
            if isinstance(raw_response, str):
                parsed_data = json.loads(raw_response)
            else:
                parsed_data = raw_response
                
            reflection = StructuredReflection(**parsed_data)
            self.logger.debug("Structured Reflection generated successfully.")
            
            return reflection
            
        except Exception as e:
            self.logger.error(f"Reflection Phase failed: {str(e)}")
            # Fallback to a basic reflection to ensure the loop doesn't crash completely
            return StructuredReflection(
                what_happened=f"Execution completed but reflection failed: {str(e)}",
                what_was_expected=task_goal,
                the_difference="Unknown due to reflection error.",
                why_it_happened="Reflection Engine crash.",
                what_worked=[],
                what_failed=["Reflection Phase"],
                recommended_change="Investigate ReflectionEngine logic and LLM provider stability."
            )

    def _build_reflection_prompt(
        self, 
        event: AzarkEvent, 
        goal: str, 
        tool_results: List[Dict[str, Any]]
    ) -> str:
        """
        Constructs the strict contextual payload for the LLM to analyze.
        """
        prompt = "--- REFLECTION TARGET ---\n"
        prompt += f"Intended Goal: {goal}\n"
        prompt += f"Final Event Status: {event.type}\n\n"
        
        prompt += "--- EXECUTION EVIDENCE (TOOL RESULTS) ---\n"
        if not tool_results:
            prompt += "No tools were executed.\n"
        else:
            for idx, result in enumerate(tool_results):
                prompt += f"Tool {idx + 1}:\n"
                prompt += f"{json.dumps(result, indent=2)}\n"
                
        prompt += "\n--- REQUIRED OUTPUT FORMAT ---\n"
        prompt += "Provide a JSON object with the following keys:\n"
        prompt += "- what_happened (string)\n"
        prompt += "- what_was_expected (string)\n"
        prompt += "- the_difference (string)\n"
        prompt += "- why_it_happened (string)\n"
        prompt += "- what_worked (list of strings)\n"
        prompt += "- what_failed (list of strings)\n"
        prompt += "- recommended_change (string or null)\n"
        
        return prompt