import logging
import asyncio
import sys
from typing import Any
from core.tools.base import BaseTool, ToolContract, RiskLevel, ToolResult
from nexus.infrastructure.adapters.browser_use_adapter import BrowserUseAdapter

logger = logging.getLogger("AZARK.Tools.WebOps")

class WebOpsTool(BaseTool):
    """
    Allows the AZARK agent to execute web observation and content extraction tasks.
    """
    def __init__(self):
        self.adapter = BrowserUseAdapter(headless=True)
        self._my_contract = ToolContract(
            name="real_web_browser",
            description="Executes tasks on the internet. Use this to search the web, read pages, or interact with websites.",
            version="1.1",
            author="AZARK Nexus",
            risk_level=RiskLevel.HIGH,
            input_schema={
                "type": "object",
                "properties": {
                    "task": {"type": "string", "description": "A natural language instruction of what to do on the web."}
                },
                "required": ["task"]
            },
            output_schema={
                "type": "object",
                "properties": {
                    "result": {"type": "string"},
                    "extracted_content": {"type": "string"}
                }
            },
            required_capabilities=["internet_access"]
        )
        super().__init__()

    @property
    def name(self) -> str:
        return self._my_contract.name

    @property
    def contract(self) -> ToolContract:
        return self._my_contract

    def _run(self, **kwargs) -> ToolResult:
        task = kwargs.get("task")
        if not task:
            return ToolResult(
                success=False,
                data={"result": "No task provided."},
                evidence={"error": "Missing task argument"}
            )

        logger.info(f"WebOps Tool executing task: {task}")

        try:
            # Safe event loop management in threaded execution
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None

            if loop and loop.is_running():
                import nest_asyncio
                nest_asyncio.apply()
                outcome = loop.run_until_complete(self.adapter.execute_web_task(task))
            else:
                if sys.platform == "win32":
                    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
                outcome = asyncio.run(self.adapter.execute_web_task(task))

            is_success = outcome.get("success", False)
            result_str = outcome.get("result", "")

            return ToolResult(
                success=is_success,
                data={
                    "result": result_str,
                    "extracted_content": outcome.get("extracted_content")
                },
                evidence={"task": task, "status": "completed" if is_success else "failed"},
                error_message=None if is_success else result_str
            )

        except Exception as e:
            logger.error(f"WebOps tool execution error: {e}")
            return ToolResult(
                success=False,
                data={"result": f"Execution failed: {str(e)}"},
                evidence={"error": str(e)},
                error_message=str(e)
            )
