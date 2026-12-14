import { NextRequest, NextResponse } from "next/server";
import {
  guardBffRequest,
  attachSessionCookie,
  sanitizeErrorMessage,
} from "@/lib/bff/securityGuard";
import {
  deleteVaultNoteFromDisk,
  isValidVaultSlug,
  readSingleVaultNote,
  writeVaultNoteToDisk,
  type UpsertVaultNoteInput,
} from "@/lib/vault/vaultFs";

export const runtime = "nodejs";

type SlugRouteContext = { params: Promise<{ slug: string }> };

export async function GET(request: NextRequest, context: SlugRouteContext) {
  const guard = guardBffRequest(request, { tier: "READ" });
  if (!guard.ok) return guard.response;

  try {
    const { slug } = await context.params;
    if (!isValidVaultSlug(slug)) {
      return NextResponse.json({ error: "Invalid vault note slug." }, { status: 400 });
    }

    const note = await readSingleVaultNote(slug);
    if (!note) {
      return NextResponse.json({ error: "Vault note not found." }, { status: 404 });
    }

    const response = NextResponse.json(
      { note },
      { status: 200, headers: { "Cache-Control": "no-store" } }
    );
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Failed to read vault note.") },
      { status: 500 }
    );
  }
}

export async function PUT(request: NextRequest, context: SlugRouteContext) {
  const guard = guardBffRequest(request, { tier: "OPERATOR", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const { slug } = await context.params;
    if (!isValidVaultSlug(slug)) {
      return NextResponse.json({ error: "Invalid vault note slug." }, { status: 400 });
    }

    const body = (await request.json().catch(() => null)) as UpsertVaultNoteInput | null;
    if (!body || typeof body !== "object") {
      return NextResponse.json({ error: "Invalid update payload." }, { status: 422 });
    }

    const note = await writeVaultNoteToDisk(body, slug);
    const response = NextResponse.json(
      { note },
      { status: 200, headers: { "Cache-Control": "no-store" } }
    );
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Failed to save vault note.") },
      { status: 400 }
    );
  }
}

export async function DELETE(request: NextRequest, context: SlugRouteContext) {
  const guard = guardBffRequest(request, { tier: "OPERATOR", requireCsrfHeader: true });
  if (!guard.ok) return guard.response;

  try {
    const { slug } = await context.params;
    if (!isValidVaultSlug(slug)) {
      return NextResponse.json({ error: "Invalid vault note slug." }, { status: 400 });
    }

    const deleted = await deleteVaultNoteFromDisk(slug);
    if (!deleted) {
      return NextResponse.json({ error: "Vault note not found." }, { status: 404 });
    }

    const response = NextResponse.json(
      { deleted: true, slug },
      { status: 200, headers: { "Cache-Control": "no-store" } }
    );
    return attachSessionCookie(response, guard.sessionToken);
  } catch (err) {
    return NextResponse.json(
      { error: sanitizeErrorMessage(err, "Failed to delete vault note.") },
      { status: 500 }
    );
  }
}
