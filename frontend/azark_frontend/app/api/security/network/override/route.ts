import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

const VALID_PROFILES = new Set(["open_bridge", "sentinel_egress", "isolated"]);

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "ADMIN", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const body = await request.json().catch(() => null);
    if (!body || body.confirmed !== true) {
      return NextResponse.json(
        { error: "Explicit operator confirmation (confirmed: true) is required for network override." },
        { status: 422 }
      );
    }

    const clearOverride = body.clear_override === true;
    const overrideProfile =
      typeof body.override_profile === "string" ? body.override_profile.trim().toLowerCase() : undefined;

    if (!clearOverride && (!overrideProfile || !VALID_PROFILES.has(overrideProfile))) {
      return NextResponse.json(
        { error: "Invalid network override payload." },
        { status: 422 }
      );
    }

    const res = await fetch(`${guard.backendBaseUrl}/api/nexus/security/network/override`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        Authorization: `Bearer ${guard.apiKey}`,
        "X-AZARK-API-KEY": guard.apiKey,
      },
      body: JSON.stringify(
        clearOverride ? { clear_override: true } : { override_profile: overrideProfile }
      ),
      cache: "no-store",
    });

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: typeof data?.detail === "string" ? data.detail : "Network policy override failed." },
        { status: res.status }
      );
    }

    const response = NextResponse.json(data, { status: 200 });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Sentinel override gateway unavailable.") },
      { status: 503 }
    );
  }
}
