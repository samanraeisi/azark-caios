import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function GET(
  request: NextRequest,
  context: { params: Promise<{ runId: string }> }
) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const { runId } = await context.params;
    const qs = request.nextUrl.searchParams.toString();
    const url = `${guard.backendBaseUrl}/api/v1/autonomous/runs/${encodeURIComponent(runId)}/commits${qs ? `?${qs}` : ""}`;
    const res = await fetch(url, {
      method: "GET",
      headers: { Accept: "application/json", "X-AZARK-API-KEY": guard.apiKey },
      cache: "no-store",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json({ error: data?.detail || "Failed to load isolated commits." }, { status: res.status });
    }
    return attachSessionCookie(
      NextResponse.json(data, { status: 200, headers: { "Cache-Control": "no-store" } }),
      guard.sessionToken
    );
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Autonomous sandbox gateway unavailable.") },
      { status: 503 }
    );
  }
}
