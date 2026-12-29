import { NextRequest, NextResponse } from "next/server";
import {
  guardBffRequest,
  attachSessionCookie,
  sanitizeErrorMessage,
} from "@/lib/bff/securityGuard";
import {
  buildOfflineConsolidationReport,
  normalizeConsolidationReport,
} from "@/lib/cognitive/normalize";

const NO_STORE_HEADERS = { "Cache-Control": "no-store, no-cache, must-revalidate" };
const UPSTREAM_TIMEOUT_MS = 30000;

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asBoundedNumber(
  raw: unknown,
  min: number,
  max: number
): { ok: true; value: number | undefined } | { ok: false } {
  if (raw === undefined || raw === null) return { ok: true, value: undefined };
  if (typeof raw !== "number" || !Number.isFinite(raw) || raw < min || raw > max) {
    return { ok: false };
  }
  return { ok: true, value: raw };
}

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "ADMIN", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  const rawText = await request.text().catch(() => "");
  let rawBody: unknown = {};
  if (rawText.trim().length > 0) {
    try {
      rawBody = JSON.parse(rawText);
    } catch {
      return NextResponse.json(
        { error: "Request body must be valid JSON." },
        { status: 400, headers: NO_STORE_HEADERS }
      );
    }
  }

  if (!isPlainRecord(rawBody)) {
    return NextResponse.json(
      { error: "Request body must be a JSON object." },
      { status: 400, headers: NO_STORE_HEADERS }
    );
  }

  if (rawBody.dry_run !== undefined && typeof rawBody.dry_run !== "boolean") {
    return NextResponse.json(
      { error: "dry_run must be a boolean." },
      { status: 400, headers: NO_STORE_HEADERS }
    );
  }
  const dryRun = rawBody.dry_run === undefined ? true : rawBody.dry_run;

  if (rawBody.confirm !== undefined && typeof rawBody.confirm !== "boolean") {
    return NextResponse.json(
      { error: "confirm must be a boolean." },
      { status: 400, headers: NO_STORE_HEADERS }
    );
  }
  const confirm = rawBody.confirm === undefined ? false : rawBody.confirm;

  if (
    rawBody.policy_clearance_id !== undefined &&
    rawBody.policy_clearance_id !== null &&
    typeof rawBody.policy_clearance_id !== "string"
  ) {
    return NextResponse.json(
      { error: "policy_clearance_id must be a string." },
      { status: 400, headers: NO_STORE_HEADERS }
    );
  }
  const policyClearanceId =
    typeof rawBody.policy_clearance_id === "string" ? rawBody.policy_clearance_id.trim() : "";
  if (policyClearanceId.length > 256) {
    return NextResponse.json(
      { error: "policy_clearance_id must be at most 256 characters." },
      { status: 400, headers: NO_STORE_HEADERS }
    );
  }

  if (rawBody.reason !== undefined && rawBody.reason !== null && typeof rawBody.reason !== "string") {
    return NextResponse.json(
      { error: "reason must be a string." },
      { status: 400, headers: NO_STORE_HEADERS }
    );
  }
  const reason = typeof rawBody.reason === "string" ? rawBody.reason.trim() : "";
  if (reason.length > 512) {
    return NextResponse.json(
      { error: "reason must be at most 512 characters." },
      { status: 400, headers: NO_STORE_HEADERS }
    );
  }

  // Fail-closed guard: refuse live apply BEFORE hitting backend unless BOTH
  // explicit confirm=true AND a non-empty policy_clearance_id are supplied.
  if (!dryRun) {
    if (!confirm) {
      return NextResponse.json(
        { error: "dry_run=false requires confirm=true." },
        { status: 403, headers: NO_STORE_HEADERS }
      );
    }
    if (!policyClearanceId) {
      return NextResponse.json(
        { error: "dry_run=false requires a non-empty policy_clearance_id." },
        { status: 403, headers: NO_STORE_HEADERS }
      );
    }
  }

  const minVerifiedReceipts = asBoundedNumber(rawBody.min_verified_receipts, 0, 10000);
  const decayFactor = asBoundedNumber(rawBody.decay_factor, 0, 1);
  const pruneEpsilon = asBoundedNumber(rawBody.prune_epsilon, 0, 10);
  const maxAllowedRegression = asBoundedNumber(rawBody.max_allowed_regression, 0, 10);
  if (
    !minVerifiedReceipts.ok ||
    !decayFactor.ok ||
    !pruneEpsilon.ok ||
    !maxAllowedRegression.ok
  ) {
    return NextResponse.json(
      { error: "Consolidation numeric parameters are out of valid bounds." },
      { status: 400, headers: NO_STORE_HEADERS }
    );
  }

  const upstreamPayload: Record<string, unknown> = {
    dry_run: dryRun,
    confirm: dryRun ? false : confirm,
    policy_clearance_id: policyClearanceId,
    reason,
  };
  if (minVerifiedReceipts.value !== undefined) {
    upstreamPayload.min_verified_receipts = Math.trunc(minVerifiedReceipts.value);
  }
  if (decayFactor.value !== undefined) upstreamPayload.decay_factor = decayFactor.value;
  if (pruneEpsilon.value !== undefined) upstreamPayload.prune_epsilon = pruneEpsilon.value;
  if (maxAllowedRegression.value !== undefined) {
    upstreamPayload.max_allowed_regression = maxAllowedRegression.value;
  }

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), UPSTREAM_TIMEOUT_MS);

  try {
    const res = await fetch(`${guard.backendBaseUrl}/api/v1/cognitive/consolidate`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        Authorization: `Bearer ${guard.apiKey}`,
        "X-AZARK-API-KEY": guard.apiKey,
      },
      body: JSON.stringify(upstreamPayload),
      cache: "no-store",
      signal: controller.signal,
    });

    const data = await res.json().catch(() => null);
    const normalizedReport = normalizeConsolidationReport(data);

    if (!res.ok) {
      if (normalizedReport) {
        return NextResponse.json(normalizedReport, {
          status: res.status,
          headers: NO_STORE_HEADERS,
        });
      }
      const errorMessage =
        data && typeof data === "object" && typeof (data as Record<string, unknown>).detail === "string"
          ? String((data as Record<string, unknown>).detail)
          : "Cognitive consolidation request failed.";
      return NextResponse.json(
        { error: errorMessage },
        { status: res.status, headers: NO_STORE_HEADERS }
      );
    }

    const responsePayload = normalizedReport ?? {
      ...buildOfflineConsolidationReport({
        dry_run: dryRun,
        confirm,
        policy_clearance_id: policyClearanceId,
        reason,
        rejection_reason: "invalid_upstream_report",
        source: "bff",
      }),
    };
    const response = NextResponse.json(responsePayload, {
      status: res.status,
      headers: NO_STORE_HEADERS,
    });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    const errorMessage = sanitizeErrorMessage(err, "Cognitive consolidation gateway unavailable.");
    const offlineReport = buildOfflineConsolidationReport({
      dry_run: dryRun,
      confirm,
      policy_clearance_id: policyClearanceId,
      reason,
      rejection_reason: errorMessage,
      source: "bff",
    });
    return NextResponse.json(
      { ...offlineReport, error: errorMessage },
      { status: 503, headers: NO_STORE_HEADERS }
    );
  } finally {
    clearTimeout(timer);
  }
}
