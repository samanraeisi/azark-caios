"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Cpu,
  Info,
  Play,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import {
  fetchCognitiveStatus,
  runCognitiveConsolidation,
  type CognitiveConsolidationReport,
  type CognitiveConsolidationStatus,
  type CognitiveEngineStatus,
} from "@/services/cognitiveApi";
import { truncateDigest } from "@/lib/cognitive/normalize";
import { translateGatewayError } from "@/lib/ui/localeDictionary";
import { StatusBadge, SurfaceCard, type StatusTone } from "@/components/ui/primitives";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/ui/cn";

function consolidationTone(status: CognitiveConsolidationStatus): StatusTone {
  switch (status) {
    case "APPLIED":
    case "DRY_RUN_PASS":
      return "emerald";
    case "SKIPPED_INSUFFICIENT_DATA":
    case "ROLLED_BACK":
      return "amber";
    case "DRY_RUN_REJECT":
    case "DENIED_FAIL_CLOSED":
    case "FAILED":
    case "OFFLINE":
      return "rose";
    default:
      return "neutral";
  }
}

function consolidationLabel(status: CognitiveConsolidationStatus, isFa: boolean): string {
  const labels: Record<CognitiveConsolidationStatus, { en: string; fa: string }> = {
    SKIPPED_INSUFFICIENT_DATA: {
      en: "SKIPPED · INSUFFICIENT DATA",
      fa: "ردشده · داده ناکافی",
    },
    DRY_RUN_PASS: { en: "DRY-RUN PASS", fa: "تأیید آزمایشی" },
    DRY_RUN_REJECT: { en: "DRY-RUN REJECT", fa: "رد آزمایشی" },
    APPLIED: { en: "APPLIED", fa: "اعمال‌شده" },
    ROLLED_BACK: { en: "ROLLED BACK", fa: "بازگردانده‌شده" },
    DENIED_FAIL_CLOSED: { en: "DENIED · FAIL-CLOSED", fa: "ردشده · Fail-Closed" },
    OFFLINE: { en: "OFFLINE", fa: "آفلاین" },
    FAILED: { en: "FAILED", fa: "ناموفق" },
    UNKNOWN: { en: "UNKNOWN", fa: "نامشخص" },
  };
  return labels[status][isFa ? "fa" : "en"];
}

function formatFloat(value: number | null, digits = 4): string {
  return value === null || !Number.isFinite(value) ? "—" : value.toFixed(digits);
}

function formatTimestamp(raw: string, locale: string): string {
  if (!raw) return "—";
  const parsed = Date.parse(raw);
  if (Number.isNaN(parsed)) return raw;
  try {
    return new Intl.DateTimeFormat(locale === "fa" ? "fa-IR" : "en-US", {
      dateStyle: "medium",
      timeStyle: "medium",
    }).format(new Date(parsed));
  } catch {
    return raw;
  }
}

function MetricTile({
  label,
  value,
  sublabel,
  tone = "default",
}: {
  label: string;
  value: string;
  sublabel?: string;
  tone?: "default" | "primary" | "warning" | "danger";
}) {
  const valueClass =
    tone === "primary"
      ? "text-primary"
      : tone === "warning"
      ? "text-accent-warning"
      : tone === "danger"
      ? "text-accent-danger"
      : "text-foreground";

  return (
    <div className="min-w-0 rounded-lg border border-border-subtle bg-surface-subtle p-3">
      <div className="truncate font-mono text-[10px] uppercase tracking-wider text-muted-foreground">
        {label}
      </div>
      <div
        dir="ltr"
        className={cn(
          "mt-1 truncate font-mono text-lg font-semibold tabular-nums",
          valueClass
        )}
      >
        {value}
      </div>
      {sublabel && (
        <div className="mt-0.5 truncate text-[11px] text-muted-foreground">{sublabel}</div>
      )}
    </div>
  );
}

function BooleanBadge({
  value,
  trueLabel,
  falseLabel,
  nullLabel,
}: {
  value: boolean | null;
  trueLabel: string;
  falseLabel: string;
  nullLabel: string;
}) {
  if (value === null) return <StatusBadge tone="neutral">{nullLabel}</StatusBadge>;
  return value ? (
    <StatusBadge tone="emerald" dot>
      {trueLabel}
    </StatusBadge>
  ) : (
    <StatusBadge tone="rose" dot>
      {falseLabel}
    </StatusBadge>
  );
}

export default function CognitiveEngineConsole() {
  const { locale, isRtl } = useAzarkLocale();
  const isFa = locale === "fa";

  const [status, setStatus] = useState<CognitiveEngineStatus | null>(null);
  const [lastConsolidation, setLastConsolidation] =
    useState<CognitiveConsolidationReport | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [isRunningDryRun, setIsRunningDryRun] = useState(false);
  const [isRunningApply, setIsRunningApply] = useState(false);
  const [consolidationError, setConsolidationError] = useState<string | null>(null);

  const [applyExpanded, setApplyExpanded] = useState(false);
  const [policyClearanceId, setPolicyClearanceId] = useState("");
  const [applyReason, setApplyReason] = useState("");
  const [applyConfirmed, setApplyConfirmed] = useState(false);

  const loadStatus = useCallback(
    async (isManual = false) => {
      if (isManual) setRefreshing(true);
      else setLoading(true);
      setLoadError(null);

      try {
        const nextStatus = await fetchCognitiveStatus();
        setStatus(nextStatus);
        if (nextStatus.last_consolidation) {
          setLastConsolidation(nextStatus.last_consolidation);
        }
        if (nextStatus.degraded_reason) {
          setLoadError(
            translateGatewayError(nextStatus.degraded_reason, isFa ? "fa" : "en")
          );
        }
      } catch (err) {
        setStatus(null);
        setLoadError(
          translateGatewayError(
            err instanceof Error ? err.message : "Cognitive engine status unavailable.",
            isFa ? "fa" : "en"
          )
        );
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [isFa]
  );

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void loadStatus(false);
    }, 0);
    return () => window.clearTimeout(timer);
  }, [loadStatus]);

  const handleDryRun = useCallback(async () => {
    if (isRunningDryRun || isRunningApply) return;
    setIsRunningDryRun(true);
    setConsolidationError(null);
    try {
      const result = await runCognitiveConsolidation({
        dry_run: true,
        confirm: false,
      });
      if (result.report) setLastConsolidation(result.report);
      if (result.error) {
        setConsolidationError(
          translateGatewayError(result.error, isFa ? "fa" : "en")
        );
      }
    } catch (err) {
      setConsolidationError(
        translateGatewayError(
          err instanceof Error ? err.message : "Dry-run consolidation failed.",
          isFa ? "fa" : "en"
        )
      );
    } finally {
      setIsRunningDryRun(false);
    }
  }, [isFa, isRunningApply, isRunningDryRun]);

  const trimmedClearanceId = policyClearanceId.trim();
  const canApply =
    !isRunningDryRun && !isRunningApply && trimmedClearanceId.length > 0 && applyConfirmed;

  const handleApply = useCallback(async () => {
    if (!canApply) return;
    setIsRunningApply(true);
    setConsolidationError(null);
    try {
      const result = await runCognitiveConsolidation({
        dry_run: false,
        confirm: true,
        policy_clearance_id: trimmedClearanceId,
        reason: applyReason.trim(),
      });
      if (result.report) setLastConsolidation(result.report);
      if (result.error) {
        setConsolidationError(
          translateGatewayError(result.error, isFa ? "fa" : "en")
        );
      } else {
        setApplyConfirmed(false);
      }
    } catch (err) {
      setConsolidationError(
        translateGatewayError(
          err instanceof Error ? err.message : "Consolidation apply failed.",
          isFa ? "fa" : "en"
        )
      );
    } finally {
      setIsRunningApply(false);
    }
  }, [applyReason, canApply, isFa, trimmedClearanceId]);

  const advisory = status?.advisory ?? null;
  const circuitOpen = advisory?.circuit_open === true;
  const isOnline = status?.available === true;
  const runtimeState: "ONLINE" | "OFFLINE" | "CIRCUIT_OPEN" = circuitOpen
    ? "CIRCUIT_OPEN"
    : isOnline
    ? "ONLINE"
    : "OFFLINE";

  const runtimeBadgeTone: StatusTone =
    runtimeState === "ONLINE"
      ? "emerald"
      : runtimeState === "CIRCUIT_OPEN"
      ? "amber"
      : "rose";

  const runtimeBadgeLabel =
    runtimeState === "ONLINE"
      ? isFa
        ? "آنلاین"
        : "ONLINE"
      : runtimeState === "CIRCUIT_OPEN"
      ? isFa
        ? "مدار باز"
        : "CIRCUIT OPEN"
      : isFa
      ? "آفلاین"
      : "OFFLINE";

  const modeTone: StatusTone =
    advisory?.mode === "advisory"
      ? "emerald"
      : advisory?.mode === "shadow"
      ? "cyan"
      : advisory?.mode === "off"
      ? "neutral"
      : "amber";

  const isBusy = isRunningDryRun || isRunningApply;

  return (
    <div
      dir={isRtl ? "rtl" : "ltr"}
      className="flex h-full min-h-0 w-full flex-1 flex-col gap-4 overflow-y-auto bg-canvas p-4 sm:p-5 text-foreground"
    >
      {/* 1. Header & Runtime Identity Strip */}
      <SurfaceCard className="space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex min-w-0 items-start gap-3">
            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-border-strong bg-surface-elevated text-primary">
              <Cpu className="h-5 w-5" aria-hidden="true" />
            </div>
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-base font-semibold tracking-tight text-foreground">
                  {isFa ? "موتور شناختی" : "Cognitive Engine"}
                </h2>
                <StatusBadge tone={runtimeBadgeTone} dot>
                  {runtimeBadgeLabel}
                </StatusBadge>
                <StatusBadge tone="cyan">
                  {status?.read_only_advisory === false
                    ? isFa
                      ? "مشاوره‌ای محدود"
                      : "ADVISORY"
                    : isFa
                    ? "فقط‌خواندنی / مشاوره‌ای"
                    : "READ-ONLY ADVISORY"}
                </StatusBadge>
                <StatusBadge tone="neutral">
                  <span dir="ltr">{status ? `${status.baseline_vram_mb} MiB VRAM` : "0 MiB VRAM"}</span>
                </StatusBadge>
              </div>
              <p className="mt-1 text-xs text-muted-foreground">
                {isFa
                  ? "ناظر زنده azark-cogd، پل مشاوره و کنترل‌گر تثبیت آفلاین ReplayGate بدون داده ساختگی."
                  : "Live azark-cogd runtime identity, advisory bridge telemetry, and fail-closed ReplayGate consolidation controls."}
              </p>
            </div>
          </div>

          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => void loadStatus(true)}
            disabled={loading || refreshing}
            className="min-h-9 shrink-0 gap-1.5"
          >
            <RefreshCw
              className={cn("h-3.5 w-3.5", (loading || refreshing) && "animate-spin")}
              aria-hidden="true"
            />
            {isFa ? "به‌روزرسانی" : "Refresh"}
          </Button>
        </div>

        {(loadError || (!loading && status && !status.available && status.reason)) && (
          <div
            role="status"
            className="flex flex-wrap items-center gap-2 rounded-lg border border-accent-warning/40 bg-accent-warning/10 px-3 py-2 text-xs text-accent-warning"
          >
            <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>
              {isFa
                ? "سرویس شناختی در دسترس نیست یا در حالت کاهش‌یافته است."
                : "Cognitive engine daemon is offline or degraded."}
            </span>
            {loadError ? (
              <span dir="ltr" className="font-mono text-[11px] opacity-90">
                ({loadError})
              </span>
            ) : status?.reason ? (
              <span dir="ltr" className="font-mono text-[11px] opacity-90">
                ({status.reason})
              </span>
            ) : null}
          </div>
        )}

        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6">
          <div className="min-w-0 rounded-lg border border-border-subtle bg-surface-subtle p-2.5">
            <div className="font-mono text-[10px] uppercase text-muted-foreground">
              {isFa ? "نسخه موتور" : "Engine Version"}
            </div>
            <div dir="ltr" className="mt-1 truncate font-mono text-xs font-semibold text-foreground">
              {loading ? "…" : status?.engine_version || "—"}
            </div>
          </div>

          <div className="min-w-0 rounded-lg border border-border-subtle bg-surface-subtle p-2.5">
            <div className="font-mono text-[10px] uppercase text-muted-foreground">
              {isFa ? "نسخه پروتکل" : "Protocol"}
            </div>
            <div dir="ltr" className="mt-1 truncate font-mono text-xs font-semibold text-foreground">
              {loading ? "…" : status?.protocol_version || "—"}
            </div>
          </div>

          <div className="min-w-0 rounded-lg border border-border-subtle bg-surface-subtle p-2.5">
            <div className="font-mono text-[10px] uppercase text-muted-foreground">
              {isFa ? "انتقال" : "Transport"}
            </div>
            <div dir="ltr" className="mt-1 truncate font-mono text-xs font-semibold text-foreground">
              {loading ? "…" : status?.transport || "unknown"}
            </div>
          </div>

          <div className="min-w-0 rounded-lg border border-border-subtle bg-surface-subtle p-2.5">
            <div className="font-mono text-[10px] uppercase text-muted-foreground">
              {isFa ? "نسخه گراف" : "Graph Version"}
            </div>
            <div
              dir="ltr"
              className="mt-1 truncate font-mono text-xs font-semibold tabular-nums text-foreground"
            >
              {loading
                ? "…"
                : status?.graph_version !== null && status?.graph_version !== undefined
                ? `v${status.graph_version}`
                : "—"}
            </div>
          </div>

          <div className="min-w-0 rounded-lg border border-border-subtle bg-surface-subtle p-2.5">
            <div className="font-mono text-[10px] uppercase text-muted-foreground">
              {isFa ? "نشست‌های فعال" : "Active Sessions"}
            </div>
            <div
              dir="ltr"
              className="mt-1 truncate font-mono text-xs font-semibold tabular-nums text-foreground"
            >
              {loading
                ? "…"
                : status?.active_sessions !== null && status?.active_sessions !== undefined
                ? String(status.active_sessions)
                : "—"}
            </div>
          </div>

          <div className="min-w-0 rounded-lg border border-border-subtle bg-surface-subtle p-2.5">
            <div className="font-mono text-[10px] uppercase text-muted-foreground">
              {isFa ? "نقطه اتصال" : "Endpoint"}
            </div>
            <div
              dir="ltr"
              title={status?.endpoint || undefined}
              className="mt-1 truncate font-mono text-xs font-semibold text-foreground"
            >
              {loading ? "…" : status?.endpoint || "—"}
            </div>
          </div>
        </div>

        {status?.graph_digest && (
          <div className="flex flex-wrap items-center gap-2 font-mono text-[11px] text-muted-foreground">
            <span>{isFa ? "چکیده گراف:" : "Graph digest:"}</span>
            <code
              dir="ltr"
              title={status.graph_digest}
              className="rounded border border-border-subtle bg-surface-elevated px-2 py-0.5 text-foreground"
            >
              {truncateDigest(status.graph_digest, 12, 8)}
            </code>
          </div>
        )}
      </SurfaceCard>

      {/* 2. Advisory Bridge Telemetry */}
      <SurfaceCard className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle pb-3">
          <div>
            <h3 className="text-sm font-semibold text-foreground">
              {isFa ? "تله‌متری پل مشاوره" : "Advisory Bridge Telemetry"}
            </h3>
            <p className="mt-0.5 text-xs text-muted-foreground">
              {isFa
                ? "آمار زنده از مشورت‌ها، تغییر رتبه مشاوره‌ای، خطاها و ثبت نتایج تأییدشده."
                : "Live counters for consultations, bounded reranks, fail-closed rejections, and fallbacks."}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge tone={modeTone}>
              {isFa ? "حالت:" : "MODE:"}{" "}
              <span dir="ltr" className="uppercase">
                {advisory ? advisory.mode : isFa ? "نامشخص" : "UNKNOWN"}
              </span>
            </StatusBadge>
            <StatusBadge tone={circuitOpen ? "amber" : advisory ? "emerald" : "neutral"} dot>
              {circuitOpen
                ? isFa
                  ? "مدار باز"
                  : "CIRCUIT OPEN"
                : advisory
                ? isFa
                  ? "مدار بسته"
                  : "CIRCUIT CLOSED"
                : isFa
                ? "بدون داده"
                : "NO DATA"}
            </StatusBadge>
          </div>
        </div>

        {advisory?.mode === "shadow" && (
          <div className="flex items-start gap-2 rounded-lg border border-accent-secondary/35 bg-accent-secondary/10 px-3 py-2 text-xs text-foreground">
            <Info className="mt-0.5 h-4 w-4 shrink-0 text-accent-secondary" aria-hidden="true" />
            <span>
              {isFa
                ? "حالت سایه (Shadow) فعال است: موتور شناختی فقط پیشنهادها را مشاهده و مقایسه می‌کند و هیچ تغییری در ترتیب مسیریابی یا مجوزها ایجاد نمی‌کند."
                : "Shadow mode is active: the engine observes and measures agreement without modifying routing order, skill selection, or PolicyGate decisions."}
            </span>
          </div>
        )}

        {!advisory ? (
          <div className="rounded-lg border border-dashed border-border-strong bg-surface-subtle p-4 text-center text-xs text-muted-foreground">
            {isFa
              ? "داده تله‌متری پل مشاوره هنوز در دسترس نیست."
              : "Advisory bridge telemetry is unavailable while the backend or daemon is unreachable."}
          </div>
        ) : (
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
            <MetricTile
              label={isFa ? "کل مشورت‌ها" : "Consultations Total"}
              value={String(advisory.consultations_total)}
            />
            <MetricTile
              label={isFa ? "توافق سایه" : "Shadow Agreements"}
              value={String(advisory.shadow_agreements)}
              sublabel={
                advisory.shadow_agreement_pct !== null
                  ? `${advisory.shadow_agreement_pct.toFixed(1)}% ${
                      isFa ? "توافق" : "agreement"
                    }`
                  : undefined
              }
              tone={advisory.shadow_agreements > 0 ? "primary" : "default"}
            />
            <MetricTile
              label={isFa ? "بازرتبه‌بندی مشاوره‌ای" : "Advisory Reranks"}
              value={String(advisory.advisory_reranks)}
            />
            <MetricTile
              label={isFa ? "بازگشت‌های ایمن" : "Fallbacks Total"}
              value={String(advisory.fallbacks_total)}
              tone={advisory.fallbacks_total > 0 ? "warning" : "default"}
            />
            <MetricTile
              label={isFa ? "نتایج ثبت‌شده" : "Outcomes Committed"}
              value={String(advisory.outcomes_committed)}
              tone={advisory.outcomes_committed > 0 ? "primary" : "default"}
            />
            <MetricTile
              label={isFa ? "رد Fail-Closed" : "Rejected (Fail-Closed)"}
              value={String(advisory.outcomes_rejected_fail_closed)}
              tone={advisory.outcomes_rejected_fail_closed > 0 ? "warning" : "default"}
            />
            <MetricTile
              label={isFa ? "میانگین زمان مشورت" : "Avg Consult Latency"}
              value={`${advisory.avg_consult_ms.toFixed(2)} ms`}
            />
            <MetricTile
              label={isFa ? "وضعیت مدارشکن" : "Circuit Breaker"}
              value={advisory.circuit_open ? (isFa ? "باز" : "OPEN") : isFa ? "بسته" : "CLOSED"}
              tone={advisory.circuit_open ? "warning" : "primary"}
            />
          </div>
        )}
      </SurfaceCard>

      {/* 3. Offline Consolidation & ReplayGate Control Panel */}
      <SurfaceCard className="space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3 border-b border-border-subtle pb-3">
          <div>
            <h3 className="text-sm font-semibold text-foreground">
              {isFa
                ? "تثبیت آفلاین و دروازه بازپخش (ReplayGate)"
                : "Offline Consolidation & ReplayGate"}
            </h3>
            <p className="mt-0.5 text-xs text-muted-foreground">
              {isFa
                ? "اجرای آزمایشی (Dry-Run) پیش‌فرض ایمن است و هیچ تغییری در گراف ذخیره نمی‌کند."
                : "Dry-run simulation is the safe default and never mutates the persisted graph."}
            </p>
          </div>
          <Button
            type="button"
            onClick={() => void handleDryRun()}
            disabled={isBusy}
            className="min-h-9 shrink-0 gap-1.5"
          >
            <Play className="h-3.5 w-3.5" aria-hidden="true" />
            {isRunningDryRun
              ? isFa
                ? "در حال اجرای آزمایشی…"
                : "Running Dry-Run…"
              : isFa
              ? "اجرای آزمایشی تثبیت (Dry-Run)"
              : "Run Dry-Run Consolidation"}
          </Button>
        </div>

        {/* Collapsible explicit Apply section */}
        <div className="rounded-lg border border-border-strong bg-surface-subtle">
          <button
            type="button"
            aria-expanded={applyExpanded}
            onClick={() => setApplyExpanded((prev) => !prev)}
            className="flex w-full items-center justify-between gap-2 px-3.5 py-2.5 text-start text-xs font-semibold text-foreground hover:bg-surface-elevated rounded-lg transition-colors cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
          >
            <span className="flex items-center gap-2">
              <ShieldAlert className="h-4 w-4 text-accent-warning" aria-hidden="true" />
              {isFa
                ? "اعمال واقعی تثبیت (dry_run: false — نیازمند مجوز)"
                : "Guarded Live Apply (dry_run: false — requires clearance)"}
            </span>
            {applyExpanded ? (
              <ChevronUp className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
            ) : (
              <ChevronDown className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
            )}
          </button>

          {applyExpanded && (
            <div className="space-y-3 border-t border-border-subtle px-3.5 py-3">
              <p className="text-[11px] leading-relaxed text-muted-foreground">
                {isFa
                  ? "اعمال واقعی فقط با کلید ADMIN سمت سرور، شناسه مجوز سیاست غیرخالی (policy_clearance_id) و تأیید صریح امکان‌پذیر است."
                  : "Live consolidation apply enforces server-side ADMIN tier, CSRF validation, a non-empty policy_clearance_id, and explicit confirmation."}
              </p>

              <div className="grid gap-3 sm:grid-cols-2">
                <label className="block text-xs font-medium text-foreground">
                  <span>
                    {isFa ? "شناسه مجوز سیاست" : "Policy Clearance ID"}{" "}
                    <span className="text-accent-danger">*</span>
                  </span>
                  <input
                    type="text"
                    value={policyClearanceId}
                    onChange={(e) => setPolicyClearanceId(e.target.value)}
                    maxLength={256}
                    dir="ltr"
                    placeholder="clr-..."
                    className="mt-1 min-h-9 w-full rounded-md border border-border-strong bg-background px-3 font-mono text-xs text-foreground placeholder:text-muted-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                  />
                </label>

                <label className="block text-xs font-medium text-foreground">
                  {isFa ? "دلیل (اختیاری)" : "Reason (optional)"}
                  <input
                    type="text"
                    value={applyReason}
                    onChange={(e) => setApplyReason(e.target.value)}
                    maxLength={512}
                    placeholder={isFa ? "ثبت علت تثبیت..." : "Audit note for consolidation..."}
                    className="mt-1 min-h-9 w-full rounded-md border border-border-strong bg-background px-3 text-xs text-foreground placeholder:text-muted-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                  />
                </label>
              </div>

              <label className="flex items-start gap-2 text-xs text-foreground cursor-pointer">
                <input
                  type="checkbox"
                  checked={applyConfirmed}
                  onChange={(e) => setApplyConfirmed(e.target.checked)}
                  className="mt-0.5 h-4 w-4 accent-primary"
                />
                <span>
                  {isFa
                    ? "تأیید می‌کنم که می‌خواهم تثبیت واقعی (dry_run=false) را روی گراف شناختی اجرا کنم."
                    : "I explicitly confirm executing live consolidation (dry_run=false) against the cognitive graph."}
                </span>
              </label>

              <div className="flex flex-wrap items-center justify-end gap-2">
                <Button
                  type="button"
                  variant="destructive"
                  size="sm"
                  disabled={!canApply}
                  onClick={() => void handleApply()}
                  className="min-h-9 gap-1.5"
                >
                  <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
                  {isRunningApply
                    ? isFa
                      ? "در حال اعمال…"
                      : "Applying…"
                    : isFa
                    ? "اعمال واقعی تثبیت"
                    : "Apply Live Consolidation"}
                </Button>
              </div>
            </div>
          )}
        </div>

        {consolidationError && (
          <div
            role="alert"
            className="flex items-start gap-2 rounded-lg border border-accent-danger/40 bg-accent-danger/10 px-3 py-2 text-xs text-accent-danger"
          >
            <XCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{consolidationError}</span>
          </div>
        )}

        {/* Honest Last Consolidation Report */}
        <div className="space-y-3 rounded-lg border border-border-subtle bg-surface-subtle p-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono text-xs font-semibold uppercase text-foreground">
                {isFa ? "آخرین گزارش تثبیت" : "Last Consolidation Report"}
              </span>
              {lastConsolidation && (
                <StatusBadge tone={consolidationTone(lastConsolidation.status)} dot>
                  {consolidationLabel(lastConsolidation.status, isFa)}
                </StatusBadge>
              )}
              {lastConsolidation && (
                <StatusBadge tone={lastConsolidation.dry_run ? "cyan" : "amber"}>
                  {lastConsolidation.dry_run
                    ? isFa
                      ? "آزمایشی"
                      : "DRY-RUN"
                    : isFa
                    ? "اعمال واقعی"
                    : "LIVE"}
                </StatusBadge>
              )}
            </div>
            {lastConsolidation?.recorded_at && (
              <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
                {formatTimestamp(lastConsolidation.recorded_at, locale)}
              </span>
            )}
          </div>

          {!lastConsolidation ? (
            <p className="text-xs text-muted-foreground">
              {isFa
                ? "هنوز هیچ گزارشی از تثبیت ثبت نشده است."
                : "No consolidation report recorded yet."}
            </p>
          ) : (
            <div className="space-y-3">
              <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6">
                <MetricTile
                  label={isFa ? "نسخه گراف" : "Version Transition"}
                  value={
                    lastConsolidation.version_before !== null ||
                    lastConsolidation.version_after !== null
                      ? `v${lastConsolidation.version_before ?? "?"} → v${
                          lastConsolidation.version_after ?? "?"
                        }`
                      : "—"
                  }
                />
                <MetricTile
                  label={isFa ? "رسیدهای بررسی‌شده" : "Receipts Analyzed"}
                  value={String(lastConsolidation.receipts_analyzed)}
                />
                <MetricTile
                  label={isFa ? "یال‌های هرس‌شده" : "Pruned Edges"}
                  value={String(lastConsolidation.pruned_edges)}
                />
                <MetricTile
                  label={isFa ? "یال‌های پایدارشده" : "Stabilized Edges"}
                  value={String(lastConsolidation.stabilized_edges)}
                />
                <MetricTile
                  label={isFa ? "امتیاز پایه / کاندید" : "Baseline / Candidate"}
                  value={`${formatFloat(lastConsolidation.baseline_score, 3)} / ${formatFloat(
                    lastConsolidation.candidate_score,
                    3
                  )}`}
                />
                <MetricTile
                  label={isFa ? "دلتای افت" : "Regression Delta"}
                  value={formatFloat(lastConsolidation.regression_delta, 4)}
                  tone={
                    lastConsolidation.regression_delta !== null &&
                    lastConsolidation.regression_delta > 0
                      ? "danger"
                      : "default"
                  }
                />
              </div>

              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="inline-flex items-center gap-1.5 text-muted-foreground">
                  {isFa ? "اعمال‌شده:" : "Applied:"}
                  <BooleanBadge
                    value={lastConsolidation.applied}
                    trueLabel={isFa ? "بله" : "YES"}
                    falseLabel={isFa ? "خیر" : "NO"}
                    nullLabel="—"
                  />
                </span>
                <span className="inline-flex items-center gap-1.5 text-muted-foreground">
                  {isFa ? "ثابت‌های ساختاری:" : "Structural Invariants:"}
                  <BooleanBadge
                    value={lastConsolidation.structural_invariants_ok}
                    trueLabel={isFa ? "تأیید" : "OK"}
                    falseLabel={isFa ? "ناموفق" : "FAIL"}
                    nullLabel="—"
                  />
                </span>
                <span className="inline-flex items-center gap-1.5 text-muted-foreground">
                  {isFa ? "تأیید بازگشت:" : "Rollback Verified:"}
                  <BooleanBadge
                    value={lastConsolidation.rollback_verified}
                    trueLabel={isFa ? "تأیید" : "VERIFIED"}
                    falseLabel={isFa ? "خیر" : "NO"}
                    nullLabel="—"
                  />
                </span>
                <span className="inline-flex items-center gap-1.5 font-mono text-[11px] text-muted-foreground tabular-nums">
                  {isFa ? "تأخیر:" : "Latency:"}{" "}
                  <strong className="text-foreground">
                    {lastConsolidation.latency_ms.toFixed(2)} ms
                  </strong>
                </span>
                {lastConsolidation.source && (
                  <span className="inline-flex items-center gap-1.5 font-mono text-[11px] text-muted-foreground">
                    {isFa ? "منبع:" : "Source:"}{" "}
                    <strong dir="ltr" className="text-foreground">
                      {lastConsolidation.source}
                    </strong>
                  </span>
                )}
              </div>

              {lastConsolidation.rejection_reason && (
                <div className="flex items-start gap-2 rounded-md border border-accent-warning/40 bg-accent-warning/10 px-3 py-2 text-xs text-accent-warning">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                  <span dir="auto">{lastConsolidation.rejection_reason}</span>
                </div>
              )}

              {(lastConsolidation.pre_state_digest_hex ||
                lastConsolidation.post_state_digest_hex ||
                lastConsolidation.policy_clearance_id) && (
                <dl className="grid gap-2 text-[11px] sm:grid-cols-3">
                  <div className="rounded border border-border-subtle bg-surface px-2.5 py-1.5">
                    <dt className="font-mono uppercase text-muted-foreground">
                      {isFa ? "چکیده پیش از تثبیت" : "Pre-State Digest"}
                    </dt>
                    <dd
                      dir="ltr"
                      title={lastConsolidation.pre_state_digest_hex || undefined}
                      className="mt-0.5 truncate font-mono text-foreground"
                    >
                      {truncateDigest(lastConsolidation.pre_state_digest_hex)}
                    </dd>
                  </div>
                  <div className="rounded border border-border-subtle bg-surface px-2.5 py-1.5">
                    <dt className="font-mono uppercase text-muted-foreground">
                      {isFa ? "چکیده پس از تثبیت" : "Post-State Digest"}
                    </dt>
                    <dd
                      dir="ltr"
                      title={lastConsolidation.post_state_digest_hex || undefined}
                      className="mt-0.5 truncate font-mono text-foreground"
                    >
                      {truncateDigest(lastConsolidation.post_state_digest_hex)}
                    </dd>
                  </div>
                  <div className="rounded border border-border-subtle bg-surface px-2.5 py-1.5">
                    <dt className="font-mono uppercase text-muted-foreground">
                      {isFa ? "شناسه مجوز سیاست" : "Policy Clearance"}
                    </dt>
                    <dd dir="ltr" className="mt-0.5 truncate font-mono text-foreground">
                      {lastConsolidation.policy_clearance_id || "—"}
                    </dd>
                  </div>
                </dl>
              )}

              {lastConsolidation.receipt && (
                <div className="rounded border border-border-subtle bg-surface px-3 py-2 text-[11px]">
                  <div className="flex items-center gap-1.5 font-mono uppercase text-muted-foreground">
                    <CheckCircle2 className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                    <span>{isFa ? "رسید تثبیت" : "Consolidation Receipt"}</span>
                  </div>
                  <pre
                    dir="ltr"
                    className="mt-1.5 max-h-40 overflow-auto rounded bg-surface-elevated p-2 font-mono text-[10px] text-foreground"
                  >
                    {JSON.stringify(lastConsolidation.receipt, null, 2)}
                  </pre>
                </div>
              )}
            </div>
          )}
        </div>
      </SurfaceCard>
    </div>
  );
}
