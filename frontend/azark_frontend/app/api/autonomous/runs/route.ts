import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const qs = request.nextUrl.searchParams.toString();
    const url = `${guard.backendBaseUrl}/api/v1/autonomous/runs${qs ? `?${qs}` : ""}`;
    const res = await fetch(url, {
      method: "GET",
      headers: { Accept: "application/json", "X-AZARK-API-KEY": guard.apiKey },
      cache: "no-store",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json({ error: data?.detail || "Failed to list autonomous runs." }, { status: res.status });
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

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "OPERATOR" });
  if (!guard.ok) return guard.response;

  try {
    const body = await request.json();
    const res = await fetch(`${guard.backendBaseUrl}/api/v1/autonomous/runs`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-AZARK-API-KEY": guard.apiKey,
      },
      body: JSON.stringify(body),
      cache: "no-store",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json({ error: data?.detail || "Failed to start autonomous run." }, { status: res.status });
    }
    return attachSessionCookie(
      NextResponse.json(data, { status: res.status, headers: { "Cache-Control": "no-store" } }),
      guard.sessionToken
    );
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Autonomous sandbox gateway unavailable.") },
      { status: 503 }
    );
  }
}
