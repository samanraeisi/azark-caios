import logging
import json
import re
from enum import Enum
from typing import Tuple

from core.learning.schemas import LearningArtifact, LearningState
from core.llm.base import BaseLLMProvider

logger = logging.getLogger("ApprovalGateway")

class RiskLevel(str, Enum):
    LOW = "LOW"       # Formatting, logging, minor heuristic tweaks. (Automatic Approval)
    MEDIUM = "MEDIUM" # Strategy changes, non-critical planner rules. (Review Required)
    HIGH = "HIGH"     # Financial logic, trading, core security, architecture. (Human Approval Required)

class ApprovalGateway:
    """
    The Nexus Human-in-the-Loop Gateway (PHASE 13).
    Acts as the final boundary before a Learning Artifact is compounded into the system's ACTIVE knowledge.
    Prevents unauthorized self-modification on critical boundaries (Security, Financial Logic).
    """

    def __init__(self, llm_provider: BaseLLMProvider):
        self.llm_provider = llm_provider

    async def process_artifact(self, artifact: LearningArtifact) -> LearningArtifact:
        """
        Evaluates the risk level of the artifact and routes it accordingly.
        """
        if artifact.validation_status in [LearningState.REJECTED, LearningState.CONTRADICTED, LearningState.DEPRECATED]:
            logger.debug(f"Artifact [{artifact.id}] is already rejected or deprecated. Bypassing Gateway.")
            return artifact

        logger.info(f"[{artifact.id}] Arrived at Approval Gateway. Evaluating Risk Level...")
        
        risk_level, reason = await self._evaluate_risk_level(artifact)
        
        if risk_level == RiskLevel.HIGH:
            logger.warning(f"🚨 HIGH RISK DETECTED for [{artifact.id}]: {reason}")
            logger.warning("Action: Locked in PENDING_VALIDATION. Requires explicit HUMAN APPROVAL.")
            artifact.validation_status = LearningState.PENDING_VALIDATION
            # In a full system, this would trigger an alert (e.g., WebSocket message, Telegram bot) to the user.
            
        elif risk_level == RiskLevel.MEDIUM:
            logger.info(f"🟡 MEDIUM RISK DETECTED for [{artifact.id}]: {reason}")
            logger.info("Action: Set to PENDING_VALIDATION. Requires human review or shadow-mode testing.")
            artifact.validation_status = LearningState.PENDING_VALIDATION
            
        else: # LOW RISK
            logger.info(f"🟢 LOW RISK DETECTED for [{artifact.id}]: {reason}")
            logger.info("Action: Automatic Safe Promotion. Marking as ACTIVE.")
            # Auto-promote safe, low-risk learnings directly into the Compound Engine's active pool
            artifact.validation_status = LearningState.ACTIVE

        return artifact

    async def _evaluate_risk_level(self, artifact: LearningArtifact) -> Tuple[RiskLevel, str]:
        """
        Uses cognitive reasoning to categorize the potential impact of the learned rule.
        """
        system_prompt = (
            "You are the Security and Compliance Gatekeeper of Azark OS. "
            "Your strictly analytical job is to categorize the risk of a new AI learning artifact. "
            "Categorize into exactly one of these Risk Levels:\n"
            "- HIGH: Changes affecting Core Architecture, Security, Financial Logic, Trading Positions, Risk Limits, or Production Behavior.\n"
            "- MEDIUM: Changes to tool selection, general strategies, or planning heuristics.\n"
            "- LOW: Formatting fixes, logging improvements, or safe, isolated heuristics.\n"
            "Output strictly in JSON format matching the required schema."
        )

        context_prompt = (
            f"--- LEARNING ARTIFACT ---\n"
            f"Type: {artifact.type.value}\n"
            f"Context: {artifact.context}\n"
            f"Inference/Rule: {artifact.inference}\n"
            f"Recommended Action: {artifact.recommended_action}\n\n"
            "--- OUTPUT SCHEMA ---\n"
            "{\n"
            '  "risk_level": "LOW", "MEDIUM", or "HIGH",\n'
            '  "reason": "string (brief justification)"\n'
            "}"
        )

        try:
            raw_response = await self.llm_provider.generate_response(system_prompt, context_prompt)
            
            # Robust JSON extraction
            fence = "```"
            pattern = rf'{fence}(?:json)?\s*(.*?)\s*{fence}'
            matches = re.findall(pattern, raw_response, re.DOTALL | re.IGNORECASE)
            
            json_str = matches[0] if matches else raw_response.strip()
            if json_str.startswith("{") and json_str.endswith("}"):
                parsed_data = json.loads(json_str)
            else:
                parsed_data = {"risk_level": "HIGH", "reason": "Failed to parse JSON response. Defaulting to HIGH risk."}

            risk_str = parsed_data.get("risk_level", "HIGH").upper()
            
            if risk_str == "LOW":
                return RiskLevel.LOW, parsed_data.get("reason", "")
            elif risk_str == "MEDIUM":
                return RiskLevel.MEDIUM, parsed_data.get("reason", "")
            else:
                return RiskLevel.HIGH, parsed_data.get("reason", "")

        except Exception as e:
            logger.error(f"Gateway risk evaluation crashed: {str(e)}")
            # Default to HIGH risk (Fail-safe principle)
            return RiskLevel.HIGH, f"System error during evaluation. Enforcing HIGH risk fail-safe. Error: {str(e)}"