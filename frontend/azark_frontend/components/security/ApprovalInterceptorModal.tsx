"use client";

import { toast } from "sonner";
import React, { useEffect, useMemo, useState } from "react";
import {
  ShieldAlert,
  CheckCircle2,
  XCircle,
  Terminal,
  Clock,
  Fingerprint,
  Loader2,
  FileCode,
  Lock,
  X,
} from "lucide-react";
import { PendingApprovalRequest, ApprovalDecisionAction } from "@/types/permissions";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { InlineAlert, StatusBadge } from "@/components/ui/primitives";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { HoldToConfirm } from "@/components/hold-to-confirm";
import { cn } from "@/lib/ui/cn";

interface Props {
  request: PendingApprovalRequest | null;
  onDecision: (requestId: string, decision: ApprovalDecisionAction, reason?: string) => Promise<unknown>;
  onDismiss?: () => void;
  isSubmitting?: boolean;
}

function formatRemaining(ms: number): string {
  if (ms <= 0) return "00:00";
  const totalSeconds = Math.ceil(ms / 1000);
  const mins = Math.floor(totalSeconds / 60);
  const secs = totalSeconds % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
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

/**
 * Lightweight JSX tokenizer for normalized JSON payloads so keys, strings,
 * numbers, and booleans read cleanly without raw HTML injection.
 */
function renderSyntaxJson(value: unknown): React.ReactNode {
  const formatted = JSON.stringify(value ?? {}, null, 2);
  if (!formatted) return null;
  const tokenPattern =
    /("(?:\\u[a-fA-F0-9]{4}|\\[^u]|[^\\"])*"(?:\s*:)?|\b(?:true|false|null)\b|-?\d+(?:\.\d*)?(?:[eE][+-]?\d+)?)/g;
  const nodes: React.ReactNode[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null = tokenPattern.exec(formatted);
  let idx = 0;

  while (match !== null) {
    if (match.index > lastIndex) {
      nodes.push(
        <span key={`p-${idx++}`} className="text-muted-foreground">
          {formatted.slice(lastIndex, match.index)}
        </span>
      );
    }
    const token = match[0];
    let tokenClass = "text-primary";
    if (token.startsWith('"')) {
      tokenClass = token.endsWith(":") ? "font-semibold text-foreground" : "text-primary";
    } else if (token === "true" || token === "false") {
      tokenClass = "font-medium text-accent-secondary";
    } else if (token === "null") {
      tokenClass = "italic text-muted-foreground";
    } else {
      tokenClass = "font-medium text-accent-warning";
    }
    nodes.push(
      <span key={`t-${idx++}`} className={tokenClass}>
        {token}
      </span>
    );
    lastIndex = match.index + token.length;
    match = tokenPattern.exec(formatted);
  }

  if (lastIndex < formatted.length) {
    nodes.push(
      <span key={`p-${idx++}`} className="text-muted-foreground">
        {formatted.slice(lastIndex)}
      </span>
    );
  }

  return nodes;
}

export default function ApprovalInterceptorModal({
  request,
  onDecision,
  onDismiss,
  isSubmitting = false,
}: Props) {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";
  const [reason, setReason] = useState<string>("");
  const [criticalConfirmed, setCriticalConfirmed] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());

  useEffect(() => {
    if (!request) return;
    const timer = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [request]);

  const expiresAt = request?.expires_at;
  const expiryInfo = useMemo(() => {
    if (!expiresAt) {
      return { hasExpiry: false, remainingMs: 0, isExpired: false, label: "--:--" };
    }
    const parsed = Date.parse(expiresAt);
    if (!Number.isFinite(parsed)) {
      return { hasExpiry: false, remainingMs: 0, isExpired: false, label: "--:--" };
    }
    const remainingMs = parsed - nowMs;
    return {
      hasExpiry: true,
      remainingMs,
      isExpired: remainingMs <= 0,
      label: formatRemaining(remainingMs),
    };
  }, [expiresAt, nowMs]);

  const highlightedArguments = useMemo(
    () => renderSyntaxJson(request?.tool_arguments ?? {}),
    [request?.tool_arguments]
  );

  if (!request) return null;

  const isCritical =
    request.risk_level === "CRITICAL" ||
    request.tool_name === "terminal_exec" ||
    request.tool_name === "write_file" ||
    request.tool_name === "bash" ||
    request.tool_name === "opencode_engine";
  const requiresHold = isCritical || request.risk_level === "HIGH";
  const isUrgent = expiryInfo.hasExpiry && !expiryInfo.isExpired && expiryInfo.remainingMs < 60_000;

  const handleAction = async (decision: ApprovalDecisionAction) => {
    if (decision === "approve" && expiryInfo.isExpired) {
      setErrorMsg(
        isFa
          ? "مهلت این درخواست تأیید به پایان رسیده است. عملیات را رد کنید یا مأموریت را برای دریافت مجوز تازه دوباره اجرا کنید."
          : "Approval request has expired. Reject or re-run the task to request a fresh grant."
      );
      return;
    }
    if (decision === "approve" && isCritical && !criticalConfirmed) {
      setErrorMsg(
        isFa
          ? "پیش از تأیید عملیات بحرانی، لطفاً تیک آگاهی و بررسی پارامترها را فعال کنید."
          : "Please acknowledge the critical impact checkbox before approving."
      );
      return;
    }
    setErrorMsg(null);
    try {
      await onDecision(request.request_id, decision, reason);
      toast[decision === "approve" ? "success" : "info"](
        decision === "approve"
          ? isFa ? "مجوز اجرا با موفقیت صادر شد." : "Execution grant authorized."
          : isFa ? "درخواست رد و عملیات متوقف شد." : "Request rejected and aborted."
      );
      setReason("");
      setCriticalConfirmed(false);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : isFa ? "اجرای درخواست ناموفق بود." : "Action failed.";
      toast.error(msg);
      setErrorMsg(msg);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="azark-approval-modal-title"
      dir={isFa ? "rtl" : "ltr"}
      className="fixed inset-0 z-50 flex items-center justify-center bg-[var(--az-overlay-bg)] p-4"
    >
      <style>{`
        @keyframes azark-approval-enter {
          from { opacity: 0; transform: translate3d(0, 10px, 0) scale(0.985); }
          to { opacity: 1; transform: translate3d(0, 0, 0) scale(1); }
        }
        .azark-approval-motion {
          animation: azark-approval-enter 180ms cubic-bezier(0.22, 1, 0.36, 1) both;
        }
        @media (prefers-reduced-motion: reduce) {
          .azark-approval-motion {
            animation: none;
          }
        }
      `}</style>
      <div
        className={cn(
          "azark-edge-mark azark-approval-dialog azark-approval-motion relative flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border bg-surface text-foreground shadow-[var(--az-shadow-dialog)]",
          isCritical ? "border-accent-danger/55" : "border-accent-warning/50"
        )}
      >
        <div
          aria-hidden="true"
          className={cn(
            "h-[3px] w-full shrink-0",
            isCritical ? "bg-accent-danger" : requiresHold ? "bg-accent-warning" : "bg-primary"
          )}
        />

        <div
          className={cn(
            "flex items-start justify-between gap-3 border-b border-border-subtle px-5 py-4 sm:px-6",
            isCritical ? "bg-accent-danger/[0.06]" : "bg-accent-warning/[0.06]"
          )}
        >
          <div className="flex min-w-0 items-start gap-3">
            <div
              className={cn(
                "mt-0.5 shrink-0 rounded-lg border p-2",
                isCritical
                  ? "border-accent-danger/45 bg-accent-danger/10 text-accent-danger"
                  : "border-accent-warning/45 bg-accent-warning/10 text-accent-warning"
              )}
            >
              <ShieldAlert className="h-5 w-5" aria-hidden="true" />
            </div>
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h3
                  id="azark-approval-modal-title"
                  className={cn(
                    "text-sm font-bold tracking-tight sm:text-base",
                    isCritical ? "text-accent-danger" : "text-accent-warning"
                  )}
                >
                  {isFa ? "نیازمند تأیید انسانی مالک (گیت سیاست)" : "HUMAN-IN-THE-LOOP AUTHORIZATION REQUIRED"}
                </h3>
                <StatusBadge
                  tone={isCritical ? "rose" : "amber"}
                  dot
                  className="azark-approval-risk font-semibold tracking-wider"
                >
                  {localizeRiskLevel(request.risk_level, isFa)}
                </StatusBadge>
              </div>
              <p className="mt-1 text-xs leading-relaxed text-ink-secondary">
                {isFa
                  ? "اجرای خودکار در گیت سیاست متوقف شده و منتظر صدور مجوز صریح مالک است."
                  : "Autonomous execution paused at PolicyGate awaiting explicit operator grant."}
              </p>
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            <div
              aria-live="polite"
              className={cn(
                "inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 font-mono text-xs font-bold tabular-nums",
                expiryInfo.isExpired
                  ? "border-accent-danger/50 bg-accent-danger/10 text-accent-danger"
                  : isUrgent
                    ? "border-accent-warning/50 bg-accent-warning/10 text-accent-warning"
                    : "border-border-strong bg-surface text-foreground"
              )}
            >
              <Clock className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              <span dir="ltr">
                {expiryInfo.isExpired ? (isFa ? "منقضی" : "EXPIRED") : expiryInfo.label}
              </span>
            </div>
            {onDismiss && (
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                onClick={onDismiss}
                className="azark-approval-close shrink-0"
                aria-label={isFa ? "بستن پنجره تأییدیه" : "Close approval request"}
              >
                <X className="h-4 w-4" />
              </Button>
            )}
          </div>
        </div>

        <div className="space-y-4 overflow-y-auto overscroll-contain p-5 font-sans text-sm sm:p-6">
          {errorMsg && <InlineAlert message={errorMsg} className="azark-approval-error" />}

          {expiryInfo.isExpired && (
            <InlineAlert
              message={
                isFa
                  ? "زمان اعتبار این درخواست در گیت سیاست به پایان رسیده و تأیید آن به‌صورت امن قفل شده است."
                  : "This approval request has expired on the PolicyGate clock. Approval is locked fail-closed."
              }
              className="azark-approval-expired"
            />
          )}

          <div className="grid grid-cols-1 gap-3 rounded-lg border border-border-subtle bg-canvas p-3.5 text-xs sm:grid-cols-3">
            <div className="min-w-0">
              <span className="mb-1 block font-mono text-[10px] uppercase tracking-wider text-ink-muted">
                {isFa ? "ابزار هدف" : "Target Tool"}
              </span>
              <div dir="ltr" className="flex items-center gap-1.5 font-mono text-xs font-bold text-primary">
                <Terminal className="h-3.5 w-3.5 shrink-0 text-primary" aria-hidden="true" />
                <span className="break-all">{request.tool_name}</span>
              </div>
            </div>
            <div className="min-w-0">
              <span className="mb-1 block font-mono text-[10px] uppercase tracking-wider text-ink-muted">
                {isFa ? "مأموریت مرجع" : "Authoritative Task"}
              </span>
              <div dir="ltr" className="break-all font-mono text-xs text-foreground tabular-nums" title={request.task_id}>
                {request.task_id}
              </div>
            </div>
            <div className="min-w-0">
              <span className="mb-1 block font-mono text-[10px] uppercase tracking-wider text-ink-muted">
                {isFa ? "مهلت باقی‌مانده" : "Request Expires In"}
              </span>
              <div
                className={cn(
                  "flex items-center gap-1.5 font-mono text-xs font-bold tabular-nums",
                  expiryInfo.isExpired
                    ? "text-accent-danger"
                    : isUrgent
                      ? "text-accent-warning"
                      : "text-primary"
                )}
              >
                <Clock className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                <span dir="ltr">
                  {expiryInfo.isExpired ? (isFa ? "منقضی شده" : "EXPIRED") : expiryInfo.label}
                </span>
              </div>
            </div>
          </div>

          {request.tool_name === "atlas_run_experiment" && request.tool_arguments && (
            <div className="grid grid-cols-2 gap-2.5 rounded-lg border border-border-subtle bg-canvas p-3 font-sans text-xs tabular-nums sm:grid-cols-4">
              <div className="min-w-0">
                <span className="block font-mono text-[10px] uppercase text-ink-muted">{isFa ? "مجموعه‌داده" : "DATASET"}</span>
                <span dir="ltr" className="block break-all font-mono text-foreground">
                  {String(request.tool_arguments.dataset_path ?? "--")}
                </span>
              </div>
              <div className="min-w-0">
                <span className="block font-mono text-[10px] uppercase text-ink-muted">{isFa ? "ستون هدف" : "TARGET"}</span>
                <span dir="ltr" className="font-mono font-semibold text-primary">
                  {String(request.tool_arguments.target_column ?? "--")}
                </span>
              </div>
              <div className="min-w-0">
                <span className="block font-mono text-[10px] uppercase text-ink-muted">{isFa ? "موتور اجرا" : "ENGINE"}</span>
                <span dir="ltr" className="font-mono text-foreground">
                  {String(request.tool_arguments.engine_mode ?? "autogluon_cpu")}
                </span>
              </div>
              <div className="min-w-0">
                <span className="block font-mono text-[10px] uppercase text-ink-muted">{isFa ? "محدودیت سندباکس" : "SANDBOX CAP"}</span>
                <span dir="ltr" className="font-mono text-foreground">
                  {String(request.tool_arguments.max_ram_mib ?? 3072)} MiB · {isFa ? "بدون شبکه" : "net:none"}
                </span>
              </div>
            </div>
          )}

          <div className="min-w-0">
            <div className="mb-1.5 flex items-center justify-between gap-2 text-xs text-ink-secondary">
              <span className="flex items-center gap-1.5 font-medium">
                <FileCode className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                {isFa ? "پارامترهای دقیق عملیات" : "Exact Authoritative Arguments"}
              </span>
              <span className="font-mono text-[10px] uppercase tracking-wider text-ink-muted">
                {isFa ? "داده استاندارد JSON" : "Normalized JSON Payload"}
              </span>
            </div>
            <pre
              dir="ltr"
              className="max-h-48 min-w-0 max-w-full select-all overflow-auto overscroll-contain whitespace-pre-wrap break-words rounded-lg border border-border-subtle bg-canvas p-3.5 text-start font-mono text-xs leading-relaxed"
            >
              {highlightedArguments}
            </pre>
          </div>

          <div className="flex flex-col gap-2 rounded-lg border border-primary/35 bg-primary/[0.06] p-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-center gap-2.5 text-xs">
              <div className="grid size-8 shrink-0 place-items-center rounded-md border border-primary/40 bg-surface text-primary">
                <Fingerprint className="h-4 w-4" aria-hidden="true" />
              </div>
              <div className="min-w-0">
                <div className="font-semibold text-foreground">
                  {isFa ? "اثرانگشت رمزنگاری عملیات" : "Action Fingerprint"}
                </div>
                <div className="font-mono text-[10px] text-ink-secondary">
                  {requiresHold
                    ? isFa
                      ? "نیازمند نگه‌داشتن تأیید برای صدور مجوز"
                      : "Hold-to-confirm cryptographic binding"
                    : isFa
                      ? "مهر پیوند مجوز تک‌مصرفه"
                      : "Bound single-use execution hash"}
                </div>
              </div>
            </div>
            <div
              dir="ltr"
              className="max-w-full break-all rounded border border-border-subtle bg-surface px-2.5 py-1 font-mono text-[11px] font-medium text-foreground tabular-nums sm:max-w-[300px] sm:text-end"
              title={request.action_fingerprint}
            >
              {request.action_fingerprint}
            </div>
          </div>

          <div>
            <label htmlFor="azark-approval-note" className="mb-1.5 block text-xs font-medium text-ink-secondary">
              {isFa ? "یادداشت ممیزی مالک (اختیاری)" : "Operator Audit Note (Optional)"}
            </label>
            <Input
              id="azark-approval-note"
              type="text"
              dir="auto"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder={
                isFa
                  ? "مثلاً: مسیر فایل و پارامترها بررسی و برای اجرای محلی تأیید شد..."
                  : "e.g., Verified target path and approved for local execution..."
              }
              className="azark-approval-note"
            />
          </div>

          {isCritical && (
            <label className="flex cursor-pointer items-start gap-2.5 rounded-lg border border-accent-warning/40 bg-accent-warning/10 p-3">
              <input
                type="checkbox"
                checked={criticalConfirmed}
                onChange={(e) => setCriticalConfirmed(e.target.checked)}
                className="mt-0.5 size-4 accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              />
              <span className="text-xs font-medium leading-relaxed text-accent-warning">
                {isFa
                  ? "پارامترهای دقیق بالا را بررسی کرده‌ام و مجوز اجرای این عملیات حساس را صادر می‌کنم."
                  : "I have inspected the exact JSON arguments above and authorize executing this elevated operation."}
              </span>
            </label>
          )}
        </div>

        <div className="azark-approval-footer flex flex-col gap-3 border-t border-border-subtle bg-surface-subtle px-5 py-4 sm:flex-row sm:items-center sm:justify-between sm:px-6">
          <div className="flex items-center gap-2 font-mono text-[11px] text-ink-secondary tabular-nums">
            <Lock className="h-3.5 w-3.5 shrink-0 text-primary" aria-hidden="true" />
            <span>
              {expiryInfo.hasExpiry
                ? expiryInfo.isExpired
                  ? isFa
                    ? "پنجره صدور مجوز منقضی شده (قفل امن)"
                    : "Grant window expired (fail-closed)"
                  : isFa
                    ? `مجوز تک‌مصرفه · اعتبار تا ${expiryInfo.label}`
                    : `Single-use grant · expires in ${expiryInfo.label}`
                : isFa
                  ? "مجوز رمزنگاری‌شده تک‌مصرفه"
                  : "Single-use cryptographic grant"}
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => handleAction("reject")}
              disabled={isSubmitting}
              className="azark-approval-reject min-h-10 transition-colors duration-150"
            >
              <XCircle className="h-3.5 w-3.5" aria-hidden="true" />
              {isFa ? "رد و توقف" : "Reject & Abort"}
            </Button>

            {requiresHold ? (
              <HoldToConfirm
                onConfirm={() => void handleAction("approve")}
                duration={1500}
                resetAfter={1200}
                tone="accent"
                icon={<Fingerprint className="h-4 w-4" aria-hidden="true" />}
                label={isSubmitting
                  ? isFa ? "در حال صدور مجوز..." : "Issuing Grant..."
                  : isFa ? "برای صدور مجوز نگه دارید" : "Hold to authorize"}
                holdingLabel={isFa ? "برای تأیید نگه دارید…" : "Keep holding to authorize…"}
                doneLabel={isFa ? "تأیید ارسال شد" : "Authorization submitted"}
                disabled={
                  isSubmitting ||
                  expiryInfo.isExpired ||
                  (isCritical && !criticalConfirmed)
                }
                className="azark-approval-authorize min-h-10"
              />
            ) : (
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => handleAction("approve")}
                disabled={isSubmitting || expiryInfo.isExpired}
                className="azark-approval-authorize min-h-10 transition-colors duration-150"
              >
                {isSubmitting ? (
                  <>
                    <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                    {isFa ? "در حال صدور مجوز..." : "Issuing Grant..."}
                  </>
                ) : (
                  <>
                    <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                    {isFa ? "تأیید و صدور مجوز" : "Authorize & Issue Grant"}
                  </>
                )}
              </Button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
