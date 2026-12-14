import logging
from typing import List

from core.learning.repositories import LearningRepositoryProtocol
from core.learning.schemas import LearningType, LearningArtifact

class CompoundEngine:
    """
    The Compound Engineering Layer.
    Responsible for fetching ACTIVE, VALIDATED knowledge from the repository
    and dynamically injecting it into the Agent's context or Planner's rules.
    This is where 'Memory' physically transforms into 'Behavioral Change'.
    """
    
    def __init__(self, repository: LearningRepositoryProtocol):
        self.repository = repository
        self.logger = logging.getLogger("CompoundEngine")

    async def generate_dynamic_guidelines(self) -> str:
        """
        Retrieves all active rules, heuristics, and constraints.
        Formats them into a strict prompt payload to alter agent behavior for the next iteration.
        
        Returns:
            str: A formatted block of text to be injected into the LLM's system prompt.
        """
        self.logger.debug("Fetching active engineering knowledge from Repository...")
        
        # Fetching specific actionable knowledge types
        active_rules = await self.repository.get_active_knowledge(LearningType.RULE)
        active_heuristics = await self.repository.get_active_knowledge(LearningType.HEURISTIC)
        active_constraints = await self.repository.get_active_knowledge(LearningType.CONSTRAINT)
        active_anti_patterns = await self.repository.get_active_knowledge(LearningType.ANTI_PATTERN)

        if not (active_rules or active_heuristics or active_constraints or active_anti_patterns):
            return ""

        payload = "\n=======================================================\n"
        payload += "🧠 DYNAMIC OS KNOWLEDGE (COMPOUNDED ENGINEERING RULES)\n"
        payload += "=======================================================\n"
        payload += "You MUST adhere to the following evidence-backed rules learned from previous iterations:\n\n"

        if active_rules:
            payload += "--- STRICT RULES ---\n"
            for rule in active_rules:
                payload += f"✅ {rule.inference}\n"
                
        if active_constraints:
            payload += "\n--- HARD CONSTRAINTS ---\n"
            for constraint in active_constraints:
                payload += f"🔒 {constraint.inference}\n"

        if active_anti_patterns:
            payload += "\n--- ANTI-PATTERNS (DO NOT DO THIS) ---\n"
            for anti in active_anti_patterns:
                payload += f"❌ {anti.inference}\n"

        if active_heuristics:
            payload += "\n--- OPTIMIZATION HEURISTICS ---\n"
            for heuristic in active_heuristics:
                payload += f"💡 {heuristic.inference}\n"

        payload += "=======================================================\n"
        
        self.logger.info(f"Dynamically compounded {len(active_rules) + len(active_constraints) + len(active_anti_patterns) + len(active_heuristics)} knowledge artifacts into context.")
        return payload