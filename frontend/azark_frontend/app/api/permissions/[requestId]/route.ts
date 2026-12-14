import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

const REQUEST_ID_PATTERN = /^[a-zA-Z0-9._-]{1,128}$/;

export async function GET(
  request: NextRequest,
  context: { params: Promise<{ requestId: string }> }
) {
  const guard = guardBffRequest(request, { tier: "OPERATOR" });
  if (!guard.ok) return guard.response;

  try {
    const { requestId } = await context.params;
    if (!requestId || !REQUEST_ID_PATTERN.test(requestId)) {
      return NextResponse.json({ error: "Invalid or missing requestId." }, { status: 400 });
    }

    const res = await fetch(
      `${guard.backendBaseUrl}/api/v1/security/permissions/${encodeURIComponent(requestId)}`,
      {
        method: "GET",
        headers: {
          Accept: "application/json",
          "X-AZARK-API-KEY": guard.apiKey,
        },
        cache: "no-store",
      }
    );

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: typeof data?.detail === "string" ? data.detail : "Request not found or access denied." },
        { status: res.status }
      );
    }

    const response = NextResponse.json(data, {
      status: 200,
      headers: { "Cache-Control": "no-store, no-cache, must-revalidate" },
    });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Failed to query approval detail.") },
      { status: 503 }
    );
  }
}
