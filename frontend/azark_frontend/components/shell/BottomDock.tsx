"use client";

import React from "react";
import {
  Activity,
  GitBranch,
  HardDrive,
  MessageSquare,
  Network,
  ShieldCheck,
  Terminal,
} from "lucide-react";
import type { PrimarySidebarTab } from "@/components/shell/PrimarySidebar";
import { cn } from "@/lib/ui/cn";

export interface BottomDockProps {
  activeTab: PrimarySidebarTab;
  isShellDrawerOpen: boolean;
  onSelectTab: (tab: PrimarySidebarTab) => void;
  onToggleAzarkCode: () => void;
  locale: string;
  pendingApprovalCount?: number;
}

interface DockDestination {
  id: PrimarySidebarTab | "TERMINAL";
  label: { en: string; fa: string };
  shortcut?: string;
  icon: React.ReactNode;
}

const DOCK_DESTINATIONS: DockDestination[] = [
  {
    id: "CHAT",
    label: { en: "Chat", fa: "چت" },
    icon: <MessageSquare className="h-4 w-4 shrink-0" />,
  },
  {
    id: "OVERVIEW",
    label: { en: "Overview", fa: "نمای کلی" },
    icon: <Activity className="h-4 w-4 shrink-0" />,
  },
  {
    id: "GRAPH",
    label: { en: "Explorer", fa: "کاوشگر" },
    icon: <Network className="h-4 w-4 shrink-0" />,
  },
  {
    id: "MEMORY",
    label: { en: "Memory", fa: "حافظه" },
    icon: <HardDrive className="h-4 w-4 shrink-0" />,
  },
  {
    id: "DAG",
    label: { en: "Topology", fa: "توپولوژی" },
    icon: <GitBranch className="h-4 w-4 shrink-0" />,
  },
  {
    id: "TERMINAL",
    label: { en: "AZARK Code", fa: "AZARK Code" },
    shortcut: "Ctrl+`",
    icon: <Terminal className="h-4 w-4 shrink-0" />,
  },
  {
    id: "SECURITY",
    label: { en: "System & Policy", fa: "سیستم و حاکمیت" },
    icon: <ShieldCheck className="h-4 w-4 shrink-0" />,
  },
];

function isDestinationActive({
  id,
  activeTab,
  isShellDrawerOpen,
}: {
  id: PrimarySidebarTab | "TERMINAL";
  activeTab: PrimarySidebarTab;
  isShellDrawerOpen: boolean;
}): boolean {
  if (id === "TERMINAL") return isShellDrawerOpen;
  switch (id) {
    case "CHAT":
      return activeTab === "CHAT";
    case "OVERVIEW":
      return activeTab === "OVERVIEW";
    case "GRAPH":
      return activeTab === "GRAPH" || activeTab === "ATLAS";
    case "MEMORY":
      return activeTab === "MEMORY";
    case "DAG":
      return activeTab === "DAG";
    case "SECURITY":
      return activeTab === "SECURITY" || activeTab === "MODELS";
    default:
      return false;
  }
}

export default function BottomDock({
  activeTab,
  isShellDrawerOpen,
  onSelectTab,
  onToggleAzarkCode,
  locale,
  pendingApprovalCount = 0,
}: BottomDockProps) {
  const isFa = locale === "fa";

  return (
    <nav
      aria-label={isFa ? "مقاصد سریع" : "Quick destinations"}
      data-slot="bottom-dock"
      className={cn(
        "relative z-20 w-full shrink-0 border-t border-border-subtle bg-canvas/95 backdrop-blur-md",
        "px-1 pt-1 pb-[calc(0.25rem+env(safe-area-inset-bottom))]",
        "sm:flex sm:items-center sm:justify-center sm:border-t-0 sm:bg-transparent sm:px-4 sm:py-2.5 sm:backdrop-blur-none"
      )}
    >
      <div
        className={cn(
          "flex w-full items-center justify-between gap-0.5",
          "sm:w-auto sm:justify-center sm:gap-1 sm:rounded-2xl sm:border sm:border-border-strong sm:bg-surface/95 sm:px-2 sm:py-1.5 sm:backdrop-blur-md",
          "sm:shadow-[var(--az-shadow-menu)]"
        )}
      >
        {DOCK_DESTINATIONS.map((dest) => {
          const isActive = isDestinationActive({
            id: dest.id,
            activeTab,
            isShellDrawerOpen,
          });
          const isTerminal = dest.id === "TERMINAL";
          const label = dest.label[isFa ? "fa" : "en"];
          const title = dest.shortcut ? `${label} (${dest.shortcut})` : label;
          const onClick = isTerminal
            ? onToggleAzarkCode
            : () => onSelectTab(dest.id as PrimarySidebarTab);
          const badge =
            dest.id === "SECURITY" && pendingApprovalCount > 0 ? pendingApprovalCount : null;

          return (
            <button
              key={dest.id}
              type="button"
              aria-pressed={isActive}
              aria-label={title}
              title={title}
              onClick={onClick}
              className={cn(
                "group relative flex min-h-[44px] min-w-0 flex-1 flex-col items-center justify-center rounded-xl border px-1 font-sans text-xs font-medium transition-colors cursor-pointer tabular-nums",
                "sm:h-10 sm:min-h-[40px] sm:min-w-[44px] sm:flex-none sm:flex-row sm:gap-1.5 sm:px-3",
                "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
                isActive
                  ? "border-primary/50 bg-primary/12 text-foreground"
                  : "border-transparent text-muted-foreground hover:border-border-subtle hover:bg-surface-elevated hover:text-foreground"
              )}
            >
              <span
                className={cn(
                  "flex items-center justify-center transition-colors",
                  isActive ? "text-primary" : "text-muted-foreground group-hover:text-foreground"
                )}
              >
                {dest.icon}
              </span>

              {isTerminal && dest.shortcut && (
                <kbd className="hidden rounded border border-border-subtle bg-surface-elevated px-1 py-0.5 font-mono text-[9px] leading-none text-muted-foreground md:inline-block">
                  {dest.shortcut}
                </kbd>
              )}

              {isActive && (
                <span
                  aria-hidden="true"
                  className="mt-0.5 h-1 w-1 rounded-full bg-primary sm:absolute sm:bottom-1 sm:left-1/2 sm:mt-0 sm:-translate-x-1/2"
                />
              )}

              {badge !== null && (
                <span className="absolute end-1 top-1 inline-flex h-4 min-w-4 items-center justify-center rounded-full border border-accent-warning/40 bg-accent-warning/15 px-1 font-mono text-[9px] font-bold text-accent-warning tabular-nums sm:-end-1 sm:-top-1">
                  {badge}
                </span>
              )}

              {/* Theme-aware desktop hover/focus tooltip */}
              <span
                aria-hidden="true"
                className={cn(
                  "pointer-events-none absolute -top-9 left-1/2 z-30 hidden -translate-x-1/2 whitespace-nowrap rounded-md border border-border-strong bg-popover px-2 py-1 font-sans text-[11px] font-medium text-popover-foreground opacity-0 shadow-md transition-opacity",
                  "sm:block group-hover:opacity-100 group-focus-visible:opacity-100"
                )}
              >
                {title}
              </span>
            </button>
          );
        })}
      </div>
    </nav>
  );
}
