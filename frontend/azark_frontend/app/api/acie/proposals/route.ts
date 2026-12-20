import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

const NO_STORE_HEADERS = { "Cache-Control": "no-store, no-cache, must-revalidate" };
const OWNER_ID_PATTERN = /^[A-Za-z0-9._:@-]{1,160}$/;
const PROJECT_SCOPE_PATTERN = /^[A-Za-z0-9._:/@-]{1,160}$/;
const STATUS_PATTERN = /^[A-Za-z0-9_-]{1,32}$/;

export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const { searchParams } = new URL(request.url);
    const upstreamUrl = new URL(`${guard.backendBaseUrl}/api/v1/acie/proposals`);

    const ownerId = (searchParams.get("owner_id") || "").trim();
    if (ownerId) {
      if (!OWNER_ID_PATTERN.test(ownerId)) {
        return NextResponse.json({ error: "Invalid owner_id filter." }, { status: 422, headers: NO_STORE_HEADERS });
      }
      upstreamUrl.searchParams.set("owner_id", ownerId);
    }

    const projectScope = (searchParams.get("project_scope") || "").trim();
    if (projectScope) {
      if (!PROJECT_SCOPE_PATTERN.test(projectScope)) {
        return NextResponse.json({ error: "Invalid project_scope filter." }, { status: 422, headers: NO_STORE_HEADERS });
      }
      upstreamUrl.searchParams.set("project_scope", projectScope);
    }

    const proposalStatus = (searchParams.get("status") || "").trim();
    if (proposalStatus) {
      if (!STATUS_PATTERN.test(proposalStatus)) {
        return NextResponse.json({ error: "Invalid status filter." }, { status: 422, headers: NO_STORE_HEADERS });
      }
      upstreamUrl.searchParams.set("status", proposalStatus);
    }

    const res = await fetch(upstreamUrl.toString(), {
      method: "GET",
      headers: {
        Accept: "application/json",
        Authorization: `Bearer ${guard.apiKey}`,
        "X-AZARK-API-KEY": guard.apiKey,
      },
      cache: "no-store",
    });

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: typeof data?.detail === "string" ? data.detail : "Failed to retrieve ACIE skill proposals." },
        { status: res.status, headers: NO_STORE_HEADERS }
      );
    }

    const response = NextResponse.json(data, { status: 200, headers: NO_STORE_HEADERS });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "ACIE proposals gateway unavailable.") },
      { status: 503, headers: NO_STORE_HEADERS }
    );
  }
}
