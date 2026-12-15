/* eslint-disable @typescript-eslint/no-require-imports -- CommonJS supports the Node TypeScript test loader. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const Module = require("node:module");
const path = require("node:path");
const test = require("node:test");
const ts = require("typescript");

const projectRoot = path.resolve(__dirname, "..");
const originalResolveFilename = Module._resolveFilename;
Module._resolveFilename = function (request, parent, isMain, options) {
  const resolvedRequest = request.startsWith("@/")
    ? path.join(projectRoot, request.slice(2))
    : request;
  return originalResolveFilename.call(this, resolvedRequest, parent, isMain, options);
};

require.extensions[".ts"] = (module, filename) => {
  const source = fs.readFileSync(filename, "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      esModuleInterop: true,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
    fileName: filename,
  });
  module._compile(compiled.outputText, filename);
};

const { resolveChatDispatchRoute, formatHealthReport } = require("../services/chatDispatchService.ts");

test("auto mode routes Persian and English conversation to local fast chat", () => {
  assert.equal(resolveChatDispatchRoute("فارسی صحبت کن"), "fast_chat");
  assert.equal(resolveChatDispatchRoute("What is the difference between a star and a planet?"), "fast_chat");
  assert.equal(resolveChatDispatchRoute("Tell me a short story about a lighthouse."), "fast_chat");
});

test("auto mode keeps workspace, code, diagnostics, and plans on the operator route", () => {
  assert.equal(resolveChatDispatchRoute("Read backend/README.md"), "operator_task");
  assert.equal(resolveChatDispatchRoute("فایل README.md را بخوان"), "operator_task");
  assert.equal(resolveChatDispatchRoute("Show git status"), "operator_task");
  assert.equal(resolveChatDispatchRoute("Run pytest tests/security"), "operator_task");
  assert.equal(resolveChatDispatchRoute("Diagnose why the database is offline"), "operator_task");
  assert.equal(resolveChatDispatchRoute("Check system health"), "health_snapshot");
  assert.equal(resolveChatDispatchRoute("سلامت سیستم را بررسی کن"), "health_snapshot");
  assert.equal(resolveChatDispatchRoute("یک بررسی سلامت سیستم انجام بده"), "health_snapshot");
  assert.equal(resolveChatDispatchRoute("بررسی وضعیت سیستم"), "health_snapshot");
  assert.equal(resolveChatDispatchRoute("گزارش سلامت"), "health_snapshot");
  assert.equal(resolveChatDispatchRoute("Plan a safe migration"), "operator_task");
});

test("auto mode routes branch/performance optimization prompts to operator (Layer 2A regression)", () => {
  assert.equal(
    resolveChatDispatchRoute("Go to branch optimizer and optimize the performance of system."),
    "operator_task"
  );
  assert.equal(resolveChatDispatchRoute("Switch to branch optimizer and check git diff"), "operator_task");
  assert.equal(resolveChatDispatchRoute("Optimize the performance of the backend service"), "operator_task");
  assert.equal(resolveChatDispatchRoute("Build and deploy the project"), "operator_task");
  assert.equal(resolveChatDispatchRoute("Fix the failing test and refactor the file"), "operator_task");
  assert.equal(resolveChatDispatchRoute("Analyze the repository and audit docker ports"), "operator_task");
  assert.equal(resolveChatDispatchRoute("Enqueue a mission in the mission queue"), "operator_task");
});

test("auto mode routes Persian operational prompts to operator (Layer 2A regression)", () => {
  assert.equal(resolveChatDispatchRoute("یه بررسی از سیستم انجام بده"), "operator_task");
  assert.equal(resolveChatDispatchRoute("گیت را بررسی کن و به برنچ optimizer برو"), "operator_task");
  assert.equal(resolveChatDispatchRoute("عملکرد سیستم را بهینه کن"), "operator_task");
  assert.equal(resolveChatDispatchRoute("رم و پروسس‌ها را بررسی کن"), "operator_task");
  assert.equal(resolveChatDispatchRoute("داکر را چک کن و گزارش بده"), "operator_task");
  assert.equal(resolveChatDispatchRoute("شاخه optimizer را checkout کن"), "operator_task");
  assert.equal(resolveChatDispatchRoute("یک مأموریت جدید در صف تسک‌ها اجرا کن"), "operator_task");
  assert.equal(resolveChatDispatchRoute("فایل پروژه را دیباگ کن"), "operator_task");
});

test("auto mode keeps pure conversational Persian and English prompts on fast chat", () => {
  assert.equal(resolveChatDispatchRoute("یه داستان کوتاه درباره ستاره‌ها بگو"), "fast_chat");
  assert.equal(resolveChatDispatchRoute("تفاوت بین سیاره و ستاره چیست؟"), "fast_chat");
  assert.equal(resolveChatDispatchRoute("هوا امروز گرم است"), "fast_chat");
  assert.equal(resolveChatDispatchRoute("Explain how photosynthesis works"), "fast_chat");
  assert.equal(resolveChatDispatchRoute("Write a poem about the moon"), "fast_chat");
});

test("auto mode keeps explicit system-health phrasing on the health snapshot route", () => {
  assert.equal(resolveChatDispatchRoute("یه بررسی سلامت سیستم انجام بده"), "health_snapshot");
  assert.equal(resolveChatDispatchRoute("Check system health"), "health_snapshot");
});

test("explicit chat, operator, and plan modes remain authoritative", () => {
  assert.equal(resolveChatDispatchRoute("Read backend/README.md", "chat"), "fast_chat");
  assert.equal(resolveChatDispatchRoute("سلام", "operator"), "operator_task");
  assert.equal(resolveChatDispatchRoute("Tell me a joke", "plan"), "operator_task");
});

test("health report maps live overview ai_core/hardware/security fields accurately", () => {
  const overview = {
    ai_core: {
      state: "ACTIVE_STREAM",
      active_ws_clients: 2,
      ollama_runtime: {
        online: true,
        loaded: [{ name: "qwen3:1.7b" }],
        installed: [{ name: "qwen3:1.7b" }],
      },
      queue: { active_jobs: 1, waiting_jobs: 3, max_queue_size: 5 },
      readiness: { status: "healthy" },
    },
    hardware: {
      cpu_percent: 12.4,
      cpu_cores: 8,
      ram_used_mb: 8192,
      ram_total_mb: 16384,
      ram_percent: 50,
      disk_percent: 61,
      gpu: {
        available: true,
        vram_used_mb: 2048,
        vram_total_mb: 4096,
        vram_percent: 50,
        temp_c: 54,
        pstate: "P8",
      },
    },
    security: { effective_profile: "sentinel_strict" },
  };

  const en = formatHealthReport(overview, false);
  assert.match(en, /Kernel Readiness:\*\* `ACTIVE_STREAM`/);
  assert.match(en, /Active WebSocket clients: `2`/);
  assert.match(en, /Ollama Runtime:\*\* `Online \(qwen3:1.7b\)`/);
  assert.match(en, /Inference Queue \(AirLLM\):\*\* active `1` · waiting `3`/);
  assert.match(en, /Sentinel Egress Posture:\*\* `SENTINEL_STRICT`/);
  assert.match(en, /GPU & VRAM:\*\* `2\.0 \/ 4\.0 GB \(50%\) · 54°C · P8`/);
  assert.doesNotMatch(en, /Kernel Readiness:\*\* `UNKNOWN`/);
  assert.doesNotMatch(en, /Ollama Runtime:\*\* `Offline`/);

  const fa = formatHealthReport(overview, true);
  assert.match(fa, /وضعیت هسته \(Kernel Readiness\):\*\* `ACTIVE_STREAM`/);
  assert.match(fa, /سرویس Ollama:\*\* `Online \(qwen3:1.7b\)`/);
  assert.match(fa, /سیاست شبکه \(Sentinel Egress\):\*\* `SENTINEL_STRICT`/);
});

test("health report reports offline/unavailable states from live overview shape", () => {
  const overview = {
    ai_core: {
      state: "IDLE",
      active_ws_clients: 0,
      ollama_runtime: { online: false, loaded: [], installed: [] },
      queue: { active_jobs: 0, waiting_jobs: 0 },
    },
    hardware: {
      cpu_percent: 3,
      cpu_cores: 4,
      ram_used_mb: 2048,
      ram_total_mb: 8192,
      ram_percent: 25,
      disk_percent: 40,
      gpu: { available: false },
    },
    security: { effective_profile: "offline" },
  };

  const en = formatHealthReport(overview, false);
  assert.match(en, /Kernel Readiness:\*\* `IDLE`/);
  assert.match(en, /Ollama Runtime:\*\* `Offline`/);
  assert.match(en, /GPU & VRAM:\*\* `Unavailable \/ Cold`/);
  assert.match(en, /Sentinel Egress Posture:\*\* `OFFLINE`/);
});
