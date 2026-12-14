import { NextRequest, NextResponse } from "next/server";
import {
  clearSessionCookie,
  getOwnerAuthConfiguration,
  revokeOwnerSessionToken,
  SESSION_COOKIE_NAME,
  validateBffRequestIntegrity,
} from "@/lib/bff/securityGuard";

export const runtime = "nodejs";

export async function POST(request: NextRequest) {
  const integrityFailure = validateBffRequestIntegrity(request, { requireCsrfHeader: true });
  if (integrityFailure) return integrityFailure;

  const response = NextResponse.json(
    { authenticated: false },
    { headers: { "Cache-Control": "no-store" } }
  );
  const config = getOwnerAuthConfiguration();
  const token = request.cookies.get(SESSION_COOKIE_NAME)?.value;
  if (config && token) {
    try {
      revokeOwnerSessionToken(token, config);
    } catch {
      return clearSessionCookie(
        NextResponse.json(
          { error: "The owner session could not be revoked; local access state is unavailable." },
          { status: 503, headers: { "Cache-Control": "no-store" } }
        )
      );
    }
  }
  return clearSessionCookie(response);
}
