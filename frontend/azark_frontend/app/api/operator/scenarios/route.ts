import { NextRequest, NextResponse } from "next/server";
import {
  guardBffRequest,
  attachSessionCookie,
  sanitizeErrorMessage,
} from "@/lib/bff/securityGuard";

export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const { searchParams } = new URL(request.url);
    const limit = searchParams.get("limit") || "4";
    const exclude = searchParams.get("exclude") || "";
    const useSystemOne = searchParams.get("use_system_one") === "true" ? "true" : "false";

    const qs = new URLSearchParams({
      limit,
      use_system_one: useSystemOne,
    });
    if (exclude.trim()) {
      qs.set("exclude", exclude.trim().slice(0, 600));
    }

    const res = await fetch(
      `${guard.backendBaseUrl}/api/v1/operator/scenarios?${qs.toString()}`,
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
        {
          error:
            typeof data?.detail === "string"
              ? data.detail
              : "Failed to fetch live proactive scenarios.",
        },
        { status: res.status }
      );
    }

    const response = NextResponse.json(data, { status: 200 });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Proactive observer runtime unavailable.") },
      { status: 503 }
    );
  }
}
