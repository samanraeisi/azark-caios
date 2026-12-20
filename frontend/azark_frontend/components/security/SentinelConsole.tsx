"use client";

import { toast } from "sonner";
import React, { useState, useEffect, useCallback } from "react";
import { useAzarkStreamControl } from "@/context/AzarkStreamContext";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import {
  ShieldCheck,
  Shield,
  Globe,
  Lock,
  RefreshCw,
  CheckCircle2,
  AlertTriangle,
  Terminal,
  Activity,
  X,
} from "lucide-react";
import { fetchNetworkStatus, updateNetworkOverride } from "@/services/securityApi";
import { fetchPendingApprovals, submitApprovalDecision } from "@/services/permissionsApi";
import type { PendingApprovalRequest } from "@/types/permissions";
import { NetworkStatusResponse, NetworkAuditEvent, NetworkProfileType } from "@/types/security";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { InlineAlert, StatusBadge } from "@/components/ui/primitives";
import { ExpandableTable } from "@/components/expandable-table";
import { HoldToConfirm } from "@/components/hold-to-confirm";
import { translateGatewayError, translateUiMessage } from "@/lib/ui/localeDictionary";
import DesktopPerceptionCard from "@/components/security/DesktopPerceptionCard";

function localizeProfile(profile: string | null | undefined, isFa: boolean): string {
  const key = (profile || "").trim().toLowerCase();
  const label = key ? key.replace(/_/g, " ").toUpperCase() : "UNAVAILABLE";
  return translateUiMessage(label, isFa ? "fa" : "en");
}

function localizeRiskLevel(risk: string, isFa: boolean): string {
  if (!isFa) return risk;
  const key = risk.toUpperCase();
  if (key === "CRITICAL") return "بحرانی";
  if (key === "HIGH") return "ریسک بالا";
  if (key === "MEDIUM") return "ریسک متوسط";
  if (key === "LOW") return "ریسک پایین";
  return risk;
}

function localizeDecisionSource(source: string, isFa: boolean): string {
  if (!isFa) return source;
  const key = source.trim().toLowerCase();
  if (key === "owner_override") return "سیاست دستی مالک";
  if (key === "system_default") return "پیش‌فرض سیستم";
  if (key === "policy_gate") return "گیت سیاست";
  if (key === "task_request") return "درخواست مأموریت";
  return source;
}

function localizeNetworkMode(mode: string, isFa: boolean): string {
  if (!isFa) return mode;
  const key = mode.trim().toLowerCase();
  if (key === "none" || key === "isolated") return "قطع کامل شبکه";
  if (key === "bridge" || key === "open_bridge") return "پل مستقیم";
  if (key.includes("proxy") || key.includes("sentinel")) return "تونل پروکسی";
  return mode;
}

export default function SentinelConsole() {
  const [pendingApprovals, setPendingApprovals] = useState<PendingApprovalRequest[]>([]);
  const [busyApprovalId, setBusyApprovalId] = useState<string | null>(null);
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";
  const [data, setData] = useState<NetworkStatusResponse | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const { status: streamStatus, subscribe } = useAzarkStreamControl();
  const isLiveStream = streamStatus === "CONNECTED";
  const [isMutating, setIsMutating] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  const [pendingProfile, setPendingProfile] = useState<NetworkProfileType | null>(null);
  const [isConfirmingClear, setIsConfirmingClear] = useState<boolean>(false);

  const [profileFilter, setProfileFilter] = useState<string>("");
  const [taskIdFilter, setTaskIdFilter] = useState<string>("");
  const [debouncedTaskIdFilter, setDebouncedTaskIdFilter] = useState<string>("");

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedTaskIdFilter(taskIdFilter.trim());
    }, 300);
    return () => clearTimeout(timer);
  }, [taskIdFilter]);

  const fetchStatus = useCallback(
    async (silent: boolean) => {
      if (!silent) setIsLoading(true);
      setError(null);
      try {
        const res = await fetchNetworkStatus({
          profile: profileFilter || undefined,
          task_id: debouncedTaskIdFilter || undefined,
          limit: 30,
        });
        setData(res);
      } catch (err: unknown) {
        const msg =
          err instanceof Error
            ? err.message
            : isFa
              ? "بارگذاری وضعیت امنیت شبکه ناموفق بود."
              : "Failed to load network security state";
        setError(translateGatewayError(msg, isFa ? "fa" : "en"));
      } finally {
        if (!silent) setIsLoading(false);
      }
    },
    [profileFilter, debouncedTaskIdFilter, isFa]
  );

  const loadStatus = useCallback(() => fetchStatus(false), [fetchStatus]);

  useEffect(() => {
    return subscribe("*", (evt) => {
      if (evt.eventType === "security.sentinel.audit_event" && evt.payload) {
        const newAuditEvent = evt.payload as unknown as NetworkAuditEvent;
        if (!newAuditEvent.event_id) return;
        setData((prev) => {
          if (!prev) return prev;
          const existing = Array.isArray(prev.recent_audit_events) ? prev.recent_audit_events : [];
          if (existing.some((e) => e.event_id === newAuditEvent.event_id)) return prev;
          if (profileFilter && newAuditEvent.authorized_profile !== profileFilter) return prev;
          if (taskIdFilter && !newAuditEvent.task_id.toLowerCase().includes(taskIdFilter.toLowerCase())) {
            return prev;
          }
          return {
            ...prev,
            recent_audit_events: [newAuditEvent, ...existing].slice(0, 50),
          };
        });
      } else if (evt.eventType === "security.sentinel.override_updated" && evt.payload) {
        setData((prev) => {
          if (!prev) return prev;
          return {
            ...prev,
            current_default_profile:
              typeof evt.payload.current_default_profile === "string"
                ? (evt.payload.current_default_profile as NetworkProfileType)
                : prev.current_default_profile,
            owner_override:
              (evt.payload.owner_override as NetworkProfileType | null | undefined) ?? null,
          };
        });
      }
    });
  }, [subscribe, profileFilter, taskIdFilter]);

  useEffect(() => {
    const initTimer = setTimeout(() => {
      void fetchStatus(false);
    }, 0);
    const interval = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      void fetchStatus(true);
    }, streamStatus === "CONNECTED" ? 45000 : 10000);
    return () => {
      clearTimeout(initTimer);
      clearInterval(interval);
    };
  }, [fetchStatus, streamStatus]);

  const loadPendingApprovals = useCallback(async () => {
    try {
      const res = await fetchPendingApprovals(25);
      setPendingApprovals(Array.isArray(res.pending_requests) ? res.pending_requests : []);
    } catch {
      // Keep existing pending queue on transient network jitter
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    const run = async () => {
      if (cancelled) return;
      await loadPendingApprovals();
    };
    void run();
    const unsubscribe = subscribe("security.*", () => {
      void loadPendingApprovals();
    });
    const timer = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      void loadPendingApprovals();
    }, streamStatus === "CONNECTED" ? 45000 : 10000);
    return () => {
      cancelled = true;
      unsubscribe();
      clearInterval(timer);
    };
  }, [loadPendingApprovals, streamStatus, subscribe]);

  const handleInlineApproval = async (requestId: string, decision: "approve" | "reject") => {
    setBusyApprovalId(requestId);
    try {
      await submitApprovalDecision({
        request_id: requestId,
        decision,
        reason:
          decision === "approve"
            ? "Authorized by owner in Sentinel Security Center"
            : "Rejected by owner in Sentinel Security Center",
      });
      toast[decision === "approve" ? "success" : "info"](
        decision === "approve"
          ? isFa
            ? "مجوز تک‌مصرف با موفقیت صادر شد."
            : "Single-use grant authorized."
          : isFa
            ? "درخواست مجوز رد و متوقف شد."
            : "Approval request rejected."
      );
      await loadPendingApprovals();
    } catch (err: unknown) {
      const msg =
        err instanceof Error
          ? err.message
          : isFa
            ? "ثبت تصمیم تأییدیه ناموفق بود."
            : "Failed to submit approval decision.";
      const localizedMsg = translateGatewayError(msg, isFa ? "fa" : "en");
      toast.error(localizedMsg);
      setError(localizedMsg);
    } finally {
      setBusyApprovalId(null);
    }
  };

  const handleApplyOverride = async (profile: NetworkProfileType) => {
    setIsMutating(true);
    setFeedback(null);
    setError(null);
    try {
      const res = await updateNetworkOverride({ override_profile: profile });
      const appliedProfile = res.active_owner_override ?? profile;
      const auditShort =
        typeof res.audit_event_id === "string" && res.audit_event_id
          ? res.audit_event_id.slice(0, 8)
          : isFa
            ? "تأییدشده"
            : "verified";
      const okMsg = isFa
        ? `سیاست دستی مالک فعال شد: ${localizeProfile(appliedProfile, true)} (شناسه ممیزی: ${auditShort})`
        : `Owner Policy override activated: ${appliedProfile.toUpperCase()} (Audit ID: ${auditShort})`;
      setData((prev) => (prev ? { ...prev, owner_override: appliedProfile } : prev));
      toast.success(okMsg);
      setFeedback(okMsg);
      setPendingProfile(null);
      await fetchStatus(true);
    } catch (err: unknown) {
      const msg =
        err instanceof Error
          ? err.message
          : isFa
            ? "اعمال سیاست دستی ناموفق بود."
            : "Override update failed";
      const localizedMsg = translateGatewayError(msg, isFa ? "fa" : "en");
      toast.error(localizedMsg);
      setError(localizedMsg);
    } finally {
      setIsMutating(false);
    }
  };

  const handleClearOverride = async () => {
    setIsMutating(true);
    setFeedback(null);
    setError(null);
    try {
      await updateNetworkOverride({ clear_override: true });
      const okMsg = isFa
        ? "سیاست دستی مالک حذف شد و سیستم به حالت پیش‌فرض بازگشت."
        : "Owner Policy override cleared. Returned to System Default.";
      toast.info(okMsg);
      setFeedback(okMsg);
      setIsConfirmingClear(false);
      await loadStatus();
    } catch (err: unknown) {
      const msg =
        err instanceof Error
          ? err.message
          : isFa
            ? "حذف سیاست دستی ناموفق بود."
            : "Clearing override failed";
      const localizedMsg = translateGatewayError(msg, isFa ? "fa" : "en");
      toast.error(localizedMsg);
      setError(localizedMsg);
    } finally {
      setIsMutating(false);
    }
  };

  const effectiveProfile = data ? data.owner_override || data.current_default_profile : null;
  const effectiveTone = !effectiveProfile
    ? "neutral"
    : effectiveProfile === "isolated"
      ? "rose"
      : effectiveProfile === "open_bridge"
        ? "amber"
        : "cyan";

  return (
    <div className="azark-security-console flex flex-1 flex-col space-y-5 overflow-y-auto bg-canvas p-4 text-ink-primary sm:p-5">
      {/* 1. Header & Live Posture */}
      <div className="azark-security-header flex flex-wrap items-center justify-between gap-4 border-b border-border-subtle p-4">
        <div className="space-y-1">
          <div className="flex items-center gap-2.5">
            <ShieldCheck className="h-5 w-5 text-primary" />
            <h2 className="font-sans text-sm font-bold tracking-wide text-white">
              {isFa
                ? "کنسول سنتینل :: حاکمیت شبکه و کنترل خروجی ایمن"
                : "SENTINEL-CONSOLE :: Network Governance & Egress Mesh"}
            </h2>
          </div>
          <p className="font-sans text-xs text-muted-foreground">
            {isFa
              ? "حاکمیت شبکه و کنترل ایزوله خروجی کانتینرها با سیاست قفل امن در برابر خطا"
              : "Authoritative operational posture and fail-closed sandbox network routing."}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <StatusBadge tone={isLiveStream ? "emerald" : "amber"} dot className="azark-security-live">
            {isLiveStream
              ? isFa
                ? "جریان زنده"
                : "LIVE STREAM"
              : isFa
                ? "پایش دوره‌ای"
                : "POLLING FALLBACK"}
          </StatusBadge>
          <div className="azark-security-effective flex items-center gap-2 font-sans text-xs">
            <span className="text-ink-muted">{isFa ? "وضعیت مؤثر" : "Effective"}</span>
            <StatusBadge tone={effectiveTone}>
              {localizeProfile(effectiveProfile, isFa)}
            </StatusBadge>
          </div>

          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            onClick={loadStatus}
            disabled={isLoading}
            className="azark-security-refresh"
            aria-label={isFa ? "به‌روزرسانی وضعیت" : "Refresh status"}
            title={isFa ? "به‌روزرسانی وضعیت" : "Refresh Status"}
          >
            <RefreshCw className={`h-4 w-4 ${isLoading ? "animate-spin" : ""}`} />
          </Button>
        </div>
      </div>

      {/* Notifications */}
      {error && (
        <InlineAlert
          message={translateGatewayError(error, isFa ? "fa" : "en")}
          onRetry={loadStatus}
          className="azark-security-error"
        />
      )}

      {feedback && (
        <div className="flex items-center justify-between rounded-xl border border-primary/40 bg-primary/10 p-3.5 text-xs text-primary">
          <div className="flex items-center gap-2">
            <CheckCircle2 className="h-4 w-4 shrink-0 text-primary" />
            <span>{feedback}</span>
          </div>
          <button
            type="button"
            onClick={() => setFeedback(null)}
            className="cursor-pointer text-primary hover:text-foreground"
            aria-label={isFa ? "بستن اعلان" : "Dismiss notification"}
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      <DesktopPerceptionCard />

      {/* 2. Three Network Profile Architecture Cards */}
      <div className="grid grid-cols-1 gap-4 @2xl/workspace:grid-cols-3">
        {/* Profile 1: OPEN_BRIDGE */}
        <div
          className={`hud-panel flex flex-col justify-between p-4 transition-all ${
            effectiveProfile === "open_bridge"
              ? "border-accent-warning/60 bg-surface shadow-sm"
              : "border-border-subtle/90 bg-canvas"
          }`}
        >
          <div className="space-y-2.5 text-start">
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-1.5 font-sans text-xs font-bold text-accent-warning">
                <Globe className="h-4 w-4" />
                {isFa ? "پل باز (دسترسی مستقیم)" : "OPEN_BRIDGE"}
              </span>
              {data?.current_default_profile === "open_bridge" && (
                <span className="rounded border border-border-strong bg-surface-elevated px-2 py-0.5 font-sans text-[10px] text-foreground">
                  {isFa ? "پیش‌فرض سیستم" : "SYSTEM DEFAULT"}
                </span>
              )}
            </div>
            <p className="text-xs leading-relaxed text-muted-foreground">
              {isFa
                ? "شبکه پل استاندارد کانتینر با دسترسی مستقیم به اینترنت برای جریان‌های کاری عمومی؛ بدون فیلترینگ پروکسی سنتینل."
                : "Standard Docker bridge networking. Direct internet access for general workflows. Not filtered by Sentinel Proxy."}
            </p>
            <div className="space-y-1 pt-1 font-sans text-[11px] text-muted-foreground">
              <div>
                {isFa ? "حالت: " : "Mode: "}
                <span className="text-foreground">{isFa ? "پل مستقیم" : "Bridge (direct)"}</span>
              </div>
              <div>
                {isFa ? "فیلترینگ: " : "Filtering: "}
                <span className="text-accent-warning">
                  {isFa ? "ندارد (چابکی توسعه)" : "None (Developer Agility)"}
                </span>
              </div>
            </div>
          </div>

          <div className="mt-4 border-t border-border-subtle/80 pt-3">
            {effectiveProfile === "open_bridge" ? (
              <span className="flex items-center gap-1.5 font-sans text-xs font-bold text-accent-warning">
                <CheckCircle2 className="h-4 w-4" />
                {isFa ? "وضعیت فعال کنونی" : "Active Effective Posture"}
              </span>
            ) : (
              <button
                type="button"
                onClick={() => setPendingProfile("open_bridge")}
                disabled={!data || isMutating}
                className="w-full cursor-pointer border border-border-strong bg-surface py-1.5 font-sans text-xs text-foreground transition-all hover:border-accent-warning/50 hover:bg-accent-warning/10 hover:text-accent-warning disabled:cursor-not-allowed disabled:opacity-40"
              >
                {isFa ? "فعال‌سازی پل باز" : "Engage Open Bridge"}
              </button>
            )}
          </div>
        </div>

        {/* Profile 2: SENTINEL_EGRESS */}
        <div
          className={`hud-panel flex flex-col justify-between p-4 transition-all ${
            effectiveProfile === "sentinel_egress"
              ? "border-primary/60 bg-surface shadow-sm"
              : "border-border-subtle/90 bg-canvas"
          }`}
        >
          <div className="space-y-2.5 text-start">
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-1.5 font-sans text-xs font-bold text-primary">
                <Shield className="h-4 w-4" />
                {isFa ? "پروکسی خروجی سنتینل" : "SENTINEL_EGRESS"}
              </span>
              {data?.current_default_profile === "sentinel_egress" && (
                <span className="rounded border border-border-strong bg-surface-elevated px-2 py-0.5 font-sans text-[10px] text-foreground">
                  {isFa ? "پیش‌فرض سیستم" : "SYSTEM DEFAULT"}
                </span>
              )}
            </div>
            <p className="text-xs leading-relaxed text-muted-foreground">
              {isFa
                ? "اتصال خروجی کنترل‌شده از طریق پروکسی سنتینل؛ فهرست سفید مقصدها و درخواست‌های خروجی را به‌صورت اکید اعتبارسنجی می‌کند."
                : "Mediated outbound connectivity via SentinelEgressProxy. Strictly enforces destination allowlists and CONNECT validation."}
            </p>
            <div className="space-y-1 pt-1 font-sans text-[11px] text-muted-foreground">
              <div>
                {isFa ? "حالت: " : "Mode: "}
                <span className="text-foreground">{isFa ? "تونل پروکسی" : "Proxy Tunneled"}</span>
              </div>
              <div>
                {isFa ? "فهرست مجاز: " : "Catalog: "}
                <span dir="ltr" className="font-mono text-primary">
                  {data
                    ? data.presets_catalog.join(", ") || (isFa ? "پروفایلی گزارش نشده" : "No presets reported")
                    : isFa
                      ? "ناموجود"
                      : "Unavailable"}
                </span>
              </div>
            </div>
          </div>

          <div className="mt-4 border-t border-border-subtle/80 pt-3">
            {effectiveProfile === "sentinel_egress" ? (
              <span className="flex items-center gap-1.5 font-sans text-xs font-bold text-primary">
                <CheckCircle2 className="h-4 w-4" />
                {isFa ? "وضعیت فعال کنونی" : "Active Effective Posture"}
              </span>
            ) : (
              <button
                type="button"
                onClick={() => setPendingProfile("sentinel_egress")}
                disabled={!data || isMutating}
                className="w-full cursor-pointer border border-border-strong bg-surface py-1.5 font-sans text-xs text-foreground transition-all hover:border-primary/50 hover:bg-primary/10 hover:text-primary disabled:cursor-not-allowed disabled:opacity-40"
              >
                {isFa ? "اعمال پروکسی سنتینل" : "Enforce Sentinel Proxy"}
              </button>
            )}
          </div>
        </div>

        {/* Profile 3: ISOLATED */}
        <div
          className={`hud-panel flex flex-col justify-between p-4 transition-all ${
            effectiveProfile === "isolated"
              ? "border-accent-danger/60 bg-surface shadow-sm"
              : "border-border-subtle/90 bg-canvas"
          }`}
        >
          <div className="space-y-2.5 text-start">
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-1.5 font-sans text-xs font-bold text-accent-danger">
                <Lock className="h-4 w-4" />
                {isFa ? "ایزوله کامل (قطع شبکه)" : "ISOLATED"}
              </span>
              {data?.current_default_profile === "isolated" && (
                <span className="rounded border border-border-strong bg-surface-elevated px-2 py-0.5 font-sans text-[10px] text-foreground">
                  {isFa ? "پیش‌فرض سیستم" : "SYSTEM DEFAULT"}
                </span>
              )}
            </div>
            <p className="text-xs leading-relaxed text-muted-foreground">
              {isFa
                ? "حالت اجرای کاملاً ایزوله و بدون شبکه؛ هیچ اتصال سوکتی مجاز نیست و هرگونه انتقال داده به بیرون به‌صورت قفل امن مسدود می‌شود."
                : "Air-gapped execution mode (--network none). Zero socket connectivity permitted. Fail-closed against any outbound transmission."}
            </p>
            <div className="space-y-1 pt-1 font-sans text-[11px] text-muted-foreground">
              <div>
                {isFa ? "حالت: " : "Mode: "}
                <span className="text-foreground">
                  {isFa ? "شبکه قطع شده" : "Network Disconnected"}
                </span>
              </div>
              <div>
                {isFa ? "مسیر جایگزین: " : "Fallback: "}
                <span className="text-accent-danger">
                  {isFa ? "اکیداً ممنوع" : "Strictly Prohibited"}
                </span>
              </div>
            </div>
          </div>

          <div className="mt-4 border-t border-border-subtle/80 pt-3">
            {effectiveProfile === "isolated" ? (
              <span className="flex items-center gap-1.5 font-sans text-xs font-bold text-accent-danger">
                <CheckCircle2 className="h-4 w-4" />
                {isFa ? "وضعیت فعال کنونی" : "Active Effective Posture"}
              </span>
            ) : (
              <button
                type="button"
                onClick={() => setPendingProfile("isolated")}
                disabled={!data || isMutating}
                className="w-full cursor-pointer border border-border-strong bg-surface py-1.5 font-sans text-xs text-foreground transition-all hover:border-accent-danger/50 hover:bg-accent-danger/10 hover:text-accent-danger disabled:cursor-not-allowed disabled:opacity-40"
              >
                {isFa ? "اعمال ایزوله کامل" : "Enforce Air-Gap Isolation"}
              </button>
            )}
          </div>
        </div>
      </div>

      {/* 3. Owner Override Control & Sentinel Health Bar */}
      <div className="azark-security-override flex flex-wrap items-center justify-between gap-4 border border-border-subtle bg-surface-subtle p-4">
        <div className="flex items-center gap-3">
          <div className="rounded-sm border border-border-subtle bg-surface-elevated p-2">
            <Activity className="h-5 w-5 text-ink-muted" />
          </div>
          <div>
            <h4 className="font-sans text-xs font-bold text-foreground">
              {isFa ? "کنترل حاکمیت مالک" : "OWNER GOVERNANCE CONTROL"}
            </h4>
            <div className="mt-0.5 font-sans text-[11px] text-muted-foreground">
              {isFa ? "سیاست دستی فعلی: " : "Current Override: "}
              {data?.owner_override ? (
                <strong className="font-bold text-primary">
                  {localizeProfile(data.owner_override, isFa)}
                </strong>
              ) : data ? (
                <span className="text-muted-foreground">
                  {isFa ? "ندارد (اجرا تحت پیش‌فرض سیستم)" : "None (Operating under System Default)"}
                </span>
              ) : (
                <span className="text-accent-warning">{isFa ? "ناموجود" : "Unavailable"}</span>
              )}
            </div>
          </div>
        </div>

        {data?.owner_override && (
          <button
            type="button"
            onClick={() => setIsConfirmingClear(true)}
            disabled={isMutating}
            className="cursor-pointer rounded-lg border border-accent-warning/40 px-3 py-1.5 font-sans text-xs text-accent-warning transition-all hover:bg-accent-warning/10"
          >
            {isFa ? "حذف سیاست دستی و بازگشت به پیش‌فرض" : "Clear Override & Return to Default"}
          </button>
        )}
      </div>

      {/* 3.5 PolicyGate Live Approval Inbox */}
      <div className="border border-border-subtle bg-surface p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle pb-3">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-4 w-4 text-accent-warning" />
            <h4 className="font-sans text-xs font-bold text-foreground">
              {isFa ? "صندوق تأییدیه‌های انسانی (گیت سیاست)" : "PolicyGate Approval Inbox"}
            </h4>
            <StatusBadge tone={pendingApprovals.length > 0 ? "amber" : "emerald"}>
              {pendingApprovals.length > 0
                ? `${pendingApprovals.length} ${isFa ? "در انتظار" : "PENDING"}`
                : isFa
                  ? "بدون صف معلق"
                  : "ALL CLEAR"}
            </StatusBadge>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => void loadPendingApprovals()}
            className="font-sans text-[11px]"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            <span>{isFa ? "به‌روزرسانی صف" : "Refresh Inbox"}</span>
          </Button>
        </div>

        {pendingApprovals.length === 0 ? (
          <p className="mt-3 font-sans text-xs text-ink-muted">
            {isFa
              ? "هیچ درخواست مجوز حساسی در صف گیت سیاست منتظر تصمیم نیست."
              : "No elevated tool execution requests are currently waiting for owner approval."}
          </p>
        ) : (
          <div className="mt-3">
            <ExpandableTable<PendingApprovalRequest>
              data={pendingApprovals}
              caption={isFa ? "درخواست‌های در انتظار تأیید PolicyGate" : "Pending PolicyGate approval requests"}
              getRowId={(request) => request.request_id}
              rowLabel={(request) =>
                isFa ? `جزئیات درخواست ${request.tool_name}` : `Details for ${request.tool_name} approval`
              }
              columns={[
                {
                  key: "tool_name",
                  header: isFa ? "ابزار" : "Tool",
                  render: (request) => (
                    <span dir="ltr" className="font-mono font-semibold text-foreground">
                      {request.tool_title || request.tool_name}
                    </span>
                  ),
                },
                {
                  key: "risk_level",
                  header: isFa ? "ریسک" : "Risk",
                  render: (request) => (
                    <StatusBadge tone={request.risk_level === "CRITICAL" || request.risk_level === "HIGH" ? "rose" : "amber"}>
                      {localizeRiskLevel(request.risk_level, isFa)}
                    </StatusBadge>
                  ),
                },
                {
                  key: "requested_at",
                  header: isFa ? "درخواست‌شده" : "Requested",
                  render: (request) => (
                    <span dir="ltr" className="font-mono text-[10px] text-muted-foreground">
                      {request.requested_at}
                    </span>
                  ),
                  narrowHide: true,
                },
              ]}
              renderDetail={(request) => {
                const isHighRisk = request.risk_level === "HIGH" || request.risk_level === "CRITICAL";
                const isBusy = busyApprovalId === request.request_id;
                return (
                  <div className="space-y-3">
                    <dl className="grid gap-2 text-xs sm:grid-cols-2">
                      <div>
                        <dt className="text-muted-foreground">{isFa ? "شناسه مأموریت" : "Task ID"}</dt>
                        <dd dir="ltr" className="break-all font-mono text-foreground">{request.task_id}</dd>
                      </div>
                      <div>
                        <dt className="text-muted-foreground">{isFa ? "شناسه نشست" : "Session ID"}</dt>
                        <dd dir="ltr" className="break-all font-mono text-foreground">{request.session_id}</dd>
                      </div>
                      <div>
                        <dt className="text-muted-foreground">{isFa ? "مهلت" : "Expires"}</dt>
                        <dd dir="ltr" className="font-mono text-foreground">{request.expires_at}</dd>
                      </div>
                      <div>
                        <dt className="text-muted-foreground">{isFa ? "اثرانگشت عملیات" : "Action fingerprint"}</dt>
                        <dd dir="ltr" className="break-all font-mono text-foreground">{request.action_fingerprint}</dd>
                      </div>
                    </dl>
                    <div>
                      <h5 className="mb-1 text-xs font-medium text-foreground">
                        {isFa ? "پارامترهای دقیق" : "Exact arguments"}
                      </h5>
                      <pre dir="ltr" className="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-md border border-border-subtle bg-surface p-3 text-start font-mono text-[11px] text-foreground">
                        {JSON.stringify(request.tool_arguments, null, 2)}
                      </pre>
                    </div>
                    <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border-subtle pt-3">
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={isBusy}
                        onClick={() => void handleInlineApproval(request.request_id, "reject")}
                        className="border-accent-danger/50 text-accent-danger hover:bg-accent-danger/10"
                      >
                        {isFa ? "رد درخواست" : "Reject"}
                      </Button>
                      {isHighRisk ? (
                        <HoldToConfirm
                          onConfirm={() => void handleInlineApproval(request.request_id, "approve")}
                          tone="accent"
                          duration={1500}
                          resetAfter={1200}
                          label={isFa ? "برای تأیید نگه دارید" : "Hold to authorize"}
                          holdingLabel={isFa ? "برای تأیید نگه دارید…" : "Keep holding to authorize…"}
                          doneLabel={isFa ? "تأیید ارسال شد" : "Authorization submitted"}
                          disabled={isBusy}
                        />
                      ) : (
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          disabled={isBusy}
                          onClick={() => void handleInlineApproval(request.request_id, "approve")}
                          className="border-primary/50 text-primary hover:bg-primary/10"
                        >
                          {isFa ? "تأیید و صدور مجوز" : "Authorize"}
                        </Button>
                      )}
                    </div>
                  </div>
                );
              }}
            />
          </div>
        )}
      </div>

      {/* 4. Network Audit Explorer */}
      <div className="azark-security-audit flex flex-1 flex-col overflow-hidden border border-border-subtle bg-surface">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border-subtle bg-surface-subtle p-3.5">
          <div className="flex items-center gap-2">
            <Terminal className="h-4 w-4 text-ink-muted" />
            <span className="font-sans text-xs font-bold text-foreground">
              {isFa ? "دفتر کل ممیزی سیاست شبکه" : "NETWORK POLICY AUDIT LEDGER"}
            </span>
            <StatusBadge tone="neutral" className="azark-security-count">
              {data ? data.recent_audit_events.length : "--"}{" "}
              {isFa ? "رویداد ثبت‌شده" : "Events Recorded"}
            </StatusBadge>
          </div>

          <div className="azark-security-filter-controls flex items-center gap-2">
            <select
              value={profileFilter}
              onChange={(e) => setProfileFilter(e.target.value)}
              aria-label={isFa ? "فیلتر بر اساس پروفایل مجاز" : "Filter by authorized profile"}
              className="azark-security-select min-w-[148px] pe-7 font-sans text-xs"
            >
              <option value="">{isFa ? "همه پروفایل‌ها" : "All Profiles"}</option>
              <option value="open_bridge">{isFa ? "پل باز" : "OPEN_BRIDGE"}</option>
              <option value="sentinel_egress">{isFa ? "پروکسی سنتینل" : "SENTINEL_EGRESS"}</option>
              <option value="isolated">{isFa ? "ایزوله کامل" : "ISOLATED"}</option>
            </select>

            <Input
              type="text"
              dir="auto"
              aria-label={isFa ? "فیلتر بر اساس شناسه مأموریت" : "Filter by Task ID"}
              placeholder={isFa ? "فیلتر بر اساس شناسه مأموریت..." : "Filter by Task ID..."}
              value={taskIdFilter}
              onChange={(e) => setTaskIdFilter(e.target.value)}
              className="azark-security-task-filter"
            />
          </div>
        </div>

        {/* Audit Table */}
        <div className="min-h-0 flex-1 overflow-y-auto p-3">
          {data?.recent_audit_events.length ? (
            <ExpandableTable<NetworkAuditEvent>
              data={data.recent_audit_events}
              caption={isFa ? "دفتر ممیزی سیاست شبکه" : "Network policy audit ledger"}
              getRowId={(event) => event.event_id}
              rowLabel={(event) => isFa ? `جزئیات رویداد ${event.event_id}` : `Details for audit event ${event.event_id}`}
              columns={[
                {
                  key: "timestamp",
                  header: isFa ? "زمان ثبت" : "Timestamp (UTC)",
                  render: (event) => {
                    const timestamp = new Date(event.timestamp);
                    return (
                      <span dir="ltr" className="font-mono text-[10px] tabular-nums">
                        {Number.isNaN(timestamp.getTime())
                          ? event.timestamp
                          : timestamp.toISOString().replace("T", " ").slice(0, 19)}
                      </span>
                    );
                  },
                },
                {
                  key: "task_id",
                  header: isFa ? "مأموریت" : "Task",
                  render: (event) => <span dir="ltr" className="font-mono font-semibold">{event.task_id}</span>,
                },
                {
                  key: "authorized_profile",
                  header: isFa ? "پروفایل مجاز" : "Authorized profile",
                  render: (event) => (
                    <StatusBadge tone={event.authorized_profile === "isolated" ? "rose" : "neutral"}>
                      {localizeProfile(event.authorized_profile, isFa)}
                    </StatusBadge>
                  ),
                },
                {
                  key: "decision_source",
                  header: isFa ? "منبع تصمیم" : "Decision source",
                  render: (event) => localizeDecisionSource(event.decision_source, isFa),
                  narrowHide: true,
                },
              ]}
              renderDetail={(event) => (
                <div className="space-y-3 text-xs">
                  <dl className="grid gap-2 sm:grid-cols-2">
                    <div>
                      <dt className="text-muted-foreground">{isFa ? "شناسه رویداد" : "Event ID"}</dt>
                      <dd dir="ltr" className="break-all font-mono text-foreground">{event.event_id}</dd>
                    </div>
                    <div>
                      <dt className="text-muted-foreground">{isFa ? "شناسه نشست" : "Session ID"}</dt>
                      <dd dir="ltr" className="break-all font-mono text-foreground">{event.session_id}</dd>
                    </div>
                    <div>
                      <dt className="text-muted-foreground">{isFa ? "پروفایل درخواستی" : "Requested profile"}</dt>
                      <dd className="text-foreground">{localizeProfile(event.requested_profile, isFa)}</dd>
                    </div>
                    <div>
                      <dt className="text-muted-foreground">{isFa ? "حالت مؤثر شبکه" : "Effective network mode"}</dt>
                      <dd className="text-foreground">{localizeNetworkMode(event.effective_network_mode, isFa)}</dd>
                    </div>
                    <div>
                      <dt className="text-muted-foreground">{isFa ? "دسترسی نامحدود" : "Unrestricted access"}</dt>
                      <dd className="text-foreground">{event.is_unrestricted ? (isFa ? "بله" : "Yes") : (isFa ? "خیر" : "No")}</dd>
                    </div>
                    <div>
                      <dt className="text-muted-foreground">{isFa ? "مقصدهای تزریق‌شده" : "Injected destinations"}</dt>
                      <dd className="font-mono tabular-nums text-foreground">{event.injected_destinations_count}</dd>
                    </div>
                    <div className="sm:col-span-2">
                      <dt className="text-muted-foreground">{isFa ? "کلیدهای محیط پوشانده‌شده" : "Masked environment keys"}</dt>
                      <dd dir="ltr" className="break-words font-mono text-foreground">
                        {event.masked_env_keys.length ? event.masked_env_keys.join(", ") : (isFa ? "گزارش نشده" : "None reported")}
                      </dd>
                    </div>
                  </dl>
                  {event.reason && (
                    <div>
                      <h5 className="mb-1 font-medium text-foreground">{isFa ? "دلیل / جزئیات عملیات" : "Reason / action detail"}</h5>
                      <p dir="auto" className="whitespace-pre-wrap break-words rounded-md border border-border-subtle bg-surface p-3 text-start text-foreground">
                        {event.reason}
                      </p>
                    </div>
                  )}
                </div>
              )}
            />
          ) : (
            <div className="azark-security-empty" role="status" aria-live="polite">
              <Activity className={`h-5 w-5 ${isLoading ? "animate-pulse" : ""}`} aria-hidden="true" />
              <p className="azark-security-empty-title">
                {isLoading
                  ? isFa
                    ? "در حال به‌روزرسانی دفتر ممیزی"
                    : "Refreshing audit ledger"
                  : data
                    ? isFa
                      ? "رکورد ممیزی منطبق یافت نشد"
                      : "No matching audit records"
                    : isFa
                      ? "دفتر ممیزی در دسترس نیست"
                      : "Audit ledger unavailable"}
              </p>
              <p className="azark-security-empty-description">
                {isLoading
                  ? isFa
                    ? "در حال بررسی جدیدترین رویدادهای سیاست شبکه."
                    : "Checking the latest network policy events."
                  : data
                    ? isFa
                      ? "پروفایل یا شناسه مأموریت دیگری را امتحان کنید."
                      : "Try a different profile or task filter."
                    : isFa
                      ? "با فعال شدن مرجع امنیتی، رویدادهای سیاست شبکه در اینجا نمایش داده می‌شوند."
                      : "Policy events will appear here when the security authority is available."}
              </p>
            </div>
          )}
        </div>
      </div>

      {/* Confirmation Modal for Profile Override */}
      {pendingProfile && (
        <div
          dir={isFa ? "rtl" : "ltr"}
          className="fixed inset-0 z-50 flex items-center justify-center bg-[var(--az-overlay-bg)] p-4 backdrop-blur-sm"
        >
          <div className="w-full max-w-md space-y-4 border border-border-strong bg-surface p-5 font-sans shadow-2xl">
            <div className="flex items-center justify-between border-b border-border-subtle pb-3">
              <h3 className="flex items-center gap-2 text-sm font-bold text-foreground">
                <AlertTriangle className="h-4 w-4 text-accent-warning" />
                {isFa ? "تأیید تغییر سیاست شبکه" : "CONFIRM POLICY OVERRIDE"}
              </h3>
              <button
                type="button"
                onClick={() => setPendingProfile(null)}
                className="cursor-pointer text-muted-foreground hover:text-foreground"
                aria-label={isFa ? "بستن" : "Close"}
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <p className="text-xs leading-relaxed text-foreground">
              {isFa ? (
                <>
                  در آستانه اعمال سیاست دستی شبکه روی حالت{" "}
                  <strong className="text-primary">{localizeProfile(pendingProfile, true)}</strong>{" "}
                  هستید. تمام مأموریت‌های سندباکس بعدی تا زمان لغو، صرف‌نظر از درخواست عامل‌ها، از این
                  سیاست تبعیت خواهند کرد.
                </>
              ) : (
                <>
                  You are about to enforce a system-wide network override to{" "}
                  <strong className="uppercase text-primary">{pendingProfile}</strong>. All
                  subsequent sandbox tasks will adhere to this policy regardless of agent task
                  requests until cleared.
                </>
              )}
            </p>

            <div className="space-y-1.5 rounded-xl border border-border-subtle bg-canvas p-3 text-xs">
              <div className="flex justify-between gap-2">
                <span className="text-muted-foreground">
                  {isFa ? "پیش‌فرض فعلی:" : "Current Default:"}
                </span>
                <span className="text-foreground">
                  {localizeProfile(data?.current_default_profile, isFa)}
                </span>
              </div>
              <div className="flex justify-between gap-2">
                <span className="text-muted-foreground">
                  {isFa ? "وضعیت مجاز جدید:" : "New Authorized Posture:"}
                </span>
                <span className="font-bold text-accent-warning">
                  {localizeProfile(pendingProfile, isFa)}
                </span>
              </div>
            </div>

            {error && (
              <div className="rounded-lg border border-accent-danger/40 bg-accent-danger/10 px-3 py-2 text-xs text-accent-danger">
                {error}
              </div>
            )}

            <div className="flex justify-end gap-2.5 pt-2">
              <button
                type="button"
                onClick={() => {
                  setError(null);
                  setPendingProfile(null);
                }}
                className="cursor-pointer rounded-lg border border-border-subtle px-3 py-1.5 text-xs text-muted-foreground hover:text-foreground"
              >
                {isFa ? "انصراف" : "Cancel"}
              </button>
              <HoldToConfirm
                onConfirm={() => void handleApplyOverride(pendingProfile)}
                duration={1500}
                resetAfter={1200}
                tone="danger"
                label={isMutating
                  ? isFa ? "در حال اعمال سیاست..." : "Applying Policy..."
                  : isFa ? "برای ثبت نگه دارید" : "Hold to commit"}
                holdingLabel={isFa ? "برای ثبت سیاست نگه دارید…" : "Keep holding to commit…"}
                doneLabel={isFa ? "درخواست ثبت شد" : "Commit submitted"}
                disabled={isMutating}
              />
            </div>
          </div>
        </div>
      )}

      {/* Confirmation Modal for Clearing Override */}
      {isConfirmingClear && (
        <div
          dir={isFa ? "rtl" : "ltr"}
          className="fixed inset-0 z-50 flex items-center justify-center bg-[var(--az-overlay-bg)] p-4 backdrop-blur-sm"
        >
          <div className="w-full max-w-md space-y-4 border border-border-strong bg-surface p-5 font-sans shadow-2xl">
            <h3 className="flex items-center gap-2 border-b border-border-subtle pb-3 text-sm font-bold text-foreground">
              <ShieldCheck className="h-4 w-4 text-primary" />
              {isFa ? "بازگشت به پیش‌فرض سیستم" : "RETURN TO SYSTEM DEFAULT"}
            </h3>
            <p className="text-xs leading-relaxed text-foreground">
              {isFa ? (
                <>
                  با حذف سیاست دستی، مدیریت شبکه به پروفایل پیش‌فرض سیستم (
                  <strong>{localizeProfile(data?.current_default_profile, true)}</strong>) بازمی‌گردد.
                </>
              ) : (
                <>
                  Clearing the override will return system network resolution to the default profile
                  (<strong>{data?.current_default_profile?.toUpperCase()}</strong>).
                </>
              )}
            </p>
            <div className="flex justify-end gap-2.5 pt-2">
              <button
                type="button"
                onClick={() => setIsConfirmingClear(false)}
                className="cursor-pointer rounded-lg border border-border-subtle px-3 py-1.5 text-xs text-muted-foreground hover:text-foreground"
              >
                {isFa ? "انصراف" : "Cancel"}
              </button>
              <HoldToConfirm
                onConfirm={() => void handleClearOverride()}
                duration={1500}
                resetAfter={1200}
                tone="danger"
                label={isMutating
                  ? isFa ? "در حال حذف..." : "Clearing..."
                  : isFa ? "برای حذف نگه دارید" : "Hold to clear override"}
                holdingLabel={isFa ? "برای حذف سیاست نگه دارید…" : "Keep holding to clear override…"}
                doneLabel={isFa ? "درخواست حذف شد" : "Clear request submitted"}
                disabled={isMutating}
              />
            </div>
          </div>
        </div>
      )}

    </div>
  );
}
