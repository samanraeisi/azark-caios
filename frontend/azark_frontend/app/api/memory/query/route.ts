import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

const VALID_MEMORY_TYPES = new Set(["SEMANTIC_VECTOR", "KNOWLEDGE_GRAPH", "EPISODIC_FACT"]);

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const body = await request.json().catch(() => null);
    const query = typeof body?.query === "string" ? body.query.trim() : "";
    if (!query || query.length > 1000) {
      return NextResponse.json(
        { error: "Invalid query: must be 1 to 1000 characters." },
        { status: 422 }
      );
    }

    const rawLimit = Number(body?.limit ?? 10);
    const limit = Number.isFinite(rawLimit) ? Math.min(Math.max(Math.floor(rawLimit), 1), 50) : 10;
    const memoryType =
      typeof body?.memory_type === "string" && VALID_MEMORY_TYPES.has(body.memory_type)
        ? body.memory_type
        : undefined;

    const res = await fetch(`${guard.backendBaseUrl}/api/v1/memory/query`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-AZARK-API-KEY": guard.apiKey,
      },
      body: JSON.stringify({ query, limit, memory_type: memoryType }),
      cache: "no-store",
    });

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: "Hybrid memory query failed." },
        { status: res.status }
      );
    }

    const response = NextResponse.json(data, { status: 200 });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Memory query gateway unavailable.") },
      { status: 503 }
    );
  }
}
