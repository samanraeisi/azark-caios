import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const body = await request.json().catch(() => null);
    const query = typeof body?.query === "string" ? body.query.trim() : "";
    if (!query) {
      return NextResponse.json({ error: "Query is required." }, { status: 422 });
    }

    const res = await fetch(`${guard.backendBaseUrl}/api/v1/memory/resolve-context`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-AZARK-API-KEY": guard.apiKey,
      },
      body: JSON.stringify({
        query,
        depth: body?.depth || "L1",
        limit: body?.limit || 4,
        include_kiwix: body?.include_kiwix ?? true,
        include_code: body?.include_code ?? true,
      }),
      cache: "no-store",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: "Progressive context resolution failed." },
        { status: res.status }
      );
    }
    return attachSessionCookie(NextResponse.json(data, { status: 200 }), guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Context resolver gateway unavailable.") },
      { status: 503 }
    );
  }
}
