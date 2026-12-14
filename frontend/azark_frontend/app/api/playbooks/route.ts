import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

/**
 * Fail-closed read-only BFF bridge for the versioned playbook registry.
 * Unauthenticated callers receive HTTP 401 and no session cookie (AZK-R17).
 */
export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const res = await fetch(`${guard.backendBaseUrl}/api/v1/playbooks`, {
      method: "GET",
      headers: { Accept: "application/json", "X-AZARK-API-KEY": guard.apiKey },
      cache: "no-store",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: data?.detail || "Failed to load playbooks." },
        { status: res.status, headers: { "Cache-Control": "no-store" } }
      );
    }
    return attachSessionCookie(
      NextResponse.json(data, { status: 200, headers: { "Cache-Control": "no-store" } }),
      guard.sessionToken
    );
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Playbook registry unavailable.") },
      { status: 503, headers: { "Cache-Control": "no-store" } }
    );
  }
}
