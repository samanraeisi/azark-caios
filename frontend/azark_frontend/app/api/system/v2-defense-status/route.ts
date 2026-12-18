import { NextRequest, NextResponse } from "next/server";
import {
  attachSessionCookie,
  guardBffRequest,
  sanitizeErrorMessage,
} from "@/lib/bff/securityGuard";

export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const response = await fetch(
      `${guard.backendBaseUrl}/api/v1/system/v2-defense-status`,
      {
        method: "GET",
        headers: {
          Accept: "application/json",
          "X-AZARK-API-KEY": guard.apiKey,
        },
        cache: "no-store",
      }
    );

    if (!response.ok) {
      return NextResponse.json(
        { error: "Defense status backend request failed." },
        { status: 502, headers: { "Cache-Control": "no-store" } }
      );
    }

    let payload: unknown;
    try {
      payload = await response.json();
    } catch {
      return NextResponse.json(
        { error: "Defense status backend returned invalid JSON." },
        { status: 502, headers: { "Cache-Control": "no-store" } }
      );
    }
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
      return NextResponse.json(
        { error: "Defense status backend returned an invalid payload." },
        { status: 502, headers: { "Cache-Control": "no-store" } }
      );
    }

    const result = NextResponse.json(payload, {
      status: 200,
      headers: { "Cache-Control": "no-store, no-cache, must-revalidate" },
    });
    return attachSessionCookie(result, guard.sessionToken);
  } catch (error) {
    return NextResponse.json(
      {
        error: sanitizeErrorMessage(
          error,
          "Defense status backend is temporarily unavailable."
        ),
      },
      { status: 503, headers: { "Cache-Control": "no-store" } }
    );
  }
}
