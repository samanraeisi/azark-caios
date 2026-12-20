"use client";

import React, { useId, useState } from "react";
import { Cpu, ShieldCheck } from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { SegmentedControl } from "@/components/segmented-control";
import V2DefenseStatusCard from "@/components/system/V2DefenseStatusCard";
import AcieGovernanceCard from "@/components/system/AcieGovernanceCard";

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
  const controlId = useId();
  const securityTabId = `${controlId}-security-tab`;
  const modelsTabId = `${controlId}-models-tab`;
  const securityPanelId = `${controlId}-security-panel`;
  const modelsPanelId = `${controlId}-models-panel`;

  const [subView, setSubView] = useState<SystemSubView>(initialView);

  const [prevInitialView, setPrevInitialView] = useState<SystemSubView>(initialView);
  if (initialView !== prevInitialView) {
    setPrevInitialView(initialView);
    setSubView(initialView);
  }

  return (
    <div className="flex h-full min-h-0 w-full flex-col overflow-hidden bg-canvas text-foreground">
      {/* ROW 2: Unified System & Policy Bar */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-surface px-4 py-2">
        <SegmentedControl
          value={subView}
          onChange={(value) => {
            if (value === "security" || value === "models") setSubView(value);
          }}
          selectionRole="tab"
          aria-label={isFa ? "نماهای سیستم و سیاست" : "System and Policy Views"}
          options={[
            {
              value: "security",
              id: securityTabId,
              controls: securityPanelId,
              icon: <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />,
              label: (
                <>
                  <span>{isFa ? "امنیت و PolicyGate" : "Security & PolicyGate"}</span>
                  {pendingApprovalCount > 0 && (
                    <span className="rounded-full bg-accent-warning/15 px-1.5 py-0.5 text-[9px] font-semibold text-accent-warning tabular-nums">
                      {pendingApprovalCount}
                    </span>
                  )}
                </>
              ),
            },
            {
              value: "models",
              id: modelsTabId,
              controls: modelsPanelId,
              icon: <Cpu className="h-3.5 w-3.5" aria-hidden="true" />,
              label: isFa ? "مدل‌ها و مسیریابی" : "Models & Routing",
            },
          ]}
        />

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
        <div
          id={securityPanelId}
          role="tabpanel"
          aria-labelledby={securityTabId}
          tabIndex={0}
          className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-primary"
        >
          <div className="shrink-0 p-3 pb-0">
            <V2DefenseStatusCard />
          </div>
          <div className="shrink-0 p-3 pb-0">
            <AcieGovernanceCard />
          </div>
          <div className="min-h-0 min-w-0 flex-1 overflow-hidden">{securitySlot}</div>
        </div>
      )}
      {subView === "models" && (
        <div
          id={modelsPanelId}
          role="tabpanel"
          aria-labelledby={modelsTabId}
          tabIndex={0}
          className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-primary"
        >
          {modelsSlot}
        </div>
      )}
    </div>
  );
}
