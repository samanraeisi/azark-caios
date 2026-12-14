# گزارش جامع ممیزی UI/UX و معماری تجربه کاربری فرانت‌اند — AZARK OS / RoadMap OS

- **شناسه ممیزی:** `PHASE UX-AUDIT-01`
- **تاریخ ممیزی:** 2026-11-13
- **شاخه مخزن:** `main` (Commit: `a4c7a80`)
- **دامنه بررسی:** `frontend/azark_frontend` (Next.js `16.2.10`, React `19.2.4`, Tailwind CSS `v4`)
- **وضعیت اجرا:** ممیزی مبتنی بر کد منبع (Read-only Source Audit) — سرور زمان اجرا (Runtime) در حین بازرسی خاموش بود.

---

## بخش ۱ — خلاصه اجرایی (Executive Summary)

### سطح بلوغ فعلی UI/UX
پیاده‌سازی فعلی فرانت‌اند **AZARK OS / RoadMap OS** در مرحله **«نمونه اولیه مهندسی متصل به بک‌اند (Functionally Wired Engineering Prototype)»** قرار دارد. هسته‌های معماری (Hermes، RAHC، Second Brain، Sentinel و Approval Interceptor) از نظر مفهومی و قراردادهای تایپ (`TypeScript`) با دقت بالا مدل‌سازی شده‌اند، اما در لایه یکپارچه‌سازی رابط کاربری، ناوبری، پوشش وضعیت‌ها، واکنش‌گرایی و استانداردهای دسترسی‌پذیری شکاف‌های ساختاری جدی وجود دارد.

### امتیاز کل وزنی (Weighted Score)
- **امتیاز نهایی:** **`47.6%` (`2.38 / 5.00`)**
- **پوشش شواهد (Evidence Coverage):** `VERIFIED` برای ۱۰۰٪ فایل‌های کد منبع فرانت‌اند؛ `NOT VERIFIED` برای رندر زنده مرورگر و اسکرین‌شات‌های زمان اجرا (به دلیل خاموش بودن سرویس‌ها روی پورت‌های `3000` و `8000` در زمان ممیزی).

### مهم‌ترین یافته‌ها (Top Findings)
1. **شکست معیار ۱۰ ثانیه‌ای Command Center (North Star UX):** داشبورد `OverviewDashboard.tsx` سلامت کلی، وضعیت AI Core، سخت‌افزار میزبان، پروفایل امنیتی و تعداد تاییدیه‌های در انتظار را نشان می‌دهد، اما **تعداد تسک‌های فعال/در صف، وضعیت خطاهای بحرانی سیستم و وضعیت ایجنت‌های در حال اجرا در برابر آماده به کار** را نمایش نمی‌دهد. علاوه بر این، بخش VRAM در سایدبار (`app/page.tsx:317`) مقدار هاردکدشده `1920 / 4096 MiB` را نشان می‌دهد که با اصل «تله‌متری صادقانه (Truthful Telemetry)» در تضاد است.
2. **ماژول‌های پیاده‌سازی‌شده اما قطع‌شده (Orphaned Modules):** کامپوننت‌های `TaskGraphConsole.tsx` (گراف زنده اجرای DAG) و `NomadVault.tsx` (مخزن جستجوی آفلاین Kiwix + Qdrant) به همراه سرویس‌ها و مسیرهای API آن‌ها نوشته شده‌اند، اما **در هیچ جای `app/page.tsx` یا `MemoryConsole.tsx` رندر نمی‌شوند**. در نتیجه، کاربر در تب `DAG` صرفاً یک دیاگرام معماری ایستا می‌بیند و به رابط جستجوی آفلاین NomadVault دسترسی ندارد.
3. **باز شدن تا ۴ اتصال هم‌زمان WebSocket و ناهماهنگی وضعیت اتصال:** چهار بخش مستقل (`app/page.tsx`, `useApprovalInterceptor.ts`, `OverviewDashboard.tsx`, `ChatConsole.tsx`, `SentinelConsole.tsx`) هر کدام به‌صورت مجزا به `ws://127.0.0.1:8000/ws/stream` متصل می‌شوند و از فرمت‌های پیام متفاوت (`type` در برابر `eventType`) تبعیت می‌کنند.
4. **مدیریت ناقص تاییدیه‌های انسانی (Human-in-the-Loop):** آرایه `pendingRequests` در `app/page.tsx:166` فراخوانی می‌شود اما هیچ شمارنده یا نشانگر بصری روی نوار ناوبری ندارد؛ اگر اپراتور مودال `ApprovalInterceptorModal` را با دکمه `✕` ببندد، درخواست در صف باقی می‌ماند اما هیچ راهی برای بازگشایی مجدد آن از رابط کاربری وجود ندارد.
5. **عدم کارایی در تبلت و موبایل:** چیدمان `app/page.tsx:266` با `h-screen w-screen overflow-hidden` و دو ستون کناری با عرض ثابت (`w-64` و `w-80` = `576px`) طراحی شده و فاقد منوی کشویی (Drawer) یا نقاط شکست ریسپانسیو است؛ در نتیجه در عرض‌های `768px` (تبلت) و `390px` (موبایل) بخش مرکزی عملاً غیرقابل استفاده می‌شود.

---

## بخش ۲ — فهرست موجودی محصول (Existing Product Inventory)

### جدول مسیرها و نماهای اپلیکیشن (Route & View Inventory)

| مسیر / شناسه نما | ماژول محصول | وضعیت پیاده‌سازی | ساختار چیدمان (Layout) | تعاملات اصلی | وضعیت اتصال بک‌اند | شواهد (File & Line) |
|---|---|---|---|---|---|---|
| `/` (`activeTab="OVERVIEW"`) | Command Center (`OverviewDashboard`) | **Implemented (با نواقص داده‌ای)** | چیدمان ۳ ستونه `AppShell9Studio` + گرید کارت‌های KPI و جدول لاگ | مشاهده تله‌متری CPU/RAM/Disk، مشاهده ایجنت‌ها و ابزارها، ناوبری میانبر به تب‌ها | متصل به `GET /api/v1/overview` (Polling 5s) + `WS /ws/stream` | `app/page.tsx:377-381`, `components/overview/OverviewDashboard.tsx` |
| `/` (`activeTab="CHAT"`) | Hermes Chat Shell (`ChatConsole`) | **Implemented** | هدر وضعیت + لیست پیام‌ها (`ChatMessageList`) + نوار سناریو و ورودی (`ChatInputBar`) | ارسال دستور متنی، اجرای ۴ سناریوی آماده (`D0`, `D1`, `D2`, `SEC`)، مشاهده منابع RAG | متصل به `POST /api/v1/instruct` + `WS /ws/stream` | `app/page.tsx:383-387`, `components/chat/ChatConsole.tsx` |
| `/` (`activeTab="DAG"`) | Live Task Graph (`DAG`) | **Placeholder / Static UI** | بوم SVG ایستا با ۱۱ گره هاردکدشده در `app/page.tsx` + پنل جزئیات قرارداد | کلیک روی گره‌های معماری ایستا و مشاهده امضای تابع (`contract`) | **قطع‌شده از بک‌اند** (کامپوننت `TaskGraphConsole.tsx` و `dagApi.ts` استفاده نشده‌اند) | `app/page.tsx:66-92`, `app/page.tsx:390-439` |
| `/` (`activeTab="MEMORY"`) | Second Brain RAG (`MemoryConsole`) | **Partial** | نوار آمار ۴گانه (`MemoryStatsBar`) + فرم تزریق (`MemoryInjector`) + فیلتر و کارت‌های حافظه | افزودن گره دانش جدید، فیلتر بر اساس نوع، جستجوی هیبریدی | متصل به `/api/v1/memory/overview`, `/inject`, `/query` (بدون احراز هویت) | `app/page.tsx:442-446`, `components/memory/MemoryConsole.tsx` |
| `/` (`activeTab="SECURITY"`) | PolicyGate & Sentinel (`SentinelConsole`) | **Implemented** | بنر وضعیت + ۳ کارت پروفایل شبکه + کنترل Override + جدول ممیزی + مودال‌ها | تغییر پروفایل شبکه (`OPEN_BRIDGE`, `SENTINEL_EGRESS`, `ISOLATED`)، بازبینی لاگ‌ها | متصل به `/api/nexus/security/network/status` و `/override` + `WS /ws/stream` | `app/page.tsx:448-450`, `components/security/SentinelConsole.tsx` |
| `/api/nomad/status` & `/search` | Nomad Offline Vault (`NomadVault`) | **Orphaned (Backend-ready, UI-unmounted)** | کامپوننت آماده `NomadVault.tsx` (رندر نشده در درخت UI) | جستجو در بسته‌های آفلاین Kiwix و Qdrant | متصل از طریق Next.js BFF به `/api/v1/nomad/*` | `components/memory/NomadVault.tsx`, `app/api/nomad/*/route.ts` |
| `/api/permissions/*` | Human Approval Interceptor | **Partial (Modal-only)** | مودال سراسری `ApprovalInterceptorModal` روی لایه `z-50` | بررسی آرگومان‌ها و SHA-256 Fingerprint، تایید یا رد درخواست | متصل از طریق Next.js BFF به `/api/v1/security/permissions/*` | `app/hooks/useApprovalInterceptor.ts`, `components/security/ApprovalInterceptorModal.tsx` |

### کامپوننت‌های مشترک و رهاشده (Shared & Unused Code)
- **کدهای بلااستفاده در `app/page.tsx`:** متغیرها و توابع `INITIAL_MEMORIES` (خط ۲۵)، `extractHermesResponse` (خط ۱۰۵)، `prompt`، `isSending`، `messages`، `handleSend` (خط ۲۳۴)، `handleAddMemory` (خط ۲۷۲) در `page.tsx` تعریف شده‌اند اما پس از انتقال به ماژول‌های مستقل بدون پاک‌سازی باقی مانده‌اند.
- **هوک بلااستفاده `app/hooks/useAzark.ts`:** پیاده‌سازی کامل مدیریت `traceId`، اتصال WS با `edgeToken` و `sendInstruction` در این فایل وجود دارد اما در هیچ کامپوننتی ایمپورت نشده است.

---

## بخش ۳ — ارزیابی طراحی بصری (Visual Design Assessment)

1. **هویت بصری و انسجام برند (`Observed`):**
   - هویت بصری از پالت تیره (`#05070B`, `#060911`, `#090D16`, `#0A0E17`) با رنگ‌های تاکیدی فیروزه‌ای (`cyan-400`/`#00F0FF`)، زمردی (`emerald-400`) و بنفش (`purple-400`) استفاده می‌کند که تا حد زیادی با جهت‌گیری **Calm Futuristic Intelligence** هم‌راستاست.
   - **ناهمگونی نام برند:** در سایدبار (`app/page.tsx:281`) عنوان `AZARK STUDIO PRO` درج شده، در هدر داشبورد (`OverviewDashboard.tsx:130`) عنوان `ROADMAP OS — UNIFIED INTELLIGENCE OVERVIEW` آمده و در متادیتای صفحه (`app/layout.tsx:5`) عنوان `AZARK OS` ثبت شده است.
2. **تایپوگرافی (`Observed`):**
   - **تعارض فونت در CSS:** در `app/layout.tsx:17-18` متغیرهای `--font-geist-sans` و `--font-geist-mono` تعریف شده‌اند، اما در `app/globals.css:23` قانون `body { font-family: Arial, Helvetica, sans-serif; }` مستقیماً فونت Arial را روی کل سند اعمال می‌کند و تمام متن‌های فاقد کلاس `font-mono` را با فونت Arial نمایش می‌دهد.
   - استفاده بیش‌ازحد از `font-mono` در متن‌های توضیحی و جدول‌ها (مانند `MemoryConsole.tsx:113`) خوانایی پاراگراف‌های طولانی را کاهش داده است.
3. **سلسله‌مراتب بصری و تراکم اطلاعات (`Observed`):**
   - انیمیشن‌های `animate-ping` متعدد هم‌زمان (روی لوگوی سایدبار `page.tsx:277` و کارت `AI CORE STATE` در `OverviewDashboard.tsx:182`) توجه بصری کاربر را بدون وجود رویداد بحرانی منحرف می‌کنند.
   - کارت `VRAM Governor` در سایدبار (`app/page.tsx:315-333`) جایگاه بصری برجسته‌ای دارد اما داده‌های آن کاملاً ایستا (`1920 / 4096 MiB`، `47%`) است.

---

## بخش ۴ — ارزیابی تجربه کاربری و کاربردپذیری (UX & Usability Assessment)

### ارزیابی بر اساس اصول ده‌گانه نیلسن (Nielsen's 10 Heuristics)

| # | اصل کاربردپذیری | وضعیت و شواهد در AZARK OS | شدت (Severity) | پیامد عملی و راهکار پیشنهادی |
|---|---|---|---|---|
| 1 | **نمایش وضعیت سیستم (Visibility of System Status)** | وضعیت اتصال WS در ۴ نقطه مختلف با منطق‌های متفاوت رندر می‌شود (`page.tsx:356` وضعیت `WS Disconnected` را نشان می‌دهد در حالی که `OverviewDashboard.tsx:134` ممکن است `5S POLLING SYNC` یا `LIVE TELEMETRY` نمایش دهد). همچنین تعداد تاییدیه‌های در انتظار در سایدبار دیده نمی‌شود. | **P1 (High)** | تجمیع وضعیت اتصال در یک Context سراسری و نمایش Badge شمارنده تاییدیه‌های در انتظار روی تب `SECURITY`. |
| 2 | **تطابق سیستم با دنیای واقعی (Match Between System & Real World)** | اصطلاحات داخلی پیاده‌سازی نظیر `App Shell 9 • RAHC v2.5`، `fcntl.flock` و `OperationalPath.D2_FAST_MULTI` مستقیماً در لایه اول UI نمایش داده می‌شوند (`page.tsx:283`, `page.tsx:74`). | **P2 (Medium)** | تفکیک برچسب‌های عملیاتی سطح بالا برای اپراتور از جزئیات فنی قرارداد در پنل‌های بازشونده (Inspector). |
| 3 | **کنترل و آزادی کاربر (User Control and Freedom)** | در `ApprovalInterceptorModal.tsx:76` دکمه بستن (`✕`) فقط `setActiveModalRequest(null)` را اجرا می‌کند بدون اینکه راهی برای باز کردن مجدد درخواست معلق وجود داشته باشد. در `ChatConsole.tsx` امکان لغو (Cancel) دستور در حال اجرا یا پاک کردن تاریخچه چت وجود ندارد. | **P1 (High)** | افزودن کشوی «صف تاییدیه‌های معلق» در هدر و افزودن دکمه `Abort` برای دستورات در حال اجرا در چت. |
| 4 | **ثبات و استانداردها (Consistency and Standards)** | دو الگوی کاملاً متفاوت برای مودال‌ها استفاده شده است: `ApprovalInterceptorModal` از `rounded-xl` و پالت `amber-500` با فونت `font-sans` استفاده می‌کند، در حالی که مودال‌های `SentinelConsole.tsx:396` از `rounded-2xl` و `font-mono` استفاده می‌کنند. | **P2 (Medium)** | ایجاد کامپوننت پایه استاندارد `<Modal>` با رفتار یکسان برای کل سیستم. |
| 5 | **پیشگیری از خطا (Error Prevention)** | نقطه قوت: `ApprovalInterceptorModal.tsx:158` برای عملیات‌های بحرانی (`CRITICAL`, `terminal_exec`, `write_file`) چک‌باکس تایید آگاهانه اجباری دارد و `SentinelConsole.tsx` تغییر پروفایل شبکه را منوط به دیالوگ تایید می‌کند. نقطه ضعف: در `MemoryInjector.tsx` دکمه ارسال هنگام خطای شبکه خطا را در کنسول می‌بلعد و بازخورد بصری نمی‌دهد. | **P2 (Medium)** | افزودن مدیریت خطای صریح (Toast/Alert) در `MemoryInjector` و `MemoryConsole`. |
| 6 | **بازشناسی به جای یادآوری (Recognition Rather Than Recall)** | در `ChatInputBar.tsx:10-39` چهار سناریوی آماده (`PRESET_SCENARIOS`) ارائه شده که نقطه قوت محسوب می‌شود. اما در `OverviewDashboard.tsx` ایجنت‌های ثبت‌شده دکمه‌ای برای شروع تعامل یا مشاهده تسک‌هایشان ندارند. | **P2 (Medium)** | افزودن دکمه «ارسال دستور به این ایجنت» روی کارت‌های ایجنت در داشبورد. |
| 7 | **انعطاف‌پذیری و کارایی استفاده (Flexibility and Efficiency of Use)** | هیچ میانبر صفحه‌کلیدی (Keyboard Shortcut مانند `Cmd/Ctrl+K` برای پالت دستورات یا سوئیچ بین تب‌ها) پیاده‌سازی نشده است. | **P3 (Low)** | افزودن میانبرهای صفحه‌کلید برای ناوبری سریع بین نماها و فیلتر لاگ‌ها. |
| 8 | **طراحی زیباشناختی و مینیمال (Aesthetic and Minimalist Design)** | ستون سمت راست (`Hermes EventBus`) به‌صورت دائمی ۲۵٪ عرض صفحه (`w-80`) را اشغال کرده و رویدادهای خام JSON را بدون گروه‌بندی نمایش می‌دهد. | **P2 (Medium)** | قابلیت جمع کردن (Collapse) پنل EventBus سمت راست برای افزایش فضای کاری DAG و Chat. |
| 9 | **تشخیص، تحلیل و بازیابی از خطا (Error Recovery)** | در `ChatConsole.tsx:101` هنگام خطای شبکه پیام تشخیصی مفیدی نمایش داده می‌شود، اما دکمه «تلاش مجدد (Retry)» وجود ندارد. در `MemoryConsole.tsx:22` و `TaskGraphConsole.tsx:46` خطاهای API فقط با `console.error` ثبت می‌شوند و کاربر صفحه سفید یا لودینگ بی‌پایان می‌بیند. | **P1 (High)** | جایگزینی `console.error` با وضعیت خطای قابل مشاهده همراه با دکمه `Retry` در تمام ماژول‌ها. |
| 10 | **راهنما و مستندات (Help and Documentation)** | هیچ راهنمای درون‌برنامه‌ای (Tooltip یا راهنمای سطوح مسیریابی `D0–D3` و پروفایل‌های `Sentinel`) وجود ندارد. | **P3 (Low)** | افزودن Tooltipهای توضیحی مختصر برای مفاهیم تخصصی RAHC و Sentinel. |

### معماری اطلاعات و ارزیابی سفرهای کاربری (Core User Journeys)
- **ارتباط بین ماژول‌ها:** گراف `DAG` در `app/page.tsx` به خوبی ارتباط مفهومی `NexusGateway -> HermesCore -> RAHC -> PolicyGate -> Component Apps` را ترسیم می‌کند، اما این ارتباط در ناوبری عملیاتی بازتاب ندارد (برای مثال، کلیک روی گره `Second Brain RAG` یا `PolicyGate` در گراف هیچ لینکی به تب‌های مربوطه ندارد).
- **سفر کاربری ۳ (مدیریت تسک‌ها - Task Management):** وضعیت `PARTIAL / NOT VERIFIABLE`. امکان ایجاد تسک از طریق چت وجود دارد، اما لیست تسک‌های فعال/در صف، توقف/ادامه تسک و مشاهده خروجی‌ها در `TaskGraphConsole.tsx` به دلیل رندر نشدن این کامپوننت در UI در دسترس کاربر نیست.
- **سفر کاربری ۵ (عملیات مدل‌های هوش مصنوعی):** وضعیت `PARTIAL`. نام مدل سریع و عمیق در `OverviewDashboard` نمایش داده می‌شود، اما وضعیت سلامت سرویس Ollama، مدل‌های بارگذاری‌شده و تفکیک اجرای محلی در برابر ابری در UI دیده نمی‌شود.

---

## بخش ۵ — ارزیابی واکنش‌گرایی و دسترسی‌پذیری (Responsive & Accessibility Assessment)

### ارزیابی نقاط شکست (Viewport Audit)
- **Desktop (`1920×1080`) و Standard Laptop (`1440×900`):** چیدمان سه‌ستونه (`256px` سایدبار چپ + فضای مرکزی + `320px` سایدبار راست) بدون اسکرول افقی نمایش داده می‌شود.
- **Compact Laptop (`1280×800`):** عرض باقی‌مانده برای بخش مرکزی حدود `670px` است که باعث فشردگی شدید کارت‌های ۴ستونه `OverviewDashboard` و جداول `SentinelConsole` می‌شود.
- **Tablet (`768×1024`) و Mobile (`390×844`):** **بحرانی (`P1`)** — در `app/page.tsx:266` کلاس `flex h-screen w-screen overflow-hidden` بدون هیچ `flex-col` یا کلاس مخفی‌سازی روی `<aside>` اعمال شده است. مجموع عرض دو سایدبار (`256px + 320px = 576px`) در موبایل (`390px`) از کل عرض صفحه بیشتر است و محتوای مرکزی را به صفر می‌رساند.

### ممیزی دسترسی‌پذیری (WCAG 2.2 Level AA)
1. **مدیریت فوکوس و معناشناسی مودال‌ها (`Confirmed - P1`):**
   - کامپوننت‌های `ApprovalInterceptorModal.tsx:53` و سه مودال داخل `SentinelConsole.tsx:396, 449, 478` فاقد `role="dialog"`، `aria-modal="true"`، `aria-labelledby`، تله فوکوس (Focus Trap) و بسته شدن با کلید `Escape` هستند.
2. **برچسب‌گذاری فرم‌ها (`Confirmed - P2`):**
   - فیلدهای ورودی در `ChatInputBar.tsx:66`، `MemoryInjector.tsx:41-55`، `MemoryConsole.tsx:86` و `SentinelConsole.tsx:332-343` فاقد عنصر `<label>` یا ویژگی `aria-label` هستند و صرفاً به `placeholder` متکی‌اند.
3. **حساسیت به حرکت (`Confirmed - P2`):**
   - انیمیشن‌های مداوم `animate-ping` و `animate-pulse` در `page.tsx:277`، `OverviewDashboard.tsx:182` و `ApprovalInterceptorModal.tsx:59` فاقد کلاس `motion-reduce:animate-none` هستند.
4. **تست با صفحه‌خوان (`Requires Assistive-Technology Testing`):** نیازمند بررسی با NVDA/VoiceOver پس از اصلاح معناشناسی ARIA.

---

## بخش ۶ — ارزیابی سیستم طراحی (Design System Assessment)

- **طبقه‌بندی فعلی:** **ترکیبی از استایل‌های تکراری بدون توکن‌های طراحی متمرکز (Ad-hoc Tailwind Styling without Design Tokens)**.
- **توکن‌های موجود:** تنها دو متغیر `--background` و `--foreground` در `globals.css:3-19` تعریف شده‌اند که عملاً توسط کلاس‌های هاردکدشده در کامپوننت‌ها (`bg-[#05070B]`, `bg-[#060911]`, `bg-[#0A0E17]`, `bg-[#0B101B]`, `bg-[#0D1322]`, `bg-slate-950`) نادیده گرفته می‌شوند.
- **نبود کامپوننت‌های پایه (Primitives):** هیچ کتابخانه یا لایه پایه UI (`Button`, `Card`, `Badge`, `Modal`, `Input`, `StatusIndicator`) وجود ندارد و استایل دکمه‌ها و کارت‌ها در هر فایل به‌صورت دستی با ترکیب‌های متفاوت کلاس‌های Tailwind تکرار شده است.

---

## بخش ۷ — ارزیابی مهندسی فرانت‌اند (Frontend Engineering Assessment)

1. **معماری کامپوننت‌ها و اندازه فایل‌ها:**
   - فایل `app/page.tsx` با ۴۹۷ خط کد، مسئولیت‌های متعددی (App Shell، ناوبری، گراف ایستا، مدیریت اتصال WebSocket، نگهداری داده‌های اولیه منسوخ) را به‌طور هم‌زمان بر عهده دارد.
2. **مدیریت وضعیت و ارتباط با API:**
   - **ناهمگونی لایه ارتباطی:** سرویس‌های `nomadApi.ts` و `permissionsApi.ts` به درستی از مسیرهای Next.js BFF (`/api/nomad/*` و `/api/permissions/*`) استفاده می‌کنند، اما `chatApi.ts`، `overviewApi.ts`، `memoryApi.ts`، `dagApi.ts` و `securityApi.ts` مستقیماً به `http://127.0.0.1:8000` متصل می‌شوند.
   - **افشای کلید پیش‌فرض سمت کلاینت (`P0`):** در `services/securityApi.ts:4` و `app/hooks/useAzark.ts:20` مقدار کلید امنیتی `'azark-dev-admin-key-2026'` به‌عنوان fallback در کد سمت کلاینت هاردکد شده که در باندل مرورگر قابل استخراج است.
   - **عدم ایمنی در برابر مقادیر تهی (`Null-safety`):** در `OverviewDashboard.tsx:273, 281, 319` متدهای `.length` و `.map()` مستقیماً روی `data?.agents` و `data?.tools` فراخوانی شده‌اند که در صورت بازگشت پاسخ ناقص از API منجر به کرش صفحه (`TypeError`) می‌شوند.
3. **پوشش تست:** `0%` — هیچ فایل تست واحد (`*.test.tsx`) یا تست E2E درون `frontend/azark_frontend` وجود ندارد.

---

## بخش ۸ — ارزیابی تجربه کاربری Local-first و آفلاین (Local-first & Offline UX)

- **نقاط قوت مشاهده‌شده:**
  - تعریف فونت‌های سیستم بدون وابستگی به CDN خارجی در `app/layout.tsx:16-18`.
  - وجود مکانیسم Fallback به Polling در `OverviewDashboard.tsx` و `SentinelConsole.tsx` هنگام قطع شدن WebSocket.
  - پیاده‌سازی زیرساخت `NomadVault` (Kiwix + Qdrant) در لایه سرویس و BFF.
- **شکاف‌های بحرانی:**
  - **نبود نشانگر وضعیت شبکه و حالت آفلاین سراسری:** رابط کاربری هیچ تشخیصی برای قطع شبکه (`navigator.onLine`) یا تفکیک بین «قطع شدن بک‌اند محلی (`:8000`)» و «عدم دسترسی به اینترنت» ارائه نمی‌دهد.
  - **عدم دسترسی کاربر به جستجوی آفلاین:** کامپوننت `NomadVault.tsx` در `MemoryConsole.tsx` یا `page.tsx` متصل نشده است.
  - **از دست رفتن تاریخچه گفتگو هنگام رفرش:** پیام‌های `ChatConsole.tsx` فقط در `useState` نگهداری می‌شوند و در `localStorage` یا IndexedDB ذخیره نمی‌گردند؛ با هر بار بازخوانی صفحه، کل تاریخچه تعامل اپراتور پاک می‌شود.

---

## بخش ۹ — فهرست کامل و اولویت‌بندی‌شده مشکلات (Complete Issue Register)

### `UX-001` | شدت: `P0 (Critical)` | امنیت و معماری API
- **بخش / مسیر:** `/` (`services/securityApi.ts:4`, `app/hooks/useAzark.ts:20`)
- **شرح مشکل:** هاردکد شدن کلید احراز هویت `azark-dev-admin-key-2026` در کد سمت کلاینت (`NEXT_PUBLIC_*` fallback) و ارسال مستقیم درخواست‌های مدیریتی از مرورگر به پورت `8000` بدون عبور از Next.js BFF.
- **راه‌حل پیشنهادی:** انتقال تمام فراخوانی‌های `securityApi`، `chatApi`، `overviewApi`، `memoryApi` و `dagApi` به مسیرهای Next.js Route Handlers (`/api/*`) مشابه الگوی `AG10-02-B` و حذف کامل کلیدها از کد سمت کلاینت.

### `UX-002` | شدت: `P1 (High)` | ماژول‌های قطع‌شده (Orphaned Functionality)
- **بخش / مسیر:** `/` (`app/page.tsx:390-439`, `components/dag/TaskGraphConsole.tsx`, `components/memory/NomadVault.tsx`)
- **شرح مشکل:** کامپوننت‌های `TaskGraphConsole` (گراف زنده تسک‌های DAG) و `NomadVault` (مخزن جستجوی آفلاین) پیاده‌سازی شده‌اند اما در درخت رابط کاربری رندر نمی‌شوند.
- **راه‌حل پیشنهادی:** ادغام `TaskGraphConsole` در تب `DAG` (با امکان جابه‌جایی بین «معماری سیستم» و «گراف اجرای زنده») و افزودن تب فرعی `Nomad Vault` در `MemoryConsole.tsx`.

### `UX-003` | شدت: `P1 (High)` | همگام‌سازی بلادرنگ (WebSocket)
- **بخش / مسیر:** کل اپلیکیشن (`app/page.tsx`, `useApprovalInterceptor.ts`, `OverviewDashboard.tsx`, `ChatConsole.tsx`, `SentinelConsole.tsx`)
- **شرح مشکل:** باز شدن هم‌زمان ۴ تا ۵ اتصال WebSocket مجزا به `/ws/stream` و ناهماهنگی در ساختار پیام‌های دریافتی (`type` در برابر `eventType`).
- **راه‌حل پیشنهادی:** ایجاد یک `AzarkStreamProvider` مرکزی در سطح ریشه اپلیکیشن برای مدیریت یک اتصال WebSocket واحد و توزیع رویدادها بین تمام ماژول‌ها.

### `UX-004` | شدت: `P1 (High)` | کنترل انسانی (Human-in-the-Loop)
- **بخش / مسیر:** `/` (`app/page.tsx:166`, `components/security/ApprovalInterceptorModal.tsx:76`)
- **شرح مشکل:** درخواست‌های تایید در انتظار (`pendingRequests`) در نوار ناوبری نمایش داده نمی‌شوند و در صورت بستن مودال با دکمه `✕`، هیچ راهی برای بازگشایی درخواست معلق وجود ندارد.
- **راه‌حل پیشنهادی:** نمایش Badge عددی چشمک‌زن روی تب `SECURITY` و هدر بالا به همراه پنل بازشونده «درخواست‌های در انتظار تایید».

### `UX-005` | شدت: `P1 (High)` | واکنش‌گرایی (Responsive Design)
- **بخش / مسیر:** `/` (`app/page.tsx:266-491`)
- **شرح مشکل:** سایدبارهای ثابت `w-64` و `w-80` در نمایشگرهای تبلت (`768×1024`) و موبایل (`390×844`) کل عرض صفحه را اشغال کرده و محتوای مرکزی را غیرقابل مشاهده می‌کنند.
- **راه‌حل پیشنهادی:** تبدیل سایدبار چپ و پنل EventBus راست به Drawerهای جمع‌شونده در عرض‌های زیر `1280px`.

### `UX-006` | شدت: `P1 (High)` | تله‌متری صادقانه و معیار ۱۰ ثانیه‌ای
- **بخش / مسیر:** `/` (`app/page.tsx:315-333`, `components/overview/OverviewDashboard.tsx`)
- **شرح مشکل:** نمایش مقدار جعلی و هاردکدشده `1920 / 4096 MiB` برای VRAM در سایدبار و نبود نشانگرهای تسک‌های فعال/در صف و خطاهای بحرانی در داشبورد.
- **راه‌حل پیشنهادی:** اتصال بخش VRAM سایدبار به داده‌های واقعی `/api/v1/overview` (یا نمایش وضعیت `UNAVAILABLE` در صورت نبود GPU) و افزودن کارت خلاصه تسک‌ها و خطاها در `OverviewDashboard`.

### `UX-007` | شدت: `P1 (High)` | مدیریت خطا و پایداری رندر
- **بخش / مسیر:** `OverviewDashboard.tsx:273`, `MemoryConsole.tsx:22`, `TaskGraphConsole.tsx:46`
- **شرح مشکل:** فراخوانی مستقیم `.length` و `.map()` بدون Optional Chaining روی آرایه‌های پاسخ API در `OverviewDashboard` و بلعیده شدن خطاهای شبکه با `console.error` در `MemoryConsole` و `TaskGraphConsole`.
- **راه‌حل پیشنهادی:** افزودن محافظ `(data?.agents ?? [])` و نمایش بنرهای خطای استاندارد همراه با دکمه `Retry`.

### `UX-008` | شدت: `P2 (Medium)` | دسترسی‌پذیری (WCAG 2.2 AA)
- **بخش / مسیر:** `ApprovalInterceptorModal.tsx`, `SentinelConsole.tsx`, `ChatInputBar.tsx`, `MemoryInjector.tsx`
- **شرح مشکل:** نبود ویژگی‌های `role="dialog"`، `aria-modal="true"`، تله فوکوس، پشتیبانی از کلید `Escape` در مودال‌ها و نبود `aria-label` برای ورودی‌های فرم.
- **راه‌حل پیشنهادی:** پیاده‌سازی الگوی استاندارد WAI-ARIA Dialog و افزودن برچسب‌های دسترس‌پذیر برای تمامی ورودی‌ها.

### `UX-009` | شدت: `P2 (Medium)` | تایپوگرافی و سیستم طراحی
- **بخش / مسیر:** `app/globals.css:23`, `app/layout.tsx:17`
- **شرح مشکل:** قانون `font-family: Arial, Helvetica, sans-serif;` در `globals.css` متغیر فونت سیستم تعریف‌شده در `layout.tsx` را خنثی کرده و پالت‌های رنگی بدون توکن‌های CSS در فایل‌ها تکرار شده‌اند.
- **راه‌حل پیشنهادی:** اصلاح `globals.css` برای اتصال به `var(--font-geist-sans)` و تعریف متغیرهای سطح و رنگ (`--surface-1` تا `--surface-3`) در `@theme`.

### `UX-010` | شدت: `P2 (Medium)` | تجربه کاربری گفتگو (Chat UX)
- **بخش / مسیر:** `components/chat/ChatConsole.tsx:86`, `components/chat/ChatMessageList.tsx`
- **شرح مشکل:** عدم اسکرول خودکار به آخرین پیام هنگام دریافت پاسخ و تشخیص مصنوعی مسیر (`route`) بر اساس جستجوی رشته `--kernel` در متن ورودی کاربر به‌جای خواندن مسیر واقعی از پاسخ بک‌اند.
- **راه‌حل پیشنهادی:** افزودن `useEffect` با `scrollIntoView` روی `ChatMessageList` و دریافت مسیر واقعی اجرای RAHC از پاسخ API.

---

## بخش ۱۰ — داشبورد امتیازدهی (Scoring Dashboard)

| بُعد ارزیابی (Dimension) | وزن (Weight) | امتیاز (`0-5`) | امتیاز وزنی | وضعیت شواهد | خلاصه ارزیابی |
|---|---|---|---|---|---|
| **Core UX & Task Completion** | `20%` | `2.5` | `10.0%` | `VERIFIED` | چت و کنترل امنیتی کار می‌کنند، اما DAG زنده و جستجوی آفلاین قطع هستند و معیار ۱۰ ثانیه‌ای کامل نیست. |
| **Information Architecture & Navigation** | `12%` | `2.5` | `6.0%` | `VERIFIED` | تفکیک ۵ ماژول منطقی است، اما عدم اتصال تب‌ها به URL، نام‌گذاری متناقض و پنهان ماندن صف تاییدیه‌ها وجود دارد. |
| **Visual Design & Hierarchy** | `12%` | `3.0` | `7.2%` | `PARTIALLY VERIFIED` | پالت تیره و کنتراست کلی خوب است، اما انیمیشن‌های `ping` اضافی و فونت Arial سلسله‌مراتب را تضعیف کرده‌اند. |
| **Design System & Consistency** | `10%` | `2.0` | `4.0%` | `VERIFIED` | فقدان توکن‌های سطح و کامپوننت‌های پایه؛ تکرار کلاس‌های Tailwind با شعاع گوشه و تایپوگرافی متفاوت. |
| **Responsive Experience** | `10%` | `1.5` | `3.0%` | `VERIFIED` | شکست کامل چیدمان در تبلت (`768px`) و موبایل (`390px`) به دلیل سایدبارهای با عرض ثابت `576px`. |
| **Accessibility (WCAG 2.2 AA)** | `12%` | `2.0` | `4.8%` | `PARTIALLY VERIFIED` | نبود `role="dialog"`، تله فوکوس، پشتیبانی از `Escape` و `prefers-reduced-motion`. |
| **Interaction & UI State Coverage** | `10%` | `2.5` | `5.0%` | `VERIFIED` | وضعیت‌های Loading و Empty در برخی بخش‌ها هست، اما وضعیت‌های Error و Offline در ماژول‌های حافظه و DAG نادیده گرفته شده‌اند. |
| **Local-first & Recovery UX** | `8%` | `2.5` | `4.0%` | `VERIFIED` | فونت‌های آفلاین و Polling Fallback وجود دارد، اما NomadVault متصل نیست و تاریخچه چت ذخیره نمی‌شود. |
| **Frontend Maintainability** | `6%` | `3.0` | `3.6%` | `VERIFIED` | تایپ‌های TypeScript تمیز هستند، اما کدهای مرده در `page.tsx`، نبود تست و تعدد اتصال‌های WS وجود دارد. |
| **مجموع کل (Total)** | **`100%`** | **`2.38 / 5`** | **`47.6%`** | — | **عملکردی اما نیازمند یکپارچه‌سازی ساختاری و مقاوم‌سازی UX پیش از توسعه ماژول‌های جدید** |

---

## بخش ۱۱ — نقشه راه بهبود (Improvement Roadmap)

### اولویت A — بهبودهای حیاتی (Critical Improvements — پیش از افزودن هر قابلیت جدید)
1. **یکپارچه‌سازی امنیت و لایه BFF (`UX-001`)**
   - **هدف:** حذف کامل کلیدهای API از باندل مرورگر و یکدست‌سازی ارتباط با بک‌اند.
   - **اقدام:** انتقال `securityApi`، `chatApi`، `overviewApi`، `memoryApi` و `dagApi` به مسیرهای `/api/*` سمت سرور Next.js.
   - **معیار پذیرش (Acceptance Criteria):** هیچ رشته کلید امنیتی یا آدرس مستقیم `:8000` در کدهای سمت کلاینت (`components/` و `services/`) وجود نداشته باشد.
2. **تجمیع اتصال WebSocket و نشانگر تاییدیه‌های انسانی (`UX-003`, `UX-004`)**
   - **هدف:** حذف اتصال‌های تکراری سوکت و تضمین دیدپذیری دائمی درخواست‌های نیازمند تایید اپراتور.
   - **اقدام:** ایجاد `AzarkStreamContext` واحد و افزودن نشانگر تعداد `pendingRequests` در هدر و سایدبار با قابلیت بازگشایی مجدد مودال.
   - **معیار پذیرش:** در تب Network مرورگر تنها یک اتصال فعال `/ws/stream` برقرار باشد و بستن مودال تایید، دسترسی به صف تاییدیه‌ها را از بین نبرد.
3. **اتصال ماژول‌های یتیم و حذف تله‌متری جعلی (`UX-002`, `UX-006`)**
   - **هدف:** تحقق اصل «تله‌متری صادقانه» و فعال‌سازی قابلیت‌های پیاده‌سازی‌شده `TaskGraphConsole` و `NomadVault`.
   - **اقدام:** جایگزینی VRAM ایستا در سایدبار با داده زنده و متصل کردن `TaskGraphConsole` و `NomadVault` به رابط کاربری.
   - **معیار پذیرش:** کاربر بتواند گراف زنده تسک‌ها و جستجوی آفلاین NomadVault را از رابط کاربری اجرا کند و هیچ عدد هاردکدشده‌ای به عنوان تله‌متری نمایش داده نشود.

### اولویت B — بهبودهای ساختاری (Structural Improvements)
1. **بازآرایی واکنش‌گرا و ناوبری مبتنی بر URL (`UX-005`)**
   - **هدف:** قابل استفاده کردن Command Center در لپ‌تاپ‌های کوچک (`1280px`)، تبلت (`768px`) و موبایل (`390px`) و پشتیبانی از دکمه Back مرورگر.
   - **اقدام:** تبدیل سایدبارهای چپ و راست به Drawerهای جمع‌شونده در صفحات زیر `1280px` و همگام‌سازی تب فعال با Query Param (`?view=overview|chat|dag|memory|security`).
2. **ایجاد هسته Design System و اصلاح تایپوگرافی (`UX-009`)**
   - **هدف:** یکدست‌سازی زبان بصری در تمامی ماژول‌ها.
   - **اقدام:** اصلاح قانون `font-family` در `globals.css`، تعریف توکن‌های سطح (`surface-base`, `surface-elevated`, `border-subtle`) و ساخت کامپوننت‌های پایه `Modal`, `StatusBadge`, `ErrorBanner` و `EmptyState`.
3. **ارتقای دسترسی‌پذیری به استاندارد WCAG 2.2 AA (`UX-008`)**
   - **هدف:** پشتیبانی کامل از ناوبری صفحه‌کلید و صفحه‌خوان‌ها.
   - **اقدام:** افزودن `role="dialog"`، تله فوکوس و مدیریت کلید `Escape` برای مودال‌ها و افزودن `aria-label` به تمامی کنترل‌های ورودی.

### اولویت C — تعالی محصول (Product Excellence)
1. **ارتقای معیار ۱۰ ثانیه‌ای Command Center (`North Star UX`)**
   - افزودن نوار خلاصه وضعیت عملیاتی در بالای `OverviewDashboard` شامل: تعداد تسک‌های در حال اجرا/در صف، وضعیت سلامت سرویس‌های محلی (Ollama, Qdrant, Neo4j, PostgreSQL) و آخرین خطای بحرانی سیستم.
2. **پالت دستورات سریع (`Command Palette — Ctrl/Cmd + K`) و ماندگاری نشست چت**
   - افزودن پالت دستورات برای جابه‌جایی سریع بین نماها، اجرای سناریوهای RAHC و ذخیره تاریخچه پیام‌های `ChatConsole` در `localStorage` همراه با دکمه `Export / Clear`.

---

## بخش ۱۲ — جهت‌گیری طراحی پیشنهادی آینده (Recommended Future Design Direction)

برای حرکت از نمونه اولیه فعلی به سمت محصول نهایی **AZARK OS** با هویت **Calm Futuristic Intelligence**:
1. **آنچه باید حفظ شود:** پالت تیره با کنتراست کنترل‌شده (`#05070B` تا `#0A0E17`)، تفکیک رنگ‌های معنایی (فیروزه‌ای برای جریان داده و هوش، زمردی برای سلامت و تایید، کهربایی برای هشدار و انتظار، رز برای محدودیت و ایزوله‌سازی)، و نمایش شفاف جزئیات فنی (مانند `Action Fingerprint` و مسیرهای `D0–D3`).
2. **آنچه باید ساده‌سازی شود:** کاهش نویز بصری ناشی از انیمیشن‌های `animate-ping` دائمی و نمایش هم‌زمان رویدادهای خام JSON در ستون راست؛ پنل EventBus باید به‌صورت پیش‌فرض در صفحات کوچک بسته باشد و رویدادها را بر اساس `trace_id` یا نوع رویداد گروه‌بندی کند.
3. **آنچه باید بازطراحی شود:** چیدمان ثابت `AppShell9Studio` به یک پوسته انعطاف‌پذیر (Adaptive Shell) با نوار وضعیت سراسری واحد (نمایش وضعیت اتصال محلی، وضعیت آفلاین/آنلاین، وضعیت GPU Lease و شمارنده تاییدیه‌ها) تبدیل شود تا تمامی ماژول‌ها از یک منبع حقیقت واحد (Single Source of Truth) تغذیه کنند.
