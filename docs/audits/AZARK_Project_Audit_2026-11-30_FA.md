# گزارش جامع ممیزی فنی AZARK OS

**وضعیت Snapshot مبنا: ۳۰ نوامبر ۲۰۲۶**  
**نام آرشیو بررسی‌شده:** `AZARK_FULL_BACKUP_20261130_133126(1).zip`  
**دامنه بررسی:** کد، پیکربندی، مستندات، آزمون‌ها و ساختار موجود در ZIP  
**نوع ممیزی:** بررسی ایستای معماری، امنیت، حاکمیت، عملیات، داده، رابط‌ها و شواهد تاریخی  
**وضعیت اجرا:** هیچ سرویس، تست، مدل یا کانتینری برای این گزارش اجرا نشده است.

---

## ۰. خلاصه مدیریتی

AZARK OS در این Snapshot یک پروژه واقعی و چندلایه‌ی نرم‌افزاری است؛ نه صرفاً یک رابط چت یا مجموعه‌ای از اسکریپت‌های متصل به مدل زبانی. هسته بک‌اند آن شامل یک Composition Root مبتنی بر FastAPI، درگاه Nexus، لایه Hermes، ثبت عامل‌ها و ابزارها، مدل‌روتر، موتور حافظه، سامانه PolicyGate، زمینه اجرای مورد اعتماد، چند مسیر MCP، ابزارهای کدنویسی و اپراتور، مسیرهای تحقیق داده و یک لایه سخت‌افزار محلی است. در کنار آن، یک رابط وب Next.js/React و یک پروژه موبایل React Native نیز وجود دارد.

با این حال، «وجود اجزا» با «یکپارچگی عملیاتی کامل» برابر نیست. در Snapshot فعلی چند مسیر موازی برای نوشتن فایل یا کنترل سخت‌افزار وجود دارد که مرز نهایی اختیار آن‌ها با مسیر استاندارد Tool Engine یکسان نیست. اتصال Docker به حافظه پایدار با پیش‌فرض کد هم‌راستا نیست. احراز هویت API از نظر fail-closed بودن پایه‌های مناسبی دارد، اما هویت مستقل بنیان‌گذار، مرز مالکیت چندشرکتی و قفل غیرقابل‌دورزدن انتشار هسته مرکزی در کد پیدا نشد. اپ موبایل بیشتر یک نمونه اولیه چت محلی است تا کنترل‌گر موبایل کل سیستم. زیرساخت کنترل صنعتی، رباتیک، انرژی و کشاورزی هوشمند نیز در این آرشیو به‌عنوان محصول عملیاتی قابل اثبات نیست.

### حکم فنی

| حوزه | وضعیت در Snapshot | ارزیابی |
|---|---|---|
| بک‌اند و API | کد قابل توجه و چندین Router و زیرسامانه | پیاده‌سازی‌شده؛ اجرای زنده بازآزمایی نشده |
| Nexus / Hermes / Agent Runtime | اجزای واقعی و اتصال در Gateway | عمدتاً پیاده‌سازی‌شده؛ مرز Kernel/Nexus مبهم |
| مدل‌ها و مسیردهی | AirLLM و Ollama و RAHC Router | پیاده‌سازی‌شده؛ پایداری مسیر منابع نیازمند اصلاح |
| حافظه چندنوعی | Episodic / Semantic / Graph و Resolver | کد موجود؛ پایداری واقعی به تنظیمات وابسته و پیش‌فرض فعلی in-memory است |
| امنیت و تأیید | RBAC، PolicyGate، Grant و Tool Contract | پایه خوب؛ مسیرهای دورزننده و فقدان Founder Gate بحرانی‌اند |
| خودمهندسی | Mission Runner با تولید Patch، تست و Rollback | قابلیت محدود و واقعی در کد؛ اعمال Grant ناقص است |
| رابط وب | Next.js، React، BFF و داشبورد | پیاده‌سازی‌شده؛ ادعاهای Build تاریخی‌اند و بازاجرا نشده‌اند |
| موبایل | React Native و llama.rn | نمونه اولیه محلی؛ مدل در آرشیو نیست و اتصال به Core اثبات نشده |
| سخت‌افزار | Rust hwctl و Python bridge | ابزار کنترل میزبان در کد؛ باینری ساخته‌شده/کنترل صنعتی اثبات نشده |
| MCP | سرور و آداپتر با Egress/Policy | کد و پیکربندی حاضر؛ زنده بودن همه سرورها اثبات نشده |
| چندشرکتی/صنعتی | جداسازی سازمانی و عملیات فیزیکی | چشم‌انداز آینده؛ در این Snapshot قابل اثبات نیست |

### سه اولویت پیش از افزایش خودمختاری

1. **قفل مالکانه هسته مرکزی:** انتشار، جایگزینی، ارتقا یا Rollback هسته باید به یک تأیید مستقل و قابل‌ممیزی از هویت بنیان‌گذار متصل شود. این الزام، بنا بر تصمیم مالک پروژه، یک قید محصولی است؛ اما در کد این Snapshot، سازوکار اختصاصی آن پیدا نشد.
2. **یکپارچه‌سازی مرز اختیار:** هر تغییر فایل، اجرای ابزار، کنترل سخت‌افزار و عملیات MCP باید از یک نقطه‌ی اجرای مورد اعتماد با Grant دقیق، یک‌بارمصرف و قابل‌مصرف عبور کند. Mission Runner، Codebase Edit و Hardware Apply اکنون مسیرهای هم‌سطح و یکسانی ندارند.
3. **اصلاح راه‌اندازی و ماندگاری داده:** Compose فعلی با الزام‌های Auth بک‌اند و پیش‌فرض حافظه هم‌راستا نیست؛ راه‌انداز محلی هم می‌تواند پردازه‌های نامرتبط را از روی شماره پورت متوقف کند. این دو مورد باید پیش از استفاده روزانه یا عرضه بیرونی اصلاح شوند.

---

## ۱. دامنه، روش و سطح اطمینان

### ۱.۱ منبع اصلی

مبنای این گزارش فقط ZIP ارسالی در همین گفتگو است. آرشیو با موفقیت خوانده شده، آزمون CRC آن خطا نداده و مسیرهای داخل آن از نظر خروج از ریشه استخراج بررسی شده‌اند. پوشه `.git` در آرشیو وجود ندارد.

- SHA-256 آرشیو: `0a1ea44f8f44e5ad674491ba081fa631fe1cc42fa818f88d975617f6ec3c386f`
- تعداد فایل‌های عضو آرشیو: ۶۷۲
- حجم محتوای بازشده: ۴٬۳۶۳٬۸۷۴ بایت
- حجم فشرده آرشیو: حدود ۱٫۲۶ مگابایت
- خطای CRC: مشاهده نشد
- پوشه Git: وجود ندارد

### ۱.۲ روش بررسی

بررسی در چند سطح انجام شده است:

1. موجودی‌گیری کل فایل‌ها، پسوندها و شاخه‌های اصلی.
2. تحلیل ایستای ۳۶۴ فایل Python با AST؛ در این بررسی هیچ خطای Parse مشاهده نشد.
3. خواندن نقاط اتصال اصلی API، Gateway، Nexus، امنیت، حافظه، مدل‌روتر، Mission Runner، مسیرهای سخت‌افزار، MCP، فرانت‌اند، موبایل و استقرار.
4. شمارش فایل‌های آزمون و توابع با نام `test_*`.
5. بررسی فایل‌های وابستگی، Compose، Dockerfile، اسکریپت‌های راه‌اندازی و CI.
6. مقایسه کد با گزارش‌های تحویل و وضعیت تاریخی ذخیره‌شده در `docs/`.

### ۱.۳ برچسب‌های شواهد

در سراسر گزارش، این برچسب‌ها به‌کار می‌روند:

- **CODE-VERIFIED:** وجود رفتار یا ساختار در کد منبع بررسی شده است؛ این برچسب به معنای اجرای موفق آن نیست.
- **CONFIG-VERIFIED:** تنظیم یا پیکربندی در فایل موجود است؛ فعال بودن آن در محیط واقعی لزوماً ثابت نیست.
- **DOC-REPORTED:** یک گزارش داخلی پروژه ادعای اجرای موفق یا نتیجه‌ای را ثبت کرده است؛ در این ممیزی دوباره اجرا نشده است.
- **STATIC-COUNT:** شمارش خودکار روی Snapshot؛ نه معیار کیفیت یا پوشش معنایی.
- **NOT-VERIFIED:** برای نتیجه‌گیری به محیط زنده، فایل‌های غایب، تاریخچه Git یا اجرای واقعی نیاز است.
- **ANALYSIS:** نتیجه تحلیلی حاصل از ترکیب شواهد فوق.

### ۱.۴ محدودیت‌های مهم

این گزارش ممیزی ایستا است. در این نوبت موارد زیر انجام نشده‌اند:

- `pytest`، `npm install`، `npm run build`، `tsc`، `cargo test` یا `cargo clippy` اجرا نشده‌اند.
- Docker Compose، PostgreSQL، Redis، Qdrant، Neo4j، Ollama، AirLLM یا MCP Serverها بالا نیامده‌اند.
- مدل زبانی یا فایل وزن GGUF بارگذاری نشده است.
- اپ موبایل روی Android یا iOS ساخته یا اجرا نشده است.
- هیچ درخواست API، عملیات واقعی سخت‌افزاری، شبکه یا Egress آزمایش نشده است.
- تاریخچه Commit، Branch، Tag، Remote یا منشأ فایل‌ها قابل راستی‌آزمایی نیست.
- وضعیت جاری VPS، لپ‌تاپ یا محیط تولید از روی این ZIP قابل تشخیص نیست.

بنابراین این سند وضعیت **Snapshot مورخ ۳۰ نوامبر ۲۰۲۶** را بیان می‌کند، نه گواهی سلامت یا امنیت محیط زنده.

---

## ۲. موجودی و ترکیب پروژه

### ۲.۱ توزیع فایل‌ها

| دسته | تعداد |
|---|---:|
| Python | ۳۶۴ |
| TypeScript | ۹۰ |
| Markdown | ۸۰ |
| TSX | ۵۰ |
| JSON | ۱۴ |
| Rust | ۷ |
| JavaScript | ۶ |
| Shell | ۴ |
| سایر قالب‌ها و فایل‌های پیکربندی | ۵۷ |
| **جمع** | **۶۷۲** |

### ۲.۲ توزیع بر اساس بخش اصلی

| بخش | تعداد فایل |
|---|---:|
| Backend | ۴۲۰ |
| Frontend | ۱۵۱ |
| Haven Mobile | ۴۲ |
| Docs | ۳۷ |
| Infrastructure | ۱۱ |
| Scripts | ۵ |
| Deploy | ۳ |
| فایل‌های ریشه و موارد دیگر | ۳ |

### ۲.۳ اجزای اصلی

```text
AZARK/
├── backend/azark_backend/
│   ├── api/
│   ├── core/
│   ├── nexus/
│   ├── plugins/
│   ├── research/
│   ├── native/
│   ├── tests/
│   ├── docker-compose.yml
│   ├── Dockerfile
│   ├── requirements.txt
│   └── azark_ci_push.sh
├── frontend/azark_frontend/
├── haven_mobile/
├── infrastructure/
├── deploy/systemd/
├── scripts/
├── docs/
└── run_azark.sh
```

### ۲.۴ شاخص‌های ایستای آزمون و API

- ۱۱۳ فایل با الگوی `test_*.py` پیدا شد.
- ۴۰۱ تابع با نام `test_*` به‌صورت ایستا شمارش شد.
- توزیع توابع: API=72، Core=180، Integration=54، Security=86، Hermes=4؛ گروه Research دو فایل آزمون دارد اما تابعی با نام `test_*` در شمارش ساده پیدا نشد.
- ۹۶ دکوراتور مسیر در فایل‌های API دیده شد: ۴۶ GET، ۴۵ POST، سه WebSocket و دو DELETE.
- تمام ۳۶۴ فایل Python از نظر Parse شدن AST بررسی شدند؛ خطای Parse صفر بود.

این اعداد **شمارش ساختاری** هستند. تعداد تست‌ها، صحت تست، پوشش کد، Pass Rate یا سازگاری اجرایی از آن‌ها نتیجه نمی‌شود.

---

## ۳. معماری کلان فعلی

### ۳.۱ مسیر Composition در زمان شروع بک‌اند

نقطه ورود اصلی در `backend/azark_backend/api/server.py` است. این فایل در Startup:

1. `.env` را از Current Working Directory بارگذاری می‌کند.
2. پیکربندی چهار اعتبارنامه Auth را اعتبارسنجی می‌کند.
3. یک `NexusGateway` می‌سازد.
4. مقداردهی اولیه حافظه را تلاش می‌کند؛ در صورت شکست، با Warning در حالت Degraded ادامه می‌دهد.
5. Event Bus را به WebSocket Manager متصل می‌کند.
6. Gateway را در `app.state.nexus` قرار می‌دهد.
7. تلاش می‌کند Audit Storeها و Task Journal را به PostgreSQL متصل کند؛ در شکست، Fallback حافظه‌ای را حفظ می‌کند.
8. Routerهای API را Mount می‌کند.

**نکته معماری:** `AzarkKernel` در `core/kernel.py` وجود دارد، اما جست‌وجوی ایستا در Snapshot، ساخت نمونه آن را در مسیر اصلی Startup نشان نداد؛ محل استفاده قابل مشاهده آن عمدتاً تست‌هاست. بنابراین در وضعیت کنونی، `server.py` مستقیماً `NexusGateway` را Composition Root اجرایی می‌کند. مستندات هدف که ترتیب Kernel → Nexus → Hermes را توصیف می‌کنند، به‌تنهایی اثبات نمی‌کنند که Kernel در Startup واقعی مرکز فرماندهی است.

### ۳.۲ نمای ساده مسیر درخواست

**مسیر مرجع درخواست:** Web UI / CLI / MCP / WebSocket → مرز FastAPI و Auth/Role/Origin → `NexusGateway` → `Hermes` و `AgentRegistry` و `EventBus` → `ModelRouter` و Planner → `AsyncExecutionEngine` → `ToolRegistry` → Tool Contract / Risk / Policy → `TrustedExecutionContext` → ابزار واقعی → نتیجه، Event و Audit.

این توالی مسیر مرجع معماری را نشان می‌دهد. همه مسیرهای تغییر وضعیت در کد از یک مسیر واحد عبور نمی‌کنند؛ شکاف‌های موازی در بخش امنیت توضیح داده شده‌اند.

### ۳.۳ Nexus و Hermes

`NexusGateway` نقطه تجمع اصلی زیرساخت‌های اجرایی است. در آن، اجزای زیر ساخته یا ثبت می‌شوند:

- Agent Registry و Tool Registry
- Trusted Execution Registry و Pending Approval Store
- PolicyGate و Permission Bridge
- Event Broker و Memory Manager
- Perception Engine و Compound Learning Engine
- Workspace، Git Status، Kiwix، Bounded Pytest و Hardware Tools
- Atlas Tabular Tools و Code Intelligence
- WebOps و OpenCode
- Resource Governor، AirLLM Provider و Boost Coordinator
- Developer Agent و نقش‌های تخصصی/Markdown-driven
- AsyncExecutionEngine و Hermes Runtime Adapter
- Adapter Catalog برای MCP، Local MCP، Playwright، OpenHands و OpenCode

`Hermes` در لایه برنامه Nexus حضور دارد و نقش هماهنگ‌کننده/Orchestrator Runtime را دارد. `AsyncExecutionEngine` اجرای ابزار را به Registry و Security Registry متصل می‌کند. این تفکیک از نظر معماری مناسب است؛ اما وجود چند مسیر اجرای موازی باعث شده است که تمام عملیات سطح حساس، الزاماً از همان نقطه کنترل نهایی عبور نکنند.

### ۳.۴ مسئله Kernel و Event Bus

در کد دو مسیر Event Bus وجود دارد:

- `LocalEventBroker` برای حالت محلی/in-memory
- `RedisEventBroker` برای حالت متصل به Redis

Gateway بر اساس `USE_DOCKER_DBS` و اتصال Redis تصمیم می‌گیرد کدام مسیر را بسازد. در عین حال `AzarkKernel` به شکل مستقل وجود دارد و مصرف Redis را مدیریت می‌کند. این وضع، همراه با Startup مستقیم Nexus، مسئولیت‌های مشابه و احتمالاً چند مسیر حقیقت برای lifecycle ایجاد می‌کند.

**پیشنهاد:** در معماری اجرایی یک Runtime Lifecycle واحد تعیین شود؛ Kernel یا به‌صراحت مالک lifecycle شود و Gateway را مدیریت کند، یا تا زمان فعال شدن واقعی، از مسیر اجرایی حذف/به‌عنوان abstraction غیرعملیاتی مستند شود. Event Bus نیز باید یک قرارداد canonical و سیاست روشن برای local/offline/production داشته باشد.

---

## ۴. عامل‌ها، اپراتور و چرخه اجرای وظیفه

### ۴.۱ Agent Runtime

در پروژه قراردادهای عامل، Agent Registry، BaseAgent، DeveloperAgent، Specialized Roster، Markdown Agent Loader و Adapterهای OpenHands/OpenCode دیده می‌شوند. این ساختار می‌تواند چند نوع عامل را با قابلیت‌ها و سطح دسترسی متفاوت ثبت کند.

در Gateway، Developer Agent با مجوزهای اعلام‌شده‌ای مانند خواندن و نوشتن Workspace، اجرای کد و دسترسی اینترنتی ساخته می‌شود. این‌ها **مجوزهای اعلام‌شده در پیکربندی** هستند، نه به‌تنهایی اثبات دسترسی نامحدود؛ اجرای مؤثر همچنان باید در Tool Registry، Capability و Policy کنترل شود. با این وجود، مجموعه مجوز گسترده برای Agent توسعه‌دهنده باید با کمترین اختیار ممکن و بر اساس Task محدود شود.

### ۴.۲ Operator و Task State

پروژه یک Operator، Task Journal، Task State/Workflow، DAG Dispatcher، Decision Engine و مسیرهای API مربوط به Operator/DAG/Overview دارد. این ساختار پایه‌ای برای چرخه «دریافت هدف، ساخت طرح، ارزیابی، انتخاب ابزار، اجرا و مشاهده نتیجه» فراهم می‌کند.

نقطه قوت این است که برنامه‌ریزی و اجرای ابزار از هم تفکیک شده‌اند و Task Lifecycle مدل شده است. نقطه نیازمند تثبیت این است که تمام مسیرها از یک State Machine رسمی و پایدار برای وظیفه استفاده کنند؛ به‌خصوص پس از Restart، خطای ابزار، قطع شبکه، Timeout یا Rollback.

### ۴.۳ Sandbox و Adapterها

کد شامل Docker Sandbox Backend، Sandbox Process Launcher، OpenCode ACP Adapter و OpenHands Runtime Adapter است. در مسیر OpenCode، Host Execution به‌صورت پیش‌فرض غیرفعال است و با متغیر تستی جداگانه فعال می‌شود. این الگو برای محدود کردن اجرای مستقیم روی میزبان مناسب است.

اما باید بین سه سطح تمایز گذاشت:

1. Adapter یا Sandbox در کد موجود است.
2. ابزارهای محلی یا Containerها در محیط عملیاتی واقعاً نصب و در دسترس‌اند.
3. مسیر انتهابه‌انتها با محدودیت منابع، شبکه، فایل و Audit آزمایش شده است.

این ZIP سطح اول را ثابت می‌کند؛ سطح دوم و سوم فقط در برخی گزارش‌های تاریخی ذکر شده‌اند.

---

## ۵. مدل‌ها، Model Gateway و حاکمیت منابع

### ۵.۱ مدل‌روتر RAHC

`ModelRouter` و Schemaهای RAHC برای انتخاب مسیر بر مبنای عوامل شناختی/عملیاتی طراحی شده‌اند؛ از جمله:

- Cognitive Complexity
- Task Impact
- Action Risk
- وضعیت منابع
- ارزش مورد انتظار و آستانه‌های Escalation
- مسیرهای D0/D1/D2/D2.5/D3

در معماری، این رویکرد مزیت مهمی دارد: مدل بزرگ‌تر نباید برای همه درخواست‌ها استفاده شود و تصمیم مسیریابی باید به اثر، ریسک و منابع وابسته باشد.

### ۵.۲ Providerها

حداقل دو مسیر Provider در کد دیده می‌شود:

- AirLLM Provider با Worker/Process و Profileهای مدل
- Ollama Provider برای مدل‌های محلی سریع‌تر/دیگر مسیرها

`MissionRunner` نیز مسیر Call مستقیم به Ollama دارد. بنابراین عبارت «AirLLM-only» در برخی توضیحات Gateway یا کامنت‌ها با کل مسیرهای واقعی پروژه یکسان نیست. سیاست مدل باید روشن کند کدام فراخوانی از ModelRouter عبور می‌کند، کدام مسیر مستقیم است و چگونه سقف VRAM/CPU/Memory برای هرکدام اعمال می‌شود.

### ۵.۳ Resource Governor و GPU Arbitration

وجود Resource Governor و GPU Arbiter با قفل فایل/`flock`، هماهنگی میان Workerهای GPU و مدیریت منابع را در سطح کد نشان می‌دهد. این یک بخش مهم از طراحی local-first و سخت‌افزار محدود است.

**ریسک مهم:** در `ModelRouter._resolve_resource_state`، اگر وضعیت منابع از Governor قابل بازیابی نباشد یا معتبر نباشد، مسیر به `ResourceState.AVAILABLE` برمی‌گردد. این رفتار با اصل Fail-Closed منابع سازگار نیست؛ خرابی Telemetry نباید مجوز مصرف سنگین‌تر ایجاد کند.

**اصلاح پیشنهادی:** حالت صریح `UNKNOWN` یا `UNAVAILABLE` افزوده شود. در حالت نامعلوم، مدل‌های پرهزینه، D3 و عملیات غیرضروری متوقف یا به مسیر کم‌مصرف تنزل داده شوند؛ سپس وضعیت منابع با Telemetry واقعی بازیابی شود.

### ۵.۴ شواهد کارایی تاریخی

گزارش `docs/handovers/HANDOVER_20261126_E2E_40M.md` یک اجرای ۴۰٫۰۶ دقیقه‌ای با ۸ چرخه و ۴۷۶ نمونه Telemetry را گزارش می‌کند. در آن گزارش، برای بعضی مسیرهای D1/D2 نتیجه ۸ از ۸ و برای مسیرهای دیگر نتایج متفاوت ثبت شده است. D3 با مدل Qwen3.8-27B در دو مورد از دو مورد، اما با میانگین زمان حدود ۵۳۲ ثانیه و سرعت گزارش‌شده حدود ۰٫۰۳۸۵ توکن بر ثانیه، به‌عنوان مسیر «استراتژیک/Oracle» محدود توصیه شده است. بیشینه دمای GPU حدود ۶۹٫۳۴ درجه و سقف Guard برابر ۸۰ درجه گزارش شده است.

این اطلاعات **DOC-REPORTED** هستند. داده خام Telemetry کامل در این بررسی دوباره بازتولید نشده و بنچمارک اجرا نشده است. در نتیجه از این اعداد باید به‌عنوان سابقه گزارش‌شده استفاده کرد، نه SLA یا ظرفیت تضمین‌شده.

---

## ۶. حافظه، RAG و دانش پایدار

### ۶.۱ معماری چندنوعی حافظه

کد مسیرهای زیر را فراهم می‌کند:

- Episodic Memory با PostgreSQL
- Semantic Memory با Qdrant
- Graph Memory با Neo4j
- پیاده‌سازی‌های In-Memory برای Fallback
- Chroma و SQLite Long-Term Store
- Local Knowledge Base و Offline RAG Pipeline
- Document Ingestion برای Markdown
- Graph Sync و Shared Memory Bridge
- Unified Context Resolver با Provenance و سطح‌های Context Depth
- کنترل Promotion حافظه

در این معماری، جداسازی حافظه رویدادی، برداری و گرافی از نظر مدل داده معنادار است. Resolver نیز می‌تواند منبع، امتیاز، سطح حساسیت، تازگی و تعارض را هنگام ساخت Context لحاظ کند.

### ۶.۲ اتصال واقعی در Startup

در `NexusGateway`، مقدار `USE_DOCKER_DBS` به‌صورت پیش‌فرض `false` است. اگر این متغیر `true` نباشد، Gateway از Memory Storeهای In-Memory استفاده می‌کند. در Compose موجود، این متغیر برای سرویس API تنظیم نشده است. بنابراین اجرای Compose به‌تنهایی تضمین نمی‌کند که PostgreSQL/Qdrant/Neo4j در مسیر اصلی حافظه استفاده شوند.

علاوه بر این، `server.py` برای Audit Storeها و Task Journal تلاش می‌کند به PostgreSQL متصل شود؛ اما در صورت شکست، با Fallback حافظه‌ای ادامه می‌دهد. این رفتار برای Availability مناسب است، اما اگر وضعیت Degraded به‌وضوح نمایش داده نشود، کاربر ممکن است تصور کند حافظه و Audit پایدار هستند در حالی که داده‌ها با Restart از دست می‌روند.

### ۶.۳ جداسازی هویت و آلودگی حافظه

در `MemoryManager`، Eventهای `final_response` و `task.completed` به مسیر حافظه متصل شده‌اند. محتوای پاسخ/نتیجه یا `str(event.data)` ذخیره می‌شود. در همین مسیر `agent_id` و `session_id` به مقادیر ثابت `azark-dev-01` و `session_01` مقداردهی شده‌اند و `importance_score` نیز مقدار ثابت ۰٫۹ دارد.

این الگو برای Prototype ساده است، اما برای چند عامل، چند کاربر و آینده چندشرکتی مناسب نیست:

- رویدادهای عامل‌های متفاوت ممکن است به یک هویت حافظه نسبت داده شوند.
- جلسات مختلف ممکن است از هم جدا نشوند.
- پاسخ خام یا Event خام می‌تواند شامل اطلاعات حساس باشد.
- امتیاز اهمیت ثابت باعث Promotion بیش از حد یا کم‌تفکیک شدن حافظه می‌شود.

**اصلاح پیشنهادی:** شناسه‌های کاربر، عامل، Task، Session و Tenant باید از Context معتبر و نه مقدار ثابت بیایند. پیش از نوشتن، طبقه‌بندی حساسیت، Redaction، رضایت/سیاست ذخیره، TTL و کیفیت Provenance اعمال شود.

### ۶.۴ معماری حافظه به چند قرارداد نزدیک نیاز دارد

وجود Postgres/Qdrant/Neo4j، In-Memory، Chroma، SQLite، Local KB، Nomad Vault و چند Adapter مستقل، توانایی و انعطاف می‌دهد؛ اما اگر هرکدام مالکیت، TTL، Promotion، حذف، Backup و Source of Truth متفاوتی داشته باشند، حافظه به چند حقیقت موازی تبدیل می‌شود.

باید دقیقاً تعریف شود:

- کدام Store مرجع اصلی هر نوع رکورد است؟
- آیا Embedding و Graph صرفاً Index هستند یا داده مرجع؟
- حذف یک داده چگونه در هر سه Store منعکس می‌شود؟
- Promotion از Short-Term به Long-Term چه مجوز و شواهدی می‌خواهد؟
- حالت Offline چه تضمینی برای Sync مجدد و جلوگیری از Duplicate دارد؟
- کدام اطلاعات هرگز نباید به حافظه بلندمدت بروند؟

---

## ۷. یادگیری و بهبود مستمر

### ۷.۱ اجزای موجود

در `core/learning` اجزایی مانند Reflection، Learning Runtime، Consumer، Metrics، Contradiction Resolution، Compound Engine و Repository وجود دارد. همچنین `ci_feedback.py` نتیجه CI را به شکل Artifactهای یادگیری ثبت می‌کند.

مکانیسم CI Feedback برای نتیجه موفق، `SUCCESS_PATTERN` و برای شکست، `FAILURE_MODE` می‌سازد و آن‌ها را در وضعیت `PENDING_VALIDATION` ذخیره می‌کند. این رویکرد از نظر اصل «شواهد قبل از یادگیری» درست‌تر از تبدیل فوری نتیجه به قانون است.

### ۷.۲ ناسازگاری Pipeline یادگیری

`CompoundEngine` در کد فعلی فقط نوع‌های `RULE`، `HEURISTIC`، `CONSTRAINT` و `ANTI_PATTERN` را برای تولید راهنمای پویا واکشی می‌کند. در مقابل، CI Feedback نوع‌های `SUCCESS_PATTERN` و `FAILURE_MODE` تولید می‌کند. بنابراین این دو مسیر، به همان شکلی که در فایل‌ها پیاده‌سازی شده‌اند، اتصال مستقیم و کامل برای تبدیل خروجی CI به دستورالعمل رفتاری Compound Engine ندارند.

همچنین در فایل Schema یادگیری، نام‌های `LearningType`، `LearningState` و `LearningArtifact` بیش از یک بار تعریف شده‌اند؛ تعریف‌های بعدی در فضای نام پایتون، تعریف‌های قبلی را Shadow می‌کنند. این مسئله باید به یک مجموعه Schema یگانه و Versioned تبدیل شود.

### ۷.۳ تأیید جمعی Artifactها

دستور `approve-all` در `ci_feedback.py` همه Artifactهای Pending را به Active ارتقا می‌دهد. اسکریپت CI نیز گزینه `--approve-learnings` دارد که همین مسیر جمعی را فراخوانی می‌کند.

این قابلیت برای آزمایش سریع مفید است اما با یادگیری مبتنی بر شواهد و کمترین اختیار سازگار نیست؛ یک موفقیت CI لزوماً یک قاعده عمومی و پایدار تولید نمی‌کند. بهتر است هر Artifact شناسه، دامنه اثر، کیفیت شواهد، تکرارپذیری، اعتماد، تاریخ انقضا و تأیید انسانی/سیستمی مستقل داشته باشد.

### ۷.۴ ارزیابی بلوغ خودبهبود

| قابلیت | شواهد فعلی | وضعیت |
|---|---|---|
| Self-Optimization | Model Routing، Governor، GPU Arbiter، Metrics و Learning Artifacts | بخشی از زیرساخت و منطق وجود دارد؛ بهینه‌سازی پیوسته مدل/سیستم کامل اثبات نشده |
| Self-Engineering | Mission Runner با Code Generation، Patch، Test و Rollback | قابلیت محدود و واقعی در کد؛ کنترل مجوز و یکپارچگی مسیر نیازمند اصلاح |
| Self-Expansion | Agent/Research/Atlas و طرح‌ریزی وظیفه | پایه‌های تحقیق و برنامه‌ریزی حاضر؛ خلق مستقل Venture/شرکت یا محصول کامل اثبات نشده |
| Recursive System Evolution | مستندات معماری و مسیر مهندسی خودکار | چشم‌انداز/جهت توسعه؛ چرخه امن و کامل تولید نسل بعدی Core اثبات نشده |

---

## ۸. خودمهندسی و اجرای خودکار کد

### ۸.۱ تفاوت AutonomousRunManager و AutonomousMissionRunner

این دو ماژول نباید یکی فرض شوند.

**AutonomousRunManager** یک مدیر/ناظر چرخه آزمایش است. کد آن Worktree و Branch ایزوله، مدت و تعداد Cycle محدود، Thermal Guard، Pause/Resume/Stop/Rollback/Approve و Event Stream را مدیریت می‌کند. در حلقه اصلی، وضعیت، دما، Deadline و بعضی Gateها را پایش می‌کند. این مسیر به‌خودی‌خود همان تولید Patch و تغییر فایل نیست.

**AutonomousMissionRunner** مسیر جداگانه‌ای برای یک مأموریت کدنویسی محدود دارد. کد آن:

1. Branch را به Prefixهای مجاز `azark/nightly-`، `azark/bench-` یا `azark/mission-` محدود می‌کند.
2. فایل هدف موجود و داخل Workspace را بررسی می‌کند.
3. از PolicyGate برای Trust در محیط Autonomous Sandbox ارزیابی می‌گیرد.
4. محتوای فایل، Outline مبتنی بر AST و حداکثر دو فایل تست اول را به Context می‌دهد.
5. از LLM (در مسیر مشخص، Ollama یا Callback) خروجی Patch/کد می‌گیرد.
6. Patchهای SEARCH/REPLACE یا بلوک Python را استخراج و اعمال می‌کند.
7. `py_compile` و در صورت فعال بودن، بخش مشخصی از Ruff را اجرا می‌کند.
8. Test Targetهای انتخاب‌شده را با Pytest اجرا می‌کند.
9. در Dry Run فایل را برمی‌گرداند؛ در شکست نیز تلاش می‌کند فایل اولیه را بایت‌به‌بایت بازیابی کند.
10. در موفقیت، فقط فایل هدف را با `git commit --only` Commit می‌کند.

این یک قابلیت مهم است و باید در اسناد محصول ثبت شود؛ اما نباید به آن عنوان «خودتوسعه کامل سیستم» داده شود. تغییر یک فایل در Branch آزمایشی، معادل ارتقا معماری، انتشار تولیدی یا تعویض هسته نیست.

### ۸.۲ شکاف بحرانی در مصرف Grant

در Mission Runner، `evaluate_autonomous_sandbox_trust(...)` صدا زده می‌شود و در صورت دریافت `trust_ctx`، اجرا ادامه می‌یابد. اما در مسیر نوشتن فایل، `trust_ctx.verify_authorization()` یا `TrustedExecutionRegistry.verify_and_consume()` در مرز نهایی Write دیده نشد. فایل مستقیماً با `write_text` تغییر داده می‌شود و بعد از Gateهای تست، Commit انجام می‌گیرد.

در مسیر استاندارد `BaseTool.execute`، زمینه مجوز می‌تواند Fingerprint ابزار/آرگومان/Task/Action را بررسی و Grant یک‌بارمصرف را مصرف کند. Mission Runner با وجود استفاده از PolicyGate در مرحله ارزیابی، به نظر می‌رسد این الزام را به‌عنوان Preflight بررسی می‌کند، نه کنترل نهایی و غیرقابل‌دورزدن هنگام نوشتن.

**اثر:** Grant زمان‌دار و Action-Bound نباید صرفاً وجود داشته باشد؛ باید در همان نقطه‌ای مصرف شود که اثر واقعی (Write/Commit) رخ می‌دهد. در غیر این صورت، شواهد صدور مجوز لزوماً اثبات نمی‌کند همان اثر با همان Grant و همان آرگومان انجام شده است.

### ۸.۳ الزامات پیش از فعال‌سازی خودمهندسی بدون نظارت دائم

- اعمال تغییرات فقط از مسیر یک Executor مرکزی انجام شود.
- Grant به `task_id`، `action_id`، `tool_name`، Hash آرگومان، مسیر دقیق فایل و Branch محدود شود.
- Grant دقیقاً در مرز Write مصرف شود؛ برای Commit، Grant جداگانه یا زنجیره مجوز صریح وجود داشته باشد.
- Patch ابتدا در Worktree/Container جداگانه ساخته شود.
- مسیرهای Protected و Core Manifest به‌صورت غیرقابل‌تغییر از سوی عامل تعریف شوند.
- تست‌ها و Security Checks بر اساس طبقه‌بندی تغییر انتخاب شوند؛ تست خالی نباید به‌صورت PASS تلقی شود.
- موفقیت Test با اجازه Merge/Release یکی نباشد.
- Merge و Deploy مستقل از Agent و نیازمند Gate جداگانه باشند.
- هر Run دارای Artifactهای کامل، Diff، Hash قبل/بعد، مدل، Prompt، خروجی تست، Grant و امضای تأیید باشد.

---

## ۹. امنیت، اختیار و حاکمیت اجرا

### ۹.۱ نقاط قوت پیاده‌سازی Auth

`core/security/api_auth.py` یک سلسله‌مراتب نقش دارد:

- `READ`
- `OPERATOR`
- `ADMIN`

چهار متغیر اعتبارنامه شامل Viewer، Operator/API، Admin و Edge Token تعریف شده‌اند. اعتبارنامه‌های کوتاه، Placeholder، مقادیر Legacy و مقدارهای تکراری رد می‌شوند. مقایسه از `hmac.compare_digest` استفاده می‌کند. Edge Credential برای HTTP پذیرفته نمی‌شود و WebSocket مسیر احراز هویت و Origin جداگانه دارد. Startup نیز `validate_auth_configuration()` را فراخوانی می‌کند.

این‌ها پایه‌های امنیتی مناسبی برای یک سرویس محلی تک‌مالک هستند.

### ۹.۲ محدودیت مدل هویت

این RBAC بر پایه Keyهای مشترک نقش‌محور است؛ در این Snapshot هویت کامل و مستقل برای هر شخص، سیستم، شرکت یا Tenant به‌صورت جامع مشاهده نشد. `ADMIN` معادل «بنیان‌گذار» نیست. نقش Administrator باید اختیار عملیاتی داشته باشد، اما مجوز تعویض هسته مرکزی باید به هویت مالک مشخص و قابل اثبات متصل شود.

### ۹.۳ PolicyGate و Trusted Execution

لایه `execution_context.py` طراحی مهمی دارد:

- Fingerprint از نام ابزار، Task، Action و آرگومان‌های Canonical ساخته می‌شود.
- Grant دارای TTL، Tool/Task/Action Binding و منبع تأیید است.
- منابع انسانی مانند CLI و Dashboard از منبع مدلِ غیرمعتبر تفکیک می‌شوند.
- Grant پس از Validate باید یک‌بارمصرف شود.
- `BaseTool.execute` می‌تواند Contract، ریسک و Trusted Context را بررسی کند.

این معماری از نظر مفهومی درست است. اما Repository Grant در حافظه است و مرزهای موازی اجرا باید همگی از این مکانیسم عبور کنند. همچنین توضیح «Thread-safe» در Docstring Registry با ساختار ساده Dictionary و تغییر مستقیم `is_consumed` به‌تنهایی تضمین هم‌زمانی اتمیک در چند Thread/Process نیست؛ برای محیط چندپردازه باید مصرف Grant به Storage اتمیک یا قفل/Transaction منتقل شود.

### ۹.۴ مسیرهای موازی و ناهمسان

**الف) Mission Runner:** Grant را ارزیابی می‌کند، اما مصرف آن در مرز Write/Commit در همان مسیر دیده نشد.

**ب) Codebase Graph Edit:** Endpoint ویرایش کد با نقش OPERATOR فایل را از طریق فایل موقت و `os.replace` جایگزین می‌کند. این روش Atomicity مفیدی دارد، اما در Handler بررسی‌شده اتصال مستقیم به Trusted Grant/PolicyGate یا Tool Audit هم‌سطح مسیر استاندارد دیده نشد.

**ج) Hardware Apply:** Endpoint به OPERATOR اجازه می‌دهد Action را Normalize کند و از سقف Capability Matrix نقش عبور دهد؛ سپس `_hw_control_tool._run()` را مستقیم صدا می‌زند. این مسیر از Role و Allowlist استفاده می‌کند، اما TrustedExecutionContext یک‌بارمصرف در همان Handler اعمال نشده است. مقدار `allow_sudo` نیز از درخواست دریافت می‌شود و در مدل درخواست پیش‌فرض آن باید جداگانه بازبینی شود.

**د) MCP:** Adapter برای Serverهای `read_only=false` ریسک بالاتر و Trusted Context مطالبه می‌کند؛ این مسیر نسبت به موارد بالا یکپارچگی بیشتری دارد. بااین‌حال Wildcard Tool Allowlist دامنه قابلیت‌های قابل کشف را وسیع می‌کند.

### ۹.۵ Founder Core Release Gate

در جست‌وجوی کد و نام‌گذاری‌های مربوط، سازوکار اختصاصی با هویت مستقل Founder برای Release/Replace کردن Core مرکزی پیدا نشد. مواردی مثل `ADMIN`، `approve` عمومی، Permission API یا Grant انسانی، به‌تنهایی این الزام را برآورده نمی‌کنند.

این یک الزام حاکمیتی مستقل است:

- هویت مالک باید جدا از Admin Role باشد.
- تأیید باید به نسخه/Artifact دقیق Core و Hash آن متصل باشد.
- امضا باید رمزنگاری‌شده و خارج از دسترس Agent/Runtime نگهداری شود.
- Approval باید دو مرحله‌ای باشد: آماده‌سازی/بررسی و سپس امضای انتشار.
- هیچ عامل یا مدل نباید قادر به صدور یا جعل مجوز مالک باشد.
- ثبت Release باید Immutable و قابل بازیابی باشد.
- Rollback نیز باید با سیاست مالکانه و نسخه امضاشده انجام شود.
- CI، CD، Runtime Loader و Update Manager باید همگی همین Gate را enforce کنند؛ یک API تنها کافی نیست.

### ۹.۶ داده حساس و Logging

در Gateway، Event Logger داده `e.data` را مستقیماً چاپ می‌کند و Server نیز Event را به WebSocket Broadcast متصل می‌کند. محتوای Event ممکن است شامل فایل، نتیجه ابزار، Prompt یا اطلاعات حساس باشد. پیش از انتشار گسترده، Schema-based Redaction و طبقه‌بندی حساسیت لازم است.

---

## ۱۰. MCP، اتصال بیرونی و Egress

### ۱۰.۱ آنچه در کد وجود دارد

- FastAPI MCP Router با JSON-RPC/Streamable HTTP
- Nexus MCP Adapter برای اتصال Client/Server
- قرارداد Server Registration، Schema Validation و Allowlist
- Read-Only، Allowed Hosts، TLS/Egress Policy و Resource Limits
- SecretVault و Audit Event
- GitHub Read-Only Connector
- `run_host_pytest` و برخی قابلیت‌های حافظه/ابزار متصل به PolicyGate

### ۱۰.۲ وضعیت پیکربندی

`core/mcp/mcp_servers.json` حدود ۱۰ Server را ثبت می‌کند. در آن، برخی Serverها فعال و بسیاری `allowed_tools` را به‌صورت `*` تنظیم کرده‌اند. مسیرهای اجرایی مطلقی مانند `/home/azark-user/...` نیز وجود دارد. این تنظیمات برای یک میزبان مشخص قابل فهم‌اند، اما به محیط دیگر Portable نیستند.

Wildcard به‌معنای اجرای بی‌قید نیست؛ Adapter برای Server غیر Read-Only روی ابزارها ریسک بالاتر اعمال می‌کند و می‌تواند Trusted Context مطالبه کند. بااین‌حال Wildcard سطح کشف و Exposure را بزرگ می‌کند و فهرست مجاز دقیق‌تر بهتر است.

### ۱۰.۳ تفکیک وجود از اتصال زنده

وجود رکورد در JSON یا Adapter در کد، اثبات اتصال Server، اعتبار Credential، دسترس‌پذیری شبکه، امنیت Egress یا صحت نتیجه Tool نیست. برای هر MCP باید Snapshot عملیاتی جداگانه شامل نسخه، Command، Transport، Health، Tool Inventory، Permission Profile و آخرین Audit ثبت شود.

### ۱۰.۴ توصیه

- `allowed_tools: ["*"]` برای Serverهای حساس حذف شود.
- مسیر Commandها به Package/Path قابل‌پیکربندی و قابل‌اعتبارسنجی تبدیل شوند.
- Read-Only واقعی در سطح هر Tool enforce شود.
- Serverهای Write-capable تا زمان تست مستقل Disabled بمانند.
- Egress پیش‌فرض Deny باشد و فقط Hostهای موردنیاز باز شوند.
- Secretها در Log، Config و Error Response Redact شوند.

---

## ۱۱. بک‌اند API و وضعیت سلامت

### ۱۱.۱ Routerهای مشاهده‌شده

در Server این Routerها Mount شده‌اند:

- Instruct / Agent Operations
- Permissions و Security
- Overview و DAG
- Memory
- Nomad / Kiwix
- Tools و Operator
- Atlas
- OpenAI-compatible API
- MCP
- Shell
- Codebase Graph
- Skills و Voice
- Autonomous
- Hardware
- WebSocket

این گستردگی سطح API، نشان‌دهنده دامنه قابلیت‌هاست؛ اما هر Endpoint باید جداگانه از حیث Auth، RBAC، Rate Limit، Input Validation، Audit، Idempotency و Error Contract ممیزی شود.

### ۱۱.۲ Endpoint وضعیت

`/api/v1/status` مقدار `status: online` را برمی‌گرداند و فهرست `active_components` را از یک آرایه ثابت App State می‌خواند. این Endpoint اتصال واقعی به همه Providerها، Databaseها، MCP Serverها یا سلامت حافظه را به‌صورت عمیق اثبات نمی‌کند.

**پیشنهاد:** یک `/health/live` برای زنده بودن Process و یک `/health/ready` برای آماده‌بودن وابستگی‌های اجباری/اختیاری ایجاد شود. وضعیت هر Subsystem باید `healthy/degraded/unavailable/disabled` باشد و منبع آن Probe واقعی باشد؛ نه فقط لیست ثابت.

### ۱۱.۳ Fallback و رفتار Degraded

ادامه سرویس هنگام از دسترس خارج شدن Memory Store یا DB از نظر Availability مفید است، اما نیازمند هشدار آشکار در UI و API است. هر داده‌ای که فقط در حافظه موقت ذخیره می‌شود، باید به کاربر و سیستم اعلام شود و نباید به‌عنوان ثبت پایدار یا Audit معتبر معرفی شود.

---

## ۱۲. Frontend، BFF و تجربه اپراتور

### ۱۲.۱ ساختار فناوری

Frontend با Next.js `16.2.10`، React `19.2.4` و TypeScript ساخته شده است. پکیج‌ها شامل نمودارها، Graphology/Sigma، Xterm، Flow، Virtualization، UI Components و Markdown Renderer هستند. گزارش وضعیت ۲۶ نوامبر، تجربه را در چهار فضای Command، Autonomous Lab، Explorer و System & Policy توصیف می‌کند.

این ساختار برای یک Operator Console متمرکز، از نظر مفهومی مناسب‌تر از مجموعه‌ای از داشبوردهای جداگانه است.

### ۱۲.۲ BFF Security Guard

`securityGuard.ts` این کنترل‌ها را پیاده می‌کند:

- بررسی Fetch Metadata
- Allowlist برای Origin/Referer
- CSRF Header برای درخواست‌های تغییردهنده
- محدود کردن مقصد Backend به `localhost` یا `127.0.0.1`
- انتخاب API Key از سمت Server بر اساس Tier
- Cookie با HttpOnly و SameSite Strict

این طرح با یک UI محلیِ واحد هم‌خوان است و API Key را به کد مرورگر تحویل نمی‌دهد.

اما Session Cookie در این ساختار بیشتر یک Token امضاشده برای nonce/time است تا احراز هویت فردی. تابع Verify امضا و قالب را بررسی می‌کند، ولی `issuedAt` را از نظر تازگی/انقضا کنترل نمی‌کند و هویت واقعی کاربر را احراز نمی‌کند. بنابراین آن را نباید معادل Login چندکاربره یا Founder Authentication دانست.

### ۱۲.۳ بلوغ UX

گزارش UI/UX مورخ ۱۳ نوامبر چند حوزه را به‌عنوان مسئله مطرح می‌کند: انسجام قرارداد API، WebSocket Reconnect، کنترل Human-in-the-loop، وضعیت‌های خالی/خطا، Responsive Layout، Accessibility، Telemetry و UX چت. این گزارش سابقه داخلی است؛ در این ممیزی مرور بصری زنده یا تست دسترس‌پذیری دوباره انجام نشده است.

### ۱۲.۴ توصیه

- یک منبع حقیقت برای Approval Queue تعیین شود.
- همه وضعیت‌های Degraded به UI منتقل شوند.
- WebSocket reconnect/backoff و بازیابی Snapshot به‌شکل رسمی تعریف شود.
- هر Action حساس در UI پیش‌نمایش، Diff، Scope، Actor و Grant موردنیاز را نشان دهد.
- برای عملیات Core Release رابط تأیید مستقل و جدا از Operator/Admin UI طراحی شود.

---

## ۱۳. Codebase Graph و کنترل تغییرات مخزن

`codebase_graph_router.py` مسیرهای Graph، Snippet، Reindex و Edit را فراهم می‌کند. مسیر امن فایل، ریشه Workspace را حل و تلاش می‌کند دسترسی به مسیرهای داخلی مثل `.git`، `.ssh`، `.gnupg` و فایل‌های Secret را مسدود کند. برای برخی پسوندهای Key/Certificate نیز Denylist وجود دارد.

اما پسوندهایی مانند `.keystore` و `.jks` در فهرست مسدودشده مشاهده نشدند، در حالی که آرشیو یک `debug.keystore` اندروید دارد. اگر ریشه Workspace این فایل را در بر گیرد و مسیر Snippet از آن پشتیبانی کند، احتمال نمایش آن به کاربر دارای مجوز READ وجود دارد. این یک ریسک مشروط است، نه اثبات افشای واقعی.

Endpoint ویرایش از `os.replace` استفاده می‌کند که برای جایگزینی Atomic مفید است، ولی باید از نظر PolicyGate، Tool Audit، محدودیت مسیر Core، بررسی symlink و قفل هم‌زمانی به مسیر مرکزی نوشته متصل شود.

---

## ۱۴. موبایل و Edge

### ۱۴.۱ فناوری و رفتار مشاهده‌شده

`haven_mobile` از React Native `0.86.0`، React `19.2.3` و `llama.rn` استفاده می‌کند. `App.tsx` یک UI چت محلی با وضعیت آماده‌بودن موتور دارد. `BrainEngine.ts` نمونه Singleton از llama context ایجاد می‌کند و نام مدل `qwen2.5-0.5b-instruct-q4_k_m.gguf` را دریافت می‌کند. Context با `n_ctx=2048` و `n_gpu_layers=0` ساخته می‌شود و حداکثر ۲۵۶ توکن خروجی تنظیم شده است.

### ۱۴.۲ نبود فایل مدل

در آرشیو فایل وزن `*.gguf` پیدا نشد. بنابراین در یک Clone تمیز از همین ZIP، وجود فایل مدل لازم برای Initialize شدن موتور محلی اثبات نمی‌شود. فایل باید از مسیر جداگانه و با Hash/نسخه کنترل‌شده تهیه و در Assets صحیح قرار گیرد.

### ۱۴.۳ مرز محصول

در این Snapshot، اتصال موبایل به FastAPI/Nexus، Pairing امن با میزبان، Remote Control، همگام‌سازی حافظه، مدیریت Capability، مدیریت دستگاه یا کانال امن کنترل OS قابل اثبات نیست. بنابراین وضعیت فعلی را باید **Prototype چت محلی روی موبایل** نامید، نه یک Remote Control کامل برای Core یا محصول نهایی Mobile Edge.

### ۱۴.۴ کلید Debug

یک فایل `haven_mobile/android/app/debug.keystore` در آرشیو وجود دارد. این فایل کلید Debug است. اگر فقط برای Build آزمایشی باشد، باید از Artifactهای قابل انتشار حذف شود. اگر به اشتباه برای امضای نسخه تولیدی استفاده شده باشد، باید کلید Release مستقل ساخته و زنجیره امضا بررسی شود. مقادیر یا محتوای خود Key در این گزارش منتشر نمی‌شود.

---

## ۱۵. سخت‌افزار، Rust و کنترل فیزیکی

### ۱۵.۱ پیاده‌سازی موجود

پروژه دو Crate Rust دارد:

- `azark_hwctl`: Telemetry و برخی کنترل‌های محدود میزبان با استفاده از NVML/sysfs و اطلاعات CPU/RAM/ZRAM.
- `azark_skills_rs`: بخش Rust/PyO3 برای منطق Skills.

Python Bridge مسیر باینری `azark-hwctl` را جست‌وجو می‌کند؛ اما باینری کامپایل‌شده در آرشیو وجود ندارد. وجود Source Code، اثبات Build موفق یا دسترسی Native در Runtime نیست.

### ۱۵.۲ سطح واقعی کنترل

آنچه در کد قابل مشاهده است کنترل میزبان و منابع سیستم است؛ نه کنترل اثبات‌شده PLC، خطوط تولید، ربات‌های صنعتی، شبکه‌های Modbus/OPC-UA، ROS2، یا سیستم‌های ایمنی صنعتی. نباید از Hardware Control API فعلی، نتیجه «کنترل کارخانه» گرفت.

### ۱۵.۳ خطر Hardware Apply

Endpoint سخت‌افزار بر اساس Role و Capability Matrix درخواست را محدود می‌کند، ولی اجرای `_hw_control_tool._run()` در Handler مستقیم انجام می‌شود. برای کنترل CPU/GPU/Process یا هر قابلیت نیازمند sudo، باید تأیید عمل‌محور، حداقل‌اختیار، Audit غیرقابل‌انکار و Dry Run پیش از اجرا برقرار باشد. حالت `allow_sudo` باید پیش‌فرض Deny داشته باشد.

### ۱۵.۴ توصیه توسعه صنعتی

قبل از افزودن تجهیزات فیزیکی واقعی:

- Driver/Protocol Adapterها از Control Plane جدا شوند.
- Safety Interlock مستقل از مدل و Agent باشد.
- حالت Fail-Safe و Emergency Stop فیزیکی وجود داشته باشد.
- Commandها Idempotent، محدود به محدوده و زمان باشند.
- Simulator/HIL پیش از اتصال تجهیزات واقعی اجرا شود.
- کنترل‌های خطرناک نیازمند دو تأیید مستقل باشند.

---

## ۱۶. Atlas، اقتصاد و Trading

در کد `core/tabular` و Atlas Tools، مسیرهای Profile Dataset، اجرای Experiment و خلاصه Artifact مشاهده می‌شوند. گزارش M6 می‌گوید Data Workflow در Docker Sandbox مجزا اجرا شده و AutoGluon و TabPFN به‌صورت اختیاری/مشروط استفاده شده‌اند. این گزارش ۹ تست موفق را ذکر می‌کند؛ در این ممیزی دوباره اجرا نشده است.

در `economic_intelligence`، Schemaهای تحلیل و Timeframe و ابزار Economic Calendar وجود دارد. Plugin مربوط به MetaTrader5 نیز با Import شرطی/وابسته به پلتفرم دیده می‌شود و در Requirements فقط برای Windows ثبت شده است.

از این Snapshot نمی‌توان یک سامانه کامل و زنده Trading با MT5 Linux، مسیر داده واقعی Broker، Backtest/Execution قابل اتکا، کنترل سرمایه، سفارش‌گذاری تولیدی یا مدیریت ریسک End-to-End نتیجه گرفت. Atlas یک بستر تحقیق داده‌ای است و نباید با موتور معاملات زنده یکسان انگاشته شود.

---

## ۱۷. استقرار، Docker و راه‌اندازی

### ۱۷.۱ Compose در برابر الزام Auth

`api/server.py` در Startup وجود چهار متغیر اعتبارنامه را الزامی می‌کند: Viewer، Operator/API، Admin و Edge Token. فایل Compose سرویس API، یک Edge Token توسعه‌ای ثابت دارد، ولی سه Key اصلی دیگر را تنظیم نکرده است. همچنین مقدار Edge در Compose از جنس Placeholder توسعه‌ای است و با سیاست رد کلیدهای Placeholder در `api_auth.py` تعارض دارد.

در نتیجه، اجرای مستقیم Compose در همین وضعیت، بدون ورود پیکربندی معتبر به کانتینر، با `validate_auth_configuration()` سازگار نیست و انتظار می‌رود Startup به‌دلیل تنظیمات Auth متوقف شود.

### ۱۷.۲ Compose در برابر Memory Mode

Gateway به‌طور پیش‌فرض `USE_DOCKER_DBS=false` دارد. Compose این متغیر را به سرویس API پاس نمی‌دهد. پس حتی در صورت بالا آمدن Containerهای PostgreSQL/Qdrant/Neo4j، Gateway ممکن است Memory Storeهای In-Memory را انتخاب کند.

این mismatch باید با یک فایل محیطی نمونه و سیاست صریح Profileها حل شود:

- `local-lite`: In-Memory/SQLite با هشدار Degraded و بدون ادعای پایداری.
- `local-persistent`: PostgreSQL/Qdrant/Neo4j با Healthcheck و Backup.
- `production`: Secret Manager، شبکه محدود، نسخه‌های Pin شده و سیاست سخت‌گیرانه‌تر.

### ۱۷.۳ انتشار پورت‌ها و شبکه

Compose، پورت‌های PostgreSQL، Qdrant، Neo4j و API را بدون Bind صریح به Loopback منتشر می‌کند؛ در Docker، Bind پیش‌فرض می‌تواند به همه Interfaceهای Host باشد. برای یک سیستم Local-First، این سطح دسترسی از حد نیاز بیشتر است مگر اینکه پشت Firewall/Network Boundary محافظت شود.

### ۱۷.۴ راه‌انداز محلی

در `run_azark.sh`:

- سرویس Docker را در صورت نیاز Start می‌کند.
- تلاش می‌کند Containerهای DB را بالا بیاورد.
- اگر پورت‌های ۸۰۰۰ یا ۳۰۰۰ اشغال باشند، با `fuser -k` پردازه‌های استفاده‌کننده را می‌بندد.
- در Cleanup نیز پورت‌ها را با `fuser -k -9` آزاد می‌کند.
- با `pkill -9 -f` الگوهای عمومی `next-server`، `next dev`، `next start` و `airllm_worker` را متوقف می‌کند.
- Backend را روی `127.0.0.1:8000` و Frontend را با `npm run dev` اجرا می‌کند.
- Healthcheck اصلی بک‌اند را با `/docs` انجام می‌دهد.

این روش می‌تواند برای توسعه‌دهنده سریع باشد، اما توقف پردازه بر اساس Port یا Pattern ممکن است پردازه‌ای را که متعلق به AZARK نیست خاتمه دهد. Cleanup باید فقط PIDهای دقیق ثبت‌شده توسط همان Session را متوقف کند؛ در غیر این صورت قبل از Stop از مالک تأیید بگیرد.

### ۱۷.۵ Dockerfile

Dockerfile از Python 3.12 Slim استفاده می‌کند و اپ را با Uvicorn روی `0.0.0.0:8000` بالا می‌آورد. User غیر Root در Dockerfile تعریف نشده است. برای Production بهتر است User محدود، Read-only filesystem، Drop Capabilities، Healthcheck، منابع محدود و Image Digest/Tag ثابت اضافه شوند.

### ۱۷.۶ وابستگی‌های قابل بازتولید

هیچ‌کدام از Lockfileهای رایج شامل `package-lock.json`، `pnpm-lock.yaml`، `yarn.lock`، `Cargo.lock`، `poetry.lock`، `uv.lock` یا `Pipfile.lock` در آرشیو پیدا نشد. `requirements.txt` چندین وابستگی را با حداقل نسخه (`>=`) تعریف می‌کند و `package.json` نیز در بسیاری از موارد از Rangeهای `^` استفاده می‌کند. نبود Lockfile می‌تواند نصب مجدد را در زمان‌های مختلف به نسخه‌های متفاوت و ناسازگار منتهی کند.

همچنین برخی Docker Imageها از Tagهای شناور مانند `latest` استفاده می‌کنند. برای محیط پایدار، نسخه‌ها باید Pin و ترجیحاً با Digest قفل شوند.

---

## ۱۸. CI، تست و انتشار

### ۱۸.۱ دو مسیر CI

دو اسکریپت متفاوت وجود دارد:

- `scripts/ci.sh`: مسیر ساده‌تر با تمرکز بر تست‌های API و Build فرانت‌اند.
- `backend/azark_backend/azark_ci_push.sh`: مسیر مفصل‌تر با ۳۲ Test Suite منتخب، Python Compile، برخی Gateهای Rust، بررسی TypeScript/Build فرانت‌اند در شرایط مشخص، فیلتر فایل‌های ممنوعه، محدودیت اندازه فایل، Branch Guard و گزینه‌های Dry Run/No Push.

وجود دو CI با دامنه و سیاست متفاوت، احتمال اجرای ناهمسان در توسعه و Release را افزایش می‌دهد. باید یک Pipeline Canonical تعریف و Script دیگر به Wrapper رسمی تبدیل شود یا بازنشسته شود.

### ۱۸.۲ ریسک اسکریپت Push

`azark_ci_push.sh` علاوه بر Verification، می‌تواند Stage/Commit و در حالت پیش‌فرضِ بدون `--no-push` Push انجام دهد. برای Branch اصلی، Guard دارد و `--allow-main` لازم است؛ اما این به‌معنای امن بودن اجرای خودکار آن در هر زمینه نیست. مطابق سیاست مالک پروژه، باید Verify، Commit و Push سه عملیات جدا باشند و Push صرفاً با تأیید مشخص مالک انجام شود.

### ۱۸.۳ تاریخچه اجرای تست‌ها

مستندات داخلی چند نتیجه تاریخی ثبت کرده‌اند:

- گزارش M7 مورخ ۲۰ نوامبر: ۱۴۴ Passed و یک Skipped در ۲۹ Suite، همراه با ادعای Type Check و Build موفق فرانت‌اند.
- گزارش وضعیت ۲۶ نوامبر: ۶ از ۶ تست برای برخی قابلیت‌های Autonomous Sandbox و گزارش موفقیت TypeScript/Build.
- گزارش E2E مورخ ۲۶ نوامبر: اجرای حدود ۴۰ دقیقه‌ای با ۸ Cycle و Telemetry.
- گزارش‌های قدیمی‌تر AG/R-series برای MCP، RAG، Approval، Operator، Sandbox و UI.

این مستندات به‌عنوان شواهد تاریخی حفظ شده‌اند؛ اما از آنجا که Git، محیط نصب‌شده و داده خام اجرا در ZIP وجود ندارند، نتایج در این ممیزی بازتولید نشده‌اند.

### ۱۸.۴ کیفیت تست‌های فعلی از روی Snapshot

تعداد فایل و تابع تست مناسب است، ولی چند نکته باید بررسی شوند:

- کدام تست‌ها Mock سنگین دارند و کدام مسیر واقعی End-to-End هستند؟
- تست‌های Policy باید مسیرهای دورزننده مستقیم را هم Probe کنند.
- برای Memory، Restart/Recovery و Data Loss تست لازم است.
- برای MCP، Egress Deny و Secret Redaction تست لازم است.
- برای Hardware، Dry Run و Safety Interlock تست لازم است.
- برای Mission Runner، مصرف Grant در Write Boundary باید تست منفی داشته باشد.
- برای Core Release، نبود Approval Founder باید باعث توقف قطعی شود.
- برای Mobile، Build و بارگذاری واقعی مدل با Hash مشخص باید در CI جداگانه انجام شود.

---

## ۱۹. مستندات و بدهی نام‌گذاری

در آرشیو ۸۰ فایل Markdown موجود است؛ اما کیفیت و یکپارچگی آن‌ها یکدست نیست:

- Backend README دارای BOM/Encoding UTF-16 است و در خوانش متنی معمول، به‌صورت نامناسب نمایش داده می‌شود.
- READMEهای Frontend و Mobile تا حد زیادی قالب‌های پیش‌فرض تولید پروژه هستند.
- مستندات تاریخی از نام‌های RoadMap OS، RoadMapOperator، `roadmap_os_brain` و شناسه‌های RMO استفاده می‌کنند.
- برخی گزارش‌ها معماری هدف را توصیف می‌کنند، نه الزاماً وضعیت اجرایی فعلی را.
- اطلاعات وضعیت و تحویل با تاریخ‌های مختلف در docs وجود دارد؛ باید یک Status Record یگانه داشته باشند.

با توجه به تصمیم مالک مبنی بر کنار گذاشتن RoadMaps به‌عنوان برند فعلی، لازم است نام‌های قدیمی در مستندات، UI، Docker Service، Package Metadata، کلاس‌ها و مسیرهای عملیاتی به‌صورت مرحله‌ای اصلاح شوند. بااین‌حال تغییر نام نباید باعث شکستن Migration، Import یا API Contract شود؛ ابتدا Alias/Compatibility و سپس حذف کنترل‌شده لازم است.

---

## ۲۰. بلوغ فعلی در برابر چشم‌انداز بلندمدت

| قابلیت/حوزه | وضعیت قابل اثبات از Snapshot | آنچه هنوز نباید ادعا شود |
|---|---|---|
| AIOS Core | Gateway، Agent، Tool، Memory، LLM، Policy و API موجود | سیستم‌عامل مستقل با کنترل کامل کل کسب‌وکارها |
| Cognitive Orchestration | Perception، Planner، RAHC، Hermes، Nexus | شناخت عمومی و خودمختاری نامحدود |
| Memory | چند Store و Context Resolver | حافظه پایدار، کاملاً ایزوله و بی‌خطا در Production |
| Human Governance | RBAC، Approval، Grant و PolicyGate | Founder-only Core Release Gate کامل |
| Self-Optimization | مسیردهی و مدیریت منابع و Learning Artifacts | بهینه‌سازی خودکار و اثبات‌شده کل مدل‌ها و معماری |
| Self-Engineering | Mission Runner محدود و تست/بازگشت | تغییر امن و مستقل همه معماری یا انتشار نسل جدید |
| Mobile Edge | Prototype چت محلی با llama.rn | کنترل موبایلی امن و کامل Core |
| Hardware | Telemetry/Control میزبان در کد | کنترل یکپارچه تجهیزات صنعتی/کارخانه |
| Agriculture | نشانه‌های داده/تحقیق عمومی | گلخانه هوشمند عملیاتی |
| Fabrication | ابزار ساخت صنعتی قابل اثبات نیست | سامانه یکپارچه CNC/3D/Laser/Ceramics |
| Robotics | زیرساخت عملیاتی اثبات نشده | ناوگان رباتیک یا کنترل ربات واقعی |
| Energy | زیرساخت عملیاتی اثبات نشده | مدیریت تولید/ذخیره/توزیع انرژی |
| Quant/Trading | Atlas، Calendar، Schema و Pluginهای محدود | موتور معاملات زنده End-to-End و قابل اتکا |
| Multi-Company | معماری آینده قابل طراحی است | Tenant/Company Isolation کامل در Core فعلی |

**نتیجه:** AZARK در حال حاضر یک هسته نرم‌افزاری شناختی/اجرایی در حال توسعه است که قابلیت‌هایی از Operator، Agent Runtime، Memory، Model Routing، Tool Governance و Local Control را گرد هم آورده است. «هلدینگ شناختی-صنعتی خودگردان» باید به‌عنوان چشم‌انداز و معماری آینده ثبت شود، نه وضعیت پیاده‌سازی ۳۰ نوامبر ۲۰۲۶.

---

## ۲۱. دفتر ریسک و اولویت اصلاح

اولویت‌ها بر مبنای اثر بالقوه و نزدیکی به عملیات حساس تعیین شده‌اند؛ نه احتمال آماری اندازه‌گیری‌شده.

| شناسه | شدت | موضوع | شواهد/اثر | اقدام لازم |
|---|---|---|---|---|
| AZK-R01 | **P0 بحرانی** | فقدان Founder Core Release Gate | سازوکار مالکانه مستقل برای جایگزینی/انتشار Core پیدا نشد | امضای مالک، Manifest Hash، Release Gate غیرقابل‌دورزدن و Rollback امضاشده |
| AZK-R02 | **P0 بحرانی** | مصرف‌نشدن Grant در Mission Write Boundary | Preflight PolicyGate هست؛ Write مستقیم انجام می‌شود | انتقال Write/Commit به Executor مرکزی و مصرف Grant در نقطه اثر |
| AZK-R03 | **P0 بحرانی** | مسیرهای موازی خارج از مرز یکپارچه اختیار | Codebase Edit و Hardware Apply مستقیم اجرا می‌شوند | حذف Direct Mutation؛ همه مسیرها از Policy/Trusted Executor عبور کنند |
| AZK-R04 | **P1 بالا** | Compose با Auth Fail-Closed ناسازگار | کلیدهای لازم به سرویس API نمی‌رسند و Edge مقدار توسعه‌ای دارد | Compose Profile و Secret Configuration صحیح + Smoke Test |
| AZK-R05 | **P1 بالا** | DB Compose به‌طور پیش‌فرض در Gateway مصرف نمی‌شود | `USE_DOCKER_DBS` پیش‌فرض false و در Compose تنظیم نشده | تعریف Profile پایدار و Health/Readiness صریح |
| AZK-R06 | **P1 بالا** | انتشار پورت DB/Vector/Graph روی Interfaceهای عمومی Host | Port Mapping بدون Loopback Bind | Bind Loopback یا Private Network و Firewall |
| AZK-R07 | **P1 بالا** | راه‌انداز پردازه‌های نامرتبط را Kill می‌کند | `fuser -k` و `pkill -9 -f` عمومی | PID ownership و Stop دقیق، بدون Kill عمومی |
| AZK-R08 | **P1 بالا** | فقدان هویت مستقل Owner و Tenant | RBAC مبتنی بر Key مشترک؛ Admin برابر Founder نیست | Principal هویت‌دار، Owner Key و Tenant/Company Boundaries |
| AZK-R09 | **P1 بالا** | حافظه با شناسه‌های ثابت و محتوای خام | Agent/Session ثابت، اهمیت ثابت ۰٫۹ | هویت واقعی، Redaction، Sensitivity و Promotion Policy |
| AZK-R10 | **P1 بالا** | Resource Router در خطای Governor به AVAILABLE برمی‌گردد | Fail-Open در انتخاب مسیر پرهزینه | Unknown/Unavailable و Fail-Closed برای D3 |
| AZK-R11 | **P1 بالا** | Audit/Approval/Grant عمدتاً حافظه‌ای | Restart می‌تواند رکوردهای مهم را از بین ببرد | Store پایدار، Transaction، Replay-safe recovery |
| AZK-R12 | **P1 بالا** | Logging خام Event Data | احتمال ثبت/پخش داده حساس در Log و WS | Redaction و Event Schema طبقه‌بندی‌شده |
| AZK-R13 | **P1 بالا** | MCP Wildcard و مسیرهای مطلق میزبان | دامنه Exposure گسترده و Portability پایین | Allowlist دقیق و Config قابل انتقال |
| AZK-R14 | **P1 بالا** | CI ممکن است Commit/Push کند | اسکریپت انتشار یک مرحله Verify و Push دارد | Verify/Commit/Push جدا؛ Push فقط با تأیید صریح |
| AZK-R15 | **P1 بالا** | تأیید جمعی تمام Learning Artifactها | `approve-all` و `--approve-learnings` | بررسی تک‌Artifact و Promotion محدود/Versioned |
| AZK-R16 | **P2 متوسط** | Mobile Model در ZIP نیست | GGUF و Bundle تضمین نشده | Model Manifest، Download/Provisioning امن و Hash |
| AZK-R17 | **P2 متوسط** | BFF Session فاقد احراز هویت فردی و اعتبارسنجی عمر Token | Session امضاشده اما بدون Login/Identity کامل | Owner Login/Passkey و Expiry Validation |
| AZK-R18 | **P2 متوسط** | پسوند keystore در Denylist نیست | `debug.keystore` در آرشیو وجود دارد | Block extension و حذف از بسته انتشار |
| AZK-R19 | **P2 متوسط** | نبود Lockfile و Image Pin | نصب و Build ممکن است Drift کند | Lockfile و Image Digest |
| AZK-R20 | **P2 متوسط** | README ناقص و نام‌گذاری قدیمی | Encoding و Legacy Strings | Documentation Canonical و Migration نام‌ها |
| AZK-R21 | **P2 متوسط** | بلوغ صنعتی اثبات نشده | پروتکل‌ها و محصولات صنعتی در Snapshot نیستند | تعریف پروژه‌های جداگانه و Simulation/HIL پیش از Claim |
| AZK-R22 | **P2 متوسط** | دو CI با دامنه متفاوت | اختلاف Coverage و عملیات | Canonical CI و Wrapper رسمی |

---

## ۲۲. برنامه اصلاح و توسعه پیشنهادی

### موج صفر: ایمن‌سازی فوری پیش از خودمختاری بیشتر (۰ تا ۷ روز کاری)

1. غیرفعال نگه‌داشتن هر قابلیت خودمهندسی غیرنظارتی تا اصلاح مصرف Grant.
2. غیرفعال کردن Hardware Apply مستقیم یا محدود کردن آن به Dry Run/Allowlist کم‌ریسک تا زمان اتصال به Trusted Executor.
3. اصلاح `run_azark.sh` تا فقط PIDهای همان اجرای خود را مدیریت کند؛ حذف `pkill` و `fuser -k` عمومی.
4. اصلاح Compose: کلیدهای تصادفی معتبر از Secret File/Environment، حذف Placeholderهای ثابت، Bind پورت‌ها به Loopback و فعال کردن Profile دیتابیس پایدار به‌شکل صریح.
5. رفع Fail-Open در Resource Router.
6. بررسی `debug.keystore` و حذف آن از Artifactهای قابل اشتراک؛ در صورت استفاده تولیدی، چرخش کلید.
7. Redaction داده Event و Memory پیش از Logging/Storage.

### موج یک: یکپارچه‌سازی هسته اختیار و داده (۱ تا ۳ هفته)

1. ایجاد یک `TrustedExecutionBoundary` واحد برای Tool، Codebase Edit، Mission Runner، Hardware و MCP.
2. مصرف اتمیک Grant در مرز اثر؛ Grant برای Write، Commit، Deploy و Core Release تفکیک شود.
3. انتقال Pending Approval و Trusted Grant Registry به Storage پایدار و تراکنشی.
4. تعیین شناسه‌های حقیقی Actor/Agent/Session/Task/Tenant در حافظه.
5. ساخت مدل Sensitivity، Retention، Deletion و Promotion برای Memory.
6. تعریف Health/Readiness واقعی به تفکیک سرویس.
7. یکپارچه‌سازی Kernel و Nexus یا تعیین تکلیف روشن Kernel به‌عنوان abstraction غیرفعال.
8. Canonical کردن Event Bus و Source of Truth برای Task/Approval.

### موج دو: کنترل انتشار و کیفیت مهندسی (۳ تا ۶ هفته)

1. ساخت Founder Identity مستقل از Role عمومی Admin.
2. تعریف امضای دیجیتال برای Core Release Manifest و Artifact Hash.
3. طراحی Release Approval مستقل، شامل پیش‌نمایش Diff، تست، Provenance، امضا و Rollback.
4. جدا کردن Verify، Commit، Merge، Push و Deploy.
5. Canonical کردن CI و افزودن Security/Policy tests برای مسیرهای مستقیم.
6. افزودن Lockfileهای Backend/Frontend/Mobile/Rust و Pin کردن Imageها.
7. حذف و جایگزینی نام‌های قدیمی RoadMap در لایه‌های داخلی، با Migration کنترل‌شده.
8. بازنویسی README و ایجاد Runbook نصب، Backup، Restore، Recovery و Incident Response.

### موج سه: تثبیت محصول Core و Edge (۶ تا ۱۲ هفته)

1. تعریف قرارداد رسمی `Core API`، `Capability API`، `Memory Contract` و `Event Contract`.
2. ساخت Mobile Pairing و کنترل محلی/راه‌دور با Auth و Capability محدود.
3. ساخت چرخه نصب/به‌روزرسانی مدل با Manifest، Checksum و Resource Policy.
4. اجرای تست End-to-End از UI تا Agent/Tool و ثبت Event/Audit.
5. سنجش کیفیت RAG با Golden Dataset، Citation و Regression.
6. تست Recovery از قطع برق، قطع شبکه، Restart DB و خراب شدن Store.
7. بنچمارک تکرارپذیر روی سخت‌افزار هدف و ثبت داده خام.

### موج چهار: توسعه صنعتی، نه صرفاً توسعه نام محصول

هر واحد صنعتی باید قبل از معرفی به‌عنوان محصول، حداقل این موارد را داشته باشد:

- مسئله/فرآیند واقعی و مالک کسب‌وکار
- سناریوی عملیاتی و مرز ایمنی
- Hardware/Protocol Adapter و Simulation
- کنترل دسترسی و Audit اختصاصی
- مدیریت داده و Tenant Boundary
- KPI عملیاتی و معیار پذیرش
- مسیر Backup/Recovery و Offline Mode

به این ترتیب، نام‌هایی مانند Agro، Fabrication، Robotics و Energy فقط زمانی از چشم‌انداز به محصول تبدیل می‌شوند که شواهد عملیاتی مستقل وجود داشته باشد.

---

## ۲۳. معماری هدف پیشنهادی با تفکیک مالکیت و اختیار

```text
FOUNDER / OWNER IDENTITY
        │
        ├── signs Core Release Manifest
        └── controls irreversible ownership decisions
        │
        ▼
PARENT HOLDING / GOVERNANCE LAYER
        │
        ├── IP / Capital / Strategy / Legal Ownership
        ├── Company & Tenant Registry
        └── Group Policy / Risk / Audit
        │
        ▼
SHARED COGNITIVE INFRASTRUCTURE
        │
        ├── Core Runtime / Model Gateway / Memory
        ├── Nexus / Hermes / Agent & Task Runtime
        ├── Capability & Skill Registry
        ├── Resource Governor
        ├── PolicyGate / Trusted Execution Boundary
        └── Event / Audit / Identity / Tenant Services
        │
        ▼
OPERATING SYSTEM / CONTROL PLANE
        │
        ├── Observe / Understand / Diagnose / Verify
        ├── Plan / Coordinate / Execute / Monitor
        └── Approval Queue / Operations / Recovery
        │
        ▼
ISOLATED OPERATING COMPANIES & PRODUCTS
        ├── Mobile / Edge
        ├── Research / Quant
        ├── Agriculture
        ├── Fabrication / Manufacturing
        ├── Robotics / Automation
        └── Energy
```

### اصول غیرقابل‌مذاکره این معماری

1. مدل هوشمند، اختیار نمی‌آفریند؛ فقط در محدوده Capability مجاز پیشنهاد/اجرا می‌کند.
2. Shared Core به‌معنای دسترسی آزاد شرکت‌ها به داده یکدیگر نیست.
3. هر شرکت/محصول، Tenant، Scope، Audit و Resource Policy مستقل دارد.
4. کنترل فیزیکی باید Interlock و Safety Layer مستقل از LLM داشته باشد.
5. هسته مرکزی بدون تأیید مستقیم Founder قابل Release/Replace نیست.
6. توسعه خودکار باید در Sandbox/Branch جدا انجام شود و انتشار با اجرای خودکار یکی نباشد.
7. Offline-First باید به‌معنای قابلیت کار در قطع شبکه با Sync کنترل‌شده باشد، نه صرفاً داشتن مدل محلی.
8. هیچ Fallback نباید بدون نمایش Degraded State به کاربر، پایداری یا امنیت کامل را وانمود کند.

---

## ۲۴. چک‌لیست پذیرش برای نسخه بعدی

### امنیت و حاکمیت

- [ ] Founder Principal مستقل از ADMIN ایجاد شده باشد.
- [ ] Core Release Manifest شامل Version، Hash، SBOM و امضا باشد.
- [ ] مسیر Release بدون امضای معتبر Founder از CI/CD/Runtime عبور نکند.
- [ ] Mission Runner Grant را در مرز Write مصرف کند.
- [ ] Commit/Push/Deploy و Core Release گیت‌های مستقل داشته باشند.
- [ ] Codebase Edit و Hardware Apply از Trusted Executor عبور کنند.
- [ ] Approval و Grant بعد از Restart باقی بمانند و Replay-safe باشند.
- [ ] تمام Eventها پیش از Log/WS/Memory Redact شوند.

### منابع، داده و عملیات

- [ ] `USE_DOCKER_DBS` و Profile دیتابیس صریح و مستند باشند.
- [ ] Health/Readiness هر Store واقعی باشد.
- [ ] Fallback فقط با وضعیت Degraded شفاف مجاز باشد.
- [ ] Memory Identity و Tenant جداسازی شده باشند.
- [ ] Backup/Restore و Recovery آزمایش شده باشند.
- [ ] Model Router در وضعیت Resource Unknown Fail-Closed عمل کند.

### مهندسی و انتشار

- [ ] Lockfileهای تمام زبان‌ها و پکیج‌ها موجود باشند.
- [ ] Docker Imageها Pin شده باشند.
- [ ] CI Canonical و اجرای Push جدا باشد.
- [ ] هیچ Script عملیاتی PID نامرتبط را Kill نکند.
- [ ] Rust Build و Mobile Build در CI مشخص اجرا شوند.
- [ ] تست‌های منفی برای Policy Bypass و Founder Gate وجود داشته باشند.

### محصول و توسعه آینده

- [ ] قرارداد Mobile Pairing و Control تعریف شده باشد.
- [ ] فایل‌های وزن مدل با Manifest/Hash مدیریت شوند.
- [ ] ادعاهای صنعتی فقط با Adapter و تست واقعی ثبت شوند.
- [ ] Company/Tenant Boundary برای تمام محصولات وجود داشته باشد.
- [ ] گزارش وضعیت محصول، Implemented/Designed/Validated را جدا کند.

---

## ۲۵. دفتر شواهد و مسیرهای اصلی بررسی

این فهرست برای بازبینی مستقیم کد و پیگیری تغییرات بعدی است. شماره خطوط زیر از همین Snapshot خوانده شده‌اند و با تغییر فایل‌ها ممکن است جابه‌جا شوند.

| موضوع | مسیر اصلی | محدوده/یادداشت |
|---|---|---|
| Composition Root و Startup | `backend/azark_backend/api/server.py` | خطوط ۴۳–۱۲۷؛ Auth، Gateway، Event Bridge، DB Fallback |
| Routerهای API | `backend/azark_backend/api/server.py` | خطوط ۱۵۵–۱۸۵ |
| Auth/RBAC | `backend/azark_backend/core/security/api_auth.py` | Role، Key Validation، HMAC Compare، WebSocket Auth |
| Nexus Composition | `backend/azark_backend/nexus/application/gateway.py` | Initialization، Stores، Agents، Tools، LLM، Hermes |
| Mission Runner | `backend/azark_backend/core/operator/mission_runner.py` | خطوط ۵۶۴ به بعد: Policy Preflight و Write؛ توابع Verification/Commit در همان فایل |
| Autonomous Run Manager | `backend/azark_backend/core/operator/autonomous_manager.py` | Lifecycle، Worktree، Thermal Guard، Approval و Events |
| Trusted Grant | `backend/azark_backend/core/security/execution_context.py` | Fingerprint، ApprovalGrant، Registry و Consume |
| Hardware API | `backend/azark_backend/api/v1/hardware_router.py` | خطوط ۶۹–۱۱۰: Role/Allowlist و اجرای مستقیم Tool |
| Codebase Graph | `backend/azark_backend/api/v1/codebase_graph_router.py` | خطوط ۱۳۳–۱۶۷: Safe Path; مسیر Edit در ادامه فایل |
| BFF Security | `frontend/azark_frontend/lib/bff/securityGuard.ts` | خطوط ۲۴–۷۷ و ۷۹–۱۹۳ |
| Mobile Brain | `haven_mobile/src/core/llm/BrainEngine.ts` | نام مدل، llama.rn و Context |
| Mobile UI | `haven_mobile/App.tsx` | رابط چت محلی |
| Docker Compose | `backend/azark_backend/docker-compose.yml` | سرویس‌ها، پورت‌ها، Environment و DB |
| Dockerfile | `backend/azark_backend/Dockerfile` | Base Image، نصب و Uvicorn |
| Startup Script | `run_azark.sh` | خطوط ۵۹–۸۵، ۱۰۵–۱۲۹، ۱۳۱–۱۹۰ |
| CI/Push | `backend/azark_backend/azark_ci_push.sh` | خطوط ۴۸–۱۶۳ و ادامه Option/Commit/Push |
| Learning Feedback | `backend/azark_backend/core/learning/ci_feedback.py` | ثبت Artifact و `approve-all` |
| Compound Engine | `backend/azark_backend/core/learning/compound.py` | نوع‌های Artifact مصرفی |
| Memory Manager | `backend/azark_backend/core/memory/manager.py` | Event Subscription و Identity ثابت |
| Model Router | `backend/azark_backend/core/llm/router.py` | خطوط ۱۲۳–۱۳۹: Resource Fallback |
| MCP Configuration | `backend/azark_backend/core/mcp/mcp_servers.json` | Server Inventory، Wildcard و مسیرها |
| وضعیت ۲۶ نوامبر | `docs/status/PROGRESS_2026-11-26.md` | DOC-REPORTED |
| E2E چهل‌دقیقه‌ای | `docs/handovers/HANDOVER_20261126_E2E_40M.md` | DOC-REPORTED؛ اجرای مجدد نشده |
| MCP Wiring M0–M7 | `docs/AZARK_OS_MCP_WIRING_REPORT_M0_M4_2026-11-20.md` و M5–M7 | DOC-REPORTED؛ Git در ZIP نیست |
| UI/UX Audit | `docs/audits/AZARK_OS_UI_UX_AUDIT_2026-11-13.md` | یافته‌های تاریخی UI |

---

## ۲۶. جمع‌بندی نهایی

AZARK در ۳۰ نوامبر ۲۰۲۶ یک پایه نرم‌افزاری جدی برای یک سیستم شناختی و اجرایی محلی دارد: Gateway و Orchestration، Agent Runtime، Model Routing، Memory، Tools، Policy، MCP، داشبورد و نمونه Mobile Edge. مهم‌ترین دستاورد معماری آن، کنار هم قرار دادن شناخت، اجرای ابزار و حاکمیت است؛ یعنی سیستم تنها به تولید پاسخ محدود نشده و برای مدیریت Task، کنترل ابزار و مشاهده وضعیت نیز زیرساخت دارد.

اما وضعیت فعلی هنوز «یک سیستم خودگردان صنعتی چندشرکتی با اختیار کنترل همه‌چیز» نیست. بخش‌هایی از هدف در قالب کد و برخی گزارش‌های تست/بنچمارک وجود دارند؛ برخی قابلیت‌ها محدود و آزمایشی‌اند؛ و حوزه‌های صنعتی عمدتاً چشم‌اندازند. مهم‌تر از کمبود قابلیت، ناهمسانی مرزهای اختیار است: PolicyGate و Trusted Grant در هسته وجود دارند، اما همه مسیرهای حساس به‌طور واحد از آن عبور نمی‌کنند.

توصیه نهایی این ممیزی این است که گام بعدی پروژه نه اضافه‌کردن عامل‌ها و Toolهای بیشتر، بلکه **بستن مرز اختیار، تثبیت داده پایدار، ساخت Founder Core Release Gate، یکپارچه‌کردن مسیرهای اجرایی، و قابل‌بازتولید کردن CI/Deployment** باشد. پس از آن، افزایش خودمختاری Self-Engineering و توسعه Mobile/Industrial بر پایه‌ای قابل اعتمادتر انجام می‌شود.

**وضعیت ثبت‌شده در این سند:** Snapshot مورخ ۳۰ نوامبر ۲۰۲۶؛ بررسی ایستا؛ بدون اجرای مجدد سرویس‌ها یا تست‌ها.
