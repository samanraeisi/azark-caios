import { NextRequest, NextResponse } from "next/server";
import {
  guardBffRequest,
  attachSessionCookie,
  sanitizeErrorMessage,
} from "@/lib/bff/securityGuard";
import {
  readVaultIndexFromDisk,
  writeVaultNoteToDisk,
  type UpsertVaultNoteInput,
} from "@/lib/vault/vaultFs";

export const runtime = "nodejs";

export async function GET(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const payload = await readVaultIndexFromDisk();
    const response = NextResponse.json(payload, {
      status: 200,
      headers: { "Cache-Control": "no-store" },
    });
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Failed to read Obsidian Vault index.") },
      { status: 500 }
    );
  }
}

export async function POST(request: NextRequest) {
  const guard = guardBffRequest(request, { tier: "OPERATOR", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const body = (await request.json().catch(() => null)) as UpsertVaultNoteInput | null;
    if (!body || typeof body !== "object") {
      return NextResponse.json({ error: "Invalid vault note payload." }, { status: 422 });
    }
    if (!body.title?.trim() && !body.rawMarkdown?.trim() && !body.slug?.trim()) {
      return NextResponse.json(
        { error: "Note requires at least a title, slug, or rawMarkdown." },
        { status: 422 }
      );
    }

    const note = await writeVaultNoteToDisk(body);
    const response = NextResponse.json(
      { note },
      { status: 201, headers: { "Cache-Control": "no-store" } }
    );
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Failed to create vault note.") },
      { status: 400 }
    );
  }
}
