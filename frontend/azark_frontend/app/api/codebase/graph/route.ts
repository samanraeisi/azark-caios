import { NextRequest, NextResponse } from "next/server";
import {
  guardBffRequest,
  attachSessionCookie,
  sanitizeErrorMessage,
} from "@/lib/bff/securityGuard";

const ALLOWED_QUERY_KEYS = [
  "mode",
  "labels",
  "search",
  "focus_id",
  "hops",
  "project",
  "max_nodes",
  "max_edges",
] as const;

export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const forwarded = new URLSearchParams();
    for (const key of ALLOWED_QUERY_KEYS) {
      const val = request.nextUrl.searchParams.get(key);
      if (val !== null && val.trim() !== "") {
        forwarded.set(key, val.trim());
      }
    }

    const qs = forwarded.toString();
    const targetUrl = `${guard.backendBaseUrl}/api/v1/codebase/graph${qs ? `?${qs}` : ""}`;
    const res = await fetch(targetUrl, {
      method: "GET",
      headers: {
        Accept: "application/json",
        "X-AZARK-API-KEY": guard.apiKey,
      },
      cache: "no-store",
    });

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: "Failed to load codebase knowledge graph." },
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
      { error: sanitizeErrorMessage(err, "Codebase graph gateway unavailable.") },
      { status: 503 }
    );
  }
}
