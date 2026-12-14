import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const res = await fetch(`${guard.backendBaseUrl}/api/v1/memory/promotions`, {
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
        { error: "Failed to fetch memory promotion ledger." },
        { status: res.status }
      );
    }
    return attachSessionCookie(NextResponse.json(data, { status: 200 }), guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Memory promotion gateway unavailable.") },
      { status: 503 }
    );
  }
}

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "OPERATOR", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const body = await request.json().catch(() => null);
    const subject = typeof body?.subject === "string" ? body.subject.trim() : "";
    const content = typeof body?.content === "string" ? body.content.trim() : "";
    if (!subject || !content) {
      return NextResponse.json(
        { error: "Subject and content are required." },
        { status: 422 }
      );
    }

    const res = await fetch(`${guard.backendBaseUrl}/api/v1/memory/promotions`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-AZARK-API-KEY": guard.apiKey,
      },
      body: JSON.stringify({
        subject,
        content,
        target_tier: body?.target_tier || "SEMANTIC_VECTOR",
        source_type: body?.source_type || "operator_verified",
        source_ref: body?.source_ref || "memory_explorer",
        sensitivity: body?.sensitivity || "internal",
      }),
      cache: "no-store",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: typeof data?.detail === "string" ? data.detail : "Memory promotion failed." },
        { status: res.status }
      );
    }
    return attachSessionCookie(NextResponse.json(data, { status: 200 }), guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Memory promotion gateway unavailable.") },
      { status: 503 }
    );
  }
}
