import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function POST(
  request: NextRequest,
  context: { params: Promise<{ experimentId: string }> }
) {
  const guard = guardBffRequest(request, { tier: "OPERATOR" });
  if (!guard.ok) return guard.response;

  try {
    const { experimentId } = await context.params;
    const body = await request.json().catch(() => ({}));
    const res = await fetch(
      `${guard.backendBaseUrl}/api/v1/atlas/experiments/${encodeURIComponent(experimentId)}/promote`,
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
      return NextResponse.json({ error: data?.detail || "Failed to promote experiment summary." }, { status: res.status });
    }
    return attachSessionCookie(NextResponse.json(data, { status: 200 }), guard.sessionToken);
  } catch (err) {
    return NextResponse.json({ error: sanitizeErrorMessage(err, "Memory promotion failed.") }, { status: 503 });
  }
}
