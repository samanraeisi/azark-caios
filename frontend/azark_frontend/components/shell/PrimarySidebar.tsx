"use client";

import React from "react";
import { HardDrive, Network, X } from "lucide-react";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarRail,
  SidebarSeparator,
  SidebarTrigger,
  useSidebar,
} from "@/components/ui/sidebar";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";

export type PrimarySidebarTab =
  | "OVERVIEW"
  | "CHAT"
  | "SHELL"
  | "DAG"
  | "GRAPH"
  | "MODELS"
  | "ATLAS"
  | "MEMORY"
  | "SECURITY"
  | "CODE_SYNAPSE"
  | "COGNITIVE_ENGINE"
  | "VAULT"
  | "OFFLINE_SOURCES";

export interface PrimarySidebarItem {
  id: PrimarySidebarTab;
  section: "OPERATIONS" | "INTELLIGENCE" | "GOVERNANCE";
  label: string;
  shortLabel: string;
  icon: React.ReactNode;
  badge: React.ReactNode;
}

interface PrimarySidebarProps {
  items: PrimarySidebarItem[];
  activeId: PrimarySidebarTab;
  ramUsedGb: string | null;
  ramTotalGb: string | null;
  ramPercent: number | null;
  telemetryUnavailable: boolean;
  gpuLeaseLocked: boolean;
  airllmShard: number;
  onSelect: (id: PrimarySidebarTab) => void;
}

const NAV_SECTIONS = ["OPERATIONS", "INTELLIGENCE", "GOVERNANCE"] as const;

const SECTION_LABELS_FA: Record<(typeof NAV_SECTIONS)[number], string> = {
  OPERATIONS: "عملیات و اجرا",
  INTELLIGENCE: "هوش و حافظه",
  GOVERNANCE: "حاکمیت و امنیت",
};

export default function PrimarySidebar({
  items,
  activeId,
  ramUsedGb,
  ramTotalGb,
  ramPercent,
  telemetryUnavailable,
  gpuLeaseLocked,
  airllmShard,
  onSelect,
}: PrimarySidebarProps) {
  const { state, isMobile, setOpenMobile } = useSidebar();
  const { locale, isRtl } = useAzarkLocale();
  const collapsed = state === "collapsed" && !isMobile;

  const hostMemory =
    ramUsedGb && ramTotalGb
      ? `${ramUsedGb} / ${ramTotalGb} GB`
      : telemetryUnavailable
      ? locale === "fa"
        ? "نامشخص"
        : "Unavailable"
      : "--";

  return (
    <Sidebar side={isRtl ? "right" : "left"} collapsible="icon" variant="sidebar" className="azark-sidebar">
      <SidebarHeader className="azark-sidebar-header px-3 py-4">
        <div className="azark-sidebar-brand-row flex min-w-0 items-center justify-between gap-2 group-data-[collapsible=icon]:justify-center group-data-[collapsible=icon]:gap-0">
          <div className="flex min-w-0 items-center gap-2.5">
            <div className="azark-sidebar-mark relative flex h-10 w-10 shrink-0 items-center justify-center border group-data-[collapsible=icon]:hidden">
              <Network className="h-[18px] w-[18px]" />
              <span className="azark-sidebar-mark-led absolute -right-1 -top-1 h-2 w-2" />
            </div>
            <div className="min-w-0 group-data-[collapsible=icon]:hidden">
              <div className="flex items-center gap-1.5">
                <h1 className="truncate text-[15px] font-semibold tracking-[0.03em]">AZARK OS</h1>
                <span className="azark-sidebar-index border px-1.5 py-0.5 font-mono text-[8px]">01</span>
              </div>
              <p className="azark-sidebar-protocol mt-1 truncate font-mono text-[9px] uppercase">
                {locale === "fa" ? "استودیو خودگردان" : "Autonomous Studio"}
              </p>
            </div>
          </div>
          <SidebarTrigger
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            className="azark-sidebar-control size-8 shrink-0 hidden md:inline-flex"
          />
          {isMobile && (
            <button
              type="button"
              onClick={() => setOpenMobile(false)}
              aria-label={locale === "fa" ? "بستن منوی ناوبری" : "Close navigation drawer"}
              className="azark-sidebar-control inline-flex size-9 shrink-0 items-center justify-center rounded-md border border-border-subtle cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
            >
              <X className="h-4 w-4" />
            </button>
          )}
        </div>
      </SidebarHeader>

      <SidebarSeparator className="azark-sidebar-separator mx-3 w-auto" />

      <SidebarContent className="azark-sidebar-content py-2">
        <div className="azark-sidebar-nav-caption flex items-center justify-between px-4 py-2 font-mono text-[9px]">
          <span>{locale === "fa" ? "فضای کاری روزانه" : "DAILY STUDIO"}</span>
          <span>
            {String(items.length).padStart(2, "0")} {locale === "fa" ? "بخش" : "VIEWS"}
          </span>
        </div>
        <nav aria-label="Workspace modules">
          {NAV_SECTIONS.map((section) => {
            const sectionItems = items.filter((item) => item.section === section);

            return (
              <SidebarGroup key={locale === "fa" ? ({ OPERATIONS: "عملیات", INTELLIGENCE: "هوشمندی", GOVERNANCE: "حکمرانی" }[section] ?? section) : section} className="azark-sidebar-group px-2 py-1.5">
                <SidebarGroupLabel className="azark-sidebar-section flex items-center justify-between px-2 font-mono text-[10px]">
                  <span>{locale === "fa" ? SECTION_LABELS_FA[section] : section}</span>
                  <span className="azark-sidebar-section-count">{String(sectionItems.length).padStart(2, "0")}</span>
                </SidebarGroupLabel>
                <SidebarGroupContent>
                  <SidebarMenu className="gap-1">
                    {sectionItems.map((item) => {
                      const isActive = activeId === item.id;

                      return (
                        <SidebarMenuItem key={item.id}>
                          <SidebarMenuButton
                            type="button"
                            isActive={isActive}
                            aria-current={isActive ? "page" : undefined}
                            tooltip={item.label}
                            onClick={() => onSelect(item.id)}
                            className="azark-sidebar-nav-button flex w-full items-center gap-2 group-data-[collapsible=icon]:p-0!"
                          >
                            <span className="azark-sidebar-icon">{item.icon}</span>
                            <span className="azark-sidebar-nav-label min-w-0 flex-1 truncate text-start">{item.label}</span>
                            {item.badge && (
                              <span className="ms-auto shrink-0 group-data-[collapsible=icon]:hidden">
                                {item.badge}
                              </span>
                            )}
                          </SidebarMenuButton>
                        </SidebarMenuItem>
                      );
                    })}
                  </SidebarMenu>
                </SidebarGroupContent>
              </SidebarGroup>
            );
          })}
        </nav>
      </SidebarContent>

      <SidebarFooter className="azark-sidebar-footer p-3">
        {collapsed ? (
          <div
            title={hostMemory !== "--" ? `Host RAM: ${hostMemory}` : "Host telemetry"}
            className="azark-sidebar-telemetry flex flex-col items-center gap-1.5 border p-2 font-mono text-[10px] tabular-nums"
          >
            <HardDrive className="h-3.5 w-3.5" />
            <span>{ramPercent === null ? "--" : `${Math.round(ramPercent)}%`}</span>
          </div>
        ) : (
          <section className="azark-sidebar-telemetry space-y-3 border p-3 font-mono text-xs tabular-nums" aria-label="Host telemetry">
            <div className="azark-sidebar-telemetry-header flex items-center justify-between text-[9px]">
              <span>{locale === "fa" ? "تله‌متری میزبان" : "HOST TELEMETRY"}</span>
              <span className={telemetryUnavailable ? "azark-sidebar-telemetry-status is-unavailable" : "azark-sidebar-telemetry-status"}>
                {telemetryUnavailable
                  ? locale === "fa"
                    ? "قطع"
                    : "NO DATA"
                  : locale === "fa"
                  ? "متصل"
                  : "CONNECTED"}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-2 text-[11px]">
                <HardDrive className="h-3.5 w-3.5" /> RAM
              </span>
              <span dir="ltr" className="azark-sidebar-strong text-[11px] font-semibold">
                {hostMemory}
              </span>
            </div>
            <div
              className="azark-sidebar-meter h-1.5 w-full overflow-hidden"
              role="meter"
              aria-label="Host RAM usage"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={ramPercent ?? undefined}
            >
              {ramPercent !== null && (
                <div className="azark-sidebar-meter-value h-full" style={{ width: `${Math.min(ramPercent, 100)}%` }} />
              )}
            </div>
            <div className="azark-sidebar-telemetry-details grid grid-cols-2 gap-x-3 gap-y-2 border-t pt-2 text-[9px]">
              <div className="min-w-0">
                <span className="azark-sidebar-muted block">{locale === "fa" ? "پردازش" : "COMPUTE"}</span>
                <span className="azark-sidebar-strong block truncate">
                  {locale === "fa" ? "میزبان CPU" : "HOST CPU"}
                </span>
              </div>
              <div className="min-w-0">
                <span className="azark-sidebar-muted block">{locale === "fa" ? "وضعیت GPU" : "GPU LEASE"}</span>
                <span className={gpuLeaseLocked ? "azark-sidebar-alert block truncate font-semibold" : "azark-sidebar-strong block truncate"}>
                  {gpuLeaseLocked
                    ? locale === "fa"
                      ? "درگیر / D3"
                      : "LOCKED / D3"
                    : locale === "fa"
                    ? "آزاد"
                    : "FREE"}
                </span>
              </div>
              <div className="col-span-2 flex min-w-0 items-center justify-between gap-2">
                <span className="azark-sidebar-muted truncate">AIRLLM / 68L</span>
                <span className="azark-sidebar-strong shrink-0">
                  {airllmShard > 0
                    ? `SHARD ${airllmShard}/68`
                    : locale === "fa"
                    ? "آماده‌باش"
                    : "STANDBY"}
                </span>
              </div>
            </div>
          </section>
        )}
      </SidebarFooter>

      <SidebarRail className="azark-sidebar-rail" />
    </Sidebar>
  );
}
