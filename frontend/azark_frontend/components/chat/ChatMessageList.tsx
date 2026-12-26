"use client";

import { toast } from "sonner";

import React, {useEffect, useRef, useState, useMemo, memo, useId} from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  Activity,
  AlertTriangle,
  Bot,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  Database,
  PanelRightOpen,
  RotateCcw,
  Loader2,
  Square,
  User,
  Volume2,
  Wrench,
} from "lucide-react";
import { useVoicePlayback, voiceController } from "@/lib/voice/voiceController";
import type { ChatMessage } from "@/types/chat";
import type { OperatorTaskRecord } from "@/services/operatorApi";
import { StatusBadge } from "@/components/ui/primitives";
import ApprovalActionCard from "./ApprovalActionCard";
import { cn } from "@/lib/ui/cn";

export interface LiveProgressStep {
  time: string;
  stage: string;
  detail: string;
}

interface ChatMessageListProps {
  messages: ChatMessage[];
  isSending?: boolean;
  liveSteps?: LiveProgressStep[];
  inspectedTaskId?: string | null;
  onInspectTask?: (task: OperatorTaskRecord) => void;
  onRetryTask?: (taskId: string) => Promise<void>;
  onResumeTask?: (taskId: string) => Promise<void>;
  onCancelTask?: (taskId: string) => Promise<void>;
}

const RTL_SCRIPT_RE = /[\u0600-\u06FF]/;
const FILE_LIST_LINE_RE = /^\s*(?:📁|📄|[-*]\s+[./\w-]+\.[a-zA-Z0-9]+)/;
const GROUNDED_HEADER_RE = /^\s*(?:Related project-memory documents|Grounded (?:project )?memory)/i;
const GROUNDED_TRACE_RE = /^\s*\[(?:code_ast|neo4j_graph|qdrant|kiwix)\b/;

function splitBidiBlocks(rawText: string): {
  blocks: Array<{ kind: "markdown" | "ltr_listing"; content: string; isRtl: boolean }>;
  isVerified: boolean;
  groundedNotes: string[];
} {
  let isVerified = false;
  let inGroundedSection = false;
  const lines: string[] = [];
  const groundedNotes: string[] = [];

  for (const line of rawText.split("\n")) {
    const trimmed = line.trim();
    if (
      trimmed.startsWith("Verification: Independent verification passed") ||
      trimmed.startsWith("[VERIFIED]: Independent verification passed")
    ) {
      isVerified = true;
      inGroundedSection = false;
      continue;
    }
    if (trimmed.startsWith("[RUNTIME ERROR]:")) {
      inGroundedSection = false;
      continue;
    }
    if (GROUNDED_HEADER_RE.test(trimmed)) {
      inGroundedSection = true;
      continue;
    }
    if (GROUNDED_TRACE_RE.test(trimmed)) {
      groundedNotes.push(trimmed);
      inGroundedSection = true;
      continue;
    }
    if (inGroundedSection) {
      if (trimmed === "") {
        inGroundedSection = false;
      } else {
        groundedNotes.push(trimmed);
      }
      continue;
    }
    lines.push(line);
  }

  // Group contiguous file-listing lines into explicit LTR blocks so dotfiles never flip in RTL
  const blocks: Array<{ kind: "markdown" | "ltr_listing"; content: string; isRtl: boolean }> = [];
  let mdBuffer: string[] = [];
  let ltrBuffer: string[] = [];

  const flushMd = () => {
    const joined = mdBuffer.join("\n").trim();
    if (joined) {
      blocks.push({ kind: "markdown", content: joined, isRtl: RTL_SCRIPT_RE.test(joined) });
    }
    mdBuffer = [];
  };

  const flushLtr = () => {
    const joined = ltrBuffer.join("\n").trim();
    if (joined) {
      blocks.push({ kind: "ltr_listing", content: joined, isRtl: false });
    }
    ltrBuffer = [];
  };

  const gitStatusLineRe = /^\s*(?:[MADRCU?!]{1,2}\s+\S+|\.\.\.\/.+\|\s+\d+|\d+\s+files?\s+changed)/;
  for (const line of lines) {
    if (FILE_LIST_LINE_RE.test(line) || gitStatusLineRe.test(line)) {
      flushMd();
      ltrBuffer.push(line);
    } else {
      flushLtr();
      mdBuffer.push(line);
    }
  }
  flushLtr();
  flushMd();

  return { blocks, isVerified, groundedNotes };
}

const CopyCodeButton = memo(function CopyCodeButton({ code }: { code: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      onClick={() => {
        void navigator.clipboard?.writeText(code);
        setCopied(true);
        setTimeout(() => setCopied(false), 1400);
      }}
      className="inline-flex items-center gap-1 rounded border border-border-subtle bg-surface px-1.5 py-0.5 font-mono text-[10px] text-ink-muted hover:border-cyan-accent/50 hover:text-cyan-accent cursor-pointer"
    >
      {copied ? <Check className="h-3 w-3 text-lime-accent" /> : <Copy className="h-3 w-3" />}
      <span>{copied ? "Copied" : "Copy"}</span>
    </button>
  );
});

const SpeakMessageButton = memo(function SpeakMessageButton({
  text,
}: {
  text: string;
}) {
  const sourceId = useId();
  const playback = useVoicePlayback();

  const isThisSource = playback.sourceId === sourceId;
  const isLoading = isThisSource && playback.status === "synthesizing";
  const isPlaying = isThisSource && playback.status === "speaking";

  const handleToggle = async () => {
    try {
      await voiceController.toggleSpeak(text, { sourceId, language: "auto" });
    } catch (err) {
      toast.error(
        err instanceof Error ? err.message : "Local speech synthesis unavailable."
      );
    }
  };

  const b0 = Math.round(Math.max(25, (playback.levels[10] ?? 0.3) * 100));
  const b1 = Math.round(Math.max(30, (playback.levels[11] ?? 0.5) * 100));
  const b2 = Math.round(Math.max(25, (playback.levels[12] ?? 0.35) * 100));

  return (
    <button
      type="button"
      onClick={() => void handleToggle()}
      title={isPlaying ? "Stop speaking" : isLoading ? "Synthesizing..." : "Listen to reply"}
      className={cn(
        "inline-flex items-center gap-1.5 rounded border px-1.5 py-0.5 font-mono text-[10px] transition-colors cursor-pointer",
        isPlaying
          ? "border-primary/50 bg-primary/10 text-primary"
          : isLoading
            ? "border-primary/45 bg-primary/10 text-primary"
            : "border-border-subtle bg-surface text-ink-muted hover:border-primary/45 hover:text-primary"
      )}
    >
      {isLoading ? (
        <Loader2 className="h-3 w-3 animate-spin" />
      ) : isPlaying ? (
        <span dir="ltr" className="inline-flex h-3 items-end gap-[2px]">
          <span className="w-[2px] rounded-full bg-primary transition-[height] duration-75" style={{ height: `${b0}%` }} />
          <span className="w-[2px] rounded-full bg-primary transition-[height] duration-75" style={{ height: `${b1}%` }} />
          <span className="w-[2px] rounded-full bg-primary transition-[height] duration-75" style={{ height: `${b2}%` }} />
        </span>
      ) : (
        <Volume2 className="h-3 w-3" />
      )}
      <span>
        {isPlaying ? "Speaking" : isLoading ? "Synthesizing" : "Listen"}
      </span>
    </button>
  );
});

const ChatMessageRow = memo(function ChatMessageRow({
  msg,
  isSending,
  isInspected,
  onInspectTask,
  onRetryTask,
  onResumeTask,
  onCancelTask,
}: {
  msg: ChatMessage;
  isSending?: boolean;
  isInspected: boolean;
  onInspectTask?: (task: OperatorTaskRecord) => void;
  onRetryTask?: (taskId: string) => Promise<void>;
  onResumeTask?: (taskId: string) => Promise<void>;
  onCancelTask?: (taskId: string) => Promise<void>;
}) {
  const isUser = msg.sender === "user";
  const task = msg.task;
  const [showSources, setShowSources] = useState(false);
  const [showGroundedNotes, setShowGroundedNotes] = useState(false);

  const { blocks, isVerified: textVerified, groundedNotes } = useMemo(() => splitBidiBlocks(msg.text), [msg.text]);
  const isVerified = Boolean(task?.verification?.verified) || textVerified;
  const approvedSteps = task?.validated_plan?.approved_steps ?? [];
  const runtimeError = task?.error_message || null;
  const needsApproval = task?.state === "PAUSED_FOR_APPROVAL";

  return (
    <div
      className={cn(
        "mx-auto flex w-full max-w-3xl min-w-0 items-start gap-3",
        isUser ? "flex-row-reverse" : "flex-row"
      )}
    >
      <div
        className={cn(
          "flex h-7 w-7 shrink-0 items-center justify-center rounded-md border font-mono text-xs font-semibold",
          isUser
            ? "border-border-strong bg-surface-elevated text-foreground"
            : "border-primary/30 bg-surface text-primary"
        )}
      >
        {isUser ? <User className="h-4 w-4" /> : <Bot className="h-4 w-4" />}
      </div>

      <div className={cn("flex min-w-0 max-w-[85%] flex-col space-y-1.5", isUser ? "items-end" : "items-start")}>
        {/* Metadata Header */}
        <div dir="ltr" className="flex flex-wrap items-center gap-1.5 font-mono text-[10px] text-ink-muted tabular-nums">
          <span className="font-semibold text-ink-secondary">
            {(() => {
              const rawAgent = msg.agent || (isUser ? "OPERATOR" : "HERMES CORE");
              if (rawAgent.toUpperCase() === "OPERATOR_LITE_3B") {
                const activeModel = task?.understanding?.model_used;
                return activeModel && !activeModel.toLowerCase().includes("3b")
                  ? activeModel
                  : "AZARK OPERATOR";
              }
              return rawAgent;
            })()}
          </span>
          {msg.time && (
            <>
              <span>·</span>
              <span>{msg.time}</span>
            </>
          )}
          {msg.route && (
            <StatusBadge
              tone={
                msg.route.includes("FAILED")
                  ? "rose"
                  : msg.route.includes("COMPLETED")
                    ? "emerald"
                    : "neutral"
              }
            >
              {msg.route.includes("FAILED") ? (
                <AlertTriangle className="me-1 inline h-3 w-3" aria-hidden="true" />
              ) : msg.route.includes("COMPLETED") ? (
                <CheckCircle2 className="me-1 inline h-3 w-3" aria-hidden="true" />
              ) : (
                <Activity className="me-1 inline h-3 w-3" aria-hidden="true" />
              )}
              {msg.route}
            </StatusBadge>
          )}
          {msg.retrievalStatus === "grounded" && (
            <StatusBadge tone="emerald" dot>
              GROUNDED
            </StatusBadge>
          )}
          {isVerified && (
            <span className="inline-flex items-center gap-1 rounded border border-primary/35 bg-primary/10 px-1.5 py-0.5 text-[9px] text-primary">
              <CheckCircle2 className="h-2.5 w-2.5" />
              <span>VERIFIED</span>
            </span>
          )}
          {!isUser && task && onInspectTask && (
            <button
              type="button"
              onClick={() => onInspectTask(task)}
              className={cn(
                "inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[9px] uppercase transition-colors cursor-pointer",
                isInspected
                  ? "border-cyan-accent/60 bg-cyan-accent/15 text-cyan-accent"
                  : "border-border-subtle bg-surface text-ink-muted hover:border-cyan-accent/40 hover:text-cyan-accent"
              )}
            >
              <PanelRightOpen className="h-2.5 w-2.5" />
              <span>Inspect</span>
            </button>
          )}
          {!isUser && msg.text.trim().length > 0 && (
            <SpeakMessageButton text={msg.text} />
          )}
        </div>

        {/* Message Surface */}
        <div
          className={cn(
            "w-full min-w-0 max-w-full overflow-hidden rounded-xl border px-4 py-3 text-sm leading-relaxed",
            isUser
              ? "border-border-strong bg-surface-elevated text-foreground"
              : isInspected
                ? "border-primary/45 bg-surface text-foreground"
                : "border-border-subtle bg-surface text-foreground"
          )}
        >
          {/* Compact Dodaios-style ActionCard tool chips strip */}
          {!isUser && approvedSteps.length > 0 && (
            <div dir="ltr" className="mb-2.5 flex flex-wrap items-center gap-1.5 border-b border-border-subtle pb-2">
              {approvedSteps.map((st) => (
                <button
                  key={st.step_id}
                  type="button"
                  onClick={() => task && onInspectTask?.(task)}
                  className="inline-flex min-h-11 items-center gap-1.5 rounded-md border border-border-subtle bg-canvas px-2 font-mono text-[10px] text-ink-secondary hover:border-primary/45 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9"
                >
                  <Wrench className="h-3 w-3 text-primary" />
                  <span>{st.tool_name}</span>
                  {st.risk_level && (
                    <span className="rounded border border-border-subtle bg-surface px-1 py-0.5 text-[9px] uppercase text-ink-secondary">
                      {st.risk_level}
                    </span>
                  )}
                </button>
              ))}
            </div>
          )}

          {/* Markdown + Isolated LTR File-Listing Blocks */}
          <div className="space-y-2.5">
            {blocks.map((blk, idx) =>
              blk.kind === "ltr_listing" ? (
                <pre
                  key={idx}
                  dir="ltr"
                  className="max-h-[420px] overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border-subtle bg-canvas px-3.5 py-3 font-mono text-[11px] leading-6 text-ink-secondary"
                >
                  {blk.content}
                </pre>
              ) : (
                <div
                  key={idx}
                  dir="auto"
                  className="prose max-w-none break-words font-sans text-[13.5px] leading-6 text-foreground prose-p:text-foreground prose-li:text-foreground prose-strong:text-foreground prose-code:text-primary"
                >
                  <ReactMarkdown
                    remarkPlugins={[remarkGfm]}
                    components={{
                      p: ({ children }) => (
                        <p dir="auto" style={{ unicodeBidi: "plaintext" }} className="mb-2 last:mb-0 break-words text-start">
                          {children}
                        </p>
                      ),
                      li: ({ children }) => (
                        <li dir="auto" style={{ unicodeBidi: "plaintext" }} className="break-words text-start">
                          {children}
                        </li>
                      ),
                      ul: ({ children }) => <ul className="mb-2 list-disc space-y-1 ps-5">{children}</ul>,
                      ol: ({ children }) => <ol className="mb-2 list-decimal space-y-1 ps-5">{children}</ol>,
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
                          <div dir="ltr" className="my-2 overflow-hidden rounded-lg border border-border-strong bg-canvas">
                            <div className="flex items-center justify-between border-b border-border-subtle bg-surface px-2.5 py-1">
                              <span className="font-mono text-[10px] text-ink-muted">CODE</span>
                              {raw && <CopyCodeButton code={raw} />}
                            </div>
                            <pre className="overflow-x-auto p-3 font-mono text-xs leading-5 text-foreground">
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
                            className="inline-block rounded border border-border-subtle bg-canvas px-1.5 py-0.5 font-mono text-[11px] text-primary"
                          >
                            {children}
                          </code>
                        );
                      },
                      table: ({ children }) => (
                        <div dir="ltr" className="my-2 overflow-x-auto rounded-lg border border-border-subtle">
                          <table className="w-full text-left font-mono text-xs">{children}</table>
                        </div>
                      ),
                      th: ({ children }) => (
                        <th className="border-b border-border-subtle bg-surface px-2.5 py-1.5 text-ink-secondary">
                          {children}
                        </th>
                      ),
                      td: ({ children }) => (
                        <td className="border-b border-border-subtle/50 px-2.5 py-1.5 text-ink-primary">{children}</td>
                      ),
                    }}
                  >
                    {blk.content}
                  </ReactMarkdown>
                </div>
              )
            )}
          </div>

          {/* Dedicated Runtime Error Card with Safe Retry */}
          {!isUser && runtimeError && (
            <div
              dir="ltr"
              className="mt-2.5 rounded-lg border border-rose-accent/40 bg-rose-accent/10 p-3 font-mono text-xs"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1.5 font-semibold text-rose-accent">
                  <AlertTriangle className="h-3.5 w-3.5" />
                  <span>RUNTIME ERROR</span>
                </span>
                {task && onRetryTask && (
                  <button
                    type="button"
                    disabled={isSending}
                    onClick={() => void onRetryTask(task.task_id)}
                    className="inline-flex items-center gap-1 rounded border border-border-subtle bg-surface px-2 py-0.5 text-[10px] text-ink-primary hover:border-cyan-accent/50 hover:text-cyan-accent disabled:opacity-50 cursor-pointer"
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

          {/* Inline ApprovalActionCard when paused at PolicyGate */}
          {!isUser && task && needsApproval && onResumeTask && onCancelTask && (
            <ApprovalActionCard
              task={task}
              disabled={isSending}
              onResumeTask={onResumeTask}
              onCancelTask={onCancelTask}
            />
          )}

          {/* Dedicated Verification Evidence Card */}
          {!isUser && task?.verification && (task.verification.evidence?.length || task.verification.summary) && (
            <div
              dir="ltr"
              className={cn(
                "mt-2.5 rounded-lg border px-3 py-2 font-mono text-[11px]",
                task.verification.verified
                  ? "border-primary/25 bg-primary/[0.05] text-primary"
                  : "border-amber-accent/35 bg-amber-accent/[0.06] text-amber-accent"
              )}
            >
              <div className="flex flex-wrap items-center justify-between gap-1.5">
                <span className="inline-flex items-center gap-1.5 font-semibold">
                  <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
                  <span>
                    {task.verification.verified
                      ? "Independent Verification Passed"
                      : "Verification Status"}
                  </span>
                </span>
                {task.verification.checks_run && task.verification.checks_run.length > 0 && (
                  <span dir="ltr" className="text-[10px] opacity-80 tabular-nums">
                    {task.verification.checks_run.length} checks
                  </span>
                )}
              </div>
              {task.verification.evidence && task.verification.evidence.length > 0 && (
                <div dir="ltr" className="mt-1 break-words text-[10px] text-ink-secondary">
                  {task.verification.evidence.join(" · ")}
                </div>
              )}
            </div>
          )}

          {/* Collapsible Memory Trace (WorkDisclosure) */}
          {!isUser && groundedNotes.length > 0 && (
            <div dir="ltr" className="mt-2.5 border-t border-border-subtle pt-2">
              <button
                type="button"
                onClick={() => setShowGroundedNotes((v) => !v)}
                aria-expanded={showGroundedNotes}
                className="inline-flex min-h-11 items-center gap-1.5 font-mono text-[10px] uppercase tracking-wider text-ink-muted hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9"
              >
                <Activity className="h-3 w-3 text-lime-accent" />
                <span>
                  {showGroundedNotes ? "▾" : "▸"}{" "}
                  {`Project Memory Trace (${groundedNotes.length})`}
                </span>
              </button>
              {showGroundedNotes && (
                <pre
                  dir="ltr"
                  className="mt-1.5 max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border-subtle bg-canvas p-2.5 font-mono text-[10px] leading-5 text-ink-secondary"
                >
                  {groundedNotes.join("\n")}
                </pre>
              )}
            </div>
          )}

          {/* Collapsible Grounded Sources Footer */}
          {msg.sources && msg.sources.length > 0 && (
            <div dir="ltr" className="mt-2.5 border-t border-border-subtle pt-2">
              <button
                type="button"
                onClick={() => setShowSources((v) => !v)}
                aria-expanded={showSources}
                className="inline-flex min-h-11 items-center gap-1.5 font-mono text-[10px] uppercase tracking-wider text-ink-muted hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9"
              >
                <Database className="h-3 w-3 text-cyan-accent" />
                <span>
                  {showSources ? "▾" : "▸"}{" "}
                  {`Retrieved Sources (${msg.sources.length})`}
                </span>
              </button>
              {showSources && (
                <div className="mt-1.5 grid grid-cols-1 gap-1">
                  {msg.sources.map((src, idx) => (
                    <div
                      key={idx}
                      dir="ltr"
                      className="flex items-center justify-between gap-2 rounded border border-border-subtle bg-canvas px-2 py-1 font-mono text-[10px] text-ink-secondary"
                    >
                      <span className="flex min-w-0 items-center gap-1.5 truncate">
                        {src.tier && (
                          <span className="shrink-0 rounded bg-surface px-1 py-0.5 text-[9px] uppercase text-ink-muted">
                            {src.tier}
                          </span>
                        )}
                        <span className="truncate text-primary">{src.source}</span>
                        {src.title && (
                          <span className="truncate text-ink-muted">· {src.title}</span>
                        )}
                      </span>
                      <span className="shrink-0 font-bold text-primary tabular-nums">
                        {(src.score * 100).toFixed(0)}%
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
});

const ChatMessageList = memo(function ChatMessageList({
  messages,
  isSending,
  liveSteps = [],
  inspectedTaskId,
  onInspectTask,
  onRetryTask,
  onResumeTask,
  onCancelTask,
}: ChatMessageListProps) {
  const isInitialState = messages.length === 1 && messages[0].id === "msg-init";
  const containerRef = useRef<HTMLDivElement | null>(null);
  const prevMsgCountRef = useRef<number>(messages.length);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const newMessageAdded = messages.length !== prevMsgCountRef.current;
    prevMsgCountRef.current = messages.length;

    const distanceFromBottom = container.scrollHeight - container.scrollTop - container.clientHeight;
    if (!newMessageAdded && distanceFromBottom > 180) {
      return;
    }

    const frameId = requestAnimationFrame(() => {
      const reduceMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
      container.scrollTo({
        top: container.scrollHeight,
        behavior: newMessageAdded && !reduceMotion ? "smooth" : "auto",
      });
    });
    return () => cancelAnimationFrame(frameId);
  }, [messages.length, isSending, liveSteps.length]);

  return (
    <div
      ref={containerRef}
      className={cn(
        "min-h-0 min-w-0 flex-1 overflow-x-hidden overflow-y-auto space-y-4 p-3 sm:p-4 motion-reduce:scroll-auto",
        isInitialState && "flex items-center justify-center"
      )}
    >
      {messages.map((msg) => (
        <ChatMessageRow
          key={msg.id}
          msg={msg}
          isSending={isSending}
          isInspected={Boolean(msg.task && msg.task.task_id === inspectedTaskId)}
          onInspectTask={onInspectTask}
          onRetryTask={onRetryTask}
          onResumeTask={onResumeTask}
          onCancelTask={onCancelTask}
        />
      ))}

      {isSending && (
        <div className="flex w-full min-w-0 items-start gap-2.5">
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-cyan-accent/40 bg-surface-elevated text-cyan-accent">
            <Bot className="h-4 w-4 animate-pulse" />
          </div>
          <div className="min-w-0 max-w-[82%] space-y-2 rounded-xl border border-cyan-accent/35 bg-surface-subtle p-3.5 text-xs">
            <div dir="ltr" className="flex items-center gap-2 font-mono text-cyan-accent">
              <Clock className="h-3.5 w-3.5 animate-spin" />
              <span>LIVE RUNTIME STREAM</span>
            </div>
            {liveSteps.length === 0 ? (
              <div dir="ltr" className="text-ink-secondary">
                Dispatching instruction to Nexus Core...
              </div>
            ) : (
              <div aria-label="Live execution timeline" className="space-y-1.5 border-t border-border-subtle pt-2">
                {liveSteps.map((step, idx) => {
                  const isLatest = idx === liveSteps.length - 1;
                  return (
                    <div
                      key={`${step.stage}-${idx}`}
                      className={cn(
                        "flex items-start gap-2 text-xs",
                        isLatest ? "font-medium text-ink-primary" : "text-ink-secondary opacity-75"
                      )}
                    >
                      <Activity
                        className={cn(
                          "mt-0.5 h-3.5 w-3.5 shrink-0",
                          isLatest ? "animate-pulse text-cyan-accent" : "text-lime-accent"
                        )}
                      />
                      <span dir="ltr" className="shrink-0 font-mono text-[10px] text-ink-muted tabular-nums">
                        {step.time} [{step.stage}]
                      </span>
                      <span dir="auto" className="min-w-0 flex-1 break-words">
                        {step.detail}
                      </span>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
});

export default ChatMessageList;
