import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const { searchParams } = new URL(request.url);
    const q = (searchParams.get("q") || "").trim();
    const rawLimit = Number(searchParams.get("limit") || "5");
    const limit = Number.isFinite(rawLimit) ? Math.min(Math.max(Math.floor(rawLimit), 1), 25) : 5;

    if (!q || q.length > 500) {
      return NextResponse.json({ error: "Search query 'q' parameter is required (max 500 chars)." }, { status: 400 });
    }

    const res = await fetch(
      `${guard.backendBaseUrl}/api/v1/nomad/search?q=${encodeURIComponent(q)}&limit=${limit}`,
      {
        method: "GET",
        headers: {
          Accept: "application/json",
          "X-AZARK-API-KEY": guard.apiKey,
        },
        cache: "no-store",
      }
    );

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json({ error: "Nomad search upstream failed." }, { status: res.status });
    }

    const response = NextResponse.json(data, { status: 200 });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Nomad BFF search unavailable.") },
      { status: 503 }
    );
  }
}
