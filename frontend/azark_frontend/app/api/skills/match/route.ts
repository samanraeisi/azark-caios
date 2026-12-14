import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const body = await request.json();
    const res = await fetch(`${guard.backendBaseUrl}/api/v1/skills/match`, {
      method: "POST",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
        "X-AZARK-API-KEY": guard.apiKey,
      },
      body: JSON.stringify(body),
      cache: "no-store",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json({ error: data?.detail || "Skill matching failed." }, { status: res.status });
    }
    const response = NextResponse.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json({ error: sanitizeErrorMessage(err, "Skills matcher unavailable.") }, { status: 503 });
  }
}
