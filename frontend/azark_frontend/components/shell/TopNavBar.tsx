"use client";

import React, { useEffect, useRef, useState } from "react";
import { motion } from "framer-motion";
import {
  ChevronDown,
  Languages,
  Network,
  PanelRightClose,
  PanelRightOpen,
  Radio,
  RefreshCw,
  Search,
  ShieldAlert,
  LogOut,
  Terminal,
} from "lucide-react";
import type { PrimarySidebarItem, PrimarySidebarTab } from "@/components/shell/PrimarySidebar";
import type { StreamConnectionStatus } from "@/context/AzarkStreamContext";
import type { PendingApprovalRequest } from "@/types/permissions";
import { SystemPulseTrigger } from "@/components/telemetry/SystemPulseMonitor";
import { cn } from "@/lib/ui/cn";

export interface TopNavBarProps {
  items: PrimarySidebarItem[];
  activeId: PrimarySidebarTab;
  activeTitle: string;
  locale: string;
  streamStatus: StreamConnectionStatus;
  rttMs: number | null;
  streamError: string | null;
  pendingRequests: PendingApprovalRequest[];
  isDesktopInspectorOpen: boolean;
  busCountDesktop: React.ReactNode;
  busCountMobile: React.ReactNode;
  onSelect: (id: PrimarySidebarTab) => void;
  onToggleLocale: () => void;
  onOpenQuickSwitcher: () => void;
  onOpenApprovalRequest: (requestId: string) => void;
  onReconnectWs: () => void;
  onToggleDesktopInspector: () => void;
  onOpenMobileInspector: () => void;
  onLogout: () => Promise<void>;
  /** AZARK Code (PTY terminal drawer) primary-nav toggle. */
  azarkCodeOpen?: boolean;
  onToggleAzarkCode?: () => void;
}

export default function TopNavBar({
  items,
  activeId,
  activeTitle,
  locale,
  streamStatus,
  rttMs,
  streamError,
  pendingRequests,
  isDesktopInspectorOpen,
  busCountDesktop,
  busCountMobile,
  onSelect,
  onToggleLocale,
  onOpenQuickSwitcher,
  onOpenApprovalRequest,
  onReconnectWs,
  onToggleDesktopInspector,
  onOpenMobileInspector,
  onLogout,
  azarkCodeOpen = false,
  onToggleAzarkCode,
}: TopNavBarProps) {
  const isFa = locale === "fa";
  const [approvalMenuOpen, setApprovalMenuOpen] = useState(false);
  const [logoutFailed, setLogoutFailed] = useState(false);
  const approvalRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!approvalMenuOpen) return;
    const onPointerDown = (ev: MouseEvent) => {
      if (approvalRef.current && !approvalRef.current.contains(ev.target as Node)) {
        setApprovalMenuOpen(false);
      }
    };
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setApprovalMenuOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [approvalMenuOpen]);

  const wsLabel =
    streamStatus === "CONNECTED"
      ? rttMs !== null
        ? isFa
          ? rttMs < 1
            ? "زیر ۱ م‌ث"
            : `${rttMs} م‌ث`
          : rttMs < 1
            ? "<1ms"
            : `${rttMs}ms`
        : isFa
          ? "متصل"
          : "WS"
      : streamStatus === "RECONNECTING" || streamStatus === "CONNECTING"
        ? isFa
          ? "تلاش مجدد"
          : "Retry"
        : isFa
          ? "قطع"
          : "Off";

  return (
    <header className="relative z-30 flex w-full shrink-0 flex-col bg-[#0A0A0C] text-[#EDEDEF] select-none">
      {/* Row 1 (38px): Minimalist Brand Breadcrumb & Global Status Strip */}
      <div className="flex h-[38px] w-full items-center justify-between gap-2 border-b border-white/[0.06] px-3 sm:px-4">
        <div className="flex min-w-0 items-center gap-2">
          <div className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md border border-[#34D399]/35 bg-[#121214] text-[#34D399]">
            <Network className="h-3.5 w-3.5" />
          </div>
          <span
            className={cn(
              "hidden text-xs font-semibold text-[#EDEDEF] sm:inline",
              isFa ? "font-sans" : "font-mono tracking-[0.14em]"
            )}
          >
            {isFa ? "سیستم‌عامل آذارک" : "AZARK OS"}
          </span>
          <span className="hidden text-white/20 sm:inline">/</span>
          <span className="truncate font-sans text-[11px] font-medium text-[#34D399]">
            {activeTitle}
          </span>
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          {pendingRequests.length > 0 && (
            <div ref={approvalRef} className="relative">
              <button
                type="button"
                aria-expanded={approvalMenuOpen}
                onClick={() => setApprovalMenuOpen((v) => !v)}
                className="inline-flex h-7 items-center gap-1.5 rounded-lg border border-amber-accent/45 bg-amber-accent/15 px-2 font-sans text-[11px] font-semibold text-amber-accent transition-colors hover:bg-amber-accent/25 cursor-pointer tabular-nums"
              >
                <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
                <span className="hidden md:inline">{isFa ? "تأییدیه" : "Approvals"}</span>
                <span>{pendingRequests.length}</span>
                <ChevronDown className="h-3 w-3" />
              </button>

              {approvalMenuOpen && (
                <div className="absolute end-0 top-full z-50 mt-1.5 w-80 max-w-[92vw] space-y-1.5 rounded-xl border border-white/12 bg-[#121214] p-2 font-sans text-xs shadow-2xl">
                  <div className="border-b border-white/8 px-2 py-1 text-[10px] text-ink-muted">
                    {isFa ? "صف تأیید مالک (گیت سیاست)" : "PolicyGate Approval Queue"}
                  </div>
                  {pendingRequests.map((req) => (
                    <button
                      key={req.request_id}
                      type="button"
                      onClick={() => {
                        setApprovalMenuOpen(false);
                        onOpenApprovalRequest(req.request_id);
                      }}
                      className="flex w-full items-center justify-between gap-2 rounded-lg border border-white/8 bg-[#0A0A0C] p-2 text-start transition-colors hover:border-amber-accent/40 cursor-pointer"
                    >
                      <div className="min-w-0">
                        <div dir="ltr" className="truncate font-mono font-semibold text-[#EDEDEF]">
                          {req.tool_name}
                        </div>
                        <div dir="ltr" className="truncate font-mono text-[10px] text-ink-muted">
                          {req.request_id}
                        </div>
                      </div>
                      <span className="shrink-0 rounded bg-amber-accent/20 px-1.5 py-0.5 text-[10px] text-amber-accent">
                        {isFa ? "بررسی" : "Review"}
                      </span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          <SystemPulseTrigger locale={locale} />

          <button
            type="button"
            onClick={onOpenQuickSwitcher}
            aria-label={isFa ? "باز کردن جستجوی سراسری" : "Open Global Spotlight"}
            title={isFa ? "جستجوی سراسری کدبیس و دستورها" : "Global Spotlight — Codebase & Actions (Ctrl+K)"}
            className="inline-flex h-7 items-center gap-1.5 rounded-lg border border-border-subtle bg-[#121214] px-2 font-sans text-[11px] text-ink-secondary transition-colors hover:border-[#34D399]/40 hover:text-[#EDEDEF] cursor-pointer"
          >
            <Search className="h-3 w-3 text-[#34D399]" />
            <span className="hidden text-[10px] text-ink-muted md:inline">
              {isFa ? "جستجو" : "Ctrl K"}
            </span>
          </button>

          <div
            title={
              streamError
                ? isFa
                  ? `خطای اتصال زنده: ${streamError}`
                  : `WS fault: ${streamError}`
                : rttMs !== null
                  ? isFa
                    ? `اتصال زنده برقرار · تأخیر ${rttMs} میلی‌ثانیه`
                    : `WS Handshake OK · Heartbeat RTT ${rttMs}ms`
                  : isFa
                    ? "کانال رویداد زنده"
                    : "WS Control Plane"
            }
            className="inline-flex h-7 items-center gap-1.5 rounded-lg border border-border-subtle bg-[#121214] px-2 font-sans text-[11px]"
          >
            <span
              className={cn(
                "h-1.5 w-1.5 shrink-0 rounded-full",
                streamStatus === "CONNECTED"
                  ? "bg-[#34D399]"
                  : streamStatus === "CONNECTING" || streamStatus === "RECONNECTING"
                    ? "bg-amber-accent animate-pulse"
                    : "bg-[#F87171]"
              )}
            />
            <span className="hidden text-[#EDEDEF] tabular-nums sm:inline">{wsLabel}</span>
            <button
              type="button"
              onClick={onReconnectWs}
              aria-label={isFa ? "اتصال مجدد جریان زنده" : "Reconnect Shared WebSocket"}
              title={isFa ? "اتصال مجدد جریان زنده" : "Reconnect Shared WebSocket"}
              className="text-ink-muted transition-colors hover:text-[#34D399] cursor-pointer"
            >
              <RefreshCw className="h-3 w-3" />
            </button>
          </div>

          <button
            type="button"
            onClick={onToggleDesktopInspector}
            aria-label={
              isFa
                ? isDesktopInspectorOpen
                  ? "بستن پنل گذرگاه رویداد"
                  : "نمایش پنل گذرگاه رویداد"
                : isDesktopInspectorOpen
                  ? "Hide EventBus inspector"
                  : "Show EventBus inspector"
            }
            className={cn(
              "hidden h-7 items-center gap-1.5 rounded-lg border px-2 font-sans text-[11px] transition-colors xl:inline-flex cursor-pointer",
              isDesktopInspectorOpen
                ? "border-[#34D399]/45 bg-[#34D399]/10 text-[#34D399]"
                : "border-border-subtle bg-[#121214] text-ink-secondary hover:border-[#34D399]/40 hover:text-[#EDEDEF]"
            )}
          >
            {isDesktopInspectorOpen ? (
              <PanelRightClose className="h-3.5 w-3.5" />
            ) : (
              <PanelRightOpen className="h-3.5 w-3.5" />
            )}
            <span>{busCountDesktop}</span>
          </button>

          <button
            type="button"
            onClick={onOpenMobileInspector}
            aria-label={isFa ? "باز کردن گذرگاه رویداد" : "Open EventBus drawer"}
            className="inline-flex h-7 items-center gap-1 rounded-lg border border-border-subtle bg-[#121214] px-2 font-sans text-[11px] text-ink-secondary transition-colors hover:border-[#34D399]/40 hover:text-[#EDEDEF] xl:hidden cursor-pointer"
          >
            <Radio className="h-3 w-3 text-[#34D399]" />
            <span>{busCountMobile}</span>
          </button>

          <button
            type="button"
            onClick={onToggleLocale}
            aria-label={isFa ? "تغییر زبان به انگلیسی" : "Switch language to Persian"}
            title={isFa ? "تغییر زبان رابط کاربری به انگلیسی" : "Switch dashboard language to Persian"}
            className="inline-flex h-7 items-center gap-1 rounded-lg border border-border-subtle bg-[#121214] px-2 font-sans text-[11px] text-ink-secondary transition-colors hover:border-[#34D399]/40 hover:text-[#EDEDEF] cursor-pointer"
          >
            <Languages className="h-3 w-3 text-[#34D399]" />
            <span>{isFa ? "انگلیسی" : "Persian"}</span>
          </button>

          <button
            type="button"
            onClick={async () => {
              try {
                await onLogout();
                setLogoutFailed(false);
              } catch {
                setLogoutFailed(true);
              }
            }}
            aria-label={isFa ? "خروج از حساب مالک" : "Log out"}
            title={
              logoutFailed
                ? isFa
                  ? "خروج ناموفق بود؛ اتصال محلی را بررسی کنید"
                  : "Logout failed; check the local authentication service"
                : isFa
                  ? "خروج امن"
                  : "Log out of the owner session"
            }
            className="inline-flex h-7 items-center gap-1 rounded-lg border border-border-subtle bg-[#121214] px-2 font-sans text-[11px] text-ink-secondary transition-colors hover:border-rose-400/40 hover:text-rose-300 cursor-pointer"
          >
            <LogOut className="h-3 w-3" />
            <span>{isFa ? "خروج" : "Logout"}</span>
          </button>
          {logoutFailed && (
            <span role="alert" className="sr-only">
              {isFa ? "خروج انجام نشد." : "Logout failed."}
            </span>
          )}
        </div>
      </div>

      {/* Row 2 (42px): Centered Gliding Horizontal Navigation Dock */}
      <nav
        aria-label={isFa ? "بخش‌های فضای کاری" : "Workspace applications"}
        className="azark-no-scrollbar flex h-[42px] w-full items-center justify-start overflow-x-auto border-b border-white/[0.08] bg-[#0E0E11] px-3 sm:px-4 lg:justify-center"
      >
        <div className="inline-flex items-center gap-0.5 rounded-xl border border-white/[0.07] bg-[#121214]/90 p-1">
          {items.map((item, idx) => {
            const isActive = item.id === activeId;
            const prevSection = idx > 0 ? items[idx - 1]?.section : item.section;
            const showDivider = idx > 0 && prevSection !== item.section;
            const isSecurityAlert = item.id === "SECURITY" && pendingRequests.length > 0;

            return (
              <React.Fragment key={item.id}>
                {showDivider && (
                  <span aria-hidden="true" className="mx-1 h-4 w-px shrink-0 bg-white/10" />
                )}
                <button
                  type="button"
                  aria-current={isActive ? "page" : undefined}
                  onClick={() => onSelect(item.id)}
                  title={item.label}
                  className={cn(
                    "relative inline-flex h-7 shrink-0 items-center gap-1.5 rounded-lg px-2.5 font-sans text-xs font-medium transition-colors cursor-pointer",
                    isActive ? "text-[#EDEDEF]" : "text-ink-secondary hover:text-[#EDEDEF]"
                  )}
                >
                  {isActive && (
                    <motion.span
                      layoutId="azark-active-nav-pill"
                      transition={{ type: "spring", stiffness: 460, damping: 34, mass: 0.8 }}
                      className="absolute inset-0 rounded-lg border border-[#34D399]/40 bg-[#34D399]/14 shadow-[0_0_12px_rgba(52,211,153,0.12)]"
                    />
                  )}
                  <span
                    className={cn(
                      "relative z-10 flex items-center [&>svg]:h-3.5 [&>svg]:w-3.5 transition-colors",
                      isActive ? "text-[#34D399]" : "text-ink-muted"
                    )}
                  >
                    {item.icon}
                  </span>
                  <span className="relative z-10 whitespace-nowrap">{item.shortLabel}</span>
                  {isSecurityAlert && (
                    <span className="relative z-10 ms-0.5 inline-flex h-4 min-w-4 items-center justify-center rounded-full bg-amber-accent/25 px-1 font-mono text-[9px] font-bold text-amber-accent tabular-nums">
                      {pendingRequests.length}
                    </span>
                  )}
                </button>
              </React.Fragment>
            );
          })}
          {onToggleAzarkCode && (
            <>
              <span aria-hidden="true" className="mx-1 h-4 w-px shrink-0 bg-white/10" />
              <button
                type="button"
                aria-pressed={azarkCodeOpen}
                aria-label={isFa ? "AZARK Code (Ctrl+`)" : "AZARK Code (Ctrl+`)"}
                onClick={onToggleAzarkCode}
                title={
                  isFa
                    ? "AZARK Code — باز و بسته کردن ترمینال (Ctrl+`)"
                    : "AZARK Code — Toggle terminal (Ctrl+`)"
                }
                className={cn(
                  "relative inline-flex h-7 shrink-0 items-center gap-1.5 rounded-lg border px-2.5 font-sans text-xs font-semibold transition-colors cursor-pointer",
                  azarkCodeOpen
                    ? "border-[#34D399]/55 bg-[#34D399]/16 text-[#34D399] shadow-[0_0_12px_rgba(52,211,153,0.16)]"
                    : "border-[#34D399]/35 bg-[#34D399]/8 text-[#EDEDEF] hover:border-[#34D399]/55 hover:text-[#34D399]"
                )}
              >
                <Terminal className="relative z-10 h-3.5 w-3.5 shrink-0 text-[#34D399]" />
                <span className="relative z-10 whitespace-nowrap">AZARK Code</span>
                <kbd className="relative z-10 hidden shrink-0 rounded border border-white/15 bg-[#0A0A0C] px-1 py-0.5 font-mono text-[9px] text-ink-muted md:inline">
                  Ctrl+`
                </kbd>
              </button>
            </>
          )}
        </div>
      </nav>
    </header>
  );
}
