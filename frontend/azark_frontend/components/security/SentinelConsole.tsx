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

function localizeProfile(profile: string | null | undefined, isFa: boolean): string {
  const key = (profile || "").trim().toLowerCase();
  if (!key) return isFa ? "ناموجود" : "UNAVAILABLE";
  if (!isFa) return key.replace(/_/g, " ").toUpperCase();
  if (key === "open_bridge") return "پل باز";
  if (key === "sentinel_egress") return "پروکسی سنتینل";
  if (key === "isolated") return "ایزوله کامل";
  return profile || "ناموجود";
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
  const [selectedEvent, setSelectedEvent] = useState<NetworkAuditEvent | null>(null);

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
        setError(msg);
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
      toast.error(msg);
      setError(msg);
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
      toast.error(msg);
      setError(msg);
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
      toast.error(msg);
      setError(msg);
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
            <ShieldCheck className="h-5 w-5 text-cyan-400" />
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
      {error && <InlineAlert message={error} onRetry={loadStatus} className="azark-security-error" />}

      {feedback && (
        <div className="flex items-center justify-between rounded-xl border border-emerald-500/40 bg-emerald-950/20 p-3.5 text-xs text-emerald-300">
          <div className="flex items-center gap-2">
            <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
            <span>{feedback}</span>
          </div>
          <button
            type="button"
            onClick={() => setFeedback(null)}
            className="cursor-pointer text-emerald-400 hover:text-foreground"
            aria-label={isFa ? "بستن اعلان" : "Dismiss notification"}
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      {/* 2. Three Network Profile Architecture Cards */}
      <div className="grid grid-cols-1 gap-4 @2xl/workspace:grid-cols-3">
        {/* Profile 1: OPEN_BRIDGE */}
        <div
          className={`hud-panel flex flex-col justify-between p-4 transition-all ${
            effectiveProfile === "open_bridge"
              ? "border-amber-500/60 bg-surface shadow-[0_0_15px_rgba(245,158,11,0.1)]"
              : "border-border-subtle/90 bg-canvas"
          }`}
        >
          <div className="space-y-2.5 text-start">
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-1.5 font-sans text-xs font-bold text-amber-400">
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
                <span className="text-amber-400">
                  {isFa ? "ندارد (چابکی توسعه)" : "None (Developer Agility)"}
                </span>
              </div>
            </div>
          </div>

          <div className="mt-4 border-t border-border-subtle/80 pt-3">
            {effectiveProfile === "open_bridge" ? (
              <span className="flex items-center gap-1.5 font-sans text-xs font-bold text-amber-400">
                <CheckCircle2 className="h-4 w-4" />
                {isFa ? "وضعیت فعال کنونی" : "Active Effective Posture"}
              </span>
            ) : (
              <button
                type="button"
                onClick={() => setPendingProfile("open_bridge")}
                disabled={!data || isMutating}
                className="w-full cursor-pointer border border-border-strong bg-surface py-1.5 font-sans text-xs text-foreground transition-all hover:border-amber-500/50 hover:bg-amber-500/10 hover:text-amber-300 disabled:cursor-not-allowed disabled:opacity-40"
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
              ? "border-cyan-500/60 bg-surface shadow-[0_0_15px_rgba(67,217,232,0.1)]"
              : "border-border-subtle/90 bg-canvas"
          }`}
        >
          <div className="space-y-2.5 text-start">
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-1.5 font-sans text-xs font-bold text-cyan-400">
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
                <span dir="ltr" className="font-mono text-cyan-300">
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
              <span className="flex items-center gap-1.5 font-sans text-xs font-bold text-cyan-400">
                <CheckCircle2 className="h-4 w-4" />
                {isFa ? "وضعیت فعال کنونی" : "Active Effective Posture"}
              </span>
            ) : (
              <button
                type="button"
                onClick={() => setPendingProfile("sentinel_egress")}
                disabled={!data || isMutating}
                className="w-full cursor-pointer border border-border-strong bg-surface py-1.5 font-sans text-xs text-foreground transition-all hover:border-cyan-500/50 hover:bg-cyan-500/10 hover:text-cyan-300 disabled:cursor-not-allowed disabled:opacity-40"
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
              ? "border-rose-500/60 bg-surface shadow-[0_0_15px_rgba(244,63,94,0.1)]"
              : "border-border-subtle/90 bg-canvas"
          }`}
        >
          <div className="space-y-2.5 text-start">
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-1.5 font-sans text-xs font-bold text-rose-400">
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
                <span className="text-rose-400">
                  {isFa ? "اکیداً ممنوع" : "Strictly Prohibited"}
                </span>
              </div>
            </div>
          </div>

          <div className="mt-4 border-t border-border-subtle/80 pt-3">
            {effectiveProfile === "isolated" ? (
              <span className="flex items-center gap-1.5 font-sans text-xs font-bold text-rose-400">
                <CheckCircle2 className="h-4 w-4" />
                {isFa ? "وضعیت فعال کنونی" : "Active Effective Posture"}
              </span>
            ) : (
              <button
                type="button"
                onClick={() => setPendingProfile("isolated")}
                disabled={!data || isMutating}
                className="w-full cursor-pointer border border-border-strong bg-surface py-1.5 font-sans text-xs text-foreground transition-all hover:border-rose-500/50 hover:bg-rose-500/10 hover:text-rose-300 disabled:cursor-not-allowed disabled:opacity-40"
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
                <strong className="font-bold text-cyan-300">
                  {localizeProfile(data.owner_override, isFa)}
                </strong>
              ) : data ? (
                <span className="text-muted-foreground">
                  {isFa ? "ندارد (اجرا تحت پیش‌فرض سیستم)" : "None (Operating under System Default)"}
                </span>
              ) : (
                <span className="text-amber-400">{isFa ? "ناموجود" : "Unavailable"}</span>
              )}
            </div>
          </div>
        </div>

        {data?.owner_override && (
          <button
            type="button"
            onClick={() => setIsConfirmingClear(true)}
            disabled={isMutating}
            className="cursor-pointer rounded-lg border border-amber-500/40 px-3 py-1.5 font-sans text-xs text-amber-300 transition-all hover:bg-amber-500/10"
          >
            {isFa ? "حذف سیاست دستی و بازگشت به پیش‌فرض" : "Clear Override & Return to Default"}
          </button>
        )}
      </div>

      {/* 3.5 PolicyGate Live Approval Inbox */}
      <div className="border border-border-subtle bg-surface p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle pb-3">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-4 w-4 text-amber-400" />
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
          <div className="mt-3 grid grid-cols-1 gap-3 @2xl/workspace:grid-cols-2">
            {pendingApprovals.map((req) => (
              <div
                key={req.request_id}
                className="flex flex-col justify-between gap-3 rounded-lg border border-amber-500/35 bg-canvas p-3 font-sans text-xs"
              >
                <div className="space-y-1.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span dir="ltr" className="font-mono font-semibold text-amber-300">
                      {req.tool_name}
                    </span>
                    <StatusBadge
                      tone={req.risk_level === "CRITICAL" || req.risk_level === "HIGH" ? "rose" : "amber"}
                    >
                      {localizeRiskLevel(req.risk_level, isFa)}
                    </StatusBadge>
                  </div>
                  <p dir="auto" className="text-[11px] text-ink-secondary">
                    {req.session_id || `${req.tool_name} (${localizeRiskLevel(req.risk_level, isFa)})`}
                  </p>
                  <div className="flex items-center gap-1.5 truncate text-[10px] text-ink-muted tabular-nums" title={req.action_fingerprint}>
                    <span>{isFa ? "اثرانگشت:" : "SHA-256:"}</span>
                    <span dir="ltr" className="font-mono">{req.action_fingerprint.slice(0, 24)}...</span>
                  </div>
                </div>
                <div className="flex items-center justify-end gap-2 border-t border-border-subtle pt-2">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={busyApprovalId === req.request_id}
                    onClick={() => void handleInlineApproval(req.request_id, "reject")}
                    className="border-rose-500/40 text-rose-300 hover:bg-rose-500/15"
                  >
                    {isFa ? "رد درخواست" : "Reject"}
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={busyApprovalId === req.request_id}
                    onClick={() => void handleInlineApproval(req.request_id, "approve")}
                    className="border-emerald-500/45 text-emerald-300 hover:bg-emerald-500/15"
                  >
                    {isFa ? "تأیید و صدور مجوز" : "Authorize"}
                  </Button>
                </div>
              </div>
            ))}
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
        <div className="flex-1 overflow-x-auto">
          <table
            className={`azark-security-table w-full border-collapse text-start font-sans text-xs ${
              data?.recent_audit_events.length ? "min-w-[760px]" : "table-fixed"
            }`}
          >
            <thead>
              <tr className="border-b border-border-subtle/80 bg-surface text-[11px] text-muted-foreground">
                <th className="px-4 py-2.5 text-start font-semibold">
                  {isFa ? "زمان ثبت" : "TIMESTAMP (UTC)"}
                </th>
                <th className="px-4 py-2.5 text-start font-semibold">
                  {isFa ? "مأموریت / نشست" : "TASK / SESSION"}
                </th>
                <th className="px-4 py-2.5 text-start font-semibold">
                  {isFa ? "پروفایل مجاز" : "AUTHORIZED PROFILE"}
                </th>
                <th className="px-4 py-2.5 text-start font-semibold">
                  {isFa ? "منبع تصمیم" : "DECISION SOURCE"}
                </th>
                <th className="px-4 py-2.5 text-start font-semibold">
                  {isFa ? "حالت شبکه" : "MODE"}
                </th>
                <th className="px-4 py-2.5 text-end font-semibold">
                  {isFa ? "عملیات" : "ACTION"}
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/40">
              {data && data.recent_audit_events.length > 0 ? (
                data.recent_audit_events.map((evt) => (
                  <tr key={evt.event_id} className="transition-colors hover:bg-surface">
                    <td className="px-4 py-2.5 text-foreground">
                      <span dir="ltr" className="inline-block font-mono tabular-nums">
                        {new Date(evt.timestamp).toISOString().replace("T", " ").slice(0, 19)}
                      </span>
                    </td>
                    <td className="px-4 py-2.5 text-foreground">
                      <span dir="ltr" className="block font-mono font-bold text-foreground">
                        {evt.task_id}
                      </span>
                      <span dir="ltr" className="block max-w-[140px] truncate font-mono text-[10px] text-muted-foreground">
                        {evt.session_id}
                      </span>
                    </td>
                    <td className="px-4 py-2.5">
                      <span
                        className={`rounded px-2 py-0.5 text-[10px] font-bold ${
                          evt.authorized_profile === "isolated"
                            ? "bg-rose-950 text-rose-300"
                            : evt.authorized_profile === "sentinel_egress"
                              ? "bg-cyan-950 text-cyan-300"
                              : "bg-amber-950 text-amber-300"
                        }`}
                      >
                        {localizeProfile(evt.authorized_profile, isFa)}
                      </span>
                    </td>
                    <td className="px-4 py-2.5 text-muted-foreground">
                      <span className="rounded bg-surface-elevated px-1.5 py-0.5 text-[11px] text-foreground">
                        {localizeDecisionSource(evt.decision_source, isFa)}
                      </span>
                    </td>
                    <td className="px-4 py-2.5 text-muted-foreground">
                      {localizeNetworkMode(evt.effective_network_mode, isFa)}
                    </td>
                    <td className="px-4 py-2.5 text-end">
                      <Button
                        type="button"
                        variant="outline"
                        size="xs"
                        onClick={() => setSelectedEvent(evt)}
                        className="azark-security-inspect"
                      >
                        {isFa ? "بررسی" : "Inspect"}
                      </Button>
                    </td>
                  </tr>
                ))
              ) : (
                <tr>
                  <td colSpan={6} className="p-0">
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
                  </td>
                </tr>
              )}
            </tbody>
          </table>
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
                <AlertTriangle className="h-4 w-4 text-amber-400" />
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
                  <strong className="text-cyan-300">{localizeProfile(pendingProfile, true)}</strong>{" "}
                  هستید. تمام مأموریت‌های سندباکس بعدی تا زمان لغو، صرف‌نظر از درخواست عامل‌ها، از این
                  سیاست تبعیت خواهند کرد.
                </>
              ) : (
                <>
                  You are about to enforce a system-wide network override to{" "}
                  <strong className="uppercase text-cyan-300">{pendingProfile}</strong>. All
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
                <span className="font-bold text-amber-400">
                  {localizeProfile(pendingProfile, isFa)}
                </span>
              </div>
            </div>

            {error && (
              <div className="rounded-lg border border-rose-500/40 bg-rose-950/30 px-3 py-2 text-xs text-rose-300">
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
              <button
                type="button"
                onClick={() => handleApplyOverride(pendingProfile)}
                disabled={isMutating}
                className="cursor-pointer rounded-lg bg-primary px-4 py-1.5 text-xs font-bold text-primary-foreground shadow-lg hover:opacity-90"
              >
                {isMutating
                  ? isFa
                    ? "در حال اعمال سیاست..."
                    : "Applying Policy..."
                  : isFa
                    ? "تأیید و ثبت نهایی"
                    : "Confirm & Commit"}
              </button>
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
              <ShieldCheck className="h-4 w-4 text-emerald-400" />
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
              <button
                type="button"
                onClick={handleClearOverride}
                disabled={isMutating}
                className="cursor-pointer rounded-lg bg-accent-warning px-4 py-1.5 text-xs font-bold text-primary-foreground shadow-lg hover:opacity-90"
              >
                {isMutating
                  ? isFa
                    ? "در حال حذف..."
                    : "Clearing..."
                  : isFa
                    ? "حذف سیاست دستی"
                    : "Clear Override"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Event Inspection Modal */}
      {selectedEvent && (
        <div
          dir={isFa ? "rtl" : "ltr"}
          className="fixed inset-0 z-50 flex items-center justify-center bg-[var(--az-overlay-bg)] p-4 backdrop-blur-sm"
        >
          <div className="w-full max-w-lg space-y-4 rounded-2xl border border-border-subtle bg-surface p-5 font-sans text-xs shadow-2xl">
            <div className="flex items-center justify-between border-b border-border-subtle pb-3">
              <span className="flex items-center gap-2 font-bold text-foreground">
                <Terminal className="h-4 w-4 text-cyan-400" />
                {isFa ? "جزئیات رکورد ممیزی" : "AUDIT EVENT RECORD"}
              </span>
              <button
                type="button"
                onClick={() => setSelectedEvent(null)}
                className="cursor-pointer text-muted-foreground hover:text-foreground"
                aria-label={isFa ? "بستن" : "Close"}
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="space-y-2 text-foreground">
              <div className="flex justify-between gap-3 border-b border-border-subtle pb-1">
                <span className="text-muted-foreground">{isFa ? "شناسه رویداد:" : "Event UUID:"}</span>
                <span dir="ltr" className="truncate font-mono text-foreground">
                  {selectedEvent.event_id}
                </span>
              </div>
              <div className="flex justify-between gap-3 border-b border-border-subtle pb-1">
                <span className="text-muted-foreground">{isFa ? "زمان ثبت:" : "Timestamp:"}</span>
                <span dir="ltr" className="font-mono text-cyan-300">
                  {selectedEvent.timestamp}
                </span>
              </div>
              <div className="flex justify-between gap-3 border-b border-border-subtle pb-1">
                <span className="text-muted-foreground">{isFa ? "شناسه مأموریت:" : "Task ID:"}</span>
                <span dir="ltr" className="font-mono font-bold text-foreground">
                  {selectedEvent.task_id}
                </span>
              </div>
              <div className="flex justify-between gap-3 border-b border-border-subtle pb-1">
                <span className="text-muted-foreground">{isFa ? "شناسه نشست:" : "Session ID:"}</span>
                <span dir="ltr" className="truncate font-mono text-muted-foreground">
                  {selectedEvent.session_id}
                </span>
              </div>
              <div className="flex justify-between gap-3 border-b border-border-subtle pb-1">
                <span className="text-muted-foreground">
                  {isFa ? "پروفایل درخواستی:" : "Requested Profile:"}
                </span>
                <span className="text-muted-foreground">
                  {localizeProfile(selectedEvent.requested_profile, isFa)}
                </span>
              </div>
              <div className="flex justify-between gap-3 border-b border-border-subtle pb-1">
                <span className="text-muted-foreground">
                  {isFa ? "پروفایل مجاز:" : "Authorized Profile:"}
                </span>
                <span className="font-bold text-emerald-400">
                  {localizeProfile(selectedEvent.authorized_profile, isFa)}
                </span>
              </div>
              <div className="flex justify-between gap-3 border-b border-border-subtle pb-1">
                <span className="text-muted-foreground">{isFa ? "منبع تصمیم:" : "Decision Source:"}</span>
                <span className="text-amber-400">
                  {localizeDecisionSource(selectedEvent.decision_source, isFa)}
                </span>
              </div>
              <div className="flex justify-between gap-3 border-b border-border-subtle pb-1">
                <span className="text-muted-foreground">{isFa ? "حالت شبکه:" : "Mode:"}</span>
                <span className="text-foreground">
                  {localizeNetworkMode(selectedEvent.effective_network_mode, isFa)}
                </span>
              </div>
              {selectedEvent.reason && (
                <div className="pt-1">
                  <span className="mb-1 block text-muted-foreground">
                    {isFa ? "دلیل / جزئیات عملیات:" : "Reason / Action Detail:"}
                  </span>
                  <div
                    dir="auto"
                    className="rounded-lg border border-border-subtle bg-canvas p-2.5 text-start font-sans text-foreground"
                  >
                    {selectedEvent.reason}
                  </div>
                </div>
              )}
            </div>

            <div className="flex justify-end pt-2">
              <button
                type="button"
                onClick={() => setSelectedEvent(null)}
                className="cursor-pointer rounded-lg bg-surface-elevated px-4 py-1.5 text-xs text-foreground hover:bg-surface-elevated"
              >
                {isFa ? "بستن" : "Close"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
