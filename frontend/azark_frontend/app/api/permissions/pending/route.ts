import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "OPERATOR" });
  if (!guard.ok) return guard.response;

  try {
    const { searchParams } = new URL(request.url);
    const rawLimit = Number(searchParams.get("limit") || "25");
    const limit = Number.isFinite(rawLimit) ? Math.min(Math.max(Math.floor(rawLimit), 1), 100) : 25;

    const res = await fetch(`${guard.backendBaseUrl}/api/v1/security/permissions/pending?limit=${limit}`, {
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
        { error: "Upstream security gateway returned error." },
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
      { error: sanitizeErrorMessage(err, "Failed to connect to backend security authority.") },
      { status: 503 }
    );
  }
}
