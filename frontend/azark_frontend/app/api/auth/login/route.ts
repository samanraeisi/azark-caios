import { NextRequest, NextResponse } from "next/server";
import {
  attachSessionCookie,
  createOwnerSessionToken,
  getOwnerAuthConfiguration,
  validateBffRequestIntegrity,
  verifyOwnerPassphrase,
} from "@/lib/bff/securityGuard";

export const runtime = "nodejs";

export async function POST(request: NextRequest) {
  const integrityFailure = validateBffRequestIntegrity(request, { requireCsrfHeader: true });
  if (integrityFailure) return integrityFailure;

  const config = getOwnerAuthConfiguration();
  if (!config) {
    return NextResponse.json(
      { error: "Owner login is unavailable because its local credentials are not securely configured." },
      { status: 503, headers: { "Cache-Control": "no-store" } }
    );
  }

  const body: unknown = await request.json().catch(() => null);
  const passphrase =
    body && typeof body === "object" && "passphrase" in body && typeof body.passphrase === "string"
      ? body.passphrase
      : "";
  if (!verifyOwnerPassphrase(passphrase, config)) {
    return NextResponse.json(
      { error: "Owner passphrase is invalid." },
      { status: 401, headers: { "Cache-Control": "no-store" } }
    );
  }

  const response = NextResponse.json(
    { authenticated: true, principalId: config.principalId, expiresIn: 30 * 60 },
    { status: 200, headers: { "Cache-Control": "no-store" } }
  );
  return attachSessionCookie(response, createOwnerSessionToken(config));
}
