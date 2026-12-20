"use client";

import React, { useState, useEffect, useMemo, useCallback, memo, Suspense } from "react";
import dynamic from "next/dynamic";
import { useRouter, useSearchParams, usePathname } from "next/navigation";
import { Command } from "cmdk";
import { Group, Panel, Separator } from "react-resizable-panels";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  SidebarInset,
  SidebarProvider,
  SidebarTrigger,
  useSidebar,
} from "@/components/ui/sidebar";
import { TooltipProvider } from "@/components/ui/tooltip";
import {
  Workflow,
  Network,
  Cpu,
  Brain,
  ShieldCheck,
  Radio,
  RefreshCw,
  Copy,
  Check,
  MessageSquare,
  Activity,
  Search,
  Trash2,
  ShieldAlert,
  ChevronDown,
  PanelRightClose,
  PanelRightOpen,
  X,
  Languages,
  Clock,
  Table2,
  Terminal,
} from "lucide-react";
import {
  AzarkStreamProvider,
  useAzarkStreamControl,
  useAzarkStreamEvents,
  type NormalizedAzarkEvent,
} from "@/context/AzarkStreamContext";
import { AzarkLocaleProvider, useAzarkLocale } from "@/context/AzarkLocaleContext";
import { useApprovalInterceptor } from "@/app/hooks/useApprovalInterceptor";
import ApprovalInterceptorModal from "@/components/security/ApprovalInterceptorModal";
import ChatConsole from "@/components/chat/ChatConsole";
import OwnerLoginGate from "@/components/auth/OwnerLoginGate";
import TopNavBar from "@/components/shell/TopNavBar";
import GlobalSpotlight from "@/components/shell/GlobalSpotlight";
import { DirectionalTabPane, KeepAliveTabPane } from "@/components/shell/ViewTransitionStage";
import PrimarySidebar, {
  type PrimarySidebarItem,
  type PrimarySidebarTab,
} from "@/components/shell/PrimarySidebar";
import BottomDock from "@/components/shell/BottomDock";
import { fetchOverviewTelemetry, subscribeOverviewSnapshot } from "@/services/overviewApi";
import { HardwareMetrics } from "@/types/overview";
import { EmptyPlaceholder, StatusBadge } from "@/components/ui/primitives";
import { cn } from "@/lib/ui/cn";
import { SystemPulseTrigger } from "@/components/telemetry/SystemPulseMonitor";
import SkillsMcpWorkbench from "@/components/dag/SkillsMcpWorkbench";

const TabLoader = ({ label }: { label: string }) => (
  <div
    role="status"
    aria-live="polite"
    className="flex h-full min-h-[260px] w-full flex-col gap-4 p-5"
  >
    <div className="flex items-center justify-between">
      <div className="h-5 w-48 animate-pulse rounded-md bg-surface-elevated" />
      <span className="font-mono text-[11px] text-ink-muted">{label}</span>
    </div>
    <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4">
      {[1, 2, 3, 4].map((k) => (
        <div
          key={k}
          className="h-28 animate-pulse rounded-xl border border-border-subtle bg-surface"
        />
      ))}
    </div>
    <div className="min-h-[180px] flex-1 animate-pulse rounded-xl border border-border-subtle bg-surface" />
  </div>
);

const TaskGraphConsole = dynamic(() => import("@/components/dag/TaskGraphConsole"), {
  loading: () => <TabLoader label="Loading dependency graph..." />,
});
const SystemTopologyBlueprint = dynamic(
  () => import("@/components/dag/SystemTopologyBlueprint"),
  { loading: () => <TabLoader label="Loading topology blueprint..." /> }
);
const OverviewDashboard = dynamic(
  () => import("@/components/overview/OverviewDashboard"),
  { loading: () => <TabLoader label="Loading system overview..." /> }
);
const ModelsConsole = dynamic(() => import("@/components/models/ModelsConsole"), {
  loading: () => <TabLoader label="Loading models console..." />,
});
const AtlasConsole = dynamic(() => import("@/components/atlas/AtlasConsole"), {
  loading: () => <TabLoader label="Loading ATLAS tabular workspace..." />,
});
const ShellWorkbench = dynamic(() => import("@/components/shell/ShellWorkbench"), {
  ssr: false,
  loading: () => <TabLoader label="Loading AZARK Code..." />,
});
const CodebaseGraphView = dynamic(() => import("@/components/graph/CodebaseGraphView"), {
  ssr: false,
  loading: () => <TabLoader label="Loading codebase knowledge graph..." />,
});
const MemoryConsole = dynamic(() => import("@/components/memory/MemoryConsole"), {
  loading: () => <TabLoader label="Loading memory explorer..." />,
});
const SentinelConsole = dynamic(
  () => import("@/components/security/SentinelConsole"),
  { loading: () => <TabLoader label="Loading security center..." /> }
);
const AutonomousLabConsole = dynamic(
  () => import("@/components/autonomous/AutonomousLabConsole"),
  { loading: () => <TabLoader label="Loading Autonomous Sandbox Lab..." /> }
);
const ExplorerHub = dynamic(
  () => import("@/components/explorer/ExplorerHub"),
  { loading: () => <TabLoader label="Loading Explorer workspace..." /> }
);
const SystemPolicyHub = dynamic(
  () => import("@/components/system/SystemPolicyHub"),
  { loading: () => <TabLoader label="Loading System & Policy workspace..." /> }
);

type WorkspaceTab = PrimarySidebarTab;

const VALID_TABS: WorkspaceTab[] = ["OVERVIEW", "CHAT", "SHELL", "DAG", "GRAPH", "MODELS", "ATLAS", "MEMORY", "SECURITY"];

function parseTabParam(raw: string | null): WorkspaceTab {
  if (!raw) return "OVERVIEW";
  const upper = raw.toUpperCase() as WorkspaceTab;
  return VALID_TABS.includes(upper) ? upper : "OVERVIEW";
}

const EVENT_TEHRAN_TIME_FMT = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Tehran",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

const EVENT_TEHRAN_FULL_FMT = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Tehran",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

function formatEventTehranTime(rawTs: string, locale: string): { short: string; full: string } {
  const parsed = new Date(rawTs);
  if (Number.isNaN(parsed.getTime())) {
    const fallback = rawTs.includes("T") ? rawTs.split("T")[1].slice(0, 8) : rawTs;
    return { short: fallback, full: rawTs };
  }
  const formatted = EVENT_TEHRAN_FULL_FMT.format(parsed);
  return {
    short: EVENT_TEHRAN_TIME_FMT.format(parsed),
    full: locale === "fa"
      ? `${formatted} به‌وقت ایران (UTC: ${rawTs})`
      : `${formatted} IRST (UTC: ${rawTs})`,
  };
}

const LiveTehranClock = memo(function LiveTehranClock() {
  const [liveClock, setLiveClock] = useState<string>("");

  useEffect(() => {
    const formatter = new Intl.DateTimeFormat("en-GB", {
      timeZone: "Asia/Tehran",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    });
    const updateClock = () => {
      if (typeof document !== "undefined" && document.hidden) return;
      try {
        setLiveClock(formatter.format(new Date()));
      } catch {
        setLiveClock(new Date().toTimeString().slice(0, 8));
      }
    };
    updateClock();
    const id = setInterval(updateClock, 1000);
    return () => clearInterval(id);
  }, []);

  if (!liveClock) return null;
  return (
    <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded border border-border-subtle bg-surface-subtle text-ink-primary">
      <Clock className="h-3 w-3 text-cyan-accent" />
      <span>{liveClock}</span>
      <span className="text-[9px] text-ink-muted">IRST</span>
    </span>
  );
});

const EventBusCount = memo(function EventBusCount({ prefix = "" }: { prefix?: string }) {
  const { recentEvents } = useAzarkStreamEvents();
  return <>{prefix ? `${prefix} (${recentEvents.length})` : recentEvents.length}</>;
});

const EventRow = memo(function EventRow({
  ev,
  isCopied,
  onCopy,
}: {
  ev: NormalizedAzarkEvent;
  isCopied: boolean;
  onCopy: (ev: NormalizedAzarkEvent) => void;
}) {
  const { locale } = useAzarkLocale();
  const payloadPreview = useMemo(() => JSON.stringify(ev.payload), [ev.payload]);
  const eventTime = formatEventTehranTime(ev.timestamp, locale);

  return (
    <article className="azark-event-row">
      <div className="flex items-center justify-between gap-2">
        <StatusBadge tone="neutral" className="azark-event-type max-w-[190px] truncate">
          {ev.eventType}
        </StatusBadge>
        <div className="flex shrink-0 items-center gap-2 text-[10px] text-ink-muted">
          <time dateTime={ev.timestamp} title={eventTime.full}>
            {eventTime.short}
          </time>
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            onClick={() => onCopy(ev)}
            className="azark-eventbus-icon-button"
            aria-label={locale === "fa" ? "کپی JSON رویداد" : "Copy event JSON"}
            title={locale === "fa" ? "کپی JSON رویداد" : "Copy Event JSON"}
          >
            {isCopied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
          </Button>
        </div>
      </div>
      <pre className="azark-event-payload">{payloadPreview}</pre>
    </article>
  );
});

const EventBusInspectorContent = memo(function EventBusInspectorContent({
  isDrawer = false,
  onCloseDrawer,
}: {
  isDrawer?: boolean;
  onCloseDrawer?: () => void;
}) {
  const { locale } = useAzarkLocale();
  const { clearEvents } = useAzarkStreamControl();
  const { recentEvents } = useAzarkStreamEvents();
  const [eventSearch, setEventSearch] = useState("");
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const filteredEvents = useMemo(() => {
    const q = eventSearch.trim().toLowerCase();
    if (!q) return recentEvents;
    return recentEvents.filter(
      (ev) =>
        ev.eventType.toLowerCase().includes(q) ||
        JSON.stringify(ev.payload).toLowerCase().includes(q)
    );
  }, [recentEvents, eventSearch]);

  const handleCopy = useCallback((ev: NormalizedAzarkEvent) => {
    navigator.clipboard.writeText(JSON.stringify(ev, null, 2));
    setCopiedId(ev.id);
    setTimeout(() => setCopiedId((prev) => (prev === ev.id ? null : prev)), 1500);
  }, []);

  const closeBtnRef = React.useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (isDrawer) {
      closeBtnRef.current?.focus();
    }
  }, [isDrawer]);

  return (
    <>
      <div className="azark-eventbus-header flex items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3">
          <div className="azark-eventbus-mark">
            <Radio className="h-4 w-4" />
          </div>
          <div className="min-w-0">
            <p className="azark-eventbus-eyebrow">
              {locale === "fa" ? "جریان رویدادهای سیستم" : "SYSTEM EVENT STREAM"}
            </p>
            <h3 className="truncate text-sm font-semibold text-foreground">
              {locale === "fa" ? "بازرس عملیاتی" : "Operational Inspector"}
            </h3>
          </div>
          <StatusBadge tone="neutral" className="azark-eventbus-count">
            {filteredEvents.length}
          </StatusBadge>
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            onClick={clearEvents}
            aria-label={locale === "fa" ? "پاک‌کردن جریان رویدادها" : "Clear event stream"}
            title={locale === "fa" ? "پاک کردن رویدادها" : "Clear event stream"}
            className="azark-eventbus-clear focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
          >
            <Trash2 className="h-3.5 w-3.5" />
          </Button>
          {isDrawer && onCloseDrawer && (
            <Button
              ref={closeBtnRef}
              type="button"
              variant="ghost"
              size="icon-sm"
              onClick={onCloseDrawer}
              aria-label={locale === "fa" ? "بستن کشوی بازرس عملیاتی" : "Close Operational Inspector drawer"}
              className="azark-eventbus-icon-button size-9 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
            >
              <X className="h-4 w-4" />
            </Button>
          )}
        </div>
      </div>

      <div className="azark-eventbus-filter">
        <div className="relative">
          <Search className="pointer-events-none absolute start-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            type="text"
            aria-label={locale === "fa" ? "فیلتر جریان رویدادها" : "Filter event stream"}
            value={eventSearch}
            onChange={(e) => setEventSearch(e.target.value)}
            placeholder={locale === "fa" ? "جستجو در رویدادها..." : "Filter event stream..."}
            className="azark-eventbus-input ps-9"
          />
        </div>
      </div>

      <div
        dir="ltr"
        className="azark-eventbus-list flex-1 overflow-y-auto p-3 font-mono text-xs tabular-nums"
      >
        {filteredEvents.length === 0 ? (
          <EmptyPlaceholder
            icon={<Radio className="h-5 w-5" />}
            title={locale === "fa" ? "رویدادی یافت نشد" : "No matching events"}
            description={
              locale === "fa"
                ? "فیلتر را تغییر دهید یا منتظر رویداد جدید بمانید."
                : "Try another filter or wait for the next system event."
            }
            className="azark-eventbus-empty"
          />
        ) : (
          filteredEvents.map((ev) => (
            <EventRow
              key={ev.id}
              ev={ev}
              isCopied={copiedId === ev.id}
              onCopy={handleCopy}
            />
          ))
        )}
      </div>
    </>
  );
});

const TAB_HEADER_TEXT: Record<WorkspaceTab, { fa: string; en: string }> = {
  OVERVIEW: { fa: "نمای کلی سیستم", en: "OVERVIEW" },
  CHAT: { fa: "مرکز فرماندهی", en: "COMMAND CENTER" },
  SHELL: { fa: "AZARK Code", en: "AZARK CODE" },
  DAG: { fa: "توپولوژی وظایف", en: "TASK TOPOLOGY" },
  GRAPH: { fa: "کاوشگر کد و حافظه", en: "EXPLORER" },
  MODELS: { fa: "مدل‌ها و ارائه‌دهندگان", en: "MODELS & PROVIDERS" },
  ATLAS: { fa: "اطلس / هوش جدولی", en: "ATLAS / TABULAR ML" },
  MEMORY: { fa: "کاوشگر حافظه", en: "MEMORY EXPLORER" },
  SECURITY: { fa: "سیستم و حاکمیت", en: "SYSTEM & POLICY" },
};

function StudioWorkspace({ onLogout }: { onLogout: () => Promise<void> }) {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const { setOpenMobile } = useSidebar();
  const { locale, toggleLocale } = useAzarkLocale();

  // Stable control context: does NOT re-render workspace on every WebSocket frame
  const {
    status: streamStatus,
    rttMs,
    lastError: streamError,
    reconnectNow,
    subscribe,
  } = useAzarkStreamControl();

  const {
    pendingRequests,
    activeModalRequest,
    openRequestModal,
    dismissModal,
    handleDecision,
    isSubmitting: isApprovalSubmitting,
  } = useApprovalInterceptor();

  const [dagMode, setDagMode] = useState<"LIVE" | "BLUEPRINT" | "SKILLS_MCP">("LIVE");
  const [isApprovalMenuOpen, setIsApprovalMenuOpen] = useState(false);
  const [isDesktopInspectorOpen, setIsDesktopInspectorOpen] = useState(false);
  const [isWideViewport, setIsWideViewport] = useState(false);
  const [isMobileInspectorOpen, setIsMobileInspectorOpen] = useState(false);
  const [isQuickSwitcherOpen, setIsQuickSwitcherOpen] = useState(false);

  const [selectedRoute, setSelectedRoute] = useState("D2");
  const [gpuLeaseLocked, setGpuLeaseLocked] = useState(false);
  const [airllmShard, setAirllmShard] = useState(0);
  const [hostHardware, setHostHardware] = useState<HardwareMetrics | null>(null);
  const [telemetryUnavailable, setTelemetryUnavailable] = useState(false);

  const [nodeStates, setNodeStates] = useState<
    Record<string, { status: string; latencyMs: number | null }>
  >({});

  const activeTab = parseTabParam(searchParams.get("tab"));
  const [isShellDrawerOpen, setIsShellDrawerOpen] = useState(false);
  const [hasMountedShellDrawer, setHasMountedShellDrawer] = useState(false);

  // Consolidate legacy 9-tab routes into the 4 canonical workspaces
  const activeWorkspace: WorkspaceTab = useMemo(() => {
    if (activeTab === "SHELL") return "CHAT";
    if (activeTab === "DAG") return "OVERVIEW";
    if (activeTab === "MEMORY" || activeTab === "ATLAS") return "GRAPH";
    if (activeTab === "MODELS") return "SECURITY";
    return activeTab;
  }, [activeTab]);

  // Open the AZARK Code drawer automatically on legacy ?tab=SHELL deep links
  useEffect(() => {
    if (activeTab !== "SHELL") return;
    const timer = window.setTimeout(() => setIsShellDrawerOpen(true), 0);
    return () => window.clearTimeout(timer);
  }, [activeTab]);

  // Keyboard shortcut: Ctrl+` toggles the AZARK Code drawer; Escape closes it
  useEffect(() => {
    const onKeyDown = (ev: KeyboardEvent) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key === "`") {
        ev.preventDefault();
        setIsShellDrawerOpen((prev) => !prev);
      } else if (ev.key === "Escape" && isShellDrawerOpen) {
        setIsShellDrawerOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [isShellDrawerOpen]);

  const handleSelectTab = useCallback(
    (tab: WorkspaceTab) => {
      const params = new URLSearchParams(searchParams.toString());
      if (tab === "OVERVIEW") {
        params.delete("tab");
      } else {
        params.set("tab", tab.toLowerCase());
      }
      const query = params.toString();
      router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
      setOpenMobile(false);
    },
    [pathname, router, searchParams, setOpenMobile]
  );

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setIsApprovalMenuOpen(false);
        setOpenMobile(false);
        setIsMobileInspectorOpen(false);
        setIsQuickSwitcherOpen(false);
      }
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setIsQuickSwitcherOpen((open) => !open);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [setOpenMobile]);

  useEffect(() => {
    const mediaQuery = window.matchMedia("(min-width: 1280px)");
    const syncViewport = () => setIsWideViewport(mediaQuery.matches);
    syncViewport();
    mediaQuery.addEventListener("change", syncViewport);
    return () => mediaQuery.removeEventListener("change", syncViewport);
  }, []);

  const loadSidebarHardware = useCallback(async () => {
    try {
      const overview = await fetchOverviewTelemetry();
      setHostHardware(overview?.hardware || null);
      setTelemetryUnavailable(false);
    } catch {
      setTelemetryUnavailable(true);
    }
  }, []);

  // Keep browser tab title synchronized with active workspace & locale
  useEffect(() => {
    const heading = TAB_HEADER_TEXT[activeWorkspace] ?? TAB_HEADER_TEXT.OVERVIEW;
    const label = locale === "fa" ? heading.fa : heading.en;
    document.title = `AZARK OS — ${label}`;
  }, [activeWorkspace, locale]);

  // Lazy-mount AZARK Code once on first open, then preserve live session when drawer is closed
  useEffect(() => {
    if (!isShellDrawerOpen || hasMountedShellDrawer) return;
    const frame = window.requestAnimationFrame(() => setHasMountedShellDrawer(true));
    return () => window.cancelAnimationFrame(frame);
  }, [isShellDrawerOpen, hasMountedShellDrawer]);

  useEffect(() => {
    return subscribeOverviewSnapshot((envelope) => {
      setHostHardware(envelope.data?.hardware || null);
      setTelemetryUnavailable(false);
    });
  }, []);

  useEffect(() => {
    const initTimer = setTimeout(() => {
      void loadSidebarHardware();
    }, 0);
    const timer = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      void loadSidebarHardware();
    }, streamStatus === "CONNECTED" ? 60000 : 15000);
    return () => {
      clearTimeout(initTimer);
      clearInterval(timer);
    };
  }, [loadSidebarHardware, streamStatus]);

  useEffect(() => {
    return subscribe("*", (evt) => {
      const type = evt.eventType;
      const data = evt.payload;

      if (type === "governor.lease.acquired" || (type === "routing.completed" && data?.route === "D3")) {
        setGpuLeaseLocked(true);
        setAirllmShard(12);
      } else if (type === "inference.shard_progress") {
        setAirllmShard(typeof data?.shard === "number" ? data.shard : 34);
      } else if (type === "request.completed" || type === "request.failed") {
        setGpuLeaseLocked(false);
        setAirllmShard(0);
      }

      if (type === "request.received") {
        setNodeStates((p) => ({
          ...p,
          gateway: { status: "ACTIVE", latencyMs: 2 },
          event_bus: { status: "ACTIVE", latencyMs: 1 },
        }));
      } else if (type === "routing.completed") {
        const r = typeof data?.route === "string" ? data.route : "D2";
        setSelectedRoute(r);
        setNodeStates((p) => ({
          ...p,
          rahc_router: { status: "COMPLETED", latencyMs: 8 },
          [`route_${String(r).toLowerCase()}`]: { status: "ACTIVE", latencyMs: null },
        }));
      } else if (type === "request.completed") {
        setNodeStates((p) => ({
          ...p,
          gateway: { status: "COMPLETED", latencyMs: 2 },
          hermes_core: { status: "COMPLETED", latencyMs: 12 },
          rahc_router: { status: "COMPLETED", latencyMs: 8 },
          component_apps: { status: "COMPLETED", latencyMs: 5 },
        }));
      }
    });
  }, [subscribe]);

  const ramUsedGb =
    typeof hostHardware?.ram_used_mb === "number"
      ? (hostHardware.ram_used_mb / 1024).toFixed(1)
      : null;
  const ramTotalGb =
    typeof hostHardware?.ram_total_mb === "number"
      ? (hostHardware.ram_total_mb / 1024).toFixed(1)
      : null;
  const ramPercent =
    typeof hostHardware?.ram_percent === "number" ? hostHardware.ram_percent : null;

  const navItems = useMemo<PrimarySidebarItem[]>(
    () => [
            {
        id: "CHAT",
        section: "OPERATIONS",
        label: locale === "fa" ? "مرکز فرماندهی" : "Command Center",
        shortLabel: locale === "fa" ? "فرماندهی" : "Command",
        icon: <MessageSquare className="h-4 w-4 shrink-0" />,
        badge: <StatusBadge tone="neutral" className="azark-sidebar-badge">{locale === "fa" ? "روزانه" : "DAILY"}</StatusBadge>,
      },
      {
        id: "OVERVIEW",
        section: "OPERATIONS",
        label: locale === "fa" ? "نمای کلی" : "Overview",
        shortLabel: locale === "fa" ? "نمای کلی" : "Overview",
        icon: <Activity className="h-4 w-4 shrink-0" />,
        badge: <StatusBadge tone="neutral" className="azark-sidebar-badge">{locale === "fa" ? "خانه" : "HOME"}</StatusBadge>,
      },
      {
        id: "GRAPH",
        section: "INTELLIGENCE",
        label: locale === "fa" ? "کاوشگر کد و حافظه" : "Explorer",
        shortLabel: locale === "fa" ? "کاوشگر" : "Explorer",
        icon: <Network className="h-4 w-4 shrink-0" />,
        badge: <StatusBadge tone="neutral" className="azark-sidebar-badge">{locale === "fa" ? "گراف" : "GRAPH"}</StatusBadge>,
      },
      {
        id: "SECURITY",
        section: "GOVERNANCE",
        label: locale === "fa" ? "سیستم و حاکمیت" : "System & Policy",
        shortLabel: locale === "fa" ? "سیستم" : "System",
        icon: <ShieldCheck className="h-4 w-4 shrink-0" />,
        badge:
          pendingRequests.length > 0 ? (
            <StatusBadge tone="neutral" className="azark-sidebar-badge azark-sidebar-badge-alert">
              {pendingRequests.length}
            </StatusBadge>
          ) : (
            <StatusBadge tone="neutral" className="azark-sidebar-badge">{locale === "fa" ? "حفاظت" : "GUARD"}</StatusBadge>
          ),
      },
    ],
    [locale, pendingRequests.length]
  );

  const closeMobileInspector = useCallback(() => setIsMobileInspectorOpen(false), []);

  return (
    <>
      <PrimarySidebar
      items={navItems}
      activeId={activeWorkspace}
      ramUsedGb={ramUsedGb}
      ramTotalGb={ramTotalGb}
      ramPercent={ramPercent}
      telemetryUnavailable={telemetryUnavailable}
      gpuLeaseLocked={gpuLeaseLocked}
      airllmShard={airllmShard}
      onSelect={handleSelectTab}
    />
    <div className="azark-shell flex h-svh min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-canvas text-foreground">
        <TopNavBar
          activeTitle={locale === "fa" ? TAB_HEADER_TEXT[activeWorkspace].fa : TAB_HEADER_TEXT[activeWorkspace].en}
          locale={locale}
          streamStatus={streamStatus}
          rttMs={rttMs}
          streamError={streamError}
          pendingRequests={pendingRequests}
          isDesktopInspectorOpen={isDesktopInspectorOpen}
          busCountDesktop={<EventBusCount prefix={locale === "fa" ? "رویدادها" : "Events"} />}
          busCountMobile={<EventBusCount />}
          onOpenQuickSwitcher={() => setIsQuickSwitcherOpen(true)}
          onOpenApprovalRequest={openRequestModal}
          onReconnectWs={reconnectNow}
          onToggleDesktopInspector={() => setIsDesktopInspectorOpen((prev) => !prev)}
          onOpenMobileInspector={() => setIsMobileInspectorOpen(true)}
          onToggleLocale={toggleLocale}
          onLogout={onLogout}
        />
        <Group
          orientation="horizontal"
          resizeTargetMinimumSize={{ coarse: 32, fine: 16 }}
          className="flex min-h-0 min-w-0 flex-1"
        >
          <Panel id="central-workspace" defaultSize="74%" minSize="52%" className="min-w-0 overflow-hidden">
            <div className="@container/workspace flex h-full min-w-0 flex-col overflow-hidden bg-canvas">
              <KeepAliveTabPane active={activeWorkspace === "CHAT"} activeTab={activeWorkspace}>
                <div className="relative flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
                  <ChatConsole />
                  {/* Quick toggle pill for the AZARK Code drawer (Ctrl+`) on larger screens; mobile uses BottomDock */}
                  <button
                    type="button"
                    onClick={() => setIsShellDrawerOpen((prev) => !prev)}
                    title={locale === "fa" ? "AZARK Code — باز کردن ترمینال (Ctrl+`)" : "Toggle AZARK Code terminal (Ctrl+`)"}
                    className={cn(
                      "hidden sm:inline-flex absolute bottom-3 start-3 z-30 h-8 items-center gap-1.5 rounded-full border px-3 font-mono text-[11px] backdrop-blur-md transition-colors cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
                      isShellDrawerOpen
                        ? "border-primary/60 bg-primary/15 text-primary"
                        : "border-border-subtle bg-surface/90 text-muted-foreground hover:border-primary/50 hover:text-foreground"
                    )}
                  >
                    <Terminal className="h-3.5 w-3.5 text-primary" />
                    <span>AZARK Code</span>
                    <kbd className="rounded border border-border-subtle bg-surface-elevated px-1 py-0.5 text-[9px] text-muted-foreground">
                      Ctrl+`
                    </kbd>
                  </button>
                </div>
              </KeepAliveTabPane>

              {activeWorkspace !== "CHAT" && (
                <DirectionalTabPane activeTab={activeWorkspace}>
                  {activeWorkspace === "OVERVIEW" && (
                    <AutonomousLabConsole
                      initialView={activeTab === "DAG" ? "topology" : "overview"}
                      overviewSlot={
                        <OverviewDashboard
                          onNavigateTab={handleSelectTab}
                          pendingApprovalCount={pendingRequests.length}
                          onOpenApprovalRequest={openRequestModal}
                        />
                      }
                      topologySlot={
                        <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
                          <div className="flex items-center justify-between gap-2 border-b border-border-subtle bg-surface px-4 py-2">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <button
                                type="button"
                                onClick={() => setDagMode("LIVE")}
                                className={cn(
                                  "rounded-lg border px-2.5 py-1 font-mono text-[11px] transition-colors cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
                                  dagMode === "LIVE"
                                    ? "border-primary/45 bg-primary/12 text-primary"
                                    : "border-transparent text-muted-foreground hover:bg-surface-elevated hover:text-foreground"
                                )}
                              >
                                {locale === "fa" ? "گراف اجرای زنده" : "Live Execution Graph"}
                              </button>
                              <button
                                type="button"
                                onClick={() => setDagMode("BLUEPRINT")}
                                className={cn(
                                  "rounded-lg border px-2.5 py-1 font-mono text-[11px] transition-colors cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
                                  dagMode === "BLUEPRINT"
                                    ? "border-primary/45 bg-primary/12 text-primary"
                                    : "border-transparent text-muted-foreground hover:bg-surface-elevated hover:text-foreground"
                                )}
                              >
                                {locale === "fa" ? "نقشه توپولوژی سیستم" : "System Topology Blueprint"}
                              </button>
                              <button
                                type="button"
                                onClick={() => setDagMode("SKILLS_MCP")}
                                className={cn(
                                  "rounded-lg border px-2.5 py-1 font-mono text-[11px] transition-colors cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
                                  dagMode === "SKILLS_MCP"
                                    ? "border-primary/45 bg-primary/12 text-primary"
                                    : "border-transparent text-muted-foreground hover:bg-surface-elevated hover:text-foreground"
                                )}
                              >
                                {locale === "fa" ? "مهارت‌ها و MCP" : "Skills & MCP Engine"}
                              </button>
                            </div>
                          </div>
                          {dagMode === "LIVE" ? (
                            <div className="min-h-0 flex-1 overflow-hidden">
                              <TaskGraphConsole />
                            </div>
                          ) : dagMode === "SKILLS_MCP" ? (
                            <div className="min-h-0 flex-1 overflow-hidden">
                              <SkillsMcpWorkbench />
                            </div>
                          ) : (
                            <SystemTopologyBlueprint selectedRoute={selectedRoute} nodeStates={nodeStates} />
                          )}
                        </div>
                      }
                    />
                  )}

                  {activeWorkspace === "GRAPH" && (
                    <ExplorerHub
                      initialView={
                        activeTab === "MEMORY" ? "memory" : activeTab === "ATLAS" ? "atlas" : "graph"
                      }
                      graphSlot={<CodebaseGraphView />}
                      memorySlot={<MemoryConsole />}
                      atlasSlot={<AtlasConsole onOpenApprovalModal={openRequestModal} />}
                    />
                  )}

                  {activeWorkspace === "SECURITY" && (
                    <SystemPolicyHub
                      initialView={activeTab === "MODELS" ? "models" : "security"}
                      pendingApprovalCount={pendingRequests.length}
                      securitySlot={<SentinelConsole />}
                      modelsSlot={<ModelsConsole />}
                    />
                  )}
                </DirectionalTabPane>
              )}
            </div>
          </Panel>

          {isDesktopInspectorOpen && isWideViewport && (
            <Separator className="azark-panel-separator" aria-label={locale === "fa" ? "تغییر اندازه پنل رویدادها" : "Resize EventBus panel"} />
          )}

          {isDesktopInspectorOpen && isWideViewport && (
            <Panel id="eventbus-inspector" defaultSize="26%" minSize="18%" maxSize="38%" className="min-w-0">
              <aside
                aria-label={locale === "fa" ? "جریان رویدادهای سیستم / بازرس عملیاتی" : "System Event Stream / Operational Inspector"}
                className="azark-eventbus-panel flex h-full min-w-0 flex-col overflow-hidden border-s border-border-subtle"
              >
                <EventBusInspectorContent />
              </aside>
            </Panel>
          )}
        </Group>

        <BottomDock
          activeTab={activeTab}
          isShellDrawerOpen={isShellDrawerOpen}
          onSelectTab={handleSelectTab}
          onToggleAzarkCode={() => setIsShellDrawerOpen((prev) => !prev)}
          locale={locale}
          pendingApprovalCount={pendingRequests.length}
        />
            </div>

      {isMobileInspectorOpen && (
        <div className="fixed inset-0 z-50 xl:hidden flex justify-end">
          <div
            className="fixed inset-0 bg-[var(--az-overlay-bg)] backdrop-blur-[1px]"
            onClick={closeMobileInspector}
            aria-hidden="true"
          />
          <aside
            role="dialog"
            aria-modal="true"
            aria-label={locale === "fa" ? "جریان رویدادهای سیستم — بازرس عملیاتی" : "System Event Stream — Operational Inspector"}
            className="azark-eventbus-panel relative z-10 w-80 max-w-[90vw] h-full border-s border-border-strong flex flex-col overflow-hidden shadow-[var(--az-shadow-dialog)]"
          >
            <EventBusInspectorContent isDrawer onCloseDrawer={closeMobileInspector} />
          </aside>
        </div>
      )}
      {hasMountedShellDrawer && (
        <div
          aria-hidden={!isShellDrawerOpen}
          className={cn(
            "fixed inset-0 z-40 flex justify-end transition-opacity duration-150",
            isShellDrawerOpen ? "opacity-100 pointer-events-auto" : "opacity-0 pointer-events-none invisible"
          )}
        >
          <div
            className="fixed inset-0 bg-[var(--az-overlay-bg)] backdrop-blur-[1px]"
            onClick={() => setIsShellDrawerOpen(false)}
            aria-hidden="true"
          />
          <section
            role="dialog"
            aria-modal={isShellDrawerOpen}
            aria-label="AZARK Code"
            className="relative z-10 flex h-full w-[min(94vw,1080px)] flex-col overflow-hidden border-s border-border-strong bg-surface shadow-[var(--az-shadow-dialog)]"
          >
            <div className="flex shrink-0 items-center justify-between border-b border-border-subtle bg-surface px-4 py-2 font-mono text-xs text-foreground">
              <div className="flex items-center gap-2 text-foreground">
                <Terminal className="h-3.5 w-3.5 text-primary" />
                <span className="font-semibold">AZARK Code</span>
                <kbd className="hidden rounded border border-border-subtle bg-surface-elevated px-1 py-0.5 text-[9px] text-muted-foreground sm:inline">
                  Ctrl+`
                </kbd>
              </div>
              <button
                type="button"
                onClick={() => setIsShellDrawerOpen(false)}
                aria-label={locale === "fa" ? "بستن AZARK Code" : "Close AZARK Code"}
                className="inline-flex h-8 items-center gap-1 rounded-md border border-border-subtle bg-surface-elevated px-2.5 text-[11px] text-foreground hover:border-primary/50 hover:text-primary cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              >
                <X className="h-3.5 w-3.5" />
                <span>Esc</span>
              </button>
            </div>
            <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
              <ShellWorkbench isVisible={isShellDrawerOpen} />
            </div>
          </section>
        </div>
      )}

      <GlobalSpotlight
        open={isQuickSwitcherOpen}
        onOpenChange={setIsQuickSwitcherOpen}
        locale={locale}
        activeTab={activeWorkspace}
        navItems={navItems}
        onSelectTab={handleSelectTab}
        onToggleLocale={toggleLocale}
        onToggleInspector={() => setIsDesktopInspectorOpen((prev) => !prev)}
        onReconnectWs={reconnectNow}
        onToggleAzarkCode={() => setIsShellDrawerOpen((prev) => !prev)}
      />

      <ApprovalInterceptorModal
        request={activeModalRequest}
        onDecision={handleDecision}
        onDismiss={dismissModal}
        isSubmitting={isApprovalSubmitting}
      />
    </>
  );
}

export default function AppShell9Studio() {
  return (
    <OwnerLoginGate>
      {(onLogout) => (
        <AzarkLocaleProvider>
          <AzarkStreamProvider>
            <TooltipProvider>
              <SidebarProvider
                defaultOpen
                className="azark-shell h-dvh min-h-0 overflow-hidden"
                style={{ "--sidebar-width": "248px", "--sidebar-width-icon": "68px" } as React.CSSProperties}
              >
                <Suspense
                  fallback={
                    <div className="flex h-screen w-screen items-center justify-center font-mono text-xs text-ink-secondary">
                      Initializing AZARK Studio Shell...
                    </div>
                  }
                >
                  <StudioWorkspace onLogout={onLogout} />
                </Suspense>
              </SidebarProvider>
            </TooltipProvider>
          </AzarkStreamProvider>
        </AzarkLocaleProvider>
      )}
    </OwnerLoginGate>
  );
}
