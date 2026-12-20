"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Cpu,
  FileCode2,
  Flame,
  GitCommitHorizontal,
  Layers,
  RefreshCw,
  XCircle,
} from "lucide-react";
import { fetchAutonomousArtifacts } from "@/services/autonomousApi";
import type { AutonomousArtifactsResponse } from "@/types/autonomous";
import { cn } from "@/lib/ui/cn";

interface MissionArtifactsPanelProps {
  isFa: boolean;
}

function statusPillClass(status: string): string {
  const s = (status || "").toLowerCase();
  if (s === "committed" || s === "completed" || s === "passed") {
    return "border-primary/40 bg-primary/15 text-primary";
  }
  if (s === "partial") {
    return "border-accent-warning/40 bg-accent-warning/15 text-accent-warning";
  }
  return "border-accent-danger/40 bg-accent-danger/15 text-accent-danger";
}

export default function MissionArtifactsPanel({ isFa }: MissionArtifactsPanelProps) {
  const [data, setData] = useState<AutonomousArtifactsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [expandedMission, setExpandedMission] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetchAutonomousArtifacts(20);
      setData(res);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load mission artifacts.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const t = setTimeout(() => { void load(); }, 0);
    return () => clearTimeout(t);
  }, [load]);

  if (loading && !data) {
    return (
      <div className="space-y-4 p-4">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          {[1, 2, 3].map((k) => (
            <div key={k} className="h-28 animate-pulse rounded-xl border border-border-subtle bg-surface" />
          ))}
        </div>
        <div className="h-64 animate-pulse rounded-xl border border-border-subtle bg-surface" />
      </div>
    );
  }

  const missions = data?.missions ?? [];
  const queueRuns = data?.queue_runs ?? [];
  const benchmarks = data?.benchmarks ?? [];

  return (
    <div className="min-h-0 flex-1 space-y-5 overflow-y-auto p-4 text-foreground">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-foreground">
            {isFa ? "گزارش‌های واقعی مأموریت‌ها و بنچمارک‌های ۴۰ دقیقه‌ای" : "Disk Mission Reports & 40-Min E2E Benchmarks"}
          </h3>
          <p className="font-mono text-[11px] text-ink-muted">
            {isFa
              ? `${missions.length} مأموریت فردی · ${queueRuns.length} صف اجرا · ${benchmarks.length} بنچمارک E2E`
              : `${missions.length} missions · ${queueRuns.length} queue runs · ${benchmarks.length} E2E benchmarks`}
          </p>
        </div>
        <button
          type="button"
          onClick={() => void load()}
          className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-border-subtle bg-surface px-3 font-mono text-[11px] text-ink-secondary hover:border-primary/40 hover:text-primary cursor-pointer"
        >
          <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
          <span>{isFa ? "به‌روزرسانی" : "Refresh"}</span>
        </button>
      </div>

      {error && (
        <div className="rounded-xl border border-accent-danger/35 bg-accent-danger/10 px-3.5 py-2.5 font-mono text-xs text-accent-danger">
          {error}
        </div>
      )}

      {/* 1) 40-Min E2E Benchmarks */}
      {benchmarks.length > 0 && (
        <section className="space-y-2.5">
          <div className="flex items-center gap-2 font-mono text-[11px] uppercase tracking-wider text-ink-muted">
            <Flame className="h-3.5 w-3.5 text-accent-warning" />
            <span>{isFa ? "بنچمارک‌های E2E ثبت‌شده" : "Verified E2E Benchmark Runs"}</span>
          </div>
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
            {benchmarks.map((b) => {
              const stageEntries = Object.entries(b.stages || {});
              return (
                <div
                  key={b.run_id}
                  dir="ltr"
                  className="rounded-xl border border-border-subtle bg-surface p-3.5 space-y-3 font-mono text-xs"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-primary">{b.run_id}</span>
                    <span className="rounded-full border border-primary/35 bg-primary/10 px-2 py-0.5 text-[10px] text-primary tabular-nums">
                      {b.cycles_completed ?? "--"} cycles · {b.total_elapsed_min ?? "--"}m
                    </span>
                  </div>

                  <div className="grid grid-cols-4 gap-2 text-[10px]">
                    <div className="rounded-lg border border-border-subtle bg-canvas p-2">
                      <div className="text-ink-muted">PEAK TEMP</div>
                      <div className="mt-0.5 font-bold text-foreground tabular-nums">
                        {b.hardware_peaks?.peak_gpu_temp_c != null ? `${b.hardware_peaks.peak_gpu_temp_c}°C` : "--"}
                      </div>
                    </div>
                    <div className="rounded-lg border border-border-subtle bg-canvas p-2">
                      <div className="text-ink-muted">PEAK PWR</div>
                      <div className="mt-0.5 font-bold text-primary tabular-nums">
                        {b.hardware_peaks?.peak_gpu_power_w != null ? `${b.hardware_peaks.peak_gpu_power_w}W` : "--"}
                      </div>
                    </div>
                    <div className="rounded-lg border border-border-subtle bg-canvas p-2">
                      <div className="text-ink-muted">PEAK VRAM</div>
                      <div className="mt-0.5 font-bold text-primary tabular-nums">
                        {b.hardware_peaks?.peak_vram_mib != null ? `${b.hardware_peaks.peak_vram_mib}M` : "--"}
                      </div>
                    </div>
                    <div className="rounded-lg border border-border-subtle bg-canvas p-2">
                      <div className="text-ink-muted">PEAK ZRAM</div>
                      <div className="mt-0.5 font-bold text-[#A78BFA] tabular-nums">
                        {b.hardware_peaks?.peak_zram_mib != null ? `${Math.round(b.hardware_peaks.peak_zram_mib)}M` : "--"}
                      </div>
                    </div>
                  </div>

                  {stageEntries.length > 0 && (
                    <div className="space-y-1.5 border-t border-border-subtle pt-2.5">
                      {stageEntries.map(([name, st]) => {
                        const pct = st.pass_rate_pct ?? 0;
                        return (
                          <div key={name} className="flex items-center justify-between gap-2 text-[10.5px]">
                            <span className="truncate text-ink-secondary">{name}</span>
                            <div className="flex items-center gap-2.5 tabular-nums">
                              <span className="text-ink-muted">{st.avg_tps ? `${st.avg_tps} tok/s` : `${st.avg_wall_s ?? "--"}s`}</span>
                              <span className={cn("font-semibold", pct >= 95 ? "text-primary" : pct >= 80 ? "text-accent-warning" : "text-accent-danger")}>
                                {st.passed ?? 0}/{st.runs ?? 0} ({pct}%)
                              </span>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      )}

      {/* 2) Individual Missions (msn-*.json) with Attempt Tracker */}
      <section className="space-y-2.5">
        <div className="flex items-center gap-2 font-mono text-[11px] uppercase tracking-wider text-ink-muted">
          <FileCode2 className="h-3.5 w-3.5 text-primary" />
          <span>{isFa ? "مأموریت‌های خودمختار روی دیسک (msn-*)" : "Autonomous Mission Runs (msn-*)"}</span>
        </div>

        {missions.length === 0 ? (
          <div className="rounded-xl border border-dashed border-border-subtle p-6 text-center font-mono text-xs text-ink-muted">
            {isFa ? "هنوز فایل مأموریتی روی دیسک ثبت نشده است." : "No mission JSON reports found on disk."}
          </div>
        ) : (
          <div className="space-y-2">
            {missions.map((m) => {
              const isOpen = expandedMission === m.mission_id;
              return (
                <div
                  key={m.mission_id}
                  className="rounded-xl border border-border-subtle bg-surface overflow-hidden"
                >
                  <button
                    type="button"
                    onClick={() => setExpandedMission(isOpen ? null : m.mission_id)}
                    className="flex w-full flex-wrap items-center justify-between gap-2 px-3.5 py-2.5 text-start hover:bg-white/[0.02] cursor-pointer"
                  >
                    <div dir="ltr" className="flex min-w-0 items-center gap-2.5 font-mono text-xs">
                      <span className={cn("rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase", statusPillClass(m.status))}>
                        {m.status}
                      </span>
                      <span className="font-semibold text-foreground">{m.mission_id}</span>
                      <span className="hidden truncate text-[11px] text-primary sm:inline">{m.target_file}</span>
                    </div>

                    <div dir="ltr" className="flex items-center gap-2.5 font-mono text-[10.5px] text-ink-muted tabular-nums">
                      {/* Attempt Tracker Pills */}
                      <div className="flex items-center gap-1" title="Attempts tracker">
                        {m.attempts.map((a, idx) => (
                          <span
                            key={idx}
                            className={cn(
                              "h-2.5 w-4 rounded-xs",
                              a.status === "committed" || a.status === "passed"
                                ? "bg-primary"
                                : "bg-accent-danger/80"
                            )}
                          />
                        ))}
                      </div>
                      <span className="inline-flex items-center gap-1">
                        <Cpu className="h-3 w-3" /> {m.model_name}
                      </span>
                      {m.total_elapsed_s != null && (
                        <span className="inline-flex items-center gap-1">
                          <Clock className="h-3 w-3" /> {m.total_elapsed_s}s
                        </span>
                      )}
                      {m.commit_sha && (
                        <span className="inline-flex items-center gap-1 text-primary">
                          <GitCommitHorizontal className="h-3 w-3" /> {m.commit_sha}
                        </span>
                      )}
                      {isOpen ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                    </div>
                  </button>

                  {isOpen && (
                    <div dir="ltr" className="border-t border-border-subtle bg-canvas p-3.5 space-y-2.5 font-mono text-[11px]">
                      <div className="text-ink-secondary">{m.reason}</div>
                      <div className="space-y-2">
                        {m.attempts.map((a, idx) => (
                          <div key={idx} className="rounded-lg border border-border-subtle bg-surface p-2.5 space-y-1.5">
                            <div className="flex items-center justify-between text-[10.5px]">
                              <span className="inline-flex items-center gap-1.5 font-semibold">
                                {a.status === "committed" || a.status === "passed" ? (
                                  <CheckCircle2 className="h-3.5 w-3.5 text-primary" />
                                ) : (
                                  <XCircle className="h-3.5 w-3.5 text-accent-danger" />
                                )}
                                Attempt #{a.attempt ?? idx + 1} · {a.status}
                              </span>
                              <span className="text-ink-muted tabular-nums">
                                {a.gen_tps != null ? `${a.gen_tps} tok/s · ` : ""}
                                {a.elapsed_s != null ? `${a.elapsed_s}s` : ""}
                              </span>
                            </div>
                            {a.verification_output && (
                              <pre className="max-h-40 overflow-auto whitespace-pre-wrap rounded bg-canvas p-2 text-[10px] leading-relaxed text-ink-secondary">
                                {a.verification_output}
                              </pre>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* 3) Queue Runs (qrun-*.json) */}
      {queueRuns.length > 0 && (
        <section className="space-y-2.5">
          <div className="flex items-center gap-2 font-mono text-[11px] uppercase tracking-wider text-ink-muted">
            <Layers className="h-3.5 w-3.5 text-primary" />
            <span>{isFa ? "صف‌های اجرای چندمأموریتی (qrun-*)" : "Mission Queue Runs (qrun-*)"}</span>
          </div>
          <div className="space-y-2">
            {queueRuns.map((q) => (
              <div key={q.queue_run_id} dir="ltr" className="rounded-xl border border-border-subtle bg-surface p-3.5 font-mono text-xs space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className={cn("rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase", statusPillClass(q.status))}>
                      {q.status}
                    </span>
                    <span className="font-semibold text-foreground">{q.queue_run_id}</span>
                    <span className="text-[11px] text-ink-muted">{q.queue_name}</span>
                  </div>
                  <span className="text-[11px] text-ink-muted tabular-nums">
                    {q.succeeded_tasks}/{q.total_tasks} passed · {q.total_elapsed_s ? `${Math.round(q.total_elapsed_s)}s` : "--"}
                  </span>
                </div>
                <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-3">
                  {q.results.map((r, idx) => (
                    <div key={idx} className="rounded-lg border border-border-subtle bg-canvas p-2 text-[10.5px]">
                      <div className="flex items-center justify-between gap-1">
                        <span className="truncate font-semibold text-foreground">{r.task_id}</span>
                        <span className={cn("text-[9.5px] uppercase", r.status === "committed" ? "text-primary" : "text-accent-danger")}>
                          {r.status}
                        </span>
                      </div>
                      <div className="mt-0.5 truncate text-[10px] text-ink-muted">{r.target_file}</div>
                    </div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
