# AZARK OS — گزارش مهندسی اتصال کانتکست امنیتی در حلقه ایجنت‌ها (Phase Next-B)

- **شناسه فاز:** `AZK-NEXT-B`
- **تاریخ:** `2026-11-12`
- **وضعیت:** `VERIFIED (GREEN)`

## ۱. خلاصه تغییرات معماری
1. **اتصال غیرمسدودکننده `AgentPermissionBridge` به `OpenCodeACPAdapter` (`core/agents/adapters/opencode_acp_adapter.py`):**
   - پذیرش `permission_bridge` و `tool_registry` در سازنده آداپتور و اتصال درخواست‌های ابزار `SANDBOX_WRITE` به `AgentPermissionBridge.evaluate_request`.
   - ساخت خودکار `TrustedExecutionContext` پس از صدور `ApprovalGrant` و افزودن متدهای `build_trusted_execution_context` و `execute_authorized_tool_call` برای اجرای مستقیم ابزار با جداسازی کامل پارامترهای احراز هویت.
2. **اصلاح `HermesOrchestrator` (`nexus/application/hermes/core.py`):**
   - اصلاح نام فیلد `execution_mode` در `_execute_via_agent_runtime` و افزودن متد `execute_authorized_action` برای عبور اجباری از `AgentPermissionBridge` و `AsyncExecutionEngine`.
3. **هم‌ترازی مخازن امنیتی در `NexusGateway` (`nexus/application/gateway.py`):**
   - تزریق یکپارچه `security_registry` و `permission_bridge` و `tool_registry` به `AsyncExecutionEngine` و `OpenCodeACPAdapter` و `HermesCore`.

## ۲. نتایج راستی‌آزمایی
- پاس شدن کامل سوییت `tests/security/test_agent_runtime_context_wiring.py` در حالت `AZARK_AMBIENT_TRUST="false"` (تایید اجرا - مسدودسازی Replay - رد درخواست - اجرای Hermes و اشتراک رجیستری در `NexusGateway`).
- عدم رگرسیون در تمام تست‌های `test_opencode_acp_adapter.py` و `test_hermes_runtime_integration.py` و ۱۹ سوییت `azark_ci_push.sh`.
