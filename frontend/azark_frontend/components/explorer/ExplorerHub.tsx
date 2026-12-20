"use client";

import React, { useState } from "react";
import dynamic from "next/dynamic";
import { BookOpen, Brain, Network, Table2 } from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { cn } from "@/lib/ui/cn";

const VaultConsole = dynamic(() => import("@/components/vault/VaultConsole"), {
  ssr: false,
  loading: () => (
    <div className="flex h-full items-center justify-center font-mono text-xs text-ink-muted">
      Loading Obsidian Vault...
    </div>
  ),
});

export type ExplorerSubView = "graph" | "vault" | "memory" | "atlas";

export interface ExplorerHubProps {
  initialView?: ExplorerSubView;
  graphSlot: React.ReactNode;
  vaultSlot?: React.ReactNode;
  memorySlot: React.ReactNode;
  atlasSlot: React.ReactNode;
}

/**
 * Consolidated Explorer workspace adhering to the 2-row global chrome budget.
 * Unmounts the Graph slot when switching to Vault, Memory, or ATLAS so WebGL VRAM drops to 0.
 */
export default function ExplorerHub({
  initialView = "graph",
  graphSlot,
  vaultSlot,
  memorySlot,
  atlasSlot,
}: ExplorerHubProps) {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";

  const [subView, setSubView] = useState<ExplorerSubView>(initialView);
  const [prevInitialView, setPrevInitialView] = useState<ExplorerSubView>(initialView);
  if (initialView !== prevInitialView) {
    setPrevInitialView(initialView);
    setSubView(initialView);
  }

  return (
    <div className="flex h-full min-h-0 w-full flex-col overflow-hidden bg-canvas text-foreground">
      {/* ROW 2: Unified Explorer Workspace Bar */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-surface px-4 py-2">
        <div
          role="tablist"
          aria-label="Explorer Views"
          className="flex flex-wrap items-center gap-1 rounded-lg border border-border-subtle bg-surface-elevated p-0.5 font-mono text-[11px]"
        >
          <button
            type="button"
            role="tab"
            aria-selected={subView === "graph"}
            onClick={() => setSubView("graph")}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 transition-colors cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
              subView === "graph"
                ? "bg-primary/15 text-primary"
                : "text-muted-foreground hover:text-foreground"
            )}
          >
            <Network className="h-3.5 w-3.5"/>
            <span>{isFa ? "گراف کدبیس" : "Codebase Graph"}</span>
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={subView === "vault"}
            onClick={() => setSubView("vault")}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 transition-colors cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
              subView === "vault"
                ? "bg-primary/15 text-primary"
                : "text-muted-foreground hover:text-foreground"
            )}
          >
            <BookOpen className="h-3.5 w-3.5"/>
            <span>{isFa ? "خزانه یادداشت" : "Vault"}</span>
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={subView === "memory"}
            onClick={() => setSubView("memory")}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 transition-colors cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
              subView === "memory"
                ? "bg-primary/15 text-primary"
                : "text-muted-foreground hover:text-foreground"
            )}
          >
            <Brain className="h-3.5 w-3.5"/>
            <span>{isFa ? "حافظه و RAG" : "Memory & RAG"}</span>
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={subView === "atlas"}
            onClick={() => setSubView("atlas")}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 transition-colors cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
              subView === "atlas"
                ? "bg-primary/15 text-primary"
                : "text-muted-foreground hover:text-foreground"
            )}
          >
            <Table2 className="h-3.5 w-3.5"/>
            <span>{isFa ? "اطلس (جدولی)" : "ATLAS Tabular ML"}</span>
          </button>
        </div>

        <span className="hidden font-mono text-[10px] text-ink-muted sm:inline">
          {subView === "graph"
            ? isFa
              ? "نمای ساختار کدبیس و ردیابی زنده"
              : "Architecture & live execution graph"
            : subView === "vault"
              ? isFa
                ? "خزانه یادداشت Markdown سازگار با Obsidian"
                : "Disk-backed Obsidian Markdown Vault & Wikilinks"
              : subView === "memory"
                ? isFa
                  ? "کاوشگر حافظه محلی و بازیابی دانش"
                  : "Local vector & knowledge graph retrieval"
                : isFa
                  ? "مدل‌سازی جدولی آفلاین ATLAS"
                  : "Offline AutoML & tabular telemetry"}
        </span>
      </div>

      {/* Active Sub-View Surface */}
      {subView === "graph" && (
        <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">{graphSlot}</div>
      )}
      {subView === "vault" && (
        <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
          {vaultSlot ?? <VaultConsole/>}
        </div>
      )}
      {subView === "memory" && (
        <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">{memorySlot}</div>
      )}
      {subView === "atlas" && (
        <div className="min-h-0 min-w-0 flex-1 overflow-y-auto">{atlasSlot}</div>
      )}
    </div>
  );
}
