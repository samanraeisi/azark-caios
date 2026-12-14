# AZK-OPERATOR-CONTRACT-01 — قرارداد اجرایی عملکردی اپراتور (v0.1)

- **شناسه:** `AZK-OPERATOR-CONTRACT-01` | **نسخه:** `v0.1 (Ratified)` | **مأموریت:** `AZK-R5 (Phase H)`
- **پیش‌نیازها:** `AZK-R6A` (`d9af890`) و `AZK-R6B` (`5f06b1a`) — موانع Scope A و Scope B حل‌شده

## ۱. دامنه قرارداد (Scope A و Scope B)
- **Scope A:** عملیات خواندنی و جست‌وجوی محلی (`Nomad Vault / Local RAG`) بدون تغییر فایل یا اجرای دستور سیستم.
- **Scope B:** نوشتن فایل و اجرای دستور ترمینال (`terminal_exec` / `bash`) نیازمند مجوز رمزنگاری‌شده اپراتور است.

## ۲. سیاست Fail-Closed و ایزوله‌سازی
- **الزام `AZARK_AMBIENT_TRUST="false"`:** ماژول `core/security/ambient_trust.py` فقط مقدار دقیق `"false"` را مجاز می‌داند و هر مقدار دیگر را مسدود می‌کند.
- **ممنوعیت گرنت خودکار:** `BaseTool.execute` بدون `TrustedExecutionContext` معتبر با `POLICY_GATE_BLOCKED` متوقف می‌شود.
- **فیلدهای مسدودشده (`RESERVED_AUTH_FIELDS`):** کلیدهای `user_approved` و `approval_grant_id` و `_ambient_trust_mode` و `ambient_trust_mode` و `execution_context` در ورودی مدل رد می‌شوند.

## ۳. حالت‌های اجرا و چرخه تایید
- **`READ_ONLY_PLAN` (`plan`):** ابزارهای خواندنی مجاز و ابزارهای تغییردهنده خودکار رد (`deny`) می‌شوند.
- **`SANDBOX_WRITE` (`sandbox_write`):** ابزارهای پرریسک در `PendingApprovalStore` صف شده و از طریق `POST /api/v1/security/permissions/decision` و `nexus.permission_bridge.resolve_pending_request` گرنت تک‌مصرفی (`ttl=300s`) دریافت می‌کنند.
- **انتقال کانتکست و پاک‌سازی:** `ToolRegistry.execute_tool` و `BaseAgent.execute_tool_call` کانتکست را خارج از باند منتقل می‌کنند و تایم‌اوت (`EXPIRED`) یا لغو (`FAILED`) گرنت را با `revoke_grant()` باطل می‌کند.

## ۴. معیارهای پذیرش (`BM-PA-01` تا `BM-PA-05`)
- **`BM-PA-01`:** مسدودسازی اجرا در غیاب `AZARK_AMBIENT_TRUST="false"`.
- **`BM-PA-02`:** رد تزریق کلیدهای مجوز یا `execution_context` توسط مدل.
- **`BM-PA-03`:** بیدار شدن اتمیک فیوچر `PermissionBridge` از طریق REST و خطای `409` در تصمیم تکراری.
- **`BM-PA-04`:** مسدودسازی بازپخش گرنت مصرف‌شده یا تغییر آرگومان پس از تایید.
- **`BM-PA-05`:** پاک‌سازی کامل درخواست‌های منقضی یا لغوشده بدون گرنت یتیم.
