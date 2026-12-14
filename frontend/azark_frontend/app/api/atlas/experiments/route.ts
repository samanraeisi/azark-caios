import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const res = await fetch(`${guard.backendBaseUrl}/api/v1/atlas/experiments`, {
      method: "GET",
      headers: { Accept: "application/json", "X-AZARK-API-KEY": guard.apiKey },
      cache: "no-store",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json({ error: data?.detail || "Failed to list experiments." }, { status: res.status });
    }
    return attachSessionCookie(NextResponse.json(data, { status: 200 }), guard.sessionToken);
  } catch (err) {
    return NextResponse.json({ error: sanitizeErrorMessage(err, "ATLAS experiments endpoint unavailable.") }, { status: 503 });
  }
}

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "OPERATOR" });
  if (!guard.ok) return guard.response;

  try {
    const body = await request.json();
    const res = await fetch(`${guard.backendBaseUrl}/api/v1/atlas/experiments`, {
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
      return NextResponse.json({ error: data?.detail || "Failed to request ATLAS experiment." }, { status: res.status });
    }
    return attachSessionCookie(NextResponse.json(data, { status: 200 }), guard.sessionToken);
  } catch (err) {
    return NextResponse.json({ error: sanitizeErrorMessage(err, "ATLAS experiment request failed.") }, { status: 503 });
  }
}
