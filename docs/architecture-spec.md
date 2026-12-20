# ARCHITECTURE_SPEC.md — AZARK Cognitive AI OS (نسخه یکپارچه)

> **وضعیت:** مرجع واحد معماری (Single Source of Truth) — جایگزین نسخه‌های تکراری ۱۷ دسامبر ۲۰۲۶ و هم‌راستاسازنده با نقشه راه ۱۵ دسامبر ۲۰۲۶\
> **تاریخ تدوین:** `2026-12-20`\
> **مخازن هدف:** `samanraeisi/azark-caios` و `samanraeisi/roadmap_os`\
> **پایه فعلی:** `v1.0.0-mit` (کامیت `b561698`)\
> **سقف سخت‌افزاری قطعی:** لپ‌تاپ تک‌نود با **14.8 GiB RAM قابل‌استفاده**، **4 GiB VRAM (NVIDIA RTX 2050)**، سازگاری دوگانه **Fedora 45** (GNOME 50 / Wayland) و **Windows 11**

---

## ۱. خلاصه تصمیم‌های معماری و حل تعارض اسناد

این سند تعارض‌های میان **«AZARK CAIOS Living Architecture Roadmap»** (۱۵ دسامبر ۲۰۲۶) و دو نسخه یکسان **«معماری سیستم ایجنتیک بازطراحی پروژه»** (۱۷ دسامبر ۲۰۲۶) را به نفع سخت‌افزار واقعی پروژه (**14.8 GiB RAM / 4 GiB VRAM**) حل می‌کند و دو موتور جدید **Colibri** و **AirLLM** را به صورت رسمی در لایه استنتاج محلی و `Priority GPU Arbiter` ادغام می‌کند.

### ۱.۱ چهار قید غیرقابل‌مذاکره (Non-Negotiable Invariants)

1. **حریم خصوصی Local-First (`D0–D3`):** داده‌های سطح `D3` هرگز ماشین را ترک نمی‌کنند (`LOCAL_ONLY`).
2. **امنیت Fail-Closed (`intelligence != authority`):** هیچ مدل زبانی اجازه تأیید خودکار عملیات Tier 2/3 ندارد؛ تأیید صوتی (`Voice-No-Approval`) ممنوع است و عملیات حساس نیازمند تأیید فیزیکی/رمزنگاری‌شده مالک (`Ed25519 Founder Gate` یا Passkey) است.
3. **بدون قفل‌شدگی فروشنده (No Vendor Lock-in):** هسته سیستم تحت لایسنس **MIT** باقی می‌ماند؛ ابزارهای BSL/AGPL در هسته رد می‌شوند.
4. **عدم دستکاری سیستم‌عامل میزبان:** هیچ تغییری در PAM، فایروال پایه یا نشست ورود (login session) Fedora 45 / Windows 11 مجاز نیست.

### ۱.۲ جدول حل تعارض میان دو سند قبلی

| مؤلفه | نقشه راه ۱۵ دسامبر | سند بازطراحی ۱۷ دسامبر | تصمیم نهایی در `ARCHITECTURE_SPEC.md` |
| :--- | :--- | :--- | :--- |
| **ارکستراسیون بادوام** | `DBOS` روی PostgreSQL موجود | `Restate` یا `Hatchet` + `NATS JetStream` | **پذیرش `DBOS` (`dbos-transact-py`)** و **رد `Restate`** (لایسنس BSL 1.1) و `NATS JetStream` (مصرف رم اضافه). |
| **مدل‌های محلی اصلی** | `Qwen3.5-4B` و `Qwen3.5-2B` با `q8_0` | مدل‌های `9B` تا `35B` روی `16–128 GiB VRAM` | **حفظ `Qwen3.5-4B/2B`** برای لایه تعاملی؛ **افزودن `Colibri`** برای MoE/ترنری کم‌رم و **`AirLLM`** برای پردازش سنگین آفلاین. |
| **پروتکل تعامل UI** | PWA + Tailscale Serve + ntfy | `AG-UI` (HTTP POST + SSE/WS) + HITL | **ادغام هر دو:** `AG-UI` به عنوان قرارداد استریم رویداد روی `Tailscale Serve` و PWA. |
| **مدیریت ابزار MCP** | SHA-256 Hash Pinning (ضد OWASP MCP03) | Progressive Disclosure / Code Mode | **ادغام هر دو:** پین‌کردن هش SHA-256 + بارگذاری تدریجی (`Code Mode`) برای جلوگیری از تورم توکن. |
| **مستندات و مهارت‌ها** | `SKILL.md` داخل Git با تأیید مالک | ۴ لایه Markdown + حداکثر ۲–۳ مهارت فعال | **پذیرش ۴ لایه Markdown** (`AGENTS.md`, `DESIGN.md`, `SKILL.md`, `SPEC.md`) + سقف **۳ مهارت فعال هم‌زمان** (ضد `SkillClash`). |
| **ایزوله‌سازی اجرا** | `git worktree` + `bubblewrap` / `Sandlock` | `git worktree` + `bubblewrap` / Docker VRT | **پذیرش `git worktree` + `bubblewrap`** (در لینوکس) و ایزوله‌سازی دایرکتوری/پروسس در ویندوز ۱۱؛ Docker VRT فقط اختیاری و غیرمقیم. |
| **مانیتورینگ و مشاهده‌پذیری** | متریک‌های سبک و محلی | `Langfuse` / `Phoenix` کامل | **رد استقرار دائم Langfuse/Phoenix** (رم زیاد)؛ استفاده از OpenTelemetry سبک + جدول رویداد در PostgreSQL و فعال‌سازی Phoenix فقط در حالت دیباگ. |

---

## ۲. معماری ۵ لایه یکپارچه (هم‌تراز با 14.8 GiB RAM / 4 GiB VRAM)

1. **لایه ۱ — کاربرد و تعامل (`Application & Interaction`):**

   * پوسته دسکتاپ/وب دو‌زبانه (`AZARK OS — Hybrid UI Shell` با RTL فارسی و LTR انگلیسی)، `AZARK CODE` (بازبرندسازی‌شده از `azark-shell-tui`)، و `AZARK PWA` روی موبایل.
   * ارتباط استریم از طریق `AG-UI` (HTTP POST + SSE/WS)، کارت‌های HITL با رتبه‌بندی ریسک (سطح ۰ تا ۳)، و Diff بصری پیش از ادغام کد.
   * پل موبایل بدون پورت باز: `Tailscale` + `tailscale serve` (`~45 MiB RAM`) + `ntfy` بدون محتوای حساس (`~20 MiB RAM`) + تأیید WebAuthn StrongBox Passkey (با TOTP به عنوان پشتیبان).
   * **رد شده برای D2/D3:** Cloudflare Tunnel (TLS MITM) و Telegram Bot API (فقدان E2EE).

2. **لایه ۲ — ارکستراسیون بادوام، کانتکست و حاکمیت (`Durable Orchestration & Context`):**

   * ۳ حلقه رویدادمحور:
     * **حلقه سریع عملیاتی (0% LLM):** `PostgreSQL LISTEN/NOTIFY` + D-Bus/inotify/journald (لینوکس) یا رویدادهای معادل سیستمی (ویندوز)، اجرا تحت `azark-worker.service` با سقف `MemoryHigh=2G` و `Nice=10`.
     * **حلقه شناختی وظیفه:** `DBOS` روی همان PostgreSQL موجود + **`Priority GPU Arbiter`** برای تخصیص تک‌مدل VRAM.
     * **حلقه تثبیت و خودبهبودی شبانه:** فقط زمانی اجرا می‌شود که دستگاه به **برق AC** متصل باشد، حداقل **۱۵ دقیقه بیکار** باشد و دمای GPU زیر **70°C** بماند.
   * **۴ لایه مستندسازی Markdown:** `AGENTS.md` (قوانین و حدود اختیارات)، `DESIGN.md` (توکن‌های `W3C DTCG 2025.10` / `Tailwind v4 @theme` و `WCAG 2.2 AA`)، `SKILL.md` (مهارت‌های رویه‌ای با کنترل نسخه Git)، و `SPEC.md` (تغییرات دلتا به سبک OpenSpec).
   * **سقف مهارت فعال:** حداکثر **۲ تا ۳ مهارت هم‌زمان** برای پیشگیری از پدیده `Skill Takeover` / `SkillClash`.

3. **لایه ۳ — هسته استنتاج محلی و حافظه شناختی (`Local Cognitive Core`):**

   * **استنتاج طبقه‌بندی‌شده ۳+۱ سطحی** (Ollama/llama.cpp + Colibri + AirLLM + دروازه حریم خصوصی `D0–D3` — جزئیات کامل در بخش ۳).
   * **حافظه سه‌هیبریدی ضد مسمومیت (`OWASP ASI06`):**
     * **PostgreSQL (append-only):** حافظه اپیزودیک و لاگ‌های حسابرسی.
     * **Neo4j + `getzep/graphiti`:** گراف دانش دوزمانه (bi-temporal).
     * **Qdrant:** بازیابی برداری معنایی همراه با HippoRAG 2 PPR.
     * **Git:** مهارت‌های رویه‌ای (`SKILL.md`).
     * **رد `Mem0`:** به دلیل افت دقت گزارش‌شده در v3 و حذف گراف در OpenMemory.
   * **خط لوله ضد مسمومیت ۴ مرحله‌ای:** جداسازی کانال ورودی (trusted در برابر untrusted)، فیلتر زمان نوشتن (`output_redactor.py`)، تثبیت در زمان خواب (sleep-time consolidation)، و ACL زمان بازیابی (`k=3–5` + تأیید مالک برای تغییر `SKILL.md`).

4. **لایه ۴ — دروازه حاکمیت MCP (`MCP Governance Gateway`):**

   * **SHA-256 Hash Pinning** روی تعریف ابزارها برای مقابله با `tool poisoning` و `rug pulls` (`OWASP MCP03`).
   * **Progressive Disclosure / Code Mode:** در حالت عادی فقط فهرست خلاصه و جست‌وجوگر ابزارها در کانتکست بارگذاری می‌شود تا از انفجار توکن (۳.۲۵× تا ۲۳۶× در حالت خام MCP) جلوگیری شود.
   * **ابزارهای تأییدشده کم‌مصرف:** `microsoft/playwright-mcp` (`--isolated`، مصرف VRAM صفر)، `coli mcp` (تشخیص سخت‌افزار و مدیریت مدل‌های Colibri)، ابزارهای آگاه از کد و سیستم طراحی؛ پل‌های کنترل موبایل (`GSConnect`, `Termux:API`, `scrcpy`, `Mobile-MCP`, `DroidRun`) به صورت پیش‌فرض **`enabled: false`** پشت گیت Tier 3.
   * **کنترل دسکتاپ:** در Fedora 45 / GNOME 50 از `agent-sh/computer-use-linux` (MIT، مبتنی بر AT-SPI2 + `xdg-desktop-portal`) و در Windows 11 از `Microsoft UFO²` (MIT، مبتنی بر UIA). رد `OmniParser v2.0.1` (AGPL-3.0 و ۴–۸ گیگابایت VRAM).

5. **لایه ۵ — ایزوله‌سازی سیستم‌عامل و سندباکس (`OS Isolation & Sandbox`):**

   * **لینوکس (Fedora 45):** `git worktree` جداگانه + `bubblewrap` (و در `v1.5` پشتیبانی از `Sandlock` / `rust-landlock`).
   * **ویندوز ۱۱:** `git worktree` + محدودیت مسیر و محیط مجازی ایزوله، همراه با پرهیز از فرض‌های POSIX (مسیرها، encoding و سیگنال‌ها).
   * **حفاظت در برابر حلقه معیوب:** `Doom-Loop Detector` + قطع‌کننده مدار سه‌حالته (Closed / Open / Half-Open).

---

## ۳. معماری استنتاج طبقه‌بندی‌شده و `Priority GPU Arbiter`

این بخش دقیقاً مشخص می‌کند که **Ollama/llama.cpp**، **Colibri** و **AirLLM** چگونه بدون تجاوز از سقف **4 GiB VRAM** و **14.8 GiB RAM** با یکدیگر همکاری می‌کنند.

### ۳.۱ شفاف‌سازی فرض درباره «کولیبری» (Colibri vs. Kolibri)

> **یادداشت نیازمند تأیید مالک:** در جست‌وجوی اسناد Drive و ایمیل‌ها هیچ اشاره‌ای به `Colibri`، `Kolibri` یا `کولیبری` ثبت نشده بود. در اکوسیستم هوش مصنوعی محلی سال ۲۰۲۶ دو پروژه هم‌نام وجود دارد:
>
> 1. **`JustVugg/colibri` (Colibrì — فرض اصلی این سند):** موتور استنتاج سلسله‌مراتبی به زبان C خالص (منتشرشده در ژوئیه ۲۰۲۶) که لایه‌های داغ را در GPU VRAM (CUDA/Vulkan)، لایه‌های نیمه‌گرم/متراکم را در RAM (با کش یادگیرنده LRU) و expertهای سرد مدل‌های MoE را از روی NVMe SSD می‌خواند و دارای سرور HTTP (`coli serve`) و سرور **MCP (`coli mcp`)** است. به دلیل هم‌خوانی مستقیم با لپ‌تاپ ۴ GiB VRAM / ۱۴.۸ GiB RAM و کار در کنار AirLLM، **این پروژه به عنوان معنای اصلی در معماری لحاظ شده است.**
> 2. **`Aleph Alpha Kolibri-1`:** مدل بازمتن MoE دوزبانه انگلیسی–آلمانی (۷۸.۱B کل / ۳.۴۶B فعال، Apache 2.0، اکتبر ۲۰۲۶). در صورت نیاز شما به `Kolibri-1`، این مدل را نیز می‌توان از طریق موتورهایی مثل `Colibri` یا `AirLLM` در لایه آفلاین اجرا کرد؛ **لطفاً تأیید کنید آیا منظور شما دقیقاً `JustVugg/colibri` بوده است.**

### ۳.۲ نقشه سطوح استنتاج و سهمیه منابع

| اولویت (`Arbiter`) | سطح (Tier) | موتور / ابزار | مدل‌های پیشنهادی | مصرف VRAM / RAM | کاربرد دقیق | وضعیت / محدودیت |
| :---: | :--- | :--- | :--- | :--- | :--- | :--- |
| **P0** | صوت محلی (بیدرنگ) | Speaches (Whisper/TTS) | مدل‌های سبک با `TTL=300` | موقت (تخلیه خودکار) | STT / TTS روی تقاضا | در حالت بیکاری نباید مقیم بماند (\~2 GiB صرفه‌جویی). |
| **P1** | **تعاملی و کم‌تأخیر** | `Ollama` / `llama.cpp` | `Qwen3.5-4B` (اصلی)، `Qwen3.5-2B` (روتر/تقطیر) | **3.42 GiB @16K** / **3.68 GiB @32K** (`q8_0`) | چت، ابزارزنی، برنامه‌ریزی کوتاه، ویرایش کد | **Proven/Shipping.** حداکثر ۱ مدل هم‌زمان (`NUM_PARALLEL=1`). |
| **P2** | **استنتاج سلسله‌مراتبی MoE / ترنری** | **`JustVugg/colibri`** (`coli serve` / `coli mcp`) | سبک مقیم: `Ternary-Bonsai-2-4B` (1.2–2.6 GB)، `LFM3-VL-2B` (از 2 GB RAM)، `Laya` / `GLiNER2.5-Decide`؛ نیمه‌سنگین: `Qwen3-Coder-30B-A3B` (از 7 GB RAM) و `Qwen3.6-35B-A3B` (از 10 GB RAM) | GPU برای لایه/expertهای داغ + RAM برای کش LRU + NVMe فقط در صورت سرریز | ۱) تصمیم‌گیری و دیداری سبک با رم کم، ۲) کدنویسی و استدلال عمیق‌تر با مدل‌های MoE که تماماً در VRAM جا نمی‌شوند | **Semi-Experimental.** روی ۱۴.۸ GiB RAM باید از بارگذاری هم‌زمان با مرورگر سنگین یا Ollama جلوگیری شود. |
| **P3** | **ظرفیت بالا / آفلاین / زمان خواب** | **`AirLLM`** (`lyogavin/airllm`) | مدل‌های dense یا frontier بزرگ (مثلاً `32B` / `70B`) با خواندن لایه‌به‌لایه از SSD | **\~3.7–4 GiB VRAM**؛ RAM متغیر برای بافر/کش | **فقط** خلاصه‌سازی دسته‌ای، تولید دیتای تقطیر، داوری عمیق شبانه، بازبینی معماری و آزمون‌های آفلاین | **Strictly Serialized / Offline.** هرگز نباید صف P0/P1 را مسدود کند. |
| **Fallback** | ابری با حریم خصوصی | `Hetzner Inference EU` (ISO 27001) | فقط داده‌های `D0/D1` (بدون داده `D3`) | ۰ محلی | وقتی تأخیر کم + هوش بزرگ لازم است و داده غیرحساس است | ترجیح بر `OpenRouter` (پس از رخداد ZDR نوامبر ۲۰۲۶). |

### ۳.۳ قوانین سخت‌گیرانه `Priority GPU Arbiter`

1. **قفل انحصاری GPU (`Exclusive VRAM Lease`):** در هر لحظه فقط **یکی** از موتورهای `Ollama`، `Colibri (CUDA/Vulkan)` یا `AirLLM` حق مالکیت GPU را دارد. پیش از تحویل به موتور بعدی، فرآیند قبلی باید مدل خود را تخلیه (`unload` / `keep_alive=0`) کند تا از OOM روی کارت **4 GiB RTX 2050** جلوگیری شود.
2. **سقف بودجه رم کل (۱۴.۸ GiB):**
   * پایه ۲۴/۷ بیکار: **\~5.27 GiB (35.6%)**
   * حالت تعاملی فعال (بدون مرورگر سنگین): **\~7.08 GiB (47.8%)**
   * حاشیه امن برای کارهای شبانه / Colibri / تست‌ها: **>7.4 GiB**
   * **قاعده قرمز:** اگر `MemAvailable < 2.5 GiB` شود، `Arbiter` به صورت خودکار اجرای **P2 (Colibri MoE)** و **P3 (AirLLM)** را متوقف/معوق می‌کند.
3. **پشتیبانی از پیش‌دستی (`Preemption`):** ورود هر درخواست **P0** (صوت) یا **P1** (تعاملی کاربر) باعث توقف کنترل‌شده کار **P3 (AirLLM)** در مرز لایه/درخواست فعلی و ثبت checkpoint در `DBOS` می‌شود.

### ۳.۴ ملاحظات فنی و هشدارهای واقعی `AirLLM` و `Colibri`

* **محدودیت سرعت و I/O در `AirLLM`:**
  * `AirLLM` مدل را لایه‌به‌لایه از دیسک می‌خواند؛ در تست‌های واقعی ۲۰۲۶ روی سیستم‌های مصرفی، حتی مدل‌های متوسط سرعتی حدود چند ثانیه تا ده‌ها ثانیه به ازای هر توکن دارند و بهره‌وری GPU می‌تواند به حدود **۶٪** برسد (گلوگاه واقعی: پهنای باند خواندن SSD و سربار هر لایه، نه توان RTX 2050).
  * روی ویندوز ۱۱، آنتی‌ویروس (Defender) می‌تواند سرعت خواندن فایل‌های بزرگ مدل را تا **۱۰ برابر** کاهش دهد؛ مسیر کش مدل باید در استثنائات اسکن آن‌تایم بررسی شود.
  * **استهلاک SSD:** عملیات `AirLLM` صرفاً **خواندن (Read-heavy)** است، اما برای جلوگیری از فشار حرارتی و thrashing حافظه، **هرگز نباید برای گفت‌وگوی تعاملی یا حلقه‌های ایجنتی پر-فراخوانی (multi-turn tool loops) استفاده شود.** جایگاه آن منحصراً کارهای تک‌مرحله‌ای آفلاین/شبانه (`AC power` + `idle`) است.
* **مزایا و حدود `Colibri` در این سیستم:**
  * `Colibri` برخلاف `AirLLM` فقط لایه‌های سرد را از دیسک می‌خواند و در مدل‌های MoE یا مدل‌های ترنری سبک (مثل `Ternary-Bonsai-2-4B`) بخشی از وزن‌ها را در GPU/RAM نگه می‌دارد و با **کش یادگیرنده LRU** در گفت‌وگوهای تکراری تأخیر شروع سرد را به شکل چشمگیری کاهش می‌دهد.
  * هنگام اجرای مدل‌های MoE بزرگ‌تر (`Qwen3-Coder-30B-A3B` یا `Qwen3.6-35B-A3B`) روی لپ‌تاپ ۱۴.۸ GiB RAM، باید بودجه RAM به دقت پایش شود و پیش از شروع، اپ‌های پرمصرف (مثل مرورگر چندتبه) بسته یا محدود شوند.

### ۳.۵ تنظیمات مرجع محیط اجرا (Env Config)

```bash
# --- Tier 1: Ollama / llama.cpp (4 GiB VRAM Safe Profile) ---
OLLAMA_MAX_LOADED_MODELS=1
OLLAMA_NUM_PARALLEL=1
OLLAMA_KEEP_ALIVE=5m
OLLAMA_FLASH_ATTENTION=1
OLLAMA_KV_CACHE_TYPE=q8_0

# --- Tier 0: Speaches Voice (On-Demand Unload) ---
WHISPER__TTL=300
TTS_MODEL_TTL=300

# --- Arbiter & Nightly Loop Guardrails ---
AZARK_VRAM_BUDGET_MIB=3800
AZARK_MIN_FREE_RAM_MIB=2560
AZARK_IDLE_MINUTES_FOR_BATCH=15
AZARK_MAX_GPU_TEMP_C=70
AZARK_REQUIRE_AC_POWER=true

# --- Tier 2 (Colibri) & Tier 3 (AirLLM) ---
AZARK_COLIBRI_ENABLED=true
AZARK_COLIBRI_DEFAULT_PROFILE="ram_safe"   # ternary-4b / decision / coder-30b-a3b (manual)
AZARK_AIRLLM_ENABLED=true
AZARK_AIRLLM_MODE="sleep_time_only"        # Never block P0/P1 interactive queue
```

---

## ۴. مرز میان «آماده استقرار (Proven/Shipping)» و «پژوهشی/تجربی (Experimental)»

| فاز / بازه | وضعیت | موارد مشمول |
| :--- | :--- | :--- |
| **v1.1 (هفته ۱–۳)** | **Proven / Shipping** | `azark-worker.service`، رفع باگ صوتی `inference_framework="onnx"`، `Tailscale Serve` + `ntfy` + PWA Passkey، تغییر نام به `AZARK CODE`، تنظیمات `Ollama q8_0` + `Qwen3.5-4B/2B`، پین‌کردن هش SHA-256 برای MCP، و تثبیت CI در `windows-latest`. |
| **v1.2 (هفته ۴–۷)** | **Proven / Shipping** | مهاجرت صف JSON به `DBOS` + `LISTEN/NOTIFY`، دروازه حریم خصوصی `D0–D3`، رفع باگ P1 `commit_ctx` در `mission_runner.py`، سندباکس `bubblewrap`، پیاده‌سازی نسخه پایه `Priority GPU Arbiter` (Ollama + Colibri سبک). |
| **v1.5 (هفته ۸–۱۲)** | **Shipping + Semi-Experimental** | یکپارچه‌سازی `core/learning/schemas.py`، اتصال `ci_feedback.py` به `CompoundEngine`، راه‌اندازی `Graphiti` روی Neo4j + HippoRAG 2 PPR + ACL، تثبیت شبانه + `DSPy/GEPA/ACE`، پروفایل `AirLLM` شبانه با چک‌پوینت `DBOS`، `computer-use-linux` / `UFO²` (opt-in)، تکمیل `haven_mobile`. |
| **v2.0 (آینده / سخت‌افزار جدید)** | **Experimental / Research** | کنترل جریان اطلاعات (IFC: `CaMeL`/`FIDES`/`Progent`/`Flowsh`)، `A-MemGuard`، میکرووی‌ام `Firecracker`، GPU TEE تاییدشده، و `FP8 GRPO` محلی (نیازمند ۱۶–۲۴ GiB VRAM). |

---

## ۵. بدهی‌های فنی شناخته‌شده و اولویت اصلاح (تا `2026-12-20`)

1. **خطای CI روی `windows-latest` (اولویت P0):** هر دو مخزن `samanraeisi/azark-caios` و `samanraeisi/roadmap_os` به‌صورت آینه‌ای اجرا می‌شوند. در بازه ۱۴ تا ۲۰ دسامبر، فرانت‌اند و `ubuntu-latest` همیشه سبز بوده‌اند اما `Backend offline tests (windows-latest)` از **۴ خطا (۱۴ دسامبر)** به **۱۰ خطا (کامیت‌های `6f8fe9e` / `e16f774` در ۲۰ دسامبر)** رسیده است. بررسی فوری لاگ GitHub Actions و تفکیک تست‌های وابسته به مسیر/مجوز/encoding لینوکس الزامی است.
2. **باگ P1 در `mission_runner.py`:** اصلاح `commit_ctx` مرتبط با `Founder Gate` پیش از فعال‌سازی حلقه خودبهبودی شبانه.
3. **تکرار شماها در `core/learning/schemas.py`:** حذف تعاریف تکراری `LearningType`، `LearningState` و `LearningArtifact`.
4. **ناسازگاری `ci_feedback.py` با `CompoundEngine`:** هم‌راستاسازی قرارداد ورودی/خروجی حلقه بازخورد CI.
5. **بدهی دیمون صوتی و موبایل:** رفع خطای `tflite` (`inference_framework="onnx"`) و پرکردن فایل خالی `modelManifest.ts` در `haven_mobile`.
6. **پراکندگی اسناد:** حذف یا آرشیوکردن نسخه تکراری Google Doc مورخ ۱۷ دسامبر پس از انتقال این `ARCHITECTURE_SPEC.md` به ریشه مخازن.

---

## ۶. منابع مرجع

* Google Drive: `AZARK CAIOS Living Architecture Roadmap` (۱۵ دسامبر ۲۰۲۶)
* Google Drive: `معماری سیستم ایجنتیک بازطراحی پروژه` (۱۷ دسامبر ۲۰۲۶ — ادغام‌شده و نسخه تکراری علامت‌گذاری‌شده)
* Google Drive: `applet_access_history.json` (`AZARK OS — Hybrid UI Shell` و `AZARK OS Motion Studio`)
* Gmail: لاگ‌های CI مخازن `samanraeisi/azark-caios` و `samanraeisi/roadmap_os` تا ۲۰ دسامبر ۲۰۲۶
* وب (ژوئیه–نوامبر ۲۰۲۶): مستندات رسمی `JustVugg/colibri` (`github.com/JustVugg/colibri`)، بنچمارک‌ها و یادداشت‌های انتشار `AirLLM` (`lyogavin/airllm`، `v3.1.0`) و گزارش معرفی `Aleph Alpha Kolibri-1` (اکتبر ۲۰۲۶).