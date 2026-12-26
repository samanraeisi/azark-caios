import asyncio
import logging
import os
import shutil
from typing import Optional, Dict, Any, List
from core.security.vault import SecretVault

try:
    from browser_use import Agent, Browser
    from browser_use.llm.google.chat import ChatGoogle
except ImportError:
    Agent = None
    Browser = None
    ChatGoogle = None

logger = logging.getLogger("AZARK.Adapters.BrowserUse")


def find_system_browser() -> Optional[str]:
    """
    Locates an available Chromium-based browser binary on the host system
    without relying solely on the system PATH.
    """
    in_path = shutil.which("chrome") or shutil.which("google-chrome") or shutil.which("msedge")
    if in_path:
        return in_path

    known_paths = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
    ]
    for path in known_paths:
        if os.path.exists(path):
            return path
    return None


class BrowserUseAdapter:
    """
    AZARK Autonomous WebOps Adapter.
    Manages explicit browser lifecycle, deterministic resource cleanup,
    and safe structured output extraction.
    """

    def __init__(self, headless: bool = True):
        self.headless = headless
        self.browser_path = find_system_browser()
        vault = SecretVault()
        gemini_key = vault.get_secret("GEMINI_API_KEY")

        if ChatGoogle is None:
            logger.info("[BrowserUse] browser-use package is unavailable; WebOps LLM disabled.")
            self.llm = None
            return

        if not gemini_key:
            logger.info("[BrowserUse] GEMINI_API_KEY not configured in Vault; WebOps LLM disabled.")
            self.llm = None
            return

        try:
            self.llm = ChatGoogle(
                model="gemini-flash-lite-latest",
                api_key=gemini_key
            )
            logger.info(f"[BrowserUse] Mounted: GEMINI (gemini-flash-lite) | Browser Path: {self.browser_path}")
        except Exception as e:
            logger.warning(f"[BrowserUse] Failed to initialize LLM provider: {e}")
            self.llm = None

    def _get_browser_args(self) -> List[str]:
        return [
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--disable-software-rasterizer",
            "--window-size=1280,720"
        ]

    async def execute_web_task(self, task_instruction: str, timeout_seconds: float = 90.0) -> Dict[str, Any]:
        """
        Executes a browser automation task with isolated lifecycle ownership.
        Ensures bounded timeout and deterministic teardown of adapter-owned sessions.
        """
        if Agent is None or Browser is None:
            return {"success": False, "result": "ERROR: 'browser-use' library is not installed."}

        if self.llm is None:
            return {"success": False, "result": "ERROR: No active LLM provider configured for BrowserUse."}

        if not self.browser_path:
            return {"success": False, "result": "ERROR: No compatible Chromium browser binary found on system."}

        browser_instance: Optional[Browser] = None
        agent_instance: Optional[Agent] = None

        logger.info(f"[BrowserUse] Starting task with bounded timeout ({timeout_seconds}s): {task_instruction}")

        try:
            # 1. Explicit resource instantiation with owned lifecycle & optimized Windows flags
            browser_instance = Browser(
                executable_path=self.browser_path,
                headless=self.headless,
                keep_alive=False,
                args=self._get_browser_args(),
                minimum_wait_page_load_time=0.5,
                wait_for_network_idle_page_load_time=1.0
            )

            agent_instance = Agent(
                task=task_instruction,
                llm=self.llm,
                browser=browser_instance,
                use_vision=False,
                extract_visible_text=True,
                llm_timeout=45,
                step_timeout=60,
                max_actions_per_step=2
            )

            # 2. Execution bounded by caller timeout
            async def _run_agent():
                history = await agent_instance.run(max_steps=10)
                return history.final_result()

            final_text = await asyncio.wait_for(_run_agent(), timeout=timeout_seconds)

            if not final_text:
                return {
                    "success": False,
                    "result": "Task completed, but no meaningful page content was extracted.",
                    "extracted_content": None
                }

            logger.info("[BrowserUse] Task successfully completed with extracted content.")
            is_success = not any(x in str(final_text).lower() for x in ["err_", "could not be reached", "failed"])
            return {"success": is_success, "result": final_text, "extracted_content": final_text}

        except asyncio.TimeoutError:
            err_msg = f"Task timed out after {timeout_seconds}s."
            logger.warning(f"[BrowserUse] {err_msg}")
            return {"success": False, "result": f"ERROR: {err_msg}"}

        except Exception as e:
            err_msg = f"Browser execution failed: {type(e).__name__} - {str(e)}"
            logger.error(f"[BrowserUse] {err_msg}")
            return {"success": False, "result": f"ERROR: {err_msg}"}

        finally:
            # 3. Idempotent and isolated cleanup: only closes adapter-owned resources
            if browser_instance is not None:
                try:
                    logger.info("[BrowserUse] Initiating graceful teardown of owned browser session...")
                    await browser_instance.close()
                    logger.info("[BrowserUse] Owned browser session closed cleanly.")
                except Exception as cleanup_err:
                    logger.warning(f"[BrowserUse] Non-fatal warning during browser teardown: {cleanup_err}")
