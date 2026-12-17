"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { toast } from "sonner";
import {
  AudioLines,
  Brain,
  Code2,
  CornerDownLeft,
  FileCode2,
  Languages,
  Loader2,
  MessageSquare,
  MessageSquarePlus,
  PanelRightOpen,
  RefreshCw,
  Route,
  Search,
  Sparkles,
  Terminal,
  X,
} from "lucide-react";
import { bffFetch } from "@/lib/bff/clientFetch";
import type { PrimarySidebarItem, PrimarySidebarTab } from "@/components/shell/PrimarySidebar";
import { cn } from "@/lib/ui/cn";

type SpotlightScope = "ALL" | "CODEBASE" | "THREADS" | "ACTIONS" | "VIEWS";

export const SPOTLIGHT_PENDING_NODE_KEY = "azark.spotlight.pendingGraphNode";

interface CodebaseNodeEntry {
  id: string;
  numericId: number | null;
  label: string;
  kind: string;
  path: string;
  qualifiedName: string;
  startLine: number;
  degree: number;
}

interface StoredThreadEntry {
  id: string;
  title: string;
  updatedAt?: string;
  messageCount: number;
}

interface SpotlightResultItem {
  id: string;
  group: "CODEBASE" | "THREADS" | "ACTIONS" | "VIEWS";
  title: string;
  subtitle?: string;
  badge?: string;
  icon: React.ReactNode;
  onSelect: () => void;
}

export interface GlobalSpotlightProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  locale: string;
  activeTab: PrimarySidebarTab;
  navItems: PrimarySidebarItem[];
  onSelectTab: (tab: PrimarySidebarTab) => void;
  onToggleLocale: () => void;
  onToggleInspector: () => void;
  onReconnectWs: () => void;
  onToggleAzarkCode?: () => void;
}

// Module-level cache keeps subsequent Ctrl+K openings instant (0ms network wait)
let cachedCodebaseNodes: CodebaseNodeEntry[] | null = null;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function normalizeGraphNodes(raw: unknown): CodebaseNodeEntry[] {
  let list: unknown[] = [];
  if (Array.isArray(raw)) {
    list = raw;
  } else if (isRecord(raw)) {
    if (Array.isArray(raw.nodes)) {
      list = raw.nodes;
    } else if (isRecord(raw.graph) && Array.isArray(raw.graph.nodes)) {
      list = raw.graph.nodes;
    } else if (isRecord(raw.data) && Array.isArray(raw.data.nodes)) {
      list = raw.data.nodes;
    }
  }

  const out: CodebaseNodeEntry[] = [];
  for (let i = 0; i < list.length; i++) {
    const item = list[i];
    if (!isRecord(item)) continue;

    const numericId =
      typeof item.id === "number"
        ? item.id
        : typeof item.id === "string" && /^\d+$/.test(item.id)
          ? Number(item.id)
          : null;
    const id =
      numericId !== null
        ? String(numericId)
        : typeof item.id === "string" && item.id
          ? item.id
          : `node-${i}`;

    // Backend schema: `label` holds the node kind (File, Class, Function, Route); `name` holds the symbol
    const kind =
      typeof item.label === "string" && item.label.trim()
        ? item.label.trim().toUpperCase()
        : typeof item.kind === "string" && item.kind.trim()
          ? item.kind.trim().toUpperCase()
          : typeof item.type === "string" && item.type.trim()
            ? item.type.trim().toUpperCase()
            : "NODE";

    const rawName = typeof item.name === "string" ? item.name.trim() : "";
    const qualifiedName = typeof item.qualified_name === "string" ? item.qualified_name.trim() : "";

    let displayLabel = rawName || qualifiedName || `#${id}`;
    if (kind === "ROUTE" && qualifiedName.startsWith("__route__")) {
      const parts = qualifiedName.split("__").filter(Boolean);
      if (parts.length >= 3) {
        displayLabel = `${parts[1]} ${parts.slice(2).join("__")}`;
      }
    }

    const path =
      typeof item.file_path === "string"
        ? item.file_path.trim()
        : typeof item.path === "string"
          ? item.path.trim()
          : "";
    const startLine = typeof item.start_line === "number" ? item.start_line : 0;
    const degree = typeof item.degree === "number" ? item.degree : 0;

    out.push({
      id,
      numericId,
      label: displayLabel,
      kind,
      path,
      qualifiedName,
      startLine,
      degree,
    });
  }

  // Prioritize real source-backed nodes with higher graph degree for empty-query browsing
  out.sort((a, b) => {
    const aHasPath = a.path ? 1 : 0;
    const bHasPath = b.path ? 1 : 0;
    if (aHasPath !== bHasPath) return bHasPath - aHasPath;
    return b.degree - a.degree;
  });

  return out;
}

function scoreCodeNode(node: CodebaseNodeEntry, q: string): number {
  const lbl = node.label.toLowerCase();
  const path = node.path.toLowerCase();
  const qn = node.qualifiedName.toLowerCase();
  const kind = node.kind.toLowerCase();

  if (lbl === q) return 100;
  if (lbl.startsWith(q)) return 85;
  if (lbl.includes(q)) return 70;
  if (path.includes(q)) return 55;
  if (qn.includes(q)) return 40;
  if (kind.includes(q)) return 25;
  return 0;
}

function renderNodeIcon(kind: string): React.ReactNode {
  if (kind === "FILE" || kind === "MODULE") {
    return <FileCode2 className="h-3.5 w-3.5 text-[#34D399]" />;
  }
  if (kind === "ROUTE" || kind === "ENDPOINT") {
    return <Route className="h-3.5 w-3.5 text-amber-accent" />;
  }
  return <Code2 className="h-3.5 w-3.5 text-[#38BDF8]" />;
}

function readLocalChatThreads(): StoredThreadEntry[] {
  if (typeof window === "undefined") return [];
  try {
    const raw = window.localStorage.getItem("azark_chat_threads_v1");
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter((t): t is Record<string, unknown> => isRecord(t) && typeof t.id === "string")
      .map((t) => ({
        id: String(t.id),
        title: typeof t.title === "string" && t.title.trim() ? t.title : "Operator Session",
        updatedAt: typeof t.updatedAt === "string" ? t.updatedAt : undefined,
        messageCount: Array.isArray(t.messages) ? t.messages.length : 0,
      }));
  } catch {
    return [];
  }
}

export default function GlobalSpotlight({
  open,
  onOpenChange,
  locale,
  activeTab,
  navItems,
  onSelectTab,
  onToggleLocale,
  onToggleInspector,
  onReconnectWs,
  onToggleAzarkCode,
}: GlobalSpotlightProps) {
  const isFa = locale === "fa";
  const [query, setQuery] = useState("");
  const [scope, setScope] = useState<SpotlightScope>("ALL");
  const [activeIndex, setActiveIndex] = useState(0);
  const [codeNodes, setCodeNodes] = useState<CodebaseNodeEntry[]>(() => cachedCodebaseNodes ?? []);
  const [isLoadingCode, setIsLoadingCode] = useState(false);
  const [codeError, setCodeError] = useState<string | null>(null);
  const [threads, setThreads] = useState<StoredThreadEntry[]>([]);

  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const initTimer = setTimeout(() => {
      setQuery("");
      setScope("ALL");
      setActiveIndex(0);
      setThreads(readLocalChatThreads());
    }, 0);

    const focusTimer = setTimeout(() => {
      inputRef.current?.focus();
    }, 15);

    if (cachedCodebaseNodes === null) {
      let cancelled = false;
      const loadTimer = setTimeout(() => {
        if (cancelled) return;
        setIsLoadingCode(true);
        setCodeError(null);
        void bffFetch<unknown>("/api/codebase/graph")
          .then((res) => {
            if (cancelled) return;
            const parsed = normalizeGraphNodes(res);
            cachedCodebaseNodes = parsed;
            setCodeNodes(parsed);
          })
          .catch(() => {
            if (!cancelled) {
              setCodeError(isFa ? "ایندکس کدبیس در دسترس نیست" : "Codebase graph index unavailable");
            }
          })
          .finally(() => {
            if (!cancelled) setIsLoadingCode(false);
          });
      }, 0);
      return () => {
        cancelled = true;
        clearTimeout(initTimer);
        clearTimeout(focusTimer);
        clearTimeout(loadTimer);
      };
    }

    return () => {
      clearTimeout(initTimer);
      clearTimeout(focusTimer);
    };
  }, [open, isFa]);

  const closeSpotlight = useCallback(() => onOpenChange(false), [onOpenChange]);

  const results = useMemo<SpotlightResultItem[]>(() => {
    const q = query.trim().toLowerCase();
    const items: SpotlightResultItem[] = [];

    // 1) Codebase Graph Nodes (scored when searching; top source nodes when empty)
    if (scope === "ALL" || scope === "CODEBASE") {
      const limit = scope === "CODEBASE" ? 30 : q ? 14 : 6;
      let pickedNodes: CodebaseNodeEntry[];

      if (!q) {
        pickedNodes = codeNodes.slice(0, limit);
      } else {
        const scored: Array<{ node: CodebaseNodeEntry; score: number }> = [];
        for (let i = 0; i < codeNodes.length; i++) {
          const s = scoreCodeNode(codeNodes[i], q);
          if (s > 0) scored.push({ node: codeNodes[i], score: s });
        }
        scored.sort((a, b) => b.score - a.score || b.node.degree - a.node.degree);
        pickedNodes = scored.slice(0, limit).map((e) => e.node);
      }

      for (const node of pickedNodes) {
        const subtitle = node.path
          ? node.startLine > 0
            ? `${node.path}:${node.startLine}`
            : node.path
          : node.qualifiedName || `#${node.id}`;

        items.push({
          id: `code-${node.id}`,
          group: "CODEBASE",
          title: node.label,
          subtitle,
          badge: node.kind,
          icon: renderNodeIcon(node.kind),
          onSelect: () => {
            const payload = {
              id: node.numericId ?? node.id,
              label: node.label,
              path: node.path,
            };
            try {
              window.sessionStorage.setItem(SPOTLIGHT_PENDING_NODE_KEY, JSON.stringify(payload));
            } catch {
              // Ignore sessionStorage restrictions
            }
            onSelectTab("GRAPH");
            window.dispatchEvent(
              new CustomEvent("azark:spotlight:select-node", { detail: payload })
            );
            if (node.path && typeof navigator !== "undefined" && navigator.clipboard) {
              void navigator.clipboard.writeText(node.path).catch(() => {});
            }
            toast.info(
              node.path
                ? `${node.label} · ${node.path}`
                : `Focused ${node.label} in Codebase Graph`
            );
            closeSpotlight();
          },
        });
      }
    }

    // 2) Saved Command Center Threads
    if (scope === "ALL" || scope === "THREADS") {
      for (const th of threads) {
        if (q && !th.title.toLowerCase().includes(q)) continue;
        items.push({
          id: `thread-${th.id}`,
          group: "THREADS",
          title: th.title,
          subtitle: `${th.messageCount} ${th.messageCount === 1 ? "message" : "messages"}`,
          badge: "THREAD",
          icon: <MessageSquare className="h-3.5 w-3.5 text-[#34D399]" />,
          onSelect: () => {
            onSelectTab("CHAT");
            window.dispatchEvent(
              new CustomEvent("azark:spotlight:select-thread", {
                detail: { threadId: th.id },
              })
            );
            closeSpotlight();
          },
        });
      }
    }

    // 3) Quick OS Actions
    if (scope === "ALL" || scope === "ACTIONS") {
      const quickActions: SpotlightResultItem[] = [
        {
          id: "act-new-thread",
          group: "ACTIONS",
          title: isFa ? "شروع مکالمه جدید در Command Center" : "Start New Conversation",
          subtitle: "Command Center · @assistant-ui thread",
          badge: "ACTION",
          icon: <MessageSquarePlus className="h-3.5 w-3.5 text-[#34D399]" />,
          onSelect: () => {
            onSelectTab("CHAT");
            window.dispatchEvent(new CustomEvent("azark:spotlight:new-thread"));
            closeSpotlight();
          },
        },
        {
          id: "act-open-brain",
          group: "ACTIONS",
          title: isFa ? "باز کردن هسته صوتی AZARK Brain" : "Open AZARK Brain Voice Core",
          subtitle: "Local Speaches STT/TTS · Realtime orb",
          badge: "VOICE",
          icon: <AudioLines className="h-3.5 w-3.5 text-[#34D399]" />,
          onSelect: () => {
            onSelectTab("CHAT");
            window.dispatchEvent(new CustomEvent("azark:spotlight:open-brain"));
            closeSpotlight();
          },
        },
        ...(onToggleAzarkCode
          ? ([
              {
                id: "act-toggle-azark-code",
                group: "ACTIONS",
                title: isFa ? "باز کردن AZARK Code" : "Open AZARK Code",
                subtitle: "AZARK Code terminal · Ctrl+`",
                badge: "CODE",
                icon: <Terminal className="h-3.5 w-3.5 text-[#34D399]" />,
                onSelect: () => {
                  onToggleAzarkCode();
                  closeSpotlight();
                },
              },
            ] as SpotlightResultItem[])
          : []),
        {
          id: "act-toggle-inspector",
          group: "ACTIONS",
          title: isFa ? "باز و بسته کردن پنل EventBus" : "Toggle EventBus Inspector",
          subtitle: "Live WebSocket telemetry frames",
          badge: "BUS",
          icon: <PanelRightOpen className="h-3.5 w-3.5 text-ink-secondary" />,
          onSelect: () => {
            onToggleInspector();
            closeSpotlight();
          },
        },
        {
          id: "act-reconnect-ws",
          group: "ACTIONS",
          title: isFa ? "اتصال مجدد WebSocket مرکزی" : "Reconnect Shared WebSocket",
          subtitle: "Re-handshake BFF stream token",
          badge: "WS",
          icon: <RefreshCw className="h-3.5 w-3.5 text-ink-secondary" />,
          onSelect: () => {
            onReconnectWs();
            closeSpotlight();
          },
        },
        {
          id: "act-toggle-lang",
          group: "ACTIONS",
          title: isFa ? "تغییر زبان رابط کاربری به انگلیسی" : "Switch Interface Language (FA / EN)",
          subtitle: "Toggle RTL / LTR layout direction",
          badge: isFa ? "EN" : "FA",
          icon: <Languages className="h-3.5 w-3.5 text-ink-secondary" />,
          onSelect: () => {
            onToggleLocale();
            closeSpotlight();
          },
        },
      ];

      for (const act of quickActions) {
        if (
          q &&
          !act.title.toLowerCase().includes(q) &&
          !(act.subtitle?.toLowerCase().includes(q)) &&
          !(act.badge?.toLowerCase().includes(q))
        ) {
          continue;
        }
        items.push(act);
      }
    }

    // 4) Workspace Modules
    if (scope === "VIEWS" || (scope === "ALL" && q.length > 0)) {
      for (const nav of navItems) {
        if (
          q &&
          !nav.label.toLowerCase().includes(q) &&
          !nav.shortLabel.toLowerCase().includes(q) &&
          !nav.id.toLowerCase().includes(q)
        ) {
          continue;
        }
        items.push({
          id: `view-${nav.id}`,
          group: "VIEWS",
          title: nav.label,
          subtitle: nav.section,
          badge: nav.id === activeTab ? "ACTIVE" : "VIEW",
          icon: nav.icon,
          onSelect: () => {
            onSelectTab(nav.id);
            closeSpotlight();
          },
        });
      }
    }

    return items;
  }, [
    activeTab,
    closeSpotlight,
    codeNodes,
    isFa,
    navItems,
    onReconnectWs,
    onSelectTab,
    onToggleAzarkCode,
    onToggleInspector,
    onToggleLocale,
    query,
    scope,
    threads,
  ]);

  const [prevQueryScope, setPrevQueryScope] = useState(`${scope}::${query}`);
  const queryScopeKey = `${scope}::${query}`;
  if (queryScopeKey !== prevQueryScope) {
    setPrevQueryScope(queryScopeKey);
    setActiveIndex(0);
  }

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        ev.preventDefault();
        closeSpotlight();
      } else if (ev.key === "ArrowDown") {
        ev.preventDefault();
        setActiveIndex((prev) => (results.length > 0 ? (prev + 1) % results.length : 0));
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        setActiveIndex((prev) =>
          results.length > 0 ? (prev - 1 + results.length) % results.length : 0
        );
      } else if (ev.key === "Enter") {
        const picked = results[activeIndex];
        if (picked) {
          ev.preventDefault();
          picked.onSelect();
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [activeIndex, closeSpotlight, open, results]);

  const scopes: Array<{ id: SpotlightScope; label: string; count?: number }> = [
    { id: "ALL", label: isFa ? "همه" : "All" },
    { id: "CODEBASE", label: isFa ? "کدبیس" : "Codebase", count: codeNodes.length || undefined },
    { id: "THREADS", label: isFa ? "مکالمات" : "Threads", count: threads.length || undefined },
    { id: "ACTIONS", label: isFa ? "اکشن‌ها" : "Actions" },
    { id: "VIEWS", label: isFa ? "نماها" : "Views" },
  ];

  return (
    <AnimatePresence>
      {open && (
        <motion.div
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.14 }}
          onClick={closeSpotlight}
          className="fixed inset-0 z-50 flex items-start justify-center bg-[#0A0A0C]/75 px-4 pt-[10vh] backdrop-blur-sm"
        >
          <motion.div
            role="dialog"
            aria-modal="true"
            aria-label="AZARK Global Spotlight"
            initial={{ opacity: 0, y: -10, scale: 0.985 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: -8, scale: 0.985 }}
            transition={{ duration: 0.16, ease: [0.22, 1, 0.36, 1] }}
            onClick={(ev) => ev.stopPropagation()}
            className="flex max-h-[72vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-white/12 bg-[#121214] text-[#EDEDEF] shadow-2xl"
          >
            {/* Search Input Header */}
            <div className="flex items-center gap-3 border-b border-white/8 px-4 py-3">
              {isLoadingCode ? (
                <Loader2 className="h-4 w-4 shrink-0 animate-spin text-[#34D399]" />
              ) : (
                <Search className="h-4 w-4 shrink-0 text-[#34D399]" />
              )}
              <input
                ref={inputRef}
                type="text"
                dir="auto"
                value={query}
                onChange={(ev) => setQuery(ev.target.value)}
                placeholder={
                  isFa
                    ? "جستجو در کدبیس (فایل، کلاس، تابع)، مکالمات یا اکشن‌های AZARK..."
                    : "Search codebase symbols, files, threads, or run OS actions..."
                }
                className="min-w-0 flex-1 bg-transparent font-sans text-sm text-[#EDEDEF] placeholder:text-ink-muted focus:outline-none"
              />
              {query && (
                <button
                  type="button"
                  onClick={() => setQuery("")}
                  className="rounded p-1 text-ink-muted hover:bg-white/5 hover:text-[#EDEDEF] cursor-pointer"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              )}
              <kbd className="rounded border border-white/10 bg-[#0A0A0C] px-1.5 py-0.5 font-mono text-[10px] text-ink-muted">
                ESC
              </kbd>
            </div>

            {/* Scope Filter Pills + Memory Hook Indicator */}
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/6 bg-[#0E0E11] px-4 py-2">
              <div className="flex flex-wrap items-center gap-1">
                {scopes.map((s) => (
                  <button
                    key={s.id}
                    type="button"
                    onClick={() => setScope(s.id)}
                    className={cn(
                      "inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1 font-mono text-[10px] transition-colors cursor-pointer tabular-nums",
                      scope === s.id
                        ? "border border-[#34D399]/40 bg-[#34D399]/14 text-[#EDEDEF]"
                        : "border border-transparent text-ink-muted hover:bg-white/[0.04] hover:text-[#EDEDEF]"
                    )}
                  >
                    <span>{s.label}</span>
                    {s.count !== undefined && (
                      <span className="text-[9px] text-[#34D399]">{s.count}</span>
                    )}
                  </button>
                ))}
              </div>

              <span
                title="Memory index hook will connect once the Memory backend milestone completes"
                className="inline-flex items-center gap-1 rounded-md border border-white/6 bg-[#121214] px-2 py-0.5 font-mono text-[9px] text-ink-muted"
              >
                <Brain className="h-2.5 w-2.5 text-ink-muted/80" />
                <span>{isFa ? "حافظه · به‌زودی" : "Memory · Hook ready"}</span>
              </span>
            </div>

            {/* Results List */}
            <div className="flex-1 overflow-y-auto p-2">
              {codeError && scope === "CODEBASE" && (
                <div className="mb-2 rounded-lg border border-amber-accent/30 bg-amber-accent/10 px-3 py-2 font-mono text-[11px] text-amber-accent">
                  {codeError}
                </div>
              )}

              {results.length === 0 ? (
                <div className="flex flex-col items-center justify-center py-10 text-center">
                  <Sparkles className="h-5 w-5 text-ink-muted/60" />
                  <p className="mt-2 font-mono text-xs text-ink-muted">
                    {isFa ? "نتیجه‌ای یافت نشد." : "No matching codebase nodes, threads, or actions."}
                  </p>
                </div>
              ) : (
                <div className="space-y-0.5">
                  {results.map((item, idx) => {
                    const isFocused = idx === activeIndex;
                    return (
                      <button
                        key={item.id}
                        type="button"
                        onMouseEnter={() => setActiveIndex(idx)}
                        onClick={item.onSelect}
                        className={cn(
                          "flex w-full items-center justify-between gap-3 rounded-xl border px-3 py-2 text-start transition-colors cursor-pointer",
                          isFocused
                            ? "border-[#34D399]/35 bg-[#18181B] text-[#EDEDEF]"
                            : "border-transparent text-ink-secondary hover:bg-white/[0.03]"
                        )}
                      >
                        <div className="flex min-w-0 items-center gap-2.5">
                          <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-white/8 bg-[#0A0A0C]">
                            {item.icon}
                          </span>
                          <div className="min-w-0">
                            <div dir="auto" className="truncate font-sans text-xs font-medium text-[#EDEDEF]">
                              {item.title}
                            </div>
                            {item.subtitle && (
                              <div dir="ltr" className="truncate font-mono text-[10px] text-ink-muted">
                                {item.subtitle}
                              </div>
                            )}
                          </div>
                        </div>

                        <div className="flex shrink-0 items-center gap-2">
                          {item.badge && (
                            <span className="rounded border border-white/10 bg-[#0A0A0C] px-1.5 py-0.5 font-mono text-[9px] uppercase text-ink-muted">
                              {item.badge}
                            </span>
                          )}
                          {isFocused && <CornerDownLeft className="h-3 w-3 text-[#34D399]" />}
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>

            {/* Footer Hints */}
            <div
              dir="ltr"
              className="flex items-center justify-between border-t border-white/8 bg-[#0E0E11] px-4 py-2 font-mono text-[10px] text-ink-muted tabular-nums"
            >
              <span>
                {codeNodes.length > 0
                  ? `${codeNodes.length.toLocaleString()} codebase nodes indexed`
                  : "AZARK Spotlight"}
              </span>
              <span className="hidden sm:inline">↑↓ navigate · Enter open · Esc close</span>
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
