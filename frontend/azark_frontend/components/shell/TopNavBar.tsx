"use client";

import React, { useEffect, useRef, useState } from "react";
import {
  ChevronDown,
  Languages,
  Moon,
  Network,
  PanelRightClose,
  PanelRightOpen,
  Radio,
  RefreshCw,
  Search,
  ShieldAlert,
  LogOut,
  Sun,
} from "lucide-react";
import type { StreamConnectionStatus } from "@/context/AzarkStreamContext";
import type { PendingApprovalRequest } from "@/types/permissions";
import { SystemPulseTrigger } from "@/components/telemetry/SystemPulseMonitor";
import { useTheme } from "@/components/theme/ThemeProvider";
import { cn } from "@/lib/ui/cn";

export interface TopNavBarProps {
  activeTitle: string;
  locale: string;
  streamStatus: StreamConnectionStatus;
  rttMs: number | null;
  streamError: string | null;
  pendingRequests: PendingApprovalRequest[];
  isDesktopInspectorOpen: boolean;
  busCountDesktop: React.ReactNode;
  busCountMobile: React.ReactNode;
  onOpenQuickSwitcher: () => void;
  onOpenApprovalRequest: (requestId: string) => void;
  onReconnectWs: () => void;
  onToggleDesktopInspector: () => void;
  onOpenMobileInspector: () => void;
  onToggleLocale: () => void;
  onLogout: () => Promise<void>;
}

export default function TopNavBar({
  activeTitle,
  locale,
  streamStatus,
  rttMs,
  streamError,
  pendingRequests,
  isDesktopInspectorOpen,
  busCountDesktop,
  busCountMobile,
  onOpenQuickSwitcher,
  onOpenApprovalRequest,
  onReconnectWs,
  onToggleDesktopInspector,
  onOpenMobileInspector,
  onToggleLocale,
  onLogout,
}: TopNavBarProps) {
  const isFa = locale === "fa";
  const { resolvedTheme, toggleTheme } = useTheme();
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

  const pillBase =
    "inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-border-subtle bg-surface-elevated px-2 font-sans text-[11px] text-foreground transition-colors hover:border-primary/50 hover:bg-surface cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary";

  return (
    <header className="relative z-30 flex h-[56px] w-full shrink-0 items-center justify-between gap-2 border-b border-border-subtle bg-surface px-2.5 text-foreground select-none sm:px-4">
      <div className="flex min-w-0 items-center gap-2">
        <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-primary/40 bg-primary/10 text-primary">
          <Network className="h-3.5 w-3.5" />
        </div>
        <span
          className={cn(
            "hidden shrink-0 text-xs font-semibold text-foreground sm:inline",
            isFa ? "font-sans" : "font-mono tracking-[0.12em]"
          )}
        >
          {isFa ? "سیستم‌عامل آذارک" : "AZARK OS"}
        </span>
        <span aria-hidden="true" className="hidden text-muted-foreground sm:inline">
          /
        </span>
        <span className="truncate font-sans text-[11px] font-semibold text-primary">
          {activeTitle}
        </span>
      </div>

      <div className="flex shrink-0 items-center gap-1 sm:gap-1.5">
        {pendingRequests.length > 0 && (
          <div ref={approvalRef} className="relative">
            <button
              type="button"
              aria-expanded={approvalMenuOpen}
              onClick={() => setApprovalMenuOpen((v) => !v)}
              className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-accent-warning/45 bg-accent-warning/15 px-2 font-sans text-[11px] font-semibold text-accent-warning transition-colors hover:bg-accent-warning/25 cursor-pointer tabular-nums focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent-warning"
            >
              <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
              <span className="hidden md:inline">{isFa ? "تأییدیه" : "Approvals"}</span>
              <span>{pendingRequests.length}</span>
              <ChevronDown className="h-3 w-3" />
            </button>

            {approvalMenuOpen && (
              <div className="absolute end-0 top-full z-50 mt-1.5 w-80 max-w-[92vw] space-y-1.5 rounded-xl border border-border-strong bg-popover p-2 font-sans text-xs text-popover-foreground shadow-[var(--az-shadow-menu)]">
                <div className="border-b border-border-subtle px-2 py-1 text-[10px] font-medium text-muted-foreground">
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
                    className="flex w-full items-center justify-between gap-2 rounded-lg border border-border-subtle bg-canvas p-2 text-start transition-colors hover:border-accent-warning/50 cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent-warning"
                  >
                    <div className="min-w-0">
                      <div dir="ltr" className="truncate font-mono font-semibold text-foreground">
                        {req.tool_name}
                      </div>
                      <div dir="ltr" className="truncate font-mono text-[10px] text-muted-foreground">
                        {req.request_id}
                      </div>
                    </div>
                    <span className="shrink-0 rounded bg-accent-warning/15 px-1.5 py-0.5 text-[10px] font-medium text-accent-warning">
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
          className={pillBase}
        >
          <Search className="h-3.5 w-3.5 shrink-0 text-primary" />
          <span className="hidden text-[10px] text-muted-foreground md:inline">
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
          className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-border-subtle bg-surface-elevated px-2 font-sans text-[11px] text-foreground"
        >
          <span
            className={cn(
              "h-1.5 w-1.5 shrink-0 rounded-full",
              streamStatus === "CONNECTED"
                ? "bg-primary"
                : streamStatus === "CONNECTING" || streamStatus === "RECONNECTING"
                  ? "bg-accent-warning animate-pulse"
                  : "bg-accent-danger"
            )}
          />
          <span className="hidden font-medium text-foreground tabular-nums sm:inline">{wsLabel}</span>
          <button
            type="button"
            onClick={onReconnectWs}
            aria-label={isFa ? "اتصال مجدد جریان زنده" : "Reconnect Shared WebSocket"}
            title={isFa ? "اتصال مجدد جریان زنده" : "Reconnect Shared WebSocket"}
            className="rounded p-0.5 text-muted-foreground transition-colors hover:text-primary cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
          >
            <RefreshCw className="h-3 w-3" />
          </button>
        </div>

        <button
          type="button"
          onClick={onToggleDesktopInspector}
          aria-pressed={isDesktopInspectorOpen}
          aria-label={
            isFa
              ? isDesktopInspectorOpen
                ? "بستن پنل بازرس عملیاتی"
                : "نمایش پنل بازرس عملیاتی"
              : isDesktopInspectorOpen
                ? "Hide Operational Inspector"
                : "Show Operational Inspector"
          }
          title={isFa ? "جریان رویدادهای سیستم / بازرس عملیاتی" : "System Event Stream / Operational Inspector"}
          className={cn(
            "hidden h-8 shrink-0 items-center gap-1.5 rounded-lg border px-2 font-sans text-[11px] font-medium transition-colors xl:inline-flex cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
            isDesktopInspectorOpen
              ? "border-primary/50 bg-primary/12 text-primary"
              : "border-border-subtle bg-surface-elevated text-foreground hover:border-primary/50 hover:bg-surface"
          )}
        >
          {isDesktopInspectorOpen ? (
            <PanelRightClose className="h-3.5 w-3.5" />
          ) : (
            <PanelRightOpen className="h-3.5 w-3.5" />
          )}
          <span className="tabular-nums">{busCountDesktop}</span>
        </button>

        <button
          type="button"
          onClick={onOpenMobileInspector}
          aria-label={isFa ? "باز کردن بازرس عملیاتی" : "Open Operational Inspector drawer"}
          title={isFa ? "جریان رویدادهای سیستم" : "System Event Stream"}
          className={cn(pillBase, "xl:hidden")}
        >
          <Radio className="h-3.5 w-3.5 shrink-0 text-primary" />
          <span className="tabular-nums">{busCountMobile}</span>
        </button>

        <button
          type="button"
          onClick={onToggleLocale}
          aria-label={isFa ? "تغییر زبان به انگلیسی" : "Switch language to Persian"}
          title={isFa ? "تغییر زبان رابط کاربری به انگلیسی" : "Switch dashboard language to Persian"}
          className={pillBase}
        >
          <Languages className="h-3.5 w-3.5 shrink-0 text-primary" />
          <span className="hidden sm:inline">{isFa ? "انگلیسی" : "Persian"}</span>
        </button>

        <button
          type="button"
          onClick={() => toggleTheme()}
          aria-label={
            resolvedTheme === "dark"
              ? isFa
                ? "تغییر تم به روشن"
                : "Switch to light theme"
              : isFa
                ? "تغییر تم به تیره"
                : "Switch to dark theme"
          }
          title={
            resolvedTheme === "dark"
              ? isFa
                ? "تم روشن"
                : "Light theme"
              : isFa
                ? "تم تیره"
                : "Dark theme"
          }
          className={pillBase}
        >
          {resolvedTheme === "dark" ? (
            <Sun className="h-3.5 w-3.5 shrink-0 text-primary" />
          ) : (
            <Moon className="h-3.5 w-3.5 shrink-0 text-primary" />
          )}
          <span className="hidden sm:inline">
            {isFa
              ? resolvedTheme === "dark"
                ? "روشن"
                : "تیره"
              : resolvedTheme === "dark"
                ? "Light"
                : "Dark"}
          </span>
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
          className="inline-flex h-8 shrink-0 items-center gap-1 rounded-lg border border-border-subtle bg-surface-elevated px-2 font-sans text-[11px] font-medium text-foreground transition-colors hover:border-accent-danger/50 hover:bg-accent-danger/10 hover:text-accent-danger cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent-danger"
        >
          <LogOut className="h-3.5 w-3.5 shrink-0" />
          <span className="hidden md:inline">{isFa ? "خروج" : "Logout"}</span>
        </button>
        {logoutFailed && (
          <span role="alert" className="sr-only">
            {isFa ? "خروج انجام نشد." : "Logout failed."}
          </span>
        )}
      </div>
    </header>
  );
}
