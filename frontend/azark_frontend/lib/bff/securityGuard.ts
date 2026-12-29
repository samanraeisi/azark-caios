import { randomBytes, createHmac, createHash, timingSafeEqual } from "crypto";
import { mkdirSync, readFileSync, writeFileSync } from "fs";
import { dirname, join } from "path";
import { NextRequest, NextResponse } from "next/server";
import {
  resolveOwnerAuthState,
  verifyConfiguredOwnerPassphrase,
  type OwnerAuthConfiguration,
  type OwnerAuthMode,
  type OwnerAuthState,
  type OwnerAuthStatus,
} from "@/lib/bff/ownerAuthStore";

export type { OwnerAuthConfiguration, OwnerAuthMode, OwnerAuthState, OwnerAuthStatus };
export type BffAuthTier = "READ" | "OPERATOR" | "ADMIN";

export interface GuardSuccess {
  ok: true;
  backendBaseUrl: string;
  apiKey: string;
  sessionToken: string;
}

export interface GuardFailure {
  ok: false;
  response: NextResponse;
}

export type GuardResult = GuardSuccess | GuardFailure;

export const SESSION_COOKIE_NAME = "azark_operator_session";
export const SESSION_TTL_SECONDS = 30 * 60;
export const CSRF_HEADER_NAME = "x-azark-requested-with";
export const CSRF_HEADER_EXPECTED = "AzarkStudioBFF";

function getAllowedOrigins(): Set<string> {
  const defaults = ["http://localhost:3000", "http://127.0.0.1:3000"];
  const extra = (process.env.AZARK_ALLOWED_ORIGINS || "")
    .split(",")
    .map((origin) => origin.trim())
    .filter(Boolean);
  return new Set([...defaults, ...extra]);
}

export function getOwnerAuthState(): OwnerAuthState {
  return resolveOwnerAuthState();
}

export function getOwnerAuthConfiguration(): OwnerAuthConfiguration | null {
  return resolveOwnerAuthState().config;
}

export function resolveBackendBaseUrl(): string | null {
  const raw = (process.env.AZARK_BACKEND_BASE_URL || "http://127.0.0.1:8000").trim();
  try {
    const parsed = new URL(raw);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return null;
    if (parsed.hostname !== "127.0.0.1" && parsed.hostname !== "localhost") return null;
    return parsed.origin;
  } catch {
    return null;
  }
}

export function resolveServerApiKey(tier: BffAuthTier): string | null {
  if (tier === "ADMIN") return (process.env.AZARK_ADMIN_KEY || "").trim() || null;
  if (tier === "OPERATOR") return (process.env.AZARK_API_KEY || "").trim() || null;
  return (process.env.AZARK_VIEWER_KEY || "").trim() || null;
}

function signature(payload: string, signingSecret: string): string {
  return createHmac("sha256", signingSecret).update(payload).digest("base64url");
}

export function createOwnerSessionToken(
  config: OwnerAuthConfiguration,
  nowMs = Date.now()
): string {
  const issuedAt = Math.floor(nowMs / 1000);
  const payload = Buffer.from(
    JSON.stringify({
      sub: config.principalId,
      iat: issuedAt,
      exp: issuedAt + SESSION_TTL_SECONDS,
      jti: randomBytes(16).toString("base64url"),
    })
  ).toString("base64url");
  return `${payload}.${signature(payload, config.signingSecret)}`;
}

export function verifyOwnerSessionToken(
  token: string | undefined,
  config: OwnerAuthConfiguration,
  nowMs = Date.now()
): boolean {
  if (!token || token.length > 2048) return false;
  const parts = token.split(".");
  if (parts.length !== 2) return false;
  const [encodedPayload, providedSignature] = parts;
  if (!encodedPayload || !/^[A-Za-z0-9_-]+$/.test(providedSignature)) return false;

  const expectedSignature = signature(encodedPayload, config.signingSecret);
  const provided = Buffer.from(providedSignature);
  const expected = Buffer.from(expectedSignature);
  if (provided.length !== expected.length || !timingSafeEqual(provided, expected)) return false;

  try {
    const payload = JSON.parse(Buffer.from(encodedPayload, "base64url").toString("utf8")) as {
      sub?: unknown;
      iat?: unknown;
      exp?: unknown;
      jti?: unknown;
    };
    const now = Math.floor(nowMs / 1000);
    const valid =
      payload.sub === config.principalId &&
      Number.isSafeInteger(payload.iat) &&
      Number.isSafeInteger(payload.exp) &&
      (payload.iat as number) <= now + 60 &&
      (payload.exp as number) > now &&
      (payload.exp as number) - (payload.iat as number) <= SESSION_TTL_SECONDS &&
      typeof payload.jti === "string" &&
      /^[A-Za-z0-9_-]{20,}$/.test(payload.jti);
    return valid && !isSessionRevoked(payload.jti as string, config.revocationDirectory);
  } catch {
    return false;
  }
}

function revocationFilePath(sessionId: string, directory: string): string {
  const fileName = createHash("sha256").update(sessionId).digest("hex");
  return join(directory, `${fileName}.revoked`);
}

function isSessionRevoked(sessionId: string, directory: string): boolean {
  try {
    readFileSync(revocationFilePath(sessionId, directory));
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code !== "ENOENT";
  }
}

export function revokeOwnerSessionToken(token: string, config: OwnerAuthConfiguration): void {
  if (!verifyOwnerSessionToken(token, config)) return;
  const encodedPayload = token.split(".")[0];
  const payload = JSON.parse(Buffer.from(encodedPayload, "base64url").toString("utf8")) as {
    jti: string;
  };
  const filePath = revocationFilePath(payload.jti, config.revocationDirectory);
  mkdirSync(dirname(filePath), { recursive: true, mode: 0o700 });
  try {
    writeFileSync(filePath, "revoked", { flag: "wx", mode: 0o600 });
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
  }
}

export function verifyOwnerPassphrase(
  providedPassphrase: string,
  config: OwnerAuthConfiguration
): boolean {
  return verifyConfiguredOwnerPassphrase(providedPassphrase, config);
}

export function validateBffRequestIntegrity(
  request: NextRequest,
  options: { requireCsrfHeader?: boolean; skipCsrfHeader?: boolean } = {}
): NextResponse | null {
  const allowedOrigins = getAllowedOrigins();
  const secFetchSite = request.headers.get("sec-fetch-site");
  if (secFetchSite && secFetchSite !== "same-origin" && secFetchSite !== "none") {
    return NextResponse.json(
      { error: "Cross-site request blocked by BFF security policy." },
      { status: 403 }
    );
  }

  const originHeader = request.headers.get("origin");
  if (originHeader) {
    if (!allowedOrigins.has(originHeader)) {
      return NextResponse.json(
        { error: "Untrusted Origin blocked by BFF security policy." },
        { status: 403 }
      );
    }
  } else {
    const refererHeader = request.headers.get("referer");
    if (refererHeader) {
      try {
        if (!allowedOrigins.has(new URL(refererHeader).origin)) {
          return NextResponse.json(
            { error: "Untrusted Referer blocked by BFF security policy." },
            { status: 403 }
          );
        }
      } catch {
        return NextResponse.json({ error: "Malformed Referer header." }, { status: 403 });
      }
    }
  }

  if (!options.skipCsrfHeader) {
    const csrfFailure = validateBffCsrfHeader(request, options);
    if (csrfFailure) return csrfFailure;
  }
  return null;
}

function validateBffCsrfHeader(
  request: NextRequest,
  options: { requireCsrfHeader?: boolean }
): NextResponse | null {
  const isMutating = request.method !== "GET" && request.method !== "HEAD";
  if ((isMutating || options.requireCsrfHeader) &&
      request.headers.get(CSRF_HEADER_NAME) !== CSRF_HEADER_EXPECTED) {
    return NextResponse.json(
      { error: "Missing or invalid anti-CSRF header (X-AZARK-Requested-With)." },
      { status: 403 }
    );
  }
  return null;
}

export function guardBffRequest(
  request: NextRequest,
  options: { tier: BffAuthTier; requireCsrfHeader?: boolean }
): GuardResult {
  const integrityFailure = validateBffRequestIntegrity(request, {
    ...options,
    skipCsrfHeader: true,
  });
  if (integrityFailure) return { ok: false, response: integrityFailure };

  const ownerAuth = getOwnerAuthConfiguration();
  const sessionToken = request.cookies.get(SESSION_COOKIE_NAME)?.value;
  if (!sessionToken || !ownerAuth || !verifyOwnerSessionToken(sessionToken, ownerAuth)) {
    return {
      ok: false,
      response: NextResponse.json({ error: "Owner authentication is required." }, { status: 401 }),
    };
  }

  const csrfFailure = validateBffCsrfHeader(request, options);
  if (csrfFailure) return { ok: false, response: csrfFailure };

  const backendBaseUrl = resolveBackendBaseUrl();
  if (!backendBaseUrl) {
    return {
      ok: false,
      response: NextResponse.json({ error: "BFF upstream target misconfigured." }, { status: 503 }),
    };
  }

  const apiKey = resolveServerApiKey(options.tier);
  if (!apiKey) {
    return {
      ok: false,
      response: NextResponse.json(
        { error: "Server authorization credentials are not configured." },
        { status: 503 }
      ),
    };
  }

  return { ok: true, backendBaseUrl, apiKey, sessionToken };
}

export function attachSessionCookie(response: NextResponse, sessionToken: string): NextResponse {
  response.cookies.set(SESSION_COOKIE_NAME, sessionToken, {
    httpOnly: true,
    sameSite: "strict",
    secure: process.env.NODE_ENV === "production",
    path: "/",
    maxAge: SESSION_TTL_SECONDS,
  });
  return response;
}

export function clearSessionCookie(response: NextResponse): NextResponse {
  response.cookies.set(SESSION_COOKIE_NAME, "", {
    httpOnly: true,
    sameSite: "strict",
    secure: process.env.NODE_ENV === "production",
    path: "/",
    maxAge: 0,
    expires: new Date(0),
  });
  return response;
}

const UPSTREAM_TIMEOUT_ERROR_NAMES = new Set([
  "AbortError",
  "TimeoutError",
  "HeadersTimeoutError",
  "BodyTimeoutError",
]);

const UPSTREAM_TIMEOUT_ERROR_CODES = new Set([
  "UND_ERR_HEADERS_TIMEOUT",
  "UND_ERR_BODY_TIMEOUT",
]);

function matchesTimeoutErrorShape(value: unknown): boolean {
  if (!value || typeof value !== "object") return false;
  const record = value as { name?: unknown; code?: unknown };
  if (typeof record.name === "string" && UPSTREAM_TIMEOUT_ERROR_NAMES.has(record.name)) {
    return true;
  }
  if (typeof record.code === "string" && UPSTREAM_TIMEOUT_ERROR_CODES.has(record.code)) {
    return true;
  }
  return false;
}

export function isUpstreamTimeoutError(err: unknown): boolean {
  if (!err || typeof err !== "object") return false;
  if (matchesTimeoutErrorShape(err)) return true;
  const cause = (err as { cause?: unknown }).cause;
  return matchesTimeoutErrorShape(cause);
}

export function sanitizeErrorMessage(err: unknown, fallback: string): string {
  if (isUpstreamTimeoutError(err)) return "Upstream request timed out.";
  return fallback;
}
