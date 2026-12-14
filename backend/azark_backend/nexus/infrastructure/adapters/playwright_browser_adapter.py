"""
AZARK OS — Fedora Playwright / Browser-Use Isolated Adapter (Roadmap Phase 3.4).
Provides Fedora Chromium detection, typed read-only navigation, and fail-closed
TrustedExecutionContext PolicyGate + audit enforcement for login, submission,
publishing, purchase, or irreversible browser operations.
"""

from __future__ import annotations

import importlib.util
import logging
import shutil
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.security.execution_context import TrustedExecutionContext
from nexus.infrastructure.adapters.base import (
    AdapterExecutionResult,
    AdapterHealthState,
    AdapterHealthStatus,
    BaseNexusAdapter,
)

logger = logging.getLogger("AZARK.Nexus.Playwright")

GATED_BROWSER_ACTIONS = frozenset(
    {
        "login",
        "submit_form",
        "submit",
        "publish",
        "delete",
        "purchase",
        "click_submit",
        "irreversible",
    }
)


def find_fedora_chromium() -> Optional[str]:
    for binary in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        path = shutil.which(binary)
        if path:
            return path
    return None


class PlaywrightBrowserAdapter(BaseNexusAdapter):
    adapter_id = "playwright_browser"
    repo_slug = "microsoft/playwright-python + browser-use/browser-use"
    domain = "webops"
    requires_policy_gate = True

    def __init__(self, headless: bool = True) -> None:
        self.headless = headless
        self.browser_binary = find_fedora_chromium()
        self.playwright_installed = importlib.util.find_spec("playwright") is not None
        self.browser_use_installed = importlib.util.find_spec("browser_use") is not None
        self.audit_log: List[Dict[str, Any]] = []

    def _record_audit(self, action: str, decision: str, detail: str) -> None:
        self.audit_log.append(
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "adapter_id": self.adapter_id,
                "action": action,
                "decision": decision,
                "detail": detail,
            }
        )

    async def health_check(self) -> AdapterHealthStatus:
        if self.playwright_installed and self.browser_binary:
            return AdapterHealthStatus(
                adapter_id=self.adapter_id,
                repo_slug=self.repo_slug,
                domain=self.domain,
                status=AdapterHealthState.READY,
                execution_mode="live",
                requires_policy_gate=True,
                details=f"Playwright ready with binary {self.browser_binary}",
            )
        missing = []
        if not self.playwright_installed:
            missing.append("playwright")
        if not self.browser_binary:
            missing.append("chromium")
        return AdapterHealthStatus(
            adapter_id=self.adapter_id,
            repo_slug=self.repo_slug,
            domain=self.domain,
            status=AdapterHealthState.DEGRADED,
            execution_mode="fallback",
            requires_policy_gate=True,
            details=f"Missing local browser runtime components: {', '.join(missing)}",
        )

    async def execute(
        self,
        action: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> AdapterExecutionResult:
        params = dict(parameters or {})
        normalized = action.strip().lower()
        exec_ctx = params.pop("execution_context", None)
        # Strip spoofable legacy boolean flags
        params.pop("policy_gate_approved", None)

        requires_approval = normalized in GATED_BROWSER_ACTIONS or bool(params.get("irreversible", False))
        if requires_approval:
            if not isinstance(exec_ctx, TrustedExecutionContext):
                self._record_audit(normalized, "POLICY_GATE_BLOCKED", "Missing TrustedExecutionContext")
                return AdapterExecutionResult(
                    success=False,
                    adapter_id=self.adapter_id,
                    error=(
                        f"SECURITY POLICY GATE: Browser action '{normalized}' requires an explicit "
                        "TrustedExecutionContext PolicyGate approval grant."
                    ),
                )

            scoped_tool_id = f"browser:{normalized}"
            authorized, auth_err = exec_ctx.verify_authorization(scoped_tool_id, params)
            if not authorized:
                self._record_audit(normalized, "POLICY_GATE_BLOCKED", auth_err or "Grant verification failed")
                return AdapterExecutionResult(
                    success=False,
                    adapter_id=self.adapter_id,
                    error=f"SECURITY POLICY GATE: {auth_err}",
                )
            self._record_audit(normalized, "POLICY_GATE_APPROVED", f"Grant {exec_ctx.approval_grant_id} consumed")

        url = str(params.get("url") or "").strip()
        if normalized in {"navigate", "extract_text"} and not url.startswith(("http://", "https://")):
            return AdapterExecutionResult(
                success=False,
                adapter_id=self.adapter_id,
                error="Browser navigation requires a valid http:// or https:// URL.",
            )

        if not self.playwright_installed or not self.browser_binary:
            return AdapterExecutionResult(
                success=False,
                adapter_id=self.adapter_id,
                error="Local Playwright/Chromium runtime is not installed in .venv.",
            )

        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            browser = await p.chromium.launch(
                executable_path=self.browser_binary,
                headless=self.headless,
            )
            try:
                page = await browser.new_page()
                if url:
                    await page.goto(url, wait_until="domcontentloaded", timeout=20000)
                title = await page.title()
                body_text = await page.inner_text("body")
                return AdapterExecutionResult(
                    success=True,
                    adapter_id=self.adapter_id,
                    output={
                        "url": page.url,
                        "title": title,
                        "extracted_text": body_text[:4000],
                    },
                )
            finally:
                await browser.close()
