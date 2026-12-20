"use client";

import { toast } from "sonner";
import React, { memo, useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  Check,
  ChevronDown,
  ChevronRight,
  FileDiff,
  Key,
  Lock,
  Loader2,
  Play,
  RefreshCcw,
  ShieldAlert,
  Terminal,
  X,
} from "lucide-react";
import type { ApprovalDecisionPayload } from "@/types/permissions";
import type { OperatorTaskRecord, ValidatedActionStep } from "@/services/operatorApi";
import { submitApprovalDecision } from "@/services/permissionsApi";
import { bffFetch } from "@/lib/bff/clientFetch";
import {
  buildStepUpPayload,
  classifyRiskTier,
  isWebAuthnSupported,
  requestWebAuthnAssertion,
  tierConfig,
  type RiskTier,
  type StepUpPayload,
} from "@/lib/webauthn";
import { cn } from "@/lib/ui/cn";
import { HoldToConfirm } from "@/components/hold-to-confirm";

interface ApprovalActionCardProps {
  task: OperatorTaskRecord;
  disabled?: boolean;
  onResumeTask: (taskId: string) => Promise<void>;
  onCancelTask: (taskId: string) => Promise<void>;
}

interface SecurityChallenge {
  challenge_id: string;
  challenge: string;
  action_fingerprint: string;
  short_fingerprint: string;
  expires_in_seconds: number;
  allowed_methods: string[];
  typed_prompt: string;
}

interface StepWithTier extends ValidatedActionStep {
  risk_tier?: RiskTier | null;
  requires_step_up?: boolean;
  action_fingerprint?: string;
}

function extractDiffText(args: Record<string, unknown> | undefined): string | null {
  if (!args) return null;
  for (const key of ["patch", "diff", "unified_diff", "patch_text"]) {
    const val = args[key];
    if (typeof val === "string" && val.trim().length > 0) {
      return val;
    }
  }
  return null;
}

const InlineDiffPreview = memo(function InlineDiffPreview({ diff }: { diff: string }) {
  const lines = useMemo(() => diff.split("\n").slice(0, 80), [diff]);
  return (
    <pre
      dir="ltr"
      className="max-h-52 overflow-auto rounded-lg border border-border-subtle bg-canvas p-2.5 font-mono text-[11px] leading-5"
    >
      {lines.map((line, idx) => {
        const isAdd = line.startsWith("+") && !line.startsWith("+++");
        const isDel = line.startsWith("-") && !line.startsWith("---");
        const isHunk = line.startsWith("@@");
        return (
          <div
            key={idx}
            className={cn(
              "px-1.5",
              isAdd && "bg-primary/10 text-primary",
              isDel && "bg-accent-danger/10 text-accent-danger",
              isHunk && "text-primary",
              !isAdd && !isDel && !isHunk && "text-ink-secondary"
            )}
          >
            {line || " "}
          </div>
        );
      })}
    </pre>
  );
});

const ApprovalActionCard = memo(function ApprovalActionCard({
  task,
  disabled = false,
  onResumeTask,
  onCancelTask,
}: ApprovalActionCardProps) {
  const [submitting, setSubmitting] = useState<"approve" | "reject" | null>(null);
  const [resolvedState, setResolvedState] = useState<"approved" | "rejected" | null>(null);
  const [showPayload, setShowPayload] = useState<boolean>(true);
  const [feedback, setFeedback] = useState<{ tone: "success" | "error"; text: string } | null>(null);

  const [challenge, setChallenge] = useState<SecurityChallenge | null>(null);
  const [stepUpMethod, setStepUpMethod] = useState<"webauthn" | "totp_typed" | null>(null);
  const [totpCode, setTotpCode] = useState("");
  const [typedConfirmation, setTypedConfirmation] = useState("");
  const [stepUpError, setStepUpError] = useState<string | null>(null);
  const [stepUpInfo, setStepUpInfo] = useState<string | null>(null);

  const step = task.pending_step;
  const requestId = task.pending_approval_id;
  const stepExtras = (step ?? {}) as StepWithTier;
  const rawTier = classifyRiskTier(stepExtras);
  const stepUpRequested = Boolean(stepExtras.requires_step_up);
  const isTier4 = rawTier === 4;
  const tier: RiskTier = isTier4 ? 4 : (rawTier === 3 || stepUpRequested ? 3 : 2);
  const config = tierConfig(tier);

  const argsRecord = step?.arguments as Record<string, unknown> | undefined;
  const diffText = useMemo(() => extractDiffText(argsRecord), [argsRecord]);
  const hasArgs = Boolean(argsRecord && Object.keys(argsRecord).length > 0);
  const actionFingerprint = stepExtras.action_fingerprint ?? challenge?.action_fingerprint ?? "";

  const handleDecision = async (decision: "approve" | "reject") => {
    if (submitting || disabled) return;
    setSubmitting(decision);
    setFeedback(null);

    try {
      if (requestId) {
        await submitApprovalDecision({
          request_id: requestId,
          decision,
          reason:
            decision === "approve"
              ? "Approved inline by owner in Command Center"
              : "Rejected inline by owner in Command Center",
        });
      }

      if (decision === "approve") {
        setResolvedState("approved");
        const okMsg = "Grant issued. Resuming execution...";
        toast.success(okMsg);
        setFeedback({ tone: "success", text: okMsg });
        await onResumeTask(task.task_id);
      } else {
        setResolvedState("rejected");
        const rejMsg = "Operation rejected by owner.";
        toast.info(rejMsg);
        setFeedback({ tone: "error", text: rejMsg });
        await onCancelTask(task.task_id);
      }
    } catch (err: unknown) {
      const errMsg = err instanceof Error ? err.message : "Failed to submit approval decision.";
      toast.error(errMsg);
      setFeedback({ tone: "error", text: errMsg });
    } finally {
      setSubmitting(null);
    }
  };

  const initiateStepUp = async (method: "webauthn" | "totp_typed") => {
    if (submitting !== null || !requestId) return;
    setStepUpError(null);
    setStepUpInfo(null);
    setStepUpMethod(null);
    setChallenge(null);
    setTotpCode("");
    setTypedConfirmation("");
    try {
      const chal = await bffFetch<SecurityChallenge>(
        `/api/permissions/${encodeURIComponent(requestId)}/challenge`,
        { method: "POST" }
      );
      setChallenge(chal);
      setStepUpMethod(method);
    } catch (err: unknown) {
      setStepUpError(err instanceof Error ? err.message : "Failed to load step-up challenge.");
    }
  };

  const completeWebAuthn = useCallback(async () => {
    if (!challenge || stepUpMethod !== "webauthn") return;
    setSubmitting("approve");
    try {
      const result = await requestWebAuthnAssertion(challenge.challenge);
      if (!result.ok) {
        setSubmitting(null);
        if (result.error === "webauthn_cancelled") {
          setStepUpInfo(
            "Security-key verification was cancelled. Use TOTP + Typed Confirmation below, or Deny."
          );
        } else if (result.error === "webauthn_unsupported") {
          setStepUpInfo(
            "Security keys are not available on this device. Use TOTP + Typed Confirmation below."
          );
        } else {
          setStepUpError(result.message);
        }
        return;
      }

      const decision: StepUpPayload = buildStepUpPayload("webauthn", {
        challengeId: challenge.challenge_id,
        actionFingerprint: challenge.action_fingerprint,
        credential_id: result.credential_id,
        authenticator_data: result.authenticator_data,
        client_data_json: result.client_data_json,
        signature: result.signature,
      });
      await submitApprovalDecision(
        {
          request_id: requestId,
          decision: "approve",
          reason: "Approved via WebAuthn passkey step-up",
          step_up: decision,
        } as ApprovalDecisionPayload
      );

      setResolvedState("approved");
      const okMsg = "Grant issued via security key. Resuming execution...";
      toast.success(okMsg);
      setFeedback({ tone: "success", text: okMsg });
      await onResumeTask(task.task_id);
    } catch (err: unknown) {
      const errMsg = err instanceof Error ? err.message : "Step-up verification failed.";
      setStepUpError(errMsg);
      setSubmitting(null);
    } finally {
      setSubmitting(null);
    }
  }, [challenge, stepUpMethod, requestId, task, onResumeTask]);

  const completeTotp = async () => {
    if (!challenge || stepUpMethod !== "totp_typed") return;
    if (!/^\d{6}$/.test(totpCode)) {
      setStepUpError("TOTP code must be 6 digits.");
      return;
    }
    const expected = `CONFIRM ${challenge.short_fingerprint}`;
    const normalizedTypedConfirmation = typedConfirmation.trim().toUpperCase();
    if (normalizedTypedConfirmation !== expected.toUpperCase()) {
      setStepUpError(`Typed confirmation must match: ${expected}`);
      return;
    }
    setSubmitting("approve");
    try {
      const decision: StepUpPayload = buildStepUpPayload("totp_typed", {
        challengeId: challenge.challenge_id,
        actionFingerprint: challenge.action_fingerprint,
        totpCode,
        typedConfirmation: normalizedTypedConfirmation,
      });
      await submitApprovalDecision(
        {
          request_id: requestId,
          decision: "approve",
          reason: "Approved via TOTP + typed confirmation step-up",
          step_up: decision,
        } as ApprovalDecisionPayload
      );

      setResolvedState("approved");
      const okMsg = "Grant issued via TOTP confirmation. Resuming execution...";
      toast.success(okMsg);
      setFeedback({ tone: "success", text: okMsg });
      await onResumeTask(task.task_id);
    } catch (err: unknown) {
      const errMsg = err instanceof Error ? err.message : "Step-up verification failed.";
      setStepUpError(errMsg);
      setSubmitting(null);
    } finally {
      setSubmitting(null);
    }
  };

  useEffect(() => {
    if (stepUpMethod === "webauthn" && challenge) {
      void completeWebAuthn();
    }
  }, [completeWebAuthn, stepUpMethod, challenge]);

  // Once resolved inline, collapse cleanly into a single confirmation audit line
  if (resolvedState) {
    return (
      <div
        dir="ltr"
        className={cn(
          "inline-flex items-center gap-2 rounded-lg border px-3 py-1.5 font-mono text-[11px]",
          resolvedState === "approved"
            ? "border-primary/30 bg-primary/10 text-primary"
            : "border-accent-danger/30 bg-accent-danger/10 text-accent-danger"
        )}
      >
        {resolvedState === "approved" ? <Check className="h-3.5 w-3.5" /> : <X className="h-3.5 w-3.5" />}
        <span>
          PolicyGate {resolvedState === "approved" ? "granted" : "rejected"}:{" "}
          <strong>{step?.tool_name || "protected_operation"}</strong>
        </span>
      </div>
    );
  }

  const badgeClass =
    config.variant === "crimson"
      ? "border border-accent-danger/40 bg-accent-danger/10 text-accent-danger"
      : config.variant === "rose"
        ? "border border-accent-danger/30 bg-accent-danger/15 text-accent-danger"
        : "bg-amber-accent/15 text-amber-accent";

  return (
    <div
      dir="ltr"
      className="overflow-hidden rounded-xl border border-amber-accent/35 bg-surface text-xs"
    >
      {/* AI Elements Confirmation Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-amber-accent/[0.06] px-3.5 py-2.5">
        <div className="flex items-center gap-2 text-amber-accent">
          <ShieldAlert className="h-4 w-4 shrink-0" />
          <span className="font-mono text-[11px] font-semibold tracking-wider uppercase">
            PolicyGate Confirmation
          </span>
        </div>

        <div dir="ltr" className="flex items-center gap-1.5 font-mono text-[10px]">
          <span className={cn("rounded px-1.5 py-0.5 font-semibold uppercase", badgeClass)}>
            {config.label}
          </span>
          {requestId && (
            <span className="hidden text-ink-muted sm:inline tabular-nums">
              #{requestId.slice(0, 12)}
            </span>
          )}
        </div>
      </div>

      {tier === 4 && (
        <div role="status" dir="ltr" className="flex items-center gap-2 rounded-lg border border-accent-danger/35 bg-accent-danger/10 px-3 py-2">
          <Lock className="h-3.5 w-3.5 shrink-0 text-accent-danger" />
          <span className="font-mono text-[11px] font-semibold text-accent-danger">
            Tier 4 · Permanently Denied by PolicyGate — no approval action is available.
          </span>
        </div>
      )}

      {tier === 3 && actionFingerprint && (
        <div dir="ltr" className="flex items-center gap-2 px-2 py-1">
          <span className="text-[10px] text-ink-muted">Bound to action fingerprint:</span>
          <code
            dir="ltr"
            title={actionFingerprint}
            className="font-mono text-[10px] text-ink border border-border-subtle rounded px-1.5 bg-canvas truncate max-w-[36ch]"
          >
            {actionFingerprint.slice(0, 12)}
          </code>
        </div>
      )}

      {/* Tool Scope & Rationale */}
      <div className="space-y-2.5 px-3.5 py-3">
        <div dir="ltr" className="flex flex-wrap items-center justify-between gap-2 font-mono text-[11px]">
          <span className="inline-flex items-center gap-1.5 rounded-md border border-border-subtle bg-canvas px-2 py-0.5 text-primary">
            <Terminal className="h-3 w-3 shrink-0" />
            <span>{step?.tool_name || "protected_operation"}</span>
          </span>

          {hasArgs && (
            <button
              type="button"
              onClick={() => setShowPayload((v) => !v)}
              aria-expanded={showPayload}
              className="inline-flex min-h-11 items-center gap-1 text-[10px] text-ink-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9"
            >
              {diffText && <FileDiff className="h-3 w-3 text-primary" />}
              <span>{diffText ? "Diff preview" : "Arguments"}</span>
              {showPayload ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
            </button>
          )}
        </div>

        {step?.rationale && (
          <p dir="ltr" className="font-sans text-xs leading-5 text-ink-secondary">
            {step.rationale}
          </p>
        )}

        {hasArgs && showPayload && (
          diffText ? (
            <InlineDiffPreview diff={diffText} />
          ) : (
            <pre
              dir="ltr"
              className="max-h-40 overflow-auto rounded-lg border border-border-subtle bg-canvas p-2.5 font-mono text-[11px] leading-5 text-ink-secondary"
            >
              {JSON.stringify(argsRecord, null, 2)}
            </pre>
          )
        )}

        {feedback && (
          <div
            role={feedback.tone === "error" ? "alert" : "status"}
            className={cn(
              "rounded-lg border px-2.5 py-1.5 font-mono text-[11px]",
              feedback.tone === "error"
                ? "border-accent-danger/35 bg-accent-danger/10 text-accent-danger"
                : "border-primary/35 bg-primary/10 text-primary"
            )}
          >
            {feedback.text}
          </div>
        )}
      </div>

      {/* Confirmation Action Footer */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border-subtle bg-canvas px-3.5 py-2.5">
        <span className="font-mono text-[10px] text-ink-muted">
          Single-use grant · fail-closed
        </span>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={disabled || submitting !== null}
            onClick={() => void handleDecision("reject")}
            className="inline-flex min-h-11 items-center gap-1.5 rounded-lg border border-border-strong bg-surface px-3 font-mono text-[11px] font-medium text-ink-secondary transition-colors hover:border-accent-danger/45 hover:bg-accent-danger/10 hover:text-accent-danger focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-45 cursor-pointer @lg/workspace:min-h-9"
          >
            {submitting === "reject" ? <Loader2 className="h-3 w-3 animate-spin" /> : <X className="h-3 w-3" />}
            <span>Reject</span>
          </button>

          {!isTier4 && (
            <>
              {isWebAuthnSupported() && (
                <button
                  type="button"
                  disabled={disabled || submitting !== null}
                  onClick={() => void initiateStepUp("webauthn")}
                  className="inline-flex min-h-11 items-center gap-1.5 rounded-lg bg-accent-danger px-3 font-mono text-[11px] font-semibold text-primary-foreground transition-opacity hover:bg-accent-danger/90 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-45 cursor-pointer @lg/workspace:min-h-9"
                >
                  {submitting === "approve" ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : (
                    <Key className="h-3 w-3" />
                  )}
                  <span>Verify with Security Key / Passkey</span>
                </button>
              )}

              <button
                type="button"
                disabled={disabled || submitting !== null}
                onClick={() => void initiateStepUp("totp_typed")}
                className="inline-flex min-h-11 items-center gap-1.5 rounded-lg border border-border-strong bg-surface px-3 font-mono text-[11px] text-ink-secondary transition-colors hover:bg-surface-elevated focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-45 cursor-pointer @lg/workspace:min-h-9"
              >
                <RefreshCcw className="h-3 w-3" />
                <span>Use TOTP + Typed Confirmation</span>
              </button>

              {stepUpError && (
                <div dir="ltr" className="rounded-lg border border-accent-danger/35 bg-accent-danger/10 px-2.5 py-1.5 font-mono text-[11px] text-accent-danger flex items-center gap-1.5">
                  <AlertCircle className="h-3 w-3 shrink-0" />
                  {stepUpError}
                </div>
              )}
              {stepUpInfo && (
                <div dir="ltr" className="rounded-lg border border-border-subtle bg-surface px-2.5 py-1.5 font-mono text-[11px] text-ink-secondary flex items-center gap-1.5">
                  <AlertCircle className="h-3 w-3 shrink-0" />
                  {stepUpInfo}
                </div>
              )}

              {stepUpMethod === "totp_typed" && challenge && (
                <div dir="ltr" className="flex flex-col gap-2">
                  <div className="flex items-center gap-2 px-2 py-1.5 rounded-lg border border-border-subtle bg-canvas">
                    <span className="text-[10px] text-ink-muted">Confirm challenge:</span>
                    <code
                      dir="ltr"
                      className="font-mono text-[10px] text-ink truncate max-w-[32ch]"
                      title={challenge.action_fingerprint}
                    >
                      {challenge.action_fingerprint.slice(0, 12)}
                    </code>
                  </div>
                  <p dir="ltr" className="font-mono text-[10px] text-ink-muted">
                    Type exactly: <code className="font-mono text-ink">CONFIRM {challenge.short_fingerprint}</code>
                  </p>
                  <input
                    type="text"
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    maxLength={6}
                    pattern="[0-9]*"
                    value={totpCode}
                    onChange={(e) => setTotpCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
                    placeholder="······"
                    aria-label="One-time security code"
                    className="w-20 rounded border border-border-strong bg-canvas px-2 py-1.5 font-mono text-[11px] text-ink"
                  />
                  <input
                    type="text"
                    value={typedConfirmation}
                    onChange={(e) => setTypedConfirmation(e.target.value)}
                    placeholder="Type confirmation phrase"
                    aria-label="Type confirmation phrase"
                    className="rounded border border-border-strong bg-canvas px-2 py-1.5 font-mono text-[11px] text-ink"
                  />
                  <HoldToConfirm
                    disabled={
                      disabled ||
                      submitting !== null ||
                      !/^\d{6}$/.test(totpCode) ||
                      typedConfirmation.trim().toUpperCase() !==
                        `CONFIRM ${challenge.short_fingerprint}`.toUpperCase()
                    }
                    tone="danger"
                    duration={1200}
                    resetAfter={1400}
                    icon={<ShieldAlert className="h-4 w-4" aria-hidden="true" />}
                    label="Hold to submit step-up"
                    holdingLabel="Keep holding to submit"
                    doneLabel="Hold complete"
                    onConfirm={() => void completeTotp()}
                  />
                </div>
              )}
            </>
          )}

          {!requestId && (
            <button
              type="button"
              disabled={disabled || submitting !== null}
              onClick={() => void onResumeTask(task.task_id)}
              className="inline-flex min-h-11 items-center gap-1 rounded-lg border border-primary/40 bg-primary/10 px-2.5 font-mono text-[11px] text-primary hover:bg-primary/20 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-45 cursor-pointer @lg/workspace:min-h-9"
            >
              <Play className="h-3 w-3" />
              <span>Resume</span>
            </button>
          )}
        </div>
      </div>
    </div>
  );
});

export default ApprovalActionCard;
