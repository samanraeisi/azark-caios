import { NextRequest, NextResponse } from "next/server";
import {
  guardBffRequest,
  attachSessionCookie,
  sanitizeErrorMessage,
} from "@/lib/bff/securityGuard";
import {
  buildOfflineCognitiveStatus,
  normalizeCognitiveStatus,
} from "@/lib/cognitive/normalize";

const NO_STORE_HEADERS = { "Cache-Control": "no-store, no-cache, must-revalidate" };
const UPSTREAM_TIMEOUT_MS = 5000;

export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), UPSTREAM_TIMEOUT_MS);

  try {
    const res = await fetch(`${guard.backendBaseUrl}/api/v1/cognitive/status`, {
      method: "GET",
      headers: {
        Accept: "application/json",
        Authorization: `Bearer ${guard.apiKey}`,
        "X-AZARK-API-KEY": guard.apiKey,
      },
      cache: "no-store",
      signal: controller.signal,
    });

    const data = await res.json().catch(() => null);
    if (!res.ok) {
      const errorMessage =
        data && typeof data === "object" && typeof (data as Record<string, unknown>).detail === "string"
          ? String((data as Record<string, unknown>).detail)
          : "Failed to read cognitive engine status.";
      return NextResponse.json(
        {
          ...buildOfflineCognitiveStatus(`upstream_http_${res.status}`, errorMessage),
          error: errorMessage,
        },
        { status: res.status, headers: NO_STORE_HEADERS }
      );
    }

    const normalized = normalizeCognitiveStatus(data);
    const response = NextResponse.json(normalized, {
      status: 200,
      headers: NO_STORE_HEADERS,
    });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    const errorMessage = sanitizeErrorMessage(err, "Cognitive engine status gateway unavailable.");
    const reason = err instanceof Error && err.name === "AbortError" ? "upstream_timeout" : "backend_unreachable";
    return NextResponse.json(
      {
        ...buildOfflineCognitiveStatus(reason, errorMessage),
        error: errorMessage,
      },
      { status: 503, headers: NO_STORE_HEADERS }
    );
  } finally {
    clearTimeout(timer);
  }
}
