import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

const REQUEST_ID_PATTERN = /^[a-zA-Z0-9._-]{1,128}$/;

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "OPERATOR", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const body = await request.json().catch(() => null);
    const requestId = typeof body?.request_id === "string" ? body.request_id.trim() : "";
    const decision = typeof body?.decision === "string" ? body.decision.trim().toLowerCase() : "";

    if (!requestId || !REQUEST_ID_PATTERN.test(requestId) || (decision !== "approve" && decision !== "reject")) {
      return NextResponse.json(
        { error: "Invalid payload: valid request_id and decision ('approve' | 'reject') are required." },
        { status: 422 }
      );
    }

    const payload: {
      request_id: string;
      decision: string;
      reason: string;
      step_up?: unknown;
    } = {
      request_id: requestId,
      decision,
      reason: typeof body?.reason === "string" && body.reason.trim()
        ? body.reason.trim().slice(0, 500)
        : "Decided via Operator Dashboard",
    };
    if (body.step_up !== undefined) payload.step_up = body.step_up;

    const res = await fetch(`${guard.backendBaseUrl}/api/v1/security/permissions/decision`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-AZARK-API-KEY": guard.apiKey,
      },
      body: JSON.stringify(payload),
      cache: "no-store",
    });

    const resData = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: typeof resData?.detail === "string" ? resData.detail : "Decision submission failed." },
        { status: res.status }
      );
    }

    const response = NextResponse.json(resData, { status: 200 });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "BFF communication failure with security authority.") },
      { status: 503 }
    );
  }
}
