import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const res = await fetch(`${guard.backendBaseUrl}/api/v1/overview`, {
      method: "GET",
      headers: {
        Accept: "application/json",
        "X-AZARK-API-KEY": guard.apiKey,
      },
      cache: "no-store",
    });

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: "Failed to retrieve system overview telemetry." },
        { status: res.status }
      );
    }

    const response = NextResponse.json(data, {
      status: 200,
      headers: { "Cache-Control": "no-store, no-cache, must-revalidate" },
    });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Overview telemetry gateway unavailable.") },
      { status: 503 }
    );
  }
}
