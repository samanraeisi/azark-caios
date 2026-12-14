# گزارش جامع مهندسی: استقرار مرجعیت بک‌اند در تاییدات انسانی (AG10-02-A)

**شناسه فاز:** `AZK-AG10-02-A-APPROVAL-BACKEND-01`
**تاریخ ثبت:** ۲۰۲۶-۱۱-۱۰ (10-11-2026)
**مخزن:** `RoadMaps-ir/roadmap-os` (/home/azark/AZARK)
**خط مبنای گیت:** `2c4043a` (شاخه `main`)
**وضعیت اجرا:** تکمیل‌شده و تاییدشده در محیط تست (VERIFIED)

---

### ۱. خلاصه اجرایی (Executive Summary)
فاز AG10-02-A با هدف پیاده‌سازی مرجعیت معتبر بک‌اند برای فرایند نظارت انسانی (Human-in-the-Loop) با موفقیت اجرا شد. در این فاز انقطاع ناشی از پیاده‌سازی آزمایشی تاییدات در جنگو که در سرور عملیاتی فست‌پی‌آی ماونت نشده بود به طور کامل برطرف گردید. نمونه‌های پراکنده و جزیره‌ای PolicyGate در یک نقطه ترکیب کانونیکال درون NexusGateway تجمیع شدند. باگ امنیتی حذف زودهنگام درخواست‌ها در متد pop_request برطرف شد و اعتماد به task_id ارسالی از کلاینت با استخراج شناسه از وضعیت ذخیره‌شده سرور جایگزین گردید. روتر رسمی فست‌پی‌آی در مسیر `/api/v1/security/permissions` مستقر شد و تست‌های اختصاصی آن با موفقیت ۱۰۰٪ پاس شدند.

---

### ۲. معماری قبل و بعد (Architecture Before and After)
- **وضعیت پیشین:**
  - روترهای تاییدات بر پایه Django REST Framework در `nexus/interfaces/api/views.py` تعریف شده بودند و روی پورت ۸۰۰۰ سرور فست‌پی‌آی خطای ۴۰۴ بازمی‌گرداندند.
  - سه نمونه موازی و ایزوله از PendingApprovalStore و PolicyGate در کد وجود داشت که با یکدیگر همگام نبودند.
  - در متد process_dashboard_decision متد pop_request پیش از اعتبارسنجی فینگرپرینت درخواست را از رم پاک می‌کرد.
  - پارامتر task_id مستقیماً از بدنه درخواست کاربر دریافت و به گرنت متصل می‌شد که ریسک تزریق تسک جعلی را ایجاد می‌کرد.
- **وضعیت نوین:**
  - شیء NexusGateway به عنوان تنها مرجع ترکیب (Composition Root) نمونه‌های واحد TrustedExecutionRegistry و PendingApprovalStore و PolicyGate را مدیریت می‌کند.
  - مدل داده StoredApprovalRequest با ماشین وضعیت صریح جایگزین مدل‌های موقت شد.
  - درخواست‌ها در صورت عدم اعتبارسنجی از بین نمی‌روند و وضعیت آنها اتمیک تغییر می‌کند.
  - شناسه task_id و آرگومان‌های ابزار منحصراً از رکورد معتبر بک‌اند استخراج می‌شوند.
  - روتر permissions_router در api/server.py ماونت گردید.

---

### ۳. مالکیت کانونیکال تاییدات (Canonical Approval Ownership)
زنجیره مالکیت اشیاء به صورت دقیق به شرح زیر تثبیت شد:
FastAPI Server (api.server:app)
  └── lifespan
        └── app.state.nexus (NexusGateway)
              ├── event_bus (LocalEventBroker / RedisEventBroker)
              ├── security_registry (TrustedExecutionRegistry)
              ├── approval_store (PendingApprovalStore)
              └── policy_gate (PolicyGate)
                    ├── permissions_router (/api/v1/security/permissions)
                    ├── HermesCore (PlannerPolicyBridge)
                    └── BaseTool (TrustedExecutionContext -> verify_authorization)

---

### ۴. ماشین وضعیت و معناشناسی تصمیم‌گیری (State Machine)
- **وضعیت‌ها:**
  - `PENDING`: درخواست ثبت‌شده و منتظر تصمیم اپراتور با پنجره زمانی ۵ دقیقه‌ای
  - `APPROVED`: تایید شده توسط اپراتور معتبر و صدور مجوز ApprovalGrant تک‌بارمصرف
  - `REJECTED`: رد شده توسط اپراتور و توقف قطعی اجرای ابزار
  - `EXPIRED`: منقضی شده بر اساس انقضای زمانی UTC
  - `FAILED`: شکست در اعتبارسنجی پارامترها یا فقدان فینگرپرینت
- **انتقال اتمیک:** متد `transition_state` رکورد را بدون حذف زودهنگام از صف فعال خارج کرده و در تاریخچه (`_history`) بایگانی می‌کند.
- **ردگیری هویت تصمیم‌گیرنده:** فیلدهای `decided_at` و `decided_by` و `decision_reason` به طور دائم به رکورد متصل می‌شوند.

---

### ۵. قرارداد API فست‌پی‌آی (FastAPI API Contract)
- `GET /api/v1/security/permissions/pending`: بازگرداندن لیست درخواست‌های در انتظار تایید همراه با پیش‌نمایش امن آرگومان‌ها
- `GET /api/v1/security/permissions/{request_id}`: جزییات کامل یک درخواست و وضعیت تصمیم آن
- `POST /api/v1/security/permissions/decision`: ثبت تصمیم اپراتور
  - بدنه درخواست: `{"request_id": "...", "decision": "approve|reject", "reason": "..."}`
  - وضعیت‌های HTTP:
    - 200 OK: تصمیم با موفقیت اعمال شد و گرنت صادر گردید
    - 401 Unauthorized: کلید احراز هویت نامعتبر یا غایب است
    - 404 Not Found: شناسه درخواست در صف تاییدات وجود ندارد
    - 409 Conflict: درخواست قبلاً تصمیم‌گیری شده و تلاش مجدد مسدود گردید
    - 410 Gone: درخواست منقضی شده است
    - 422 Unprocessable Entity: ساختار تصمیم نامعتبر است

---

### ۶. پایداری و بازیابی (Persistence and Recovery)
- **وضعیت فعلی:** ذخیره‌سازی درون‌حافظه‌ای پایدار در طول نشست با قفل غیرهمزمان (`asyncio.Lock`) و پاکسازی خودکار رکوردهای منقضی.
- **محدودیت شناخته‌شده:** در فاز فعلی ری‌استارت پروسه فست‌پی‌آی صف حافظه را خالی می‌کند. مدل اتصال به PostgreSQL از طریق asyncpg در سورس آماده‌سازی شده و در فازهای آتی اعمال خواهد شد.

---

### ۷. ارزیابی امنیت گرنت‌ها (Grant Security Assessment)
- اثرانگشت امنیتی (Action Fingerprint) بر پایه الگوریتم قطعی SHA-256 از ترکیب آرگومان‌ها و شناسه تسک استخراج می‌شود.
- متد `validate_and_consume` خاصیت تک‌بارمصرفی (Single-Use) را به صورت قطعی بررسی کرده و مانع Replay Attack می‌گردد.
- ساختار داخلی گرنت‌ها از دید کلاینت فرانت‌اند مخفی بوده و صرفاً شناسه `grant_id` بازگردانده می‌شود.

---

### ۸. یکپارچه‌سازی گذرگاه رویدادها (EventBus Integration)
با ثبت هر تصمیم رویدادهای استاندارد زیر روی EventBus کانونیکال منتشر می‌شوند:
- `security.approval_approved`
- `security.approval_rejected`
این رویدادها از طریق پل `event_stream_bridge` مستقیماً روی وب‌سوکت `/ws/stream` استریم می‌شوند.

---

### ۹. فایل‌های اصلاح‌شده و جدید
- `backend/azark_backend/core/security/policy_gate.py`: بازنویسی کامل ماشین وضعیت و رفع باگ‌های امنیتی
- `backend/azark_backend/nexus/application/gateway.py`: تعریف وابستگی‌های کانونیکال PolicyGate در ریشه ران‌تایم
- `backend/azark_backend/api/v1/permissions_router.py`: ایجاد روتر جدید فست‌پی‌آی
- `backend/azark_backend/api/server.py`: ماونت روتر در اپلیکیشن اصلی
- `backend/azark_backend/tests/api/test_permissions_router.py`: سوئیت آزمون اختصاصی

---

### ۱۰. شواهد آزمون (Test Evidence)
- `tests/security/test_agent_permission_bridge.py`: ۴ تست موفق (۱۰۰٪ سبز)
- `tests/api/test_permissions_router.py`: ۴ تست موفق (۱۰۰٪ سبز)
- جمع کل تست‌های تاییدشده در این فاز: ۸ تست موفق

---

### ۱۱. ریسک‌های باقی‌مانده (Remaining Risks)
- نیاز به لایه واسط BFF در Next.js جهت حذف کلیدهای ایستا از مرورگر کلاینت (محور فاز AG10-02-B).
- عدم اتصال صف تاییدات به دیتابیس پایدار در زمان خاموشی سرور.

---

### ۱۲. دستورالعمل‌های عملیاتی (Operational Instructions)
- بررسی لیست تاییدات از ترمینال:
  `curl -s http://127.0.0.1:8000/api/v1/security/permissions/pending`
- تایید یک درخواست با ارسال کلید ادمین:
  `curl -X POST http://127.0.0.1:8000/api/v1/security/permissions/decision -H "Content-Type: application/json" -H "X-AZARK-API-KEY: <AZARK_API_KEY>" -d '{"request_id": "<ID>", "decision": "approve"}'`

---

### ۱۳. مسیر مستندات
`docs/security/AZK-AG10-02-A-APPROVAL-BACKEND-01_REPORT_2026-11-10.md`

---

### ۱۴. ارزیابی نهایی آمادگی فاز بعدی
**COMPLETE — READY FOR AG10-02-B**
مرجعیت لایه بک‌اند به صورت ۱۰۰٪ تثبیت شده و زیرساخت برای پیاده‌سازی واسط BFF و مودال تاییدات در فرانت‌اند آماده است.
