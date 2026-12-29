"use client";

import { toast } from "sonner";
import dynamic from "next/dynamic";
import React, { useState, useEffect, useCallback, useMemo, useRef, memo } from "react";
import {
  Activity,
  AlertTriangle,
  ArrowUpRight,
  Bot,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Cpu,
  Database,
  GitBranch,
  Layers,
  Lock,
  Radio,
  RefreshCw,
  RotateCcw,
  Send,
  ShieldCheck,
  Sparkles,
  Square,
  Terminal,
  Wrench,
} from "lucide-react";
import {
  fetchOverviewTelemetry,
  getLastOverviewSnapshot,
  subscribeOverviewSnapshot,
} from "@/services/overviewApi";
import { useAutoAnimate } from "@formkit/auto-animate/react";
import { MetricFlowNumber } from "@/components/ui/motion-primitives";
import { OverviewTelemetryResponse } from "@/types/overview";
import { NetworkAuditEvent, NetworkProfileType } from "@/types/security";
import { useAzarkStreamControl, useAzarkTelemetry } from "@/context/AzarkStreamContext";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { translateGatewayError, translateUiMessage } from "@/lib/ui/localeDictionary";
import { ActionButton, InlineAlert, StatusBadge, SurfaceCard } from "@/components/ui/primitives";
import FrontendRedesignStudio from "@/components/redesign/FrontendRedesignStudio";
import { DataStateBadge } from "@/components/ui/DataStateBadge";
import {
  cancelOperatorTask,
  fetchOperatorTasks,
  retryOperatorTask,
  submitOperatorTask,
  type OperatorTaskRecord,
} from "@/services/operatorApi";
import { cn } from "@/lib/ui/cn";

const TaskGraphConsole = dynamic(() => import("@/components/dag/TaskGraphConsole"), {
  loading: () => (
    <div className="flex h-full items-center justify-center font-mono text-[10px] text-ink-muted">
      Loading task graph...
    </div>
  ),
});

type NavTab =
  | "OVERVIEW"
  | "CHAT"
  | "SHELL"
  | "DAG"
  | "GRAPH"
  | "MODELS"
  | "ATLAS"
  | "MEMORY"
  | "SECURITY";

interface OverviewDashboardProps {
  onNavigateTab?: (tab: NavTab) => void;
  pendingApprovalCount?: number;
  onOpenApprovalRequest?: (requestId?: string) => void;
}

type MissionFilter = "all" | "active" | "completed" | "failed";
type MissionView = "board" | "graph";
type InventoryTab = "agents" | "skills" | "audit" | "tools" | "adapters";
type ExpandedMap = Record<string, boolean>;

const TEHRAN_TIME_FMT = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Tehran",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

function formatTehranTime(rawTs?: string | null): string {
  if (!rawTs) return "--:--:--";
  const parsed = new Date(rawTs);
  if (Number.isNaN(parsed.getTime())) {
    return rawTs.includes("T") ? rawTs.split("T")[1].slice(0, 8) : rawTs;
  }
  return TEHRAN_TIME_FMT.format(parsed);
}

function readAuditField(ev: NetworkAuditEvent, keys: string[], fallback = "--"): string {
  const rec = ev as unknown as Record<string, unknown>;
  for (const key of keys) {
    const val = rec[key];
    if (typeof val === "string" && val.trim().length > 0) return val;
  }
  return fallback;
}

const MetricRing = memo(function MetricRing({
  label,
  value,
  strokeColor = "var(--accent-primary)",
}: {
  label: string;
  value?: number;
  strokeColor?: string;
}) {
  const percentage =
    typeof value === "number" && Number.isFinite(value)
      ? Math.max(0, Math.min(value, 100))
      : null;

  return (
    <div className="flex min-w-0 flex-col items-center gap-1">
      <svg
        viewBox="0 0 48 48"
        role="img"
        aria-label={`${label}: ${percentage === null ? "unavailable" : `${percentage}%`}`}
        className="h-12 w-12"
      >
        <circle cx="24" cy="24" r="19" fill="none" stroke="var(--border-subtle)" strokeWidth="2.4" />
        {percentage !== null && (
          <circle
            cx="24"
            cy="24"
            r="19"
            fill="none"
            stroke={strokeColor}
            strokeDasharray={`${percentage} 100`}
            pathLength="100"
            strokeWidth="2.4"
            strokeLinecap="round"
            transform="rotate(-90 24 24)"
          />
        )}
        <text
          x="24"
          y="26.5"
          textAnchor="middle"
          className="fill-ink-primary font-mono text-[9.5px] font-semibold tabular-nums"
        >
          {percentage === null ? "--" : `${Math.round(percentage)}%`}
        </text>
      </svg>
      <span className="font-mono text-[9px] uppercase tracking-wider text-ink-muted">{label}</span>
    </div>
  );
});

// Safety hold-to-abort button inspired by Dodaios HoldToAbortButton (prevents accidental mission termination)
const HoldToAbortButton = memo(function HoldToAbortButton({
  disabled,
  label,
  isFa,
  onConfirm,
}: {
  disabled?: boolean;
  label: string;
  isFa: boolean;
  onConfirm: () => void;
}) {
  const [holding, setHolding] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const clearHold = useCallback(() => {
    setHolding(false);
    if (timerRef.current) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const startHold = useCallback(() => {
    if (disabled) return;
    setHolding(true);
    timerRef.current = setTimeout(() => {
      setHolding(false);
      timerRef.current = null;
      onConfirm();
    }, 750);
  }, [disabled, onConfirm]);

  useEffect(() => clearHold, [clearHold]);

  return (
    <button
      type="button"
      disabled={disabled}
      onPointerDown={startHold}
      onPointerUp={clearHold}
      onPointerLeave={clearHold}
      onPointerCancel={clearHold}
      onBlur={clearHold}
      onKeyDown={(e) => {
        if ((e.key === "Enter" || e.key === " ") && !e.repeat) {
          e.preventDefault();
          startHold();
        }
      }}
      onKeyUp={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          clearHold();
        }
      }}
      aria-label={isFa ? `${label} (برای توقف، ۰٫۸ ثانیه نگه دارید)` : `${label} (hold pointer, Space, or Enter for 0.8s)`}
      title={isFa ? "برای توقف مأموریت در حال اجرا، ۰٫۸ ثانیه نگه دارید." : "Hold 0.8s (pointer, Space, or Enter) to abort running mission"}
      className={cn(
        "relative inline-flex h-7 items-center gap-1.5 overflow-hidden rounded border px-2.5 font-mono text-[10px] uppercase tracking-wider transition-colors cursor-pointer select-none",
        disabled
          ? "border-border-subtle bg-surface-subtle text-ink-muted cursor-not-allowed"
          : "border-rose-accent/50 bg-rose-accent/10 text-rose-accent hover:bg-rose-accent/20"
      )}
    >
      <span
        className={cn(
          "pointer-events-none absolute inset-0 origin-left bg-rose-accent/35 transition-transform ease-linear rtl:origin-right",
          holding ? "scale-x-100 duration-750" : "scale-x-0 duration-100"
        )}
      />
      <Square className="relative h-2.5 w-2.5 fill-current" />
      <span className="relative">{holding ? (isFa ? "در حال توقف..." : "Aborting...") : label}</span>
    </button>
  );
});

const ACTIVE_STATES = new Set([
  "RECEIVED",
  "OBSERVING",
  "UNDERSTANDING",
  "DIAGNOSING",
  "PAUSED_FOR_APPROVAL",
  "VERIFYING",
]);

function localizeOverviewValue(value: string, isFa: boolean): string {
  return translateUiMessage(value, isFa ? "fa" : "en");
}

export default function OverviewDashboard({
  onNavigateTab,
  pendingApprovalCount,
  onOpenApprovalRequest,
}: OverviewDashboardProps) {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";
  const localize = (value: string) => localizeOverviewValue(value, isFa);
  const { status: streamStatus, subscribe } = useAzarkStreamControl();
  const { latest: liveTelemetry } = useAzarkTelemetry();
  const isLiveStream = streamStatus === "CONNECTED";
  const [missionListRef] = useAutoAnimate<HTMLDivElement>({ duration: 180 });

  const initialCache = getLastOverviewSnapshot();
  const [data, setData] = useState<OverviewTelemetryResponse | null>(() => initialCache?.data ?? null);
  const [missions, setMissions] = useState<OperatorTaskRecord[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(() => !initialCache);
  const [isRefreshing, setIsRefreshing] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [lastSyncedAt, setLastSyncedAt] = useState<string | null>(() =>
    initialCache ? new Date(initialCache.lastSyncedAt).toISOString() : null
  );

  // Command-first mission dispatch state
  const [missionInput, setMissionInput] = useState<string>("");
  const [submittingMission, setSubmittingMission] = useState<boolean>(false);
  const [missionNotice, setMissionNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);

  const [missionFilter, setMissionFilter] = useState<MissionFilter>("all");
  const [missionView, setMissionView] = useState<MissionView>("board");
  const [focusedTaskId, setFocusedTaskId] = useState<string | null>(null);
  const [inventoryTab, setInventoryTab] = useState<InventoryTab>("agents");
  const [expandedMissions, setExpandedMissions] = useState<ExpandedMap>({});
  const [busyTaskId, setBusyTaskId] = useState<string | null>(null);

  const loadSnapshot = useCallback(async (force = false) => {
    if (force) setIsRefreshing(true);
    try {
      const [snapshot, recentTasks] = await Promise.all([
        fetchOverviewTelemetry({ force }),
        fetchOperatorTasks(20, 0).catch(() => [] as OperatorTaskRecord[]),
      ]);
      setData(snapshot);
      if (recentTasks.length > 0) {
        setMissions(recentTasks);
      }
      setLastSyncedAt(new Date().toISOString());
      setError(null);
    } catch (err: unknown) {
      setError(
        translateGatewayError(
          err instanceof Error ? err.message : "Failed to load system telemetry",
          isFa ? "fa" : "en"
        )
      );
    } finally {
      setIsLoading(false);
      setIsRefreshing(false);
    }
  }, [isFa]);

  // Sync automatically whenever App Shell or another consumer refreshes the shared overview cache
  useEffect(() => {
    return subscribeOverviewSnapshot((envelope) => {
      setData(envelope.data);
      setLastSyncedAt(new Date(envelope.lastSyncedAt).toISOString());
      setIsLoading(false);
    });
  }, []);

  useEffect(() => {
    const initTimer = setTimeout(() => {
      void loadSnapshot(isLiveStream);
    }, 0);
    const interval = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      void loadSnapshot(false);
    }, isLiveStream ? 30000 : 8000);
    return () => {
      clearTimeout(initTimer);
      clearInterval(interval);
    };
  }, [loadSnapshot, isLiveStream]);

  // Real-time stream bridge for Mission state changes and Sentinel events
  useEffect(() => {
    return subscribe("*", (evt) => {
      if (evt.eventType === "operator.task.state_changed" && evt.payload) {
        const incoming = evt.payload as unknown as OperatorTaskRecord;
        if (incoming.task_id) {
          setMissions((prev) => {
            const idx = prev.findIndex((t) => t.task_id === incoming.task_id);
            if (idx === -1) return [incoming, ...prev].slice(0, 25);
            const copy = [...prev];
            copy[idx] = { ...copy[idx], ...incoming };
            return copy;
          });
          setLastSyncedAt(new Date().toISOString());
        }
      } else if (evt.eventType === "security.sentinel.audit_event" && evt.payload) {
        const newEvent = evt.payload as unknown as NetworkAuditEvent;
        if (!newEvent.event_id) return;
        setData((prev) => {
          if (!prev) return prev;
          const currentEvents = Array.isArray(prev.security?.recent_events)
            ? prev.security.recent_events
            : [];
          if (currentEvents.some((e) => e.event_id === newEvent.event_id)) return prev;
          const updatedEvents = [newEvent, ...currentEvents].slice(0, 10);
          return {
            ...prev,
            security: {
              ...prev.security,
              recent_events_count: updatedEvents.length,
              recent_events: updatedEvents,
            },
          };
        });
      } else if (evt.eventType === "security.sentinel.override_updated" && evt.payload) {
        setData((prev) => {
          if (!prev) return prev;
          const override = (evt.payload.owner_override as NetworkProfileType | null | undefined) ?? null;
          const defProf =
            typeof evt.payload.current_default_profile === "string"
              ? (evt.payload.current_default_profile as NetworkProfileType)
              : prev.security?.default_profile || "open_bridge";
          return {
            ...prev,
            security: {
              ...prev.security,
              default_profile: defProf,
              owner_override: override,
              effective_profile: override || defProf,
            },
          };
        });
      }
    });
  }, [subscribe]);

  const handleSubmitMission = useCallback(
    async (promptText?: string) => {
      const instruction = (promptText ?? missionInput).trim();
      if (!instruction || submittingMission) return;
      setSubmittingMission(true);
      setMissionNotice(null);
      try {
        const res = await submitOperatorTask(instruction, "mission-control-session", true);
        if (res?.task?.task_id) {
          setMissions((prev) => {
            const filtered = prev.filter((t) => t.task_id !== res.task.task_id);
            return [res.task, ...filtered].slice(0, 25);
          });
          setExpandedMissions((prev) => ({ ...prev, [res.task.task_id]: true }));
        }
        if (!promptText) setMissionInput("");
        setMissionNotice({
          tone: "success",
          text: isFa
            ? `مأموریت ${res?.task?.task_id ?? ""} با موفقیت ثبت و اجرا شد.`
            : `Mission ${res?.task?.task_id ?? ""} dispatched (${res?.task?.state ?? "ACCEPTED"}).`,
        });
        void loadSnapshot();
      } catch (err: unknown) {
        setMissionNotice({
          tone: "error",
          text: translateGatewayError(
            err instanceof Error ? err.message : "Failed to dispatch mission.",
            isFa ? "fa" : "en"
          ),
        });
      } finally {
        setSubmittingMission(false);
      }
    },
    [missionInput, submittingMission, isFa, loadSnapshot]
  );

  const handleCancelTask = useCallback(
    async (taskId: string) => {
      setBusyTaskId(taskId);
      setMissionNotice(null);
      try {
        await cancelOperatorTask(taskId, "Aborted via Mission Control hold-to-abort");
        toast.info(isFa ? "مأموریت با موفقیت متوقف شد." : "Mission aborted.");
        await loadSnapshot();
      } catch (err: unknown) {
        const msg = translateGatewayError(
          err instanceof Error ? err.message : "Failed to abort mission",
          isFa ? "fa" : "en"
        );
        toast.error(msg);
        setMissionNotice({ tone: "error", text: msg });
      } finally {
        setBusyTaskId(null);
      }
    },
    [isFa, loadSnapshot]
  );

  const handleRetryTask = useCallback(
    async (taskId: string) => {
      setBusyTaskId(taskId);
      setMissionNotice(null);
      try {
        const res = await retryOperatorTask(taskId);
        if (res?.task?.task_id) {
          setExpandedMissions((prev) => ({ ...prev, [res.task.task_id]: true }));
        }
        toast.success(isFa ? "اجرای مجدد مأموریت ثبت شد." : "Mission retry queued.");
        await loadSnapshot();
      } catch (err: unknown) {
        const msg = translateGatewayError(
          err instanceof Error ? err.message : "Failed to retry mission",
          isFa ? "fa" : "en"
        );
        toast.error(msg);
        setMissionNotice({ tone: "error", text: msg });
      } finally {
        setBusyTaskId(null);
      }
    },
    [isFa, loadSnapshot]
  );

  const formatUptime = (seconds?: number) => {
    if (typeof seconds !== "number" || !Number.isFinite(seconds)) return "--";
    const hrs = Math.floor(seconds / 3600);
    const mins = Math.floor((seconds % 3600) / 60);
    return `${hrs}h ${mins}m`;
  };

  const hw = data?.hardware;
  const sec = data?.security;
  const core = data?.ai_core;
  const approvals = data?.approvals;
  const agents = Array.isArray(data?.agents) ? data.agents : [];
  const skills = Array.isArray(data?.skills?.items) ? data.skills.items : [];
  const tools = Array.isArray(data?.tools) ? data.tools : [];
  const adapters = Array.isArray(data?.adapters) ? data.adapters : [];
  const recentAuditEvents = Array.isArray(sec?.recent_events) ? sec.recent_events : [];
  const pendingApprovalList = Array.isArray(approvals?.requests) ? approvals.requests : [];
  const recentTaskErrors = Array.isArray(data?.tasks?.recent_errors) ? data.tasks.recent_errors : [];
  const airllmQueue = core?.queue;
  const atlas = data?.atlas;

  const filteredMissions = useMemo(() => {
    if (missionFilter === "active") {
      return missions.filter((m) => ACTIVE_STATES.has(m.state));
    }
    if (missionFilter === "completed") {
      return missions.filter((m) => m.state === "COMPLETED");
    }
    if (missionFilter === "failed") {
      return missions.filter((m) => m.state === "FAILED" || m.state === "CANCELLED" || m.state === "INTERRUPTED");
    }
    return missions;
  }, [missions, missionFilter]);

  const activeMissionCount = useMemo(
    () => missions.filter((m) => ACTIVE_STATES.has(m.state)).length,
    [missions]
  );

  if (isLoading && !data) {
    return (
      <div
        role="status"
        aria-live="polite"
        className="mx-auto max-w-[1600px] space-y-5 p-4 pt-5 sm:p-6"
      >
        <div className="h-20 animate-pulse rounded-xl border border-border-subtle bg-surface" />
        <div className="h-16 animate-pulse rounded-xl border border-border-subtle bg-surface" />
        <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4">
          {[1, 2, 3, 4].map((k) => (
            <div key={k} className="h-36 animate-pulse rounded-xl border border-border-subtle bg-surface" />
          ))}
        </div>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          <div className="h-72 animate-pulse rounded-xl border border-border-subtle bg-surface lg:col-span-7" />
          <div className="h-72 animate-pulse rounded-xl border border-border-subtle bg-surface lg:col-span-5" />
        </div>
      </div>
    );
  }

  const quickProbes = [
    {
      label: isFa ? "فهرست ریشه پروژه" : "Inspect Workspace Root",
      prompt: "List all files and directories in the AZARK workspace root.",
    },
    {
      label: isFa ? "وضعیت Git" : "Check Git Status",
      prompt: "Inspect current git branch and working tree status.",
    },
    {
      label: isFa ? "گزارش سلامت هسته" : "Runtime Health Check",
      prompt: "Summarize current AZARK runtime readiness, active tools, and repository status.",
    },
  ];

  return (
    <div className="mx-auto max-w-[1600px] space-y-5 p-4 pt-5 font-sans text-ink-primary sm:p-6">
      {/* Top Mission Control Header — zero clipping, crisp sans/mono hierarchy */}
      <header className="flex flex-col gap-3 rounded-xl border border-border-subtle bg-surface px-4 py-3 @2xl/workspace:flex-row @2xl/workspace:items-center @2xl/workspace:justify-between">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2 font-mono text-[10px] uppercase tracking-widest text-primary/80">
            <Radio className="h-3 w-3" />
            <span>{isFa ? "آذارک OS // کنترل مأموریت" : "AZARK OS // MISSION CONTROL"}</span>
            <span className="text-ink-muted">·</span>
            <span
              dir="ltr"
              className="text-ink-muted tabular-nums"
              title={isFa ? "زمان همگام‌سازی کارخواه در برابر زمان ثبت پشتیبان" : "Client sync time vs backend snapshot timestamp"}
            >
              {lastSyncedAt ? `${isFa ? "همگام‌سازی" : "SYNC"} ${formatTehranTime(lastSyncedAt)}` : (isFa ? "در حال همگام‌سازی" : "SYNCING")}
              {data?.timestamp ? ` · ${isFa ? "ثبت" : "SNAP"} ${formatTehranTime(data.timestamp)}` : ""}
            </span>
          </div>
          <h1 className="mt-1 font-sans text-lg font-semibold tracking-tight text-ink-primary sm:text-xl">
            {isFa ? "کنترل مأموریت و پایش زنده آذارک" : "Unified Intelligence Mission Control"}
          </h1>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <DataStateBadge state={data?.data_states?.overall} labelPrefix={isFa ? "داده" : "DATA"} locale={locale} />
          <StatusBadge tone={isLiveStream ? "emerald" : "amber"}>
            <span className={cn("h-1.5 w-1.5 rounded-full", isLiveStream ? "bg-primary" : "bg-accent-warning")} />
            <span dir={isFa ? "rtl" : "ltr"}>{isFa ? (isLiveStream ? "جریان زنده" : "حالت جایگزین REST") : (isLiveStream ? "WS: LIVE" : "WS: REST FALLBACK")}</span>
          </StatusBadge>
          {hw && (
            <StatusBadge tone="neutral">
              <Clock className="h-3 w-3" />
              <span dir="ltr" className="tabular-nums">{formatUptime(hw.uptime_seconds)}</span>
            </StatusBadge>
          )}
          <ActionButton type="button" onClick={() => void loadSnapshot(true)} disabled={isRefreshing} size="sm">
            <RefreshCw className={cn("h-3.5 w-3.5", isRefreshing && "animate-spin")} />
            <span>{isFa ? "به‌روزرسانی" : "Refresh"}</span>
          </ActionButton>
        </div>
      </header>

      {error && (
        <InlineAlert
          message={translateGatewayError(error, isFa ? "fa" : "en")}
          onRetry={() => void loadSnapshot(true)}
        />
      )}

      <FrontendRedesignStudio />

      {/* Command-First Mission Composer (JARVIS Execution Entry Point) */}
      <section className="rounded-xl border border-border-subtle bg-surface p-3">
        <div className="flex flex-col gap-2.5 sm:flex-row sm:items-center">
          <div className="relative flex-1">
            <Sparkles className="pointer-events-none absolute start-3 top-1/2 h-4 w-4 -translate-y-1/2 text-primary" />
            <input
              type="text"
              value={missionInput}
              onChange={(e) => setMissionInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  void handleSubmitMission();
                }
              }}
              placeholder={
                isFa
                  ? "چه مأموریتی برای AZARK اجرا شود؟ (مثلاً: وضعیت ریپازیتوری و فایل‌های ریشه را بررسی کن...)"
                  : "What outcome should AZARK achieve? Dispatch a bounded Mission..."
              }
              dir="auto" className="h-10 w-full rounded-lg border border-border-subtle bg-canvas ps-9 pe-3 font-sans text-sm text-ink-primary placeholder:text-ink-muted focus-visible:border-primary/60 focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-primary"
            />
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <button
              type="button"
              disabled={submittingMission || !missionInput.trim()}
              onClick={() => void handleSubmitMission()}
              className={cn(
                "inline-flex h-10 items-center gap-2 rounded-lg px-4 font-mono text-xs font-semibold uppercase tracking-wider transition-colors cursor-pointer",
                submittingMission || !missionInput.trim()
                  ? "border border-border-subtle bg-surface-subtle text-ink-muted cursor-not-allowed"
                  : "bg-primary text-primary-foreground hover:opacity-90"
              )}
            >
              <Send className="h-3.5 w-3.5" />
              <span>{submittingMission ? (isFa ? "در حال اجرا..." : "Running...") : isFa ? "اجرای مأموریت" : "Dispatch"}</span>
            </button>
            <button
              type="button"
              onClick={() => onNavigateTab?.("CHAT")}
              className="inline-flex h-10 items-center gap-1 rounded-lg border border-border-subtle bg-surface-subtle px-3 font-mono text-[11px] text-ink-secondary hover:border-cyan-accent/40 hover:text-primary cursor-pointer"
            >
              <span>{isFa ? "مرکز گفتگو" : "Full Console"}</span>
              <ArrowUpRight className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>

        <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="font-mono text-[10px] uppercase text-ink-muted">{isFa ? "مأموریت‌های سریع:" : "Quick Missions:"}</span>
            {quickProbes.map((probe) => (
              <button
                key={probe.label}
                type="button"
                disabled={submittingMission}
                onClick={() => void handleSubmitMission(probe.prompt)}
                className="rounded-md border border-border-subtle bg-canvas px-2.5 py-1 font-mono text-[10px] text-ink-secondary transition-colors hover:border-cyan-accent/50 hover:text-primary cursor-pointer"
              >
                {probe.label}
              </button>
            ))}
          </div>
          <div className="flex items-center gap-2 font-mono text-[10px] text-ink-muted">
            <button
              type="button"
              onClick={() => onNavigateTab?.("SHELL")}
              className="inline-flex items-center gap-1 hover:text-primary cursor-pointer"
            >
              <Terminal className="h-3 w-3" />
              <span>AZARK Code</span>
            </button>
            <span>·</span>
            <button
              type="button"
              onClick={() => onNavigateTab?.("GRAPH")}
              className="inline-flex items-center gap-1 hover:text-lime-accent cursor-pointer"
            >
              <Layers className="h-3 w-3" />
              <span>{isFa ? "گراف کدبیس" : "Codebase Graph"}</span>
            </button>
          </div>
        </div>

        {missionNotice && (
          <div
            className={cn(
              "mt-2.5 rounded-lg border px-3 py-1.5 font-mono text-[11px]",
              missionNotice.tone === "error"
                ? "border-rose-accent/40 bg-rose-accent/10 text-rose-accent"
                : "border-lime-accent/35 bg-lime-accent/10 text-lime-accent"
            )}
          >
            {translateGatewayError(missionNotice.text, isFa ? "fa" : "en")}
          </div>
        )}
      </section>

      {/* Row 1: 4 Primary Telemetry Cards — Balanced Executive Grid */}
      <div className="grid grid-cols-1 gap-4 @lg/workspace:grid-cols-2 @4xl/workspace:grid-cols-4">
        {/* Card 1: AI Core State */}
        <SurfaceCard padding="md" className="flex flex-col justify-between rounded-xl border border-border-subtle bg-surface">
          <div className="flex items-center justify-between gap-2">
            <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-ink-secondary">
              {isFa ? "هسته هوش مصنوعی و اجرا" : "AI Core / Runtime"}
            </span>
            <span className="rounded-md border border-primary/25 bg-primary/10 p-1.5 text-primary">
              <Radio className="h-3.5 w-3.5" />
            </span>
          </div>
          <div className="my-3.5 flex items-center gap-3.5">
            <div className="relative grid h-14 w-14 shrink-0 place-items-center rounded-lg border border-primary/35 bg-canvas">
              <span className="absolute inset-1.5 rounded-full border border-primary/25" />
              <span className="absolute inset-3 rounded-full border border-dashed border-primary/50" />
              <span className="h-2.5 w-2.5 rounded-full bg-primary" />
            </div>
            <div className="min-w-0 flex-1 space-y-1">
              <div
                className={cn(
                  "truncate font-mono text-xs font-bold tracking-wide",
                  core?.state === "WAITING_APPROVAL" ? "text-amber-accent" : "text-primary"
                )}
                title={core?.state ? localize(core.state) : isFa ? "در دسترس نیست" : "UNAVAILABLE"}
              >
                {localize((core?.state || "UNAVAILABLE").replace(/_/g, " "))}
              </div>
              <div className="truncate font-mono text-[10px] text-ink-secondary" title={core?.fast_model}>
                {isFa ? "سریع" : "Fast"}: {core?.fast_model || (isFa ? "گزارش‌نشده" : "not reported")}
              </div>
              <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px] tabular-nums">
                <span className={airllmQueue?.warm_worker_active ? "text-primary" : "text-ink-muted"}>
                  {isFa
                    ? airllmQueue?.warm_worker_active ? "پردازشگر گرم" : "پردازشگر سرد"
                    : airllmQueue?.warm_worker_active ? "WARM WORKER" : "COLD WORKER"}
                </span>
                <span className="text-ink-muted">·</span>
                <span className="text-ink-secondary">
                  Q {airllmQueue ? `${airllmQueue.waiting_jobs}/${airllmQueue.max_queue_size}` : "--/--"}
                </span>
              </div>
            </div>
          </div>
          <div className="flex items-center justify-between border-t border-border-subtle pt-2.5 font-mono text-[10px] text-ink-muted tabular-nums">
            <span>
              {isFa ? "کارها" : "Jobs"}: {airllmQueue ? airllmQueue.active_jobs : "--"} · WS:{" "}
              {typeof core?.active_ws_clients === "number" ? core.active_ws_clients : "--"}
            </span>
            <button
              type="button"
              onClick={() => onNavigateTab?.("MODELS")}
              className="inline-flex items-center gap-0.5 text-primary hover:underline cursor-pointer"
            >
              <span>RAHC</span>
              <ArrowUpRight className="h-3 w-3" />
            </button>
          </div>
        </SurfaceCard>

        {/* Card 2: Host Compute & Memory */}
        <SurfaceCard padding="md" className="flex flex-col justify-between rounded-xl border border-border-subtle bg-surface">
          <div className="flex items-center justify-between gap-2">
            <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-ink-secondary">
              {isFa ? "سخت‌افزار میزبان و گرافیک" : "Host Compute & GPU"}
            </span>
            <span className="rounded-md border border-primary/25 bg-primary/10 p-1.5 text-primary">
              <Cpu className="h-3.5 w-3.5" />
            </span>
          </div>
          {(() => {
            const liveCpu = typeof liveTelemetry?.cpu_percent === "number" ? liveTelemetry.cpu_percent : hw?.cpu_percent;
            const liveRam = typeof liveTelemetry?.ram_percent === "number" ? liveTelemetry.ram_percent : hw?.ram_percent;
            const liveGpu = liveTelemetry?.gpu?.available ? liveTelemetry.gpu : hw?.gpu;
            const vramPct = liveGpu?.available ? liveGpu.vram_percent : undefined;
            const vramUsedMb = liveGpu?.available ? liveGpu.vram_used_mb : null;
            const vramTotalMb = liveGpu?.available ? liveGpu.vram_total_mb : null;
            return (
              <>
                <div className="my-3 flex items-center justify-around gap-1.5">
                  <div className="flex flex-col items-center gap-0.5">
                    <MetricRing label={isFa ? "پردازنده" : "CPU"} value={liveCpu} strokeColor="var(--chart-2)" />
                    <span dir="ltr" className="font-mono text-[9.5px] text-ink-muted tabular-nums">
                      {hw?.cpu_cores ?? "--"}c
                    </span>
                  </div>
                  <div className="flex flex-col items-center gap-0.5">
                    <MetricRing label={isFa ? "حافظه" : "RAM"} value={liveRam} strokeColor="var(--accent-primary)" />
                    <span dir="ltr" className="font-mono text-[9.5px] text-ink-muted tabular-nums">
                      {typeof hw?.ram_used_mb === "number" && typeof hw.ram_total_mb === "number"
                        ? `${(hw.ram_used_mb / 1024).toFixed(1)}/${(hw.ram_total_mb / 1024).toFixed(0)}G`
                        : "--/--G"}
                    </span>
                  </div>
                  <div className="flex flex-col items-center gap-0.5">
                    <MetricRing label={isFa ? "حافظه گرافیکی" : "VRAM"} value={vramPct} strokeColor="var(--accent-secondary)" />
                    <span dir="ltr" className="font-mono text-[9.5px] text-ink-muted tabular-nums">
                      {vramUsedMb != null && vramTotalMb
                        ? `${(vramUsedMb / 1024).toFixed(1)}/${(vramTotalMb / 1024).toFixed(0)}G`
                        : "--/--G"}
                    </span>
                  </div>
                </div>
                <div className="flex items-center justify-between gap-2 border-t border-border-subtle pt-2.5 font-mono text-[10px] text-ink-muted tabular-nums">
                  <span>
                    {isFa ? "دیسک" : "Disk"}{" "}
                    <span dir="ltr">{typeof hw?.disk_percent === "number" ? `${hw.disk_percent}%` : "--"}</span>
                  </span>
                  <span
                    className={cn(
                      "truncate",
                      hw?.gpu?.available && !hw.gpu.power_healthy ? "text-amber-accent" : "text-ink-secondary"
                    )}
                  >
                    {liveGpu?.available
                      ? `${isFa ? "پردازنده گرافیکی" : "GPU"} ${localize(hw?.gpu?.pstate ?? "ACTIVE")} · ${liveGpu.temp_c != null ? `${Math.round(liveGpu.temp_c)}°C` : "--"} · ${
                          liveGpu.vram_used_mb < 100
                            ? `${Math.round(liveGpu.vram_used_mb)}M`
                            : `${(liveGpu.vram_used_mb / 1024).toFixed(1)}G`
                        }`
                      : `${isFa ? "پردازنده گرافیکی" : "GPU"}: ${isFa
                        ? airllmQueue?.warm_worker_active ? "گرم ۴ بیتی" : core?.readiness?.status === "healthy" ? "آماده (سرد)" : "آفلاین"
                        : airllmQueue?.warm_worker_active ? "4-bit Warm" : core?.readiness?.status === "healthy" ? "Ready (Cold)" : "Offline"}`}
                  </span>
                </div>
              </>
            );
          })()}
        </SurfaceCard>

        {/* Card 3: Sentinel Egress Posture */}
        <SurfaceCard padding="md" className="flex flex-col justify-between rounded-xl border border-border-subtle bg-surface">
          <div className="flex items-center justify-between gap-2">
            <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-ink-secondary">
              {isFa ? "وضعیت امنیت خروجی (Sentinel)" : "Sentinel Egress Posture"}
            </span>
            <span className="rounded-md border border-cyan-accent/25 bg-cyan-accent/10 p-1.5 text-primary">
              <ShieldCheck className="h-3.5 w-3.5" />
            </span>
          </div>
          <div className="my-3 space-y-1.5">
            <div className="font-mono text-base font-bold uppercase tracking-wide text-primary">
              {sec?.effective_profile ? localize(sec.effective_profile.replace(/_/g, " ")) : isFa ? "نامشخص" : "UNKNOWN"}
            </div>
            <div
              className={cn(
                "inline-flex items-center gap-1.5 font-mono text-[11px]",
                sec?.archive_db_connected ? "text-lime-accent" : "text-amber-accent"
              )}
            >
              <Database className="h-3 w-3 shrink-0" />
              <span>{sec?.archive_db_connected ? (isFa ? "دفترکل PostgreSQL فعال" : "PostgreSQL Ledger Active") : (isFa ? "حالت حافظه موقت" : "In-Memory Fallback")}</span>
            </div>
          </div>
          <div className="flex items-center justify-between border-t border-border-subtle pt-2 font-mono text-[10px] text-ink-muted">
            <span>{isFa ? "لغو محدودیت" : "Override"}: {sec?.owner_override ? localize(sec.owner_override.toUpperCase()) : isFa ? "هیچ‌کدام" : "NONE"}</span>
            <button
              type="button"
              onClick={() => onNavigateTab?.("SECURITY")}
              className="inline-flex items-center gap-0.5 text-primary hover:underline cursor-pointer"
            >
              <span>{isFa ? "تنظیمات" : "Configure"}</span>
              <ArrowUpRight className="h-3 w-3" />
            </button>
          </div>
        </SurfaceCard>

        {/* Card 4: Human-in-the-Loop Approval Gate */}
        <SurfaceCard
          padding="md"
          className={cn(
            "flex flex-col justify-between rounded-xl border bg-surface",
            (approvals?.pending_count ?? 0) > 0 ? "border-amber-accent/60" : "border-border-subtle"
          )}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-ink-secondary">
              {isFa ? "دروازه تأیید مالک" : "Approval Gate"}
            </span>
            <span
              className={cn(
                "rounded-md border p-1.5",
                (approvals?.pending_count ?? 0) > 0
                  ? "border-amber-accent/40 bg-amber-accent/15 text-amber-accent"
                  : "border-lime-accent/25 bg-lime-accent/10 text-lime-accent"
              )}
            >
              <Lock className="h-3.5 w-3.5" />
            </span>
          </div>
          <div className="my-3">
            <div className="flex items-baseline gap-2 font-mono tabular-nums">
              <MetricFlowNumber
                value={typeof pendingApprovalCount === "number" ? pendingApprovalCount : approvals?.pending_count}
                placeholder="--"
                className={cn(
                  "text-2xl font-bold",
                  (pendingApprovalCount ?? approvals?.pending_count ?? 0) > 0 ? "text-amber-accent" : "text-lime-accent"
                )}
              />
              <span className="text-xs text-ink-secondary">
                {(pendingApprovalCount ?? approvals?.pending_count) == null
                  ? isFa
                    ? "وضعیت ناموجود"
                    : "Unavailable"
                  : (pendingApprovalCount ?? approvals?.pending_count ?? 0) > 0
                    ? isFa
                      ? "منتظر تصمیم مالک"
                      : "Needs Owner Decision"
                    : isFa
                      ? "صف خالی و امن"
                      : "All Clear"}
              </span>
            </div>
            <p className="mt-1 font-sans text-[11px] text-ink-muted">
              {isFa ? "PolicyGate برای عملیات حساس یا مخرب تأیید انسانی الزامی می‌کند." : "PolicyGate enforces human approval on destructive or external mutations."}
            </p>
          </div>
          <div className="flex items-center justify-between border-t border-border-subtle pt-2 font-mono text-[10px] text-ink-muted">
            <DataStateBadge state={approvals?.data_state ?? data?.data_states?.approvals} locale={locale} />
            <button
              type="button"
              onClick={() => {
                if ((pendingApprovalCount ?? 0) > 0 && onOpenApprovalRequest) {
                  onOpenApprovalRequest();
                } else {
                  onNavigateTab?.("SECURITY");
                }
              }}
              className="inline-flex items-center gap-0.5 text-primary hover:underline cursor-pointer"
            >
              <span>{isFa ? "صندوق تأیید" : "Inbox"}</span>
              <ArrowUpRight className="h-3 w-3" />
            </button>
          </div>
        </SurfaceCard>
      </div>

      {/* Row 2: Live Mission Board (7 cols) + Approvals & Recovery Deck (5 cols) */}
      <div className="grid grid-cols-1 gap-4 @3xl/workspace:grid-cols-12">
        <SurfaceCard padding="lg" className="rounded-xl border border-border-subtle bg-surface @3xl/workspace:col-span-7">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="font-sans text-sm font-semibold tracking-tight text-ink-primary">
                {isFa ? "تابلوی زنده مأموریت‌ها" : "Mission Operations Board"}
              </h2>
              <p className="font-mono text-[10px] text-ink-muted tabular-nums">
                {activeMissionCount} active · {missions.length} loaded from PostgreSQL journal
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <div className="flex items-center rounded-lg border border-border-subtle bg-canvas p-0.5 font-mono text-[10px]">
                <button
                  type="button"
                  onClick={() => setMissionView("board")}
                  className={cn(
                    "inline-flex items-center gap-1 rounded px-2 py-1 uppercase transition-colors cursor-pointer",
                    missionView === "board"
                      ? "bg-primary/15 text-primary"
                      : "text-ink-muted hover:text-ink-primary"
                  )}
                >
                  <Layers className="h-3 w-3" />
                  {isFa ? "تابلوی مأموریت" : "Mission Board"}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setFocusedTaskId((previous) => previous ?? missions[0]?.task_id ?? null);
                    setMissionView("graph");
                  }}
                  className={cn(
                    "inline-flex items-center gap-1 rounded px-2 py-1 uppercase transition-colors cursor-pointer",
                    missionView === "graph"
                      ? "bg-primary/15 text-primary"
                      : "text-ink-muted hover:text-ink-primary"
                  )}
                >
                  <GitBranch className="h-3 w-3" />
                  {isFa ? "گراف وظایف" : "Task Graph"}
                </button>
              </div>
              <div className="flex items-center rounded-lg border border-border-subtle bg-canvas p-0.5 font-mono text-[10px]">
                {(["all", "active", "completed", "failed"] as MissionFilter[]).map((f) => (
                  <button
                    key={f}
                    type="button"
                    onClick={() => setMissionFilter(f)}
                    className={cn(
                      "rounded px-2 py-1 uppercase transition-colors cursor-pointer",
                      missionFilter === f
                        ? "bg-cyan-accent/15 text-primary"
                        : "text-ink-muted hover:text-ink-primary"
                    )}
                  >
                    {isFa ? ({ all: "همه", active: "فعال", completed: "تکمیل‌شده", failed: "خطا" }[f]) : f}
                  </button>
                ))}
              </div>
            </div>
          </div>

          {missionView === "graph" ? (
            <div className="h-[440px] min-h-[360px] overflow-hidden rounded-lg border border-border-subtle bg-canvas">
              <TaskGraphConsole compact initialTaskId={focusedTaskId} />
            </div>
          ) : filteredMissions.length > 0 ? (
            <div ref={missionListRef} className="max-h-[420px] space-y-2 overflow-y-auto pe-1">
              {filteredMissions.slice(0, 12).map((mission) => {
                const isActive = ACTIVE_STATES.has(mission.state);
                const isCompleted = mission.state === "COMPLETED";
                const isFailed = mission.state === "FAILED";
                const isExpanded = Boolean(expandedMissions[mission.task_id]);
                const isBusy = busyTaskId === mission.task_id;
                const verified = Boolean(mission.verification?.verified);

                return (
                  <div
                    key={mission.task_id}
                    className="rounded-lg border border-border-subtle bg-canvas p-3 transition-colors hover:border-cyan-accent/35"
                  >
                    <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px]">
                          <span
                            className={cn(
                              "rounded border px-1.5 py-0.5 uppercase font-semibold",
                              isCompleted
                                ? "border-lime-accent/40 bg-lime-accent/10 text-lime-accent"
                                : isFailed
                                  ? "border-rose-accent/40 bg-rose-accent/10 text-rose-accent"
                                  : isActive
                                    ? "border-cyan-accent/40 bg-cyan-accent/15 text-primary"
                                    : "border-border-subtle bg-surface text-ink-muted"
                            )}
                          >
                            {localize((mission.lifecycle_stage || mission.state).replace(/_/g, " "))}
                          </span>
                          {verified && (
                            <span className="inline-flex items-center gap-1 rounded border border-lime-accent/35 bg-lime-accent/10 px-1.5 py-0.5 text-lime-accent">
                              <CheckCircle2 className="h-3 w-3" />
                              <span>{isFa ? "تأییدشده" : "VERIFIED"}</span>
                            </span>
                          )}
                          <span dir="ltr" className="text-ink-muted tabular-nums">{mission.task_id}</span>
                          <span className="text-ink-muted">·</span>
                          <span className="text-ink-muted tabular-nums">
                            {formatTehranTime(mission.updated_at)} {isFa ? "به‌وقت ایران" : "IRST"}
                          </span>
                        </div>
                        <p
                          dir="auto"
                          style={{ unicodeBidi: "plaintext" }}
                          className="mt-1.5 text-start font-sans text-xs font-medium text-ink-primary"
                        >
                          {mission.instruction}
                        </p>
                      </div>

                      <div className="flex shrink-0 items-center gap-1.5">
                        {isActive && mission.can_cancel !== false && (
                          <HoldToAbortButton
                            disabled={isBusy}
                            label={isFa ? "توقف" : "Hold Abort"}
                            isFa={isFa}
                            onConfirm={() => void handleCancelTask(mission.task_id)}
                          />
                        )}
                        {!isActive && mission.can_retry !== false && (
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => void handleRetryTask(mission.task_id)}
                            className="inline-flex h-7 items-center gap-1 rounded border border-border-subtle bg-surface px-2 font-mono text-[10px] text-ink-secondary hover:border-cyan-accent/50 hover:text-primary cursor-pointer"
                          >
                            <RotateCcw className="h-3 w-3" />
                            <span>{isBusy ? "..." : isFa ? "تلاش مجدد" : "Retry"}</span>
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => {
                            setFocusedTaskId(mission.task_id);
                            setMissionView("graph");
                          }}
                          aria-label={isFa ? "بازکردن گراف مأموریت" : "Open mission task graph"}
                          title={isFa ? "نمایش گراف مأموریت" : "Open task graph"}
                          className="inline-flex h-7 items-center gap-1 rounded border border-border-subtle bg-surface px-2 font-mono text-[10px] text-ink-secondary hover:border-primary/50 hover:text-primary cursor-pointer"
                        >
                          <GitBranch className="h-3 w-3" />
                          <span>{isFa ? "گراف" : "Graph"}</span>
                        </button>
                        <button
                          type="button"
                          onClick={() =>
                            setExpandedMissions((prev) => ({
                              ...prev,
                              [mission.task_id]: !prev[mission.task_id],
                            }))
                          }
                          aria-label={isFa ? "تغییر نمایش جزئیات مأموریت" : "Toggle mission details"}
                          className="inline-flex h-7 w-7 items-center justify-center rounded border border-border-subtle bg-surface text-ink-muted hover:text-ink-primary cursor-pointer"
                        >
                          {isExpanded ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                        </button>
                      </div>
                    </div>

                    {isExpanded && (
                      <div className="mt-2.5 space-y-2 border-t border-border-subtle pt-2.5 font-mono text-[11px]">
                        <div className="flex flex-wrap items-center gap-2 text-[10px] text-ink-muted">
                          <span>{isFa ? "موتور" : "Engine"}: {mission.engine}</span>
                          {mission.understanding?.model_used && (
                            <span>· {isFa ? "مدل" : "Model"}: {mission.understanding.model_used}</span>
                          )}
                          {mission.validated_plan?.approved_steps && mission.validated_plan.approved_steps.length > 0 && (
                            <span>
                              · {isFa ? "ابزارها" : "Tools"}:{" "}
                              {mission.validated_plan.approved_steps.map((s) => s.tool_name).join(", ")}
                            </span>
                          )}
                        </div>
                        {mission.verification?.evidence && mission.verification.evidence.length > 0 && (
                          <div className="rounded border border-lime-accent/25 bg-lime-accent/5 px-2.5 py-1.5 text-[10px] text-lime-accent">
                            {isFa ? "شواهد" : "Evidence"}: {mission.verification.evidence.join(" · ")}
                          </div>
                        )}
                        {mission.error_message && (
                          <div className="rounded border border-rose-accent/35 bg-rose-accent/10 px-2.5 py-1.5 text-[11px] text-rose-accent">
                            {mission.error_message}
                          </div>
                        )}
                        {mission.final_response && (
                          <pre dir="auto" style={{ unicodeBidi: "plaintext" }} className="max-h-44 overflow-auto whitespace-pre-wrap rounded border border-border-subtle bg-surface p-2.5 text-[11px] leading-5 text-ink-secondary">
                            {mission.final_response}
                          </pre>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          ) : (
            <div className="rounded-lg border border-dashed border-border-strong p-6 text-center font-mono text-xs text-ink-muted">
              {isFa
                ? "مأموریتی در این فیلتر یافت نشد. از نوار بالا یک دستور اجرا کنید."
                : "No missions match this filter. Dispatch a new mission above."}
            </div>
          )}
        </SurfaceCard>

        {/* Right Deck: Pending Approvals + Recent Errors & Safe Recovery */}
        <SurfaceCard padding="lg" className="flex flex-col gap-4 rounded-xl border border-border-subtle bg-surface @3xl/workspace:col-span-5">
          <div>
            <div className="mb-2 flex items-center justify-between">
              <h2 className="font-sans text-sm font-semibold tracking-tight text-ink-primary">
                {isFa ? "صف تأیید و بازیابی خطاها" : "Approvals & Error Recovery"}
              </h2>
              <span className="rounded border border-rose-accent/35 bg-rose-accent/10 px-2 py-0.5 font-mono text-[10px] text-rose-accent tabular-nums">
                {recentTaskErrors.length} {isFa ? "خطا" : "ERRORS"}
              </span>
            </div>

            {pendingApprovalList.length > 0 && (
              <div className="mb-3 space-y-2">
                {pendingApprovalList.slice(0, 3).map((req) => (
                  <div
                    key={req.request_id}
                    className="rounded-lg border border-amber-accent/45 bg-amber-accent/10 p-2.5 font-mono text-xs"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-amber-accent">{req.tool_name}</span>
                      <span className="rounded bg-canvas px-1.5 py-0.5 text-[10px] uppercase text-amber-accent">
                        {req.risk_level}
                      </span>
                    </div>
                    {req.reason && <p className="mt-1 font-sans text-[11px] text-ink-secondary">{req.reason}</p>}
                    <button
                      type="button"
                      onClick={() => onNavigateTab?.("SECURITY")}
                      className="mt-2 inline-flex items-center gap-1 text-[10px] text-primary hover:underline cursor-pointer"
                    >
                      <span>{isFa ? "بررسی در مرکز امنیت" : "Review in Security Center"}</span>
                      <ArrowUpRight className="h-3 w-3" />
                    </button>
                  </div>
                ))}
              </div>
            )}

            {recentTaskErrors.length > 0 ? (
              <div className="space-y-2">
                {recentTaskErrors.slice(0, 4).map((errItem) => {
                  const isBusy = busyTaskId === errItem.task_id;
                  return (
                    <div
                      key={errItem.task_id}
                      className="rounded-lg border border-rose-accent/30 bg-canvas p-3"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex min-w-0 items-center gap-1.5 font-mono text-[10px]">
                          <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-rose-accent" />
                          <span className="truncate text-rose-accent">{errItem.task_id}</span>
                          <span className="text-ink-muted">· {formatTehranTime(errItem.updated_at)}</span>
                        </div>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => void handleRetryTask(errItem.task_id)}
                          className="inline-flex shrink-0 items-center gap-1 rounded border border-border-subtle bg-surface px-2 py-1 font-mono text-[10px] text-ink-primary hover:border-cyan-accent/50 hover:text-primary cursor-pointer"
                        >
                          <RotateCcw className="h-3 w-3" />
                          <span>{isBusy ? "..." : isFa ? "تلاش امن مجدد" : "Safe Retry"}</span>
                        </button>
                      </div>
                      <p className="mt-1.5 line-clamp-2 font-mono text-[11px] text-ink-secondary">
                        {errItem.error_message}
                      </p>
                    </div>
                  );
                })}
              </div>
            ) : (
              <div className="rounded-lg border border-dashed border-border-subtle p-4 text-center font-mono text-xs text-lime-accent">
                {isFa ? "هیچ خطای اجرایی اخیراً ثبت نشده است." : "No recent execution failures recorded."}
              </div>
            )}
          </div>
        </SurfaceCard>
      </div>

      {/* Row 3: Progressive Disclosure — Tabbed Runtime & Governance Inventory */}
      <SurfaceCard padding="lg" className="rounded-xl border border-border-subtle bg-surface">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3 border-b border-border-subtle pb-3">
          <div className="flex items-center gap-2">
            <Activity className="h-4 w-4 text-primary" />
            <h2 className="font-sans text-sm font-semibold tracking-tight text-ink-primary">
              {isFa ? "زیرساخت، عامل‌ها و ممیزی زمان اجرا" : "Runtime Infrastructure & Audit Console"}
            </h2>
          </div>

          <div className="flex flex-wrap items-center gap-1 rounded-lg border border-border-subtle bg-canvas p-0.5 font-mono text-[11px] tabular-nums">
            <button
              type="button"
              onClick={() => setInventoryTab("agents")}
              className={cn(
                "inline-flex items-center gap-1.5 rounded px-2.5 py-1 transition-colors cursor-pointer",
                inventoryTab === "agents" ? "bg-cyan-accent/15 text-primary" : "text-ink-muted hover:text-ink-primary"
              )}
            >
              <Bot className="h-3.5 w-3.5" />
              <span>{isFa ? `عامل‌ها (${agents.length})` : `Agents (${agents.length})`}</span>
            </button>
            <button
              type="button"
              onClick={() => setInventoryTab("skills")}
              className={cn(
                "inline-flex items-center gap-1.5 rounded px-2.5 py-1 transition-colors cursor-pointer",
                inventoryTab === "skills" ? "bg-cyan-accent/15 text-primary" : "text-ink-muted hover:text-ink-primary"
              )}
            >
              <Sparkles className="h-3.5 w-3.5" />
              <span>{isFa ? "مهارت‌ها" : "Skills"} ({skills.length})</span>
            </button>
            <button
              type="button"
              onClick={() => setInventoryTab("audit")}
              className={cn(
                "inline-flex items-center gap-1.5 rounded px-2.5 py-1 transition-colors cursor-pointer",
                inventoryTab === "audit" ? "bg-cyan-accent/15 text-primary" : "text-ink-muted hover:text-ink-primary"
              )}
            >
              <ShieldCheck className="h-3.5 w-3.5" />
              <span>{isFa ? `ممیزی امنیت (${recentAuditEvents.length})` : `Sentinel Audit (${recentAuditEvents.length})`}</span>
            </button>
            <button
              type="button"
              onClick={() => setInventoryTab("tools")}
              className={cn(
                "inline-flex items-center gap-1.5 rounded px-2.5 py-1 transition-colors cursor-pointer",
                inventoryTab === "tools" ? "bg-cyan-accent/15 text-primary" : "text-ink-muted hover:text-ink-primary"
              )}
            >
              <Wrench className="h-3.5 w-3.5" />
              <span>{isFa ? `ابزارها و سندباکس (${tools.length})` : `Tools & Sandboxes (${tools.length})`}</span>
            </button>
            <button
              type="button"
              onClick={() => setInventoryTab("adapters")}
              className={cn(
                "inline-flex items-center gap-1.5 rounded px-2.5 py-1 transition-colors cursor-pointer",
                inventoryTab === "adapters" ? "bg-cyan-accent/15 text-primary" : "text-ink-muted hover:text-ink-primary"
              )}
            >
              <Layers className="h-3.5 w-3.5" />
              <span>{isFa ? `آداپتورها (${adapters.length})` : `Adapters (${adapters.length})`}</span>
            </button>
          </div>
        </div>

        {/* Tab 1: Registered Agents */}
        {inventoryTab === "agents" && (
          <div className="grid grid-cols-1 gap-3 @lg/workspace:grid-cols-2 @3xl/workspace:grid-cols-3">
            {agents.map((agent) => (
              <div
                key={agent.agent_id}
                className="rounded-lg border border-border-subtle bg-canvas p-3.5 transition-colors hover:border-cyan-accent/35"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="truncate font-sans text-sm font-semibold text-ink-primary">{localize(agent.name)}</div>
                    <div className="truncate font-mono text-[10px] text-primary">{agent.agent_id}</div>
                  </div>
                  <span className="shrink-0 rounded border border-lime-accent/35 bg-lime-accent/10 px-1.5 py-0.5 font-mono text-[9px] uppercase text-lime-accent">
                    {localize(agent.health)}
                  </span>
                </div>
                <p className="mt-1.5 font-sans text-xs text-ink-secondary">
                  {isFa ? localize(agent.role) : agent.role} · <span className="text-ink-muted">{localize(agent.domain)}</span>
                </p>
                <div className="mt-2 flex flex-wrap items-center gap-1.5 font-mono text-[9px]">
                  {agent.default_tier && (
                    <span className="rounded border border-cyan-accent/35 bg-cyan-accent/10 px-1.5 py-0.5 uppercase text-primary">
                      {agent.default_tier}
                    </span>
                  )}
                  {agent.skill_tier && (
                    <span className="rounded border border-border-subtle bg-surface px-1.5 py-0.5 uppercase text-ink-secondary">
                      {isFa ? "مهارت" : "skill"}:{agent.skill_tier}
                    </span>
                  )}
                  {agent.source_pattern && (
                    <span className="truncate max-w-[165px] rounded border border-border-subtle bg-surface px-1.5 py-0.5 text-ink-muted">
                      {agent.source_pattern}
                    </span>
                  )}
                  {Array.isArray(agent.tools) && (
                    <span className="rounded border border-border-subtle bg-surface px-1.5 py-0.5 text-ink-muted">
                      {agent.tools.length} {isFa ? "ابزار" : "tools"}
                    </span>
                  )}
                </div>
                <div className="mt-2.5 flex flex-wrap gap-1">
                  {agent.capabilities.map((cap) => (
                    <span
                      key={cap}
                      className="rounded border border-border-subtle bg-surface px-1.5 py-0.5 font-mono text-[10px] text-ink-secondary"
                    >
                      {cap}
                    </span>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}

        {/* Tab 1b: Progressive Disclosure Skill Modules */}
        {inventoryTab === "skills" && (
          skills.length > 0 ? (
            <div className="grid grid-cols-1 gap-3 @lg/workspace:grid-cols-2 @3xl/workspace:grid-cols-3">
              {skills.map((skill) => (
                <div
                  key={skill.name}
                  className="flex flex-col justify-between rounded-lg border border-border-subtle bg-canvas p-3.5 transition-colors hover:border-cyan-accent/35"
                >
                  <div>
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="truncate font-mono text-xs font-semibold text-primary">{skill.name}</div>
                        <div className="mt-0.5 font-mono text-[10px] text-ink-muted">{skill.source}</div>
                      </div>
                      <span className="shrink-0 rounded border border-border-subtle bg-surface px-1.5 py-0.5 font-mono text-[9px] text-ink-secondary tabular-nums">
                        {Number.isFinite(skill.estimated_tokens) ? `${skill.estimated_tokens}t` : "--"}
                      </span>
                    </div>
                    <p dir="auto" className="mt-1.5 line-clamp-2 font-sans text-xs text-ink-secondary">
                      {skill.description}
                    </p>
                  </div>
                  <div className="mt-2.5 flex flex-wrap items-center gap-1.5 border-t border-border-subtle pt-2 font-mono text-[9px] tabular-nums">
                    {skill.tiers.map((tier) => (
                      <span key={tier} className="rounded border border-cyan-accent/35 bg-cyan-accent/10 px-1.5 py-0.5 uppercase text-primary">
                        {tier}
                      </span>
                    ))}
                    <span className="ms-auto text-ink-muted">
                      {isFa ? "تریگرها" : "triggers"}: {Number.isFinite(skill.triggers_count) ? skill.triggers_count : "--"}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div className="rounded-lg border border-dashed border-border-subtle p-6 text-center font-mono text-xs text-ink-muted">
              {isFa ? "هیچ ماژول مهارتی گزارش نشده است." : "No skill modules reported."}
            </div>
          )
        )}

        {/* Tab 2: Live Sentinel Security Audit Stream — single-line cells, no ugly wrapping */}
        {inventoryTab === "audit" && (
          <div className="space-y-2.5">
            <div className="overflow-x-auto rounded-lg border border-border-subtle bg-canvas">
              <table className="w-full text-start font-mono text-[11px]">
                <thead className="border-b border-border-subtle bg-surface-subtle text-[10px] uppercase text-ink-muted">
                  <tr>
                    <th className="whitespace-nowrap px-3 py-2">{isFa ? "زمان (به‌وقت ایران)" : "Time (IRST)"}</th>
                    <th className="whitespace-nowrap px-3 py-2">{isFa ? "وظیفه / عامل" : "Task / Actor"}</th>
                    <th className="whitespace-nowrap px-3 py-2">{isFa ? "نمایه" : "Profile"}</th>
                    <th className="whitespace-nowrap px-3 py-2">{isFa ? "منبع" : "Source"}</th>
                    <th className="px-3 py-2">{isFa ? "دلیل" : "Reason"}</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-subtle">
                  {recentAuditEvents.length > 0 ? (
                    recentAuditEvents.map((ev) => {
                      const profile = readAuditField(ev, ["profile", "authorized_profile", "effective_profile"]);
                      return (
                        <tr key={ev.event_id} className="hover:bg-surface-elevated/60">
                          <td className="whitespace-nowrap px-3 py-2 text-ink-muted tabular-nums">
                            {formatTehranTime(readAuditField(ev, ["timestamp", "created_at"], ""))}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2 text-primary">
                            {readAuditField(ev, ["task_id", "session_id"])}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2">
                            <span className="rounded border border-cyan-accent/35 bg-cyan-accent/10 px-1.5 py-0.5 text-[10px] uppercase text-primary">
                              {profile}
                            </span>
                          </td>
                          <td className="whitespace-nowrap px-3 py-2 text-ink-secondary">
                            {readAuditField(ev, ["decision_source", "source"])}
                          </td>
                          <td className="max-w-[360px] truncate px-3 py-2 text-ink-secondary">
                            {readAuditField(ev, ["reason", "detail"])}
                          </td>
                        </tr>
                      );
                    })
                  ) : (
                    <tr>
                      <td colSpan={5} className="px-3 py-6 text-center text-ink-muted">
                        {isFa ? "رویداد ممیزی جدیدی از سنتینل وجود ندارد." : "No recent Sentinel audit events."}
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
            <div className="flex justify-end">
              <button
                type="button"
                onClick={() => onNavigateTab?.("SECURITY")}
                className="inline-flex items-center gap-1 font-mono text-[11px] text-primary hover:underline cursor-pointer"
              >
                <span>{isFa ? "بازکردن دفترکل کامل ممیزی" : "Open Full Audit Ledger"}</span>
                <ArrowUpRight className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        )}

        {/* Tab 3: Mounted Canonical Tools + ATLAS & Shell Sandboxes */}
        {inventoryTab === "tools" && (
          <div className="grid grid-cols-1 gap-4 @3xl/workspace:grid-cols-12">
            <div className="rounded-lg border border-border-subtle bg-canvas p-3.5 @3xl/workspace:col-span-7">
              <div className="mb-2.5 flex items-center justify-between font-mono text-[11px] text-ink-secondary">
                <span>{isFa ? "ابزارهای استاندارد متصل" : "MOUNTED CANONICAL TOOLS"} ({tools.length})</span>
                <span className="text-[10px] text-lime-accent">{isFa ? "اجرای اجباری PolicyGate" : "PolicyGate Enforced"}</span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {tools.map((toolName) => (
                  <span
                    key={toolName}
                    className="rounded-md border border-border-subtle bg-surface px-2.5 py-1 font-mono text-[11px] text-primary"
                  >
                    {toolName}
                  </span>
                ))}
              </div>
            </div>

            <div className="space-y-3 @3xl/workspace:col-span-5">
              {atlas && (
                <div className="rounded-lg border border-border-subtle bg-canvas p-3.5 font-mono text-xs">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-ink-primary">{isFa ? localize("ATLAS TABULAR ML SANDBOX") : "ATLAS TABULAR ML SANDBOX"}</span>
                    <button
                      type="button"
                      onClick={() => onNavigateTab?.("ATLAS")}
                      className="inline-flex items-center gap-0.5 text-[10px] text-primary hover:underline cursor-pointer"
                    >
                      <span>{isFa ? "بازکردن" : "Open"}</span>
                      <ArrowUpRight className="h-3 w-3" />
                    </button>
                  </div>
                  <div className="mt-2 grid grid-cols-3 gap-2 text-[10px] tabular-nums">
                    <div>
                      <div className="text-ink-muted">{isFa ? "تصویر" : "IMAGE"}</div>
                      <div className={atlas.sandbox_ready ? "text-lime-accent" : "text-amber-accent"}>
                        {isFa ? atlas.sandbox_ready ? "آماده" : "آفلاین" : atlas.sandbox_ready ? "READY" : "OFFLINE"}
                      </div>
                    </div>
                    <div>
                      <div className="text-ink-muted">{isFa ? "حافظه آزاد" : "RAM FREE"}</div>
                      <div className="text-ink-primary">
                        {typeof atlas.ram_available_mib === "number" && Number.isFinite(atlas.ram_available_mib)
                          ? `${(atlas.ram_available_mib / 1024).toFixed(1)} GB`
                          : "--"}
                      </div>
                    </div>
                    <div>
                      <div className="text-ink-muted">{isFa ? "ظرفیت پردازنده" : "CPU BUDGET"}</div>
                      <div className="text-lime-accent">
                        {typeof atlas.recommended_cpu_threads === "number" && Number.isFinite(atlas.recommended_cpu_threads)
                          ? `${atlas.recommended_cpu_threads}T`
                          : "--"}
                      </div>
                    </div>
                  </div>
                </div>
              )}

              <div className="rounded-lg border border-border-subtle bg-canvas p-3.5 font-mono text-xs">
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-ink-primary">{isFa ? "ترمینال PTY آذارک و پل MCP" : "AZARK PTY SHELL & MCP BRIDGE"}</span>
                  <button
                    type="button"
                    onClick={() => onNavigateTab?.("SHELL")}
                    className="inline-flex items-center gap-0.5 text-[10px] text-primary hover:underline cursor-pointer"
                  >
                    <span>{isFa ? "راه‌اندازی PTY" : "Launch PTY"}</span>
                    <ArrowUpRight className="h-3 w-3" />
                  </button>
                </div>
                <p className="mt-1.5 font-sans text-[11px] text-ink-muted">
                  {isFa
                    ? "پوسته تعاملی کانتینر متصل به رابط‌های محلی MCP و ابزارهای هوشمندی کد."
                    : "Interactive container shell bridged to local MCP connectors and code intelligence tools."}
                </p>
              </div>
            </div>
          </div>
        )}

        {/* Tab 4: Isolated Nexus Adapters */}
        {inventoryTab === "adapters" && (
          <div className="grid grid-cols-1 gap-3 @lg/workspace:grid-cols-2 @3xl/workspace:grid-cols-3">
            {adapters.map((adapter) => (
              <div
                key={adapter.adapter_id}
                className="flex flex-col justify-between rounded-lg border border-border-subtle bg-canvas p-3.5 font-mono text-xs"
              >
                <div>
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-semibold text-ink-primary">{adapter.adapter_id}</span>
                    <span
                      className={cn(
                        "shrink-0 rounded border px-1.5 py-0.5 text-[9px] uppercase",
                        adapter.status === "READY"
                          ? "border-lime-accent/35 bg-lime-accent/10 text-lime-accent"
                          : "border-amber-accent/35 bg-amber-accent/10 text-amber-accent"
                      )}
                    >
                      {localize(adapter.status)}
                    </span>
                  </div>
                  <div className="mt-1 break-all text-[10px] text-primary">{adapter.repo_slug}</div>
                  <p className="mt-1.5 font-sans text-[11px] text-ink-secondary">{adapter.details}</p>
                </div>
                <div className="mt-3 flex items-center justify-between border-t border-border-subtle pt-2 text-[10px] text-ink-muted">
                  <span>{isFa ? "حالت" : "mode"}: {localize(adapter.execution_mode)}</span>
                  <span>{adapter.requires_policy_gate ? (isFa ? "PolicyGate: فعال" : "PolicyGate: ON") : isFa ? "فقط‌خواندنی" : "Read-Only"}</span>
                </div>
              </div>
            ))}
          </div>
        )}
      </SurfaceCard>
    </div>
  );
}
