import http from "node:http";
import https from "node:https";
import { NextRequest, NextResponse } from "next/server";
import {
  guardBffRequest,
  attachSessionCookie,
  isUpstreamTimeoutError,
  sanitizeErrorMessage,
} from "@/lib/bff/securityGuard";

const ALLOWED_ACTIONS = new Set(["resume", "cancel", "boost", "retry"]);
const VALID_ID_PATTERN = /^[a-zA-Z0-9._-]{1,128}$/;
// Cover backend's 600s AirLLM timeout while bypassing Node.js/undici's 300s headersTimeout.
const BOOST_UPSTREAM_TIMEOUT_MS = 660_000;
const NO_STORE_HEADERS = { "Cache-Control": "no-store" };

interface UpstreamJsonResponse {
  status: number;
  ok: boolean;
  data: Record<string, unknown>;
}

function createTimeoutError(timeoutMs: number): Error {
  const err = new Error(`Upstream request timed out after ${timeoutMs}ms.`);
  err.name = "TimeoutError";
  return err;
}

function postJsonWithNodeTimeout(
  targetUrl: string,
  headers: Record<string, string>,
  body: string,
  timeoutMs: number
): Promise<UpstreamJsonResponse> {
  return new Promise((resolve, reject) => {
    const parsed = new URL(targetUrl);
    const transport = parsed.protocol === "https:" ? https : http;
    const payload = Buffer.from(body, "utf8");
    let settled = false;

    const finishResolve = (value: UpstreamJsonResponse) => {
      if (settled) return;
      settled = true;
      resolve(value);
    };
    const finishReject = (err: Error) => {
      if (settled) return;
      settled = true;
      reject(err);
    };

    const req = transport.request(
      parsed,
      {
        method: "POST",
        headers: {
          ...headers,
          "Content-Length": String(payload.byteLength),
          "Cache-Control": "no-store",
        },
        timeout: timeoutMs,
      },
      (res) => {
        const chunks: Buffer[] = [];
        res.on("data", (chunk: Buffer | string) => {
          chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
        });
        res.on("error", (err) => {
          finishReject(err instanceof Error ? err : new Error(String(err)));
        });
        res.on("aborted", () => {
          finishReject(new Error("Upstream response aborted."));
        });
        res.on("end", () => {
          const status = res.statusCode ?? 502;
          const raw = Buffer.concat(chunks).toString("utf8");
          let parsedData: Record<string, unknown> = {};
          if (raw) {
            try {
              const candidate: unknown = JSON.parse(raw);
              if (candidate && typeof candidate === "object" && !Array.isArray(candidate)) {
                parsedData = candidate as Record<string, unknown>;
              }
            } catch {
              parsedData = {};
            }
          }
          finishResolve({ status, ok: status >= 200 && status < 300, data: parsedData });
        });
      }
    );

    req.setTimeout(timeoutMs, () => {
      const timeoutError = createTimeoutError(timeoutMs);
      req.destroy(timeoutError);
      finishReject(timeoutError);
    });
    req.on("error", (err) => {
      finishReject(err instanceof Error ? err : new Error(String(err)));
    });

    req.write(payload);
    req.end();
  });
}

export async function POST(
  request: NextRequest,
  context: { params: Promise<{ taskId: string; action: string }> }
) {
  const guard = guardBffRequest(request, { tier: "OPERATOR", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const { taskId, action } = await context.params;
    if (!VALID_ID_PATTERN.test(taskId) || !ALLOWED_ACTIONS.has(action)) {
      return NextResponse.json(
        { error: "Invalid task ID or action." },
        { status: 400, headers: NO_STORE_HEADERS }
      );
    }

    const body = await request.json().catch(() => ({}));
    const targetUrl = `${guard.backendBaseUrl}/api/v1/operator/tasks/${encodeURIComponent(taskId)}/${action}`;
    const upstreamHeaders = {
      "Content-Type": "application/json",
      Accept: "application/json",
      "X-AZARK-API-KEY": guard.apiKey,
    };
    const serializedBody = JSON.stringify(body || {});

    let upstream: UpstreamJsonResponse;
    if (action === "boost") {
      upstream = await postJsonWithNodeTimeout(
        targetUrl,
        upstreamHeaders,
        serializedBody,
        BOOST_UPSTREAM_TIMEOUT_MS
      );
    } else {
      const res = await fetch(targetUrl, {
        method: "POST",
        headers: upstreamHeaders,
        body: serializedBody,
        cache: "no-store",
      });
      const parsed: unknown = await res.json().catch(() => ({}));
      const data =
        parsed && typeof parsed === "object" && !Array.isArray(parsed)
          ? (parsed as Record<string, unknown>)
          : {};
      upstream = { status: res.status, ok: res.ok, data };
    }

    if (!upstream.ok) {
      return NextResponse.json(
        {
          error:
            typeof upstream.data?.detail === "string"
              ? upstream.data.detail
              : `Operator ${action} failed.`,
        },
        { status: upstream.status, headers: NO_STORE_HEADERS }
      );
    }

    const response = NextResponse.json(upstream.data, {
      status: 200,
      headers: NO_STORE_HEADERS,
    });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    const status = isUpstreamTimeoutError(err) ? 504 : 503;
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Operator action gateway unavailable.") },
      { status, headers: NO_STORE_HEADERS }
    );
  }
}
