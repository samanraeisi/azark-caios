import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

const NO_STORE_HEADERS = { "Cache-Control": "no-store, no-cache, must-revalidate" };

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "ADMIN", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const rawBody: unknown = await request.json().catch(() => null);
    if (!isPlainRecord(rawBody) || rawBody.confirmed !== true) {
      return NextResponse.json(
        { error: "Explicit operator confirmation (confirmed: true) is required for perception kill-switch changes." },
        { status: 422, headers: NO_STORE_HEADERS }
      );
    }

    if (typeof rawBody.engage !== "boolean") {
      return NextResponse.json(
        { error: "A boolean engage flag is required." },
        { status: 422, headers: NO_STORE_HEADERS }
      );
    }

    const reason = typeof rawBody.reason === "string" ? rawBody.reason.trim() : "";
    if (!reason || reason.length > 1000) {
      return NextResponse.json(
        { error: "A non-empty reason (max 1000 characters) is required." },
        { status: 422, headers: NO_STORE_HEADERS }
      );
    }

    const res = await fetch(`${guard.backendBaseUrl}/api/v1/perception/kill-switch`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        Authorization: `Bearer ${guard.apiKey}`,
        "X-AZARK-API-KEY": guard.apiKey,
      },
      body: JSON.stringify({ engage: rawBody.engage, reason }),
      cache: "no-store",
    });

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: typeof data?.detail === "string" ? data.detail : "Perception kill-switch mutation failed." },
        { status: res.status, headers: NO_STORE_HEADERS }
      );
    }

    const response = NextResponse.json(data, { status: 200, headers: NO_STORE_HEADERS });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Desktop perception kill-switch gateway unavailable.") },
      { status: 503, headers: NO_STORE_HEADERS }
    );
  }
}
