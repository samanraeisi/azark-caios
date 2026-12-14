import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

const ALLOWED_AGENT_PATTERN = /^[a-zA-Z0-9._-]{1,64}$/;

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "OPERATOR", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const body = await request.json().catch(() => null);
    const instruction = typeof body?.instruction === "string" ? body.instruction.trim() : "";
    if (!instruction || instruction.length > 16000) {
      return NextResponse.json(
        { error: "Invalid instruction: must be 1 to 16000 characters." },
        { status: 422 }
      );
    }

    const targetAgent =
      typeof body?.target_agent === "string" && ALLOWED_AGENT_PATTERN.test(body.target_agent)
        ? body.target_agent
        : "azark-dev-01";

    const res = await fetch(`${guard.backendBaseUrl}/api/v1/instruct`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-AZARK-API-KEY": guard.apiKey,
      },
      body: JSON.stringify({ instruction, target_agent: targetAgent }),
      cache: "no-store",
    });

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: typeof data?.detail === "string" ? data.detail : "Instruction execution failed." },
        { status: res.status }
      );
    }

    const response = NextResponse.json(data, { status: 200 });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Hermes instruction gateway unavailable.") },
      { status: 503 }
    );
  }
}
