"use client";

import React, { memo } from "react";
import { Square } from "lucide-react";
import { useVoicePlayback, voiceController } from "@/lib/voice/voiceController";
import { Matrix } from "@/components/ui/matrix";
import { LiveWaveform } from "@/components/ui/live-waveform";
import { cn } from "@/lib/ui/cn";

interface VoicePresenceDockProps {
  locale: string;
}

function formatClock(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "00:00";
  const whole = Math.floor(seconds);
  const mins = Math.floor(whole / 60);
  const secs = whole % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

function formatEngineLabel(provider: string, model: string, lang: string): string {
  const p = (provider || "").toLowerCase();
  const m = (model || "").toLowerCase();
  if (p === "elevenlabs") return `ELEVENLABS · ${(lang || "AUTO").toUpperCase()}`;
  if (p === "edge-neural") return `NEURAL · ${(lang || "FA").toUpperCase()}`;
  if (m.includes("piper")) return "LOCAL · PIPER FA";
  if (m.includes("kokoro")) return "LOCAL · KOKORO EN";
  if (lang === "fa") return "LOCAL · FA";
  if (lang === "en") return "LOCAL · EN";
  return "LOCAL VOICE";
}

const VoicePresenceDock = memo(function VoicePresenceDock({ locale }: VoicePresenceDockProps) {
  const playback = useVoicePlayback();
  const isFa = locale === "fa";

  if (playback.status !== "synthesizing" && playback.status !== "speaking") {
    return null;
  }

  const isSpeaking = playback.status === "speaking";
  const progressPct =
    playback.durationSec > 0
      ? Math.min(100, Math.max(0, (playback.elapsedSec / playback.durationSec) * 100))
      : 0;

  return (
    <div
      role="status"
      aria-live="polite"
      className="relative shrink-0 overflow-hidden border-b border-border-subtle bg-canvas px-4 py-2.5"
    >
      {/* Hairline progress rail */}
      <div className="pointer-events-none absolute inset-x-0 top-0 h-[1px] bg-border-subtle">
        <div
          className={cn(
            "h-full transition-[width] duration-150 ease-out motion-reduce:transition-none",
            isSpeaking
              ? "bg-gradient-to-r from-primary via-primary to-primary"
              : "w-1/3 animate-pulse bg-primary/70"
          )}
          style={isSpeaking ? { width: `${progressPct}%` } : undefined}
        />
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3">
        {/* Start: SVG Dot-Matrix Emblem + Utterance Telemetry */}
        <div className="flex min-w-0 flex-1 items-center gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-border-subtle bg-surface">
            <Matrix
              rows={7}
              cols={7}
              size={3}
              gap={1.5}
              mode={isSpeaking ? "vu" : "loader"}
              levels={playback.levels}
              activeColor={isSpeaking ? "#34D399" : "#22D3EE"}
              inactiveColor="#27272A"
              ariaLabel={isSpeaking ? "AZARK speaking matrix" : "AZARK synthesizing matrix"}
            />
          </div>

          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2 font-mono text-[10px]">
              <span
                className={cn(
                  "font-semibold uppercase tracking-wider",
                  isSpeaking ? "text-primary" : "text-primary"
                )}
              >
                {isSpeaking
                  ? isFa
                    ? "آزارک در حال صحبت است"
                    : "AZARK SPEAKING"
                  : isFa
                    ? "در حال تولید صدا..."
                    : "SYNTHESIZING VOICE..."}
              </span>
              <span
                dir="ltr"
                className="rounded border border-border-subtle bg-surface px-1.5 py-0.5 text-[9px] text-ink-muted"
              >
                {formatEngineLabel(playback.provider, playback.model, playback.lang)}
              </span>
              {isSpeaking && (
                <span dir="ltr" className="text-[10px] text-ink-muted tabular-nums">
                  {formatClock(playback.elapsedSec)}
                  {playback.durationSec > 0 ? ` / ${formatClock(playback.durationSec)}` : ""}
                </span>
              )}
            </div>
            {playback.previewText && (
              <p
                dir="auto"
                style={{ unicodeBidi: "plaintext" }}
                className="mt-0.5 truncate font-sans text-xs text-ink-secondary"
              >
                {playback.previewText}
              </p>
            )}
          </div>
        </div>

        {/* Center: HiDPI Canvas 2D Live Waveform */}
        <div className="hidden w-48 shrink-0 rounded-md border border-border-subtle bg-surface px-2.5 py-1 @xl/workspace:block @3xl/workspace:w-64">
          <LiveWaveform
            active={isSpeaking}
            processing={!isSpeaking}
            levels={playback.levels}
            mode="static"
            height={28}
            barWidth={2.5}
            barGap={2.5}
            barColor="#34D399"
            secondaryColor="#22D3EE"
            fadeEdges
          />
        </div>

        {/* End: Speed Cycle + Stop */}
        <div className="flex shrink-0 items-center gap-1.5 font-mono text-[10px]">
          <button
            type="button"
            onClick={() => voiceController.cycleSpeed()}
            title={isFa ? "تغییر سرعت پخش" : "Cycle playback speed"}
            className="min-h-11 rounded-md border border-border-subtle bg-surface px-2 text-ink-secondary transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary tabular-nums cursor-pointer @lg/workspace:min-h-9"
          >
            {playback.speed.toFixed(2).replace(/\.00$/, ".0")}x
          </button>
          <button
            type="button"
            onClick={() => voiceController.stop()}
            aria-label={isFa ? "توقف پخش صدا" : "Stop speaking"}
            className="inline-flex min-h-11 items-center gap-1 rounded-md border border-accent-danger/40 bg-accent-danger/10 px-2.5 text-accent-danger transition-colors hover:bg-accent-danger/20 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9"
          >
            <Square className="h-2.5 w-2.5 fill-current" />
            <span>{isFa ? "توقف" : "Stop"}</span>
          </button>
        </div>
      </div>
    </div>
  );
});

export default VoicePresenceDock;
