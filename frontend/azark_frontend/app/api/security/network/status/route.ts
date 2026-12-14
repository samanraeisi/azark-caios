import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

const VALID_PROFILES = new Set(["open_bridge", "sentinel_egress", "isolated"]);
const TASK_ID_PATTERN = /^[a-zA-Z0-9._-]{1,64}$/;

export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const { searchParams } = new URL(request.url);
    const upstreamUrl = new URL(`${guard.backendBaseUrl}/api/nexus/security/network/status`);

    const profile = (searchParams.get("profile") || "").trim().toLowerCase();
    if (profile) {
      if (!VALID_PROFILES.has(profile)) {
        return NextResponse.json({ error: "Invalid profile filter." }, { status: 422 });
      }
      upstreamUrl.searchParams.set("profile", profile);
    }

    const taskId = (searchParams.get("task_id") || "").trim();
    if (taskId) {
      if (!TASK_ID_PATTERN.test(taskId)) {
        return NextResponse.json({ error: "Invalid task_id filter." }, { status: 422 });
      }
      upstreamUrl.searchParams.set("task_id", taskId);
    }

    const rawLimit = Number(searchParams.get("limit") || "25");
    const limit = Number.isFinite(rawLimit) ? Math.min(Math.max(Math.floor(rawLimit), 1), 100) : 25;
    upstreamUrl.searchParams.set("limit", String(limit));

    const res = await fetch(upstreamUrl.toString(), {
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
        { error: "Failed to retrieve Sentinel network posture." },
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
      { error: sanitizeErrorMessage(err, "Sentinel status gateway unavailable.") },
      { status: 503 }
    );
  }
}
