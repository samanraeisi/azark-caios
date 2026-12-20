"use client";

import { useEffect, useMemo, useState } from "react";
import { Eye, ShieldAlert } from "lucide-react";
import { bffFetch } from "@/lib/bff/clientFetch";

// Category names mirror GET /api/v1/operator/quick-commands exactly.
export type QuickCommandCategory =
  | "Code Intelligence"
  | "Git & Repo Ops"
  | "Tri-Hybrid Memory"
  | "Workflow Automation"
  | "Headless Browser & Guarded System";

export type QuickCommandMode = "read_only" | "policy_gate";

export interface QuickCommand {
  id: string;
  category: QuickCommandCategory;
  title: string;
  prompt: string;
  server_id: string;
  mode: QuickCommandMode;
  requires_approval: boolean;
}

const CATEGORIES: QuickCommandCategory[] = [
  "Code Intelligence",
  "Git & Repo Ops",
  "Tri-Hybrid Memory",
  "Workflow Automation",
  "Headless Browser & Guarded System",
];

export const DEFAULT_QUICK_COMMANDS: QuickCommand[] = [
  {
    id: "policygate-symbol-search",
    category: "Code Intelligence",
    title: "Trace PolicyGate approval validation",
    prompt:
      "Find where PolicyGate validates approval_grant_id in backend/azark_backend and list callers using serena_ro.",
    server_id: "serena_ro",
    mode: "read_only",
    requires_approval: false,
  },
  {
    id: "fastapi-lifespan-docs",
    category: "Code Intelligence",
    title: "Look up FastAPI lifespan documentation",
    prompt: "Look up FastAPI lifespan docs with context7_ro.",
    server_id: "context7_ro",
    mode: "read_only",
    requires_approval: false,
  },
  {
    id: "automation-workflow-health",
    category: "Workflow Automation",
    title: "List workflows and run a health diagnostic",
    prompt: "List all workflows on automation_ro and run n8n_health_check in diagnostic mode.",
    server_id: "automation_ro",
    mode: "read_only",
    requires_approval: false,
  },
  {
    id: "automation-webhook-postgres",
    category: "Workflow Automation",
    title: "Validate a workflow and prepare its creation",
    prompt:
      "Validate a webhook-to-Postgres workflow JSON via automation_ro, then prepare creation via automation_rw.",
    server_id: "automation_rw",
    mode: "policy_gate",
    requires_approval: true,
  },
  {
    id: "git-status-history",
    category: "Git & Repo Ops",
    title: "Check repository status and recent commits",
    prompt: "Check git status and last 5 commits in AZARK-core using git_rw.",
    server_id: "git_rw",
    mode: "policy_gate",
    requires_approval: true,
  },
  {
    id: "postgres-distillation-count",
    category: "Tri-Hybrid Memory",
    title: "Count accepted distillation rows by domain",
    prompt:
      "Query postgres_rw to count accepted rows in distillation_traces by domain.",
    server_id: "postgres_rw",
    mode: "policy_gate",
    requires_approval: true,
  },
  {
    id: "neo4j-qdrant-memory",
    category: "Tri-Hybrid Memory",
    title: "Inspect graph and vector memory",
    prompt:
      "Inspect Neo4j schema via neo4j_rw and search azark_mcp_memory via qdrant_rw.",
    server_id: "neo4j_rw",
    mode: "policy_gate",
    requires_approval: true,
  },
  {
    id: "openapi-browser-snapshot",
    category: "Headless Browser & Guarded System",
    title: "Capture the local OpenAPI snapshot",
    prompt:
      "Open http://127.0.0.1:8000/openapi.json with playwright_ro headless and capture a snapshot.",
    server_id: "playwright_ro",
    mode: "read_only",
    requires_approval: false,
  },
  {
    id: "skills-catalog-list",
    category: "Headless Browser & Guarded System",
    title: "List the skills catalog files",
    prompt: "List skills catalog files using desktop_commander_rw.",
    server_id: "desktop_commander_rw",
    mode: "policy_gate",
    requires_approval: true,
  },
];

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function isCategory(value: unknown): value is QuickCommandCategory {
  return CATEGORIES.some((category) => category === value);
}

/**
 * Parses the live GET /api/v1/operator/quick-commands payload:
 * `{ status, language, categories, commands: [...], total }` where each
 * command is `{ id, category, title, prompt, server_id, mode,
 * requires_approval }`. Malformed items are dropped; an empty result
 * signals the caller to keep the bundled fallback presets.
 */
export function parseQuickCommands(payload: unknown): QuickCommand[] {
  const rows = Array.isArray(payload)
    ? payload
    : isRecord(payload) && Array.isArray(payload.commands)
      ? payload.commands
      : [];

  const parsed: QuickCommand[] = [];
  const seenIds = new Set<string>();
  for (const value of rows) {
    if (!isRecord(value)) continue;
    const {
      id,
      category,
      title,
      prompt,
      server_id: serverId,
      mode,
      requires_approval: requiresApproval,
    } = value;
    if (typeof id !== "string" || !id.trim() || seenIds.has(id.trim())) continue;
    if (!isCategory(category)) continue;
    if (typeof title !== "string" || !title.trim()) continue;
    if (typeof prompt !== "string" || !prompt.trim()) continue;
    if (typeof serverId !== "string" || !serverId.trim()) continue;
    if (mode !== "read_only" && mode !== "policy_gate") continue;
    if (typeof requiresApproval !== "boolean") continue;
    if (requiresApproval !== (mode === "policy_gate")) continue;
    seenIds.add(id.trim());
    parsed.push({
      id: id.trim(),
      category,
      title: title.trim(),
      prompt: prompt.trim(),
      server_id: serverId.trim(),
      mode,
      requires_approval: requiresApproval,
    });
  }
  return parsed;
}

interface QuickCommandsProps {
  open: boolean;
  onToggle: () => void;
  onSelectCommand: (prompt: string) => void;
}

export default function QuickCommands({
  open,
  onToggle,
  onSelectCommand,
}: QuickCommandsProps) {
  const [commands, setCommands] = useState(DEFAULT_QUICK_COMMANDS);
  const [usingFallback, setUsingFallback] = useState(true);
  const [activeCategory, setActiveCategory] = useState<QuickCommandCategory | "All">("All");

  useEffect(() => {
    const controller = new AbortController();
    bffFetch<unknown>("/api/v1/operator/quick-commands", {
      method: "GET",
      signal: controller.signal,
    })
      .then((payload) => {
        const remoteCommands = parseQuickCommands(payload);
        if (remoteCommands.length > 0) {
          setCommands(remoteCommands);
          setUsingFallback(false);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setUsingFallback(true);
      });

    return () => controller.abort();
  }, []);

  const visibleCommands = useMemo(
    () =>
      activeCategory === "All"
        ? commands
        : commands.filter((command) => command.category === activeCategory),
    [activeCategory, commands]
  );

  return (
    <section dir="ltr" className="mx-auto w-full max-w-3xl px-4 pb-2">
      <div className="mb-2 flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <h3 className="font-mono text-[11px] font-semibold uppercase tracking-wider text-ink-secondary">
            Quick Commands
          </h3>
          <span className="hidden text-[10px] text-ink-muted sm:inline">
            {usingFallback ? "Built-in presets" : "Live presets"}
          </span>
        </div>
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          className="inline-flex min-h-11 shrink-0 items-center gap-1 rounded border border-border-subtle bg-surface px-2 font-mono text-[10px] text-ink-secondary transition-colors hover:border-primary/45 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9"
        >
          {open ? "Hide" : "Show"}
        </button>
      </div>

      {open && (
        <div id="chat-quick-command-list" className="space-y-2.5 rounded-xl border border-border-subtle bg-surface p-3">
          <ol className="grid gap-1 border-b border-border-subtle pb-2 font-sans text-[11px] leading-4 text-ink-muted sm:grid-cols-3 sm:gap-2">
            <li>1. Write a clear English verb + target.</li>
            <li>2. Read-only tools run directly.</li>
            <li>3. Write tools pause for single-use PolicyGate approval.</li>
          </ol>

          <div role="group" aria-label="Quick command categories" className="flex flex-wrap gap-1.5">
            {(["All", ...CATEGORIES] as const).map((category) => (
              <button
                key={category}
                type="button"
                aria-pressed={activeCategory === category}
                onClick={() => setActiveCategory(category)}
                className={
                  "min-h-11 rounded-full border px-2.5 py-1 font-mono text-[10px] transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9 " +
                  (activeCategory === category
                    ? "border-primary/45 bg-primary/10 text-primary"
                    : "border-border-subtle bg-canvas text-ink-muted hover:text-ink-primary")
                }
              >
                {category}
              </button>
            ))}
          </div>

          <div className="grid grid-cols-1 gap-2 @lg/workspace:grid-cols-2">
            {visibleCommands.map((command) => (
              <button
                key={command.id}
                type="button"
                dir="ltr"
                onClick={() => onSelectCommand(command.prompt)}
                className="group min-h-11 rounded-lg border border-border-subtle bg-canvas p-2.5 text-left transition-colors hover:border-primary/45 hover:bg-surface focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary motion-reduce:transition-none cursor-pointer"
              >
                <span className="mb-1.5 flex flex-wrap items-center justify-between gap-1.5">
                  <span className="font-sans text-xs font-medium text-ink-primary">
                    {command.title}
                  </span>
                  <span
                    className={
                      "shrink-0 rounded-full border px-1.5 py-0.5 font-mono text-[9px] font-semibold " +
                      (!command.requires_approval
                        ? "border-primary/35 bg-primary/10 text-primary"
                        : "border-accent-warning/35 bg-accent-warning/10 text-accent-warning")
                    }
                  >
                    {command.requires_approval
                      ? <ShieldAlert className="me-1 inline h-3 w-3" aria-hidden="true" />
                      : <Eye className="me-1 inline h-3 w-3" aria-hidden="true" />}
                    {command.requires_approval ? "PolicyGate Approval" : "Read-Only"}
                  </span>
                </span>
                <span className="block break-words font-mono text-[10px] leading-4 text-ink-muted">
                  {command.prompt}
                </span>
                <span className="mt-1 block font-mono text-[9px] text-ink-muted">
                  {command.server_id} · {command.mode === "policy_gate" ? "policy_gate" : "read_only"}
                </span>
              </button>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
