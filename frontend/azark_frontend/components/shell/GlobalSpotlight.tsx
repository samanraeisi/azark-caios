"use client";

import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  AudioLines,
  Languages,
  MessageSquare,
  MessageSquarePlus,
  PanelRightOpen,
  RefreshCw,
  Search,
  Sparkles,
  Terminal,
  X,
} from "lucide-react";
import type { PrimarySidebarItem, PrimarySidebarTab } from "@/components/shell/PrimarySidebar";
import { cn } from "@/lib/ui/cn";
import { CommandNav, type CmdGroup, type CmdItem } from "@/components/command-nav";

type SpotlightScope = "ALL" | "THREADS" | "ACTIONS" | "VIEWS";

interface StoredThreadEntry {
  id: string;
  title: string;
  updatedAt?: string;
  messageCount: number;
}

interface SpotlightResultItem {
  id: string;
  group: "THREADS" | "ACTIONS" | "VIEWS";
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

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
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
  const commandListId = useId();
  const [query, setQuery] = useState("");
  const [scope, setScope] = useState<SpotlightScope>("ALL");
  const [activeIndex, setActiveIndex] = useState(0);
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

    return () => {
      clearTimeout(initTimer);
      clearTimeout(focusTimer);
    };
  }, [open]);

  const closeSpotlight = useCallback(() => onOpenChange(false), [onOpenChange]);

  const results = useMemo<SpotlightResultItem[]>(() => {
    const q = query.trim().toLowerCase();
    const items: SpotlightResultItem[] = [];

    // 1) Saved Command Center Threads
    if (scope === "ALL" || scope === "THREADS") {
      for (const th of threads) {
        if (q && !th.title.toLowerCase().includes(q)) continue;
        items.push({
          id: `thread-${th.id}`,
          group: "THREADS",
          title: th.title,
          subtitle: `${th.messageCount} ${th.messageCount === 1 ? "message" : "messages"}`,
          badge: "THREAD",
          icon: <MessageSquare className="h-3.5 w-3.5 text-primary" />,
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

    // 2) Quick OS Actions
    if (scope === "ALL" || scope === "ACTIONS") {
      const quickActions: SpotlightResultItem[] = [
        {
          id: "act-new-thread",
          group: "ACTIONS",
          title: isFa ? "شروع مکالمه جدید در Command Center" : "Start New Conversation",
          subtitle: "Command Center · @assistant-ui thread",
          badge: "ACTION",
          icon: <MessageSquarePlus className="h-3.5 w-3.5 text-primary" />,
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
          icon: <AudioLines className="h-3.5 w-3.5 text-primary" />,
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
                icon: <Terminal className="h-3.5 w-3.5 text-primary" />,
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

    // 3) Workspace Modules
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

  const commandGroups = useMemo<CmdGroup[]>(() => {
    const labels: Record<SpotlightResultItem["group"], string> = {
      THREADS: isFa ? "مکالمات" : "Threads",
      ACTIONS: isFa ? "اکشن‌ها" : "Actions",
      VIEWS: isFa ? "نماها" : "Views",
    };
    const kinds: Record<SpotlightResultItem["group"], CmdItem["kind"]> = {
      THREADS: "thread",
      ACTIONS: "action",
      VIEWS: "view",
    };

    return (["THREADS", "ACTIONS", "VIEWS"] as const)
      .map((group) => ({
        heading: labels[group],
        items: results
          .filter((item) => item.group === group)
          .map((item) => ({
            id: item.id,
            label: item.title,
            hint: item.subtitle,
            badge: item.badge,
            icon: item.icon,
            kind: kinds[group],
          })),
      }))
      .filter((group) => group.items.length > 0);
  }, [isFa, results]);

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
          className="fixed inset-0 z-50 flex items-start justify-center bg-[var(--az-overlay-bg)] px-4 pt-[10vh] backdrop-blur-sm"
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
            className="flex max-h-[72vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-border-strong bg-popover text-popover-foreground shadow-[var(--az-shadow-dialog)]"
          >
            {/* Search Input Header */}
            <div className="flex items-center gap-3 border-b border-border-subtle px-4 py-3">
              <Search className="h-4 w-4 shrink-0 text-primary" />
              <input
                ref={inputRef}
                type="text"
                role="combobox"
                aria-expanded="true"
                aria-controls={commandListId}
                aria-activedescendant={
                  results.length
                    ? `${commandListId}-option-${Math.min(activeIndex, results.length - 1)}`
                    : undefined
                }
                aria-autocomplete="list"
                dir="auto"
                value={query}
                onChange={(ev) => setQuery(ev.target.value)}
                placeholder={
                  isFa
                    ? "جستجوی فضاهای کاری، مکالمات یا اکشن‌های AZARK..."
                    : "Search workspaces, threads, or run OS actions..."
                }
                className="min-w-0 flex-1 bg-transparent font-sans text-sm text-foreground placeholder:text-muted-foreground focus:outline-none"
              />
              {query && (
                <button
                  type="button"
                  onClick={() => setQuery("")}
                  aria-label={isFa ? "پاک کردن جستجو" : "Clear search"}
                  className="rounded p-1 text-muted-foreground hover:bg-surface-elevated hover:text-foreground cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              )}
              <kbd className="rounded border border-border-subtle bg-surface-elevated px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                ESC
              </kbd>
            </div>

            {/* Workspace and command filters */}
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-surface-elevated px-4 py-2">
              <div className="flex flex-wrap items-center gap-1">
                {scopes.map((s) => (
                  <button
                    key={s.id}
                    type="button"
                    onClick={() => setScope(s.id)}
                    className={cn(
                      "inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1 font-mono text-[10px] transition-colors cursor-pointer tabular-nums focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
                      scope === s.id
                        ? "border border-primary/45 bg-primary/14 text-foreground"
                        : "border border-transparent text-muted-foreground hover:bg-surface hover:text-foreground"
                    )}
                  >
                    <span>{s.label}</span>
                    {s.count !== undefined && (
                      <span className="text-[9px] text-primary">{s.count}</span>
                    )}
                  </button>
                ))}
              </div>
            </div>

            {/* Results List */}
            <div className="flex-1 overflow-y-auto p-2">
              <CommandNav
                groups={commandGroups}
                listId={commandListId}
                activeIndex={activeIndex}
                onActiveIndexChange={setActiveIndex}
                onRun={(item) => results.find((result) => result.id === item.id)?.onSelect()}
                ariaLabel={isFa ? "نتایج جستجو" : "Search results"}
                emptyState={
                  <div className="flex flex-col items-center justify-center gap-2">
                    <Sparkles className="h-5 w-5 text-muted-foreground" />
                    <span>
                      {isFa
                        ? "نتیجه‌ای برای فضاهای کاری، مکالمات یا اکشن‌ها یافت نشد."
                        : "No matching workspaces, threads, or actions."}
                    </span>
                  </div>
                }
              />
            </div>

            {/* Footer Hints */}
            <div
              dir="ltr"
              className="flex items-center justify-between border-t border-border-subtle bg-surface-elevated px-4 py-2 font-mono text-[10px] text-muted-foreground tabular-nums"
            >
              <span>
                {isFa ? "AZARK Spotlight" : "AZARK Spotlight"}
              </span>
              <span className="hidden sm:inline">↑↓ navigate · Enter open · Esc close</span>
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
