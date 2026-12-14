import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "OPERATOR" });
  if (!guard.ok) return guard.response;

  try {
    const payload = await request.json().catch(() => ({ mode: "incremental" }));
    const res = await fetch(`${guard.backendBaseUrl}/api/v1/codebase/reindex`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-AZARK-API-KEY": guard.apiKey,
      },
      body: JSON.stringify(payload),
      cache: "no-store",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json({ error: data.detail || "Failed to trigger codebase re-index." }, { status: res.status });
    }
    return attachSessionCookie(NextResponse.json(data, { status: 200 }), guard.sessionToken);
  } catch (err) {
    return NextResponse.json({ error: sanitizeErrorMessage(err, "Re-index gateway unavailable.") }, { status: 503 });
  }
}
