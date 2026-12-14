import type { OperatorTaskRecord } from "@/services/operatorApi";

export type VaultNoteType = "note" | "architecture_decision" | "task_report" | "project";
export type VaultConfidence = "draft" | "verified" | "deprecated";

export interface VaultFrontmatter {
  id: string;
  title: string;
  type: VaultNoteType;
  aliases: string[];
  tags: string[];
  confidence: VaultConfidence;
  source_task_id?: string | null;
  evidence_refs: string[];
  updated_at: string;
}

export interface VaultLinkRef {
  raw: string;
  target: string;
  display: string;
  resolved: boolean;
  targetSlug: string | null;
  line: number;
  snippet: string;
}

export interface VaultBacklink {
  sourceSlug: string;
  sourceTitle: string;
  sourceType: VaultNoteType;
  line: number;
  snippet: string;
}

export interface VaultNoteRecord {
  slug: string;
  frontmatter: VaultFrontmatter;
  body: string;
  rawMarkdown: string;
  links: VaultLinkRef[];
  wordCount: number;
}

export interface VaultGraphNode {
  id: string;
  slug: string;
  title: string;
  type: VaultNoteType | "unresolved";
  confidence?: VaultConfidence;
  resolved: boolean;
  degree: number;
}

export interface VaultGraphEdge {
  id: string;
  source: string;
  target: string;
  type: "EXPLICIT_LINK";
}

export interface VaultGraphData {
  nodes: VaultGraphNode[];
  edges: VaultGraphEdge[];
}

export interface VaultIndex {
  notes: VaultNoteRecord[];
  backlinks: Record<string, VaultBacklink[]>;
  graph: VaultGraphData;
  aliasMap: Record<string, string>;
}

const VALID_TYPES = new Set<VaultNoteType>([
  "note",
  "architecture_decision",
  "task_report",
  "project",
]);

const VALID_CONFIDENCE = new Set<VaultConfidence>(["draft", "verified", "deprecated"]);

export function normalizeAliasKey(raw: string): string {
  return raw
    .normalize("NFC")
    .trim()
    .replace(/\.md$/i, "")
    .replace(/\s+/g, " ")
    .toLowerCase();
}

export function slugifyVaultTitle(raw: string, fallbackPrefix = "note"): string {
  const ascii = raw
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .replace(/-{2,}/g, "-")
    .slice(0, 72);

  if (ascii && /^[a-z0-9]/.test(ascii)) {
    return ascii;
  }

  // Deterministic ASCII hash for non-Latin titles (e.g., Persian notes) while preserving Persian title/aliases
  let hash = 2166136261;
  for (let i = 0; i < raw.length; i += 1) {
    hash ^= raw.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  const hex = (hash >>> 0).toString(16).padStart(8, "0");
  return `${fallbackPrefix}-${hex}`;
}

function unquoteYamlScalar(raw: string): string {
  const trimmed = raw.trim();
  if (trimmed.length >= 2) {
    if (trimmed.startsWith('"') && trimmed.endsWith('"')) {
      return trimmed
        .slice(1, -1)
        .replace(/\\"/g, '"')
        .replace(/\\n/g, "\n")
        .replace(/\\\\/g, "\\");
    }
    if (trimmed.startsWith("'") && trimmed.endsWith("'")) {
      return trimmed.slice(1, -1).replace(/''/g, "'");
    }
  }
  return trimmed;
}

function parseInlineYamlArray(raw: string): string[] {
  const inner = raw.trim().slice(1, -1).trim();
  if (!inner) return [];
  const out: string[] = [];
  let current = "";
  let quote: '"' | "'" | null = null;

  for (let i = 0; i < inner.length; i += 1) {
    const ch = inner[i];
    if (quote) {
      if (ch === "\\" && quote === '"' && i + 1 < inner.length) {
        current += ch + inner[i + 1];
        i += 1;
      } else if (ch === quote) {
        current += ch;
        quote = null;
      } else {
        current += ch;
      }
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      current += ch;
    } else if (ch === ",") {
      const cleaned = unquoteYamlScalar(current);
      if (cleaned) out.push(cleaned);
      current = "";
    } else {
      current += ch;
    }
  }
  const tail = unquoteYamlScalar(current);
  if (tail) out.push(tail);
  return out;
}

function quoteYamlScalar(value: string): string {
  const clean = value.replace(/\r?\n/g, " ").trim();
  if (!clean) return '""';
  if (/[:#\[\]{}&*!|>'"%@`,?]|^\s|\s$|^[-+]/.test(clean)) {
    return `"${clean.replace(/\\/g, "\\\\").replace(/"/g, '\\"')}"`;
  }
  return clean;
}

function dedupeStrings(items: string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of items) {
    const trimmed = item.trim();
    if (!trimmed) continue;
    const key = trimmed.toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      out.push(trimmed);
    }
  }
  return out;
}

function extractFrontmatterBlock(rawMarkdown: string): {
  yamlLines: string[];
  body: string;
} {
  const normalized = rawMarkdown.replace(/\r\n/g, "\n");
  if (!normalized.startsWith("---\n") && normalized !== "---") {
    return { yamlLines: [], body: normalized };
  }
  const lines = normalized.split("\n");
  let closingIdx = -1;
  for (let i = 1; i < lines.length; i += 1) {
    if (lines[i].trim() === "---" || lines[i].trim() === "...") {
      closingIdx = i;
      break;
    }
  }
  if (closingIdx === -1) {
    return { yamlLines: [], body: normalized };
  }
  return {
    yamlLines: lines.slice(1, closingIdx),
    body: lines.slice(closingIdx + 1).join("\n").replace(/^\n+/, ""),
  };
}

function parseYamlMap(yamlLines: string[]): Record<string, string | string[]> {
  const result: Record<string, string | string[]> = {};
  let activeListKey: string | null = null;

  for (const line of yamlLines) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;

    if (activeListKey && /^\s*-\s+/.test(line)) {
      const val = unquoteYamlScalar(line.replace(/^\s*-\s+/, ""));
      const arr = Array.isArray(result[activeListKey]) ? (result[activeListKey] as string[]) : [];
      if (val) arr.push(val);
      result[activeListKey] = arr;
      continue;
    }

    const match = line.match(/^([a-zA-Z0-9_-]+)\s*:\s*(.*)$/);
    if (!match) {
      activeListKey = null;
      continue;
    }

    const key = match[1].trim();
    const rest = match[2].trim();
    if (!rest) {
      result[key] = [];
      activeListKey = key;
    } else if (rest.startsWith("[") && rest.endsWith("]")) {
      result[key] = parseInlineYamlArray(rest);
      activeListKey = null;
    } else {
      result[key] = unquoteYamlScalar(rest);
      activeListKey = null;
    }
  }

  return result;
}

function stripInlineCodeSegments(line: string): string {
  // Replace inline code spans (`...` or ``...``) with spaces so wikilinks inside code are ignored
  return line.replace(/(`+)([^`]|`(?!\1))*?\1/g, (m) => " ".repeat(m.length));
}

export function extractWikilinks(body: string): VaultLinkRef[] {
  const lines = body.replace(/\r\n/g, "\n").split("\n");
  const links: VaultLinkRef[] = [];
  let inFence = false;
  let fenceMarker = "";

  for (let idx = 0; idx < lines.length; idx += 1) {
    const originalLine = lines[idx];
    const fenceMatch = originalLine.trimStart().match(/^(`{3,}|~{3,})/);
    if (fenceMatch) {
      const marker = fenceMatch[1][0];
      if (!inFence) {
        inFence = true;
        fenceMarker = marker;
      } else if (marker === fenceMarker) {
        inFence = false;
        fenceMarker = "";
      }
      continue;
    }
    if (inFence) continue;

    const cleanLine = stripInlineCodeSegments(originalLine);
    const regex = /\[\[([^[\]\n]+)\]\]/g;
    let m: RegExpExecArray | null;
    while ((m = regex.exec(cleanLine)) !== null) {
      const inner = m[1].trim();
      if (!inner) continue;
      const pipeIdx = inner.indexOf("|");
      const rawTarget = (pipeIdx >= 0 ? inner.slice(0, pipeIdx) : inner).trim();
      const targetWithoutHeading = rawTarget.split("#")[0].trim();
      if (!targetWithoutHeading) continue;
      const display = (pipeIdx >= 0 ? inner.slice(pipeIdx + 1) : targetWithoutHeading).trim();
      links.push({
        raw: m[0],
        target: targetWithoutHeading,
        display: display || targetWithoutHeading,
        resolved: false,
        targetSlug: null,
        line: idx + 1,
        snippet: originalLine.trim().slice(0, 160),
      });
    }
  }

  return links;
}

function firstHeadingTitle(body: string): string | null {
  const match = body.match(/^\s*#\s+(.+)$/m);
  return match ? match[1].trim() : null;
}

function toStringArray(value: string | string[] | undefined): string[] {
  if (Array.isArray(value)) return dedupeStrings(value);
  if (typeof value === "string" && value.trim()) return dedupeStrings([value]);
  return [];
}

export function parseVaultMarkdown(
  slug: string,
  rawMarkdown: string,
  mtimeIso?: string
): VaultNoteRecord {
  const { yamlLines, body } = extractFrontmatterBlock(rawMarkdown);
  const parsed = parseYamlMap(yamlLines);

  const rawType = typeof parsed.type === "string" ? parsed.type.trim() : "note";
  const type: VaultNoteType = VALID_TYPES.has(rawType as VaultNoteType)
    ? (rawType as VaultNoteType)
    : "note";

  const rawConf = typeof parsed.confidence === "string" ? parsed.confidence.trim() : "draft";
  const confidence: VaultConfidence = VALID_CONFIDENCE.has(rawConf as VaultConfidence)
    ? (rawConf as VaultConfidence)
    : "draft";

  const title =
    (typeof parsed.title === "string" && parsed.title.trim()) ||
    firstHeadingTitle(body) ||
    slug.replace(/[-_]+/g, " ");

  const id = (typeof parsed.id === "string" && parsed.id.trim()) || slug;
  const sourceTaskId =
    typeof parsed.source_task_id === "string" &&
    parsed.source_task_id.trim() &&
    parsed.source_task_id.trim().toLowerCase() !== "null"
      ? parsed.source_task_id.trim()
      : null;

  const updatedAt =
    (typeof parsed.updated_at === "string" && parsed.updated_at.trim()) ||
    mtimeIso ||
    new Date().toISOString();

  const frontmatter: VaultFrontmatter = {
    id,
    title,
    type,
    aliases: toStringArray(parsed.aliases),
    tags: toStringArray(parsed.tags),
    confidence,
    source_task_id: sourceTaskId,
    evidence_refs: toStringArray(parsed.evidence_refs),
    updated_at: updatedAt,
  };

  const links = extractWikilinks(body);
  const trimmedBody = body.trim();
  const wordCount = trimmedBody ? trimmedBody.split(/\s+/).length : 0;

  return {
    slug,
    frontmatter,
    body,
    rawMarkdown: rawMarkdown.replace(/\r\n/g, "\n"),
    links,
    wordCount,
  };
}

export function serializeVaultMarkdown(frontmatter: VaultFrontmatter, body: string): string {
  const lines: string[] = [
    "---",
    `id: ${quoteYamlScalar(frontmatter.id)}`,
    `title: ${quoteYamlScalar(frontmatter.title)}`,
    `type: ${frontmatter.type}`,
    `confidence: ${frontmatter.confidence}`,
    `updated_at: ${quoteYamlScalar(frontmatter.updated_at)}`,
  ];

  if (frontmatter.source_task_id) {
    lines.push(`source_task_id: ${quoteYamlScalar(frontmatter.source_task_id)}`);
  }

  const writeList = (key: string, items: string[]) => {
    const clean = dedupeStrings(items);
    if (clean.length === 0) {
      lines.push(`${key}: []`);
      return;
    }
    lines.push(`${key}:`);
    for (const item of clean) {
      lines.push(`  - ${quoteYamlScalar(item)}`);
    }
  };

  writeList("aliases", frontmatter.aliases);
  writeList("tags", frontmatter.tags);
  writeList("evidence_refs", frontmatter.evidence_refs);
  lines.push("---", "");

  const cleanBody = body.replace(/\r\n/g, "\n").replace(/^\n+/, "");
  return `${lines.join("\n")}${cleanBody}${cleanBody.endsWith("\n") ? "" : "\n"}`;
}

export function buildVaultIndex(notes: VaultNoteRecord[]): VaultIndex {
  const aliasMap: Record<string, string> = {};

  // Register canonical slugs first, then id, title, and aliases
  for (const note of notes) {
    aliasMap[normalizeAliasKey(note.slug)] = note.slug;
  }
  for (const note of notes) {
    const candidates = [
      note.frontmatter.id,
      note.frontmatter.title,
      ...note.frontmatter.aliases,
    ];
    for (const candidate of candidates) {
      const key = normalizeAliasKey(candidate);
      if (key && !aliasMap[key]) {
        aliasMap[key] = note.slug;
      }
    }
  }

  const backlinks: Record<string, VaultBacklink[]> = {};
  for (const note of notes) {
    backlinks[note.slug] = [];
  }

  const edgeSet = new Set<string>();
  const edges: VaultGraphEdge[] = [];
  const unresolvedNodes = new Map<string, VaultGraphNode>();

  const resolvedNotes: VaultNoteRecord[] = notes.map((note) => {
    const resolvedLinks: VaultLinkRef[] = note.links.map((link) => {
      const key = normalizeAliasKey(link.target);
      const targetSlug = aliasMap[key] ?? null;
      const resolved = Boolean(targetSlug);

      if (resolved && targetSlug && targetSlug !== note.slug) {
        backlinks[targetSlug] = backlinks[targetSlug] ?? [];
        backlinks[targetSlug].push({
          sourceSlug: note.slug,
          sourceTitle: note.frontmatter.title,
          sourceType: note.frontmatter.type,
          line: link.line,
          snippet: link.snippet,
        });

        const edgeKey = `${note.slug}->${targetSlug}`;
        if (!edgeSet.has(edgeKey)) {
          edgeSet.add(edgeKey);
          edges.push({
            id: `edge-${edgeKey}`,
            source: note.slug,
            target: targetSlug,
            type: "EXPLICIT_LINK",
          });
        }
      } else if (!resolved) {
        const ghostId = `unresolved:${key}`;
        if (!unresolvedNodes.has(ghostId)) {
          unresolvedNodes.set(ghostId, {
            id: ghostId,
            slug: slugifyVaultTitle(link.target, "note"),
            title: link.target,
            type: "unresolved",
            resolved: false,
            degree: 0,
          });
        }
        const edgeKey = `${note.slug}->${ghostId}`;
        if (!edgeSet.has(edgeKey)) {
          edgeSet.add(edgeKey);
          edges.push({
            id: `edge-${edgeKey}`,
            source: note.slug,
            target: ghostId,
            type: "EXPLICIT_LINK",
          });
        }
      }

      return {
        ...link,
        resolved,
        targetSlug,
      };
    });

    return {
      ...note,
      links: resolvedLinks,
    };
  });

  const degreeMap = new Map<string, number>();
  for (const edge of edges) {
    degreeMap.set(edge.source, (degreeMap.get(edge.source) ?? 0) + 1);
    degreeMap.set(edge.target, (degreeMap.get(edge.target) ?? 0) + 1);
  }

  const graphNodes: VaultGraphNode[] = [
    ...resolvedNotes.map((note) => ({
      id: note.slug,
      slug: note.slug,
      title: note.frontmatter.title,
      type: note.frontmatter.type,
      confidence: note.frontmatter.confidence,
      resolved: true,
      degree: degreeMap.get(note.slug) ?? 0,
    })),
    ...Array.from(unresolvedNodes.values()).map((ghost) => ({
      ...ghost,
      degree: degreeMap.get(ghost.id) ?? 0,
    })),
  ];

  resolvedNotes.sort((a, b) =>
    b.frontmatter.updated_at.localeCompare(a.frontmatter.updated_at)
  );

  return {
    notes: resolvedNotes,
    backlinks,
    graph: {
      nodes: graphNodes,
      edges,
    },
    aliasMap,
  };
}

export function formatTaskAsVaultNote(task: OperatorTaskRecord): {
  slug: string;
  frontmatter: VaultFrontmatter;
  body: string;
  markdown: string;
} {
  const shortId = (task.task_id || "task").replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 12) || "task";
  const slug = `task-${shortId.toLowerCase()}`;
  const verified = Boolean(task.verification?.verified);
  const steps = task.validated_plan?.approved_steps ?? [];
  const evidence = task.verification?.evidence ?? [];
  const sources = (task.understanding?.sources ?? [])
    .map((s) => {
      const title = typeof s.title === "string" ? s.title : "";
      const path = typeof s.path === "string" ? s.path : typeof s.source === "string" ? s.source : "";
      return [title, path].filter(Boolean).join(" · ");
    })
    .filter(Boolean);

  const evidenceRefs = dedupeStrings([...evidence, ...sources]).slice(0, 20);
  const titleInstruction = (task.instruction || "Operator Task").trim().slice(0, 76);

  const frontmatter: VaultFrontmatter = {
    id: slug,
    title: `Task Report: ${titleInstruction}`,
    type: "task_report",
    aliases: dedupeStrings([task.task_id, `Mission ${shortId}`]),
    tags: dedupeStrings([
      "operator",
      "task-report",
      task.state.toLowerCase(),
      verified ? "verified" : "unverified",
    ]),
    confidence: verified ? "verified" : "draft",
    source_task_id: task.task_id,
    evidence_refs: evidenceRefs,
    updated_at: task.updated_at || new Date().toISOString(),
  };

  const bodyLines: string[] = [
    `# ${frontmatter.title}`,
    "",
    `- **Task ID:** \`${task.task_id}\``,
    `- **Lifecycle State:** \`${task.state}\``,
    `- **Engine:** \`${task.engine || "operator"}\``,
    `- **Verification:** ${verified ? "Verified" : "Unverified"}`,
    `- **Related Systems:** [[AZARK Architecture]] · [[Sentinel PolicyGate]]`,
    "",
    "## Instruction",
    task.instruction || "(empty instruction)",
    "",
  ];

  if (task.validated_plan?.summary) {
    bodyLines.push("## Plan Summary", task.validated_plan.summary, "");
  }

  if (steps.length > 0) {
    bodyLines.push("## Approved Steps");
    for (const step of steps) {
      const risk = step.risk_level ? ` [${step.risk_level}]` : "";
      const desc = step.rationale || "";
      bodyLines.push(`- \`${step.tool_name}\`${risk}${desc ? ` — ${desc}` : ""}`);
    }
    bodyLines.push("");
  }

  if (task.understanding?.synthesis) {
    bodyLines.push("## Synthesis", task.understanding.synthesis, "");
  }

  if (task.verification?.summary || evidenceRefs.length > 0) {
    bodyLines.push("## Verification & Evidence");
    if (task.verification?.summary) {
      bodyLines.push(task.verification.summary, "");
    }
    for (const ref of evidenceRefs) {
      bodyLines.push(`- ${ref}`);
    }
    bodyLines.push("");
  }

  const body = bodyLines.join("\n").trim() + "\n";
  const markdown = serializeVaultMarkdown(frontmatter, body);

  return { slug, frontmatter, body, markdown };
}
