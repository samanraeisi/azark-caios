import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

/**
 * Fail-closed operator BFF bridge that approves a pending AZK-R15 patch proposal.
 * Unauthenticated callers receive HTTP 401 and no session cookie (AZK-R17).
 */
export async function POST(
  request: NextRequest,
  context: { params: Promise<{ proposalId: string }> }
) {
  const guard = guardBffRequest(request, { tier: "OPERATOR" });
  if (!guard.ok) return guard.response;

  try {
    const { proposalId } = await context.params;
    const body = await request.json().catch(() => ({}));
    const res = await fetch(
      `${guard.backendBaseUrl}/api/v1/playbooks/patches/${encodeURIComponent(proposalId)}/approve`,
      {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
          "X-AZARK-API-KEY": guard.apiKey,
        },
        body: JSON.stringify(body),
        cache: "no-store",
      }
    );
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: data?.detail || "Failed to approve playbook patch proposal." },
        { status: res.status, headers: { "Cache-Control": "no-store" } }
      );
    }
    return attachSessionCookie(
      NextResponse.json(data, { status: 200, headers: { "Cache-Control": "no-store" } }),
      guard.sessionToken
    );
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Playbook patch approval unavailable.") },
      { status: 503, headers: { "Cache-Control": "no-store" } }
    );
  }
}
