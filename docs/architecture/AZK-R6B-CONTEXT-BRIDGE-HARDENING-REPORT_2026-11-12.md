# گزارش مهندسی انتقال ایزوله کانتکست و یکپارچه‌سازی پل مجوز (مأموریت AZK-R6B)

**شناسه مأموریت:** `AZK-R6B-CONTEXT-BRIDGE-HARDENING-01`
**پروژه:** RoadMap OS V3 / AZARK OS
**مخزن و شاخه:** `/home/azark/AZARK` (`main`)
**تاریخ ثبت:** `2026-11-12`
**وضعیت:** تکمیل‌شده و راستی‌آزمایی‌شده (۵۰ آزمون پاس‌شده)

---

## ۱. شرح مسئله و شکاف‌های امنیتی Scope B
پس از حذف پیش‌فرض ناایمن `AZARK_AMBIENT_TRUST` در مأموریت `AZK-R6A` دو شکاف ساختاری در مسیر اجرای ابزارها و تصمیم‌گیری اپراتور وجود داشت:
1. **انتقال کانتکست در رجیستری ابزارها:** متد `ToolRegistry.execute_tool` و `BaseAgent.execute_tool_call` فاقد پارامتر ایزوله برای انتقال `TrustedExecutionContext` به `BaseTool.execute` بودند و کلید `execution_context` در `RESERVED_AUTH_FIELDS` مسدود نشده بود.
2. **ناهم‌ترازی روتر REST و پل مجوز (`PermissionBridge`):**
   * نمونه `AgentPermissionBridge` در `NexusGateway` مقداردهی نشده بود.
   * مسیر `POST /api/v1/security/permissions/decision` مستقیماً `PolicyGate.process_dashboard_decision` را فراخوانی می‌کرد و فیوچرهای منتظر در `AgentPermissionBridge._resolution_futures` بیدار نمی‌شدند.
   * در زمان تایم‌اوت ۱۲۰ ثانیه‌ای یا لغو درخواست (`CancelledError`) وضعیت درخواست در تاریخچه ثبت نمی‌شد و امکان باقی ماندن گرنت یتیم (Orphan Grant) وجود داشت.

---

## ۲. تغییرات اعمال‌شده در کدبیس
* **`backend/azark_backend/core/security/execution_context.py`:**
  * افزودن `"execution_context"` به `RESERVED_AUTH_FIELDS` برای رد قطعی تلاش مدل جهت تزریق کانتکست جعلی درون آرگومان‌های ابزار.
  * پیاده‌سازی متد `TrustedExecutionRegistry.revoke_grant()` برای ابطال فوری گرنت‌های مصرف‌نشده در شرایط تایم‌اوت یا لغو.
* **`backend/azark_backend/core/tools/registry.py` و `core/agents/base.py`:**
  * افزودن پارامتر کلیدی ایزوله `*, execution_context: Optional[TrustedExecutionContext] = None` به `ToolRegistry.execute_tool` همراه با اعتبارسنجی نوع کانتکست و انتقال آن به `tool.execute`.
  * به‌روزرسانی `BaseAgent.execute_tool_call` برای انتقال اختیاری و خارج از باند `execution_context`.
* **`backend/azark_backend/core/security/permission_bridge.py`:**
  * هم‌ترازی امضای `resolve_pending_request` با روتر REST (`task_id` اختیاری و ثبت `decided_by` و `reason`).
  * ثبت وضعیت `ApprovalStatus.EXPIRED` در تایم‌اوت و `ApprovalStatus.FAILED` در زمان لغو (`CancelledError`) در تاریخچه حسابرسی و ابطال خودکار هرگونه گرنت صادرشده هم‌زمان.
* **`backend/azark_backend/nexus/application/gateway.py` و `api/v1/permissions_router.py`:**
  * نمونه‌سازی `self.permission_bridge = AgentPermissionBridge(policy_gate=self.policy_gate)` در `NexusGateway`.
  * هدایت تصمیمات `POST /api/v1/security/permissions/decision` از طریق `nexus.permission_bridge.resolve_pending_request` برای بیدار کردن هم‌زمان فیوچر عامل منتظر.
* **[جدید] `backend/azark_backend/tests/security/test_context_bridge_hardening.py`:**
  * پوشش کامل تست‌های انتقال کانتکست در `ToolRegistry` و `BaseAgent` و ابطال گرنت با `revoke_grant` و پاک‌سازی تایم‌اوت/لغو و بیدار شدن فیوچر `PermissionBridge` از طریق اندپوینت REST.

---

## ۳. نتایج راستی‌آزمایی
* **`pytest` (۴۱ آزمون):** تمامی ۴ آزمون جدید `test_context_bridge_hardening.py` و ۴ آزمون `test_agent_permission_bridge.py` و ۴ آزمون `test_permissions_router.py` و ۲۳ آزمون `test_ambient_trust_hardening.py` و ۶ آزمون `test_tool_calling.py` با موفقیت پاس شدند.
* **`test_package1_security.py` (۹ آزمون):** تمامی تست‌های `T1.1` تا `T1.9` با موفقیت پاس شدند.
* **حفاظت از مخزن:** تمامی تغییرات قبلی مالک در `local_kb.py` و `frontend/` و اسناد قبلی دست‌نخورده حفظ شدند.
