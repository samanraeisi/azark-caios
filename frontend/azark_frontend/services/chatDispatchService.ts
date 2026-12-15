import { sendChatInstruction } from "@/services/chatApi";
import { submitOperatorTask, type OperatorTaskRecord } from "@/services/operatorApi";
import { fetchOverviewTelemetry } from "@/services/overviewApi";
import { bffFetch } from "@/lib/bff/clientFetch";

export type ChatDispatchMode = "auto" | "chat" | "operator" | "plan";

export type ChatDispatchRoute =
  | "direct_instruct"
  | "fast_chat"
  | "health_snapshot"
  | "operator_task";

export type DirectInstructResponse = Awaited<ReturnType<typeof sendChatInstruction>>;

export interface FastChatMessageTurn {
  role: "user" | "assistant";
  content: string;
}

export interface FastChatApiResponse {
  reply: string;
  model: string;
  usage?: Record<string, unknown> | null;
}

export type ChatDispatchResult =
  | {
      route: "direct_instruct";
      response: DirectInstructResponse;
      elapsedMs: number;
    }
  | {
      route: "fast_chat";
      reply: string;
      model: string;
      elapsedMs: number;
    }
  | {
      route: "health_snapshot";
      report: string;
      elapsedMs: number;
    }
  | {
      route: "operator_task";
      task: OperatorTaskRecord;
      elapsedMs: number;
    };

export interface DispatchChatOptions {
  mode?: ChatDispatchMode;
  locale?: string;
  targetAgent?: string;
  sessionId?: string;
  history?: FastChatMessageTurn[];
}

const DIRECT_INSTRUCT_MAX_CHARS = 16000;

const CASUAL_GREETING_PATTERN =
  /^(?:سلام|درود|سلامتی|صبح بخیر|شب بخیر|عصر بخیر|خوبی|چطوری|حالت چطوره|چه خبر|خسته نباشی|ممنون|مرسی|سپاس|باشه|اوکی|چاکرم|قربانت|hi|hello|hey|yo|good morning|good evening|good afternoon|how are you|how's it going|what's up|thanks|thank you|ok|okay)(?:[\s!؟?.,،]+(?:عزیزم|داداش|رفیق|آزارک|azark|چطوری|خوبی|حالت چطوره|حالتون چطوره|چه خبر|ممنون|مرسی|there|azark|friend|how are you|bro|mate))*[\s!؟?.,،]*$/i;

const SYSTEM_HEALTH_PATTERN =
  /(?:ارزیابی اولیه(?: از)? سیستم|بررسی سلامت|بررسی وضعیت سیستم|گزارش سلامت|سلامت(?: کل)? سیستم|وضعیت سلامت|وضعیت سرویس|چک سلامت|check\s+(?:azark(?:\s+os)?\s+)?(?:system|runtime)\s+health|system\s+health(?:\s+check)?|initial\s+system\s+(?:assessment|check|audit)|runtime\s+health)/i;

const OPERATOR_INTENT_PATTERN =
  /(?:فایل|کد|گیت|کامیت|تست|دیتابیس|اسکریپت|پوشه|ساخت|بساز|ویرایش|پچ|اجرا|بنچمارک|ترمینال|شل|دستور|فضای کار|محیط کار|مخزن|پروژه|عیب.?یابی|اشکال.?زدایی|تشخیص|برنامه.?ریزی|پلن|بررسی|سیستم|شاخه|برنچ|بهینه|عملکرد|پروسس|داکر|دیباگ|گزارش|مأموریت|تسک|(?<![\u0600-\u06FF])رم(?![\u0600-\u06FF])|\b(?:file|files|code|git|commit|pytest|test|tests|database|script|folder|directory|workspace|worktree|repository|repo|project|terminal|shell|command|diagnos(?:e|tic|tics)|debug|plan|implement|edit|patch|create|delete|read|open|list|review|branch|checkout|diff|optimiz(?:e|es|ed|ing|ation)|optimis(?:e|es|ed|ing|ation)|performance|system|check|audit|service|services|docker|ports?|build|deploy|mission|queue|fix|refactor|analyz(?:e|es|ed|ing)|analys(?:e|es|ed|ing))\b|\b(?:run|search|inspect)\s+)/i;

export function isCasualGreeting(instruction: string): boolean {
  const cleaned = instruction.trim();
  if (!cleaned || cleaned.length > 90) return false;
  if (OPERATOR_INTENT_PATTERN.test(cleaned)) return false;
  return CASUAL_GREETING_PATTERN.test(cleaned);
}

export function isSystemHealthQuery(instruction: string): boolean {
  const cleaned = instruction.trim();
  if (!cleaned || cleaned.length > 220) return false;
  return SYSTEM_HEALTH_PATTERN.test(cleaned);
}

/**
 * Pure route selector (AZARK-FE-SPEC FE-06 / FE-R01 + Dodaios Mode Switch).
 * Separates casual conversation & deterministic health checks from heavy Operator tool loops.
 */
export function resolveChatDispatchRoute(
  instruction: string,
  mode: ChatDispatchMode = "auto"
): ChatDispatchRoute {
  const trimmed = instruction.trim();
  if (trimmed.startsWith("status --kernel") || trimmed.includes("Zero-LLM")) {
    return "direct_instruct";
  }
  if (mode === "chat") {
    return "fast_chat";
  }
  if (mode === "operator" || mode === "plan") {
    return "operator_task";
  }
  if (isSystemHealthQuery(trimmed)) {
    return "health_snapshot";
  }
  if (isCasualGreeting(trimmed)) {
    return "fast_chat";
  }
  if (OPERATOR_INTENT_PATTERN.test(trimmed)) {
    return "operator_task";
  }
  return "fast_chat";
}

export function formatHealthReport(rawOverview: unknown, preferFa: boolean): string {
  const ov = (rawOverview ?? {}) as Record<string, unknown>;
  const aiCore = (ov.ai_core ?? ov.core ?? {}) as Record<string, unknown>;
  const readiness = (aiCore.readiness ?? {}) as Record<string, unknown>;
  const hw = (ov.hardware ?? {}) as Record<string, unknown>;
  const gpu = (hw.gpu ?? {}) as Record<string, unknown>;
  const sentinel = (ov.security ?? ov.sentinel ?? {}) as Record<string, unknown>;
  const ollama = (aiCore.ollama_runtime ?? ov.ollama ?? {}) as Record<string, unknown>;
  const queue = (aiCore.queue ?? ov.airllm_queue ?? {}) as Record<string, unknown>;

  const statusText = String(aiCore.state ?? readiness.status ?? aiCore.status ?? "unknown").toUpperCase();
  const cpuPct = typeof hw.cpu_percent === "number" ? `${Math.round(hw.cpu_percent)}%` : "--";
  const cpuCores = typeof hw.cpu_cores === "number" ? `${hw.cpu_cores}c` : "--";
  const ramPct = typeof hw.ram_percent === "number" ? `${Math.round(hw.ram_percent)}%` : "--";
  const ramDetail =
    typeof hw.ram_used_mb === "number" && typeof hw.ram_total_mb === "number"
      ? `${(hw.ram_used_mb / 1024).toFixed(1)} / ${(hw.ram_total_mb / 1024).toFixed(1)} GB (${ramPct})`
      : ramPct;
  const diskPct = typeof hw.disk_percent === "number" ? `${Math.round(hw.disk_percent)}%` : "--";

  const gpuAvailable = Boolean(gpu.available);
  const vramUsedMb = typeof gpu.vram_used_mb === "number" ? gpu.vram_used_mb : null;
  const vramTotalMb = typeof gpu.vram_total_mb === "number" ? gpu.vram_total_mb : null;
  const vramPct = typeof gpu.vram_percent === "number" ? `${Math.round(gpu.vram_percent)}%` : "--";
  const gpuTemp = typeof gpu.temp_c === "number" ? `${Math.round(gpu.temp_c)}°C` : "--";
  const gpuSummary = gpuAvailable
    ? `${vramUsedMb != null && vramTotalMb ? `${(vramUsedMb / 1024).toFixed(1)} / ${(vramTotalMb / 1024).toFixed(1)} GB` : "--"} (${vramPct}) · ${gpuTemp} · ${String(gpu.pstate ?? "ACTIVE")}`
    : preferFa
      ? "در دسترس نیست / حالت سرد"
      : "Unavailable / Cold";

  const wsClients = typeof aiCore.active_ws_clients === "number" ? aiCore.active_ws_clients : 0;
  const loadedModels = Array.isArray(ollama.loaded)
    ? ollama.loaded.map((m) => String((m as Record<string, unknown>).name ?? "")).filter(Boolean)
    : [];
  const ollamaOnline = ollama.online === true;
  const ollamaLine = ollamaOnline
    ? loadedModels.length > 0
      ? `Online (${loadedModels.join(", ")})`
      : "Online (0 loaded in VRAM)"
    : "Offline";

  const egressProfile = String(
    sentinel.effective_profile ?? sentinel.owner_override ?? sentinel.current_default_profile ?? sentinel.default_profile ?? "N/A"
  ).toUpperCase();
  const activeJobs = typeof queue.active_jobs === "number" ? queue.active_jobs : 0;
  const waitingJobs = typeof queue.waiting_jobs === "number" ? queue.waiting_jobs : 0;

  if (preferFa) {
    return [
      "### ارزیابی زنده و واقعی سلامت AZARK OS",
      `- **وضعیت هسته (Kernel Readiness):** \`${statusText}\` · کلاینت‌های زنده WebSocket: \`${wsClients}\``,
      `- **پردازنده (CPU):** \`${cpuPct}\` (${cpuCores})`,
      `- **حافظه رم (RAM):** \`${ramDetail}\``,
      `- **کارت گرافیک و VRAM:** \`${gpuSummary}\``,
      `- **فضای دیسک:** \`${diskPct}\``,
      `- **سرویس Ollama:** \`${ollamaLine}\``,
      `- **صف استنتاج (AirLLM Queue):** فعال \`${activeJobs}\` · در انتظار \`${waitingJobs}\``,
      `- **سیاست شبکه (Sentinel Egress):** \`${egressProfile}\``,
      "",
      "_منبع: اسنپ‌شات زنده `/api/overview` (بدون اجرای اسکریپت بنچمارک و بدون مصرف VRAM)._",
    ].join("\n");
  }

  return [
    "### Live AZARK OS System Health Assessment",
    `- **Kernel Readiness:** \`${statusText}\` · Active WebSocket clients: \`${wsClients}\``,
    `- **CPU:** \`${cpuPct}\` (${cpuCores})`,
    `- **RAM:** \`${ramDetail}\``,
    `- **GPU & VRAM:** \`${gpuSummary}\``,
    `- **Disk Usage:** \`${diskPct}\``,
    `- **Ollama Runtime:** \`${ollamaLine}\``,
    `- **Inference Queue (AirLLM):** active \`${activeJobs}\` · waiting \`${waitingJobs}\``,
    `- **Sentinel Egress Posture:** \`${egressProfile}\``,
    "",
    "_Source: Live `/api/overview` telemetry snapshot (deterministic, zero benchmark execution, zero VRAM overhead)._",
  ].join("\n");
}

/**
 * Unified Chat Command Dispatcher for Command Center (FE-06 + Phase 2 Mode Switch).
 */
export async function dispatchChatCommand(
  instruction: string,
  options: DispatchChatOptions = {}
): Promise<ChatDispatchResult> {
  const cleaned = instruction.trim();
  if (!cleaned) {
    throw new Error("Instruction cannot be empty.");
  }

  const mode = options.mode ?? "auto";
  const route = resolveChatDispatchRoute(cleaned, mode);
  const startTs = typeof performance !== "undefined" ? performance.now() : Date.now();
  const faChars = (cleaned.match(/[\u0600-\u06FF]/g) || []).length;
  const enChars = (cleaned.match(/[A-Za-z]/g) || []).length;
  const preferFa = faChars >= 2 ? true : enChars > 0 ? false : options.locale === "fa";

  if (route === "direct_instruct") {
    if (cleaned.length > DIRECT_INSTRUCT_MAX_CHARS) {
      throw new Error(
        `Direct kernel instruction exceeds ${DIRECT_INSTRUCT_MAX_CHARS.toLocaleString()} character limit.`
      );
    }
    const response = await sendChatInstruction({
      instruction: cleaned,
      target_agent: options.targetAgent ?? "azark-dev-01",
    });
    const endTs = typeof performance !== "undefined" ? performance.now() : Date.now();
    return {
      route: "direct_instruct",
      response,
      elapsedMs: Math.max(0, Math.round(endTs - startTs)),
    };
  }

  if (route === "health_snapshot") {
    const overview = await fetchOverviewTelemetry({ force: true });
    const endTs = typeof performance !== "undefined" ? performance.now() : Date.now();
    return {
      route: "health_snapshot",
      report: formatHealthReport(overview, preferFa),
      elapsedMs: Math.max(0, Math.round(endTs - startTs)),
    };
  }

  if (route === "fast_chat") {
    const res = await bffFetch<FastChatApiResponse>("/api/chat/fast", {
      method: "POST",
      body: JSON.stringify({
        message: cleaned,
        locale: preferFa ? "fa" : "en",
        history: options.history ?? [],
      }),
    });
    const endTs = typeof performance !== "undefined" ? performance.now() : Date.now();
    return {
      route: "fast_chat",
      reply: res.reply,
      model: res.model || "azark-fast",
      elapsedMs: Math.max(0, Math.round(endTs - startTs)),
    };
  }

  const effectiveInstruction =
    mode === "plan"
      ? `[PLAN ONLY — DO NOT MODIFY FILES OR RUN MUTATIONS]\n${cleaned}`
      : cleaned;

  const opRes = await submitOperatorTask(
    effectiveInstruction,
    options.sessionId,
    mode !== "plan"
  );
  const endTs = typeof performance !== "undefined" ? performance.now() : Date.now();
  return {
    route: "operator_task",
    task: opRes.task,
    elapsedMs: Math.max(0, Math.round(endTs - startTs)),
  };
}
