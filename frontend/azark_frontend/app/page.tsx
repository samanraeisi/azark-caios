"use client";

import React, { useState, useEffect, useMemo, useCallback, memo, Suspense } from "react";
import dynamic from "next/dynamic";
import { useRouter, useSearchParams, usePathname } from "next/navigation";
import { Group, Panel, Separator } from "react-resizable-panels";
import {
  SidebarProvider,
  useSidebar,
} from "@/components/ui/sidebar";
import { TooltipProvider } from "@/components/ui/tooltip";
import {
  BookOpen,
  Brain,
  Cpu,
  HardDrive,
  Network,
  ShieldCheck,
  MessageSquare,
  Activity,
  Table2,
  X,
  Terminal,
} from "lucide-react";
import {
  AzarkStreamProvider,
  useAzarkStreamControl,
  useAzarkStreamEvents,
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
import OperationalInspector from "@/components/inspector/OperationalInspector";
import { fetchOverviewTelemetry, subscribeOverviewSnapshot } from "@/services/overviewApi";
import { HardwareMetrics } from "@/types/overview";
import { StatusBadge } from "@/components/ui/primitives";
import { cn } from "@/lib/ui/cn";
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
const VaultConsole = dynamic(() => import("@/components/vault/VaultConsole"), {
  ssr: false,
  loading: () => <TabLoader label="Loading Knowledge Vault..." />,
});
const KnowledgeSourcesConsole = dynamic(
  () => import("@/components/explorer/KnowledgeSourcesConsole"),
  { loading: () => <TabLoader label="Loading Offline Sources..." /> }
);
const CodeSynapseWorkspace = dynamic(
  () => import("@/components/graph/CodeSynapseWorkspace"),
  {
    ssr: false,
    loading: () => <TabLoader label="Code Synapse is in standby..." />,
  }
);
const ShellWorkbench = dynamic(() => import("@/components/shell/ShellWorkbench"), {
  ssr: false,
  loading: () => <TabLoader label="Loading AZARK Code..." />,
});
const MemoryConsole = dynamic(() => import("@/components/memory/MemoryConsole"), {
  loading: () => <TabLoader label="Loading memory explorer..." />,
});
const CognitiveEngineConsole = dynamic(
  () => import("@/components/cognitive/CognitiveEngineConsole"),
  { loading: () => <TabLoader label="Loading Cognitive Engine..." /> }
);
const SentinelConsole = dynamic(
  () => import("@/components/security/SentinelConsole"),
  { loading: () => <TabLoader label="Loading security center..." /> }
);
const AutonomousLabConsole = dynamic(
  () => import("@/components/autonomous/AutonomousLabConsole"),
  { loading: () => <TabLoader label="Loading Autonomous Sandbox Lab..." /> }
);
const SystemPolicyHub = dynamic(
  () => import("@/components/system/SystemPolicyHub"),
  { loading: () => <TabLoader label="Loading System & Policy workspace..." /> }
);

type WorkspaceTab = PrimarySidebarTab;

const VALID_TABS: WorkspaceTab[] = [
  "OVERVIEW",
  "CHAT",
  "SHELL",
  "DAG",
  "GRAPH",
  "MODELS",
  "ATLAS",
  "MEMORY",
  "SECURITY",
  "CODE_SYNAPSE",
  "COGNITIVE_ENGINE",
  "VAULT",
  "OFFLINE_SOURCES",
];

function parseTabParam(raw: string | null): WorkspaceTab {
  if (!raw) return "OVERVIEW";
  const upper = raw.replace(/-/g, "_").toUpperCase() as WorkspaceTab;
  return VALID_TABS.includes(upper) ? upper : "OVERVIEW";
}

const EventBusCount = memo(function EventBusCount({ prefix = "" }: { prefix?: string }) {
  const { recentEvents } = useAzarkStreamEvents();
  return <>{prefix ? `${prefix} (${recentEvents.length})` : recentEvents.length}</>;
});

const TAB_HEADER_TEXT: Record<WorkspaceTab, { fa: string; en: string }> = {
  OVERVIEW: { fa: "نمای کلی سیستم", en: "OVERVIEW" },
  CHAT: { fa: "مرکز فرماندهی", en: "COMMAND CENTER" },
  SHELL: { fa: "AZARK Code", en: "AZARK CODE" },
  DAG: { fa: "توپولوژی وظایف", en: "TASK TOPOLOGY" },
  GRAPH: { fa: "شبکه عصبی کد", en: "CODE SYNAPSE" },
  MODELS: { fa: "مدل‌ها و ارائه‌دهندگان", en: "MODELS & PROVIDERS" },
  ATLAS: { fa: "اطلس / هوش جدولی", en: "ATLAS / TABULAR ML" },
  MEMORY: { fa: "حافظه و زمینه", en: "MEMORY & CONTEXT" },
  SECURITY: { fa: "سیستم و حاکمیت", en: "SYSTEM & POLICY" },
  CODE_SYNAPSE: { fa: "شبکه عصبی کد", en: "CODE SYNAPSE" },
  COGNITIVE_ENGINE: { fa: "موتور شناختی", en: "COGNITIVE ENGINE" },
  VAULT: { fa: "خزانه دانش", en: "KNOWLEDGE VAULT" },
  OFFLINE_SOURCES: { fa: "منابع آفلاین", en: "OFFLINE SOURCES" },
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
    traceId: streamTraceId,
    rttMs,
    lastError: streamError,
    reconnectNow,
    subscribe,
  } = useAzarkStreamControl();
  const { recentEvents } = useAzarkStreamEvents();

  const {
    pendingRequests,
    activeModalRequest,
    openRequestModal,
    dismissModal,
    handleDecision,
    isSubmitting: isApprovalSubmitting,
  } = useApprovalInterceptor();

  const [dagMode, setDagMode] = useState<"LIVE" | "BLUEPRINT" | "SKILLS_MCP">("LIVE");
  const [isDesktopInspectorOpen, setIsDesktopInspectorOpen] = useState(false);
  const [isWideViewport, setIsWideViewport] = useState(false);
  const [isBelowInspectorComfortWidth, setIsBelowInspectorComfortWidth] = useState(false);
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

  // Keep legacy URLs mapped to their flattened workspace destinations.
  const activeWorkspace: WorkspaceTab = useMemo(() => {
    if (activeTab === "SHELL") return "CHAT";
    if (activeTab === "DAG") return "OVERVIEW";
    if (activeTab === "GRAPH") return "CODE_SYNAPSE";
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
        params.set("tab", tab.toLowerCase().replace(/_/g, "-"));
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
    const wideViewport = window.matchMedia("(min-width: 1280px)");
    const compactInspector = window.matchMedia("(max-width: 1439px)");
    const syncViewport = () => {
      setIsWideViewport(wideViewport.matches);
      setIsBelowInspectorComfortWidth(compactInspector.matches);
    };
    syncViewport();
    wideViewport.addEventListener("change", syncViewport);
    compactInspector.addEventListener("change", syncViewport);
    return () => {
      wideViewport.removeEventListener("change", syncViewport);
      compactInspector.removeEventListener("change", syncViewport);
    };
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
        id: "CODE_SYNAPSE",
        section: "INTELLIGENCE",
        label: locale === "fa" ? "شبکه عصبی کد" : "Code Synapse",
        shortLabel: locale === "fa" ? "شبکه کد" : "Code Synapse",
        icon: <Network className="h-4 w-4 shrink-0" />,
        badge: <StatusBadge tone="neutral" className="azark-sidebar-badge">{locale === "fa" ? "کد" : "CODE"}</StatusBadge>,
      },
      {
        id: "MEMORY",
        section: "INTELLIGENCE",
        label: locale === "fa" ? "حافظه و زمینه" : "Memory & Context",
        shortLabel: locale === "fa" ? "حافظه" : "Memory",
        icon: <Brain className="h-4 w-4 shrink-0" />,
        badge: <StatusBadge tone="neutral" className="azark-sidebar-badge">{locale === "fa" ? "زمینه" : "MEMORY"}</StatusBadge>,
      },
      {
        id: "COGNITIVE_ENGINE",
        section: "INTELLIGENCE",
        label: locale === "fa" ? "موتور شناختی" : "Cognitive Engine",
        shortLabel: locale === "fa" ? "شناختی" : "Cognitive",
        icon: <Cpu className="h-4 w-4 shrink-0" />,
        badge: <StatusBadge tone="neutral" className="azark-sidebar-badge">{locale === "fa" ? "شناختی" : "COGD"}</StatusBadge>,
      },
      {
        id: "VAULT",
        section: "INTELLIGENCE",
        label: locale === "fa" ? "خزانه دانش" : "Knowledge Vault",
        shortLabel: locale === "fa" ? "خزانه" : "Vault",
        icon: <BookOpen className="h-4 w-4 shrink-0" />,
        badge: <StatusBadge tone="neutral" className="azark-sidebar-badge">{locale === "fa" ? "یادداشت" : "NOTES"}</StatusBadge>,
      },
      {
        id: "ATLAS",
        section: "INTELLIGENCE",
        label: locale === "fa" ? "اطلس داده" : "Atlas Data",
        shortLabel: locale === "fa" ? "اطلس" : "Atlas",
        icon: <Table2 className="h-4 w-4 shrink-0" />,
        badge: <StatusBadge tone="neutral" className="azark-sidebar-badge">{locale === "fa" ? "داده" : "DATA"}</StatusBadge>,
      },
      {
        id: "OFFLINE_SOURCES",
        section: "INTELLIGENCE",
        label: locale === "fa" ? "منابع آفلاین" : "Offline Sources",
        shortLabel: locale === "fa" ? "منابع" : "Sources",
        icon: <HardDrive className="h-4 w-4 shrink-0" />,
        badge: <StatusBadge tone="neutral" className="azark-sidebar-badge">{locale === "fa" ? "آفلاین" : "OFFLINE"}</StatusBadge>,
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
                  <ChatConsole
                    inspectorOpenInCompactLayout={
                      isBelowInspectorComfortWidth &&
                      (isDesktopInspectorOpen || isMobileInspectorOpen)
                    }
                    onCloseOperationalInspector={() => {
                      setIsDesktopInspectorOpen(false);
                      setIsMobileInspectorOpen(false);
                    }}
                  />
                  {/* Quick toggle pill for the AZARK Code drawer (Ctrl+`) on larger screens; mobile uses BottomDock */}
                  <button
                    type="button"
                    onClick={() => setIsShellDrawerOpen((prev) => !prev)}
                    aria-label="Toggle AZARK Code terminal (Ctrl+backtick)"
                    title={locale === "fa" ? "AZARK Code — باز کردن ترمینال (Ctrl+`)" : "Toggle AZARK Code terminal (Ctrl+`)"}
                    className={cn(
                      "hidden sm:inline-flex absolute bottom-3 start-3 z-30 h-8 min-w-8 items-center justify-center gap-1.5 rounded-full border px-0 font-mono text-[11px] backdrop-blur-md transition-colors cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary xl:w-auto xl:justify-start xl:px-3",
                      isShellDrawerOpen
                        ? "border-primary/60 bg-primary/15 text-primary"
                        : "border-border-subtle bg-surface/90 text-muted-foreground hover:border-primary/50 hover:text-foreground"
                    )}
                  >
                    <Terminal className="h-3.5 w-3.5 text-primary" />
                    <span className="sr-only xl:not-sr-only">AZARK Code</span>
                    <kbd className="hidden rounded border border-border-subtle bg-surface-elevated px-1 py-0.5 text-[9px] text-muted-foreground xl:inline">
                      Ctrl+`
                    </kbd>
                  </button>
                </div>
              </KeepAliveTabPane>

              {activeWorkspace === "CODE_SYNAPSE" ? (
                <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
                  <CodeSynapseWorkspace />
                </div>
              ) : activeWorkspace !== "CHAT" && (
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

                  {activeWorkspace === "MEMORY" && <MemoryConsole />}

                  {activeWorkspace === "COGNITIVE_ENGINE" && <CognitiveEngineConsole />}

                  {activeWorkspace === "VAULT" && <VaultConsole />}

                  {activeWorkspace === "ATLAS" && (
                    <AtlasConsole onOpenApprovalModal={openRequestModal} />
                  )}

                  {activeWorkspace === "OFFLINE_SOURCES" && <KnowledgeSourcesConsole />}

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
                <OperationalInspector
                  events={recentEvents}
                  workspace={{
                    id: activeWorkspace,
                    name: locale === "fa" ? TAB_HEADER_TEXT[activeWorkspace].fa : TAB_HEADER_TEXT[activeWorkspace].en,
                  }}
                  connection={{
                    status: streamStatus,
                    rttMs,
                    lastError: streamError,
                    traceId: streamTraceId,
                  }}
                  locale={locale}
                />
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
            <OperationalInspector
              events={recentEvents}
              workspace={{
                id: activeWorkspace,
                name: locale === "fa" ? TAB_HEADER_TEXT[activeWorkspace].fa : TAB_HEADER_TEXT[activeWorkspace].en,
              }}
              connection={{
                status: streamStatus,
                rttMs,
                lastError: streamError,
                traceId: streamTraceId,
              }}
              locale={locale}
              isDrawer
              onCloseDrawer={closeMobileInspector}
            />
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
