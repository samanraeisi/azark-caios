"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import {
  Activity,
  CheckCircle2,
  Clock,
  Cpu,
  Flame,
  GitBranch,
  GitCommitHorizontal,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Square,
  Terminal,
  Workflow,
  XCircle,
} from "lucide-react";
import {
  approveAutonomousGate,
  fetchAutonomousRunCommits,
  getAutonomousRunDetail,
  listAutonomousRuns,
  pauseAutonomousRun,
  resumeAutonomousRun,
  rollbackAutonomousRun,
  startAutonomousRun,
  stopAutonomousRun,
} from "@/services/autonomousApi";
import type {
  AutonomousCommitInfo,
  AutonomousCommitsResponse,
  AutonomousEventEnvelope,
  AutonomousRunSnapshot,
  AutonomousRunStatus,
} from "@/types/autonomous";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { cn } from "@/lib/ui/cn";
import MissionArtifactsPanel from "./MissionArtifactsPanel";

export interface AutonomousLabConsoleProps {
  /** Optional consolidated Overview view mounted inside the secondary sub-tab */
  overviewSlot?: React.ReactNode;
  /** Optional consolidated Topology view mounted inside the secondary sub-tab */
  topologySlot?: React.ReactNode;
  /** Initial sub-view when navigated via legacy deep-links (?tab=OVERVIEW or ?tab=DAG) */
  initialView?: "sandbox" | "overview" | "topology";
}

type LabSubView = "sandbox" | "artifacts" | "overview" | "topology";

interface LiveWsEventDetail {
  eventType?: string;
  payload?: Record<string, unknown>;
}

const DURATION_OPTIONS = [15, 30, 45, 60, 120] as const;

function buildDefaultBranchName(): string {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}`;
  return `azark/nightly-${stamp}`;
}

function formatDurationClock(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  const hrs = Math.floor(safe / 3600);
  const mins = Math.floor((safe % 3600) / 60);
  const secs = safe % 60;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(hrs)}:${pad(mins)}:${pad(secs)}`;
}

function formatShortTime(iso: string): string {
  try {
    return new Date(iso).toLocaleTimeString("en-GB", { hour12: false });
  } catch {
    return iso;
  }
}

function getStatusBadgeClasses(status: AutonomousRunStatus): string {
  switch (status) {
    case "RUNNING":
      return "border-primary/40 bg-primary/15 text-primary";
    case "PAUSED_OWNER":
      return "border-primary/40 bg-primary/15 text-primary";
    case "PAUSED_THERMAL":
    case "PAUSED_POLICY":
      return "border-accent-warning/45 bg-accent-warning/15 text-accent-warning";
    case "FAILED":
    case "STOPPED":
      return "border-accent-danger/40 bg-accent-danger/15 text-accent-danger";
    case "COMPLETED":
      return "border-primary/35 bg-primary/10 text-primary";
    default:
      return "border-border-strong bg-surface-elevated text-ink-secondary";
  }
}

function getEventAccent(eventType: string): { label: string; colorClass: string } {
  if (eventType.includes("rollback")) {
    return { label: "ROLLBACK", colorClass: "text-accent-danger border-accent-danger/35 bg-accent-danger/10" };
  }
  if (eventType.includes("policy")) {
    return { label: "POLICYGATE", colorClass: "text-accent-warning border-accent-warning/35 bg-accent-warning/10" };
  }
  if (eventType.includes("commit")) {
    return { label: "COMMIT", colorClass: "text-primary border-primary/35 bg-primary/10" };
  }
  if (eventType.includes("thermal")) {
    return { label: "GPU", colorClass: "text-primary border-primary/35 bg-primary/10" };
  }
  if (eventType.includes("cycle.started")) {
    return { label: "CYCLE", colorClass: "text-primary border-primary/30 bg-primary/10" };
  }
  if (eventType.includes("finished")) {
    return { label: "FINISHED", colorClass: "text-foreground border-border-strong bg-surface-elevated" };
  }
  return { label: "STEP", colorClass: "text-ink-secondary border-border-subtle bg-surface-elevated" };
}

function summarizeEventPayload(ev: AutonomousEventEnvelope): string {
  const p = ev.payload || {};
  if (ev.event_type === "sandbox.run.started") {
    return `Branch ${String(p.branch || "")} initialized at ${String(p.base_commit || "")} (${String(p.duration_minutes || "")}m budget)`;
  }
  if (ev.event_type === "sandbox.cycle.started") {
    return `Cycle #${String(p.cycle || "")}/${String(p.max_cycles || "")} started — ${String(p.goal || "")}`;
  }
  if (ev.event_type === "sandbox.cycle.step") {
    return `[${String(p.stage || "STEP")}] ${String(p.detail || "")}`;
  }
  if (ev.event_type === "sandbox.gpu.thermal") {
    const temp = p.temp_c != null ? `${p.temp_c}°C` : "N/A";
    const vram = p.vram_used_mb != null && p.vram_total_mb != null ? `${p.vram_used_mb}/${p.vram_total_mb} MB` : "N/A";
    return `GPU ${temp} · VRAM ${vram} · ${String(p.thermal_state || "UNAVAILABLE")}`;
  }
  if (ev.event_type === "sandbox.commit.created") {
    return `${String(p.commit_hash || "")} — ${String(p.message || "Commit created")}`;
  }
  if (ev.event_type === "sandbox.rollback.executed") {
    return `Reverted ${String(p.from_commit || "")} -> ${String(p.to_commit || "")} (${String(p.reason || "rollback")})`;
  }
  if (ev.event_type === "sandbox.policy.gate") {
    return `Hold [${String(p.risk_level || "HIGH")}]: ${String(p.action || "")} on ${String(p.command_or_path || "")}`;
  }
  if (ev.event_type === "sandbox.run.status_changed" || ev.event_type === "sandbox.run.finished") {
    return `${String(p.status || "")} — ${String(p.reason || "state updated")}`;
  }
  return JSON.stringify(p);
}

export default function AutonomousLabConsole({
  overviewSlot,
  topologySlot,
  initialView = "sandbox",
}: AutonomousLabConsoleProps) {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";

  const [subView, setSubView] = useState<LabSubView>(initialView);
  const [prevInitialView, setPrevInitialView] = useState<LabSubView>(initialView);
  if (initialView !== prevInitialView) {
    setPrevInitialView(initialView);
    setSubView(initialView);
  }

  // Run composer inputs (Row 2 Action Bar)
  const [promptInput, setPromptInput] = useState("");
  const [durationMinutes, setDurationMinutes] = useState<number>(30);
  const [maxCycles, setMaxCycles] = useState<number>(8);
  const [branchInput, setBranchInput] = useState<string>(() => buildDefaultBranchName());
  const [isLaunching, setIsLaunching] = useState(false);

  // Live control plane state
  const [runs, setRuns] = useState<AutonomousRunSnapshot[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [events, setEvents] = useState<AutonomousEventEnvelope[]>([]);
  const [commitsData, setCommitsData] = useState<AutonomousCommitsResponse | null>(null);
  const [selectedCommitSha, setSelectedCommitSha] = useState<string | null>(null);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [nowTickMs, setNowTickMs] = useState<number>(() => Date.now());

  const lastSeqRef = useRef<number>(0);

  const activeRun = useMemo(
    () => runs.find((r) => r.run_id === selectedRunId) ?? runs[0] ?? null,
    [runs, selectedRunId]
  );

  // Hydrate runs list on mount
  const loadRuns = useCallback(async () => {
    try {
      const list = await listAutonomousRuns(20);
      setRuns(list);
      setSelectedRunId((prev) => {
        if (prev && list.some((r) => r.run_id === prev)) return prev;
        return list[0]?.run_id ?? null;
      });
      setErrorMsg(null);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to load autonomous runs.");
    }
  }, []);

  // Hydrate events + commits for the selected run
  const syncActiveRun = useCallback(
    async (runId: string, resetBacklog = false, commitSha?: string | null) => {
      try {
        const afterSeq = resetBacklog ? 0 : lastSeqRef.current;
        const [detail, commits] = await Promise.all([
          getAutonomousRunDetail(runId, afterSeq),
          fetchAutonomousRunCommits(runId, {
            includeDiff: true,
            commit: commitSha || undefined,
          }),
        ]);

        setRuns((prev) => {
          const exists = prev.some((r) => r.run_id === detail.run.run_id);
          if (!exists) return [detail.run, ...prev];
          return prev.map((r) => (r.run_id === detail.run.run_id ? detail.run : r));
        });

        if (resetBacklog) {
          setEvents(detail.events);
          lastSeqRef.current = detail.events.length
            ? detail.events[detail.events.length - 1].seq
            : 0;
        } else if (detail.events.length > 0) {
          setEvents((prev) => {
            const seen = new Set(prev.map((e) => e.seq));
            const merged = [...prev];
            for (const ev of detail.events) {
              if (!seen.has(ev.seq)) merged.push(ev);
            }
            return merged.slice(-250);
          });
          lastSeqRef.current = detail.events[detail.events.length - 1].seq;
        }

        setCommitsData(commits);
        setErrorMsg(null);
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : "Failed to sync autonomous run.");
      }
    },
    []
  );

  useEffect(() => {
    const t = setTimeout(() => { void loadRuns(); }, 0);
    return () => clearTimeout(t);
  }, [loadRuns]);

  // Reset backlog whenever user switches active run
  useEffect(() => {
    if (!activeRun?.run_id) {
      lastSeqRef.current = 0;
      const t = setTimeout(() => {
        setEvents([]);
        setCommitsData(null);
      }, 0);
      return () => clearTimeout(t);
    }
    lastSeqRef.current = 0;
    const t = setTimeout(() => {
      setSelectedCommitSha(null);
      void syncActiveRun(activeRun.run_id, true, null);
    }, 0);
    return () => clearTimeout(t);
  }, [activeRun?.run_id, syncActiveRun]);

  // Listen to decoupled live WS events from AzarkStreamContext for zero-latency updates
  useEffect(() => {
    const onLiveWs = (ev: Event) => {
      const detail = (ev as CustomEvent<LiveWsEventDetail>).detail;
      if (!detail?.eventType || !detail.eventType.startsWith("sandbox.")) return;
      const runId = String(detail.payload?.run_id || "");
      if (activeRun && runId === activeRun.run_id) {
        void syncActiveRun(activeRun.run_id, false, selectedCommitSha);
      } else {
        void loadRuns();
      }
    };
    window.addEventListener("azark:ws:live-event", onLiveWs);
    return () => window.removeEventListener("azark:ws:live-event", onLiveWs);
  }, [activeRun, loadRuns, selectedCommitSha, syncActiveRun]);

  // Lightweight fallback sync every 4s only while active run is in an active state
  useEffect(() => {
    if (
      !activeRun ||
      !["RUNNING", "QUEUED", "PAUSED_THERMAL", "PAUSED_POLICY"].includes(activeRun.status)
    ) {
      return;
    }
    const timer = window.setInterval(() => {
      void syncActiveRun(activeRun.run_id, false, selectedCommitSha);
    }, 4000);
    return () => window.clearInterval(timer);
  }, [activeRun, selectedCommitSha, syncActiveRun]);

  // Smooth 1-second clock tick for elapsed/remaining countdowns
  useEffect(() => {
    if (!activeRun || activeRun.status !== "RUNNING") return;
    const id = window.setInterval(() => setNowTickMs(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [activeRun]);

  const handleLaunchRun = async (ev: React.FormEvent) => {
    ev.preventDefault();
    const prompt = promptInput.trim();
    if (!prompt || isLaunching) return;

    setIsLaunching(true);
    setErrorMsg(null);
    try {
      const created = await startAutonomousRun({
        prompt,
        duration_minutes: durationMinutes,
        max_cycles: maxCycles,
        isolation: {
          base_branch: "main",
          branch_name: branchInput.trim() || buildDefaultBranchName(),
          use_git_worktree: true,
        },
        origin: "dashboard",
      });
      setRuns((prev) => [created, ...prev.filter((r) => r.run_id !== created.run_id)]);
      setSelectedRunId(created.run_id);
      setPromptInput("");
      setBranchInput(buildDefaultBranchName());
      toast.success(
        isFa
          ? `مأموریت خودمختار روی شاخه ${created.branch} آغاز شد.`
          : `Autonomous run launched on isolated branch ${created.branch}.`
      );
      void syncActiveRun(created.run_id, true, null);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed to launch autonomous run.";
      setErrorMsg(msg);
      toast.error(msg);
    } finally {
      setIsLaunching(false);
    }
  };

  const handleControlAction = async (
    action: "pause" | "resume" | "stop" | "rollback",
    targetCommit = "base"
  ) => {
    if (!activeRun || busyAction) return;
    setBusyAction(action);
    setErrorMsg(null);
    try {
      let updated: AutonomousRunSnapshot;
      if (action === "pause") {
        updated = await pauseAutonomousRun(activeRun.run_id, "owner_inspect");
      } else if (action === "resume") {
        updated = await resumeAutonomousRun(activeRun.run_id);
      } else if (action === "stop") {
        updated = await stopAutonomousRun(activeRun.run_id, false);
      } else {
        updated = await rollbackAutonomousRun(activeRun.run_id, targetCommit, "owner_manual");
      }
      setRuns((prev) => prev.map((r) => (r.run_id === updated.run_id ? updated : r)));
      toast.info(
        action === "rollback"
          ? isFa
            ? `شاخه ایزوله به ${targetCommit} بازگردانی شد.`
            : `Rolled back isolated branch to ${targetCommit}.`
          : `Run ${updated.status}`
      );
      void syncActiveRun(updated.run_id, false, selectedCommitSha);
    } catch (err) {
      const msg = err instanceof Error ? err.message : `Failed to execute ${action}.`;
      setErrorMsg(msg);
      toast.error(msg);
    } finally {
      setBusyAction(null);
    }
  };

  const handleGateDecision = async (decision: "approve" | "deny") => {
    if (!activeRun?.pending_approval || busyAction) return;
    setBusyAction(`gate:${decision}`);
    try {
      const updated = await approveAutonomousGate(
        activeRun.run_id,
        activeRun.pending_approval.gate_id,
        decision
      );
      setRuns((prev) => prev.map((r) => (r.run_id === updated.run_id ? updated : r)));
      toast.success(decision === "approve" ? "PolicyGate approved." : "PolicyGate denied.");
      void syncActiveRun(updated.run_id, false, selectedCommitSha);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "PolicyGate action failed.");
    } finally {
      setBusyAction(null);
    }
  };

  const handleSelectCommit = (commit: AutonomousCommitInfo) => {
    setSelectedCommitSha(commit.commit_hash);
    if (activeRun) {
      void syncActiveRun(activeRun.run_id, false, commit.commit_hash);
    }
  };

  // Compute live elapsed & remaining clocks
  const liveTimers = useMemo(() => {
    if (!activeRun) return { elapsed: 0, remaining: 0, pct: 0 };
    if (activeRun.status !== "RUNNING") {
      const total = Math.max(1, activeRun.elapsed_seconds + activeRun.remaining_seconds);
      return {
        elapsed: activeRun.elapsed_seconds,
        remaining: activeRun.remaining_seconds,
        pct: Math.min(100, Math.round((activeRun.elapsed_seconds / total) * 100)),
      };
    }
    const startMs = Date.parse(activeRun.started_at);
    const endMs = Date.parse(activeRun.deadline_at);
    const totalSec = Math.max(1, (endMs - startMs) / 1000);
    const elapsed = Math.max(0, (nowTickMs - startMs) / 1000);
    const remaining = Math.max(0, (endMs - nowTickMs) / 1000);
    return {
      elapsed,
      remaining,
      pct: Math.min(100, Math.round((elapsed / totalSec) * 100)),
    };
  }, [activeRun, nowTickMs]);

  const gpuTemp = activeRun?.gpu.temp_c;
  const gpuPauseLimit = activeRun?.guardrails.gpu_temp_pause_c ?? 82;
  const gpuTempPct = gpuTemp != null ? Math.min(100, Math.round((gpuTemp / gpuPauseLimit) * 100)) : 0;
  const vramUsed = activeRun?.gpu.vram_used_mb;
  const vramTotal = activeRun?.gpu.vram_total_mb;
  const vramPct =
    vramUsed != null && vramTotal && vramTotal > 0
      ? Math.min(100, Math.round((vramUsed / vramTotal) * 100))
      : 0;

  return (
    <div className="flex h-full min-h-0 w-full flex-col overflow-hidden bg-canvas text-foreground">
      {/* ROW 2: Workspace Action Bar (strict 2-row global budget) */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2.5 border-b border-border-subtle bg-surface px-4 py-2.5">
        {/* Sub-view Switcher: Sandbox (Primary) | Overview | Topology */}
        <div className="flex items-center gap-1 rounded-lg border border-border-subtle bg-canvas p-0.5 font-mono text-[11px]">
          <button
            type="button"
            onClick={() => setSubView("sandbox")}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 transition-colors cursor-pointer",
              subView === "sandbox"
                ? "bg-primary/15 text-primary"
                : "text-ink-muted hover:text-foreground"
            )}
          >
            <Terminal className="h-3.5 w-3.5" />
            <span>{isFa ? "سندباکس خودمختار" : "Autonomous Sandbox"}</span>
          </button>
          <button
            type="button"
            onClick={() => setSubView("artifacts")}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 transition-colors cursor-pointer",
              subView === "artifacts"
                ? "bg-primary/15 text-primary"
                : "text-ink-muted hover:text-foreground"
            )}
          >
            <GitCommitHorizontal className="h-3.5 w-3.5" />
            <span>{isFa ? "گزارش‌ها و بنچمارک" : "Reports & E2E"}</span>
          </button>
          {overviewSlot && (
            <button
              type="button"
              onClick={() => setSubView("overview")}
              className={cn(
                "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 transition-colors cursor-pointer",
                subView === "overview"
                  ? "bg-primary/15 text-primary"
                  : "text-ink-muted hover:text-foreground"
              )}
            >
              <Activity className="h-3.5 w-3.5" />
              <span>{isFa ? "نمای کلی" : "Overview"}</span>
            </button>
          )}
          {topologySlot && (
            <button
              type="button"
              onClick={() => setSubView("topology")}
              className={cn(
                "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 transition-colors cursor-pointer",
                subView === "topology"
                  ? "bg-primary/15 text-primary"
                  : "text-ink-muted hover:text-foreground"
              )}
            >
              <Workflow className="h-3.5 w-3.5" />
              <span>{isFa ? "توپولوژی اجرا" : "Topology"}</span>
            </button>
          )}
        </div>

        {/* Inline Mission Launch Bar (visible in Sandbox view) */}
        {subView === "sandbox" && (
          <form
            onSubmit={handleLaunchRun}
            className="flex min-w-0 flex-1 flex-wrap items-center justify-end gap-2"
          >
            <input
              type="text"
              dir="auto"
              value={promptInput}
              onChange={(e) => setPromptInput(e.target.value)}
              placeholder={
                isFa
                  ? "پرامپت مأموریت خودمختار روی شاخه ایزوله (مثلاً: تست‌های گراف را ممیزی و تکمیل کن)..."
                  : "Autonomous mission prompt on isolated branch..."
              }
              className="h-8 min-w-[220px] flex-1 rounded-lg border border-border-subtle bg-canvas px-3 font-sans text-xs text-foreground placeholder:text-ink-muted focus:border-primary/60 focus:outline-none"
            />
            <select
              aria-label="Duration budget"
              value={durationMinutes}
              onChange={(e) => setDurationMinutes(Number(e.target.value))}
              className="h-8 rounded-lg border border-border-subtle bg-canvas px-2 font-mono text-[11px] text-foreground tabular-nums focus:border-primary/60 focus:outline-none"
            >
              {DURATION_OPTIONS.map((m) => (
                <option key={m} value={m}>
                  {m}m
                </option>
              ))}
            </select>
            <select
              aria-label="Max cycles"
              value={maxCycles}
              onChange={(e) => setMaxCycles(Number(e.target.value))}
              className="h-8 rounded-lg border border-border-subtle bg-canvas px-2 font-mono text-[11px] text-foreground tabular-nums focus:border-primary/60 focus:outline-none"
            >
              {[4, 8, 12, 20].map((c) => (
                <option key={c} value={c}>
                  {c} cycles
                </option>
              ))}
            </select>
            <input
              type="text"
              dir="ltr"
              value={branchInput}
              onChange={(e) => setBranchInput(e.target.value)}
              title="Isolated branch name (must start with azark/nightly- or azark/bench-)"
              className="hidden h-8 w-44 rounded-lg border border-border-subtle bg-canvas px-2.5 font-mono text-[11px] text-ink-secondary focus:border-primary/60 focus:text-foreground focus:outline-none xl:block"
            />
            <button
              type="submit"
              disabled={isLaunching || !promptInput.trim()}
              className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-primary px-3.5 font-mono text-[11px] font-semibold text-primary-foreground transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-40 cursor-pointer"
            >
              <Play className="h-3.5 w-3.5 fill-current" />
              <span>{isLaunching ? "..." : isFa ? "شروع مأموریت" : "Launch"}</span>
            </button>
            <button
              type="button"
              onClick={() => {
                void loadRuns();
                if (activeRun) void syncActiveRun(activeRun.run_id, false, selectedCommitSha);
              }}
              aria-label="Refresh autonomous runs"
              className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-border-subtle bg-canvas text-ink-secondary hover:border-primary/40 hover:text-primary cursor-pointer"
            >
              <RefreshCw className="h-3.5 w-3.5" />
            </button>
          </form>
        )}
      </div>

      {/* Real Disk Mission & Benchmark Reports */}
      {subView === "artifacts" && <MissionArtifactsPanel isFa={isFa} />}

      {/* Secondary Consolidated Views */}
      {subView === "overview" && overviewSlot && (
        <div className="min-h-0 flex-1 overflow-y-auto">{overviewSlot}</div>
      )}

      {subView === "topology" && topologySlot && (
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden">{topologySlot}</div>
      )}

      {/* Primary 3-Column AUTONOMOUS_SANDBOX Control Plane */}
      {subView === "sandbox" && (
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
          {errorMsg && (
            <div className="flex shrink-0 items-center justify-between border-b border-accent-danger/30 bg-accent-danger/10 px-4 py-2 font-mono text-xs text-accent-danger">
              <span className="truncate">{errorMsg}</span>
              <button
                type="button"
                onClick={() => setErrorMsg(null)}
                className="ms-3 text-[10px] underline cursor-pointer"
              >
                Dismiss
              </button>
            </div>
          )}

          <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 overflow-y-auto p-4 lg:grid-cols-12 lg:overflow-hidden">
            {/* LEFT COLUMN (3/12): Run Lifecycle, Safety Controls & GPU Thermal Guard */}
            <section className="flex min-h-0 flex-col gap-3 lg:col-span-3 lg:overflow-y-auto">
              {/* Active Run Card */}
              <div className="rounded-xl border border-border-subtle bg-surface p-3.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono text-[10px] uppercase tracking-wider text-ink-muted">
                    {isFa ? "کنترل اجرای زنده" : "Run & Safety Guard"}
                  </span>
                  {activeRun && (
                    <span
                      className={cn(
                        "inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 font-mono text-[10px] font-semibold",
                        getStatusBadgeClasses(activeRun.status)
                      )}
                    >
                      <span className="h-1.5 w-1.5 rounded-full bg-current" />
                      {activeRun.status}
                    </span>
                  )}
                </div>

                {activeRun ? (
                  <>
                    <p dir="auto" className="mt-2.5 line-clamp-2 font-sans text-xs text-foreground">
                      {activeRun.prompt}
                    </p>

                    {/* Countdown & Cycle Progress */}
                    <div className="mt-3 space-y-1.5 rounded-lg border border-border-subtle bg-canvas p-2.5 font-mono text-[11px] tabular-nums">
                      <div className="flex items-center justify-between text-ink-secondary">
                        <span className="inline-flex items-center gap-1">
                          <Clock className="h-3 w-3 text-primary" />
                          {formatDurationClock(liveTimers.elapsed)}
                        </span>
                        <span className="text-ink-muted">
                          -{formatDurationClock(liveTimers.remaining)}
                        </span>
                      </div>
                      <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface-elevated">
                        <div
                          className="h-full rounded-full bg-primary transition-all duration-500"
                          style={{ width: `${liveTimers.pct}%` }}
                        />
                      </div>
                      <div className="flex items-center justify-between pt-0.5 text-[10px] text-ink-muted">
                        <span>
                          Cycle {activeRun.current_cycle}/{activeRun.max_cycles}
                        </span>
                        <span>Rollbacks: {activeRun.rollback_count}</span>
                      </div>
                    </div>

                    {/* Lifecycle Action Buttons */}
                    <div className="mt-3 grid grid-cols-3 gap-1.5 font-mono text-[10px]">
                      {activeRun.status === "RUNNING" ? (
                        <button
                          type="button"
                          disabled={busyAction !== null}
                          onClick={() => void handleControlAction("pause")}
                          className="inline-flex h-8 items-center justify-center gap-1 rounded-lg border border-primary/35 bg-primary/10 text-primary hover:bg-primary/20 disabled:opacity-40 cursor-pointer"
                        >
                          <Pause className="h-3 w-3" />
                          <span>Pause</span>
                        </button>
                      ) : (
                        <button
                          type="button"
                          disabled={
                            busyAction !== null ||
                            ["COMPLETED", "FAILED", "STOPPED"].includes(activeRun.status)
                          }
                          onClick={() => void handleControlAction("resume")}
                          className="inline-flex h-8 items-center justify-center gap-1 rounded-lg border border-primary/35 bg-primary/12 text-primary hover:bg-primary/20 disabled:opacity-40 cursor-pointer"
                        >
                          <Play className="h-3 w-3" />
                          <span>Resume</span>
                        </button>
                      )}

                      <button
                        type="button"
                        disabled={
                          busyAction !== null ||
                          ["COMPLETED", "FAILED", "STOPPED"].includes(activeRun.status)
                        }
                        onClick={() => void handleControlAction("stop")}
                        className="inline-flex h-8 items-center justify-center gap-1 rounded-lg border border-accent-danger/35 bg-accent-danger/12 text-accent-danger hover:bg-accent-danger/20 disabled:opacity-40 cursor-pointer"
                      >
                        <Square className="h-3 w-3" />
                        <span>Stop</span>
                      </button>

                      <button
                        type="button"
                        disabled={busyAction !== null}
                        onClick={() => void handleControlAction("rollback", "base")}
                        className="inline-flex h-8 items-center justify-center gap-1 rounded-lg border border-accent-warning/35 bg-accent-warning/10 text-accent-warning hover:bg-accent-warning/20 disabled:opacity-40 cursor-pointer"
                      >
                        <RotateCcw className="h-3 w-3" />
                        <span>Base</span>
                      </button>
                    </div>
                  </>
                ) : (
                  <p className="mt-3 font-sans text-xs text-ink-muted">
                    {isFa
                      ? "هنوز مأموریت خودمختاری اجرا نشده است. پرامپت و سقف زمان را بالا وارد کن."
                      : "No autonomous runs yet. Enter a mission prompt and duration budget above to start an isolated worktree run."}
                  </p>
                )}
              </div>

              {/* GPU Thermal & VRAM Circuit Breaker Card */}
              <div className="rounded-xl border border-border-subtle bg-surface p-3.5">
                <div className="flex items-center justify-between font-mono text-[10px]">
                  <span className="inline-flex items-center gap-1.5 uppercase tracking-wider text-ink-muted">
                    <Flame className="h-3.5 w-3.5 text-accent-warning" />
                    GPU Thermal Guard
                  </span>
                  <span
                    className={cn(
                      "font-semibold",
                      activeRun?.gpu.thermal_state === "CRITICAL_PAUSE"
                        ? "text-accent-danger"
                        : activeRun?.gpu.thermal_state === "WARM"
                          ? "text-accent-warning"
                          : "text-primary"
                    )}
                  >
                    {activeRun?.gpu.thermal_state ?? "STANDBY"}
                  </span>
                </div>

                <div className="mt-3 space-y-2.5 font-mono text-[11px] tabular-nums">
                  <div>
                    <div className="mb-1 flex justify-between">
                      <span className="text-ink-muted">Temperature</span>
                      <span className="text-foreground">
                        {gpuTemp != null ? `${gpuTemp.toFixed(1)}°C` : "--"} / {gpuPauseLimit}°C
                      </span>
                    </div>
                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface-elevated">
                      <div
                        className={cn(
                          "h-full rounded-full transition-all duration-300",
                          gpuTempPct >= 92
                            ? "bg-accent-danger"
                            : gpuTempPct >= 82
                              ? "bg-accent-warning"
                              : "bg-primary"
                        )}
                        style={{ width: `${gpuTempPct}%` }}
                      />
                    </div>
                  </div>

                  <div>
                    <div className="mb-1 flex justify-between">
                      <span className="inline-flex items-center gap-1 text-ink-muted">
                        <Cpu className="h-3 w-3" /> VRAM
                      </span>
                      <span className="text-foreground">
                        {vramUsed != null && vramTotal
                          ? `${(vramUsed / 1024).toFixed(1)} / ${(vramTotal / 1024).toFixed(1)} GB`
                          : "-- / 4.0 GB"}
                      </span>
                    </div>
                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface-elevated">
                      <div
                        className="h-full rounded-full bg-primary transition-all duration-300"
                        style={{ width: `${vramPct}%` }}
                      />
                    </div>
                  </div>
                </div>
              </div>

              {/* PolicyGate Fail-Closed Guard Card */}
              <div className="rounded-xl border border-border-subtle bg-surface p-3.5">
                <div className="flex items-center justify-between font-mono text-[10px]">
                  <span className="inline-flex items-center gap-1.5 uppercase tracking-wider text-ink-muted">
                    {activeRun?.pending_approval ? (
                      <ShieldAlert className="h-3.5 w-3.5 text-accent-warning" />
                    ) : (
                      <ShieldCheck className="h-3.5 w-3.5 text-primary" />
                    )}
                    PolicyGate
                  </span>
                  <span className="text-primary">FAIL-CLOSED</span>
                </div>

                {activeRun?.pending_approval ? (
                  <div className="mt-2.5 space-y-2 rounded-lg border border-accent-warning/35 bg-accent-warning/10 p-2.5 font-mono text-[10px]">
                    <div className="font-semibold text-accent-warning">
                      {activeRun.pending_approval.action}
                    </div>
                    <div className="truncate text-foreground">
                      {activeRun.pending_approval.command_or_path}
                    </div>
                    <div className="flex gap-1.5 pt-1">
                      <button
                        type="button"
                        disabled={busyAction !== null}
                        onClick={() => void handleGateDecision("approve")}
                        className="inline-flex flex-1 items-center justify-center gap-1 rounded-md bg-primary py-1 font-semibold text-primary-foreground cursor-pointer"
                      >
                        <CheckCircle2 className="h-3 w-3" /> Approve
                      </button>
                      <button
                        type="button"
                        disabled={busyAction !== null}
                        onClick={() => void handleGateDecision("deny")}
                        className="inline-flex flex-1 items-center justify-center gap-1 rounded-md border border-accent-danger/40 bg-accent-danger/15 py-1 text-accent-danger cursor-pointer"
                      >
                        <XCircle className="h-3 w-3" /> Deny
                      </button>
                    </div>
                  </div>
                ) : (
                  <ul className="mt-2.5 space-y-1 font-mono text-[10px] text-ink-muted">
                    <li>• Branch lock: azark/nightly-* · azark/bench-*</li>
                    <li>• Auto-rollback on test failure: ON</li>
                    <li>• Pending checkpoints: 0</li>
                  </ul>
                )}
              </div>

              {/* Recent Runs Switcher */}
              {runs.length > 1 && (
                <div className="rounded-xl border border-border-subtle bg-surface p-3">
                  <div className="mb-2 font-mono text-[10px] uppercase tracking-wider text-ink-muted">
                    Recent Runs ({runs.length})
                  </div>
                  <div className="space-y-1.5">
                    {runs.slice(0, 6).map((r) => (
                      <button
                        key={r.run_id}
                        type="button"
                        onClick={() => setSelectedRunId(r.run_id)}
                        className={cn(
                          "flex w-full items-center justify-between gap-2 rounded-lg border px-2.5 py-1.5 text-start font-mono text-[10px] transition-colors cursor-pointer",
                          r.run_id === activeRun?.run_id
                            ? "border-primary/45 bg-primary/10 text-foreground"
                            : "border-border-subtle bg-canvas text-ink-secondary hover:border-border-strong"
                        )}
                      >
                        <span className="truncate">{r.branch}</span>
                        <span className="shrink-0 text-[9px] text-ink-muted">{r.status}</span>
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </section>

            {/* CENTER COLUMN (5/12): Live Sequenced Cycle Event Spine */}
            <section className="flex min-h-0 flex-col overflow-hidden rounded-xl border border-border-subtle bg-surface lg:col-span-5">
              <div className="flex shrink-0 items-center justify-between border-b border-border-subtle px-4 py-2.5 font-mono text-[11px]">
                <div className="flex items-center gap-2">
                  <Activity
                    className={cn(
                      "h-3.5 w-3.5",
                      activeRun?.status === "RUNNING"
                        ? "text-primary animate-pulse"
                        : "text-ink-muted"
                    )}
                  />
                  <span className="font-semibold text-foreground">
                    {isFa ? "خط زمانی زنده چرخه‌ها" : "Live Cycle Event Spine"}
                  </span>
                </div>
                <span className="text-[10px] text-ink-muted tabular-nums">
                  {events.length} events
                </span>
              </div>

              <div className="min-h-0 flex-1 overflow-y-auto p-3.5">
                {events.length === 0 ? (
                  <div className="flex h-full min-h-[220px] flex-col items-center justify-center gap-2 text-center font-mono text-xs text-ink-muted">
                    <Activity className="h-5 w-5 opacity-40" />
                    <span>
                      {isFa
                        ? "با شروع مأموریت، چرخه‌ها، تست‌ها و رویدادهای حرارتی GPU زنده اینجا ثبت می‌شوند."
                        : "Launch a run to stream sequenced cycle steps, thermal guards, commits, and rollbacks."}
                    </span>
                  </div>
                ) : (
                  <ol dir="ltr" className="space-y-2 font-mono text-[11px]">
                    {[...events].reverse().map((ev) => {
                      const badge = getEventAccent(ev.event_type);
                      return (
                        <li
                          key={`${ev.run_id}-${ev.seq}`}
                          className="rounded-lg border border-border-subtle bg-canvas px-3 py-2"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex items-center gap-2">
                              <span className="text-[10px] text-ink-muted tabular-nums">
                                #{ev.seq}
                              </span>
                              <span
                                className={cn(
                                  "rounded border px-1.5 py-0.5 text-[9px] font-semibold",
                                  badge.colorClass
                                )}
                              >
                                {badge.label}
                              </span>
                            </div>
                            <span className="text-[10px] text-ink-muted tabular-nums">
                              {formatShortTime(ev.ts)}
                            </span>
                          </div>
                          <p className="mt-1.5 break-words text-[11px] leading-relaxed text-foreground">
                            {summarizeEventPayload(ev)}
                          </p>
                        </li>
                      );
                    })}
                  </ol>
                )}
              </div>
            </section>

            {/* RIGHT COLUMN (4/12): Isolated Git Branch Commits & Diff Inspector */}
            <section className="flex min-h-0 flex-col overflow-hidden rounded-xl border border-border-subtle bg-surface lg:col-span-4">
              <div className="flex shrink-0 items-center justify-between border-b border-border-subtle px-4 py-2.5 font-mono text-[11px]">
                <span className="inline-flex items-center gap-1.5 font-semibold text-foreground">
                  <GitBranch className="h-3.5 w-3.5 text-primary" />
                  {isFa ? "شاخه ایزوله و کامیت‌ها" : "Isolated Git & Diff"}
                </span>
                {activeRun && (
                  <span dir="ltr" className="truncate text-[10px] text-ink-muted tabular-nums">
                    {activeRun.base_commit} → {activeRun.head_commit}
                  </span>
                )}
              </div>

              <div className="flex min-h-0 flex-1 flex-col overflow-hidden p-3.5">
                {activeRun && (
                  <div
                    dir="ltr"
                    className="mb-3 rounded-lg border border-border-subtle bg-canvas px-3 py-2 font-mono text-[10px]"
                  >
                    <div className="truncate text-primary">{activeRun.branch}</div>
                    <div className="mt-0.5 truncate text-ink-muted" title={activeRun.worktree_path || ""}>
                      worktree: {activeRun.worktree_path || "isolated"}
                    </div>
                  </div>
                )}

                {/* Commits List */}
                <div className="mb-3 max-h-44 shrink-0 space-y-1.5 overflow-y-auto">
                  {commitsData && commitsData.commits.length > 0 ? (
                    commitsData.commits.map((c) => {
                      const isSel = (selectedCommitSha || commitsData.commits[0]?.commit_hash) === c.commit_hash;
                      return (
                        <div
                          key={c.commit_hash}
                          onClick={() => handleSelectCommit(c)}
                          className={cn(
                            "rounded-lg border p-2 font-mono text-[10px] transition-colors cursor-pointer",
                            isSel
                              ? "border-primary/50 bg-primary/10"
                              : "border-border-subtle bg-canvas hover:border-border-strong"
                          )}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="inline-flex items-center gap-1 font-semibold text-foreground tabular-nums">
                              <GitCommitHorizontal className="h-3 w-3 text-primary" />
                              {c.commit_hash}
                            </span>
                            <div className="flex items-center gap-1.5 tabular-nums">
                              <span className="text-primary">+{c.insertions}</span>
                              <span className="text-accent-danger">-{c.deletions}</span>
                              <button
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  void handleControlAction("rollback", c.commit_hash);
                                }}
                                title={`Rollback branch to ${c.commit_hash}`}
                                className="rounded border border-accent-warning/35 bg-accent-warning/10 px-1.5 py-0.5 text-[9px] text-accent-warning hover:bg-accent-warning/20 cursor-pointer"
                              >
                                Rollback
                              </button>
                            </div>
                          </div>
                          <div className="mt-1 truncate text-ink-secondary">{c.message}</div>
                        </div>
                      );
                    })
                  ) : (
                    <div className="rounded-lg border border-dashed border-border-subtle p-3 text-center font-mono text-[10px] text-ink-muted">
                      {isFa
                        ? "هنوز کامیتی روی این شاخه ایزوله ثبت نشده است."
                        : "No commits recorded on isolated branch yet."}
                    </div>
                  )}
                </div>

                {/* Live Patch / Diff Preview */}
                <div className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-lg border border-border-subtle bg-canvas">
                  <div className="shrink-0 border-b border-border-subtle px-3 py-1.5 font-mono text-[10px] text-ink-muted">
                    Patch Preview {selectedCommitSha ? `(${selectedCommitSha})` : ""}
                  </div>
                  <pre
                    dir="ltr"
                    className="min-h-0 flex-1 overflow-auto p-3 font-mono text-[10.5px] leading-5 text-ink-secondary"
                  >
                    {commitsData?.diff
                      ? commitsData.diff.split("\n").map((line, idx) => (
                          <div
                            key={idx}
                            className={cn(
                              line.startsWith("+") && !line.startsWith("+++")
                                ? "text-primary"
                                : line.startsWith("-") && !line.startsWith("---")
                                  ? "text-accent-danger"
                                  : line.startsWith("@@")
                                    ? "text-primary"
                                    : "text-ink-secondary"
                            )}
                          >
                            {line}
                          </div>
                        ))
                      : "Select a commit or wait for a verified cycle commit to inspect the diff."}
                  </pre>
                </div>
              </div>
            </section>
          </div>
        </div>
      )}
    </div>
  );
}
