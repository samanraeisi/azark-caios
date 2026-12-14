import { randomUUID } from "crypto";
import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie } from "@/lib/bff/securityGuard";

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  const edgeToken = (process.env.EDGE_AUTH_TOKEN || "").trim();

  if (!edgeToken) {
    return NextResponse.json(
      { error: "WebSocket edge token is not configured on the server." },
      { status: 503 }
    );
  }

  const wsBase = guard.backendBaseUrl.replace(/^http/, "ws");
  const traceId = `studio_${randomUUID().replace(/-/g, "").slice(0, 16)}`;
  const wsUrl = `${wsBase}/ws/stream/${encodeURIComponent(traceId)}?token=${encodeURIComponent(edgeToken)}`;

  const response = NextResponse.json(
    {
      wsUrl,
      traceId,
    },
    {
      status: 200,
      headers: { "Cache-Control": "no-store, no-cache, must-revalidate" },
    }
  );
  return attachSessionCookie(response, guard.sessionToken);
}
