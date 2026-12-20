"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  Background,
  BackgroundVariant,
  Controls,
  MarkerType,
  ReactFlow,
  type Edge,
  type Node,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import {
  BookOpen,
  Columns2,
  Eye,
  FilePlus2,
  FileText,
  FolderOpen,
  Link2,
  Loader2,
  Network,
  Pencil,
  RefreshCw,
  Save,
  Search,
  ShieldCheck,
  Tag,
  Trash2,
} from "lucide-react";
import { toast } from "sonner";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { cn } from "@/lib/ui/cn";
import { ExpandableTable } from "@/components/expandable-table";
import {
  createVaultNote,
  deleteVaultNote,
  fetchVaultIndex,
  updateVaultNote,
  type VaultIndexResponse,
} from "@/services/vaultApi";
import {
  parseVaultMarkdown,
  slugifyVaultTitle,
  type VaultGraphNode,
  type VaultNoteRecord,
  type VaultNoteType,
} from "@/lib/vault/vaultEngine";

type EditorMode = "edit" | "split" | "preview";
type RightPaneTab = "links" | "graph";
type TypeFilter = "all" | VaultNoteType;

const TYPE_META: Record<
  VaultNoteType,
  { en: string; fa: string; colorClass: string; hex: string }
> = {
  note: {
    en: "Note",
    fa: "یادداشت",
    colorClass: "border-border-strong bg-surface-elevated text-info-accent",
    hex: "var(--chart-2)",
  },
  architecture_decision: {
    en: "Decision",
    fa: "تصمیم معماری",
    colorClass: "border-accent-secondary/40 bg-accent-secondary/10 text-accent-secondary",
    hex: "var(--accent-secondary)",
  },
  task_report: {
    en: "Task Report",
    fa: "گزارش مأموریت",
    colorClass: "border-primary/40 bg-primary/10 text-primary",
    hex: "var(--accent-primary)",
  },
  project: {
    en: "Project",
    fa: "پروژه",
    colorClass: "border-accent-warning/40 bg-accent-warning/10 text-accent-warning",
    hex: "var(--accent-warning)",
  },
};

function renderLineWithWikilinks(
  line: string,
  aliasMap: Record<string, string>,
  onOpenNote: (slug: string) => void,
  onCreateUnresolved: (targetTitle: string) => void
): React.ReactNode {
  const parts: React.ReactNode[] = [];
  const regex = /\[\[([^[\]\n]+)\]\]/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let keyIdx = 0;

  while ((match = regex.exec(line)) !== null) {
    if (match.index > lastIndex) {
      parts.push(line.slice(lastIndex, match.index));
    }
    const inner = match[1].trim();
    const pipeIdx = inner.indexOf("|");
    const target = (pipeIdx >= 0 ? inner.slice(0, pipeIdx) : inner).split("#")[0].trim();
    const display = (pipeIdx >= 0 ? inner.slice(pipeIdx + 1) : target).trim();
    const normalized = target.normalize("NFC").trim().replace(/\.md$/i, "").replace(/\s+/g, " ").toLowerCase();
    const resolvedSlug = aliasMap[normalized] ?? null;

    parts.push(
      <button
        key={`wl-${keyIdx++}`}
        type="button"
        onClick={() => {
          if (resolvedSlug) {
            onOpenNote(resolvedSlug);
          } else {
            onCreateUnresolved(target);
          }
        }}
        title={resolvedSlug ? `Open ${resolvedSlug}.md` : `Create "${target}"`}
        className={cn(
          "mx-0.5 inline-flex items-center gap-1 rounded px-1.5 py-0.5 font-mono text-[11px] transition-colors cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
          resolvedSlug
            ? "border border-primary/40 bg-primary/10 text-primary hover:bg-accent"
            : "border border-dashed border-accent-warning/50 bg-accent-warning/10 text-accent-warning hover:bg-accent-warning/15"
        )}
      >
        <Link2 className="h-2.5 w-2.5 shrink-0" />
        <span>{display || target}</span>
      </button>
    );
    lastIndex = match.index + match[0].length;
  }

  if (lastIndex < line.length) {
    parts.push(line.slice(lastIndex));
  }
  return parts.length > 0 ? parts : line;
}

function VaultMarkdownPreview({
  body,
  aliasMap,
  onOpenNote,
  onCreateUnresolved,
}: {
  body: string;
  aliasMap: Record<string, string>;
  onOpenNote: (slug: string) => void;
  onCreateUnresolved: (targetTitle: string) => void;
}) {
  const lines = body.replace(/\r\n/g, "\n").split("\n");
  const blocks: React.ReactNode[] = [];
  let inCode = false;
  let codeBuf: string[] = [];

  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    if (line.trimStart().startsWith("```")) {
      if (!inCode) {
        inCode = true;
        codeBuf = [];
      } else {
        inCode = false;
        blocks.push(
          <pre
            key={`code-${i}`}
            dir="ltr"
            className="my-2 overflow-x-auto rounded-lg border border-border-subtle bg-canvas p-3 font-mono text-[11px] leading-relaxed text-foreground"
          >
            <code>{codeBuf.join("\n")}</code>
          </pre>
        );
      }
      continue;
    }

    if (inCode) {
      codeBuf.push(line);
      continue;
    }

    if (!line.trim()) {
      blocks.push(<div key={`sp-${i}`} className="h-2" />);
      continue;
    }

    if (line.startsWith("### ")) {
      blocks.push(
        <h3 key={`h3-${i}`} dir="auto" className="mt-3 mb-1 text-sm font-semibold text-foreground">
          {renderLineWithWikilinks(line.slice(4), aliasMap, onOpenNote, onCreateUnresolved)}
        </h3>
      );
      continue;
    }
    if (line.startsWith("## ")) {
      blocks.push(
        <h2
          key={`h2-${i}`}
          dir="auto"
          className="mt-4 mb-1.5 border-b border-border-subtle pb-1 text-base font-semibold text-foreground"
        >
          {renderLineWithWikilinks(line.slice(3), aliasMap, onOpenNote, onCreateUnresolved)}
        </h2>
      );
      continue;
    }
    if (line.startsWith("# ")) {
      blocks.push(
        <h1 key={`h1-${i}`} dir="auto" className="mt-1 mb-2 text-lg font-bold text-foreground">
          {renderLineWithWikilinks(line.slice(2), aliasMap, onOpenNote, onCreateUnresolved)}
        </h1>
      );
      continue;
    }
    if (/^\s*[-*]\s+/.test(line)) {
      blocks.push(
        <div key={`li-${i}`} dir="auto" className="my-0.5 flex items-start gap-2 ps-2 text-xs leading-6 text-ink-secondary">
          <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-primary/80" />
          <div className="min-w-0 flex-1">
            {renderLineWithWikilinks(
              line.replace(/^\s*[-*]\s+/, ""),
              aliasMap,
              onOpenNote,
              onCreateUnresolved
            )}
          </div>
        </div>
      );
      continue;
    }

    blocks.push(
      <p key={`p-${i}`} dir="auto" className="my-1 text-xs leading-6 text-ink-secondary">
        {renderLineWithWikilinks(line, aliasMap, onOpenNote, onCreateUnresolved)}
      </p>
    );
  }

  return <div className="space-y-0.5">{blocks}</div>;
}

export default function VaultConsole() {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";

  const [vault, setVault] = useState<VaultIndexResponse | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [selectedSlug, setSelectedSlug] = useState<string | null>(null);
  const [draftMarkdown, setDraftMarkdown] = useState("");
  const [isDirty, setIsDirty] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const [searchQuery, setSearchQuery] = useState("");
  const [typeFilter, setTypeFilter] = useState<TypeFilter>("all");
  const [selectedTag, setSelectedTag] = useState<string | null>(null);
  const [editorMode, setEditorMode] = useState<EditorMode>("split");
  const [rightTab, setRightTab] = useState<RightPaneTab>("links");
  const [graphHops, setGraphHops] = useState<1 | 2>(1);

  const [newNoteOpen, setNewNoteOpen] = useState(false);
  const [newNoteTitle, setNewNoteTitle] = useState("");
  const [newNoteType, setNewNoteType] = useState<VaultNoteType>("note");

  const loadVault = useCallback(async (preferredSlug?: string | null) => {
    setIsLoading(true);
    try {
      const data = await fetchVaultIndex();
      setVault(data);
      setError(null);
      setSelectedSlug((prev) => {
        const candidate = preferredSlug ?? prev;
        if (candidate && data.notes.some((n) => n.slug === candidate)) {
          return candidate;
        }
        return data.notes[0]?.slug ?? null;
      });
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to load Obsidian Vault.");
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    const t = setTimeout(() => { void loadVault(); }, 0);
    return () => clearTimeout(t);
  }, [loadVault]);

  const activeNote: VaultNoteRecord | null = useMemo(() => {
    if (!vault || !selectedSlug) return null;
    return vault.notes.find((n) => n.slug === selectedSlug) ?? null;
  }, [vault, selectedSlug]);

  useEffect(() => {
    const t = setTimeout(() => {
      if (activeNote) {
        setDraftMarkdown(activeNote.rawMarkdown);
      } else {
        setDraftMarkdown("");
      }
      setIsDirty(false);
      setConfirmDelete(false);
    }, 0);
    return () => clearTimeout(t);
  }, [activeNote]);

  const liveParsed = useMemo(() => {
    if (!activeNote) return null;
    return parseVaultMarkdown(activeNote.slug, draftMarkdown, activeNote.frontmatter.updated_at);
  }, [activeNote, draftMarkdown]);

  const allTags = useMemo(() => {
    if (!vault) return [];
    const counts = new Map<string, number>();
    for (const note of vault.notes) {
      for (const t of note.frontmatter.tags) {
        counts.set(t, (counts.get(t) ?? 0) + 1);
      }
    }
    return Array.from(counts.entries())
      .sort((a, b) => b[1] - a[1])
      .slice(0, 14);
  }, [vault]);

  const filteredNotes = useMemo(() => {
    if (!vault) return [];
    const q = searchQuery.trim().toLowerCase();
    return vault.notes.filter((note) => {
      if (typeFilter !== "all" && note.frontmatter.type !== typeFilter) return false;
      if (selectedTag && !note.frontmatter.tags.includes(selectedTag)) return false;
      if (!q) return true;
      const haystack = [
        note.slug,
        note.frontmatter.title,
        ...note.frontmatter.aliases,
        ...note.frontmatter.tags,
        note.body,
      ]
        .join("\n")
        .toLowerCase();
      return haystack.includes(q);
    });
  }, [vault, searchQuery, typeFilter, selectedTag]);

  const handleSave = useCallback(async () => {
    if (!activeNote || isSaving) return;
    setIsSaving(true);
    try {
      await updateVaultNote(activeNote.slug, { rawMarkdown: draftMarkdown });
      setIsDirty(false);
      toast.success(isFa ? `یادداشت ${activeNote.slug}.md ذخیره شد.` : `Saved ${activeNote.slug}.md`);
      await loadVault(activeNote.slug);
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Failed to save note.");
    } finally {
      setIsSaving(false);
    }
  }, [activeNote, draftMarkdown, isFa, isSaving, loadVault]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        if (isDirty) {
          void handleSave();
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [handleSave, isDirty]);

  const handleCreateNote = useCallback(
    async (titleRaw: string, type: VaultNoteType = "note") => {
      const title = titleRaw.trim();
      if (!title) return;
      const slug = slugifyVaultTitle(title);
      try {
        const res = await createVaultNote({
          slug,
          title,
          type,
          aliases: [title],
          tags: [type === "architecture_decision" ? "adr" : type],
          confidence: "draft",
          body: `# ${title}\n\n`,
        });
        setNewNoteTitle("");
        setNewNoteOpen(false);
        toast.success(isFa ? `یادداشت ${res.note.slug}.md ساخته شد.` : `Created ${res.note.slug}.md`);
        await loadVault(res.note.slug);
      } catch (err: unknown) {
        toast.error(err instanceof Error ? err.message : "Failed to create note.");
      }
    },
    [isFa, loadVault]
  );

  const handleDelete = useCallback(async () => {
    if (!activeNote) return;
    try {
      await deleteVaultNote(activeNote.slug);
      toast.success(isFa ? `یادداشت ${activeNote.slug}.md حذف شد.` : `Deleted ${activeNote.slug}.md`);
      setConfirmDelete(false);
      await loadVault(null);
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Failed to delete note.");
    }
  }, [activeNote, isFa, loadVault]);

  // Build compact Zero-VRAM React Flow 1-Hop / 2-Hop Ego Graph centered on active note
  const egoFlow = useMemo<{ nodes: Node[]; edges: Edge[] }>(() => {
    if (!vault || !activeNote) return { nodes: [], edges: [] };
    const focusId = activeNote.slug;
    const adj = new Map<string, Set<string>>();
    for (const e of vault.graph.edges) {
      if (!adj.has(e.source)) adj.set(e.source, new Set());
      if (!adj.has(e.target)) adj.set(e.target, new Set());
      adj.get(e.source)!.add(e.target);
      adj.get(e.target)!.add(e.source);
    }

    const dist = new Map<string, number>([[focusId, 0]]);
    const queue: string[] = [focusId];
    while (queue.length > 0) {
      const cur = queue.shift()!;
      const d = dist.get(cur) ?? 0;
      if (d >= graphHops) continue;
      for (const nxt of adj.get(cur) ?? []) {
        if (!dist.has(nxt)) {
          dist.set(nxt, d + 1);
          queue.push(nxt);
        }
      }
    }

    const nodeLookup = new Map<string, VaultGraphNode>(vault.graph.nodes.map((n) => [n.id, n]));
    const hop1 = Array.from(dist.entries()).filter(([, d]) => d === 1).map(([id]) => id);
    const hop2 = Array.from(dist.entries()).filter(([, d]) => d === 2).map(([id]) => id);

    const positions = new Map<string, { x: number; y: number }>();
    positions.set(focusId, { x: 180, y: 150 });
    hop1.forEach((id, idx) => {
      const angle = (2 * Math.PI * idx) / Math.max(1, hop1.length) - Math.PI / 2;
      positions.set(id, { x: 180 + Math.cos(angle) * 145, y: 150 + Math.sin(angle) * 115 });
    });
    hop2.forEach((id, idx) => {
      const angle = (2 * Math.PI * idx) / Math.max(1, hop2.length) - Math.PI / 4;
      positions.set(id, { x: 180 + Math.cos(angle) * 255, y: 150 + Math.sin(angle) * 200 });
    });

    const rfNodes: Node[] = Array.from(dist.keys()).map((id) => {
      const meta = nodeLookup.get(id);
      const isFocus = id === focusId;
      const isGhost = meta ? !meta.resolved : id.startsWith("unresolved:");
      const accent = isGhost
        ? "var(--accent-warning)"
        : meta && meta.type !== "unresolved"
          ? TYPE_META[meta.type].hex
          : "var(--accent-primary)";
      return {
        id,
        position: positions.get(id) ?? { x: 0, y: 0 },
        data: { label: meta?.title ?? id },
        style: {
          background: isFocus ? "var(--accent)" : "var(--bg-surface)",
          color: "var(--text-primary)",
          border: `${isFocus ? 2 : 1}px ${isGhost ? "dashed" : "solid"} ${isFocus ? "var(--accent-primary)" : accent}`,
          borderRadius: 10,
          padding: "6px 10px",
          fontSize: 11,
          fontFamily: "ui-monospace, monospace",
          maxWidth: 155,
          cursor: "pointer",
        },
      };
    });

    const rfEdges: Edge[] = vault.graph.edges
      .filter((e) => dist.has(e.source) && dist.has(e.target))
      .map((e) => ({
        id: e.id,
        source: e.source,
        target: e.target,
        animated: e.source === focusId || e.target === focusId,
        style: { stroke: "var(--accent-primary)", strokeWidth: 1.4, opacity: 0.75 },
        markerEnd: { type: MarkerType.ArrowClosed, color: "var(--accent-primary)", width: 14, height: 14 },
      }));

    return { nodes: rfNodes, edges: rfEdges };
  }, [vault, activeNote, graphHops]);

  const activeBacklinks = useMemo(() => {
    if (!vault || !activeNote) return [];
    return vault.backlinks[activeNote.slug] ?? [];
  }, [vault, activeNote]);

  return (
    <div className="flex h-full min-h-0 w-full flex-col overflow-hidden bg-canvas text-foreground md:flex-row">
      {/* LEFT PANE: Note Index, Search, Type & Tag Filters */}
      <aside className="flex max-h-60 w-full shrink-0 flex-col border-b border-border-subtle bg-surface md:max-h-none md:w-64 md:border-b-0 md:border-e">
        <div className="space-y-2 border-b border-border-subtle p-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex min-w-0 items-center gap-1.5 font-mono text-[11px] font-semibold text-foreground">
              <BookOpen className="h-3.5 w-3.5 shrink-0 text-primary" />
              <span className="truncate">{isFa ? "خزانه یادداشت (Vault)" : "Obsidian Vault"}</span>
            </div>
            <div className="flex shrink-0 items-center gap-1">
              <button
                type="button"
                onClick={() => void loadVault(selectedSlug)}
                aria-label={isFa ? "بازخوانی از دیسک" : "Refresh from disk"}
                title={isFa ? "بازخوانی از دیسک" : "Refresh from disk"}
                className="rounded border border-border-subtle bg-surface-elevated p-1 text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer"
              >
                <RefreshCw className={cn("h-3 w-3", isLoading && "animate-spin")} />
              </button>
              <button
                type="button"
                onClick={() => setNewNoteOpen((p) => !p)}
                className="inline-flex items-center gap-1 rounded border border-primary/40 bg-primary/10 px-2 py-1 font-mono text-[10px] font-semibold text-primary transition-colors hover:bg-accent focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer"
              >
                <FilePlus2 className="h-3 w-3" />
                <span>{isFa ? "جدید" : "New"}</span>
              </button>
            </div>
          </div>

          {newNoteOpen && (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void handleCreateNote(newNoteTitle, newNoteType);
              }}
              className="space-y-1.5 rounded-lg border border-primary/40 bg-surface-elevated p-2"
            >
              <input
                type="text"
                dir="auto"
                value={newNoteTitle}
                onChange={(e) => setNewNoteTitle(e.target.value)}
                aria-label={isFa ? "عنوان یادداشت جدید" : "New note title"}
                placeholder={isFa ? "عنوان یادداشت..." : "Note title..."}
                className="w-full rounded border border-border-strong bg-surface px-2 py-1 text-xs text-foreground placeholder:text-muted-foreground focus:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                autoFocus
              />
              <div className="flex flex-wrap items-center justify-between gap-1.5">
                <select
                  value={newNoteType}
                  onChange={(e) => setNewNoteType(e.target.value as VaultNoteType)}
                  aria-label={isFa ? "نوع یادداشت" : "Note type"}
                  className="rounded border border-border-strong bg-surface px-1.5 py-1 font-mono text-[10px] text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                >
                  <option value="note">{isFa ? "یادداشت" : "Note"}</option>
                  <option value="architecture_decision">{isFa ? "تصمیم معماری" : "Decision"}</option>
                  <option value="project">{isFa ? "پروژه" : "Project"}</option>
                  <option value="task_report">{isFa ? "گزارش مأموریت" : "Task Report"}</option>
                </select>
                <button
                  type="submit"
                  disabled={!newNoteTitle.trim()}
                  className="rounded bg-primary px-2.5 py-1 font-mono text-[10px] font-semibold text-primary-foreground transition-opacity hover:opacity-90 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-40 cursor-pointer"
                >
                  {isFa ? "ساخت" : "Create"}
                </button>
              </div>
            </form>
          )}

          <div className="relative">
            <Search className="pointer-events-none absolute start-2.5 top-2 h-3.5 w-3.5 text-muted-foreground" />
            <input
              type="text"
              dir="auto"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              aria-label={isFa ? "جستجو در یادداشت‌ها" : "Search vault notes"}
              placeholder={isFa ? "جستجو در عنوان، نام مستعار، تگ..." : "Search title, alias, tag..."}
              className="w-full rounded-md border border-border-strong bg-surface-subtle py-1.5 pe-2 ps-8 text-xs text-foreground placeholder:text-muted-foreground focus:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
            />
          </div>

          {/* Type Filter Pills */}
          <div className="flex flex-wrap gap-1 font-mono text-[9px]">
            {(
              [
                { id: "all", fa: "همه", en: "All" },
                { id: "note", fa: "یادداشت", en: "Notes" },
                { id: "architecture_decision", fa: "تصمیم", en: "Decisions" },
                { id: "task_report", fa: "گزارش", en: "Reports" },
                { id: "project", fa: "پروژه", en: "Projects" },
              ] as const
            ).map((f) => (
              <button
                key={f.id}
                type="button"
                onClick={() => setTypeFilter(f.id)}
                className={cn(
                  "rounded border px-1.5 py-0.5 transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer",
                  typeFilter === f.id
                    ? "border-primary/40 bg-accent text-primary"
                    : "border-border-subtle bg-surface-elevated text-muted-foreground hover:border-border-strong hover:text-foreground"
                )}
              >
                {isFa ? f.fa : f.en}
              </button>
            ))}
          </div>

          {allTags.length > 0 && (
            <div className="flex flex-wrap gap-1 pt-0.5 font-mono text-[9px]">
              {allTags.map(([tag, count]) => (
                <button
                  key={tag}
                  type="button"
                  onClick={() => setSelectedTag((prev) => (prev === tag ? null : tag))}
                  className={cn(
                    "inline-flex items-center gap-0.5 rounded border px-1.5 py-0.5 transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer",
                    selectedTag === tag
                      ? "border-accent-secondary/40 bg-accent-secondary/10 text-accent-secondary"
                      : "border-transparent bg-surface-elevated text-muted-foreground hover:border-border-subtle hover:text-foreground"
                  )}
                >
                  <Tag className="h-2.5 w-2.5" />
                  <span>{tag}</span>
                  <span className="opacity-75">({count})</span>
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Note List */}
        <div className="min-h-0 flex-1 space-y-1 overflow-y-auto p-2">
          {error && (
            <div
              role="alert"
              className="rounded border border-accent-danger/40 bg-accent-danger/10 p-2 font-mono text-[10px] text-accent-danger"
            >
              {error}
            </div>
          )}
          {!isLoading && filteredNotes.length === 0 && (
            <div className="p-3 text-center font-mono text-[10px] text-muted-foreground">
              {isFa ? "یادداشتی یافت نشد." : "No matching notes."}
            </div>
          )}
          {isLoading ? (
            <div className="p-3 text-center font-mono text-[10px] text-muted-foreground" role="status">
              {isFa ? "در حال خواندن یادداشت‌ها..." : "Loading notes..."}
            </div>
          ) : filteredNotes.length > 0 ? (
            <ExpandableTable<VaultNoteRecord>
              caption={isFa ? "فهرست یادداشت‌های خزانه" : "Vault note index"}
              data={filteredNotes}
              getRowId={(note) => note.slug}
              rowLabel={(note) =>
                isFa
                  ? `نمایش جزئیات ${note.frontmatter.title}`
                  : `Show details for ${note.frontmatter.title}`
              }
              columns={[
                {
                  key: "title",
                  header: isFa ? "یادداشت" : "Note",
                  render: (note) => (
                    <button
                      type="button"
                      onClick={() => setSelectedSlug(note.slug)}
                      aria-current={note.slug === selectedSlug ? "true" : undefined}
                      className="inline-flex min-h-11 max-w-full items-center gap-1.5 text-start font-medium text-foreground hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                    >
                      <span dir="auto" className="truncate">{note.frontmatter.title}</span>
                      {note.frontmatter.confidence === "verified" && (
                        <ShieldCheck className="h-3 w-3 shrink-0 text-primary" />
                      )}
                    </button>
                  ),
                },
                {
                  key: "type",
                  header: isFa ? "نوع" : "Type",
                  narrowHide: true,
                  render: (note) => {
                    const meta = TYPE_META[note.frontmatter.type];
                    return (
                      <span className={cn("rounded border px-1.5 py-1 text-[10px]", meta.colorClass)}>
                        {isFa ? meta.fa : meta.en}
                      </span>
                    );
                  },
                },
              ]}
              renderDetail={(note) => (
                <div className="grid gap-3 text-start sm:grid-cols-2">
                  <dl className="grid gap-1 text-xs text-ink-secondary">
                    <div className="flex flex-wrap gap-1">
                      <dt className="font-semibold text-foreground">{isFa ? "شناسه:" : "Slug:"}</dt>
                      <dd dir="ltr">{note.slug}.md</dd>
                    </div>
                    <div className="flex flex-wrap gap-1">
                      <dt className="font-semibold text-foreground">{isFa ? "واژه‌ها:" : "Words:"}</dt>
                      <dd>{note.wordCount}</dd>
                    </div>
                    <div className="flex flex-wrap gap-1">
                      <dt className="font-semibold text-foreground">{isFa ? "پیوندها:" : "Links:"}</dt>
                      <dd>{note.links.length}</dd>
                    </div>
                  </dl>
                  <div className="min-w-0">
                    <p className="line-clamp-3 break-words text-xs leading-5 text-ink-secondary">
                      {note.body.trim() || (isFa ? "بدنه‌ای برای این یادداشت ثبت نشده است." : "This note has no body content.")}
                    </p>
                    <button
                      type="button"
                      onClick={() => setSelectedSlug(note.slug)}
                      className="mt-2 inline-flex min-h-11 items-center gap-1 text-xs font-semibold text-primary hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                    >
                      {isFa ? "باز کردن یادداشت" : "Open note"}
                    </button>
                  </div>
                </div>
              )}
            />
          ) : null}
        </div>

        {/* Vault Folder Footer */}
        <div className="border-t border-border-subtle bg-surface-elevated px-3 py-2 font-mono text-[9px] text-muted-foreground">
          <div className="flex items-center gap-1.5">
            <FolderOpen className="h-3 w-3 shrink-0 text-primary" />
            <span dir="ltr" className="truncate" title={vault?.vaultDir ?? ""}>
              {vault?.vaultDir ?? "azark_data/vault"}
            </span>
          </div>
        </div>
      </aside>

      {/* CENTER PANE: Editor / Split / Preview */}
      <main className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-canvas">
        {activeNote && liveParsed ? (
          <>
            {/* Note Toolbar */}
            <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-surface px-3 py-2 sm:px-4">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <FileText className="h-4 w-4 shrink-0 text-primary" />
                  <h2 dir="auto" className="truncate text-sm font-semibold text-foreground">
                    {liveParsed.frontmatter.title}
                  </h2>
                  <span
                    className={cn(
                      "rounded border px-1.5 py-0.5 font-mono text-[9px]",
                      TYPE_META[liveParsed.frontmatter.type].colorClass
                    )}
                  >
                    {isFa
                      ? TYPE_META[liveParsed.frontmatter.type].fa
                      : TYPE_META[liveParsed.frontmatter.type].en}
                  </span>
                  <span
                    className={cn(
                      "rounded border px-1.5 py-0.5 font-mono text-[9px] uppercase",
                      liveParsed.frontmatter.confidence === "verified"
                        ? "border-primary/40 bg-primary/10 text-primary"
                        : liveParsed.frontmatter.confidence === "deprecated"
                          ? "border-accent-danger/40 bg-accent-danger/10 text-accent-danger"
                          : "border-border-subtle bg-surface-elevated text-muted-foreground"
                    )}
                  >
                    {liveParsed.frontmatter.confidence}
                  </span>
                  {isDirty && (
                    <span className="font-mono text-[9px] text-accent-warning">
                      {isFa ? "● ذخیره نشده" : "● Unsaved"}
                    </span>
                  )}
                </div>
                {(liveParsed.frontmatter.aliases.length > 0 ||
                  liveParsed.frontmatter.tags.length > 0) && (
                  <div className="mt-1 flex flex-wrap items-center gap-1.5 font-mono text-[9px] text-muted-foreground">
                    {liveParsed.frontmatter.aliases.map((a) => (
                      <span
                        key={a}
                        dir="auto"
                        className="rounded border border-border-subtle bg-surface-subtle px-1.5 py-0.5 text-ink-secondary"
                      >
                        alias: {a}
                      </span>
                    ))}
                    {liveParsed.frontmatter.tags.map((t) => (
                      <span
                        key={t}
                        className="rounded border border-accent-secondary/30 bg-accent-secondary/10 px-1.5 py-0.5 text-accent-secondary"
                      >
                        #{t}
                      </span>
                    ))}
                  </div>
                )}
              </div>

              <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px]">
                <div className="inline-flex rounded border border-border-subtle bg-surface-elevated p-0.5">
                  {(
                    [
                      { id: "edit", icon: Pencil, fa: "ویرایش", en: "Edit" },
                      { id: "split", icon: Columns2, fa: "دوستونه", en: "Split" },
                      { id: "preview", icon: Eye, fa: "پیش‌نمایش", en: "Preview" },
                    ] as const
                  ).map((m) => (
                    <button
                      key={m.id}
                      type="button"
                      onClick={() => setEditorMode(m.id)}
                      className={cn(
                        "inline-flex items-center gap-1 rounded px-2 py-1 transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer",
                        editorMode === m.id
                          ? "bg-accent text-primary font-semibold"
                          : "text-muted-foreground hover:text-foreground"
                      )}
                    >
                      <m.icon className="h-3 w-3" />
                      <span>{isFa ? m.fa : m.en}</span>
                    </button>
                  ))}
                </div>

                <button
                  type="button"
                  disabled={!isDirty || isSaving}
                  onClick={() => void handleSave()}
                  className="inline-flex items-center gap-1 rounded border border-primary/45 bg-primary/10 px-2.5 py-1 font-semibold text-primary transition-colors hover:bg-accent focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-40 cursor-pointer"
                >
                  {isSaving ? <Loader2 className="h-3 w-3 animate-spin" /> : <Save className="h-3 w-3" />}
                  <span>{isFa ? "ذخیره" : "Save"}</span>
                </button>

                {confirmDelete ? (
                  <div className="inline-flex items-center gap-1">
                    <button
                      type="button"
                      onClick={() => void handleDelete()}
                      className="rounded border border-accent-danger/50 bg-accent-danger/10 px-2 py-1 font-semibold text-accent-danger transition-colors hover:bg-accent-danger/20 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer"
                    >
                      {isFa ? "تایید حذف" : "Confirm"}
                    </button>
                    <button
                      type="button"
                      onClick={() => setConfirmDelete(false)}
                      className="rounded border border-border-strong bg-surface-elevated px-2 py-1 text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer"
                    >
                      {isFa ? "لغو" : "Cancel"}
                    </button>
                  </div>
                ) : (
                  <button
                    type="button"
                    onClick={() => setConfirmDelete(true)}
                    aria-label={isFa ? "حذف یادداشت" : "Delete note"}
                    title={isFa ? "حذف یادداشت" : "Delete note"}
                    className="rounded border border-border-subtle bg-surface-elevated p-1.5 text-muted-foreground transition-colors hover:border-accent-danger/45 hover:text-accent-danger focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                )}
              </div>
            </div>

            {/* Editor & Preview Surface */}
            <div className="flex min-h-0 flex-1 flex-col overflow-hidden sm:flex-row">
              {(editorMode === "edit" || editorMode === "split") && (
                <div
                  className={cn(
                    "flex min-h-0 flex-1 flex-col",
                    editorMode === "split" && "border-b border-border-subtle sm:border-b-0 sm:border-e"
                  )}
                >
                  <textarea
                    dir="auto"
                    value={draftMarkdown}
                    onChange={(e) => {
                      setDraftMarkdown(e.target.value);
                      setIsDirty(true);
                    }}
                    aria-label={isFa ? "ویرایشگر متن یادداشت" : "Markdown note editor"}
                    spellCheck={false}
                    className="h-full w-full flex-1 resize-none bg-canvas p-4 font-mono text-xs leading-6 text-foreground focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-primary"
                  />
                </div>
              )}

              {(editorMode === "preview" || editorMode === "split") && (
                <div className="min-h-0 flex-1 overflow-y-auto bg-surface p-4 sm:p-5">
                  <VaultMarkdownPreview
                    body={liveParsed.body}
                    aliasMap={vault?.aliasMap ?? {}}
                    onOpenNote={(slug) => setSelectedSlug(slug)}
                    onCreateUnresolved={(target) => void handleCreateNote(target, "note")}
                  />
                </div>
              )}
            </div>
          </>
        ) : (
          <div className="flex flex-1 items-center justify-center p-4 text-center font-mono text-xs text-muted-foreground">
            {isLoading
              ? isFa
                ? "در حال خواندن خزانه از دیسک..."
                : "Loading vault from disk..."
              : isFa
                ? "یک یادداشت انتخاب کنید یا یادداشت جدید بسازید."
                : "Select a note or create a new one."}
          </div>
        )}
      </main>

      {/* RIGHT PANE: Backlinks & Zero-VRAM Local Graph */}
      <aside className="hidden w-80 shrink-0 flex-col border-s border-border-subtle bg-surface xl:flex">
        <div className="grid grid-cols-2 gap-1 border-b border-border-subtle bg-surface-elevated p-1.5 font-mono text-[10px]">
          <button
            type="button"
            onClick={() => setRightTab("links")}
            className={cn(
              "inline-flex items-center justify-center gap-1 rounded py-1.5 transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer",
              rightTab === "links"
                ? "bg-accent font-semibold text-primary"
                : "text-muted-foreground hover:text-foreground"
            )}
          >
            <Link2 className="h-3 w-3" />
            <span>{isFa ? "لینک‌ها و بک‌لینک" : "Links & Backlinks"}</span>
          </button>
          <button
            type="button"
            onClick={() => setRightTab("graph")}
            className={cn(
              "inline-flex items-center justify-center gap-1 rounded py-1.5 transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer",
              rightTab === "graph"
                ? "bg-accent font-semibold text-primary"
                : "text-muted-foreground hover:text-foreground"
            )}
          >
            <Network className="h-3 w-3" />
            <span>{isFa ? "گراف محلی" : "Local Graph"}</span>
          </button>
        </div>

        {rightTab === "links" ? (
          <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-3 font-mono text-[11px]">
            {/* Outgoing Links */}
            <section className="space-y-1.5">
              <div className="text-[10px] uppercase tracking-wider text-muted-foreground">
                {isFa ? "لینک‌های خروجی" : "Outgoing Links"} ({activeNote?.links.length ?? 0})
              </div>
              {activeNote && activeNote.links.length > 0 ? (
                <div className="space-y-1">
                  {activeNote.links.map((lk, idx) => (
                    <button
                      key={`${lk.target}-${idx}`}
                      type="button"
                      onClick={() => {
                        if (lk.resolved && lk.targetSlug) {
                          setSelectedSlug(lk.targetSlug);
                        } else {
                          void handleCreateNote(lk.target, "note");
                        }
                      }}
                      className="flex w-full items-center justify-between gap-2 rounded border border-border-subtle bg-surface-subtle px-2 py-1.5 text-start transition-colors hover:border-primary/40 hover:bg-surface-elevated focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer"
                    >
                      <span dir="auto" className="truncate text-foreground">
                        [[{lk.target}]]
                      </span>
                      <span
                        className={cn(
                          "shrink-0 rounded px-1 py-0.5 text-[9px]",
                          lk.resolved
                            ? "bg-primary/10 text-primary"
                            : "bg-accent-warning/10 text-accent-warning"
                        )}
                      >
                        {lk.resolved ? (isFa ? "متصل" : "OPEN") : isFa ? "+ ساخت" : "+ CREATE"}
                      </span>
                    </button>
                  ))}
                </div>
              ) : (
                <div className="text-[10px] text-muted-foreground">
                  {isFa ? "لینک خروجی ثبت نشده است." : "No outgoing wikilinks."}
                </div>
              )}
            </section>

            {/* Incoming Backlinks */}
            <section className="space-y-1.5">
              <div className="text-[10px] uppercase tracking-wider text-muted-foreground">
                {isFa ? "بک‌لینک‌های ورودی" : "Backlinks"} ({activeBacklinks.length})
              </div>
              {activeBacklinks.length > 0 ? (
                <div className="space-y-1.5">
                  {activeBacklinks.map((bl, idx) => (
                    <button
                      key={`${bl.sourceSlug}-${bl.line}-${idx}`}
                      type="button"
                      onClick={() => setSelectedSlug(bl.sourceSlug)}
                      className="block w-full rounded border border-border-subtle bg-surface-subtle p-2 text-start transition-colors hover:border-primary/40 hover:bg-surface-elevated focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer"
                    >
                      <div className="flex items-center justify-between gap-1">
                        <span dir="auto" className="truncate font-semibold text-primary">
                          {bl.sourceTitle}
                        </span>
                        <span className="text-[9px] text-muted-foreground">L{bl.line}</span>
                      </div>
                      <p dir="auto" className="mt-1 line-clamp-2 font-sans text-[10px] text-ink-secondary">
                        {bl.snippet}
                      </p>
                    </button>
                  ))}
                </div>
              ) : (
                <div className="text-[10px] text-muted-foreground">
                  {isFa ? "هنوز یادداشتی به این صفحه ارجاع نداده است." : "No incoming backlinks yet."}
                </div>
              )}
            </section>

            {/* Evidence Refs */}
            {liveParsed && liveParsed.frontmatter.evidence_refs.length > 0 && (
              <section className="space-y-1.5">
                <div className="text-[10px] uppercase tracking-wider text-muted-foreground">
                  {isFa ? "شواهد و منابع" : "Evidence Refs"} ({liveParsed.frontmatter.evidence_refs.length})
                </div>
                <div className="space-y-1">
                  {liveParsed.frontmatter.evidence_refs.map((ref) => (
                    <div
                      key={ref}
                      dir="ltr"
                      className="truncate rounded border border-border-subtle bg-canvas px-2 py-1 text-[10px] text-ink-secondary"
                      title={ref}
                    >
                      {ref}
                    </div>
                  ))}
                </div>
              </section>
            )}
          </div>
        ) : (
          <div className="flex min-h-0 flex-1 flex-col">
            <div className="flex items-center justify-between border-b border-border-subtle px-3 py-1.5 font-mono text-[10px]">
              <span className="text-muted-foreground">
                {isFa ? "گراف محلی (Zero-VRAM)" : "Local Ego Graph"}
              </span>
              <div className="inline-flex gap-1">
                {([1, 2] as const).map((h) => (
                  <button
                    key={h}
                    type="button"
                    onClick={() => setGraphHops(h)}
                    className={cn(
                      "rounded border px-1.5 py-0.5 transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer",
                      graphHops === h
                        ? "border-primary/45 bg-accent text-primary"
                        : "border-border-subtle text-muted-foreground hover:border-border-strong hover:text-foreground"
                    )}
                  >
                    {h}-Hop
                  </button>
                ))}
              </div>
            </div>
            <div dir="ltr" className="min-h-0 flex-1 bg-canvas">
              <ReactFlow
                className="azark-flow"
                nodes={egoFlow.nodes}
                edges={egoFlow.edges}
                fitView
                onNodeClick={(_ev, node) => {
                  if (node.id.startsWith("unresolved:")) {
                    const label = String((node.data as { label?: string })?.label ?? "");
                    if (label) void handleCreateNote(label, "note");
                  } else {
                    setSelectedSlug(node.id);
                  }
                }}
                proOptions={{ hideAttribution: true }}
              >
                <Background color="var(--border-subtle)" gap={18} size={1} variant={BackgroundVariant.Dots} />
                <Controls showInteractive={false} />
              </ReactFlow>
            </div>
          </div>
        )}
      </aside>
    </div>
  );
}
