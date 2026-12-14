import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function POST(
  request: NextRequest,
  context: { params: Promise<{ promotionId: string }> }
) {
  const guard = guardBffRequest(request, { tier: "OPERATOR", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const { promotionId } = await context.params;
    const body = await request.json().catch(() => ({}));
    const reason =
      typeof body?.reason === "string" && body.reason.trim()
        ? body.reason.trim()
        : "Rolled back from Memory Explorer";

    const res = await fetch(
      `${guard.backendBaseUrl}/api/v1/memory/promotions/${encodeURIComponent(promotionId)}/rollback`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          "X-AZARK-API-KEY": guard.apiKey,
        },
        body: JSON.stringify({ reason }),
        cache: "no-store",
      }
    );
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: typeof data?.detail === "string" ? data.detail : "Memory rollback failed." },
        { status: res.status }
      );
    }
    return attachSessionCookie(NextResponse.json(data, { status: 200 }), guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Memory rollback gateway unavailable.") },
      { status: 503 }
    );
  }
}
