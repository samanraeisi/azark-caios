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
  X,
} from "lucide-react";
import { PendingApprovalRequest, ApprovalDecisionAction } from "@/types/permissions";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { InlineAlert, StatusBadge } from "@/components/ui/primitives";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { HoldToConfirm } from "@/components/hold-to-confirm";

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

  if (!request) return null;

  const isCritical =
    request.risk_level === "CRITICAL" ||
    request.tool_name === "terminal_exec" ||
    request.tool_name === "write_file" ||
    request.tool_name === "bash" ||
    request.tool_name === "opencode_engine";
  const requiresHold = isCritical || request.risk_level === "HIGH";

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
      className="fixed inset-0 z-50 flex items-center justify-center bg-canvas/85 p-4 transition-opacity duration-150"
    >
      <div className="azark-edge-mark azark-approval-dialog relative flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-amber-accent/35 bg-surface text-foreground shadow-2xl">
        <div className="flex items-center justify-between border-b border-accent-warning/30 bg-accent-warning/5 px-6 py-4">
          <div className="flex items-center gap-3">
            <div className="rounded-sm border border-accent-warning/40 bg-accent-warning/10 p-2 text-accent-warning">
              <ShieldAlert className="h-5 w-5" />
            </div>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h3
                  id="azark-approval-modal-title"
                  className="text-base font-bold tracking-wide text-accent-warning"
                >
                  {isFa ? "نیازمند تأیید انسانی مالک (گیت سیاست)" : "HUMAN-IN-THE-LOOP AUTHORIZATION REQUIRED"}
                </h3>
                <StatusBadge tone={isCritical ? "rose" : "amber"} className="azark-approval-risk">
                  {localizeRiskLevel(request.risk_level, isFa)}
                </StatusBadge>
              </div>
              <p className="mt-0.5 text-xs text-ink-secondary">
                {isFa
                  ? "اجرای خودکار در گیت سیاست متوقف شده و منتظر صدور مجوز صریح مالک است."
                  : "Autonomous execution paused at PolicyGate awaiting explicit operator grant."}
              </p>
            </div>
          </div>
          {onDismiss && (
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              onClick={onDismiss}
              className="azark-approval-close"
              aria-label={isFa ? "بستن پنجره تأییدیه" : "Close approval request"}
            >
              <X className="h-4 w-4" />
            </Button>
          )}
        </div>

        <div className="space-y-4 overflow-y-auto p-6 font-sans text-sm">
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

          <div className="grid grid-cols-1 gap-3 border border-border-subtle bg-canvas p-3.5 text-xs sm:grid-cols-3">
            <div>
              <span className="mb-1 block text-ink-muted">{isFa ? "ابزار هدف" : "Target Tool"}</span>
              <div dir="ltr" className="flex items-center gap-1.5 font-mono font-bold text-primary">
                <Terminal className="h-3.5 w-3.5 shrink-0 text-primary" />
                <span className="truncate">{request.tool_name}</span>
              </div>
            </div>
            <div>
              <span className="mb-1 block text-ink-muted">{isFa ? "مأموریت مرجع" : "Authoritative Task"}</span>
              <div dir="ltr" className="truncate font-mono text-foreground tabular-nums" title={request.task_id}>
                {request.task_id}
              </div>
            </div>
            <div>
              <span className="mb-1 block text-ink-muted">{isFa ? "مهلت باقی‌مانده" : "Request Expires In"}</span>
              <div
                className={`flex items-center gap-1.5 font-mono font-semibold tabular-nums ${
                  expiryInfo.isExpired
                    ? "text-accent-danger"
                    : expiryInfo.remainingMs < 60_000
                      ? "text-accent-warning"
                      : "text-primary"
                }`}
              >
                <Clock className="h-3.5 w-3.5 shrink-0" />
                <span dir="ltr">
                  {expiryInfo.isExpired ? (isFa ? "منقضی شده" : "EXPIRED") : expiryInfo.label}
                </span>
              </div>
            </div>
          </div>

          {request.tool_name === "atlas_run_experiment" && request.tool_arguments && (
            <div className="grid grid-cols-2 gap-2 border border-border-subtle bg-canvas p-3 font-sans text-xs sm:grid-cols-4 tabular-nums">
              <div>
                <span className="block text-[10px] text-ink-secondary">{isFa ? "مجموعه‌داده" : "DATASET"}</span>
                <span dir="ltr" className="block truncate font-mono text-foreground">
                  {String(request.tool_arguments.dataset_path ?? "--")}
                </span>
              </div>
              <div>
                <span className="block text-[10px] text-ink-secondary">{isFa ? "ستون هدف" : "TARGET"}</span>
                <span dir="ltr" className="font-mono font-semibold text-primary">
                  {String(request.tool_arguments.target_column ?? "--")}
                </span>
              </div>
              <div>
                <span className="block text-[10px] text-ink-secondary">{isFa ? "موتور اجرا" : "ENGINE"}</span>
                <span dir="ltr" className="font-mono text-foreground">
                  {String(request.tool_arguments.engine_mode ?? "autogluon_cpu")}
                </span>
              </div>
              <div>
                <span className="block text-[10px] text-ink-secondary">{isFa ? "محدودیت سندباکس" : "SANDBOX CAP"}</span>
                <span dir="ltr" className="font-mono text-foreground">
                  {String(request.tool_arguments.max_ram_mib ?? 3072)} MiB · {isFa ? "بدون شبکه" : "net:none"}
                </span>
              </div>
            </div>
          )}

          <div>
            <div className="mb-1.5 flex items-center justify-between text-xs text-ink-secondary">
              <span className="flex items-center gap-1">
                <FileCode className="h-3.5 w-3.5 text-ink-secondary" />
                {isFa ? "پارامترهای دقیق عملیات" : "Exact Authoritative Arguments"}
              </span>
              <span className="font-sans text-[10px] text-ink-muted">
                {isFa ? "داده استاندارد درخواست" : "Normalized JSON Payload"}
              </span>
            </div>
            <pre
              dir="ltr"
              className="max-h-40 select-all overflow-x-auto border border-border-subtle bg-canvas p-3 text-left font-mono text-xs text-primary/90"
            >
              {JSON.stringify(request.tool_arguments ?? {}, null, 2)}
            </pre>
          </div>

          <div className="flex items-center justify-between gap-3 border border-border-subtle bg-canvas p-3 text-[11px]">
            <div className="flex items-center gap-2 text-ink-secondary">
              <Fingerprint className="h-4 w-4 shrink-0 text-primary" />
              <span>{isFa ? "اثرانگشت رمزنگاری عملیات" : "Action Fingerprint"}</span>
            </div>
            <div
              dir="ltr"
              className="max-w-[280px] truncate font-mono text-foreground tabular-nums"
              title={request.action_fingerprint}
            >
              {request.action_fingerprint}
            </div>
          </div>

          <div>
            <label htmlFor="azark-approval-note" className="mb-1 block text-xs text-ink-secondary">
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
            <label className="flex cursor-pointer items-start gap-2.5 border border-accent-warning/30 bg-accent-warning/10 p-3">
              <input
                type="checkbox"
                checked={criticalConfirmed}
                onChange={(e) => setCriticalConfirmed(e.target.checked)}
                className="mt-0.5 border-accent-warning/50 bg-canvas text-accent-warning focus:ring-0"
              />
              <span className="text-xs leading-relaxed text-accent-warning">
                {isFa
                  ? "پارامترهای دقیق بالا را بررسی کرده‌ام و مجوز اجرای این عملیات حساس را صادر می‌کنم."
                  : "I have inspected the exact JSON arguments above and authorize executing this elevated operation."}
              </span>
            </label>
          )}
        </div>

        <div className="azark-approval-footer flex flex-col gap-3 border-t border-border-subtle bg-canvas px-4 py-4 sm:flex-row sm:items-center sm:justify-between sm:px-6">
          <div className="flex items-center gap-1.5 font-sans text-[11px] text-ink-secondary tabular-nums">
            <Clock className="h-3.5 w-3.5 shrink-0" />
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

          <div className="flex items-center gap-2.5">
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => handleAction("reject")}
              disabled={isSubmitting}
              className="azark-approval-reject transition-colors duration-150"
            >
              <XCircle className="h-3.5 w-3.5" />
              {isFa ? "رد و توقف" : "Reject & Abort"}
            </Button>

            {requiresHold ? (
              <HoldToConfirm
                onConfirm={() => void handleAction("approve")}
                duration={1500}
                resetAfter={1200}
                tone="accent"
                icon={<CheckCircle2 className="h-4 w-4" aria-hidden="true" />}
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
                className="azark-approval-authorize"
              />
            ) : (
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => handleAction("approve")}
                disabled={isSubmitting || expiryInfo.isExpired}
                className="azark-approval-authorize transition-colors duration-150"
              >
                {isSubmitting ? (
                  <>
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    {isFa ? "در حال صدور مجوز..." : "Issuing Grant..."}
                  </>
                ) : (
                  <>
                    <CheckCircle2 className="h-3.5 w-3.5" />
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
