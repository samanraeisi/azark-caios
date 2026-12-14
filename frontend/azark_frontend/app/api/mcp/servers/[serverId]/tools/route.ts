import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function GET(
  request: NextRequest,
  context: { params: Promise<{ serverId: string }> }
) {
  const guard = guardBffRequest(request, { tier: "OPERATOR" });
  if (!guard.ok) return guard.response;

  const { serverId } = await context.params;
  try {
    const res = await fetch(
      `${guard.backendBaseUrl}/api/v1/mcp/servers/${encodeURIComponent(serverId)}/tools`,
      {
        method: "GET",
        headers: { Accept: "application/json", "X-AZARK-API-KEY": guard.apiKey },
        cache: "no-store",
      }
    );
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json({ error: data?.detail || "Failed to probe MCP server tools." }, { status: res.status });
    }
    const response = NextResponse.json(data, { status: 200, headers: { "Cache-Control": "no-store" } });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json({ error: sanitizeErrorMessage(err, "MCP tool probe gateway unavailable.") }, { status: 503 });
  }
}
