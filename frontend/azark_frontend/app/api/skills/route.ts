import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  const qs = request.nextUrl.searchParams.toString();
  const target = `${guard.backendBaseUrl}/api/v1/skills${qs ? `?${qs}` : ""}`;
  try {
    const res = await fetch(target, {
      method: "GET",
      headers: { Accept: "application/json", "X-AZARK-API-KEY": guard.apiKey },
      cache: "no-store",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json({ error: data?.detail || "Failed to fetch live skills catalog." }, { status: res.status });
    }
    const response = NextResponse.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json({ error: sanitizeErrorMessage(err, "Skills gateway unavailable.") }, { status: 503 });
  }
}
