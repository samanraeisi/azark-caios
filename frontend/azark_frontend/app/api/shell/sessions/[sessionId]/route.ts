import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

const SESSION_ID_RE = /^sh-[a-f0-9]{6,16}$/;

export async function DELETE(
  request: NextRequest,
  context: { params: Promise<{ sessionId: string }> }
) {
  const guard = guardBffRequest(request, { tier: "OPERATOR", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  const { sessionId } = await context.params;
  if (!SESSION_ID_RE.test(sessionId)) {
    return NextResponse.json({ error: "Invalid shell session_id format." }, { status: 400 });
  }

  try {
    const res = await fetch(
      `${guard.backendBaseUrl}/api/v1/shell/sessions/${encodeURIComponent(sessionId)}`,
      {
        method: "DELETE",
        headers: { Accept: "application/json", "X-AZARK-API-KEY": guard.apiKey },
        cache: "no-store",
      }
    );
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: data?.detail || "Failed to terminate shell session." },
        { status: res.status }
      );
    }
    return attachSessionCookie(
      NextResponse.json(data, { status: 200, headers: { "Cache-Control": "no-store" } }),
      guard.sessionToken
    );
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Failed to reach AZARK Shell backend.") },
      { status: 503 }
    );
  }
}
