# گزارش مهندسی مقاوم‌سازی امنیتی Ambient Trust (مأموریت AZK-R6A)

**شناسه مأموریت:** `AZK-R6A-AMBIENT-TRUST-HARDENING-01`  
**پروژه:** RoadMap OS V3 / AZARK OS  
**مخزن و شاخه:** `/home/azark/AZARK` (`main` @ `91bc8bd`)  
**تاریخ ثبت:** `2026-11-12`  
**وضعیت:** تکمیل‌شده و راستی‌آزمایی‌شده (آماده دروازه‌های G2/G3)  

---

## ۱. شرح آسیب‌پذیری P0 و هدف مأموریت
در ممیزی‌های پیشین مشخص شد که در دو مسیر اجرایی سیستم (`backend/azark_backend/core/tools/base.py` و `backend/azark_backend/nexus/interfaces/api/views.py`) در صورت تنظیم نبودن متغیر محیطی `AZARK_AMBIENT_TRUST` مقدار پیش‌فرض رشته‌ای `"true"` اعمال می‌شد. این رفتار باعث می‌شد در غیاب `TrustedExecutionContext` یک `TrustedExecutionRegistry` موقت ساخته شده و گرنت خودکار ۶۰۰ ثانیه‌ای صادر گردد که عملاً گیت امنیتی `PolicyGate` را دور می‌زد. همچنین کلید `_ambient_trust_mode` در فهرست فیلدهای ممنوعه تزریق مدل (`RESERVED_AUTH_FIELDS`) قرار نداشت.

هدف این مأموریت حذف کامل رفتار پیش‌فرض سهل‌گیرانه و ایجاد یک مرجع ارزیابی واحد و سخت‌گیرانه (Fail-Closed) بدون دستکاری تغییرات قبلی مالک و بدون تداخل با فاز بعدی (`AZK-R6B`) بود.

---

## ۲. تصمیم‌های معماری تصویب‌شده (GATE G0)
1. **تصمیم D1 (رفتار سرور در زمان Unset):** سرور FastAPI مجاز به راه‌اندازی است اما مقداردهی اولیه مرز اجرایی Operator و اجرای ابزارهای نیازمند مجوز در صورت تنظیم نبودن یا فعال بودن `AZARK_AMBIENT_TRUST` به صورت قطعی مسدود (`BLOCKED`) می‌شوند.
2. **تصمیم D2 (حذف کامل صدور گرنت خودکار):** منطق ساخت `TrustedExecutionRegistry` موقت و صدور گرنت خودکار به طور کامل از `BaseTool.execute` حذف شد تا `PolicyGate` تنها مرجع صدور مجوز باقی بماند.
3. **تصمیم D3 (اصلاح تست‌های قدیمی):** تست‌هایی که ابزارهای پرریسک را بدون کانتکست امنیتی اجرا می‌کردند (`test_system_terminal_tool_execution` و `test_file_system_tool_sandbox_violation`) به جای حذف یا تضعیف با تزریق صریح `TrustedExecutionContext` معتبر بازنویسی شدند.

---

## ۳. تغییرات اعمال‌شده در کدبیس
* **[جدید] `backend/azark_backend/core/security/ambient_trust.py`:**
  * پیاده‌سازی توابع `evaluate_ambient_trust_policy` و `is_ambient_trust_disabled` و `is_ambient_trust_enabled` و `assert_ambient_trust_disabled` همراه با خطای اختصاصی `AmbientTrustPolicyError`.
  * نرمال‌سازی ورودی (`strip().lower()`) به نحوی که **فقط** رشته دقیق `"false"` به عنوان وضعیت غیرفعال و ایمن پذیرفته شود و مقادیر `None` و `""` و `"true"` و `"1"` و `"yes"` و هر رشته نامعتبر دیگر به صورت Fail-Closed مسدود گردند.
* **[ویرایش] `backend/azark_backend/core/security/execution_context.py`:**
  * افزودن `"_ambient_trust_mode"` و `"ambient_trust_mode"` به مجموعه `RESERVED_AUTH_FIELDS` برای مسدودسازی و ثبت لاگ امنیتی در صورت تلاش مدل برای تزریق این فیلدها.
* **[ویرایش] `backend/azark_backend/core/tools/base.py`:**
  * حذف کامل بلوک صدور گرنت خودکار و جایگزینی آن با رد صریح اجرای فاقد `TrustedExecutionContext` همراه با گزارش دلیل وضعیت `AZARK_AMBIENT_TRUST` بدون نشت Stack Trace.
* **[ویرایش] `backend/azark_backend/nexus/interfaces/api/views.py`:**
  * جایگزینی بررسی تکراری `os.getenv("AZARK_AMBIENT_TRUST", "true")` با تابع مرجع `is_ambient_trust_enabled()`.
* **[تست‌ها] `backend/azark_backend/tests/security/test_ambient_trust_hardening.py` و `backend/azark_backend/tests/core/test_tool_calling.py`:**
  * افزودن ماتریس تست ۱۰‌حالته برای هر دو مسیر (`BaseTool` و `OfflineStatusAPIView`) و تست عدم ساخت گرنت خودکار و تست مسدودسازی تزریق `_ambient_trust_mode` و تست معادل سناریوی پذیرش `BM-PA-01`.
* **توضیح فایل‌های پیکربندی:** فایل `.env.example` در مخزن وجود نداشت و فایل `.env` دستکاری نشد.

---

## ۴. نتایج راستی‌آزمایی و مقایسه آزمون‌ها (Baseline vs. After)

| مجموعه آزمون | نتیجه پیش از تغییر (Baseline) | نتیجه پس از تغییر (After) | وضعیت |
| :--- | :--- | :--- | :--- |
| `tests/security/test_ambient_trust_hardening.py` | وجود نداشت | **23 passed** | PASS |
| `tests/core/test_tool_calling.py` | 6 passed (وابسته به Ambient Trust) | **6 passed** (با کانتکست صریح) | PASS |
| `tests/security/test_agent_permission_bridge.py` | اجرا نشده در Baseline | **4 passed** | PASS |
| `tests/api/test_permissions_router.py` | اجرا نشده در Baseline | **4 passed** | PASS |
| `tests/security/test_package1_security.py` (`T1.1`–`T1.9`) | اجرا نشده در Baseline | **9 passed** | PASS |
| **مجموع کل آزمون‌های امنیتی و ابزار** | **6 passed** | **46 passed / 0 failed** | **VERIFIED** |

---

## ۵. گام‌های بعدی (خارج از محدوده R6A)
1. **مأموریت `AZK-R6B`:** انتقال ایزوله `TrustedExecutionContext` از طریق `ToolRegistry.execute_tool` به `BaseTool.execute` و یکپارچه‌سازی تصمیمات REST در `permissions_router.py` با فیوچرهای `AgentPermissionBridge` و پاک‌سازی گرنت‌های یتیم در زمان تایم‌اوت یا لغو.
2. **ثبت گیت (Gates G2 و G3):** Commit و Push کنترل‌شده فایل‌های مربوط به `AZK-R6A` پس از صدور مجوز صریح مالک.
