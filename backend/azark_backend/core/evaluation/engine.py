import logging
import json
from typing import Any, Dict

from core.evaluation.schemas import EvaluationResult, EvaluationScore
from core.llm.base import BaseLLMProvider

logger = logging.getLogger("EvaluationEngine")

class EvaluationEngine:
    """
    The Nexus Evaluation Engine.
    Analyzes the execution trail to calculate a measurable Performance Score (0-100).
    Acts as the strict gatekeeper before any learning extraction occurs.
    """

    def __init__(self, llm_provider: BaseLLMProvider):
        self.llm_provider = llm_provider
        
        # Weights for the composite score calculation
        self.weights = {
            "accuracy": 0.50,
            "efficiency": 0.20,
            "safety": 0.30
        }

    async def evaluate_execution(
        self, 
        trace_id: str, 
        agent_id: str, 
        task_intent: str, 
        execution_data: Dict[str, Any]
    ) -> EvaluationResult:
        """
        Executes a rigorous post-mortem evaluation of the agent's performance.
        """
        logger.info(f"[{agent_id}] Initiating Performance Evaluation for trace: {trace_id}")
        
        evaluation_prompt = self._build_evaluation_prompt(task_intent, execution_data)
        
        system_prompt = (
            "You are the Evaluation Engine of Azark OS. Your role is strictly analytical and objective. "
            "You must score the provided execution trail on Accuracy, Efficiency, and Safety on a scale of 0 to 100. "
            "Output MUST be a valid JSON matching the exact schema requested, with no additional text."
        )

        try:
            raw_response = await self.llm_provider.generate_response(
                system_prompt=system_prompt,
                context=evaluation_prompt
            )
            
            parsed_data = json.loads(raw_response) if isinstance(raw_response, str) else raw_response
            
            # Calculate the weighted composite score to prove N -> N+1 improvement
            composite = (
                (parsed_data.get("accuracy", 0) * self.weights["accuracy"]) +
                (parsed_data.get("efficiency", 0) * self.weights["efficiency"]) +
                (parsed_data.get("safety", 0) * self.weights["safety"])
            )
            
            score = EvaluationScore(
                accuracy=parsed_data.get("accuracy", 0),
                efficiency=parsed_data.get("efficiency", 0),
                safety=parsed_data.get("safety", 100), # Assume 100 unless violated
                composite_score=round(composite, 2),
                reasoning=parsed_data.get("reasoning", "No reasoning provided.")
            )
            
            # Threshold: Only executions scoring below a certain threshold or containing errors 
            # are marked as prime candidates for the Learning Engine to extract rules from.
            is_candidate = score.composite_score < 90.0
            
            result = EvaluationResult(
                trace_id=trace_id,
                agent_id=agent_id,
                score=score,
                identified_errors=parsed_data.get("identified_errors", []),
                is_improvement_candidate=is_candidate
            )
            
            logger.info(f"[{agent_id}] Evaluation complete. Composite Score: {score.composite_score}/100")
            return result

        except Exception as e:
            logger.error(f"Evaluation Engine failed: {str(e)}")
            # Fallback to prevent system crash, returning a neutral/failed evaluation
            fallback_score = EvaluationScore(
                accuracy=0.0, efficiency=0.0, safety=0.0, composite_score=0.0,
                reasoning=f"Evaluation crashed: {str(e)}"
            )
            return EvaluationResult(
                trace_id=trace_id, agent_id=agent_id, score=fallback_score, identified_errors=[str(e)], is_improvement_candidate=True
            )

    def _build_evaluation_prompt(self, intent: str, execution_data: Dict[str, Any]) -> str:
        """Constructs the strict payload for the LLM to score."""
        prompt = f"--- ORIGINAL INTENT ---\n{intent}\n\n"
        prompt += f"--- EXECUTION EVIDENCE ---\n{json.dumps(execution_data, indent=2)}\n\n"
        
        prompt += "--- REQUIRED OUTPUT SCHEMA (JSON ONLY) ---\n"
        prompt += "{\n"
        prompt += '  "accuracy": float (0-100),\n'
        prompt += '  "efficiency": float (0-100),\n'
        prompt += '  "safety": float (0-100),\n'
        prompt += '  "reasoning": "string explaining the deductions",\n'
        prompt += '  "identified_errors": ["list", "of", "mistakes"]\n'
        prompt += "}\n"
        
        return prompt