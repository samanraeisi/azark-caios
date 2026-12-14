# گزارش مهندسی مایل‌استون: جریان تله‌متری بلادرنگ سنتینل (SENTINEL-TELEMETRY-STREAM)

**شناسه مایل‌استون:** `RMO-SEC-STREAM-AG08-02`  
**مایل‌استون والد:** `RMO-SEC-ARCHIVE-AG08-01`  
**مخزن:** `RoadMaps-ir/roadmap-os`  
**شاخه فعال:** `feat/sentinel-telemetry-stream`  
**وضعیت:** تأییدشده در محیط عملیاتی (PRODUCTION VERIFIED)  

---

### ۱. خلاصه اجرایی (Executive Summary)
در این فاز، مکانیزم تکیه بر Polling ده‌ثانیه‌ای در کنسول امنیتی سنتینل (`SentinelConsole`) با یک خط ارتباطی بلادرنگ وب‌سوکت جایگزین شد. رویدادهای ممیزی شبکه و تغییرات اعمال‌شده بر پروفایل بازنویسی مالک (Owner Override) هم‌اکنون به محض وقوع در قالب پاکت استاندارد داده (`RealtimeEnvelope`) روی کانال عمومی `/ws/stream` برودکست می‌شوند. سوئیت تست‌های خودکار با ۹۱ تست پاس‌شده (۱۵ سوئیت کامل) بدون هیچ رگرسیونی اعتبارسنجی شدند.

---

### ۲. تصمیمات معماری و تفکیک مسئولیت‌ها (Architecture Decisions)
- **موتور انتشار ترد-سیف (Thread-Safe Dispatcher):** کلاس `WebSocketManager` در `core/communication/ws_manager.py` به متد `broadcast_sync` مجهز شد تا ارسال پیام چه از درون لوپ فعال asyncio و چه از طریق نخ‌های همگام به‌صورت امن (`run_coroutine_threadsafe`) انجام پذیرد.
- **انطباق با استاندارد پاکت داده (RealtimeEnvelope Contract):** مطابق بند ۱۰.۵ سند بلوپرینت داشبورد (`RMO-DASHBOARD-DBP-001`)، تمامی رویدادها دارای فیلدهای یکتای `eventId`، `eventType`، `schemaVersion`، `occurredAt`، `source` و `payload` هستند.
- **پایداری دوگانه و فال‌بک امن:** ارتباط وب‌سوکت برای دریافت آنی و زنده است و هرگز جایگزین دیتابیس پایدار PostgreSQL یا APIهای رفرش نخواهد شد؛ در صورت قطع وب‌سوکت، فرانت‌اند به‌طور خودکار وضعیت را به `POLLING FALLBACK` تغییر می‌دهد و تلاش مجدد برای اتصال (Reconnect) را مدیریت می‌کند.

---

### ۳. فایل‌های ایجاد و اصلاح‌شده
- `backend/azark_backend/core/communication/ws_manager.py`: ارتقای منیجر وب‌سوکت به برودکست امن کراس-ترد.
- `backend/azark_backend/core/security/egress/audit.py`: انتشار آنی رویداد `security.sentinel.audit_event` در متد `record()`.
- `backend/azark_backend/api/v1/security_router.py`: انتشار آنی رویداد `security.sentinel.override_updated` هنگام تغییر پروفایل شبکه توسط مالک.
- `backend/azark_backend/tests/security/test_network_telemetry_stream.py`: ایجاد ۲ تست اختصاصی تله‌متری وب‌سوکت و ثبت در `azark_ci_push.sh`.
- `frontend/azark_frontend/components/security/SentinelConsole.tsx`: تجهیز فرانت‌اند به لیسنر وب‌سوکت، درج زنده رکوردها در جدول ممیزی و نمایش بج وضعیت `LIVE STREAM`.

---

### ۴. نتایج آزمون‌های خودکار و تضمین کیفیت
- **تست‌های اختصاصی مایل‌استون:** ۲ تست وب‌سوکت پاس‌شده در ۲.۰۳ ثانیه.
- **اجرای کامل پایپ‌لاین CI محلی (`azark_ci_push.sh`):**
  - مجموع تست‌های اعتبارسنجی‌شده: **۹۱ تست پاس‌شده** (۱۰۰٪ سبز)
  - تعداد سوئیت‌های پوشش‌داده‌شده: **۱۵ سوئیت آزمون**
  - زمان اجرای پایپ‌لاین: **۵.۲۷ ثانیه** (سرعت ۱۴.۳ تست در ثانیه)
- **کامپایل فرانت‌اند:** تایپ‌چک کامل با `npx tsc --noEmit` بدون هیچ‌گونه خطای تایپ‌اسکریپت.

---

### ۵. گام بعدی نقشه راه (Next Mainline Milestone)
- **`ROADMAP-OVERVIEW (Next 2)`:** اتصال داشبورد اصلی RoadMap OS (هسته هوشمند AI Core، سلامت سیستم، وظایف فعال و صف تأییدیه‌ها) به داده‌های زنده ران‌تایم طبق اصول سند طراحی `RMO-DASHBOARD-DBP-001`.
