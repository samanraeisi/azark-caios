import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

const ALLOWED_ACTIONS = new Set(["resume", "cancel", "boost", "retry"]);
const VALID_ID_PATTERN = /^[a-zA-Z0-9._-]{1,128}$/;

export async function POST(
  request: NextRequest,
  context: { params: Promise<{ taskId: string; action: string }> }
) {
  const guard = guardBffRequest(request, { tier: "OPERATOR", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const { taskId, action } = await context.params;
    if (!VALID_ID_PATTERN.test(taskId) || !ALLOWED_ACTIONS.has(action)) {
      return NextResponse.json({ error: "Invalid task ID or action." }, { status: 400 });
    }

    const body = await request.json().catch(() => ({}));
    const res = await fetch(
      `${guard.backendBaseUrl}/api/v1/operator/tasks/${encodeURIComponent(taskId)}/${action}`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          "X-AZARK-API-KEY": guard.apiKey,
        },
        body: JSON.stringify(body || {}),
        cache: "no-store",
      }
    );

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: typeof data?.detail === "string" ? data.detail : `Operator ${action} failed.` },
        { status: res.status }
      );
    }

    const response = NextResponse.json(data, { status: 200 });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Operator action gateway unavailable.") },
      { status: 503 }
    );
  }
}
