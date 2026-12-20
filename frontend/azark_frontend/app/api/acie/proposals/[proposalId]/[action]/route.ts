import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest, attachSessionCookie, sanitizeErrorMessage } from "@/lib/bff/securityGuard";

const NO_STORE_HEADERS = { "Cache-Control": "no-store, no-cache, must-revalidate" };
const VALID_ACTIONS = new Set(["promote", "revoke"]);
const PROPOSAL_ID_PATTERN = /^[A-Za-z0-9._:-]{1,160}$/;
const SHA256_PATTERN = /^[a-fA-F0-9]{64}$/;

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export async function POST(
  request: NextRequest,
  context: { params: Promise<{ proposalId: string; action: string }> }
) {
  const guard = guardBffRequest(request, { tier: "ADMIN", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const { proposalId, action } = await context.params;
    if (!VALID_ACTIONS.has(action)) {
      return NextResponse.json(
        { error: "Unsupported ACIE proposal governance action." },
        { status: 404, headers: NO_STORE_HEADERS }
      );
    }

    if (!PROPOSAL_ID_PATTERN.test(proposalId) || proposalId.includes("..")) {
      return NextResponse.json(
        { error: "Invalid ACIE proposal identifier." },
        { status: 400, headers: NO_STORE_HEADERS }
      );
    }

    const rawBody: unknown = await request.json().catch(() => null);
    if (!isPlainRecord(rawBody) || rawBody.confirmed !== true) {
      return NextResponse.json(
        { error: "Explicit operator confirmation (confirmed: true) is required." },
        { status: 422, headers: NO_STORE_HEADERS }
      );
    }

    // Fail-closed: require a signed FounderGate JSON object; never accept boolean-only approval.
    const candidateArtifact = rawBody.founder_artifact ?? rawBody.founder_approval;
    if (!isPlainRecord(candidateArtifact) || Object.keys(candidateArtifact).length === 0) {
      return NextResponse.json(
        { error: "FounderGate signed approval artifact object is required (boolean-only approval is rejected)." },
        { status: 403, headers: NO_STORE_HEADERS }
      );
    }

    let manifestSha256: string | undefined;
    if (rawBody.manifest_sha256 !== undefined && rawBody.manifest_sha256 !== null && rawBody.manifest_sha256 !== "") {
      if (typeof rawBody.manifest_sha256 !== "string" || !SHA256_PATTERN.test(rawBody.manifest_sha256.trim())) {
        return NextResponse.json(
          { error: "manifest_sha256 must be a valid 64-character hex digest." },
          { status: 422, headers: NO_STORE_HEADERS }
        );
      }
      manifestSha256 = rawBody.manifest_sha256.trim().toLowerCase();
    }

    let reason = "";
    if (rawBody.reason !== undefined && rawBody.reason !== null) {
      if (typeof rawBody.reason !== "string" || rawBody.reason.trim().length > 500) {
        return NextResponse.json(
          { error: "reason must be a string up to 500 characters." },
          { status: 422, headers: NO_STORE_HEADERS }
        );
      }
      reason = rawBody.reason.trim();
    }

    const upstreamPayload: Record<string, unknown> = {
      founder_artifact: candidateArtifact,
      owner_approved: false,
      reason,
    };
    if (manifestSha256) {
      upstreamPayload.manifest_sha256 = manifestSha256;
    }

    const res = await fetch(
      `${guard.backendBaseUrl}/api/v1/acie/proposals/${encodeURIComponent(proposalId)}/${action}`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          Authorization: `Bearer ${guard.apiKey}`,
          "X-AZARK-API-KEY": guard.apiKey,
        },
        body: JSON.stringify(upstreamPayload),
        cache: "no-store",
      }
    );

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return NextResponse.json(
        { error: typeof data?.detail === "string" ? data.detail : `ACIE proposal ${action} failed.` },
        { status: res.status, headers: NO_STORE_HEADERS }
      );
    }

    const response = NextResponse.json(data, { status: 200, headers: NO_STORE_HEADERS });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "ACIE governance gateway unavailable.") },
      { status: 503, headers: NO_STORE_HEADERS }
    );
  }
}
