import { notifySessionExpired, ownerAuthErrorFromResponse } from "@/lib/bff/authExpired";
import {
  buildOfflineCognitiveStatus,
  normalizeCognitiveStatus,
  normalizeConsolidationReport,
  type CognitiveConsolidationReport,
  type CognitiveEngineStatus,
} from "@/lib/cognitive/normalize";

export type {
  CognitiveAdvisoryMetrics,
  CognitiveAdvisoryMode,
  CognitiveConsolidationReport,
  CognitiveConsolidationStatus,
  CognitiveEngineStatus,
} from "@/lib/cognitive/normalize";

export interface RunConsolidationInput {
  dry_run: boolean;
  confirm: boolean;
  policy_clearance_id?: string;
  reason?: string;
}

export interface ConsolidationApiResult {
  httpStatus: number;
  report: CognitiveConsolidationReport | null;
  error: string | null;
}

function buildBffHeaders(hasBody: boolean): Headers {
  const headers = new Headers({
    Accept: "application/json",
    "X-AZARK-Requested-With": "AzarkStudioBFF",
  });
  if (hasBody) headers.set("Content-Type", "application/json");
  return headers;
}

export async function fetchCognitiveStatus(): Promise<CognitiveEngineStatus> {
  const res = await fetch("/api/cognitive/status", {
    method: "GET",
    headers: buildBffHeaders(false),
    credentials: "same-origin",
    cache: "no-store",
  });

  const body = await res.json().catch(() => null);

  const authError = ownerAuthErrorFromResponse(res.status, body);
  if (authError) {
    notifySessionExpired({ message: authError.message });
    throw authError;
  }

  // On 503 offline/degraded payloads, surface the honest normalized status
  // directly rather than hiding telemetry fields behind an opaque exception.
  if (res.status === 503 && body && typeof body === "object") {
    return normalizeCognitiveStatus(body);
  }

  if (!res.ok) {
    const detail =
      body && typeof body === "object" && typeof (body as Record<string, unknown>).error === "string"
        ? String((body as Record<string, unknown>).error)
        : `Request failed (HTTP ${res.status})`;
    return buildOfflineCognitiveStatus(`http_${res.status}`, detail);
  }

  return normalizeCognitiveStatus(body);
}

export async function runCognitiveConsolidation(
  input: RunConsolidationInput
): Promise<ConsolidationApiResult> {
  const res = await fetch("/api/cognitive/consolidate", {
    method: "POST",
    headers: buildBffHeaders(true),
    credentials: "same-origin",
    cache: "no-store",
    body: JSON.stringify({
      dry_run: input.dry_run,
      confirm: input.confirm,
      policy_clearance_id: input.policy_clearance_id ?? "",
      reason: input.reason ?? "",
    }),
  });

  const body = await res.json().catch(() => null);

  const authError = ownerAuthErrorFromResponse(res.status, body);
  if (authError) {
    notifySessionExpired({ message: authError.message });
    throw authError;
  }

  const report = normalizeConsolidationReport(body);
  const error =
    !res.ok && body && typeof body === "object" && typeof (body as Record<string, unknown>).error === "string"
      ? String((body as Record<string, unknown>).error)
      : !res.ok && report?.rejection_reason
      ? report.rejection_reason
      : !res.ok
      ? `Consolidation request failed (HTTP ${res.status})`
      : null;

  return {
    httpStatus: res.status,
    report,
    error,
  };
}
