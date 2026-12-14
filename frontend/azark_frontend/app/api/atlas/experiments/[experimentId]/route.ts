import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function GET(
  request: NextRequest,
  context: { params: Promise<{ experimentId: string }> }
) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const { experimentId } = await context.params;
    const res = await fetch(
      `${guard.backendBaseUrl}/api/v1/atlas/experiments/${encodeURIComponent(experimentId)}`,
      {
        method: "GET",
        headers: { Accept: "application/json", "X-AZARK-API-KEY": guard.apiKey },
        cache: "no-store",
      }
    );
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json({ error: data?.detail || "Failed to load experiment detail." }, { status: res.status });
    }
    return attachSessionCookie(NextResponse.json(data, { status: 200 }), guard.sessionToken);
  } catch (err) {
    return NextResponse.json({ error: sanitizeErrorMessage(err, "ATLAS experiment detail unavailable.") }, { status: 503 });
  }
}
