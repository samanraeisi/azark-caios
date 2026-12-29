"use client";

import { toast } from "sonner";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { Group, Panel, Separator } from "react-resizable-panels";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import "@xterm/xterm/css/xterm.css";
import {
  Terminal as TerminalIcon,
  Play,
  Square,
  RefreshCw,
  Trash2,
  Maximize2,
  PanelRightClose,
  PanelRightOpen,
  Cpu,
  FolderOpen,
  Plug,
  ChevronDown,
  ChevronRight,
  Activity,
} from "lucide-react";
import {
  createShellSession,
  fetchShellSessions,
  fetchShellStatus,
  requestShellWsHandshake,
  terminateShellSession,
} from "@/services/shellApi";
import type { ShellSessionInfo, ShellStatusResponse } from "@/types/shell";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { useTheme } from "@/components/theme/ThemeProvider";
import { ActionButton, InlineAlert, StatusBadge } from "@/components/ui/primitives";
import { cn } from "@/lib/ui/cn";

type PtyConnectionState = "IDLE" | "CONNECTING" | "CONNECTED" | "DISCONNECTED";

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function getTerminalTheme(resolvedTheme: "dark" | "light") {
  if (resolvedTheme === "light") {
    return {
      background: "#FFFFFF",
      foreground: "#14221B",
      cursor: "#076E61",
      selectionBackground: "rgba(7, 110, 97, 0.20)",
      black: "#405248",
      red: "#B91C1C",
      green: "#087F70",
      yellow: "#924E00",
      blue: "#0369A1",
      magenta: "#6D28D9",
      cyan: "#087F70",
      white: "#405248",
      brightBlack: "#708277",
      brightRed: "#DC2626",
      brightGreen: "#059669",
      brightYellow: "#A16207",
      brightBlue: "#0284C7",
      brightMagenta: "#7C3AED",
      brightCyan: "#0891B2",
      brightWhite: "#14221B",
    };
  }

  return {
    background: "#0A0A0C",
    foreground: "#EDEDEF",
    cursor: "#34D399",
    selectionBackground: "rgba(34, 211, 238, 0.25)",
    black: "#121214",
    red: "#FB7185",
    green: "#34D399",
    yellow: "#FBBF24",
    blue: "#67E8F9",
    magenta: "#C4B5FD",
    cyan: "#67E8F9",
    white: "#EDEDEF",
    brightBlack: "#69697E",
    brightRed: "#FDA4AF",
    brightGreen: "#6EE7B7",
    brightYellow: "#FDE68A",
    brightBlue: "#A5F3FC",
    brightMagenta: "#DDD6FE",
    brightCyan: "#A5F3FC",
    brightWhite: "#FFFFFF",
  };
}

export default function ShellWorkbench({ isVisible = true }: { isVisible?: boolean }) {
  const { locale } = useAzarkLocale();
  const { resolvedTheme } = useTheme();
  const isFa = locale === "fa";

  const [statusData, setStatusData] = useState<ShellStatusResponse | null>(null);
  const [sessions, setSessions] = useState<ShellSessionInfo[]>([]);
  const [inspectorOpen, setInspectorOpen] = useState(true);
  const [mcpExpanded, setMcpExpanded] = useState(false);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [wsState, setWsState] = useState<PtyConnectionState>("IDLE");
  const [modelId, setModelId] = useState<string>("azark-auto");
  const [projectDir, setProjectDir] = useState<string>("");
  const [isLaunching, setIsLaunching] = useState<boolean>(false);
  const [busyTerminateId, setBusyTerminateId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const termContainerRef = useRef<HTMLDivElement | null>(null);
  const termRef = useRef<Terminal | null>(null);
  const fitAddonRef = useRef<FitAddon | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const mountedRef = useRef<boolean>(true);
  const autoAttachedRef = useRef<boolean>(false);
  const resolvedThemeRef = useRef<"dark" | "light">(resolvedTheme);

  const activeSession = sessions.find((s) => s.session_id === activeSessionId) || null;
  const connectionStateLabel = isFa
    ? ({ IDLE: "بی‌کار", CONNECTING: "در حال اتصال", CONNECTED: "متصل", DISCONNECTED: "قطع‌شده" } as const)[wsState]
    : wsState;

  const refreshData = useCallback(async () => {
    try {
      const [st, list] = await Promise.all([fetchShellStatus(), fetchShellSessions()]);
      if (!mountedRef.current) return;
      setStatusData(st);
      setSessions(list);
      setProjectDir((prev) => (prev ? prev : st.default_workspace || ""));
      setError(null);
    } catch (err: unknown) {
      if (!mountedRef.current) return;
      setError(err instanceof Error ? err.message : "Failed to query AZARK Code backend.");
    }
  }, []);

  const sendResize = useCallback(() => {
    const term = termRef.current;
    const fit = fitAddonRef.current;
    if (!term || !fit) return;
    try {
      fit.fit();
    } catch {
      // Ignore fit calls while panel is collapsed
    }
    const cols = term.cols;
    const rows = term.rows;
    // Never forward an uninitialized/invalid size: the PTY would clamp to a
    // wrong winsize and clip the bottom prompt line.
    if (!Number.isFinite(cols) || !Number.isFinite(rows) || cols < 2 || rows < 2) return;
    if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      wsRef.current.send(
        JSON.stringify({
          type: "resize",
          cols,
          rows,
        })
      );
    }
  }, []);

  // Double-rAF refit: runs after layout + the drawer open transition settle,
  // so FitAddon measures the final host box instead of a mid-animation one.
  const scheduleSendResize = useCallback(() => {
    requestAnimationFrame(() => {
      requestAnimationFrame(() => sendResize());
    });
  }, [sendResize]);

  const detachSocket = useCallback(() => {
    if (wsRef.current) {
      try {
        wsRef.current.onclose = null;
        wsRef.current.onerror = null;
        wsRef.current.onmessage = null;
        wsRef.current.close();
      } catch {
        // Ignore close errors
      }
      wsRef.current = null;
    }
  }, []);

  const attachToSession = useCallback(
    async (sessionId: string) => {
      detachSocket();
      setActiveSessionId(sessionId);
      try {
        window.sessionStorage.setItem("azark.shell.lastSessionId", sessionId);
      } catch {
        // Ignore storage errors in restricted contexts
      }
      setWsState("CONNECTING");
      setError(null);

      const term = termRef.current;
      if (term) term.reset();

      try {
        const handshake = await requestShellWsHandshake(sessionId);
        if (!mountedRef.current) return;

        const socket = new WebSocket(handshake.wsUrl);
        wsRef.current = socket;

        socket.onopen = () => {
          if (!mountedRef.current) return;
          setWsState("CONNECTED");
          const currentTerm = termRef.current;
          if (currentTerm) {
            currentTerm.focus();
            sendResize();
            scheduleSendResize();
          }
        };

        socket.onmessage = (event: MessageEvent) => {
          if (!mountedRef.current) return;
          const currentTerm = termRef.current;
          try {
            const msg = JSON.parse(String(event.data)) as {
              type?: string;
              data?: string;
              session?: ShellSessionInfo;
              exit_code?: number | null;
              status?: string;
            };
            if (msg.type === "output" && typeof msg.data === "string" && currentTerm) {
              currentTerm.write(msg.data);
            } else if (msg.type === "session_ack" && msg.session) {
              const ackSess = msg.session;
              setSessions((prev) => {
                const exists = prev.some((s) => s.session_id === ackSess.session_id);
                return exists
                  ? prev.map((s) => (s.session_id === ackSess.session_id ? ackSess : s))
                  : [ackSess, ...prev];
              });
            } else if (msg.type === "exit") {
              void refreshData();
            }
          } catch {
            if (currentTerm) {
              currentTerm.write(String(event.data));
            }
          }
        };

        socket.onerror = () => {
          if (!mountedRef.current) return;
          setError("AZARK Code terminal WebSocket transport error.");
        };

        socket.onclose = (ev: CloseEvent) => {
          if (!mountedRef.current) return;
          wsRef.current = null;
          setWsState("DISCONNECTED");
          if (ev.code === 1008) {
            setError("AZARK Code terminal WebSocket rejected (Code 1008: unauthorized or unknown session).");
          }
        };
      } catch (err: unknown) {
        if (!mountedRef.current) return;
        setWsState("DISCONNECTED");
        setError(err instanceof Error ? err.message : "Failed to establish PTY WebSocket handshake.");
      }
    },
    [detachSocket, refreshData, scheduleSendResize, sendResize]
  );

  // Auto-reattach to the last active RUNNING session when returning to the Shell tab
  useEffect(() => {
    if (autoAttachedRef.current || activeSessionId || !termRef.current || sessions.length === 0) {
      return;
    }
    let preferredId: string | null = null;
    try {
      preferredId = window.sessionStorage.getItem("azark.shell.lastSessionId");
    } catch {
      preferredId = null;
    }
    const target =
      (preferredId ? sessions.find((s) => s.session_id === preferredId && s.status === "RUNNING") : undefined) ||
      sessions.find((s) => s.status === "RUNNING");
    if (target) {
      autoAttachedRef.current = true;
      const timer = setTimeout(() => { void attachToSession(target.session_id); }, 0);
      return () => clearTimeout(timer);
    }
  }, [activeSessionId, attachToSession, sessions]);

  // Refit and focus xterm cleanly whenever the persistent Shell drawer is reopened
  useEffect(() => {
    if (!isVisible) return;
    scheduleSendResize();
    const t = window.setTimeout(() => {
      sendResize();
      termRef.current?.focus();
    }, 50);
    return () => window.clearTimeout(t);
  }, [isVisible, scheduleSendResize, sendResize]);

  // Refit on window resize (ResizeObserver on the host alone misses cases
  // where the drawer itself is laid out from viewport-relative units).
  useEffect(() => {
    const onWindowResize = () => sendResize();
    window.addEventListener("resize", onWindowResize);
    return () => window.removeEventListener("resize", onWindowResize);
  }, [sendResize]);

  // Initialize xterm.js terminal instance once on mount
  useEffect(() => {
    mountedRef.current = true;
    const host = termContainerRef.current;
    if (!host) return;

    const term = new Terminal({
      cursorBlink: true,
      fontSize: 13.5,
      fontFamily: "'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace",
      fontWeight: "500",
      lineHeight: 1.35,
      letterSpacing: 0,
      scrollback: 5000,
      theme: getTerminalTheme(resolvedThemeRef.current),
    });
    const fitAddon = new FitAddon();
    term.loadAddon(fitAddon);
    term.open(host);
    try {
      fitAddon.fit();
    } catch {
      // Ignore initial layout race
    }
    if (typeof document !== "undefined" && document.fonts?.ready) {
      void document.fonts.ready.then(() => {
        if (mountedRef.current) sendResize();
      });
    }
    const dataDisposable = term.onData((data) => {
      if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
        wsRef.current.send(JSON.stringify({ type: "input", data }));
      }
    });

    termRef.current = term;
    fitAddonRef.current = fitAddon;
    // Post-open animation-frame refit: the first fit() above can measure a
    // not-yet-laid-out host (drawer transition), clipping the bottom rows.
    scheduleSendResize();

    const observer = new ResizeObserver(() => {
      sendResize();
    });
    observer.observe(host);

    const initTimer = setTimeout(() => {
      void refreshData();
    }, 0);
    const pollTimer = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      void refreshData();
    }, 8000);

    return () => {
      mountedRef.current = false;
      clearTimeout(initTimer);
      clearInterval(pollTimer);
      observer.disconnect();
      dataDisposable.dispose();
      detachSocket();
      term.dispose();
      termRef.current = null;
      fitAddonRef.current = null;
    };
  }, [detachSocket, refreshData, scheduleSendResize, sendResize]);

  useEffect(() => {
    resolvedThemeRef.current = resolvedTheme;
    if (!termRef.current) return;
    termRef.current.options.theme = getTerminalTheme(resolvedTheme);
    scheduleSendResize();
  }, [resolvedTheme, scheduleSendResize]);

  const handleLaunchSession = async () => {
    setIsLaunching(true);
    setError(null);
    try {
      const term = termRef.current;
      const created = await createShellSession({
        project_dir: projectDir.trim() || undefined,
        model_id: modelId,
        cols: term?.cols || 120,
        rows: term?.rows || 34,
      });
      setSessions((prev) => [created, ...prev.filter((s) => s.session_id !== created.session_id)]);
      toast.success(isFa ? `نشست شل (${created.session_id}) فعال شد.` : `Shell session ${created.session_id} attached.`);
      await attachToSession(created.session_id);
      void refreshData();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to start AZARK Code session.";
      toast.error(msg);
      setError(msg);
    } finally {
      setIsLaunching(false);
    }
  };

  const handleTerminateSession = async (sessionId: string) => {
    setBusyTerminateId(sessionId);
    setError(null);
    try {
      await terminateShellSession(sessionId);
      if (activeSessionId === sessionId) {
        detachSocket();
        setWsState("DISCONNECTED");
      }
      toast.info(isFa ? `نشست ${sessionId} پایان یافت.` : `Session ${sessionId} terminated.`);
      await refreshData();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to terminate shell session.";
      toast.error(msg);
      setError(msg);
    } finally {
      setBusyTerminateId(null);
    }
  };

  const toggleInspector = () => {
    setInspectorOpen((prev) => {
      const next = !prev;
      scheduleSendResize();
      return next;
    });
  };

  const handleClearTerminal = () => {
    termRef.current?.clear();
  };

  const shellMeta = statusData?.shell;
  const availableModels = statusData?.models?.length
    ? statusData.models
    : ["azark-auto", "azark-fast", "azark-deep"];

  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden bg-canvas">
      {error && (
        <div className="border-b border-border-subtle px-4 py-2.5">
          <InlineAlert message={error} onRetry={refreshData} />
        </div>
      )}

      <Group
        orientation="horizontal"
        resizeTargetMinimumSize={{ coarse: 28, fine: 14 }}
        className="flex min-h-0 min-w-0 flex-1"
      >
        {/* 70% Left Pane: Live xterm.js PTY Terminal */}
        <Panel id="shell-terminal-pane" defaultSize="70%" minSize="45%" className="min-h-0 min-w-0">
          <div className="flex h-full min-h-0 flex-col bg-canvas">
            <div className="flex min-h-11 flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-surface px-3 py-1.5 font-mono text-xs">
              <div className="flex min-w-0 items-center gap-2">
                <TerminalIcon className="h-4 w-4 shrink-0 text-primary" />
                <span className="shrink-0 font-semibold text-foreground">
                  {activeSession
                    ? "AZARK Code"
                    : isFa
                      ? "AZARK Code (آماده اتصال)"
                      : "AZARK Code (Standby)"}
                </span>
                {activeSession && (
                  <>
                    <span
                      dir="ltr"
                      className="max-w-32 truncate rounded-md border border-border-subtle bg-surface-subtle px-1.5 py-0.5 font-mono text-[10px] tabular-nums text-ink-secondary"
                      title={activeSession.session_id}
                    >
                      {activeSession.session_id}
                    </span>
                    {activeSession.project_dir && (
                      <span
                        dir="ltr"
                        className="hidden max-w-48 truncate rounded-md border border-border-subtle bg-surface-subtle px-1.5 py-0.5 font-mono text-[10px] text-ink-secondary @xl/workspace:inline"
                        title={activeSession.project_dir}
                      >
                        {activeSession.project_dir}
                      </span>
                    )}
                  </>
                )}
                <StatusBadge
                  tone={
                    wsState === "CONNECTED"
                      ? "emerald"
                      : wsState === "CONNECTING"
                      ? "amber"
                      : "neutral"
                  }
                  dot
                >
                  {connectionStateLabel}
                </StatusBadge>
              </div>

              <div className="flex items-center gap-1.5">
                <ActionButton
                  type="button"
                  size="sm"
                  variant="ghost"
                  onClick={sendResize}
                  title={isFa ? "تنظیم مجدد اندازه ترمینال" : "Fit terminal"}
                >
                  <Maximize2 className="h-3.5 w-3.5" />
                  <span className="hidden @lg/workspace:inline">{isFa ? "تطبیق" : "Fit"}</span>
                </ActionButton>
                <ActionButton
                  type="button"
                  size="sm"
                  variant="ghost"
                  onClick={handleClearTerminal}
                  title={isFa ? "پاک کردن صفحه" : "Clear viewport"}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  <span className="hidden @lg/workspace:inline">{isFa ? "پاک‌سازی" : "Clear"}</span>
                </ActionButton>
                <ActionButton
                  type="button"
                  size="sm"
                  variant="ghost"
                  onClick={toggleInspector}
                  title={isFa ? "نمایش یا پنهان‌سازی پنل بازرس نشست" : "Toggle Session Inspector"}
                >
                  {inspectorOpen ? (
                    <PanelRightClose className="h-3.5 w-3.5" />
                  ) : (
                    <PanelRightOpen className="h-3.5 w-3.5" />
                  )}
                  <span className="hidden @lg/workspace:inline">
                    {isFa ? "بازرس" : "Inspector"}
                  </span>
                </ActionButton>
                {activeSession && activeSession.status === "RUNNING" && (
                  <ActionButton
                    type="button"
                    size="sm"
                    variant="danger"
                    disabled={busyTerminateId === activeSession.session_id}
                    onClick={() => handleTerminateSession(activeSession.session_id)}
                  >
                    <Square className="h-3 w-3" />
                    <span>{isFa ? "پایان نشست" : "Stop"}</span>
                  </ActionButton>
                )}
              </div>
            </div>

            {/*
              Always LTR dark PTY emulator viewport for POSIX ANSI escape sequences.
              The padded outer box reserves bottom space (pb-3) so the last
              prompt line is never clipped by the drawer edge; the unpadded
              inner host is exactly what FitAddon measures, and the flex
              min-h-0 chain lets it shrink instead of overflowing.
            */}
            <div
              dir="ltr"
              style={{ unicodeBidi: "isolate" }}
              className={cn(
                "min-h-0 flex-1 overflow-hidden px-3 pb-3 pt-2 text-left",
                resolvedTheme === "dark" ? "bg-[#0A0A0C]" : "bg-surface"
              )}
              onClick={() => termRef.current?.focus()}
            >
              <div ref={termContainerRef} className="h-full w-full min-h-0 overflow-hidden" />
            </div>
          </div>
        </Panel>

        {inspectorOpen && (
          <>
            <Separator className="azark-panel-separator" aria-label={isFa ? "تغییر اندازه بازرس شل" : "Resize Shell Inspector"} />

            {/* 30% Right Pane: Session Inspector & Launcher */}
            <Panel id="shell-inspector-pane" defaultSize="30%" minSize="22%" maxSize="45%" className="min-w-0">
          <aside className="flex h-full min-h-0 flex-col overflow-y-auto border-s border-border-subtle bg-canvas p-3.5 font-mono text-xs">
            <div className="flex items-center justify-between gap-2 border-b border-border-subtle pb-3">
              <div className="min-w-0">
                <p className="text-[9px] uppercase tracking-wider text-ink-muted">
                  {isFa ? "شل / بازرس" : "SHELL / INSPECTOR"}
                </p>
                <h3 className="truncate text-sm font-semibold text-ink-primary">
                  {isFa ? "مدیریت نشست‌های شل" : "Session Inspector"}
                </h3>
              </div>
              <ActionButton
                type="button"
                size="sm"
                variant="ghost"
                onClick={refreshData}
                aria-label={isFa ? "تازه‌سازی نشست‌های شل" : "Refresh shell sessions"}
              >
                <RefreshCw className="h-3.5 w-3.5" />
              </ActionButton>
            </div>

            {/* Runtime Telemetry Strip */}
            <div className="mt-3 grid grid-cols-2 gap-2 rounded-xl border border-border-subtle bg-canvas p-2.5 text-[10px] tabular-nums">
              <div>
                <span className="block text-[9px] text-ink-muted">{isFa ? "تصویر" : "IMAGE"}</span>
                <span
                  className={cn(
                    "block truncate font-semibold",
                    shellMeta?.image_ready ? "text-primary" : "text-accent-warning"
                  )}
                  title={shellMeta?.image}
                >
                  {shellMeta ? (shellMeta.image_ready ? shellMeta.image : isFa ? "موجود نیست" : "MISSING") : "--"}
                </span>
              </div>
              <div>
                <span className="block text-[9px] text-ink-muted">{isFa ? "نشست‌ها" : "SESSIONS"}</span>
                <span className="block font-semibold text-foreground">
                  {shellMeta ? `${shellMeta.active_sessions}/${shellMeta.max_sessions}` : "--/--"}
                </span>
              </div>
              <div>
                <span className="block text-[9px] text-ink-muted">{isFa ? "پل MCP" : "MCP BRIDGE"}</span>
                <span className="block font-semibold text-primary">
                  <span dir="ltr">/api/v1/mcp {shellMeta?.mcp_bridge_enabled ? (isFa ? "فعال" : "ON") : (isFa ? "خاموش" : "OFF")}</span>
                </span>
              </div>
              <div>
                <span className="block text-[9px] text-ink-muted">{isFa ? "احراز هویت" : "AUTH"}</span>
                <span className="block font-semibold text-foreground">{isFa ? "لبه PTY" : "EDGE PTY"}</span>
              </div>
            </div>

            {/* New Session Launcher */}
            <div className="mt-3 space-y-2.5 rounded-xl border border-border-subtle bg-surface p-3">
              <div className="flex items-center gap-1.5 text-[10px] font-semibold uppercase text-ink-secondary">
                <Play className="h-3 w-3 text-primary" />
                <span>{isFa ? "ایجاد نشست جدید PTY" : "Launch PTY Session"}</span>
              </div>

              <label className="block space-y-1">
                <span className="flex items-center gap-1 text-[10px] text-ink-muted">
                  <Cpu className="h-3 w-3" /> {isFa ? "مدل مسیریابی" : "Model Profile"}
                </span>
                <select
                  value={modelId}
                  onChange={(e) => setModelId(e.target.value)}
                  className="w-full rounded border border-border-strong bg-canvas px-2 py-1.5 text-xs text-foreground"
                >
                  {availableModels.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
              </label>

              <label className="block space-y-1">
                <span className="flex items-center gap-1 text-[10px] text-ink-muted">
                  <FolderOpen className="h-3 w-3" /> {isFa ? "مسیر پروژه" : "Workspace Path"}
                </span>
                <input
                  dir="ltr"
                  type="text"
                  value={projectDir}
                  onChange={(e) => setProjectDir(e.target.value)}
                  placeholder="~/AZARK"
                  className="w-full rounded border border-border-strong bg-canvas px-2 py-1.5 text-[11px] text-foreground placeholder:text-ink-muted"
                />
              </label>

              <ActionButton
                type="button"
                variant="primary"
                size="sm"
                disabled={isLaunching}
                onClick={handleLaunchSession}
                className="w-full"
              >
                <Play className="h-3.5 w-3.5" />
                <span>
                  {isLaunching
                    ? isFa
                      ? "در حال راه‌اندازی..."
                      : "Spawning..."
                    : isFa
                    ? "شروع AZARK Code"
                    : "Start AZARK Code"}
                </span>
              </ActionButton>
            </div>

            {/* Active Session Details */}
            {activeSession && (
              <div className="mt-3 space-y-1.5 rounded-xl border border-border-subtle bg-canvas p-3 text-[10px] tabular-nums">
                <div className="flex items-center justify-between text-ink-secondary">
                  <span className="flex items-center gap-1 font-semibold uppercase">
                    <Activity className="h-3 w-3 text-primary" />
                    {isFa ? "نشست متصل" : "Attached Telemetry"}
                  </span>
                  <StatusBadge tone={activeSession.status === "RUNNING" ? "emerald" : "neutral"}>
                    {isFa
                      ? ({ RUNNING: "در حال اجرا", IDLE: "بی‌کار", STOPPED: "متوقف", FAILED: "ناموفق" } as Record<string, string>)[activeSession.status] ?? activeSession.status
                      : activeSession.status}
                  </StatusBadge>
                </div>
                <div className="flex justify-between">
                  <span className="text-ink-muted">{isFa ? "شناسه پردازش / اندازه" : "PID / Size"}</span>
                  <span className="text-ink-primary">
                    {activeSession.pid ?? "--"} · {activeSession.cols}×{activeSession.rows}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-ink-muted">{isFa ? "ترافیک ورودی/خروجی" : "I/O Traffic"}</span>
                  <span className="text-ink-primary">
                    ↑ {formatBytes(activeSession.bytes_in)} / ↓ {formatBytes(activeSession.bytes_out)}
                  </span>
                </div>
                <div className="truncate text-ink-muted" title={activeSession.project_dir}>
                  {isFa ? "مسیر جاری" : "cwd"}: <span dir="ltr" className="text-start text-ink-secondary">{activeSession.project_dir}</span>
                </div>
              </div>
            )}

            {/* PTY Sessions List (primary workspace controls pinned on top) */}
            <div className="mt-4 flex-1 space-y-2">
              <div className="flex items-center justify-between text-[10px] uppercase text-ink-muted">
                <span>{isFa ? "نشست‌های PTY" : "PTY Sessions"}</span>
                <span className="tabular-nums">{sessions.length}</span>
              </div>

              {sessions.length === 0 ? (
                <div className="rounded-xl border border-dashed border-border-strong p-4 text-center text-[11px] text-ink-muted">
                  {isFa
                    ? "هیچ نشست PTY فعالی وجود ندارد."
                    : "No PTY sessions spawned yet."}
                </div>
              ) : (
                sessions.map((sess) => {
                  const isSelected = sess.session_id === activeSessionId;
                  const isRunning = sess.status === "RUNNING";
                  return (
                    <div
                      key={sess.session_id}
                      className={cn(
                        "space-y-1.5 rounded-xl border p-2.5 transition-colors",
                        isSelected
                          ? "border-primary/45 bg-primary/[0.08]"
                          : "border-border-subtle bg-surface"
                      )}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate font-semibold text-foreground">
                          {sess.session_id}
                        </span>
                        <StatusBadge tone={isRunning ? "emerald" : "neutral"}>
                          {isFa
                            ? ({ RUNNING: "در حال اجرا", IDLE: "بی‌کار", STOPPED: "متوقف", FAILED: "ناموفق" } as Record<string, string>)[sess.status] ?? sess.status
                            : sess.status}
                        </StatusBadge>
                      </div>
                      <div className="flex items-center justify-between text-[10px] text-ink-muted tabular-nums">
                        <span>{sess.model_id}</span>
                        <span>PID {sess.pid ?? "--"}</span>
                      </div>
                      <div className="flex items-center gap-1.5 pt-1">
                        <ActionButton
                          type="button"
                          size="sm"
                          variant="secondary"
                          onClick={() => attachToSession(sess.session_id)}
                          className="flex-1"
                        >
                          <Plug className="h-3 w-3" />
                          <span>{isSelected ? (isFa ? "متصل" : "Attached") : isFa ? "اتصال" : "Attach"}</span>
                        </ActionButton>
                        {isRunning && (
                          <ActionButton
                            type="button"
                            size="sm"
                            variant="danger"
                            disabled={busyTerminateId === sess.session_id}
                            onClick={() => handleTerminateSession(sess.session_id)}
                          >
                            <Square className="h-3 w-3" />
                          </ActionButton>
                        )}
                      </div>
                    </div>
                  );
                })
              )}
            </div>

            {/* Collapsible MCP Connectors Telemetry (tucked below active PTY sessions) */}
            {statusData?.mcp_servers && (
              <div className="mt-4 overflow-hidden rounded-xl border border-border-subtle bg-canvas text-[10px] tabular-nums">
                <button
                  type="button"
                  onClick={() => setMcpExpanded((v) => !v)}
                  className="flex w-full items-center justify-between px-3 py-2.5 text-ink-secondary transition-colors hover:bg-surface-elevated hover:text-foreground cursor-pointer"
                >
                  <span className="flex items-center gap-1.5 font-semibold uppercase">
                    <Plug className="h-3 w-3 text-primary" />
                    {isFa ? "کانکتورهای MCP" : "MCP Connectors"}
                  </span>
                  <span className="inline-flex items-center gap-1.5 text-ink-muted">
                    <span>
                      {statusData.mcp_servers.enabled_servers}/{statusData.mcp_servers.total_servers} ON
                    </span>
                    {mcpExpanded ? (
                      <ChevronDown className="h-3.5 w-3.5" />
                    ) : (
                      <ChevronRight className="h-3.5 w-3.5 rtl:rotate-180" />
                    )}
                  </span>
                </button>

                {mcpExpanded && (
                  <div className="border-t border-border-subtle p-2.5">
                    {statusData.mcp_servers.servers.length === 0 ? (
                      <div className="text-ink-muted">
                        {isFa ? "هیچ سرور خارجی ثبت نشده است." : "No external MCP servers registered."}
                      </div>
                    ) : (
                      <div className="space-y-1.5">
                        {statusData.mcp_servers.servers.map((srv) => (
                          <div
                            key={srv.server_id}
                            className="space-y-1 rounded-lg border border-border-subtle bg-surface p-2"
                          >
                            <div className="flex items-center justify-between gap-1.5">
                              <span className="truncate font-semibold text-foreground">{srv.server_id}</span>
                              <div className="flex items-center gap-1">
                                {srv.read_only && <StatusBadge tone="neutral">{isFa ? "فقط‌خواندنی" : "RO"}</StatusBadge>}
                                <StatusBadge tone={srv.enabled ? "emerald" : "neutral"}>
                                  {isFa ? srv.enabled ? "فعال" : "غیرفعال" : srv.enabled ? "ACTIVE" : "DISABLED"}
                                </StatusBadge>
                              </div>
                            </div>
                            <div className="flex items-center justify-between text-[9px] text-ink-muted">
                              <span>{srv.transport}</span>
                              <span>
                                {srv.wildcard_tools
                                  ? isFa
                                    ? "همه ابزارها (*)"
                                    : "ALL (*)"
                                  : `${srv.allowed_tools_count} tools`}
                              </span>
                            </div>
                            {srv.repo_allowlist.length > 0 && (
                              <div
                                className="truncate text-[9px] text-ink-secondary"
                                title={srv.repo_allowlist.join(", ")}
                              >
                                scope: {srv.repo_allowlist.join(", ")}
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}
          </aside>
            </Panel>
          </>
        )}
      </Group>
    </div>
  );
}
