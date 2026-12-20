"use client";

import { useCallback, useEffect, useState } from "react";
import { ExpandableTable } from "@/components/expandable-table";
import type { ExpandableColumn } from "@/components/expandable-table";
import { fetchAutonomousArtifacts } from "@/services/autonomousApi";
import type {
  AutonomousArtifactsResponse,
  BenchmarkArtifactRecord,
  MissionArtifactRecord,
  QueueRunArtifactRecord,
} from "@/types/autonomous";

function statusPillClass(status: string) {
  const normalized = status.toLowerCase();
  if (["completed", "passed", "succeeded", "success", "verified"].includes(normalized)) {
    return "border-primary/40 bg-primary/10 text-accent-primary";
  }
  if (["running", "queued", "pending", "partial"].includes(normalized)) {
    return "border-accent-warning/40 bg-accent-warning/10 text-accent-warning";
  }
  if (["failed", "error", "rejected"].includes(normalized)) {
    return "border-accent-danger/40 bg-accent-danger/10 text-accent-danger";
  }
  return "border-border-subtle bg-surface-elevated text-ink-secondary";
}

function StatusPill({ status }: { status: string }) {
  return (
    <span className={`inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${statusPillClass(status)}`}>
      {status}
    </span>
  );
}

function formatElapsed(seconds?: number | null) {
  if (seconds == null || !Number.isFinite(seconds)) return "—";
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  const minutes = Math.floor(seconds / 60);
  const remainder = Math.floor(seconds % 60);
  return `${minutes}m ${remainder}s`;
}

function formatTimestamp(value?: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function MissionDetails({
  mission,
  isFa,
}: {
  mission: MissionArtifactRecord;
  isFa: boolean;
}) {
  const attempts = mission.attempts ?? [];
  return (
    <div className="space-y-3">
      <dl className="grid gap-3 sm:grid-cols-2">
        <div>
          <dt className="text-[10px] font-semibold uppercase tracking-wide text-ink-muted">
            {isFa ? "دلیل توقف" : "Stop reason"}
          </dt>
          <dd className="mt-1 break-words text-xs text-ink-secondary">{mission.reason || "—"}</dd>
        </div>
        <div>
          <dt className="text-[10px] font-semibold uppercase tracking-wide text-ink-muted">
            {isFa ? "شاخه و تعهد" : "Branch and commit"}
          </dt>
          <dd className="mt-1 break-all font-mono text-xs text-ink-secondary">
            {[mission.branch, mission.commit_sha].filter(Boolean).join(" · ") || "—"}
          </dd>
        </div>
        <div>
          <dt className="text-[10px] font-semibold uppercase tracking-wide text-ink-muted">
            {isFa ? "زمان‌بندی" : "Timing"}
          </dt>
          <dd className="mt-1 break-words text-xs text-ink-secondary">
            {formatTimestamp(mission.started_at_utc)}
            {mission.finished_at_utc ? ` · ${formatTimestamp(mission.finished_at_utc)}` : ""}
          </dd>
        </div>
      </dl>
      <div>
        <h5 className="mb-2 text-[10px] font-semibold uppercase tracking-wide text-ink-muted">
          {isFa ? `تلاش‌ها (${attempts.length})` : `Attempts (${attempts.length})`}
        </h5>
        {attempts.length === 0 ? (
          <p className="text-xs text-ink-muted">{isFa ? "تلاشی ثبت نشده است." : "No attempts recorded."}</p>
        ) : (
          <ol className="space-y-2">
            {attempts.map((attempt, index) => (
              <li key={`${mission.mission_id}-attempt-${attempt.attempt ?? index}`} className="rounded-lg border border-border-subtle bg-surface px-3 py-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-mono text-[11px] text-ink-secondary">
                    {isFa ? "تلاش" : "Attempt"} {attempt.attempt ?? index + 1}
                  </span>
                  <StatusPill status={attempt.status} />
                </div>
                <p className="mt-1 break-words text-xs text-ink-primary">{attempt.verification_output || "—"}</p>
                <p className="mt-1 text-[10px] text-ink-muted">
                  {formatElapsed(attempt.elapsed_s)}
                  {attempt.commit_sha ? ` · ${attempt.commit_sha}` : ""}
                  {attempt.gen_tps != null ? ` · ${attempt.gen_tps} tokens/s` : ""}
                </p>
              </li>
            ))}
          </ol>
        )}
      </div>
    </div>
  );
}

function QueueRunDetails({
  run,
  isFa,
}: {
  run: QueueRunArtifactRecord;
  isFa: boolean;
}) {
  const results = run.results ?? [];
  return (
    <div className="space-y-3">
      <dl className="grid gap-3 sm:grid-cols-2">
        <div>
          <dt className="text-[10px] font-semibold uppercase tracking-wide text-ink-muted">
            {isFa ? "شناسه صف" : "Queue ID"}
          </dt>
          <dd className="mt-1 break-all font-mono text-xs text-ink-secondary">{run.queue_run_id || "—"}</dd>
        </div>
        <div>
          <dt className="text-[10px] font-semibold uppercase tracking-wide text-ink-muted">
            {isFa ? "شاخه" : "Branch"}
          </dt>
          <dd className="mt-1 break-all font-mono text-xs text-ink-secondary">{run.branch || "—"}</dd>
        </div>
        <div>
          <dt className="text-[10px] font-semibold uppercase tracking-wide text-ink-muted">
            {isFa ? "زمان آغاز و مدت" : "Started and elapsed"}
          </dt>
          <dd className="mt-1 break-words text-xs text-ink-secondary">
            {formatTimestamp(run.started_at_utc)} · {formatElapsed(run.total_elapsed_s)}
          </dd>
        </div>
      </dl>
      <div>
        <h5 className="mb-2 text-[10px] font-semibold uppercase tracking-wide text-ink-muted">
          {isFa ? `نتایج (${results.length})` : `Results (${results.length})`}
        </h5>
        {results.length === 0 ? (
          <p className="text-xs text-ink-muted">{isFa ? "نتیجه‌ای ثبت نشده است." : "No results recorded."}</p>
        ) : (
          <ul className="space-y-2">
            {results.map((result) => (
              <li key={result.task_id} className="rounded-lg border border-border-subtle bg-surface px-3 py-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="break-all font-mono text-[11px] text-ink-secondary">{result.task_id}</span>
                  <StatusPill status={result.status} />
                </div>
                <p className="mt-1 break-words text-xs text-ink-primary">{result.target_file || "—"}</p>
                <p className="mt-1 break-words text-xs text-ink-secondary">{result.reason || "—"}</p>
                <p className="mt-1 text-[10px] text-ink-muted">
                  {result.model_name || "—"}{result.commit_sha ? ` · ${result.commit_sha}` : ""}
                </p>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

function BenchmarkDetails({
  benchmark,
  isFa,
}: {
  benchmark: BenchmarkArtifactRecord;
  isFa: boolean;
}) {
  const stages = Object.entries(benchmark.stages ?? {});
  const peaks = Object.entries(benchmark.hardware_peaks ?? {});
  return (
    <div className="space-y-4">
      <dl className="grid gap-3 sm:grid-cols-2">
        <div>
          <dt className="text-[10px] font-semibold uppercase tracking-wide text-ink-muted">
            {isFa ? "دلیل توقف" : "Stop reason"}
          </dt>
          <dd className="mt-1 break-words text-xs text-ink-secondary">{benchmark.stop_reason || "—"}</dd>
        </div>
        <div>
          <dt className="text-[10px] font-semibold uppercase tracking-wide text-ink-muted">
            {isFa ? "پایان اجرا" : "Finished"}
          </dt>
          <dd className="mt-1 break-words text-xs text-ink-secondary">{formatTimestamp(benchmark.finished_at_utc)}</dd>
        </div>
      </dl>
      <div className="grid gap-4 lg:grid-cols-2">
      <div>
        <h5 className="mb-2 text-[10px] font-semibold uppercase tracking-wide text-ink-muted">
          {isFa ? "اوج مصرف سخت‌افزار" : "Hardware peaks"}
        </h5>
        {peaks.length === 0 ? (
          <p className="text-xs text-ink-muted">{isFa ? "داده‌ای موجود نیست." : "No hardware data recorded."}</p>
        ) : (
          <dl className="grid grid-cols-2 gap-2">
            {peaks.map(([name, value]) => (
              <div key={name} className="rounded-lg border border-border-subtle bg-surface px-3 py-2">
                <dt className="text-[10px] text-ink-muted">{name}</dt>
                <dd className="mt-1 font-mono text-xs text-ink-primary">{value ?? "—"}</dd>
              </div>
            ))}
          </dl>
        )}
      </div>
      <div>
        <h5 className="mb-2 text-[10px] font-semibold uppercase tracking-wide text-ink-muted">
          {isFa ? "مراحل آزمون" : "Benchmark stages"}
        </h5>
        {stages.length === 0 ? (
          <p className="text-xs text-ink-muted">{isFa ? "مرحله‌ای ثبت نشده است." : "No stages recorded."}</p>
        ) : (
          <ul className="space-y-2">
            {stages.map(([name, stage]) => (
              <li key={name} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border-subtle bg-surface px-3 py-2">
                <span className="text-xs text-ink-primary">{name}</span>
                <span className="text-[10px] text-ink-secondary">
                  {stage.runs != null ? `${stage.passed ?? "—"}/${stage.runs} ${isFa ? "موفق" : "passed"}` : (isFa ? "تعداد اجرا ثبت نشده" : "Run count unreported")}
                  {stage.pass_rate_pct != null ? ` · ${stage.pass_rate_pct.toFixed(1)}%` : ""}
                  {stage.avg_wall_s != null ? ` · ${formatElapsed(stage.avg_wall_s)}` : ""}
                  {stage.avg_tps != null ? ` · ${stage.avg_tps.toFixed(1)} TPS` : ""}
                  {stage.max_vram_mib != null ? ` · ${stage.max_vram_mib.toFixed(0)} MiB VRAM` : ""}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>
      </div>
    </div>
  );
}

export default function MissionArtifactsPanel({ isFa }: { isFa: boolean }) {
  const [data, setData] = useState<AutonomousArtifactsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setData(await fetchAutonomousArtifacts(20));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to fetch artifacts");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void load();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [load]);

  const missions = data?.missions ?? [];
  const queueRuns = data?.queue_runs ?? [];
  const benchmarks = data?.benchmarks ?? [];

  const missionColumns: ExpandableColumn<MissionArtifactRecord>[] = [
    {
      key: "status",
      header: isFa ? "وضعیت" : "Status",
      render: (mission) => <StatusPill status={mission.status} />,
      width: "9rem",
    },
    {
      key: "mission_id",
      header: isFa ? "شناسه مأموریت" : "Mission",
      render: (mission) => <span className="font-mono text-[11px]">{mission.mission_id.slice(0, 12)}</span>,
      width: "9rem",
    },
    {
      key: "target_file",
      header: isFa ? "پرونده هدف" : "Target",
      render: (mission) => <span className="max-w-56 truncate font-mono text-[11px]" title={mission.target_file}>{mission.target_file || "—"}</span>,
    },
    {
      key: "model_name",
      header: isFa ? "مدل" : "Model",
      render: (mission) => <span className="text-xs">{mission.model_name || "—"}</span>,
      width: "9rem",
      narrowHide: true,
    },
    {
      key: "total_elapsed_s",
      header: isFa ? "زمان" : "Elapsed",
      render: (mission) => <span className="font-mono text-[11px]">{formatElapsed(mission.total_elapsed_s)}</span>,
      width: "6rem",
      narrowHide: true,
    },
  ];

  const queueColumns: ExpandableColumn<QueueRunArtifactRecord>[] = [
    {
      key: "status",
      header: isFa ? "وضعیت" : "Status",
      render: (run) => <StatusPill status={run.status} />,
      width: "9rem",
    },
    {
      key: "queue_run_id",
      header: isFa ? "شناسه اجرا" : "Run",
      render: (run) => <span className="font-mono text-[11px]">{run.queue_run_id.slice(0, 12)}</span>,
      width: "9rem",
    },
    {
      key: "queue_name",
      header: isFa ? "صف" : "Queue",
      render: (run) => <span className="text-xs">{run.queue_name || "—"}</span>,
    },
    {
      key: "task_count",
      header: isFa ? "وظایف" : "Tasks",
      render: (run) => <span className="font-mono text-[11px]">{run.succeeded_tasks}/{run.total_tasks}</span>,
      width: "6rem",
    },
    {
      key: "total_elapsed_s",
      header: isFa ? "زمان" : "Elapsed",
      render: (run) => <span className="font-mono text-[11px]">{formatElapsed(run.total_elapsed_s)}</span>,
      width: "6rem",
      narrowHide: true,
    },
  ];

  const benchmarkColumns: ExpandableColumn<BenchmarkArtifactRecord>[] = [
    {
      key: "run_id",
      header: isFa ? "شناسه اجرا" : "Run",
      render: (run) => <span className="font-mono text-[11px]">{run.run_id.slice(0, 12)}</span>,
      width: "9rem",
    },
    {
      key: "cycles_completed",
      header: isFa ? "دوره‌ها" : "Cycles",
      render: (run) => <span className="font-mono text-xs">{run.cycles_completed ?? "—"}</span>,
      width: "6rem",
    },
    {
      key: "total_elapsed_min",
      header: isFa ? "زمان" : "Elapsed",
      render: (run) => <span className="font-mono text-[11px]">{run.total_elapsed_min == null ? "—" : `${run.total_elapsed_min.toFixed(1)}m`}</span>,
      width: "6rem",
    },
    {
      key: "finished_at_utc",
      header: isFa ? "پایان" : "Finished",
      render: (run) => <span className="text-xs">{formatTimestamp(run.finished_at_utc)}</span>,
      narrowHide: true,
    },
  ];

  return (
    <section className="flex h-full min-h-0 flex-col overflow-hidden bg-surface text-ink-primary" dir={isFa ? "rtl" : "ltr"}>
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-border-subtle px-4 py-3">
        <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
          <h3 className="text-sm font-semibold text-ink-primary">
            {isFa ? "آرتیفکت‌های مأموریت" : "Mission Artifacts"}
          </h3>
          {data && (
            <p className="text-[11px] text-ink-muted">
              {missions.length} {isFa ? "مأموریت" : "missions"}
              <span aria-hidden="true"> · </span>
              {queueRuns.length} {isFa ? "اجرای صف" : "queue runs"}
              <span aria-hidden="true"> · </span>
              {benchmarks.length} {isFa ? "آزمون" : "benchmarks"}
            </p>
          )}
        </div>
        <button
          type="button"
          onClick={() => void load()}
          disabled={loading}
          className="inline-flex min-h-9 items-center gap-2 rounded-lg border border-border-strong bg-surface px-3 text-xs font-medium text-ink-secondary transition-colors hover:bg-surface-elevated focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent-primary disabled:cursor-not-allowed disabled:opacity-50"
        >
          <svg className={loading ? "animate-spin" : ""} width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
            <path d="M20 7v5h-5M4 17v-5h5" />
            <path d="M5.6 9a7 7 0 0 1 11.6-2L20 12M4 12l2.8 5a7 7 0 0 0 11.6-2" />
          </svg>
          {isFa ? "بازخوانی" : "Refresh"}
        </button>
      </header>

      {error && (
        <div role="alert" className="mx-4 mt-3 rounded-lg border border-accent-danger/40 bg-accent-danger/10 px-3 py-2 text-xs text-accent-danger">
          {error}
        </div>
      )}

      <div className="min-h-0 flex-1 space-y-5 overflow-y-auto p-4">
        {loading && !data ? (
          <p role="status" className="py-8 text-center text-xs text-ink-muted">
            {isFa ? "در حال بارگیری آرتیفکت‌ها..." : "Loading artifacts..."}
          </p>
        ) : (
          <>
            <section aria-labelledby="mission-artifacts-missions-heading">
              <h4 id="mission-artifacts-missions-heading" className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-ink-secondary">
                {isFa ? "مأموریت‌ها" : "Missions"}
              </h4>
              {missions.length > 0 ? (
                <ExpandableTable
                  data={missions}
                  columns={missionColumns}
                  getRowId={(mission) => mission.mission_id}
                  renderDetail={(mission) => <MissionDetails mission={mission} isFa={isFa} />}
                  caption={isFa ? "فهرست مأموریت‌ها، جزئیات با بازکردن هر ردیف" : "Mission records; expand a row for full details"}
                  rowLabel={(mission) => isFa ? `تغییر جزئیات مأموریت ${mission.mission_id}` : `Toggle mission ${mission.mission_id} details`}
                  single
                />
              ) : (
                <p className="rounded-lg border border-border-subtle bg-surface-elevated px-3 py-4 text-center text-xs text-ink-muted">
                  {isFa ? "مأموریتی ثبت نشده است." : "No missions recorded."}
                </p>
              )}
            </section>

            <section aria-labelledby="mission-artifacts-queue-heading">
              <h4 id="mission-artifacts-queue-heading" className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-ink-secondary">
                {isFa ? "اجراهای صف" : "Queue Runs"}
              </h4>
              {queueRuns.length > 0 ? (
                <ExpandableTable
                  data={queueRuns}
                  columns={queueColumns}
                  getRowId={(run) => run.queue_run_id}
                  renderDetail={(run) => <QueueRunDetails run={run} isFa={isFa} />}
                  caption={isFa ? "اجراهای صف، جزئیات با بازکردن هر ردیف" : "Queue runs; expand a row for full details"}
                  rowLabel={(run) => isFa ? `تغییر جزئیات اجرای ${run.queue_run_id}` : `Toggle queue run ${run.queue_run_id} details`}
                  single
                />
              ) : (
                <p className="rounded-lg border border-border-subtle bg-surface-elevated px-3 py-4 text-center text-xs text-ink-muted">
                  {isFa ? "اجرای صفی ثبت نشده است." : "No queue runs recorded."}
                </p>
              )}
            </section>

            <section aria-labelledby="mission-artifacts-benchmarks-heading">
              <h4 id="mission-artifacts-benchmarks-heading" className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-ink-secondary">
                {isFa ? "آزمون‌های تأییدشده" : "Verified Benchmark Runs"}
              </h4>
              {benchmarks.length > 0 ? (
                <ExpandableTable
                  data={benchmarks}
                  columns={benchmarkColumns}
                  getRowId={(run) => run.run_id}
                  renderDetail={(run) => <BenchmarkDetails benchmark={run} isFa={isFa} />}
                  caption={isFa ? "اجراهای آزمون، جزئیات با بازکردن هر ردیف" : "Benchmark runs; expand a row for full details"}
                  rowLabel={(run) => isFa ? `تغییر جزئیات آزمون ${run.run_id}` : `Toggle benchmark ${run.run_id} details`}
                  single
                />
              ) : (
                <p className="rounded-lg border border-border-subtle bg-surface-elevated px-3 py-4 text-center text-xs text-ink-muted">
                  {isFa ? "اجرای آزمونی ثبت نشده است." : "No benchmark runs recorded."}
                </p>
              )}
            </section>
          </>
        )}
      </div>
    </section>
  );
}
