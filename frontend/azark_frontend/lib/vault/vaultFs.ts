import fs from "node:fs/promises";
import path from "node:path";
import crypto from "node:crypto";
import {
  buildVaultIndex,
  parseVaultMarkdown,
  serializeVaultMarkdown,
  slugifyVaultTitle,
  type VaultConfidence,
  type VaultFrontmatter,
  type VaultIndex,
  type VaultNoteRecord,
  type VaultNoteType,
} from "@/lib/vault/vaultEngine";

const SLUG_PATTERN = /^[a-z0-9][a-z0-9_-]{0,95}$/i;

export function getVaultRootDir(): string {
  const configured = process.env.AZARK_VAULT_DIR?.trim();
  if (configured) {
    return path.resolve(configured);
  }
  return path.resolve(process.cwd(), "../../backend/azark_backend/azark_data/vault");
}

export function isValidVaultSlug(slug: string): boolean {
  return SLUG_PATTERN.test(slug);
}

export function resolveNoteFilePath(slug: string): string {
  if (!isValidVaultSlug(slug)) {
    throw new Error("Invalid vault note slug.");
  }
  const root = getVaultRootDir();
  const resolved = path.resolve(root, `${slug}.md`);
  if (!resolved.startsWith(root + path.sep)) {
    throw new Error("Path traversal blocked.");
  }
  return resolved;
}

const STARTER_NOTES: Array<{ slug: string; frontmatter: Omit<VaultFrontmatter, "updated_at">; body: string }> = [
  {
    slug: "azark-architecture",
    frontmatter: {
      id: "azark-architecture",
      title: "AZARK Architecture",
      type: "architecture_decision",
      aliases: ["معماری آزارک", "AZARK OS Core", "Zero-VRAM Frontend"],
      tags: ["architecture", "zero-vram", "obsidian-vault"],
      confidence: "verified",
      source_task_id: null,
      evidence_refs: ["frontend/azark_frontend/app/page.tsx", "backend/azark_backend/api/server.py"],
    },
    body: `# AZARK Architecture

AZARK OS combines a local FastAPI orchestration kernel with a strict **Zero-VRAM** Next.js frontend.

## Core Design Principles
- **Deterministic Execution:** Every mutating tool call passes through [[Sentinel PolicyGate]] before touching disk or hardware.
- **Bilingual Knowledge Vault:** Notes stored in this folder are plain Obsidian-compatible Markdown files with YAML frontmatter and explicit \`[[Wikilink]]\` edges.
- **Zero-VRAM UI Hygiene:** Heavy visualization layers unmount cleanly on tab exit while React Flow task graphs and local vault ego graphs run purely in DOM/SVG.

## Linked Governance
See [[گیت سیاست|Sentinel PolicyGate]] for approval gates and fail-closed verification rules.
`,
  },
  {
    slug: "sentinel-policy-gate",
    frontmatter: {
      id: "sentinel-policy-gate",
      title: "Sentinel PolicyGate",
      type: "architecture_decision",
      aliases: ["PolicyGate", "گیت سیاست", "Founder Gate"],
      tags: ["security", "governance", "policy-gate"],
      confidence: "verified",
      source_task_id: null,
      evidence_refs: ["backend/azark_backend/core/security/founder_gate.py"],
    },
    body: `# Sentinel PolicyGate

All medium- and high-risk operations inside [[AZARK Architecture]] are governed by a fail-closed human approval boundary.

## Verification Checklist
1. Separate read-only planning (\`Plan\` mode) from mutating execution (\`Operator\` mode).
2. Require explicit owner approval tokens before codebase edits or hardware changes.
3. Archive verified runs as \`task_report\` notes directly from the Work Inspector into this vault.

Back to [[معماری آزارک|AZARK Architecture]].
`,
  },
];

async function writeFileAtomic(targetPath: string, content: string): Promise<void> {
  const dir = path.dirname(targetPath);
  const tmpName = `.${path.basename(targetPath)}.${process.pid}.${crypto.randomBytes(4).toString("hex")}.tmp`;
  const tmpPath = path.join(dir, tmpName);
  await fs.writeFile(tmpPath, content, "utf-8");
  await fs.rename(tmpPath, targetPath);
}

export async function ensureVaultReady(): Promise<string> {
  const root = getVaultRootDir();
  await fs.mkdir(root, { recursive: true });
  const entries = await fs.readdir(root);
  const hasMarkdown = entries.some((name) => name.toLowerCase().endsWith(".md"));

  if (!hasMarkdown) {
    const nowIso = new Date().toISOString();
    for (const seed of STARTER_NOTES) {
      const md = serializeVaultMarkdown(
        { ...seed.frontmatter, updated_at: nowIso },
        seed.body
      );
      await writeFileAtomic(resolveNoteFilePath(seed.slug), md);
    }
  }
  return root;
}

export async function readVaultIndexFromDisk(): Promise<{ vaultDir: string } & VaultIndex> {
  const vaultDir = await ensureVaultReady();
  const entries = await fs.readdir(vaultDir, { withFileTypes: true });
  const notes: VaultNoteRecord[] = [];

  for (const entry of entries) {
    if (!entry.isFile() || !entry.name.toLowerCase().endsWith(".md")) continue;
    const slug = entry.name.slice(0, -3);
    if (!isValidVaultSlug(slug)) continue;
    try {
      const filePath = resolveNoteFilePath(slug);
      const [raw, stat] = await Promise.all([fs.readFile(filePath, "utf-8"), fs.stat(filePath)]);
      notes.push(parseVaultMarkdown(slug, raw, stat.mtime.toISOString()));
    } catch {
      // Skip unreadable files rather than failing the whole vault
    }
  }

  const index = buildVaultIndex(notes);
  return {
    vaultDir,
    ...index,
  };
}

export async function readSingleVaultNote(slug: string): Promise<VaultNoteRecord | null> {
  await ensureVaultReady();
  const filePath = resolveNoteFilePath(slug);
  try {
    const [raw, stat] = await Promise.all([fs.readFile(filePath, "utf-8"), fs.stat(filePath)]);
    return parseVaultMarkdown(slug, raw, stat.mtime.toISOString());
  } catch (err: unknown) {
    if ((err as NodeJS.ErrnoException)?.code === "ENOENT") {
      return null;
    }
    throw err;
  }
}

export interface UpsertVaultNoteInput {
  slug?: string;
  title?: string;
  type?: VaultNoteType;
  aliases?: string[];
  tags?: string[];
  confidence?: VaultConfidence;
  source_task_id?: string | null;
  evidence_refs?: string[];
  body?: string;
  rawMarkdown?: string;
}

export async function writeVaultNoteToDisk(
  input: UpsertVaultNoteInput,
  explicitSlug?: string
): Promise<VaultNoteRecord> {
  await ensureVaultReady();

  const rawSlugCandidate =
    explicitSlug?.trim() ||
    input.slug?.trim() ||
    slugifyVaultTitle(input.title?.trim() || `note-${Date.now()}`);

  const slug = isValidVaultSlug(rawSlugCandidate)
    ? rawSlugCandidate
    : slugifyVaultTitle(rawSlugCandidate);

  const filePath = resolveNoteFilePath(slug);
  const nowIso = new Date().toISOString();

  let markdownToWrite: string;
  if (typeof input.rawMarkdown === "string" && input.rawMarkdown.trim().length > 0) {
    const parsed = parseVaultMarkdown(slug, input.rawMarkdown, nowIso);
    markdownToWrite = input.rawMarkdown.replace(/\r\n/g, "\n");
    if (!markdownToWrite.startsWith("---\n")) {
      markdownToWrite = serializeVaultMarkdown(
        { ...parsed.frontmatter, updated_at: nowIso },
        parsed.body
      );
    }
  } else {
    const title = input.title?.trim() || slug.replace(/[-_]+/g, " ");
    const frontmatter: VaultFrontmatter = {
      id: slug,
      title,
      type: input.type ?? "note",
      aliases: Array.isArray(input.aliases) ? input.aliases : [],
      tags: Array.isArray(input.tags) ? input.tags : [],
      confidence: input.confidence ?? "draft",
      source_task_id: input.source_task_id ?? null,
      evidence_refs: Array.isArray(input.evidence_refs) ? input.evidence_refs : [],
      updated_at: nowIso,
    };
    const body = typeof input.body === "string" ? input.body : `# ${title}\n\n`;
    markdownToWrite = serializeVaultMarkdown(frontmatter, body);
  }

  await writeFileAtomic(filePath, markdownToWrite);
  return parseVaultMarkdown(slug, markdownToWrite, nowIso);
}

export async function deleteVaultNoteFromDisk(slug: string): Promise<boolean> {
  await ensureVaultReady();
  const filePath = resolveNoteFilePath(slug);
  try {
    await fs.unlink(filePath);
    return true;
  } catch (err: unknown) {
    if ((err as NodeJS.ErrnoException)?.code === "ENOENT") {
      return false;
    }
    throw err;
  }
}
