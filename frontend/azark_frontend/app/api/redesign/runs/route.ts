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
    const qs = request.nextUrl.searchParams.toString();
    const response = await fetch(
      `${guard.backendBaseUrl}/api/v1/redesign/runs${qs ? `?${qs}` : ""}`,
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
        { error: "Redesign runs backend request failed." },
        { status: 502, headers: { "Cache-Control": "no-store" } }
      );
    }

    let payload: unknown;
    try {
      payload = await response.json();
    } catch {
      return NextResponse.json(
        { error: "Redesign runs backend returned invalid JSON." },
        { status: 502, headers: { "Cache-Control": "no-store" } }
      );
    }
    if (!payload || typeof payload !== "object") {
      return NextResponse.json(
        { error: "Redesign runs backend returned an invalid payload." },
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
          "Redesign runs backend is temporarily unavailable."
        ),
      },
      { status: 503, headers: { "Cache-Control": "no-store" } }
    );
  }
}

export async function POST(request: NextRequest) {
  const baseGuard = guardBffRequest(request, { tier: "OPERATOR" });
  if (!baseGuard.ok) return baseGuard.response;

  try {
    const body = await request.json().catch(() => null);
    if (body === null || typeof body !== "object" || Array.isArray(body)) {
      return NextResponse.json(
        { error: "Invalid JSON body." },
        { status: 400, headers: { "Cache-Control": "no-store" } }
      );
    }

    const isLiveEdit = (body as Record<string, unknown>).dry_run === false;
    const guard = isLiveEdit
      ? guardBffRequest(request, { tier: "ADMIN" })
      : baseGuard;
    if (!guard.ok) return guard.response;

    const response = await fetch(`${guard.backendBaseUrl}/api/v1/redesign/runs`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-AZARK-API-KEY": guard.apiKey,
      },
      body: JSON.stringify(body),
      cache: "no-store",
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      return NextResponse.json(
        { error: data?.detail || data?.error || "Failed to start redesign run." },
        { status: response.status, headers: { "Cache-Control": "no-store" } }
      );
    }
    return attachSessionCookie(
      NextResponse.json(data, {
        status: response.status,
        headers: { "Cache-Control": "no-store" },
      }),
      guard.sessionToken
    );
  } catch (error) {
    return NextResponse.json(
      {
        error: sanitizeErrorMessage(
          error,
          "Redesign runs backend is temporarily unavailable."
        ),
      },
      { status: 503, headers: { "Cache-Control": "no-store" } }
    );
  }
}
