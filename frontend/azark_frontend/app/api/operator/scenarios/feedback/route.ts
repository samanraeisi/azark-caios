import { NextRequest, NextResponse } from "next/server";
import {
  guardBffRequest,
  attachSessionCookie,
  sanitizeErrorMessage,
} from "@/lib/bff/securityGuard";

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "OPERATOR", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const body = await request.json().catch(() => null);
    const scenarioId = typeof body?.scenario_id === "string" ? body.scenario_id.trim() : "";
    if (!scenarioId || typeof body?.accepted !== "boolean") {
      return NextResponse.json(
        { error: "Invalid feedback payload: scenario_id and boolean accepted are required." },
        { status: 422 }
      );
    }

    const res = await fetch(`${guard.backendBaseUrl}/api/v1/operator/scenarios/feedback`, {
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
      return NextResponse.json(
        {
          error:
            typeof data?.detail === "string"
              ? data.detail
              : "Failed to persist scenario feedback.",
        },
        { status: res.status }
      );
    }

    const response = NextResponse.json(data, { status: 200 });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Proactive feedback endpoint unavailable.") },
      { status: 503 }
    );
  }
}
