import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie } from "@/lib/bff/securityGuard";

const SESSION_ID_RE = /^sh-[a-f0-9]{6,16}$/;

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "OPERATOR", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  const edgeToken = (process.env.EDGE_AUTH_TOKEN || "").trim();
  if (!edgeToken) {
    return NextResponse.json(
      { error: "WebSocket edge token is not configured on the server." },
      { status: 503 }
    );
  }

  const body = await request.json().catch(() => ({}));
  const sessionId = typeof body?.session_id === "string" ? body.session_id.trim() : "";
  if (!SESSION_ID_RE.test(sessionId)) {
    return NextResponse.json({ error: "Valid session_id is required." }, { status: 400 });
  }

  const wsBase = guard.backendBaseUrl.replace(/^http/, "ws");
  const wsUrl = `${wsBase}/ws/shell/${encodeURIComponent(sessionId)}?token=${encodeURIComponent(edgeToken)}`;

  return attachSessionCookie(
    NextResponse.json(
      { wsUrl, sessionId },
      { status: 200, headers: { "Cache-Control": "no-store, no-cache, must-revalidate" } }
    ),
    guard.sessionToken
  );
}
