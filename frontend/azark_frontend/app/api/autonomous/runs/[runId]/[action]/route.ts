import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

const ALLOWED_ACTIONS = new Set(["pause", "resume", "stop", "rollback"]);

export async function POST(
  request: NextRequest,
  context: { params: Promise<{ runId: string; action: string }> }
) {
  const guard = guardBffRequest(request, { tier: "OPERATOR" });
  if (!guard.ok) return guard.response;

  try {
    const { runId, action } = await context.params;
    if (!ALLOWED_ACTIONS.has(action)) {
      return NextResponse.json({ error: "Unsupported autonomous action." }, { status: 400 });
    }
    const body = await request.json().catch(() => ({}));
    const url = `${guard.backendBaseUrl}/api/v1/autonomous/runs/${encodeURIComponent(runId)}/${action}`;
    const res = await fetch(url, {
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
      return NextResponse.json({ error: data?.detail || `Failed to execute ${action}.` }, { status: res.status });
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
