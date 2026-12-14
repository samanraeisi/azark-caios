"use client";

import React, { memo, useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { Area, AreaChart, ResponsiveContainer } from "recharts";
import { Activity, Cpu, HardDrive, Server, Thermometer, X } from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { useAzarkStreamControl, useAzarkTelemetry } from "@/context/AzarkStreamContext";
import { cn } from "@/lib/ui/cn";

function thresholdColor(pct: number): string {
  if (pct >= 88) return "text-[#F87171]";
  if (pct >= 72) return "text-amber-accent";
  return "text-[#34D399]";
}

const MiniSparkline = memo(function MiniSparkline({
  data,
  dataKey,
  color,
  isFa,
}: {
  data: Array<Record<string, number | string>>;
  dataKey: string;
  color: string;
  isFa: boolean;
}) {
  if (data.length < 2) {
    return (
      <div className="flex h-10 items-center justify-center font-sans text-[10px] text-ink-muted">
        {isFa ? "در حال نمونه‌برداری..." : "sampling..."}
      </div>
    );
  }
  return (
    <div className="h-10 w-full">
      <ResponsiveContainer width="100%" height="100%">
        <AreaChart data={data} margin={{ top: 2, right: 0, left: 0, bottom: 0 }}>
          <defs>
            <linearGradient id={`grad-${dataKey}`} x1="0" y1="0" x2="0" y2="1">
              <stop offset="5%" stopColor={color} stopOpacity={0.35} />
              <stop offset="95%" stopColor={color} stopOpacity={0.0} />
            </linearGradient>
          </defs>
          <Area
            type="monotone"
            dataKey={dataKey}
            stroke={color}
            strokeWidth={1.5}
            fill={`url(#grad-${dataKey})`}
            isAnimationActive={false}
          />
        </AreaChart>
      </ResponsiveContainer>
    </div>
  );
});

const SERVICE_LABELS: Array<{ key: string; en: string; fa: string; port: string }> = [
  { key: "ollama", en: "Ollama LLM", fa: "مدل محلی اولاما", port: "11434" },
  { key: "voice", en: "Speaches", fa: "موتور صوتی", port: "18000" },
  { key: "postgres", en: "Postgres", fa: "پستگرس", port: "15432" },
  { key: "qdrant", en: "Qdrant", fa: "حافظه برداری", port: "16333" },
  { key: "neo4j", en: "Neo4j", fa: "گراف دانش", port: "17687" },
  { key: "kiwix", en: "Kiwix", fa: "آرشیو آفلاین", port: "8090" },
];

export const SystemPulseTrigger = memo(function SystemPulseTrigger({
  locale,
}: {
  locale: string;
}) {
  const { latest, history } = useAzarkTelemetry();
  const { status: wsStatus, rttMs } = useAzarkStreamControl();
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const isFa = locale === "fa";

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (ev: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(ev.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  const cpu = latest?.cpu_percent ?? 0;
  const ramPct = latest?.ram_percent ?? 0;
  const vramPct = latest?.gpu.vram_percent ?? 0;
  const vramUsedMb = latest?.gpu.available ? latest.gpu.vram_used_mb : 0;
  const vramUsedLabel = latest?.gpu.available
    ? vramUsedMb < 100
      ? isFa
        ? `${Math.round(vramUsedMb)} مگ`
        : `${Math.round(vramUsedMb)}M`
      : isFa
        ? `${(vramUsedMb / 1024).toFixed(1)} گیگ`
        : `${(vramUsedMb / 1024).toFixed(1)}G`
    : "—";
  const vramTotalGb = latest?.gpu.available ? (latest.gpu.vram_total_mb / 1024).toFixed(1) : "—";
  const servicesUp = latest ? Object.values(latest.services).filter(Boolean).length : 0;
  const servicesTotal = SERVICE_LABELS.length;

  return (
    <div ref={containerRef} className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        title={isFa ? "باز کردن پنل زنده پالس سیستم" : "Open live System Pulse monitor"}
        className={cn(
          "inline-flex h-7 items-center gap-1.5 rounded-lg border px-2 font-sans text-[11px] transition-colors cursor-pointer tabular-nums",
          open
            ? "border-[#34D399]/55 bg-[#18181B] text-[#EDEDEF]"
            : "border-border-subtle bg-[#121214] text-ink-secondary hover:border-[#34D399]/40 hover:text-[#EDEDEF]"
        )}
      >
        <Activity className="h-3.5 w-3.5 text-[#34D399]" />
        <span className="hidden items-center gap-2 md:inline-flex">
          <span>
            {isFa ? "پردازنده" : "CPU"}{" "}
            <strong className={thresholdColor(cpu)}>{latest ? `${Math.round(cpu)}%` : "—"}</strong>
          </span>
          <span className="text-white/15">|</span>
          <span>
            {isFa ? "گرافیک" : "VRAM"}{" "}
            <strong className={thresholdColor(vramPct)}>
              {latest?.gpu.available
                ? isFa
                  ? `${vramUsedLabel} از ${vramTotalGb} گیگ`
                  : `${vramUsedLabel}/${vramTotalGb}G`
                : "—"}
            </strong>
          </span>
          <span className="text-white/15">|</span>
          <span>
            {isFa ? "رم" : "RAM"}{" "}
            <strong className={thresholdColor(ramPct)}>
              {latest
                ? isFa
                  ? `${latest.ram_used_gb.toFixed(1)} از ${latest.ram_total_gb.toFixed(1)} گیگ`
                  : `${latest.ram_used_gb.toFixed(1)}/${latest.ram_total_gb.toFixed(1)}G`
                : "—"}
            </strong>
          </span>
        </span>
        <span className="inline md:hidden">{isFa ? "پالس" : "Pulse"}</span>
      </button>

      <AnimatePresence>
        {open && (
          <motion.div
            initial={{ opacity: 0, y: 6, scale: 0.98 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 4, scale: 0.98 }}
            transition={{ duration: 0.14 }}
            className="absolute end-0 top-full z-50 mt-2 w-[360px] max-w-[92vw] overflow-hidden rounded-2xl border border-white/12 bg-[#121214] shadow-2xl"
          >
            <div className="flex items-center justify-between border-b border-white/8 bg-[#0E0E11] px-3.5 py-2.5">
              <div className="flex items-center gap-2 font-sans text-[11px]">
                <span className="h-2 w-2 rounded-full bg-[#34D399] animate-pulse" />
                <span className="font-semibold text-[#EDEDEF]">
                  {isFa ? "پالس زنده سیستم" : "SYSTEM PULSE"}
                </span>
                <span className="text-[10px] text-ink-muted tabular-nums">
                  {wsStatus === "CONNECTED"
                    ? isFa
                      ? `متصل · ${rttMs ?? "—"} م‌ث`
                      : `WS · ${rttMs ?? "—"}ms`
                    : isFa
                      ? "در انتظار اتصال"
                      : wsStatus}
                </span>
              </div>
              <button
                type="button"
                onClick={() => setOpen(false)}
                className="rounded p-1 text-ink-muted hover:bg-white/5 hover:text-[#EDEDEF] cursor-pointer"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>

            <div className="space-y-3 p-3.5">
              <div className="grid grid-cols-2 gap-2.5">
                <div className="rounded-xl border border-white/8 bg-[#0A0A0C] p-2.5">
                  <div className="flex items-center justify-between font-sans text-[10px] text-ink-muted">
                    <span className="inline-flex items-center gap-1">
                      <Cpu className="h-3 w-3 text-[#34D399]" /> {isFa ? "پردازنده" : "CPU"}
                    </span>
                    <span className={cn("font-semibold tabular-nums", thresholdColor(cpu))}>
                      {cpu.toFixed(0)}%
                    </span>
                  </div>
                  <MiniSparkline
                    data={history as unknown as Array<Record<string, number | string>>}
                    dataKey="cpu"
                    color="#34D399"
                    isFa={isFa}
                  />
                </div>

                <div className="rounded-xl border border-white/8 bg-[#0A0A0C] p-2.5">
                  <div className="flex items-center justify-between font-sans text-[10px] text-ink-muted">
                    <span className="inline-flex items-center gap-1">
                      <HardDrive className="h-3 w-3 text-[#38BDF8]" /> {isFa ? "حافظه گرافیکی" : "VRAM"}
                    </span>
                    <span className={cn("font-semibold tabular-nums", thresholdColor(vramPct))}>
                      {latest?.gpu.available
                        ? isFa
                          ? `${vramUsedLabel}/${vramTotalGb} گیگ`
                          : `${vramUsedLabel}/${vramTotalGb}G`
                        : isFa
                          ? "ناموجود"
                          : "N/A"}
                    </span>
                  </div>
                  <MiniSparkline
                    data={history as unknown as Array<Record<string, number | string>>}
                    dataKey="vram"
                    color="#38BDF8"
                    isFa={isFa}
                  />
                </div>

                <div className="rounded-xl border border-white/8 bg-[#0A0A0C] p-2.5">
                  <div className="flex items-center justify-between font-sans text-[10px] text-ink-muted">
                    <span>{isFa ? "حافظه رم سیستم" : "HOST RAM"}</span>
                    <span className={cn("font-semibold tabular-nums", thresholdColor(ramPct))}>
                      {ramPct.toFixed(0)}%
                    </span>
                  </div>
                  <MiniSparkline
                    data={history as unknown as Array<Record<string, number | string>>}
                    dataKey="ram"
                    color="#A78BFA"
                    isFa={isFa}
                  />
                </div>

                <div className="rounded-xl border border-white/8 bg-[#0A0A0C] p-2.5">
                  <div className="flex items-center justify-between font-sans text-[10px] text-ink-muted">
                    <span className="inline-flex items-center gap-1">
                      <Thermometer className="h-3 w-3 text-amber-accent" /> {isFa ? "کارت گرافیک" : "GPU"}
                    </span>
                    <span className="font-semibold text-[#EDEDEF] tabular-nums">
                      {latest?.gpu.available
                        ? `${latest.gpu.temp_c}°C · ${latest.gpu.util_percent}%`
                        : isFa
                          ? "ناموجود"
                          : "N/A"}
                    </span>
                  </div>
                  <div dir="ltr" className="mt-2 truncate font-mono text-[10px] text-ink-muted">
                    {latest?.gpu.name || (isFa ? "در انتظار داده گرافیک" : "Awaiting GPU pulse")}
                  </div>
                </div>
              </div>

              <div className="rounded-xl border border-white/8 bg-[#0A0A0C] p-2.5">
                <div className="mb-2 flex items-center justify-between font-sans text-[10px] text-ink-muted">
                  <span className="inline-flex items-center gap-1">
                    <Server className="h-3 w-3 text-[#34D399]" />
                    {isFa ? "سرویس‌های محلی" : "LOCAL SERVICES"}
                  </span>
                  <span className="tabular-nums text-[#34D399]">
                    {isFa ? `${servicesUp} از ${servicesTotal} فعال` : `${servicesUp}/${servicesTotal} UP`}
                  </span>
                </div>
                <div className="grid grid-cols-2 gap-1.5 font-sans text-[10px]">
                  {SERVICE_LABELS.map((svc) => {
                    const up = Boolean(latest?.services[svc.key]);
                    return (
                      <div
                        key={svc.key}
                        className="flex items-center justify-between rounded-md border border-white/6 bg-[#121214] px-2 py-1"
                      >
                        <span className="flex items-center gap-1.5 truncate text-ink-secondary">
                          <span
                            className={cn(
                              "h-1.5 w-1.5 shrink-0 rounded-full",
                              up ? "bg-[#34D399]" : "bg-[#F87171]"
                            )}
                          />
                          {isFa ? svc.fa : svc.en}
                        </span>
                        <span dir="ltr" className="font-mono text-[9px] text-ink-muted tabular-nums">
                          :{svc.port}
                        </span>
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
});

export const BrainTelemetryHud = memo(function BrainTelemetryHud() {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";
  const { latest } = useAzarkTelemetry();
  const { rttMs } = useAzarkStreamControl();

  if (!latest) return null;
  const vramUsedGb = latest.gpu.available ? (latest.gpu.vram_used_mb / 1024).toFixed(1) : "—";
  const vramTotalGb = latest.gpu.available ? (latest.gpu.vram_total_mb / 1024).toFixed(1) : "—";

  return (
    <div className="pointer-events-none hidden w-full items-end justify-between px-5 pb-2 font-sans text-[10px] text-ink-muted/80 tabular-nums @lg/workspace:flex">
      <div className="flex flex-col gap-0.5">
        <span className="text-[9px] text-ink-muted/60">
          {isFa ? "پردازش و حافظه گرافیکی" : "COMPUTE · RTX VRAM"}
        </span>
        <div className="flex items-center gap-2">
          <span className={thresholdColor(latest.gpu.vram_percent)}>
            {latest.gpu.available
              ? isFa
                ? `${vramUsedGb} از ${vramTotalGb} گیگابایت`
                : `${vramUsedGb} / ${vramTotalGb} GB`
              : isFa
                ? "حالت پردازنده"
                : "CPU MODE"}
          </span>
          {latest.gpu.available && <span dir="ltr">· {latest.gpu.temp_c}°C</span>}
          <span>
            · {isFa ? `پردازنده ${Math.round(latest.cpu_percent)}%` : `CPU ${Math.round(latest.cpu_percent)}%`}
          </span>
        </div>
      </div>

      <div className="flex flex-col items-end gap-0.5">
        <span className="text-[9px] text-ink-muted/60">
          {isFa ? "صوت و ارتباط زنده" : "VOICE · TRANSPORT"}
        </span>
        <div className="flex items-center gap-2">
          <span className={latest.services.voice ? "text-[#34D399]" : "text-amber-accent"}>
            {isFa
              ? latest.services.voice
                ? "موتور صوتی فعال"
                : "موتور صوتی خاموش"
              : latest.services.voice
                ? "SPEACHES UP"
                : "SPEACHES OFF"}
          </span>
          <span>
            ·{" "}
            {isFa
              ? `رم ${latest.ram_used_gb.toFixed(1)} از ${latest.ram_total_gb.toFixed(1)} گیگ`
              : `RAM ${latest.ram_used_gb.toFixed(1)}/${latest.ram_total_gb.toFixed(1)}G`}
          </span>
          {rttMs !== null && (
            <span>· {isFa ? `تأخیر ${rttMs} م‌ث` : `WS ${rttMs}ms`}</span>
          )}
        </div>
      </div>
    </div>
  );
});
