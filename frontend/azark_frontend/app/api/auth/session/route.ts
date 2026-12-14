import { NextRequest, NextResponse } from "next/server";
import {
  getOwnerAuthState,
  SESSION_COOKIE_NAME,
  validateBffRequestIntegrity,
  verifyOwnerSessionToken,
} from "@/lib/bff/securityGuard";

export const runtime = "nodejs";

export async function GET(request: NextRequest) {
  const integrityFailure = validateBffRequestIntegrity(request);
  if (integrityFailure) return integrityFailure;

  const authState = getOwnerAuthState();
  if (authState.status === "needs_setup") {
    return NextResponse.json(
      {
        authenticated: false,
        setupRequired: true,
        authMode: authState.mode,
        error: "First-run owner setup is required.",
      },
      { status: 503, headers: { "Cache-Control": "no-store" } }
    );
  }

  if (!authState.config) {
    return NextResponse.json(
      {
        authenticated: false,
        setupRequired: false,
        authMode: authState.mode,
        error: "Owner authentication is not configured securely.",
      },
      { status: 503, headers: { "Cache-Control": "no-store" } }
    );
  }

  const token = request.cookies.get(SESSION_COOKIE_NAME)?.value;
  if (!verifyOwnerSessionToken(token, authState.config)) {
    return NextResponse.json(
      { authenticated: false },
      { status: 401, headers: { "Cache-Control": "no-store" } }
    );
  }

  return NextResponse.json(
    { authenticated: true, principalId: authState.config.principalId },
    { headers: { "Cache-Control": "no-store" } }
  );
}
