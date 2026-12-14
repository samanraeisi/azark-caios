import { NextRequest, NextResponse } from "next/server";
import {
  initializeLocalOwnerAccount,
  isValidPrincipalId,
  validateOwnerPassphrasePolicy,
} from "@/lib/bff/ownerAuthStore";
import {
  attachSessionCookie,
  createOwnerSessionToken,
  getOwnerAuthState,
  SESSION_TTL_SECONDS,
  validateBffRequestIntegrity,
} from "@/lib/bff/securityGuard";

export const runtime = "nodejs";

export async function POST(request: NextRequest) {
  const integrityFailure = validateBffRequestIntegrity(request, { requireCsrfHeader: true });
  if (integrityFailure) return integrityFailure;

  const authState = getOwnerAuthState();
  if (authState.mode === "env") {
    return NextResponse.json(
      { error: "Owner authentication is managed by environment variables and cannot be initialized via UI." },
      { status: 409, headers: { "Cache-Control": "no-store" } }
    );
  }
  if (authState.status === "configured") {
    return NextResponse.json(
      { error: "Owner account is already configured." },
      { status: 409, headers: { "Cache-Control": "no-store" } }
    );
  }
  if (authState.status === "misconfigured") {
    return NextResponse.json(
      { error: "Local owner authentication store is unreadable or corrupted." },
      { status: 503, headers: { "Cache-Control": "no-store" } }
    );
  }

  const body = (await request.json().catch(() => null)) as {
    principalId?: unknown;
    passphrase?: unknown;
    confirmPassphrase?: unknown;
  } | null;

  const rawPrincipal = body && typeof body.principalId === "string" ? body.principalId.trim() : "";
  const passphrase = body && typeof body.passphrase === "string" ? body.passphrase : "";
  const confirmPassphrase =
    body && typeof body.confirmPassphrase === "string" ? body.confirmPassphrase : undefined;

  if (!isValidPrincipalId(rawPrincipal)) {
    return NextResponse.json(
      {
        error:
          "Owner ID must be 3-128 characters (letters, digits, '.', '_', ':', '@', '-') and not a placeholder.",
      },
      { status: 422, headers: { "Cache-Control": "no-store" } }
    );
  }

  if (confirmPassphrase === undefined || confirmPassphrase !== passphrase) {
    return NextResponse.json(
      { error: "Passphrase confirmation does not match." },
      { status: 422, headers: { "Cache-Control": "no-store" } }
    );
  }

  const policy = validateOwnerPassphrasePolicy(passphrase);
  if (!policy.ok) {
    return NextResponse.json(
      { error: policy.reason || "Passphrase does not meet security requirements." },
      { status: 422, headers: { "Cache-Control": "no-store" } }
    );
  }

  try {
    const config = initializeLocalOwnerAccount({
      principalId: rawPrincipal,
      passphrase,
    });
    const response = NextResponse.json(
      {
        authenticated: true,
        setupCompleted: true,
        principalId: config.principalId,
        expiresIn: SESSION_TTL_SECONDS,
      },
      { status: 201, headers: { "Cache-Control": "no-store" } }
    );
    return attachSessionCookie(response, createOwnerSessionToken(config));
  } catch (err) {
    if ((err as NodeJS.ErrnoException)?.code === "EEXIST") {
      return NextResponse.json(
        { error: "Owner account is already configured." },
        { status: 409, headers: { "Cache-Control": "no-store" } }
      );
    }
    return NextResponse.json(
      { error: "Failed to initialize local owner credentials." },
      { status: 500, headers: { "Cache-Control": "no-store" } }
    );
  }
}
