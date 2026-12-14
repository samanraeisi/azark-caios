"use client";

import React, { useState, useEffect, useCallback } from "react";
import { useAzarkStreamControl } from "@/context/AzarkStreamContext";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Cpu,
  Flame,
  Gauge,
  HardDrive,
  Layers,
  Lock,
  RefreshCw,
  ShieldCheck,
  Unlock,
  Zap,
} from "lucide-react";
import { fetchOverviewTelemetry } from "@/services/overviewApi";
import type { OverviewTelemetryResponse } from "@/types/overview";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { ActionButton, InlineAlert, StatusBadge, SurfaceCard } from "@/components/ui/primitives";
import { cn } from "@/lib/ui/cn";
import DistillationLabPanel from "@/components/models/DistillationLabPanel";

interface CascadeTier {
  tier: string;
  tierFa: string;
  roleEn: string;
  roleFa: string;
  modelSlug: string;
  modelSlugFa?: string;
  matchHint: string;
  vramBudgetEn: string;
  vramBudgetFa: string;
  speedBenchmarkEn: string;
  speedBenchmarkFa: string;
  accuracyBenchmarkEn: string;
  accuracyBenchmarkFa: string;
  descEn: string;
  descFa: string;
  accent: string;
  badgeTone: "emerald" | "cyan" | "amber" | "neutral";
}

const CALIBRATED_CASCADE: CascadeTier[] = [
  {
    tier: "D0",
    tierFa: "لایه ۰",
    roleEn: "Deterministic Fast-Path",
    roleFa: "مسیر قطعی بدون مدل",
    modelSlug: "Regex · AST · Git · Kiwix (:8090)",
    modelSlugFa: "الگوی متنی · درخت کد · گیت · آرشیو آفلاین",
    matchHint: "__deterministic__",
    vramBudgetEn: "0 MiB",
    vramBudgetFa: "۰ مگابایت",
    speedBenchmarkEn: "< 50 ms",
    speedBenchmarkFa: "کمتر از ۵۰ م‌ث",
    accuracyBenchmarkEn: "100%",
    accuracyBenchmarkFa: "۱۰۰٪",
    descEn: "Zero-VRAM rule routing, AST inspection, and offline Kiwix/Qdrant lookup.",
    descFa: "مسیریابی قطعی، بازرسی ساختار کد و جست‌وجوی آفلاین اسناد و حافظه برداری بدون مصرف حافظه گرافیکی.",
    accent: "border-emerald-500/30",
    badgeTone: "emerald",
  },
  {
    tier: "D1",
    tierFa: "لایه ۱",
    roleEn: "Bilingual Intent Dispatcher",
    roleFa: "مسیریاب هوشمند دو‌زبانه",
    modelSlug: "qwen3:1.7b",
    matchHint: "qwen3:1.7b",
    vramBudgetEn: "1,844 MiB",
    vramBudgetFa: "۱٬۸۴۴ مگابایت",
    speedBenchmarkEn: "61.0 tok/s",
    speedBenchmarkFa: "۶۱ توکن/ثانیه",
    accuracyBenchmarkEn: "100% (8/8)",
    accuracyBenchmarkFa: "۱۰۰٪ (۸ از ۸)",
    descEn: "Fast Persian/English domain classification, tier routing, and injection guard.",
    descFa: "تشخیص سریع نیت فارسی و انگلیسی، انتخاب لایه اجرا و فیلتر امنیتی ورودی.",
    accent: "border-cyan-500/30",
    badgeTone: "cyan",
  },
  {
    tier: "D2-FAST",
    tierFa: "لایه ۲ سریع",
    roleEn: "Rapid Code Worker",
    roleFa: "کدنویس سریع اجرایی",
    modelSlug: "qwen2.5-coder:3b",
    matchHint: "qwen2.5-coder:3b",
    vramBudgetEn: "2,280 MiB",
    vramBudgetFa: "۲٬۲۸۰ مگابایت",
    speedBenchmarkEn: "50.5 tok/s",
    speedBenchmarkFa: "۵۰.۵ توکن/ثانیه",
    accuracyBenchmarkEn: "100% (8/8)",
    accuracyBenchmarkFa: "۱۰۰٪ (۸ از ۸)",
    descEn: "High-throughput scoped edits, test generation, and fast autonomous patches.",
    descFa: "ویرایش‌های هدفمند با سرعت بالا، نوشتن تست و اجرای سریع وصله‌های خودمختار.",
    accent: "border-emerald-400/30",
    badgeTone: "emerald",
  },
  {
    tier: "D2-CORE",
    tierFa: "لایه ۲ اصلی",
    roleEn: "Primary Coder & Security Judge",
    roleFa: "کدنویس اصلی و داور امنیتی",
    modelSlug: "hf.co/turintech/Qwen3.5-4B-Artemis-GGUF:Q4_K_M",
    matchHint: "artemis",
    vramBudgetEn: "2,910 MiB",
    vramBudgetFa: "۲٬۹۱۰ مگابایت",
    speedBenchmarkEn: "16.2 tok/s",
    speedBenchmarkFa: "۱۶.۲ توکن/ثانیه",
    accuracyBenchmarkEn: "87.5% Code · 100% Judge",
    accuracyBenchmarkFa: "۸۷.۵٪ کد · ۱۰۰٪ داوری",
    descEn: "Promoted primary reasoning coder with self-healing and 4.8s warm security audit.",
    descFa: "مدل اصلی کدنویسی و خودترمیمی؛ داوری امنیتی بحرانی در ۴.۸ ثانیه با دقت ۱۰۰٪.",
    accent: "border-amber-400/35",
    badgeTone: "amber",
  },
  {
    tier: "D3",
    tierFa: "لایه ۳",
    roleEn: "Strategic Deep Oracle (27B)",
    roleFa: "اوراکل استراتژیک عمیق (۲۷ میلیارد)",
    modelSlug: "AirLLM :: Qwen3.8-27B (4-bit Sharded)",
    matchHint: "27b",
    vramBudgetEn: "2,588 MiB · 0 Leak",
    vramBudgetFa: "۲٬۵۸۸ مگابایت · صفر نشت",
    speedBenchmarkEn: "0.039 tok/s (20t/8.9m)",
    speedBenchmarkFa: "۰.۰۳۹ توکن/ثانیه",
    accuracyBenchmarkEn: "100% (2/2 Isolated)",
    accuracyBenchmarkFa: "۱۰۰٪ (۲ از ۲ ایزوله)",
    descEn: "Isolated subprocess oracle behind GPUResourceArbiter for <=32-token high-stakes rulings.",
    descFa: "اجرای ایزوله پشت قفل داور گرافیک برای احکام کوتاه استراتژیک بدون نشت حافظه.",
    accent: "border-violet-400/35",
    badgeTone: "neutral",
  },
];

function formatVramMb(mb: number, isFa: boolean): string {
  if (!Number.isFinite(mb) || mb <= 0) return isFa ? "۰ مگابایت" : "0 MiB";
  if (mb < 1000) return isFa ? `${Math.round(mb)} مگابایت` : `${Math.round(mb)} MiB`;
  return isFa ? `${(mb / 1024).toFixed(2)} گیگابایت` : `${(mb / 1024).toFixed(2)} GiB`;
}

export default function ModelsConsole() {
  const { status: streamStatus, subscribe } = useAzarkStreamControl();
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";

  const [data, setData] = useState<OverviewTelemetryResponse | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const loadTelemetry = useCallback(async () => {
    try {
      const snapshot = await fetchOverviewTelemetry();
      setData(snapshot);
      setError(null);
    } catch (err: unknown) {
      setError(
        err instanceof Error
          ? err.message
          : isFa
            ? "بارگذاری تله‌متری موتورهای مدل ناموفق بود."
            : "Failed to load model runtime telemetry."
      );
    } finally {
      setIsLoading(false);
    }
  }, [isFa]);

  useEffect(() => {
    const timer = setTimeout(() => {
      void loadTelemetry();
    }, 0);
    const unsubRoute = subscribe("routing.*", () => void loadTelemetry());
    const unsubInf = subscribe("inference.*", () => void loadTelemetry());
    const unsubGov = subscribe("governor.*", () => void loadTelemetry());
    const interval = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      void loadTelemetry();
    }, streamStatus === "CONNECTED" ? 12000 : 6000);
    return () => {
      clearTimeout(timer);
      unsubRoute();
      unsubInf();
      unsubGov();
      clearInterval(interval);
    };
  }, [loadTelemetry, streamStatus, subscribe]);

  const core = data?.ai_core;
  const hw = data?.hardware;
  const gpu = hw?.gpu;
  const arbiter = core?.gpu_arbiter;
  const ollama = core?.ollama_runtime;
  const cal = core?.rahc_calibration;
  const loadedNames = (ollama?.loaded ?? []).map((m) => m.name.toLowerCase());
  const warm27b = Boolean(core?.readiness?.warm_worker_active);

  const vramPct = Math.min(100, Math.max(0, gpu?.vram_percent ?? 0));
  const powerPct = Math.min(
    100,
    Math.max(0, gpu?.power_w && gpu?.power_limit_w ? (gpu.power_w / gpu.power_limit_w) * 100 : 0)
  );
  const thermalGuard = cal?.recommended_thermal_guard_c ?? 79.5;
  const tempC = gpu?.temp_c ?? null;
  const isPowerCapped = Boolean(gpu && gpu.available && !gpu.power_healthy);

  return (
    <div className="azark-models-console h-full space-y-5 overflow-y-auto p-4 text-ink-primary sm:p-6">
      {/* Header */}
      <header className="flex flex-col gap-4 border-b border-white/[0.07] pb-4 md:flex-row md:items-center md:justify-between">
        <div className="space-y-1">
          <div className="flex items-center gap-2 font-sans text-[11px] text-ink-muted">
            <span>{isFa ? "موتورهای استنتاج / ۰۳" : "INFERENCE ENGINES / 03"}</span>
            <span aria-hidden="true">/</span>
            <span>{isFa ? "داور ترکیبی گرافیک" : "HYBRID GPU ARBITER"}</span>
          </div>
          <div className="flex items-center gap-2.5">
            <Cpu className="h-5 w-5 text-[#34D399]" />
            <h2 className="text-xl font-semibold text-[#EDEDEF] sm:text-2xl">
              {isFa ? "کنسول مدل‌های محلی و آبشار کالیبره‌شده" : "Models & Calibrated RAHC Console"}
            </h2>
          </div>
          <p className="text-xs text-ink-secondary">
            {isFa
              ? "پایش زنده کارت گرافیک، قفل داور منابع، مدل‌های مقیم محلی و اوراکل ایزوله عمیق"
              : "Live RTX 2050 telemetry, GPUResourceArbiter lock state, Ollama residency, and isolated AirLLM 27B oracle"}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge tone={arbiter?.locked ? "amber" : "emerald"} dot>
            {arbiter?.locked
              ? isFa
                ? `قفل گرافیک: ${arbiter.owner || "فعال"}`
                : `LOCKED · ${arbiter.owner || "ACTIVE"}`
              : isFa
                ? "قفل گرافیک آزاد"
                : "ARBITER IDLE"}
          </StatusBadge>
          <StatusBadge tone={ollama?.online ? "cyan" : "neutral"}>
            <span>
              {ollama?.online
                ? isFa
                  ? `اولاما فعال (${ollama.installed.length})`
                  : `OLLAMA UP (${ollama.installed.length})`
                : isFa
                  ? "بررسی اولاما"
                  : "OLLAMA CHECK"}
            </span>
          </StatusBadge>
          <ActionButton type="button" size="sm" onClick={loadTelemetry} disabled={isLoading}>
            <RefreshCw className={cn("h-3.5 w-3.5", isLoading && "animate-spin")} />
            <span>{isFa ? "به‌روزرسانی" : "Refresh"}</span>
          </ActionButton>
        </div>
      </header>

      {error && <InlineAlert message={error} onRetry={loadTelemetry} />}

      {/* HP Linux Power-Cap Warning Banner */}
      {isPowerCapped && (
        <div className="flex items-start gap-3 rounded-xl border border-amber-400/40 bg-amber-500/10 p-3.5 text-xs text-amber-200">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
          <div className="space-y-0.5">
            <div className="font-semibold">
              {isFa
                ? "هشدار محدودیت توان کارت گرافیک"
                : "GPU Power-Cap Throttling Detected (SW Power Cap / P5)"}
            </div>
            <div className="text-[11px] text-amber-300/90">
              {isFa
                ? "فرکانس حافظه گرافیکی پایین‌تر از حد اسمی است و می‌تواند سرعت تولید توکن را تا ۱۰ برابر کاهش دهد."
                : `${gpu?.health_reason} — Memory clock below nominal 7001 MHz reduces token throughput up to 10x.`}
            </div>
          </div>
        </div>
      )}

      {/* Live Hardware & Arbiter Envelope */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {/* Card 1: VRAM Envelope */}
        <SurfaceCard padding="md" className="space-y-2.5 rounded-xl border border-white/[0.08] bg-[#111115]">
          <div className="flex items-center justify-between font-sans text-[11px] text-ink-muted">
            <span>{isFa ? "حافظه گرافیکی" : "RTX VRAM BUDGET"}</span>
            <HardDrive className="h-4 w-4 text-[#38BDF8]" />
          </div>
          <div className="flex items-baseline justify-between font-sans">
            <span className="text-lg font-bold text-[#EDEDEF] tabular-nums">
              {gpu?.available ? formatVramMb(gpu.vram_used_mb, isFa) : "—"}
            </span>
            <span className="text-xs text-ink-muted tabular-nums">
              / {gpu?.available ? formatVramMb(gpu.vram_total_mb, isFa) : isFa ? "۴.۰ گیگابایت" : "4.0 GiB"}
            </span>
          </div>
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/[0.06]">
            <div
              className={cn(
                "h-full rounded-full transition-all duration-300",
                vramPct >= 88 ? "bg-rose-400" : vramPct >= 72 ? "bg-amber-400" : "bg-[#38BDF8]"
              )}
              style={{ width: `${Math.max(vramPct, gpu?.available ? 2 : 0)}%` }}
            />
          </div>
          <div className="flex items-center justify-between text-[10px] text-ink-muted">
            <span dir="ltr" className="truncate font-mono">{gpu?.name || "NVIDIA RTX 2050"}</span>
            <span className="font-sans tabular-nums">{vramPct.toFixed(1)}%</span>
          </div>
        </SurfaceCard>

        {/* Card 2: P-State, Power & Clocks */}
        <SurfaceCard padding="md" className="space-y-2.5 rounded-xl border border-white/[0.08] bg-[#111115]">
          <div className="flex items-center justify-between font-sans text-[11px] text-ink-muted">
            <span>{isFa ? "توان و فرکانس حافظه" : "POWER & CLOCKS"}</span>
            <Zap className={cn("h-4 w-4", isPowerCapped ? "text-amber-400" : "text-[#34D399]")} />
          </div>
          <div className="flex items-baseline justify-between font-sans">
            <span
              dir="ltr"
              className={cn("font-mono text-lg font-bold tabular-nums", isPowerCapped ? "text-amber-400" : "text-[#34D399]")}
            >
              {gpu?.available ? gpu.pstate : "—"}
            </span>
            <span className="text-xs text-[#EDEDEF] tabular-nums">
              {gpu?.power_w != null ? (isFa ? `${gpu.power_w.toFixed(1)} وات` : `${gpu.power_w.toFixed(1)}W`) : "—"}
              <span className="text-ink-muted">
                {" "}/ {gpu?.power_limit_w ?? 50}{isFa ? " وات" : "W"}
              </span>
            </span>
          </div>
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/[0.06]">
            <div
              className={cn("h-full rounded-full transition-all duration-300", isPowerCapped ? "bg-amber-400" : "bg-[#34D399]")}
              style={{ width: `${powerPct}%` }}
            />
          </div>
          <div className="flex items-center justify-between font-sans text-[10px] text-ink-muted tabular-nums">
            <span>
              {isFa ? "هسته: " : "CORE "}
              {gpu?.core_clock_mhz != null
                ? isFa
                  ? `${Math.round(gpu.core_clock_mhz)} مگاهرتز`
                  : `${Math.round(gpu.core_clock_mhz)} MHz`
                : "—"}
            </span>
            <span className={cn(gpu?.mem_clock_mhz && gpu.mem_clock_mhz >= 5000 ? "text-[#34D399]" : "")}>
              {isFa ? "حافظه: " : "MEM "}
              {gpu?.mem_clock_mhz != null
                ? isFa
                  ? `${Math.round(gpu.mem_clock_mhz)} مگاهرتز`
                  : `${Math.round(gpu.mem_clock_mhz)} MHz`
                : "—"}
            </span>
          </div>
        </SurfaceCard>

        {/* Card 3: Thermal & ZRAM Guard */}
        <SurfaceCard padding="md" className="space-y-2.5 rounded-xl border border-white/[0.08] bg-[#111115]">
          <div className="flex items-center justify-between font-sans text-[11px] text-ink-muted">
            <span>{isFa ? "دما و حافظه فشرده" : "THERMAL & ZRAM"}</span>
            <Flame className={cn("h-4 w-4", tempC && tempC >= thermalGuard ? "text-rose-400" : "text-amber-400")} />
          </div>
          <div className="flex items-baseline justify-between font-sans">
            <span dir="ltr" className="font-mono text-lg font-bold text-[#EDEDEF] tabular-nums">
              {tempC != null ? `${tempC.toFixed(1)}°C` : "—"}
            </span>
            <span className="text-xs text-ink-muted tabular-nums">
              {isFa ? `سقف ایمن ${thermalGuard}°` : `Guard ${thermalGuard}°C`}
            </span>
          </div>
          <div className="flex items-center justify-between rounded-lg border border-white/[0.05] bg-[#0B0B0E] px-2.5 py-1.5 font-sans text-[10px]">
            <span className="text-ink-muted">{isFa ? "حافظه فشرده" : "ZRAM"}</span>
            <span className="text-[#A78BFA] tabular-nums">
              {hw?.zram_used_mb != null
                ? `${formatVramMb(hw.zram_used_mb, isFa)} / ${formatVramMb(hw.zram_total_mb ?? 0, isFa)}`
                : "—"}
            </span>
          </div>
        </SurfaceCard>

        {/* Card 4: GPUResourceArbiter Lock */}
        <SurfaceCard padding="md" className="space-y-2.5 rounded-xl border border-white/[0.08] bg-[#111115]">
          <div className="flex items-center justify-between font-sans text-[11px] text-ink-muted">
            <span>{isFa ? "داور انحصاری گرافیک" : "GPU ARBITER LOCK"}</span>
            {arbiter?.locked ? (
              <Lock className="h-4 w-4 text-amber-400" />
            ) : (
              <Unlock className="h-4 w-4 text-[#34D399]" />
            )}
          </div>
          <div className="font-sans text-lg font-bold text-[#EDEDEF]">
            {arbiter?.locked ? (isFa ? "در حال اجرا" : "LOCKED") : isFa ? "آماده (آزاد)" : "UNLOCKED"}
          </div>
          <div className="truncate rounded-lg border border-white/[0.05] bg-[#0B0B0E] px-2.5 py-1.5 font-sans text-[10px] text-ink-secondary">
            {arbiter?.owner
              ? isFa
                ? `${arbiter.locked ? "دارنده فعال" : "آخرین تخصیص"}: ${arbiter.owner}`
                : `${arbiter.locked ? "owner" : "last"}: ${arbiter.owner} (${arbiter.engine || "gpu"})`
              : isFa
                ? "هیچ تخصیص فعالی ثبت نشده است"
                : "No active lease recorded"}
          </div>
        </SurfaceCard>
      </div>

      {/* 5-Tier Calibrated Cascade */}
      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="flex items-center gap-2 text-sm font-semibold text-[#EDEDEF]">
            <Activity className="h-4 w-4 text-[#34D399]" />
            <span>
              {isFa
                ? "آبشار سلسله‌مراتبی کالیبره‌شده (نتایج واقعی بنچمارک ۴۰ دقیقه‌ای)"
                : "Calibrated RAHC Inference Cascade (40-Min E2E Verified)"}
            </span>
          </h3>
          <StatusBadge tone="emerald">
            <span>{isFa ? "آفلاین‌محور · بدون نشت حافظه" : "OFFLINE-FIRST · 0 MiB LEAK"}</span>
          </StatusBadge>
        </div>

        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
          {CALIBRATED_CASCADE.map((item) => {
            const isLive =
              item.tier === "D3"
                ? warm27b || (arbiter?.locked && arbiter?.engine === "airllm")
                : loadedNames.some((n) => n.includes(item.matchHint));

            return (
              <SurfaceCard
                key={item.tier}
                padding="md"
                className={cn(
                  "space-y-2.5 rounded-xl border bg-[#111115] transition-colors",
                  item.tier === "D3" && "md:col-span-2 xl:col-span-1",
                  isLive ? "border-[#34D399]/60 shadow-[0_0_20px_rgba(52,211,153,0.08)]" : item.accent
                )}
              >
                <div className="flex items-center justify-between gap-2 font-sans text-xs">
                  <div className="flex items-center gap-2">
                    <StatusBadge tone={item.badgeTone}>{isFa ? item.tierFa : item.tier}</StatusBadge>
                    {isLive && (
                      <span className="inline-flex items-center gap-1 rounded-full bg-[#34D399]/15 px-2 py-0.5 text-[10px] font-semibold text-[#34D399]">
                        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-[#34D399]" />
                        {isFa ? "مقیم در گرافیک" : "IN VRAM"}
                      </span>
                    )}
                  </div>
                  <span className="text-[11px] text-ink-muted tabular-nums">
                    {isFa ? item.vramBudgetFa : item.vramBudgetEn}
                  </span>
                </div>

                <div>
                  <div className="text-sm font-semibold text-[#EDEDEF]">
                    {isFa ? item.roleFa : item.roleEn}
                  </div>
                  <div
                    dir={isFa && item.modelSlugFa ? "rtl" : "ltr"}
                    className={cn(
                      "mt-0.5 truncate text-[11px] text-[#38BDF8]",
                      isFa && item.modelSlugFa ? "font-sans text-start" : "font-mono text-start"
                    )}
                  >
                    {isFa && item.modelSlugFa ? item.modelSlugFa : item.modelSlug}
                  </div>
                </div>

                <p className="text-xs leading-relaxed text-ink-secondary">
                  {isFa ? item.descFa : item.descEn}
                </p>

                <div className="flex items-center justify-between border-t border-white/[0.06] pt-2 font-sans text-[10px] text-ink-muted tabular-nums">
                  <span>
                    {isFa ? "سرعت: " : "SPEED: "}
                    <strong className="text-[#EDEDEF]">
                      {isFa ? item.speedBenchmarkFa : item.speedBenchmarkEn}
                    </strong>
                  </span>
                  <span>
                    {isFa ? "دقت: " : "PASS: "}
                    <strong className="text-[#34D399]">
                      {isFa ? item.accuracyBenchmarkFa : item.accuracyBenchmarkEn}
                    </strong>
                  </span>
                </div>
              </SurfaceCard>
            );
          })}
        </div>
      </section>

      <DistillationLabPanel />

      {/* Bottom Split: Installed Ollama Models + Calibrated 27B Physics */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        {/* Live Ollama Registry */}
        <SurfaceCard padding="md" className="space-y-3 rounded-xl border border-white/[0.08] bg-[#111115]">
          <div className="flex items-center justify-between">
            <h3 className="flex items-center gap-2 text-sm font-semibold text-[#EDEDEF]">
              <Layers className="h-4 w-4 text-[#38BDF8]" />
              <span>{isFa ? "مدل‌های نصب‌شده و مقیم در اولاما" : "Live Ollama Registry & VRAM Residency"}</span>
            </h3>
            <span className="font-sans text-[11px] text-ink-muted tabular-nums">
              {isFa
                ? `${ollama?.loaded.length ?? 0} فعال · ${ollama?.installed.length ?? 0} کل`
                : `${ollama?.loaded.length ?? 0} loaded · ${ollama?.installed.length ?? 0} total`}
            </span>
          </div>

          <div className="space-y-1.5">
            {(ollama?.installed ?? []).length === 0 ? (
              <div className="rounded-lg border border-white/[0.06] bg-[#0B0B0E] p-3 text-xs text-ink-muted">
                {isFa
                  ? "هیچ مدلی از سرویس محلی اولاما خوانده نشد."
                  : "No models reported by local Ollama (:11434)."}
              </div>
            ) : (
              (ollama?.installed ?? []).map((m) => {
                const resident = (ollama?.loaded ?? []).find((l) => l.name === m.name);
                return (
                  <div
                    key={m.name}
                    className="flex items-center justify-between gap-2 rounded-lg border border-white/[0.06] bg-[#0B0B0E] px-3 py-2 text-xs"
                  >
                    <div className="min-w-0">
                      <div dir="ltr" className="truncate text-start font-mono font-medium text-[#EDEDEF]">
                        {m.name}
                      </div>
                      <div className="font-sans text-[10px] text-ink-muted tabular-nums">
                        {[
                          m.parameter_size,
                          m.quantization,
                          isFa ? `${m.size_gb} گیگابایت` : `${m.size_gb} GB`,
                        ]
                          .filter(Boolean)
                          .join(" · ")}
                      </div>
                    </div>
                    {resident ? (
                      <span className="shrink-0 rounded-md border border-[#34D399]/35 bg-[#34D399]/10 px-2 py-0.5 font-sans text-[10px] font-semibold text-[#34D399] tabular-nums">
                        {isFa
                          ? `فعال · ${formatVramMb(resident.size_vram_mb, true)}`
                          : `LIVE · ${formatVramMb(resident.size_vram_mb, false)}`}
                      </span>
                    ) : (
                      <span className="shrink-0 rounded-md border border-white/10 px-2 py-0.5 font-sans text-[10px] text-ink-muted">
                        {isFa ? "روی دیسک" : "ON DISK"}
                      </span>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </SurfaceCard>

        {/* Calibration & 27B Oracle Envelope */}
        <SurfaceCard padding="md" className="space-y-3 rounded-xl border border-white/[0.08] bg-[#111115]">
          <div className="flex items-center justify-between">
            <h3 className="flex items-center gap-2 text-sm font-semibold text-[#EDEDEF]">
              <ShieldCheck className="h-4 w-4 text-violet-400" />
              <span>{isFa ? "پروفایل کالیبراسیون و اوراکل عمیق" : "RAHC Calibration & 27B Oracle Physics"}</span>
            </h3>
            <StatusBadge tone={cal?.d3_airllm_27b?.tested ? "emerald" : "amber"}>
              {cal?.d3_airllm_27b?.tested
                ? isFa
                  ? "تأیید میدانی"
                  : "FIELD VERIFIED"
                : isFa
                  ? "در انتظار آزمون"
                  : "PENDING"}
            </StatusBadge>
          </div>

          <div className="grid grid-cols-2 gap-2 font-sans text-xs">
            <div className="rounded-lg border border-white/[0.06] bg-[#0B0B0E] p-2.5">
              <div className="text-[10px] text-ink-muted">
                {isFa ? "میانگین زمان (۲۰ توکن)" : "27B AVG WALL (20t)"}
              </div>
              <div className="mt-1 text-sm font-bold text-violet-300 tabular-nums">
                {cal?.d3_airllm_27b
                  ? isFa
                    ? `${cal.d3_airllm_27b.delta_time_d3_sec} ثانیه`
                    : `${cal.d3_airllm_27b.delta_time_d3_sec}s`
                  : "—"}
              </div>
            </div>
            <div className="rounded-lg border border-white/[0.06] bg-[#0B0B0E] p-2.5">
              <div className="text-[10px] text-ink-muted">
                {isFa ? "نرخ تولید توکن" : "27B THROUGHPUT"}
              </div>
              <div className="mt-1 text-sm font-bold text-[#EDEDEF] tabular-nums">
                {cal?.d3_airllm_27b
                  ? isFa
                    ? `${cal.d3_airllm_27b.measured_tps} توکن/ثانیه`
                    : `${cal.d3_airllm_27b.measured_tps} tok/s`
                  : "—"}
              </div>
            </div>
            <div className="rounded-lg border border-white/[0.06] bg-[#0B0B0E] p-2.5">
              <div className="text-[10px] text-ink-muted">
                {isFa ? "اوج حافظه فشرده (۴۰ دقیقه)" : "PEAK ZRAM / 40M"}
              </div>
              <div className="mt-1 text-sm font-bold text-[#A78BFA] tabular-nums">
                {cal?.d3_airllm_27b ? formatVramMb(cal.d3_airllm_27b.peak_zram_mib, isFa) : "—"}
              </div>
            </div>
            <div className="rounded-lg border border-white/[0.06] bg-[#0B0B0E] p-2.5">
              <div className="text-[10px] text-ink-muted">
                {isFa ? "سقف اجرا در ۶ ساعت" : "MAX 27B / 6H SHIFT"}
              </div>
              <div className="mt-1 text-sm font-bold text-[#34D399] tabular-nums">
                {cal?.d3_airllm_27b
                  ? isFa
                    ? `${cal.d3_airllm_27b.max_invocations_per_6h} اجرا`
                    : `${cal.d3_airllm_27b.max_invocations_per_6h} runs`
                  : "—"}
              </div>
            </div>
          </div>

          <div className="flex items-start gap-2 rounded-lg border border-white/[0.06] bg-[#0B0B0E] p-2.5 text-xs text-ink-secondary">
            <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[#34D399]" />
            <span>
              {isFa
                ? "قانون فیزیکی اوراکل عمیق روی کارت گرافیک فعلی: حدود ۶.۷ ثانیه آماده‌سازی به علاوه ۲۶.۳ ثانیه به ازای هر توکن (مناسب حکم‌های کوتاه تا ۳۲ توکن، نه کدنویسی طولانی)."
                : "Verified 27B physics on RTX 2050: ~6.7s prep + 26.3s/token (optimal for <=32-token strategic rulings, not long code generation)."}
            </span>
          </div>

          <div className="flex items-center justify-between font-sans text-[10px] text-ink-muted">
            <span className="inline-flex items-center gap-1 tabular-nums">
              <Gauge className="h-3 w-3" />{" "}
              {isFa
                ? `دمای صدک ۹۵: ${cal?.thermal_p95_c ?? "--"} درجه`
                : `Thermal P95: ${cal?.thermal_p95_c ?? "--"}°C`}
            </span>
            <span>
              {isFa ? "موتور: " : "Engine: "}
              <span dir="ltr" className="font-mono">{cal?.engine_used || "tabpfn_cpu"}</span>
            </span>
          </div>
        </SurfaceCard>
      </div>
    </div>
  );
}
