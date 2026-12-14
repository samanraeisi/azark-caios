# گزارش فنی فاز R7: قابلیت‌های تشخیصی محدود و دفتر کل حسابرسی ابزارها

- **شناسه فاز:** `AZK-R7-SAFE-CAPABILITY-AUDIT-01`
- **تاریخ:** ۱۴ نوامبر ۲۰۲۶
- **وضعیت:** `VERIFIED` (۱۱۵ تست امنیتی و API پاس‌شده)
- **هدف:** رفع موانع امنیتی Scope A و Scope B اپراتور و ارائه قراردادهای استاندارد Enterprise برای داشبورد RoadMap OS

---

## ۱. اجزای پیاده‌سازی‌شده

### ۱.۱ دفتر کل تغییرناپذیر اجرای ابزارها (`core/security/tool_audit/`)
- **نقطه اتصال مرکزی:** متد `BaseTool.execute()` در `core/tools/base.py` به‌عنوان گلوگاه اجباری تمام ابزارها، هر درخواست را با وضعیت‌های صریح `ALLOWED`، `BLOCKED_POLICY`، `BLOCKED_INJECTION` و `FAILED_EXECUTION` ثبت می‌کند.
- **پاک‌سازی داده (Sanitization):** تابع `sanitize_tool_arguments` کلیدهای حساس (`token`, `secret`, `password`, `api_key`, `dsn`) و فیلدهای رزروشدهٔ امنیتی (`RESERVED_AUTH_FIELDS`) را پیش از ذخیره‌سازی و ارسال روی WebSocket ماسک می‌کند.
- **ذخیره‌سازی ماندگار PostgreSQL (`PostgresToolAuditStore`):** جدول `operator_tool_audit_events` با تریگر `trg_prevent_tool_audit_tampering` (`BEFORE UPDATE OR DELETE`) ساخته شده است تا دست‌کاری یا حذف لاگ‌های حسابرسی در سطح پایگاه داده غیرممکن باشد.

### ۱.۲ قابلیت‌های محدود و تایپ‌شده (`core/tools/bounded_diagnostic_tools.py`)
1. **`git_status_inspect` (`GitStatusInspectTool`):** سطح ریسک `LOW`، بدون نیاز به تأیید انسانی؛ اجرای دستورات ثابت و فقط‌خواندنی وضعیت مخزن با `shell=False` و بدون پذیرش آرگومان از مدل.
2. **`workspace_list_files` (`WorkspaceListTool`):** سطح ریسک `LOW`، بدون نیاز به تأیید انسانی؛ فهرست‌برداری ایمن از فضای کاری ایزوله با مسدودسازی Path Traversal و Symlink Escape.
3. **`bounded_pytest_run` (`BoundedPytestTool`):** سطح ریسک `MEDIUM`، نیازمند `TrustedExecutionContext` و تأیید `PolicyGate`؛ اجرای ایزولهٔ `pytest` منحصراً روی فایل‌های معتبر داخل پوشهٔ `tests/` و مسدودسازی هرگونه فلگ CLI یا خروج از مسیر.

---

## ۲. قراردادهای API و WebSocket برای داشبورد (Frontend Handover)

| مسیر / رویداد | متد / نوع | کاربرد در داشبورد |
|---|---|---|
| `/api/v1/tools/contracts` | `GET` | دریافت کاتالوگ ابزارهای ثبت‌شده، سطح ریسک، نیاز به تأیید انسانی و JSON Schema ورودی/خروجی |
| `/api/v1/security/tool-audit` | `GET` | دریافت تاریخچهٔ تغییرناپذیر اجرای ابزارها از PostgreSQL با فیلترهای `task_id`، `tool_name`، `outcome` و `risk_level` |
| `security.tool.audit_event` | `WebSocket (v1.0)` | دریافت لحظه‌ای رویدادهای اجرای ابزار و مسدودسازی‌های `PolicyGate` |

---

## ۳. خلاصه شواهد آزمون
- اجرای سوییت‌های `tests/security/` و `tests/api/`: **۱۱۵ تست پاس‌شده، ۱ تست ردشده (Docker Live اختیاری)، ۰ شکست**.
- تست زندهٔ تریگر PostgreSQL روی `localhost:15432` تأیید کرد که دستورات `UPDATE` و `DELETE` روی `operator_tool_audit_events` با خطای امنیتی مسدود می‌شوند.
