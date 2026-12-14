import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

const VALID_MEMORY_TYPES = new Set(["SEMANTIC_VECTOR", "KNOWLEDGE_GRAPH", "EPISODIC_FACT"]);

export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const res = await fetch(`${guard.backendBaseUrl}/api/v1/memory/overview`, {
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
        { error: typeof data?.detail === "string" ? data.detail : `Failed to retrieve Second Brain overview (HTTP ${res.status}).` },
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
      { error: sanitizeErrorMessage(err, "Memory gateway unavailable.") },
      { status: 503 }
    );
  }
}

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "OPERATOR", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const body = await request.json().catch(() => null);
    const type = typeof body?.type === "string" ? body.type.trim() : "";
    const subject = typeof body?.subject === "string" ? body.subject.trim() : "";
    const content = typeof body?.content === "string" ? body.content.trim() : "";

    if (!VALID_MEMORY_TYPES.has(type) || !subject || subject.length > 300 || !content || content.length > 8000) {
      return NextResponse.json(
        { error: "Invalid memory node payload: valid type, subject, and content are required." },
        { status: 422 }
      );
    }

    const res = await fetch(`${guard.backendBaseUrl}/api/v1/memory/inject`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-AZARK-API-KEY": guard.apiKey,
      },
      body: JSON.stringify({ type, subject, content }),
      cache: "no-store",
    });

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: typeof data?.detail === "string" ? data.detail : "Memory injection failed." },
        { status: res.status }
      );
    }

    const response = NextResponse.json(data, { status: 200 });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Memory injection gateway unavailable.") },
      { status: 503 }
    );
  }
}
