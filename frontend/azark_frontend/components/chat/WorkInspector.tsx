"use client";

import React, { useEffect, useRef, useState, memo } from "react";
import dynamic from "next/dynamic";
import {
  CheckCircle2,
  Cpu,
  Database,
  FileCode2,
  Layers,
  Network,
  RotateCcw,
  ShieldCheck,
  Wrench,
  X,
  AlertTriangle,
  BookMarked,
} from "lucide-react";
import { toast } from "sonner";
import { formatTaskAsVaultNote } from "@/lib/vault/vaultEngine";
import { createVaultNote } from "@/services/vaultApi";
import type { OperatorTaskRecord } from "@/services/operatorApi";
import { cn } from "@/lib/ui/cn";

const TaskGraphConsole = dynamic(() => import("@/components/dag/TaskGraphConsole"), {
  ssr: false,
  loading: () => (
    <div className="flex h-full items-center justify-center font-mono text-[10px] text-ink-muted">
      Loading task graph...
    </div>
  ),
});

type InspectorTab = "plan" | "tools" | "evidence" | "graph";

interface WorkInspectorProps {
  task: OperatorTaskRecord | null;
  locale: string;
  isBusy: boolean;
  onClose: () => void;
  onRetryTask: (taskId: string) => Promise<void>;
  onBoostTask: (taskId: string) => Promise<void>;
  embedded?: boolean;
}

const TEHRAN_FMT = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Tehran",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

function formatTimeTehran(raw?: string | null): string {
  if (!raw) return "--:--:--";
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw;
  return `${TEHRAN_FMT.format(d)} IRST`;
}

const WorkInspector = memo(function WorkInspector({
  task,
  locale,
  isBusy,
  onClose,
  onRetryTask,
  onBoostTask,
  embedded = false,
}: WorkInspectorProps) {
  const isFa = locale === "fa";
  const [tab, setTab] = useState<InspectorTab>("plan");
  const [rawJsonOpen, setRawJsonOpen] = useState<boolean>(false);
  const [copiedJson, setCopiedJson] = useState<boolean>(false);
  const [isSavingVault, setIsSavingVault] = useState<boolean>(false);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const onCloseRef = useRef(onClose);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    if (embedded) return;
    const previousFocus = document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null;
    closeButtonRef.current?.focus();
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onCloseRef.current();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => {
      window.removeEventListener("keydown", handleKeyDown);
      previousFocus?.focus();
    };
  }, [embedded]);

  if (!task) return null;

  const steps = task.validated_plan?.approved_steps ?? [];
  const outputs = task.step_execution_output ?? {};
  const outputEntries = Object.entries(outputs);
  const sources = task.understanding?.sources ?? [];
  const verified = Boolean(task.verification?.verified);
  const handleCopyJson = () => {
    try {
      void navigator.clipboard?.writeText(JSON.stringify(task, null, 2));
      setCopiedJson(true);
      setTimeout(() => setCopiedJson(false), 1600);
    } catch {
      // Ignore clipboard permission restrictions
    }
  };

  const handleSaveToVault = async () => {
    if (isSavingVault) return;
    setIsSavingVault(true);
    try {
      const formatted = formatTaskAsVaultNote(task);
      const res = await createVaultNote({
        slug: formatted.slug,
        rawMarkdown: formatted.markdown,
      });
      toast.success(
        isFa
          ? `گزارش مأموریت در خزانه ذخیره شد (${res.note.slug}.md)`
          : `Saved mission report to Vault (${res.note.slug}.md)`
      );
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Failed to save mission to Vault.");
    } finally {
      setIsSavingVault(false);
    }
  };

  return (
    <aside
      id={embedded ? undefined : "chat-work-inspector"}
      aria-label="Work Inspector"
      className={cn(
        "flex h-full min-h-0 shrink-0 flex-col border-s border-border-subtle bg-surface-subtle",
        embedded
          ? "relative w-full shadow-none"
          : "absolute inset-y-0 end-0 z-30 w-[min(360px,92%)] shadow-2xl @4xl/workspace:static @4xl/workspace:z-auto @4xl/workspace:w-[330px] @5xl/workspace:w-[370px] @4xl/workspace:shadow-none"
      )}
    >
      {/* Header */}
      <div className="flex items-start justify-between gap-2 border-b border-border-subtle px-3.5 py-3">
        <div className="min-w-0 flex-1">
          <div id={embedded ? undefined : "work-inspector-heading"} className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-wider text-primary">
            <Layers className="h-3.5 w-3.5 shrink-0" />
            <span>{isFa ? "بازرس اجرا" : "Work Inspector"}</span>
          </div>
          <div className="mt-1 truncate font-mono text-xs font-semibold text-ink-primary">
            {task.task_id}
          </div>
          <div className="mt-0.5 flex flex-wrap items-center gap-1.5 font-mono text-[10px] text-ink-muted tabular-nums">
            <span>{task.engine}</span>
            <span>·</span>
            <span>{formatTimeTehran(task.updated_at || task.created_at)}</span>
          </div>
        </div>
        <button
          ref={closeButtonRef}
          type="button"
          onClick={onClose}
          aria-label="Close work inspector"
          className="inline-flex h-9 min-h-11 w-9 min-w-11 items-center justify-center rounded-lg text-ink-muted hover:bg-surface-elevated hover:text-ink-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9 @lg/workspace:min-w-9"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      {/* Status & Quick Actions Strip */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-canvas/60 px-3.5 py-2 font-mono text-[10px]">
        <div className="flex items-center gap-1.5">
          <span
            className={cn(
              "inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-semibold uppercase",
              task.state === "COMPLETED"
                ? "border-lime-accent/40 bg-lime-accent/10 text-lime-accent"
                : task.state === "FAILED"
                  ? "border-rose-accent/40 bg-rose-accent/10 text-rose-accent"
                  : task.state === "PAUSED_FOR_APPROVAL"
                    ? "border-amber-accent/40 bg-amber-accent/10 text-amber-accent"
                    : "border-cyan-accent/40 bg-cyan-accent/10 text-cyan-accent"
            )}
          >
            {task.state === "COMPLETED" ? (
              <CheckCircle2 className="h-3 w-3" aria-hidden="true" />
            ) : task.state === "FAILED" ? (
              <AlertTriangle className="h-3 w-3" aria-hidden="true" />
            ) : (
              <Wrench className="h-3 w-3" aria-hidden="true" />
            )}
            {task.state}
          </span>
          {verified && (
            <span className="inline-flex items-center gap-1 rounded border border-lime-accent/35 bg-lime-accent/10 px-1.5 py-0.5 text-lime-accent">
              <CheckCircle2 className="h-3 w-3" />
              <span>VERIFIED</span>
            </span>
          )}
        </div>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={isSavingVault}
            onClick={() => void handleSaveToVault()}
            className="inline-flex min-h-11 items-center gap-1 rounded border border-primary/35 bg-primary/10 px-2 text-primary hover:bg-primary/20 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-50 cursor-pointer @lg/workspace:min-h-9"
          >
            <BookMarked className="h-3 w-3"/>
            <span>{isSavingVault ? (isFa ? "در حال ذخیره..." : "Saving...") : (isFa ? "ذخیره در خزانه" : "Save to Vault")}</span>
          </button>
          {task.can_retry !== false && (
            <button
              type="button"
              disabled={isBusy}
              onClick={() => void onRetryTask(task.task_id)}
              className="inline-flex min-h-11 items-center gap-1 rounded border border-border-subtle bg-surface px-2 text-ink-secondary hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-50 cursor-pointer @lg/workspace:min-h-9"
            >
              <RotateCcw className="h-3 w-3" />
              <span>{isFa ? "اجرای مجدد" : "Retry"}</span>
            </button>
          )}
          {task.boost_recommendation?.recommended && (
            <button
              type="button"
              disabled={isBusy}
              onClick={() => void onBoostTask(task.task_id)}
              className="inline-flex min-h-11 items-center gap-1 rounded border border-primary/40 bg-primary/10 px-2 text-primary hover:bg-primary/20 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-50 cursor-pointer @lg/workspace:min-h-9"
            >
              <Cpu className="h-3 w-3" />
              <span>27B</span>
            </button>
          )}
        </div>
      </div>

      {/* Executive Verdict Card (Dodaios-inspired 2-second scan) */}
      <div className="border-b border-border-subtle bg-canvas px-3.5 py-2.5 font-mono text-[10px]">
        <div className="mb-1.5 flex items-center justify-between text-[9px] uppercase tracking-wider text-ink-muted">
          <span>{isFa ? "حکم اجرایی" : "VERDICT SUMMARY"}</span>
          <span className={verified ? "text-primary" : task.state === "FAILED" ? "text-accent-danger" : "text-amber-accent"}>
            {verified
              ? isFa ? "تایید مستقل شد" : "INDEPENDENTLY VERIFIED"
              : task.state === "PAUSED_FOR_APPROVAL"
                ? isFa ? "منتظر تایید مالک" : "AWAITING OWNER GATE"
                : task.state === "FAILED"
                  ? isFa ? "متوقف با خطا" : "BLOCKED / FAILED"
                  : isFa ? "بدون راستی‌آزمایی" : "UNVERIFIED"}
          </span>
        </div>
        <div className="grid grid-cols-3 gap-1.5 text-center">
          <div className="rounded border border-border-subtle bg-canvas px-1.5 py-1">
            <div className="text-[9px] text-ink-muted">{isFa ? "ابزارها" : "TOOLS"}</div>
            <div className="font-semibold text-ink-primary tabular-nums">{steps.length}</div>
          </div>
          <div className="rounded border border-border-subtle bg-canvas px-1.5 py-1">
            <div className="text-[9px] text-ink-muted">{isFa ? "سقف ریسک" : "MAX RISK"}</div>
            <div className="font-semibold uppercase text-ink-primary">
              {steps.some((s) => String(s.risk_level).toUpperCase() === "HIGH")
                ? "HIGH"
                : steps.some((s) => String(s.risk_level).toUpperCase() === "MEDIUM")
                  ? "MED"
                  : steps.length > 0
                    ? "LOW"
                    : "NONE"}
            </div>
          </div>
          <div className="rounded border border-border-subtle bg-canvas px-1.5 py-1">
            <div className="text-[9px] text-ink-muted">{isFa ? "شواهد" : "EVIDENCE"}</div>
            <div className="font-semibold text-ink-primary tabular-nums">
              {(task.verification?.evidence?.length ?? 0) + sources.length}
            </div>
          </div>
        </div>
      </div>

      {/* Sub-tabs */}
      <div role="group" aria-label="Work inspector sections" className="grid grid-cols-4 gap-1 border-b border-border-subtle bg-surface p-1.5 font-mono text-[10px]">
        <button
          type="button"
          aria-pressed={tab === "plan"}
          onClick={() => setTab("plan")}
          className={cn(
          "min-h-11 rounded py-1.5 uppercase transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9",
            tab === "plan" ? "bg-cyan-accent/15 text-cyan-accent" : "text-ink-muted hover:text-ink-primary"
          )}
        >
          {isFa ? `برنامه (${steps.length})` : `Plan (${steps.length})`}
        </button>
        <button
          type="button"
          aria-pressed={tab === "tools"}
          onClick={() => setTab("tools")}
          className={cn(
          "min-h-11 rounded py-1.5 uppercase transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9",
            tab === "tools" ? "bg-cyan-accent/15 text-cyan-accent" : "text-ink-muted hover:text-ink-primary"
          )}
        >
          {isFa ? `ابزارها (${outputEntries.length})` : `Tools (${outputEntries.length})`}
        </button>
        <button
          type="button"
          aria-pressed={tab === "evidence"}
          onClick={() => setTab("evidence")}
          className={cn(
          "min-h-11 rounded py-1.5 uppercase transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9",
            tab === "evidence" ? "bg-cyan-accent/15 text-cyan-accent" : "text-ink-muted hover:text-ink-primary"
          )}
        >
          {isFa ? `شواهد (${sources.length})` : `Proof (${sources.length})`}
        </button>
        <button
          type="button"
          aria-pressed={tab === "graph"}
          onClick={() => setTab("graph")}
          className={cn(
          "inline-flex min-h-11 items-center justify-center gap-1 rounded py-1.5 uppercase transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9",
            tab === "graph" ? "bg-cyan-accent/15 text-cyan-accent" : "text-ink-muted hover:text-ink-primary"
          )}
        >
          <Network className="h-3 w-3" />
          {isFa ? "گراف" : "Graph"}
        </button>
      </div>

      {tab === "graph" ? (
        <div className="min-h-0 flex-1 overflow-hidden">
          <TaskGraphConsole compact initialTaskId={task.task_id} />
        </div>
      ) : (
      /* Inspector Body */
      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3.5 text-xs">
        {tab === "plan" && (
          <>
            <div className="rounded-lg border border-border-subtle bg-canvas p-3">
              <div className="font-mono text-[10px] uppercase text-ink-muted">{isFa ? "دستور کاربر" : "Instruction"}</div>
              <p dir="auto" style={{ unicodeBidi: "plaintext" }} className="mt-1 font-sans text-xs leading-relaxed text-ink-primary">
                {task.instruction}
              </p>
            </div>

            {task.error_message && (
              <div className="rounded-lg border border-rose-accent/40 bg-rose-accent/10 p-3 font-mono text-[11px] text-rose-accent">
                <div className="mb-1 flex items-center gap-1.5 font-semibold uppercase">
                  <AlertTriangle className="h-3.5 w-3.5" />
                  <span>{isFa ? "خطای زمان اجرا" : "Runtime Error"}</span>
                </div>
                <p className="break-words">{task.error_message}</p>
              </div>
            )}

            {task.validated_plan?.summary && (
              <div className="rounded-lg border border-border-subtle bg-canvas p-3">
                <div className="font-mono text-[10px] uppercase text-cyan-accent">{isFa ? "برنامه تأییدشده" : "Validated Plan"}</div>
                <p dir="auto" style={{ unicodeBidi: "plaintext" }} className="mt-1 font-sans text-xs leading-relaxed text-ink-secondary">
                  {task.validated_plan.summary}
                </p>
                {task.validated_plan.verification_notes && (
                  <p className="mt-2 font-mono text-[10px] text-ink-muted">
                    {task.validated_plan.verification_notes}
                  </p>
                )}
              </div>
            )}

            {steps.length > 0 && (
              <div className="space-y-2">
                <div className="font-mono text-[10px] uppercase text-ink-muted">{isFa ? "گام‌های مجاز" : "Approved Steps"}</div>
                {steps.map((st) => (
                  <div key={st.step_id} className="rounded-lg border border-border-subtle bg-canvas p-2.5 font-mono text-[11px]">
                    <div className="flex items-center justify-between gap-2">
                      <span className="inline-flex items-center gap-1.5 font-semibold text-cyan-accent">
                        <Wrench className="h-3 w-3" />
                        <span>{st.tool_name}</span>
                      </span>
                      <span className="inline-flex items-center gap-1 rounded border border-border-subtle bg-surface px-1.5 py-0.5 text-[9px] uppercase text-ink-secondary">
                        {String(st.risk_level).toUpperCase() === "HIGH" && <AlertTriangle className="h-3 w-3 text-accent-danger" aria-hidden="true" />}
                        {st.risk_level}
                      </span>
                    </div>
                    {st.rationale && (
                      <p dir="auto" className="mt-1 font-sans text-[11px] text-ink-secondary">
                        {st.rationale}
                      </p>
                    )}
                  </div>
                ))}
              </div>
            )}
          </>
        )}

        {tab === "tools" && (
          <>
            {outputEntries.length === 0 ? (
              <div className="rounded-lg border border-dashed border-border-subtle p-4 text-center font-mono text-[11px] text-ink-muted">
                {isFa ? "خروجی ابزاری برای این نوبت ثبت نشده است." : "No tool execution payloads recorded for this turn."}
              </div>
            ) : (
              outputEntries.map(([toolName, payload]) => (
                <div key={toolName} className="rounded-lg border border-border-subtle bg-canvas p-3 font-mono text-[11px]">
                  <div className="mb-2 flex items-center gap-1.5 font-semibold text-lime-accent">
                    <FileCode2 className="h-3.5 w-3.5" />
                    <span>{toolName}</span>
                  </div>
                  <pre
                    dir="ltr"
                    className="max-h-64 overflow-auto whitespace-pre-wrap break-all rounded border border-border-subtle bg-surface p-2 text-[10px] leading-4 text-ink-secondary"
                  >
                    {JSON.stringify(payload, null, 2)}
                  </pre>
                </div>
              ))
            )}
          </>
        )}

        {tab === "evidence" && (
          <>
            {task.verification && (
              <div
                className={cn(
                  "rounded-lg border p-3 font-mono text-[11px]",
                  verified
                    ? "border-lime-accent/35 bg-lime-accent/[0.07]"
                    : "border-amber-accent/35 bg-amber-accent/[0.07]"
                )}
              >
                <div className="flex items-center gap-1.5 font-semibold uppercase text-lime-accent">
                  <ShieldCheck className="h-4 w-4" />
                  <span>{verified ? (isFa ? "راستی‌آزمایی مستقل موفق" : "Independent Verification Passed") : (isFa ? "راستی‌آزمایی نشده" : "Unverified")}</span>
                </div>
                {task.verification.summary && (
                  <p className="mt-1.5 font-sans text-xs text-ink-secondary">{task.verification.summary}</p>
                )}
                {task.verification.evidence && task.verification.evidence.length > 0 && (
                  <ul className="mt-2 space-y-1 text-[10px] text-ink-primary">
                    {task.verification.evidence.map((ev, i) => (
                      <li key={i} className="rounded bg-canvas/80 px-2 py-1">
                        {ev}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}

            <div className="space-y-1.5">
              <div className="flex items-center gap-1.5 font-mono text-[10px] uppercase text-ink-muted">
                <Database className="h-3 w-3 text-cyan-accent" />
                <span>{isFa ? `منابع مستند (${sources.length})` : `Grounded Sources (${sources.length})`}</span>
              </div>
              {sources.length === 0 ? (
                <div className="rounded-lg border border-dashed border-border-subtle p-4 text-center font-mono text-[11px] text-ink-muted">
                  No external or RAG memory sources attached.
                </div>
              ) : (
                sources.map((src, i) => {
                  const rec = src as Record<string, unknown>;
                  const label = String(rec.source || rec.file || rec.path || "local_kb");
                  const title = typeof rec.title === "string" ? rec.title : "";
                  const score = typeof rec.score === "number" ? Math.round(rec.score * 100) : null;
                  return (
                    <div
                      key={i}
                      dir="ltr"
                      className="rounded-lg border border-border-subtle bg-canvas p-2.5 font-mono text-[10px]"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate text-cyan-accent">{label}</span>
                        {score !== null && <span className="shrink-0 font-bold text-lime-accent">{score}%</span>}
                      </div>
                      {title && <div className="mt-0.5 truncate text-ink-muted">{title}</div>}
                    </div>
                  );
                })
              )}
            </div>
          </>
        )}

        {/* Collapsible Raw JSON Accordion (AZARK-FE-SPEC 6.1) */}
        <div className="border-t border-border-subtle pt-2.5 font-mono text-[10px]">
          <div className="flex items-center justify-between gap-2">
            <button
              type="button"
              onClick={() => setRawJsonOpen((v) => !v)}
              aria-expanded={rawJsonOpen}
              className="min-h-11 text-start text-ink-muted hover:text-ink-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9"
            >
              {rawJsonOpen
                ? isFa
                  ? "▾ بستن JSON خام تسک"
                  : "▾ Hide Raw Task JSON"
                : isFa
                  ? "▸ نمایش JSON خام تسک"
                  : "▸ Inspect Raw Task JSON"}
            </button>
            {rawJsonOpen && (
              <button
                type="button"
                onClick={handleCopyJson}
                className="rounded border border-border-subtle bg-canvas px-2 py-0.5 text-ink-secondary hover:text-ink-primary cursor-pointer"
              >
                {copiedJson ? (isFa ? "کپی شد" : "Copied") : (isFa ? "کپی JSON" : "Copy JSON")}
              </button>
            )}
          </div>
          {rawJsonOpen && (
            <pre
              dir="ltr"
              className="mt-2 max-h-56 overflow-auto whitespace-pre-wrap break-all rounded-lg border border-border-subtle bg-canvas p-2.5 text-[10px] leading-4 text-ink-secondary"
            >
              {JSON.stringify(task, null, 2)}
            </pre>
          )}
        </div>
      </div>
      )}
    </aside>
  );
});

export default WorkInspector;
