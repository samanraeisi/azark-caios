import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

/**
 * Fail-closed read-only BFF bridge for local offline Kiwix DevDocs search.
 * Only the allow-listed query parameters are forwarded to the upstream service.
 * Unauthenticated callers receive HTTP 401 and no session cookie (AZK-R17).
 */
export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const { searchParams } = request.nextUrl;
    const q = (searchParams.get("q") || "").trim();
    if (!q || q.length > 200) {
      return NextResponse.json(
        { error: "Search query 'q' parameter is required (max 200 chars)." },
        { status: 400, headers: { "Cache-Control": "no-store" } }
      );
    }

    const book = (searchParams.get("book") || "").trim().slice(0, 64);
    const rawLimit = Number(searchParams.get("limit") || "6");
    const limit = Number.isFinite(rawLimit) ? Math.min(Math.max(Math.floor(rawLimit), 1), 15) : 6;
    const rawIncludeExcerpt = (searchParams.get("include_excerpt") || "").trim().toLowerCase();
    const includeExcerpt = rawIncludeExcerpt === "true" || rawIncludeExcerpt === "1";

    const upstreamParams = new URLSearchParams({
      q,
      limit: String(limit),
      include_excerpt: String(includeExcerpt),
    });
    if (book) upstreamParams.set("book", book);

    const res = await fetch(
      `${guard.backendBaseUrl}/api/v1/knowledge/kiwix/search?${upstreamParams.toString()}`,
      {
        method: "GET",
        headers: { Accept: "application/json", "X-AZARK-API-KEY": guard.apiKey },
        cache: "no-store",
      }
    );
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: data?.detail || "Local Kiwix DevDocs search failed." },
        { status: res.status, headers: { "Cache-Control": "no-store" } }
      );
    }
    return attachSessionCookie(
      NextResponse.json(data, { status: 200, headers: { "Cache-Control": "no-store" } }),
      guard.sessionToken
    );
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Local Kiwix DevDocs service unavailable.") },
      { status: 503, headers: { "Cache-Control": "no-store" } }
    );
  }
}
