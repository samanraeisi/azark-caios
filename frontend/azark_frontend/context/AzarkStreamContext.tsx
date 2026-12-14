"use client";

import React, {
  createContext,
  useContext,
  useState,
  useEffect,
  useRef,
  useCallback,
  useMemo,
} from "react";
import { bffFetch } from "@/lib/bff/clientFetch";

export type StreamConnectionStatus =
  | "CONNECTED"
  | "CONNECTING"
  | "RECONNECTING"
  | "DISCONNECTED";

export interface NormalizedAzarkEvent {
  id: string;
  eventType: string;
  source: string;
  timestamp: string;
  payload: Record<string, unknown>;
}

type EventHandler = (event: NormalizedAzarkEvent) => void;

interface SubscriptionEntry {
  id: string;
  pattern: string;
  handler: EventHandler;
}

interface AzarkStreamControlValue {
  status: StreamConnectionStatus;
  traceId: string | null;
  reconnectAttempt: number;
  lastError: string | null;
  rttMs: number | null;
  lastHeartbeatAt: string | null;
  activeClients: number | null;
  reconnectNow: () => void;
  clearEvents: () => void;
  subscribe: (pattern: string | "*", handler: EventHandler) => () => void;
}

interface AzarkStreamEventsValue {
  lastEvent: NormalizedAzarkEvent | null;
  recentEvents: NormalizedAzarkEvent[];
}

export interface TelemetryGpuMetrics {
  available: boolean;
  name: string;
  util_percent: number;
  vram_used_mb: number;
  vram_total_mb: number;
  vram_percent: number;
  temp_c: number;
}

export interface TelemetryPulseSnapshot {
  ts: string;
  cpu_percent: number;
  ram_used_gb: number;
  ram_total_gb: number;
  ram_percent: number;
  gpu: TelemetryGpuMetrics;
  services: Record<string, boolean>;
  active_ws_clients: number;
}

export interface TelemetryHistoryPoint {
  t: string;
  cpu: number;
  ram: number;
  vram: number;
  rtt: number;
}

interface AzarkTelemetryContextValue {
  latest: TelemetryPulseSnapshot | null;
  history: TelemetryHistoryPoint[];
}

interface AzarkStreamContextValue extends AzarkStreamControlValue, AzarkStreamEventsValue {}

const AzarkStreamControlContext = createContext<AzarkStreamControlValue | null>(null);
const AzarkStreamEventsContext = createContext<AzarkStreamEventsValue | null>(null);
const AzarkTelemetryContext = createContext<AzarkTelemetryContextValue>({ latest: null, history: [] });

const DEFAULT_HEARTBEAT_MS = 15000;
const HEARTBEAT_TIMEOUT_MS = 8000;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function matchesPattern(pattern: string, eventType: string): boolean {
  if (pattern === "*" || pattern === eventType) return true;
  if (pattern.endsWith(".*")) {
    const prefix = pattern.slice(0, -1);
    return eventType.startsWith(prefix);
  }
  return false;
}

function normalizeIncomingFrame(raw: unknown): NormalizedAzarkEvent | null {
  if (!isRecord(raw)) return null;

  const eventType =
    typeof raw.eventType === "string" && raw.eventType.trim()
      ? raw.eventType.trim()
      : typeof raw.type === "string" && raw.type.trim()
      ? raw.type.trim()
      : "bus.event";

  const source =
    typeof raw.source === "string" && raw.source.trim()
      ? raw.source.trim()
      : "nexus";

  const timestamp =
    typeof raw.occurredAt === "string" && raw.occurredAt
      ? raw.occurredAt
      : typeof raw.time === "string" && raw.time
      ? raw.time
      : typeof raw.timestamp === "string" && raw.timestamp
      ? raw.timestamp
      : typeof raw.ts === "string" && raw.ts
      ? raw.ts
      : new Date().toISOString();

  const payload: Record<string, unknown> = isRecord(raw.payload)
    ? raw.payload
    : isRecord(raw.data)
    ? raw.data
    : { ...raw };

  const explicitId =
    typeof raw.eventId === "string"
      ? raw.eventId
      : typeof payload.event_id === "string"
      ? payload.event_id
      : typeof raw.event_id === "string"
      ? raw.event_id
      : typeof raw.id === "string"
      ? raw.id
      : null;

  const id =
    explicitId ||
    `evt-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;

  return {
    id,
    eventType,
    source,
    timestamp,
    payload,
  };
}

export function AzarkStreamProvider({ children }: { children: React.ReactNode }) {
  const [status, setStatus] = useState<StreamConnectionStatus>("CONNECTING");
  const [traceId, setTraceId] = useState<string | null>(null);
  const [reconnectAttempt, setReconnectAttempt] = useState<number>(0);
  const [lastError, setLastError] = useState<string | null>(null);
  const [rttMs, setRttMs] = useState<number | null>(null);
  const [lastHeartbeatAt, setLastHeartbeatAt] = useState<string | null>(null);
  const [activeClients, setActiveClients] = useState<number | null>(null);
  const [telemetryLatest, setTelemetryLatest] = useState<TelemetryPulseSnapshot | null>(null);
  const [telemetryHistory, setTelemetryHistory] = useState<TelemetryHistoryPoint[]>([]);
  const rttRef = useRef<number | null>(null);
  const [lastEvent, setLastEvent] = useState<NormalizedAzarkEvent | null>(null);
  const [recentEvents, setRecentEvents] = useState<NormalizedAzarkEvent[]>(() => [
    {
      id: "evt-shell-init",
      eventType: "shell.initialized",
      source: "azark_studio",
      timestamp: new Date().toISOString(),
      payload: { layout: "AZARK Studio", transport: "WS Control Plane + BFF" },
    },
  ]);

  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const heartbeatIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const heartbeatTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastPingPerfRef = useRef<number | null>(null);
  const flushTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pendingEventsRef = useRef<NormalizedAzarkEvent[]>([]);
  const attemptRef = useRef<number>(0);
  const mountedRef = useRef<boolean>(true);
  const subscribersRef = useRef<SubscriptionEntry[]>([]);
  const seenIdsRef = useRef<string[]>([]);
  const seenSetRef = useRef<Set<string>>(new Set());
  const connectRef = useRef<() => Promise<void>>(async () => {});
  const connectionGenRef = useRef<number>(0);
  const stableResetTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const stopHeartbeat = useCallback(() => {
    if (heartbeatIntervalRef.current) {
      clearInterval(heartbeatIntervalRef.current);
      heartbeatIntervalRef.current = null;
    }
    if (heartbeatTimeoutRef.current) {
      clearTimeout(heartbeatTimeoutRef.current);
      heartbeatTimeoutRef.current = null;
    }
    lastPingPerfRef.current = null;
  }, []);

  const sendPing = useCallback((socket: WebSocket) => {
    if (socket.readyState !== WebSocket.OPEN) return;
    if (typeof document !== "undefined" && document.hidden) return;

    try {
      lastPingPerfRef.current = performance.now();
      socket.send(JSON.stringify({ type: "ping", ts: Date.now() }));
      if (heartbeatTimeoutRef.current) {
        clearTimeout(heartbeatTimeoutRef.current);
      }
      // Circuit breaker: recycle half-open/zombie sockets if pong misses deadline
      heartbeatTimeoutRef.current = setTimeout(() => {
        if (wsRef.current === socket && socket.readyState === WebSocket.OPEN) {
          setLastError("WS heartbeat timeout; recycling socket.");
          socket.close(4000, "Heartbeat timeout");
        }
      }, HEARTBEAT_TIMEOUT_MS);
    } catch {
      // Ignore transient send error; onclose handles reconnect
    }
  }, []);

  const startHeartbeat = useCallback(
    (socket: WebSocket, intervalMs: number = DEFAULT_HEARTBEAT_MS) => {
      stopHeartbeat();
      const clampedMs = Math.max(5000, Math.min(60000, intervalMs));
      // Fire an immediate initial probe to measure baseline RTT right after handshake
      sendPing(socket);
      heartbeatIntervalRef.current = setInterval(() => {
        sendPing(socket);
      }, clampedMs);
    },
    [sendPing, stopHeartbeat]
  );

  const flushPendingEvents = useCallback(() => {
    flushTimerRef.current = null;
    if (!mountedRef.current || pendingEventsRef.current.length === 0) return;

    const batch = pendingEventsRef.current;
    pendingEventsRef.current = [];
    const latest = batch[batch.length - 1];

    setLastEvent(latest);
    setRecentEvents((prev) => {
      const reversedBatch = batch.length === 1 ? batch : [...batch].reverse();
      return [...reversedBatch, ...prev].slice(0, 80);
    });
  }, []);

  const dispatchNormalizedEvent = useCallback(
    (evt: NormalizedAzarkEvent) => {
      if (seenSetRef.current.has(evt.id)) {
        return;
      }
      seenSetRef.current.add(evt.id);
      seenIdsRef.current.push(evt.id);
      if (seenIdsRef.current.length > 200) {
        const oldest = seenIdsRef.current.shift();
        if (oldest) seenSetRef.current.delete(oldest);
      }

      // Notify imperative subscribers immediately (zero micro-batch latency)
      for (const sub of subscribersRef.current) {
        if (matchesPattern(sub.pattern, evt.eventType)) {
          try {
            sub.handler(evt);
          } catch {
            // Isolate subscriber faults
          }
        }
      }

      // Micro-batch UI event state updates to prevent re-render storms during bursts
      pendingEventsRef.current.push(evt);
      if (flushTimerRef.current === null) {
        flushTimerRef.current = setTimeout(flushPendingEvents, 60);
      }
    },
    [flushPendingEvents]
  );

  const connect = useCallback(async () => {
    if (!mountedRef.current) return;
    const gen = ++connectionGenRef.current;
    stopHeartbeat();
    if (stableResetTimerRef.current) {
      clearTimeout(stableResetTimerRef.current);
      stableResetTimerRef.current = null;
    }
    if (reconnectTimerRef.current) {
      clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
    if (wsRef.current) {
      try {
        wsRef.current.onclose = null;
        wsRef.current.close();
      } catch {
        // Ignore close errors
      }
      wsRef.current = null;
    }

    setStatus(attemptRef.current > 0 ? "RECONNECTING" : "CONNECTING");

    try {
      const handshake = await bffFetch<{ wsUrl: string; traceId: string }>(
        "/api/ws/handshake",
        { method: "POST" }
      );
      if (!mountedRef.current || gen !== connectionGenRef.current) return;

      setTraceId(handshake.traceId);
      const socket = new WebSocket(handshake.wsUrl);
      wsRef.current = socket;

      socket.onopen = () => {
        if (!mountedRef.current || wsRef.current !== socket) return;
        setLastError(null);
        setStatus("CONNECTED");
        startHeartbeat(socket, DEFAULT_HEARTBEAT_MS);
        // Only reset exponential backoff after the socket proves stable for 5s
        if (stableResetTimerRef.current) clearTimeout(stableResetTimerRef.current);
        stableResetTimerRef.current = setTimeout(() => {
          if (mountedRef.current && wsRef.current === socket && socket.readyState === WebSocket.OPEN) {
            attemptRef.current = 0;
            setReconnectAttempt(0);
          }
          stableResetTimerRef.current = null;
        }, 5000);
        dispatchNormalizedEvent({
          id: `ws-open-${Date.now()}`,
          eventType: "ws.edge.connected",
          source: "stream_provider",
          timestamp: new Date().toISOString(),
          payload: { trace_id: handshake.traceId, protocol: "azark-ws-v1" },
        });
      };

      socket.onmessage = (msgEvent: MessageEvent) => {
        if (!mountedRef.current || wsRef.current !== socket) return;
        try {
          const parsed: unknown = JSON.parse(String(msgEvent.data));
          if (isRecord(parsed)) {
            const rawType = typeof parsed.type === "string" ? parsed.type.trim().toLowerCase() : "";

            // Handle protocol heartbeat silently without cluttering the EventBus log
            if (rawType === "pong") {
              if (heartbeatTimeoutRef.current) {
                clearTimeout(heartbeatTimeoutRef.current);
                heartbeatTimeoutRef.current = null;
              }
              if (lastPingPerfRef.current !== null) {
                const measured = Math.max(1, Math.round(performance.now() - lastPingPerfRef.current));
                rttRef.current = measured;
                setRttMs(measured);
                lastPingPerfRef.current = null;
              }
              setLastHeartbeatAt(
                typeof parsed.server_ts === "string" ? parsed.server_ts : new Date().toISOString()
              );
              if (typeof parsed.active_clients === "number") {
                setActiveClients(parsed.active_clients);
              }
              return;
            }

            // Handle telemetry.pulse silently in isolated context (zero EventBus noise)
            if (rawType === "telemetry.pulse" && isRecord(parsed.payload)) {
              const pl = parsed.payload;
              const gpuRaw = isRecord(pl.gpu) ? pl.gpu : {};
              const servicesRaw = isRecord(pl.services) ? pl.services : {};
              const services: Record<string, boolean> = {};
              for (const [k, v] of Object.entries(servicesRaw)) {
                services[k] = Boolean(v);
              }
              const snap: TelemetryPulseSnapshot = {
                ts: typeof parsed.ts === "string" ? parsed.ts : new Date().toISOString(),
                cpu_percent: typeof pl.cpu_percent === "number" ? pl.cpu_percent : 0,
                ram_used_gb: typeof pl.ram_used_gb === "number" ? pl.ram_used_gb : 0,
                ram_total_gb: typeof pl.ram_total_gb === "number" ? pl.ram_total_gb : 0,
                ram_percent: typeof pl.ram_percent === "number" ? pl.ram_percent : 0,
                gpu: {
                  available: Boolean(gpuRaw.available),
                  name: typeof gpuRaw.name === "string" ? gpuRaw.name : "GPU",
                  util_percent: typeof gpuRaw.util_percent === "number" ? gpuRaw.util_percent : 0,
                  vram_used_mb: typeof gpuRaw.vram_used_mb === "number" ? gpuRaw.vram_used_mb : 0,
                  vram_total_mb: typeof gpuRaw.vram_total_mb === "number" ? gpuRaw.vram_total_mb : 0,
                  vram_percent: typeof gpuRaw.vram_percent === "number" ? gpuRaw.vram_percent : 0,
                  temp_c: typeof gpuRaw.temp_c === "number" ? gpuRaw.temp_c : 0,
                },
                services,
                active_ws_clients: typeof pl.active_ws_clients === "number" ? pl.active_ws_clients : 1,
              };
              setTelemetryLatest(snap);
              const label = new Date().toLocaleTimeString("en-GB", { hour12: false });
              setTelemetryHistory((prev) => [
                ...prev.slice(-23),
                {
                  t: label,
                  cpu: snap.cpu_percent,
                  ram: snap.ram_percent,
                  vram: snap.gpu.vram_percent,
                  rtt: rttRef.current ?? 0,
                },
              ]);
              return;
            }

            // Forward live execution & tool events to decoupled visualizers (e.g. Waterfall Graph)
            if (
              typeof window !== "undefined" &&
              rawType &&
              rawType !== "connection_ack" &&
              rawType !== "pong" &&
              rawType !== "heartbeat"
            ) {
              window.dispatchEvent(
                new CustomEvent("azark:ws:live-event", {
                  detail: {
                    eventType: rawType,
                    payload: isRecord(parsed.payload) ? parsed.payload : {},
                    ts: typeof parsed.ts === "string" ? parsed.ts : new Date().toISOString(),
                  },
                })
              );
            }

            if (rawType === "connection_ack") {
              if (typeof parsed.active_clients === "number") {
                setActiveClients(parsed.active_clients);
              }
              if (
                typeof parsed.heartbeat_interval_ms === "number" &&
                parsed.heartbeat_interval_ms !== DEFAULT_HEARTBEAT_MS
              ) {
                startHeartbeat(socket, parsed.heartbeat_interval_ms);
              }
            }
          }

          const normalized = normalizeIncomingFrame(parsed);
          if (normalized) {
            dispatchNormalizedEvent(normalized);
          }
        } catch {
          // Ignore non-JSON frames
        }
      };

      socket.onerror = () => {
        if (!mountedRef.current || wsRef.current !== socket) return;
        setLastError("WebSocket transport fault.");
      };

      socket.onclose = (closeEvent: CloseEvent) => {
        if (!mountedRef.current || wsRef.current !== socket) return;
        if (stableResetTimerRef.current) {
          clearTimeout(stableResetTimerRef.current);
          stableResetTimerRef.current = null;
        }
        stopHeartbeat();
        wsRef.current = null;
        setRttMs(null);

        if (closeEvent.code === 1008) {
          setStatus("DISCONNECTED");
          setLastError("Unauthorized WebSocket handshake (Code 1008).");
          return;
        }

        setStatus("DISCONNECTED");
        const nextAttempt = attemptRef.current + 1;
        attemptRef.current = nextAttempt;
        setReconnectAttempt(nextAttempt);
        const delayMs = Math.min(1000 * Math.pow(2, Math.min(nextAttempt - 1, 4)), 15000);
        reconnectTimerRef.current = setTimeout(() => {
          void connectRef.current();
        }, delayMs);
      };
    } catch (err: unknown) {
      if (!mountedRef.current || gen !== connectionGenRef.current) return;
      stopHeartbeat();
      setRttMs(null);
      setStatus("DISCONNECTED");
      setLastError(err instanceof Error ? err.message : "WS handshake failed.");
      const nextAttempt = attemptRef.current + 1;
      attemptRef.current = nextAttempt;
      setReconnectAttempt(nextAttempt);
      const delayMs = Math.min(2000 * Math.min(nextAttempt, 5), 15000);
      reconnectTimerRef.current = setTimeout(() => {
        void connectRef.current();
      }, delayMs);
    }
  }, [dispatchNormalizedEvent, startHeartbeat, stopHeartbeat]);

  useEffect(() => {
    connectRef.current = connect;
  }, [connect]);

  useEffect(() => {
    mountedRef.current = true;
    const initTimer = setTimeout(() => {
      void connectRef.current();
    }, 0);

    const handleResume = () => {
      if (!mountedRef.current) return;
      if (typeof document !== "undefined" && document.hidden) return;
      const sock = wsRef.current;
      if (!sock || sock.readyState === WebSocket.CLOSED) {
        attemptRef.current = 0;
        setReconnectAttempt(0);
        void connectRef.current();
      } else if (sock.readyState === WebSocket.OPEN) {
        sendPing(sock);
      }
    };

    window.addEventListener("online", handleResume);
    document.addEventListener("visibilitychange", handleResume);

    return () => {
      mountedRef.current = false;
      connectionGenRef.current += 1;
      clearTimeout(initTimer);
      if (stableResetTimerRef.current) clearTimeout(stableResetTimerRef.current);
      stopHeartbeat();
      window.removeEventListener("online", handleResume);
      document.removeEventListener("visibilitychange", handleResume);
      if (reconnectTimerRef.current) clearTimeout(reconnectTimerRef.current);
      if (flushTimerRef.current) clearTimeout(flushTimerRef.current);
      if (wsRef.current) {
        wsRef.current.onclose = null;
        wsRef.current.close();
      }
    };
  }, [sendPing, stopHeartbeat]);

  const reconnectNow = useCallback(() => {
    attemptRef.current = 0;
    setReconnectAttempt(0);
    void connectRef.current();
  }, []);

  const clearEvents = useCallback(() => {
    pendingEventsRef.current = [];
    if (flushTimerRef.current !== null) {
      clearTimeout(flushTimerRef.current);
      flushTimerRef.current = null;
    }
    setRecentEvents([]);
  }, []);

  const subscribe = useCallback(
    (pattern: string | "*", handler: EventHandler) => {
      const id = `sub-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
      subscribersRef.current = [...subscribersRef.current, { id, pattern, handler }];
      return () => {
        subscribersRef.current = subscribersRef.current.filter((s) => s.id !== id);
      };
    },
    []
  );

  const controlValue = useMemo<AzarkStreamControlValue>(
    () => ({
      status,
      traceId,
      reconnectAttempt,
      lastError,
      rttMs,
      lastHeartbeatAt,
      activeClients,
      reconnectNow,
      clearEvents,
      subscribe,
    }),
    [
      status,
      traceId,
      reconnectAttempt,
      lastError,
      rttMs,
      lastHeartbeatAt,
      activeClients,
      reconnectNow,
      clearEvents,
      subscribe,
    ]
  );

  const eventsValue = useMemo<AzarkStreamEventsValue>(
    () => ({
      lastEvent,
      recentEvents,
    }),
    [lastEvent, recentEvents]
  );

  const telemetryValue = useMemo<AzarkTelemetryContextValue>(
    () => ({ latest: telemetryLatest, history: telemetryHistory }),
    [telemetryLatest, telemetryHistory]
  );

  return (
    <AzarkStreamControlContext.Provider value={controlValue}>
      <AzarkTelemetryContext.Provider value={telemetryValue}>
      <AzarkStreamEventsContext.Provider value={eventsValue}>
        {children}
      </AzarkStreamEventsContext.Provider>
      </AzarkTelemetryContext.Provider>
    </AzarkStreamControlContext.Provider>
  );
}

/** Stable stream control hook (does NOT re-render when new events arrive). */
export function useAzarkStreamControl(): AzarkStreamControlValue {
  const ctx = useContext(AzarkStreamControlContext);
  if (!ctx) {
    throw new Error("useAzarkStreamControl must be used within an AzarkStreamProvider");
  }
  return ctx;
}

/** Event feed hook for components that explicitly render recent WebSocket events. */
export function useAzarkStreamEvents(): AzarkStreamEventsValue {
  const ctx = useContext(AzarkStreamEventsContext);
  if (!ctx) {
    throw new Error("useAzarkStreamEvents must be used within an AzarkStreamProvider");
  }
  return ctx;
}

/** Backward-compatible combined hook. */
export function useAzarkStream(): AzarkStreamContextValue {
  const control = useAzarkStreamControl();
  const events = useAzarkStreamEvents();
  return useMemo(() => ({ ...control, ...events }), [control, events]);
}

/** Isolated live host telemetry hook (re-renders only telemetry widgets on telemetry.pulse). */
export function useAzarkTelemetry(): AzarkTelemetryContextValue {
  return useContext(AzarkTelemetryContext);
}
