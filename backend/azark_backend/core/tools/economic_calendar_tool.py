"""
Economic Calendar and Timeframe Tool for AZARK Economic Intelligence (AEI).
Exposes deterministic 7-calendar-day window calculation to Hermes Core.
Fully conforms to BaseTool, ToolContract, and ToolResult interfaces.
"""

from typing import Any
from core.tools.base import BaseTool
from core.tools.schemas import ToolContract, ToolResult, RiskLevel
from core.economic_intelligence.timeframe import calculate_deterministic_7day_window


class EconomicCalendarTool(BaseTool):
    """Tool for calculating deterministic macroeconomic research windows."""

    def __init__(self):
        super().__init__()

    @property
    def name(self) -> str:
        """Unique programmatic name of the tool."""
        return "economic_calendar_tool"

    @property
    def contract(self) -> ToolContract:
        """Strict Pydantic contract defining the tool interface and risk level."""
        return ToolContract(
            name=self.name,
            description=(
                "Calculates the official AEI deterministic 7-calendar-day economic research window "
                "from a given start date (YYYY-MM-DD). Always use this tool for AEI date window "
                "or economic calendar horizon calculations. Strictly enforces END_DATE = START_DATE + 6 days. "
                "Automated trading is permanently disabled."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "start_date": {
                        "type": "string",
                        "description": "Starting calendar date in YYYY-MM-DD format."
                    }
                },
                "required": ["start_date"]
            },
            output_schema={
                "type": "object",
                "properties": {
                    "start_date": {"type": "string"},
                    "end_date": {"type": "string"},
                    "total_calendar_days": {"type": "integer"},
                    "allow_automated_trading": {"type": "boolean"}
                }
            },
            risk_level=RiskLevel.LOW,
            requires_human_approval=False
        )

    def _run(self, **kwargs: Any) -> ToolResult:
        """
        Execute deterministic timeframe calculation and return verified ToolResult.
        """
        target = kwargs.get("start_date") or kwargs.get("date") or kwargs.get("start") or kwargs.get("target_date")

        if not target:
            return ToolResult(
                success=False,
                data=None,
                evidence=None,
                error_message="Missing required parameter 'start_date' (expected format: YYYY-MM-DD)."
            )

        try:
            window = calculate_deterministic_7day_window(target)
            result_payload = {
                "start_date": str(window["start_date"]),
                "end_date": str(window["end_date"]),
                "total_calendar_days": window["total_calendar_days"],
                "allow_automated_trading": False
            }
            evidence_trace = (
                f"Deterministic window verified: {window['start_date']} through {window['end_date']} "
                f"(exactly {window['total_calendar_days']} calendar days). Safety invariant enforced."
            )
            return ToolResult(
                success=True,
                data=result_payload,
                evidence=evidence_trace,
                error_message=None
            )
        except Exception as exc:
            return ToolResult(
                success=False,
                data=None,
                evidence=None,
                error_message=f"Failed to calculate window: {str(exc)}"
            )
