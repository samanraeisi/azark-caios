import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const { searchParams } = new URL(request.url);
    const limit = searchParams.get("limit") || "25";
    const offset = searchParams.get("offset") || "0";

    const res = await fetch(
      `${guard.backendBaseUrl}/api/v1/operator/tasks?limit=${encodeURIComponent(limit)}&offset=${encodeURIComponent(offset)}`,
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
        { error: typeof data?.detail === "string" ? data.detail : "Failed to list operator tasks." },
        { status: res.status }
      );
    }

    const response = NextResponse.json(data, { status: 200 });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Operator runtime unavailable.") },
      { status: 503 }
    );
  }
}

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "OPERATOR", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const body = await request.json().catch(() => null);
    const instruction = typeof body?.instruction === "string" ? body.instruction.trim() : "";
    if (!instruction || instruction.length > 8000) {
      return NextResponse.json(
        { error: "Invalid instruction: must be 1 to 8000 characters." },
        { status: 422 }
      );
    }

    const sessionId =
      typeof body?.session_id === "string" && body.session_id.trim()
        ? body.session_id.trim().slice(0, 255)
        : "operator-lite-session";
    const requireVerification = body?.require_verification !== false;

    const res = await fetch(`${guard.backendBaseUrl}/api/v1/operator/tasks`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-AZARK-API-KEY": guard.apiKey,
      },
      body: JSON.stringify({
        instruction,
        session_id: sessionId,
        require_verification: requireVerification,
      }),
      cache: "no-store",
    });

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: typeof data?.detail === "string" ? data.detail : "Operator task submission failed." },
        { status: res.status }
      );
    }

    const response = NextResponse.json(data, { status: 200 });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Operator gateway unavailable.") },
      { status: 503 }
    );
  }
}
