import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "OPERATOR" });
  if (!guard.ok) return guard.response;

  try {
    const body = await request.json().catch(() => ({}));
    const res = await fetch(`${guard.backendBaseUrl}/api/v1/distillation/training/start`, {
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
      return NextResponse.json(
        { error: data?.detail || "Failed to start student training." },
        { status: res.status }
      );
    }
    return attachSessionCookie(
      NextResponse.json(data, { status: res.status, headers: { "Cache-Control": "no-store" } }),
      guard.sessionToken
    );
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Distillation gateway unavailable.") },
      { status: 503 }
    );
  }
}
