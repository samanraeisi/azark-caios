"use client";

import React, { createContext, memo, useCallback, useContext, useEffect, useId, useMemo, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  ActionBarPrimitive,
  AssistantRuntimeProvider,
  MessagePrimitive,
  ThreadListItemPrimitive,
  ThreadListPrimitive,
  ThreadPrimitive,
  useAuiState,
  useExternalStoreRuntime,
  type AppendMessage,
  type ThreadMessageLike,
} from "@assistant-ui/react";
import {
  AlertTriangle,
  ArrowDown,
  Bot,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Copy,
  Database,
  Loader2,
  MessageSquare,
  MessageSquarePlus,
  PanelRightOpen,
  RotateCcw,
  Sparkles,
  Square,
  Trash2,
  User,
  Volume2,
  Wrench,
} from "lucide-react";
import type { ChatMessage } from "@/types/chat";
import type { OperatorTaskRecord } from "@/services/operatorApi";
import type { LiveProgressStep } from "./ChatMessageList";
import ApprovalActionCard from "./ApprovalActionCard";
import { useVoicePlayback, voiceController } from "@/lib/voice/voiceController";
import { cn } from "@/lib/ui/cn";
import { TextShimmer } from "@/components/ui/motion-primitives";

export interface AzarkThreadSummary {
  id: string;
  title: string;
  updatedAt: string;
  messageCount: number;
}

export interface AzarkAssistantThreadProps {
  threads: AzarkThreadSummary[];
  activeThreadId: string;
  messages: ChatMessage[];
  isSending: boolean;
  liveSteps: LiveProgressStep[];
  inspectedTaskId?: string | null;
  showThreadSidebar: boolean;
  onSelectThread: (threadId: string) => void;
  onCreateThread: () => void;
  onDeleteThread: (threadId: string) => void;
  onSendInstruction: (instruction: string) => Promise<void>;
  onInspectTask?: (task: OperatorTaskRecord) => void;
  onRetryTask?: (taskId: string) => Promise<void>;
  onResumeTask?: (taskId: string) => Promise<void>;
  onCancelTask?: (taskId: string) => Promise<void>;
  footerSlot: React.ReactNode;
}

interface AzarkThreadActionsContextValue {
  isSending: boolean;
  liveSteps: LiveProgressStep[];
  inspectedTaskId?: string | null;
  onInspectTask?: (task: OperatorTaskRecord) => void;
  onRetryTask?: (taskId: string) => Promise<void>;
  onResumeTask?: (taskId: string) => Promise<void>;
  onCancelTask?: (taskId: string) => Promise<void>;
}

const AzarkThreadActionsContext = createContext<AzarkThreadActionsContextValue>({
  isSending: false,
  liveSteps: [],
});

function sanitizeDisplayText(raw: string): {
  body: string;
  groundedNotes: string[];
  textVerified: boolean;
} {
  const lines = (raw || "").split("\n");
  const bodyLines: string[] = [];
  const groundedNotes: string[] = [];
  let textVerified = false;
  let inGroundedAppendix = false;

  for (const line of lines) {
    const trimmed = line.trim();
    if (
      /^مستندات مرتبط از حافظه پروژه/i.test(trimmed) ||
      /^Grounded Memory/i.test(trimmed) ||
      /^\[promoted_memory/i.test(trimmed)
    ) {
      inGroundedAppendix = true;
      groundedNotes.push(trimmed);
      continue;
    }
    if (/^(?:Verification:|\[VERIFIED\]:)/i.test(trimmed)) {
      textVerified = true;
      groundedNotes.push(trimmed);
      continue;
    }
    if (inGroundedAppendix) {
      if (trimmed) groundedNotes.push(trimmed);
      continue;
    }
    bodyLines.push(line);
  }

  return {
    body: bodyLines.join("\n").trim() || raw.trim(),
    groundedNotes,
    textVerified,
  };
}

interface DisplayBlock {
  kind: "markdown" | "ltr_listing";
  content: string;
}

/**
 * Splits dense Git status lines ("M path/to/file M path/...") and folder trees
 * into isolated LTR monospace blocks so mixed RTL/LTR replies remain scannable.
 */
function splitReadableBlocks(body: string): DisplayBlock[] {
  const rawLines = body.split("\n");
  const blocks: DisplayBlock[] = [];
  let mdBuf: string[] = [];
  let listBuf: string[] = [];

  const flushMd = () => {
    const joined = mdBuf.join("\n").trim();
    if (joined) blocks.push({ kind: "markdown", content: joined });
    mdBuf = [];
  };

  const flushList = () => {
    const joined = listBuf.join("\n").trim();
    if (joined) blocks.push({ kind: "ltr_listing", content: joined });
    listBuf = [];
  };

  const gitTokenRe = /(?:^|\s)(?:MM|AM|AD|RM|UU|\?\?|[MADRCU])\s+[A-Za-z0-9_./-]+\.[A-Za-z0-9_-]+|(?:^|\s)(?:MM|AM|AD|RM|UU|\?\?|[MADRCU])\s+[A-Za-z0-9_.-]+\/[A-Za-z0-9_./-]+/g;
  const singleGitLineRe = /^(?:[-*•]\s+)?(?:MM|AM|AD|RM|UU|\?\?|[MADRCU])\s+(?:[A-Za-z0-9_./-]+\/[A-Za-z0-9_./-]+|\.?[A-Za-z0-9_.-]+\.[A-Za-z0-9_-]+)$/;

  for (const line of rawLines) {
    const trimmed = line.trim();
    if (!trimmed) {
      flushList();
      mdBuf.push(line);
      continue;
    }

    const gitMatches = trimmed.match(gitTokenRe);
    const hasPackedGit = Boolean(gitMatches && gitMatches.length >= 2);
    const isSingleGit = singleGitLineRe.test(trimmed);
    const firstIconIdx = trimmed.search(/[📁📄]/u);
    const hasDirIcon = firstIconIdx !== -1;

    if (hasPackedGit) {
      flushMd();
      const firstGitIdx = trimmed.search(/(?:^|\s)(?:MM|AM|AD|RM|UU|\?\?|[MADRCU])\s+(?:[A-Za-z0-9_.-]+\/|\.?[A-Za-z0-9_.-]+\.[A-Za-z0-9_-]+)/);
      if (firstGitIdx > 0) {
        const prefix = trimmed.slice(0, firstGitIdx).trim();
        if (prefix) blocks.push({ kind: "markdown", content: prefix });
      }
      const rest = firstGitIdx > 0 ? trimmed.slice(firstGitIdx).trim() : trimmed;
      const expanded = rest.replace(
        /\s+(?=(?:MM|AM|AD|RM|UU|\?\?|[MADRCU])\s+(?:[A-Za-z0-9_.-]+\/|\.?[A-Za-z0-9_.-]+\.[A-Za-z0-9_-]+))/g,
        "\n"
      );
      listBuf.push(expanded);
    } else if (isSingleGit) {
      flushMd();
      listBuf.push(trimmed.replace(/^[-*•]\s+/, ""));
    } else if (hasDirIcon) {
      if (firstIconIdx > 0) {
        flushList();
        const prefix = trimmed.slice(0, firstIconIdx).trim();
        if (prefix) {
          mdBuf.push(prefix);
          flushMd();
        }
      } else {
        flushMd();
      }
      const rest = trimmed.slice(firstIconIdx).trim();
      const expanded = rest.replace(/\s+(?=[📁📄])/gu, "\n");
      listBuf.push(expanded);
    } else {
      flushList();
      mdBuf.push(line);
    }
  }

  flushList();
  flushMd();
  return blocks;
}

function CopyCodeButton({ code }: { code: string }) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      setTimeout(() => setCopied(false), 1600);
    } catch {
      // Ignore clipboard permission errors
    }
  };

  return (
    <button
      type="button"
      onClick={() => void handleCopy()}
      className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 font-mono text-[10px] text-ink-muted transition-colors hover:bg-surface-elevated hover:text-primary cursor-pointer"
    >
      {copied ? <Check className="h-3 w-3 text-primary" /> : <Copy className="h-3 w-3" />}
      <span>{copied ? "Copied" : "Copy"}</span>
    </button>
  );
}

const SpeakReplyButton = memo(function SpeakReplyButton({
  msgId,
  text,
}: {
  msgId: string;
  text: string;
}) {
  const playback = useVoicePlayback();
  const isThis = playback.sourceId === msgId;
  const isSpeaking = isThis && playback.status === "speaking";
  const isSynthesizing = isThis && playback.status === "synthesizing";

  const handleToggle = () => {
    void voiceController.toggleSpeak(text, { sourceId: msgId, language: "auto" }).catch(() => {
      // Non-blocking playback failure
    });
  };

  return (
    <button
      type="button"
      onClick={handleToggle}
      title={isSpeaking ? "Stop speaking" : "Listen"}
      className={cn(
        "inline-flex items-center gap-1 rounded-md px-2 py-1 font-mono text-[10px] transition-colors cursor-pointer",
        isSpeaking || isSynthesizing
          ? "bg-primary/15 text-primary"
          : "text-ink-muted hover:bg-surface-elevated hover:text-foreground"
      )}
    >
      {isSynthesizing ? (
        <Loader2 className="h-3 w-3 animate-spin" />
      ) : isSpeaking ? (
        <Square className="h-2.5 w-2.5 fill-current" />
      ) : (
        <Volume2 className="h-3 w-3" />
      )}
      <span>
        {isSpeaking
          ? "Stop"
          : isSynthesizing
            ? "Synth..."
            : "Listen"}
      </span>
    </button>
  );
});

/**
 * Gemini-style AI Elements Trace:
 * - Zero heavy JS animations (pure CSS transitions for 60fps performance)
 * - Expanded live timeline while running; collapses cleanly above the reply once finished.
 */
const ExecutionTrace = memo(function ExecutionTrace({
  isRunning,
  steps,
  latencyMs,
  approvedSteps,
  verification,
  sources,
  groundedNotes,
  isVerified,
  task,
  onInspectTask,
}: {
  isRunning: boolean;
  steps: LiveProgressStep[];
  latencyMs?: number;
  approvedSteps: NonNullable<NonNullable<OperatorTaskRecord["validated_plan"]>["approved_steps"]>;
  verification?: OperatorTaskRecord["verification"];
  sources: NonNullable<ChatMessage["sources"]>;
  groundedNotes: string[];
  isVerified: boolean;
  task?: OperatorTaskRecord;
  onInspectTask?: (task: OperatorTaskRecord) => void;
}) {
  const [open, setOpen] = useState<boolean>(isRunning);
  const [elapsedMs, setElapsedMs] = useState<number>(0);
  const traceId = useId();

  useEffect(() => {
    if (!isRunning) return;
    const started = performance.now();
    const timer = window.setInterval(() => {
      setElapsedMs(performance.now() - started);
    }, 250);
    return () => window.clearInterval(timer);
  }, [isRunning]);

  const latest = steps[steps.length - 1];
  const checksCount = verification?.checks_run?.length ?? 0;

  const summaryText = useMemo(() => {
    if (isRunning) {
      const headline = latest?.detail || "Planning fail-closed execution...";
      return headline;
    }
    const parts: string[] = [];
    if (latencyMs) {
      parts.push(`Thought for ${(latencyMs / 1000).toFixed(1)}s`);
    } else if (steps.length > 0) {
      parts.push("Reasoning trace");
    }
    if (steps.length > 0) {
      parts.push(`${steps.length} ${steps.length === 1 ? "step" : "steps"}`);
    }
    if (approvedSteps.length > 0) {
      parts.push(`${approvedSteps.length} ${approvedSteps.length === 1 ? "tool" : "tools"}`);
    }
    if (isVerified) {
      parts.push(
        checksCount > 0 ? `verified (${checksCount} ${checksCount === 1 ? "check" : "checks"})` : "verified"
      );
    }
    if (sources.length > 0) {
      parts.push(`${sources.length} ${sources.length === 1 ? "source" : "sources"}`);
    }
    return parts.join(" · ") || "Execution trace";
  }, [approvedSteps.length, checksCount, isRunning, isVerified, latencyMs, latest?.detail, sources.length, steps.length]);

  return (
    <div dir="ltr" className="w-full">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-controls={traceId}
        className="group/trace inline-flex min-h-11 max-w-full items-center gap-2 rounded-lg px-2 py-1 text-start font-mono text-[11px] text-ink-secondary transition-colors hover:bg-surface-elevated hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary motion-reduce:transition-none cursor-pointer @lg/workspace:min-h-9"
      >
        {isRunning ? (
          <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-primary" />
        ) : isVerified ? (
          <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-primary" />
        ) : (
          <Wrench className="h-3.5 w-3.5 shrink-0 text-ink-muted" />
        )}

        {isRunning ? (
          <TextShimmer className="min-w-0 truncate font-medium">{summaryText}</TextShimmer>
        ) : (
          <span dir="ltr" className="min-w-0 truncate">
          {summaryText}
        </span>
        )}

        {isRunning && (
          <span dir="ltr" className="shrink-0 text-[10px] text-primary tabular-nums">
            {(elapsedMs / 1000).toFixed(1)}s
          </span>
        )}

        {open ? (
          <ChevronDown className="h-3.5 w-3.5 shrink-0 text-ink-muted" />
        ) : (
          <ChevronRight className="h-3.5 w-3.5 shrink-0 text-ink-muted" />
        )}
      </button>

      {open && (
        <div
          id={traceId}
          dir="ltr"
          className="mt-1.5 ms-2 space-y-2.5 border-s border-border-subtle ps-3.5 pb-1 font-mono text-[11px]"
        >
          {/* Vertical step-by-step execution timeline */}
          {steps.length > 0 && (
            <div className="space-y-1.5">
              {steps.map((st, idx) => {
                const isLastRunning = isRunning && idx === steps.length - 1;
                return (
                  <div
                    key={`${st.time}-${st.stage}-${idx}`}
                    className={cn(
                      "flex items-baseline gap-2 leading-5",
                      isLastRunning ? "text-foreground" : "text-ink-muted"
                    )}
                  >
                    <span
                      className={cn(
                        "inline-block h-1.5 w-1.5 shrink-0 translate-y-[-1px] rounded-full",
                        isLastRunning ? "bg-primary" : "bg-border-strong"
                      )}
                    />
                    <span className="shrink-0 text-[10px] font-semibold text-primary/90">
                      {st.stage}
                    </span>
                    <span dir="ltr" className="min-w-0 flex-1 break-words text-left">
                      {st.detail}
                    </span>
                    <span className="shrink-0 text-[9px] text-ink-muted/60 tabular-nums">
                      {st.time.replace(" IRST", "")}
                    </span>
                  </div>
                );
              })}
            </div>
          )}

          {/* Executed tool chips */}
          {approvedSteps.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
              {approvedSteps.map((st) => (
                <button
                  key={st.step_id}
                  type="button"
                  onClick={() => task && onInspectTask?.(task)}
                  className="inline-flex min-h-11 items-center gap-1.5 rounded-md border border-border-subtle bg-surface px-2 text-[10px] text-primary hover:border-primary/50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9"
                >
                  <Wrench className="h-2.5 w-2.5" />
                  <span>{st.tool_name}</span>
                  {st.risk_level && (
                    <span className="rounded border border-border-subtle bg-surface-elevated px-1 py-0.5 text-[9px] uppercase text-ink-secondary">
                      {st.risk_level}
                    </span>
                  )}
                </button>
              ))}
            </div>
          )}

          {/* Verification evidence */}
          {verification && (verification.summary || verification.evidence?.length) && (
            <div className="space-y-1 text-[10px] text-ink-secondary">
              <div className="font-semibold text-primary">
                {verification.verified ? "VERIFIED EVIDENCE" : "VERIFICATION"}
              </div>
              {verification.summary && <p dir="ltr">{verification.summary}</p>}
              {verification.evidence && verification.evidence.length > 0 && (
                <ul className="space-y-0.5 text-ink-muted">
                  {verification.evidence.map((ev, i) => (
                    <li key={i} className="truncate">
                      · {ev}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}

          {/* Grounded RAG / Kiwix sources */}
          {sources.length > 0 && (
            <div className="space-y-1 text-[10px]">
              <div className="inline-flex items-center gap-1 text-ink-secondary">
                <Database className="h-3 w-3 text-primary" />
                <span>SOURCES ({sources.length})</span>
              </div>
              <ul className="space-y-0.5 text-ink-muted">
                {sources.slice(0, 6).map((src, i) => (
                  <li key={i} className="truncate">
                    · {src.title || src.source || "source"}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {groundedNotes.length > 0 && (
            <div className="space-y-0.5 text-[10px] text-ink-muted">
              {groundedNotes.slice(0, 4).map((note, i) => (
                <p key={i} dir="ltr" className="truncate">
                  {note}
                </p>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
});

const AzarkUserMessage = memo(function AzarkUserMessage() {
  const rawMessage = useAuiState((s) => s.message);
  const azarkMsg = (rawMessage?.metadata?.custom as { azarkMessage?: ChatMessage } | undefined)
    ?.azarkMessage;

  const fallbackText = rawMessage.content
    .filter((p): p is { type: "text"; text: string } => p.type === "text")
    .map((p) => p.text)
    .join("\n");
  const text = (azarkMsg?.text || fallbackText || "").trim();

  return (
    <MessagePrimitive.Root dir="ltr" className="mx-auto flex w-full max-w-3xl items-start justify-end gap-3 px-4 py-2">
      <div className="flex min-w-0 max-w-[82%] flex-col items-end gap-1">
        <div className="rounded-2xl border border-border-subtle bg-surface-elevated px-4 py-2.5 text-[14px] leading-relaxed text-foreground">
          <p
            dir="ltr"
            className="whitespace-pre-wrap break-words font-sans text-left"
          >
            {text}
          </p>
        </div>
        {azarkMsg?.time && (
          <span dir="ltr" className="px-1 font-mono text-[10px] text-ink-muted tabular-nums">
            {azarkMsg.time}
          </span>
        )}
      </div>

      <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-border-strong bg-surface-elevated text-foreground">
        <User className="h-3.5 w-3.5" />
      </div>
    </MessagePrimitive.Root>
  );
});

const AzarkAssistantMessage = memo(function AzarkAssistantMessage() {
  const {
    isSending,
    liveSteps,
    inspectedTaskId,
    onInspectTask,
    onRetryTask,
    onResumeTask,
    onCancelTask,
  } = useContext(AzarkThreadActionsContext);
  const rawMessage = useAuiState((s) => s.message);
  const azarkMsg = (rawMessage?.metadata?.custom as { azarkMessage?: ChatMessage } | undefined)
    ?.azarkMessage;

  const isRunningSlot = rawMessage?.status?.type === "running";

  const fallbackText = rawMessage.content
    .filter((p): p is { type: "text"; text: string } => p.type === "text")
    .map((p) => p.text)
    .join("\n");
  const rawText = (azarkMsg?.text || fallbackText || "").trim();

  const { body, groundedNotes, textVerified } = useMemo(
    () => sanitizeDisplayText(rawText),
    [rawText]
  );
  const displayBlocks = useMemo(() => (body ? splitReadableBlocks(body) : []), [body]);

  // Synthetic upcoming message created by @assistant-ui while isRunning=true:
  // Render a single unified Gemini-style live ExecutionTrace instead of an empty bubble.
  if (isRunningSlot && !rawText && !azarkMsg?.task) {
    return (
      <MessagePrimitive.Root dir="ltr" className="mx-auto flex w-full max-w-3xl items-start gap-3 px-4 py-2.5">
        <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-primary/35 bg-surface text-primary">
          <Bot className="h-3.5 w-3.5" />
        </div>
        <div className="min-w-0 flex-1 py-0.5">
          <ExecutionTrace
            isRunning
            steps={liveSteps}
            approvedSteps={[]}
            sources={[]}
            groundedNotes={[]}
            isVerified={false}
          />
        </div>
      </MessagePrimitive.Root>
    );
  }

  const task = azarkMsg?.task;
  const approvedSteps = task?.validated_plan?.approved_steps ?? [];
  const thinkingSteps = azarkMsg?.thinkingSteps ?? [];
  const sources = azarkMsg?.sources ?? [];
  const verification = task?.verification;
  const isVerified = Boolean(verification?.verified) || textVerified;
  const runtimeError = task?.error_message || null;
  const needsApproval = task?.state === "PAUSED_FOR_APPROVAL";
  const isInspected = Boolean(task && inspectedTaskId && task.task_id === inspectedTaskId);

  const hasTrace =
    thinkingSteps.length > 0 ||
    approvedSteps.length > 0 ||
    sources.length > 0 ||
    groundedNotes.length > 0 ||
    Boolean(verification?.evidence?.length || verification?.summary);

  return (
    <MessagePrimitive.Root dir="ltr" className="group mx-auto flex w-full max-w-3xl items-start gap-3 px-4 py-2.5">
      <div
        className={cn(
          "mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-md border transition-colors",
          isInspected
            ? "border-primary/60 bg-primary/15 text-primary"
            : "border-primary/25 bg-surface text-primary"
        )}
      >
        <Bot className="h-3.5 w-3.5" />
      </div>

      <div className="min-w-0 flex-1 space-y-2">
        {/* Gemini-style Trace positioned cleanly ABOVE the final answer */}
        {hasTrace && (
          <ExecutionTrace
            isRunning={false}
            steps={thinkingSteps}
            latencyMs={azarkMsg?.latencyMs}
            approvedSteps={approvedSteps}
            verification={verification}
            sources={sources}
            groundedNotes={groundedNotes}
            isVerified={isVerified}
            task={task}
            onInspectTask={onInspectTask}
          />
        )}

        {/* Editorial Markdown + Isolated LTR File/Git Listing Blocks */}
        {displayBlocks.length > 0 && (
          <div className="space-y-2.5">
            {displayBlocks.map((blk, blkIdx) =>
              blk.kind === "ltr_listing" ? (
                <pre
                  key={blkIdx}
                  dir="ltr"
                  className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-xl border border-border-subtle bg-surface px-3.5 py-2.5 font-mono text-[11px] leading-6 text-ink-secondary"
                >
                  {blk.content}
                </pre>
              ) : (
          <div
            key={blkIdx}
            dir="ltr"
            className="prose max-w-none break-words font-sans text-[14px] leading-7 text-foreground prose-p:text-foreground prose-li:text-foreground prose-strong:text-foreground prose-code:text-primary"
          >
            <ReactMarkdown
              remarkPlugins={[remarkGfm]}
              components={{
                p: ({ children }) => (
                  <p
                    dir="ltr"
                    className="mb-2.5 last:mb-0 break-words text-left"
                  >
                    {children}
                  </p>
                ),
                li: ({ children }) => (
                  <li
                    dir="ltr"
                    className="break-words text-left"
                  >
                    {children}
                  </li>
                ),
                ul: ({ children }) => <ul className="mb-2.5 list-disc space-y-1 ps-5">{children}</ul>,
                ol: ({ children }) => <ol className="mb-2.5 list-decimal space-y-1 ps-5">{children}</ol>,
                a: ({ href, children }) => (
                  <a
                    href={href}
                    target="_blank"
                    rel="noreferrer"
                    className="text-primary underline underline-offset-2"
                  >
                    {children}
                  </a>
                ),
                pre: ({ children }) => {
                  const raw =
                    React.isValidElement<{ children?: React.ReactNode }>(children) &&
                    typeof children.props?.children === "string"
                      ? children.props.children
                      : "";
                  return (
                    <div dir="ltr" className="my-3 overflow-hidden rounded-xl border border-border-subtle bg-surface">
                      <div className="flex items-center justify-between border-b border-border-subtle bg-canvas px-3 py-1.5">
                        <span className="font-mono text-[10px] uppercase tracking-wider text-ink-muted">
                          CODE
                        </span>
                        {raw && <CopyCodeButton code={raw} />}
                      </div>
                      <pre dir="ltr" className="overflow-x-auto p-3.5 font-mono text-xs leading-6 text-foreground text-left">
                        {children}
                      </pre>
                    </div>
                  );
                },
                code: ({ className, children }) => {
                  const isBlock = Boolean(className && className.includes("language-"));
                  if (isBlock) {
                    return <code className={className}>{children}</code>;
                  }
                  return (
                    <code
                      dir="ltr"
                      className="inline-block rounded border border-border-subtle bg-surface px-1.5 py-0.5 font-mono text-[12px] text-primary"
                    >
                      {children}
                    </code>
                  );
                },
                table: ({ children }) => (
                  <div dir="ltr" className="my-3 overflow-x-auto rounded-xl border border-border-subtle">
                    <table className="w-full text-left font-mono text-xs">{children}</table>
                  </div>
                ),
                th: ({ children }) => (
                  <th className="border-b border-border-subtle bg-surface px-3 py-2 text-ink-secondary">
                    {children}
                  </th>
                ),
                td: ({ children }) => (
                  <td className="border-b border-border-subtle px-3 py-2 text-foreground">{children}</td>
                ),
              }}
            >
              {blk.content}
            </ReactMarkdown>
          </div>
              )
            )}
          </div>
        )}

        {/* Runtime Error Card with Safe Retry */}
        {runtimeError && (
          <div
            dir="ltr"
            className="rounded-xl border border-accent-danger/35 bg-accent-danger/10 p-3 font-mono text-xs"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 font-semibold text-accent-danger">
                <AlertTriangle className="h-3.5 w-3.5" />
                <span>RUNTIME ERROR</span>
              </span>
              {task && onRetryTask && (
                <button
                  type="button"
                  disabled={isSending}
                  onClick={() => void onRetryTask(task.task_id)}
                  className="inline-flex items-center gap-1 rounded-md border border-border-strong bg-surface px-2.5 py-1 text-[10px] text-foreground hover:border-primary/50 hover:text-primary disabled:opacity-50 cursor-pointer"
                >
                  <RotateCcw className="h-3 w-3" />
                  <span>Safe Retry</span>
                </button>
              )}
            </div>
            <p dir="ltr" className="mt-1.5 break-words text-[11px] text-accent-danger">
              {runtimeError}
            </p>
          </div>
        )}

        {/* AI Elements Confirmation Card when paused at PolicyGate */}
        {task && needsApproval && onResumeTask && onCancelTask && (
          <ApprovalActionCard
            task={task}
            disabled={isSending}
            onResumeTask={onResumeTask}
            onCancelTask={onCancelTask}
          />
        )}

        {/* Subtle Footer Action Bar */}
        <ActionBarPrimitive.Root
          hideWhenRunning
          className="flex flex-wrap items-center gap-1 pt-0.5 opacity-80 transition-opacity group-hover:opacity-100 motion-reduce:transition-none"
        >
          <ActionBarPrimitive.Copy className="inline-flex items-center gap-1 rounded-md px-2 py-1 font-mono text-[10px] text-ink-muted transition-colors hover:bg-surface-elevated hover:text-foreground cursor-pointer">
            <Copy className="h-3 w-3" />
            <span>Copy</span>
          </ActionBarPrimitive.Copy>

          {body.length > 0 && (
            <SpeakReplyButton msgId={rawMessage.id} text={body} />
          )}

          {task && onInspectTask && (
            <button
              type="button"
              onClick={() => onInspectTask(task)}
              className={cn(
                "inline-flex items-center gap-1 rounded-md px-2 py-1 font-mono text-[10px] transition-colors cursor-pointer",
                isInspected
                  ? "bg-primary/15 text-primary"
                  : "text-ink-muted hover:bg-surface-elevated hover:text-foreground"
              )}
            >
              <PanelRightOpen className="h-3 w-3" />
              <span>Inspect</span>
            </button>
          )}

          {azarkMsg?.time && (
            <span dir="ltr" className="ms-auto font-mono text-[10px] text-ink-muted/70 tabular-nums">
              {azarkMsg.agent || "OPERATOR"} · {azarkMsg.time}
            </span>
          )}
        </ActionBarPrimitive.Root>
      </div>
    </MessagePrimitive.Root>
  );
});

export default function AzarkAssistantThread({
  threads,
  activeThreadId,
  messages,
  isSending,
  liveSteps,
  inspectedTaskId,
  showThreadSidebar,
  onSelectThread,
  onCreateThread,
  onDeleteThread,
  onSendInstruction,
  onInspectTask,
  onRetryTask,
  onResumeTask,
  onCancelTask,
  footerSlot,
}: AzarkAssistantThreadProps) {
  const convertMessage = useCallback((msg: ChatMessage): ThreadMessageLike => {
    return {
      id: msg.id,
      role: msg.sender === "user" ? "user" : "assistant",
      content: [{ type: "text", text: msg.text }],
      metadata: {
        custom: {
          azarkMessage: msg,
        },
      },
    };
  }, []);

  const handleNew = useCallback(
    async (appendMessage: AppendMessage) => {
      const text = appendMessage.content
        .filter((part): part is { type: "text"; text: string } => part.type === "text")
        .map((part) => part.text)
        .join("\n")
        .trim();
      if (!text) return;
      await onSendInstruction(text);
    },
    [onSendInstruction]
  );

  const threadListData = useMemo(
    () =>
      threads.map((t) => ({
        status: "regular" as const,
        id: t.id,
        title: t.title,
      })),
    [threads]
  );

  const runtime = useExternalStoreRuntime<ChatMessage>({
    isRunning: isSending,
    messages,
    convertMessage,
    onNew: handleNew,
    adapters: {
      threadList: {
        threadId: activeThreadId,
        threads: threadListData,
        onSwitchToNewThread: onCreateThread,
        onSwitchToThread: onSelectThread,
        onDelete: onDeleteThread,
      },
    },
  });

  const actionsCtx = useMemo<AzarkThreadActionsContextValue>(
    () => ({
      isSending,
      liveSteps,
      inspectedTaskId,
      onInspectTask,
      onRetryTask,
      onResumeTask,
      onCancelTask,
    }),
    [isSending, liveSteps, inspectedTaskId, onInspectTask, onRetryTask, onResumeTask, onCancelTask]
  );

  // Only show standalone trace when resuming/retrying an assistant task (where @assistant-ui has no upcoming slot)
  const needsFallbackTrace =
    isSending && messages.length > 0 && messages[messages.length - 1]?.sender !== "user";

  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <AzarkThreadActionsContext.Provider value={actionsCtx}>
        <div dir="ltr" className="flex min-h-0 min-w-0 flex-1 overflow-hidden bg-canvas">
          {/* Collapsible Thread List Sidebar */}
          {showThreadSidebar && (
            <ThreadListPrimitive.Root aria-label="Conversation list" className="flex w-[min(13rem,42vw)] shrink-0 flex-col border-e border-border-subtle bg-surface-subtle">
              <div className="flex items-center justify-between border-b border-border-subtle/80 px-3 py-2">
                <span className="font-mono text-[10px] font-semibold uppercase tracking-[0.14em] text-ink-muted">
                  THREADS ({threads.length})
                </span>
                <ThreadListPrimitive.New className="inline-flex h-6 items-center gap-1 rounded-md border border-primary/35 bg-primary/10 px-2 font-mono text-[10px] font-semibold text-primary transition-colors hover:bg-primary/20 cursor-pointer">
                  <MessageSquarePlus className="h-3 w-3" />
                  <span>New</span>
                </ThreadListPrimitive.New>
              </div>

              <div className="flex-1 space-y-1 overflow-y-auto p-2">
                <ThreadListPrimitive.Items>
                  {({ threadListItem }) => {
                    const isActive = threadListItem.id === activeThreadId;
                    return (
                      <ThreadListItemPrimitive.Root
                        className={cn(
                          "group flex items-center justify-between gap-1.5 rounded-lg border px-2.5 py-2 transition-colors",
                          isActive
                            ? "border-primary/35 bg-surface-elevated text-foreground"
                            : "border-transparent text-ink-secondary hover:bg-surface hover:text-foreground"
                        )}
                      >
                        <ThreadListItemPrimitive.Trigger className="flex min-w-0 flex-1 items-center gap-2 text-start cursor-pointer">
                          <MessageSquare
                            className={cn(
                              "h-3.5 w-3.5 shrink-0",
                              isActive ? "text-primary" : "text-ink-muted"
                            )}
                          />
                          <span dir="ltr" className="truncate font-sans text-xs">
                            <ThreadListItemPrimitive.Title
                              fallback="New Conversation"
                            />
                          </span>
                        </ThreadListItemPrimitive.Trigger>

                        {threads.length > 1 && (
                          <ThreadListItemPrimitive.Delete
                            title="Delete thread"
                            className="shrink-0 rounded p-1 text-ink-muted opacity-0 transition-opacity hover:bg-accent-danger/15 hover:text-accent-danger group-hover:opacity-100 cursor-pointer"
                          >
                            <Trash2 className="h-3 w-3" />
                          </ThreadListItemPrimitive.Delete>
                        )}
                      </ThreadListItemPrimitive.Root>
                    );
                  }}
                </ThreadListPrimitive.Items>
              </div>
            </ThreadListPrimitive.Root>
          )}

          {/* Main Stick-to-Bottom Thread Viewport */}
          <ThreadPrimitive.Root className="relative flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-canvas">
            <ThreadPrimitive.Viewport
              autoScroll
              aria-label="Conversation messages"
              className="relative flex min-h-0 flex-1 flex-col overflow-y-auto scroll-smooth pt-4 motion-reduce:scroll-auto"
            >
              <ThreadPrimitive.Empty>
                <div className="mx-auto my-auto flex w-full max-w-2xl flex-col items-center justify-center px-6 py-12 text-center">
                  <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-primary/30 bg-surface text-primary">
                    <Sparkles className="h-5 w-5" />
                  </div>
                  <h3 className="mt-4 font-sans text-base font-semibold text-foreground">
                    New AZARK Operator Session
                  </h3>
                  <p className="mt-1.5 max-w-md font-sans text-xs leading-relaxed text-ink-muted">
                    Choose a Quick Command below or write a clear English instruction. All execution follows OBSERVE → UNDERSTAND → DIAGNOSE → VERIFY under fail-closed PolicyGate.
                  </p>
                </div>
              </ThreadPrimitive.Empty>

              <ThreadPrimitive.Messages
                components={{
                  UserMessage: AzarkUserMessage,
                  AssistantMessage: AzarkAssistantMessage,
                }}
              />

              {needsFallbackTrace && (
                <div className="mx-auto flex w-full max-w-3xl items-start gap-3 px-4 py-2.5">
                  <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-primary/35 bg-surface text-primary">
                    <Bot className="h-3.5 w-3.5" />
                  </div>
                  <div className="min-w-0 flex-1 py-0.5">
                    <ExecutionTrace
                      isRunning
                      steps={liveSteps}
                      approvedSteps={[]}
                      sources={[]}
                      groundedNotes={[]}
                      isVerified={false}
                    />
                  </div>
                </div>
              )}

              {/* Sticky Footer */}
              <ThreadPrimitive.ViewportFooter className="sticky bottom-0 z-10 mt-auto flex flex-col bg-gradient-to-t from-canvas via-canvas/95 to-transparent pt-3">
                <div className="pointer-events-none flex justify-center pb-1.5">
                  <ThreadPrimitive.ScrollToBottom className="pointer-events-auto inline-flex h-7 items-center gap-1.5 rounded-full border border-border-strong bg-surface/95 px-3 font-mono text-[10px] text-foreground shadow-lg transition-all hover:border-primary/50 hover:text-primary disabled:pointer-events-none disabled:opacity-0 cursor-pointer">
                    <ArrowDown className="h-3 w-3" />
                    <span>Jump to latest</span>
                  </ThreadPrimitive.ScrollToBottom>
                </div>
                {footerSlot}
              </ThreadPrimitive.ViewportFooter>
            </ThreadPrimitive.Viewport>
          </ThreadPrimitive.Root>
        </div>
      </AzarkThreadActionsContext.Provider>
    </AssistantRuntimeProvider>
  );
}
