import { OverviewTelemetryResponse } from "@/types/overview";
import { bffFetch } from "@/lib/bff/clientFetch";

export interface FetchOverviewOptions {
  /** Bypass the short TTL cache and force a fresh network fetch (e.g. manual refresh or WS reconnect). */
  force?: boolean;
  /** Custom cache TTL in milliseconds (default 4000ms). */
  maxAgeMs?: number;
}

export interface OverviewSnapshotEnvelope {
  data: OverviewTelemetryResponse;
  lastSyncedAt: number;
}

type OverviewListener = (envelope: OverviewSnapshotEnvelope) => void;

const DEFAULT_CACHE_TTL_MS = 10000;

let cachedEnvelope: OverviewSnapshotEnvelope | null = null;
let inFlightRequest: Promise<OverviewTelemetryResponse> | null = null;
const listeners = new Set<OverviewListener>();

function emitSnapshot(envelope: OverviewSnapshotEnvelope): void {
  listeners.forEach((listener) => {
    try {
      listener(envelope);
    } catch {
      // Isolate subscriber errors from shared telemetry delivery
    }
  });
}

export function getLastOverviewSnapshot(): OverviewSnapshotEnvelope | null {
  return cachedEnvelope;
}

export function subscribeOverviewSnapshot(listener: OverviewListener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function invalidateOverviewCache(): void {
  cachedEnvelope = null;
}

/**
 * Shared, deduplicated fetcher for /api/overview (AZARK-FE-SPEC FE-04 / FE-R03).
 * Coalesces simultaneous App Shell and Dashboard requests into a single BFF round-trip.
 */
export async function fetchOverviewTelemetry(
  options: FetchOverviewOptions = {}
): Promise<OverviewTelemetryResponse> {
  const { force = false, maxAgeMs = DEFAULT_CACHE_TTL_MS } = options;

  if (!force && cachedEnvelope && Date.now() - cachedEnvelope.lastSyncedAt < maxAgeMs) {
    return cachedEnvelope.data;
  }

  if (inFlightRequest) {
    return inFlightRequest;
  }

  const req = bffFetch<OverviewTelemetryResponse>("/api/overview", {
    method: "GET",
  })
    .then((data) => {
      const envelope: OverviewSnapshotEnvelope = {
        data,
        lastSyncedAt: Date.now(),
      };
      cachedEnvelope = envelope;
      emitSnapshot(envelope);
      return data;
    })
    .finally(() => {
      if (inFlightRequest === req) {
        inFlightRequest = null;
      }
    });

  inFlightRequest = req;
  return req;
}
