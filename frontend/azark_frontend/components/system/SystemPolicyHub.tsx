"use client";

import React, { useState } from "react";
import { Cpu, ShieldCheck } from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { cn } from "@/lib/ui/cn";
import V2DefenseStatusCard from "@/components/system/V2DefenseStatusCard";

export type SystemSubView = "security" | "models";

export interface SystemPolicyHubProps {
  initialView?: SystemSubView;
  pendingApprovalCount?: number;
  securitySlot: React.ReactNode;
  modelsSlot: React.ReactNode;
}

/**
 * Consolidated System & Policy workspace combining PolicyGate governance,
 * Sentinel audit trails, and local model/routing management.
 */
export default function SystemPolicyHub({
  initialView = "security",
  pendingApprovalCount = 0,
  securitySlot,
  modelsSlot,
}: SystemPolicyHubProps) {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";

  const [subView, setSubView] = useState<SystemSubView>(initialView);

  const [prevInitialView, setPrevInitialView] = useState<SystemSubView>(initialView);
  if (initialView !== prevInitialView) {
    setPrevInitialView(initialView);
    setSubView(initialView);
  }

  return (
    <div className="flex h-full min-h-0 w-full flex-col overflow-hidden bg-[#0A0A0C] text-[#EDEDEF]">
      {/* ROW 2: Unified System & Policy Bar */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-white/10 bg-[#121214] px-4 py-2">
        <div
          role="tablist"
          aria-label="System and Policy Views"
          className="flex items-center gap-1 rounded-lg border border-white/10 bg-[#0A0A0C] p-0.5 font-mono text-[11px]"
        >
          <button
            type="button"
            role="tab"
            aria-selected={subView === "security"}
            onClick={() => setSubView("security")}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 transition-colors cursor-pointer",
              subView === "security"
                ? "bg-[#34D399]/15 text-[#34D399]"
                : "text-ink-muted hover:text-[#EDEDEF]"
            )}
          >
            <ShieldCheck className="h-3.5 w-3.5" />
            <span>{isFa ? "امنیت و PolicyGate" : "Security & PolicyGate"}</span>
            {pendingApprovalCount > 0 && (
              <span className="rounded-full bg-[#F59E0B]/20 px-1.5 py-0.2 text-[9px] font-semibold text-[#F59E0B] tabular-nums">
                {pendingApprovalCount}
              </span>
            )}
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={subView === "models"}
            onClick={() => setSubView("models")}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 transition-colors cursor-pointer",
              subView === "models"
                ? "bg-[#34D399]/15 text-[#34D399]"
                : "text-ink-muted hover:text-[#EDEDEF]"
            )}
          >
            <Cpu className="h-3.5 w-3.5" />
            <span>{isFa ? "مدل‌ها و مسیریابی" : "Models & Routing"}</span>
          </button>
        </div>

        <span className="hidden font-mono text-[10px] text-ink-muted sm:inline">
          {subView === "security"
            ? isFa
              ? "حاکمیت fail-closed، ممیزی ابزارها و تأییدیه‌ها"
              : "Fail-closed governance, tool audit ledger & approvals"
            : isFa
              ? "موتورهای استنتاج محلی و مسیرهای RAHC"
              : "Local inference providers & RAHC routing"}
        </span>
      </div>

      {/* Active Sub-View Surface */}
      {subView === "security" && (
        <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
          <div className="shrink-0 p-3 pb-0">
            <V2DefenseStatusCard />
          </div>
          <div className="min-h-0 min-w-0 flex-1 overflow-hidden">{securitySlot}</div>
        </div>
      )}
      {subView === "models" && (
        <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">{modelsSlot}</div>
      )}
    </div>
  );
}
