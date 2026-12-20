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
import { ExpandableTable } from "@/components/expandable-table";
import type { ExpandableColumn } from "@/components/expandable-table";
import { HoldToConfirm } from "@/components/hold-to-confirm";
import { ProcessTimeline } from "@/components/process-timeline";
import type { ProcessTimelineStage, ProcessTimelineStatus } from "@/components/process-timeline";
import { SplitButton } from "@/components/split-button";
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
  const detail = p.detail ?? p.message ?? p.reason;
  return typeof detail === "string" && detail.trim()
    ? detail
    : ev.event_type.replace(/^sandbox\./, "").replace(/[._]/g, " ");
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
  const [diffCommitSha, setDiffCommitSha] = useState<string | null>(null);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [nowTickMs, setNowTickMs] = useState<number>(() => Date.now());

  const lastSeqRef = useRef<number>(0);
  const launchFormRef = useRef<HTMLFormElement>(null);

  const activeRun = useMemo(
    () => runs.find((r) => r.run_id === selectedRunId) ?? runs[0] ?? null,
    [runs, selectedRunId]
  );
  const activeRunStatus = activeRun?.status;
  const isTerminalRun = Boolean(
    activeRun && ["COMPLETED", "FAILED", "STOPPED"].includes(activeRun.status)
  );
  const processStages = useMemo<ProcessTimelineStage[]>(() => {
    const orderedEvents = [...events].sort((a, b) => a.seq - b.seq);
    const statusLabels: Record<ProcessTimelineStatus, { en: string; fa: string }> = {
      complete: { en: "Completed", fa: "تکمیل‌شده" },
      active: { en: "In progress", fa: "در حال اجرا" },
      pending: { en: "Paused or queued", fa: "مکث یا در صف" },
      failed: { en: "Failed", fa: "ناموفق" },
      event: { en: "Recorded event", fa: "رویداد ثبت‌شده" },
    };
    return orderedEvents.map((event, index) => {
      const payload = event.payload ?? {};
      const rawLabel = typeof payload.stage === "string" ? payload.stage : "";
      let status: ProcessTimelineStatus = "complete";
      if (index === orderedEvents.length - 1) {
        if (activeRunStatus === "FAILED") status = "failed";
        else if (activeRunStatus === "RUNNING") status = "active";
        else if (activeRunStatus && ["QUEUED", "PAUSED_OWNER", "PAUSED_THERMAL", "PAUSED_POLICY"].includes(activeRunStatus)) {
          status = "pending";
        } else if (activeRunStatus !== "COMPLETED") status = "event";
      }
      return {
        id: `${event.run_id}-${event.seq}`,
        label: rawLabel || event.event_type.replace(/^sandbox\./, "").replace(/[._]/g, " "),
        status,
        statusLabel: isFa ? statusLabels[status].fa : statusLabels[status].en,
        description: summarizeEventPayload(event),
        timestamp: formatShortTime(event.ts),
      };
    });
  }, [activeRunStatus, events, isFa]);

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
        setDiffCommitSha(commitSha ?? null);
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
        setDiffCommitSha(null);
      }, 0);
      return () => clearTimeout(t);
    }
    lastSeqRef.current = 0;
    const t = setTimeout(() => {
      setSelectedCommitSha(null);
      setDiffCommitSha(null);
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
    setDiffCommitSha(null);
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
  const commitColumns: ExpandableColumn<AutonomousCommitInfo>[] = [
    {
      key: "commit_hash",
      header: isFa ? "تعهد" : "Commit",
      render: (commit) => (
        <span className="font-mono text-[10px]">{commit.commit_hash.slice(0, 8)}</span>
      ),
      width: "7rem",
    },
    {
      key: "message",
      header: isFa ? "پیام" : "Message",
      render: (commit) => <span className="text-xs">{commit.message}</span>,
    },
    {
      key: "changes",
      header: isFa ? "تغییرات" : "Changes",
      render: (commit) => (
        <span className="font-mono text-[10px]">
          <span className="text-primary">+{commit.insertions}</span>
          <span aria-hidden="true"> / </span>
          <span className="text-accent-danger">-{commit.deletions}</span>
        </span>
      ),
      width: "6rem",
      narrowHide: true,
    },
  ];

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
            ref={launchFormRef}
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
            <SplitButton
              label={isLaunching ? (isFa ? "در حال شروع…" : "Launching…") : isFa ? "شروع مأموریت" : "Launch"}
              icon={<Play className="h-3.5 w-3.5 fill-current" />}
              onPrimary={() => launchFormRef.current?.requestSubmit()}
              primaryDisabled={isLaunching || !promptInput.trim()}
              items={[
                {
                  id: "refresh",
                  label: isFa ? "بازخوانی اجراها" : "Refresh runs",
                  icon: <RefreshCw className="h-3.5 w-3.5" />,
                },
              ]}
              onSelect={() => {
                void loadRuns();
                if (activeRun) void syncActiveRun(activeRun.run_id, false, selectedCommitSha);
              }}
              menuLabel={isFa ? "اقدامات بیشتر" : "More actions"}
              groupLabel={isFa ? "کنترل‌های مأموریت" : "Mission controls"}
              size="md"
            />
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
                    <div className="mt-3 flex flex-col gap-2">
                      <SplitButton
                        label={activeRun.status === "RUNNING" ? (isFa ? "مکث" : "Pause") : (isFa ? "ادامه" : "Resume")}
                        icon={activeRun.status === "RUNNING" ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
                        onPrimary={() => void handleControlAction(activeRun.status === "RUNNING" ? "pause" : "resume")}
                        primaryDisabled={isTerminalRun}
                        disabled={busyAction !== null}
                        items={[
                          {
                            id: "refresh",
                            label: isFa ? "بازخوانی رویدادها" : "Refresh run events",
                            icon: <RefreshCw className="h-3.5 w-3.5" />,
                          },
                        ]}
                        onSelect={() => void syncActiveRun(activeRun.run_id, false, selectedCommitSha)}
                        menuLabel={isFa ? "اقدامات اجرا" : "Run actions"}
                        groupLabel={isFa ? "کنترل اجرا" : "Run control"}
                        variant="secondary"
                      />
                      <HoldToConfirm
                        label={isFa ? "توقف اجرا" : "Stop run"}
                        holdingLabel={isFa ? "برای توقف نگه دارید" : "Keep holding to stop"}
                        doneLabel={isFa ? "اجرا متوقف شد" : "Run stopped"}
                        icon={<Square className="h-3.5 w-3.5" />}
                        tone="danger"
                        duration={1200}
                        resetAfter={1200}
                        disabled={busyAction !== null || isTerminalRun}
                        onConfirm={() => void handleControlAction("stop")}
                        className="w-full"
                      />
                      <HoldToConfirm
                        label={isFa ? "بازگشت به پایه" : "Rollback to base"}
                        holdingLabel={isFa ? "برای بازگشت نگه دارید" : "Keep holding to roll back"}
                        doneLabel={isFa ? "بازگشت انجام شد" : "Rollback complete"}
                        icon={<RotateCcw className="h-3.5 w-3.5" />}
                        tone="danger"
                        duration={1200}
                        resetAfter={1200}
                        disabled={busyAction !== null}
                        onConfirm={() => void handleControlAction("rollback", "base")}
                        className="w-full"
                      />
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
                    <div className="flex flex-col gap-2 pt-1">
                      <HoldToConfirm
                        label={isFa ? "تأیید PolicyGate" : "Approve PolicyGate"}
                        holdingLabel={isFa ? "برای تأیید نگه دارید" : "Keep holding to approve"}
                        doneLabel={isFa ? "PolicyGate تأیید شد" : "PolicyGate approved"}
                        icon={<CheckCircle2 className="h-3.5 w-3.5" />}
                        tone="accent"
                        duration={1200}
                        resetAfter={1200}
                        disabled={busyAction !== null}
                        onConfirm={() => void handleGateDecision("approve")}
                        className="w-full"
                      />
                      <HoldToConfirm
                        label={isFa ? "رد PolicyGate" : "Deny PolicyGate"}
                        holdingLabel={isFa ? "برای رد نگه دارید" : "Keep holding to deny"}
                        doneLabel={isFa ? "PolicyGate رد شد" : "PolicyGate denied"}
                        icon={<XCircle className="h-3.5 w-3.5" />}
                        tone="danger"
                        duration={1200}
                        resetAfter={1200}
                        disabled={busyAction !== null}
                        onConfirm={() => void handleGateDecision("deny")}
                        className="w-full"
                      />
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
            <section className="flex min-h-0 flex-col overflow-hidden rounded-xl border border-border-subtle bg-surface lg:col-span-6">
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
                    {isFa ? "خط زمانی اجرای مأموریت" : "Mission Execution Timeline"}
                  </span>
                </div>
                <span className="text-[10px] text-ink-muted tabular-nums">
                  {events.length} events
                </span>
              </div>

              <div className="min-h-0 flex-1 overflow-y-auto p-3.5">
                <ProcessTimeline
                  stages={processStages}
                  ariaLabel={isFa ? "خط زمانی رویدادهای اجرای مأموریت" : "Mission run event timeline"}
                  emptyMessage={
                    <span className="inline-flex max-w-lg flex-col items-center gap-2 text-center">
                      <Activity className="h-5 w-5 opacity-40" aria-hidden="true" />
                      {isFa
                        ? "پس از شروع مأموریت، رویدادهای واقعی اجرا در اینجا نمایش داده می‌شوند."
                        : "Real run events appear here after a mission starts."}
                    </span>
                  }
                />
              </div>
            </section>

            {/* RIGHT COLUMN (3/12): Isolated Git Branch Commits & Diff Inspector */}
            <section className="flex min-h-0 flex-col overflow-hidden rounded-xl border border-border-subtle bg-surface lg:col-span-3">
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

                <div className="min-h-0 flex-1 overflow-y-auto">
                  {commitsData && commitsData.commits.length > 0 ? (
                    <ExpandableTable
                      data={commitsData.commits}
                      columns={commitColumns}
                      getRowId={(commit) => commit.commit_hash}
                      caption={isFa ? "تعهدهای شاخه ایزوله، جزئیات با بازکردن هر ردیف" : "Isolated branch commits; expand for details"}
                      rowLabel={(commit) => isFa ? `تغییر جزئیات تعهد ${commit.commit_hash}` : `Toggle commit ${commit.commit_hash} details`}
                      renderDetail={(commit) => {
                        const diffLoaded = diffCommitSha === commit.commit_hash;
                        const currentDiff = diffLoaded ? commitsData.diff : null;
                        return (
                          <div className="space-y-3">
                            <dl className="grid gap-3 sm:grid-cols-2">
                              <div>
                                <dt className="text-[10px] font-semibold uppercase tracking-wide text-ink-muted">
                                  {isFa ? "نویسنده و زمان" : "Author date"}
                                </dt>
                                <dd className="mt-1 break-words text-xs text-ink-secondary">{commit.author_date}</dd>
                              </div>
                              <div>
                                <dt className="text-[10px] font-semibold uppercase tracking-wide text-ink-muted">
                                  {isFa ? "فایل‌های تغییرکرده" : "Files changed"}
                                </dt>
                                <dd className="mt-1 font-mono text-xs text-ink-secondary">{commit.files_changed}</dd>
                              </div>
                            </dl>
                            <div className="flex flex-wrap items-center gap-2">
                              <button
                                type="button"
                                onClick={() => handleSelectCommit(commit)}
                                className="inline-flex min-h-9 items-center gap-2 rounded-lg border border-border-strong bg-surface px-3 text-xs font-medium text-ink-primary hover:bg-surface-elevated focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                              >
                                <GitCommitHorizontal className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                                {isFa ? "بارگذاری تفاوت" : "Load diff"}
                              </button>
                              <HoldToConfirm
                                label={isFa ? "بازگشت به این تعهد" : "Rollback to this commit"}
                                holdingLabel={isFa ? "برای بازگشت نگه دارید" : "Keep holding to roll back"}
                                doneLabel={isFa ? "بازگشت انجام شد" : "Rollback complete"}
                                icon={<RotateCcw className="h-3.5 w-3.5" />}
                                tone="danger"
                                duration={1200}
                                resetAfter={1200}
                                disabled={busyAction !== null}
                                onConfirm={() => void handleControlAction("rollback", commit.commit_hash)}
                              />
                            </div>
                            {diffLoaded ? (
                              <pre dir="ltr" className="max-h-80 overflow-auto rounded-lg border border-border-subtle bg-canvas p-3 font-mono text-[10px] leading-5 text-ink-secondary">
                                {currentDiff
                                  ? currentDiff.split("\n").map((line, index) => (
                                      <span
                                        key={index}
                                        className={cn(
                                          "block min-w-max",
                                          line.startsWith("+") && !line.startsWith("+++")
                                            ? "text-primary"
                                            : line.startsWith("-") && !line.startsWith("---")
                                              ? "text-accent-danger"
                                              : line.startsWith("@@")
                                                ? "text-primary"
                                                : "text-ink-secondary"
                                        )}
                                      >
                                        {line || " "}
                                      </span>
                                    ))
                                  : isFa ? "تفاوتی برگردانده نشد." : "No diff was returned."}
                              </pre>
                            ) : (
                              <p className="text-xs text-ink-muted">
                                {isFa ? "برای مشاهده تفاوت، آن را بارگذاری کنید." : "Load the diff to inspect this commit."}
                              </p>
                            )}
                          </div>
                        );
                      }}
                      single
                    />
                  ) : (
                    <div className="rounded-lg border border-dashed border-border-subtle p-3 text-center font-mono text-[10px] text-ink-muted">
                      {isFa
                        ? "هنوز کامیتی روی این شاخه ایزوله ثبت نشده است."
                        : "No commits recorded on isolated branch yet."}
                    </div>
                  )}
                </div>
              </div>
            </section>
          </div>
        </div>
      )}
    </div>
  );
}
