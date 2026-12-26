"use client";

import { toast } from "sonner";

import React, { useState, useEffect, useCallback, useRef, memo } from "react";
import { Send, Loader2, Sparkles, RefreshCw, X, Pause, Cpu, Mic, Square } from "lucide-react";
import { transcribeVoiceAudio } from "@/services/voiceApi";
import { StatusBadge } from "@/components/ui/primitives";
import { Matrix } from "@/components/ui/matrix";
import { LiveWaveform } from "@/components/ui/live-waveform";
import { cn } from "@/lib/ui/cn";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { getChatInputCopy } from "@/lib/ui/chatCopy";
import { SegmentedControl } from "@/components/segmented-control";
import type { ChatDispatchMode } from "@/services/chatDispatchService";
import QuickCommands from "./QuickCommands";
import {
  fetchProactiveScenarios,
  sendProactiveScenarioFeedback,
  type ProactiveCycleResponse,
  type ProactiveScenarioCard,
} from "@/services/operatorApi";
import {
  clearPendingPrompt,
  peekPendingPrompt,
  preservePendingPrompt,
} from "@/lib/bff/authExpired";

interface ChatInputBarProps {
  onSend: (instruction: string) => Promise<void>;
  isSending: boolean;
  queuedPrompts?: Array<{ id: string; text: string }>;
  onRemoveQueuedPrompt?: (id: string) => void;
  onClearQueue?: () => void;
  isEmptyState?: boolean;
  executionMode: ChatDispatchMode;
  onExecutionModeChange: (mode: ChatDispatchMode) => void;
}

type BadgeTone = "emerald" | "amber" | "rose" | "cyan" | "neutral";

function mapBadgeTone(tone?: string, route?: string): BadgeTone {
  if (route === "SEC" || tone === "rose") return "rose";
  if (tone === "amber") return "amber";
  if (tone === "cyan") return "cyan";
  if (tone === "lime" || tone === "emerald") return "emerald";
  return "neutral";
}

function formatReflexBadge(cycle: ProactiveCycleResponse | null): string {
  if (!cycle) return "Probing...";
  const r = cycle.atlas_reflex;
  if (r.engine_mode === "atlas_reflex_tabpfn") {
    return `ATLAS · TabPFN (${r.labeled_rows})`;
  }
  if (r.engine_mode === "atlas_reflex_sklearn") {
    return `ATLAS · ML (${r.labeled_rows})`;
  }
  return `ATLAS · Cold-Start (${r.labeled_rows}/${r.min_rows_for_ml})`;
}

const ChatInputBar = memo(function ChatInputBar({
  onSend,
  isSending,
  queuedPrompts = [],
  onRemoveQueuedPrompt,
  onClearQueue,
  isEmptyState = false,
  executionMode,
  onExecutionModeChange,
}: ChatInputBarProps) {
  const { locale } = useAzarkLocale();
  const inputCopy = getChatInputCopy(locale);
  const [prompt, setPrompt] = useState("");
  const [showPresets, setShowPresets] = useState(false);
  const [showQuickCommands, setShowQuickCommands] = useState(isEmptyState);
  const [cycle, setCycle] = useState<ProactiveCycleResponse | null>(null);
  const [isLoadingCycle, setIsLoadingCycle] = useState(false);
  const [cycleError, setCycleError] = useState<string | null>(null);
  const [isHovered, setIsHovered] = useState(false);
  const [busyCardId, setBusyCardId] = useState<string | null>(null);
  const [isRecording, setIsRecording] = useState(false);
  const [isTranscribing, setIsTranscribing] = useState(false);
  const [recordingSeconds, setRecordingSeconds] = useState(0);
  const [voiceError, setVoiceError] = useState<string | null>(null);
  const [sttLang, setSttLang] = useState<"auto" | "en">("auto");
  const [autoSendVoice, setAutoSendVoice] = useState<boolean>(false);
  const [activeMicStream, setActiveMicStream] = useState<MediaStream | null>(null);

  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const audioChunksRef = useRef<Blob[]>([]);
  const recordingTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const discardRecordingRef = useRef(false);
  const promptInputRef = useRef<HTMLTextAreaElement | null>(null);

  const lastIdsRef = useRef<string[]>([]);
  const mountedRef = useRef(true);
  const isDispatchingRef = useRef(false);

  useEffect(() => {
    if (isEmptyState) setShowQuickCommands(true);
  }, [isEmptyState]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (recordingTimerRef.current) clearInterval(recordingTimerRef.current);
      if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
        mediaRecorderRef.current.stop();
      }
      mediaStreamRef.current?.getTracks().forEach((t) => t.stop());
    };
  }, []);

  // Restore a prompt preserved across an owner-session expiry / re-login.
  useEffect(() => {
    const saved = peekPendingPrompt();
    if (saved) {
      setPrompt((prev) => prev || saved);
    }
  }, []);

  // Persist the unsent draft continuously so a mid-session 401 (which
  // unmounts this shell behind the login gate) never loses typed text.
  // While a dispatch is in flight the empty-text clear is suppressed:
  // ChatConsole re-preserves the attempted prompt itself on a 401.
  useEffect(() => {
    if (prompt) {
      preservePendingPrompt(prompt);
    } else if (!isDispatchingRef.current) {
      clearPendingPrompt();
    }
  }, [prompt]);

  const cancelVoiceRecording = useCallback(() => {
    discardRecordingRef.current = true;
    if (recordingTimerRef.current) {
      clearInterval(recordingTimerRef.current);
      recordingTimerRef.current = null;
    }
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
      mediaRecorderRef.current.stop();
    }
    mediaStreamRef.current?.getTracks().forEach((t) => t.stop());
    mediaStreamRef.current = null;
    setActiveMicStream(null);
    setIsRecording(false);
    setRecordingSeconds(0);
  }, []);

  useEffect(() => {
    if (!isRecording) return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        ev.preventDefault();
        cancelVoiceRecording();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [isRecording, cancelVoiceRecording]);

  const toggleVoiceRecording = useCallback(async () => {
    setVoiceError(null);
    if (isRecording) {
      if (recordingTimerRef.current) {
        clearInterval(recordingTimerRef.current);
        recordingTimerRef.current = null;
      }
      discardRecordingRef.current = false;
      if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
        mediaRecorderRef.current.stop();
      }
      setActiveMicStream(null);
      setIsRecording(false);
      return;
    }

    if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
      setVoiceError("Microphone access is unavailable in this browser.");
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      mediaStreamRef.current = stream;
      setActiveMicStream(stream);
      audioChunksRef.current = [];
      discardRecordingRef.current = false;

      const preferredTypes = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus"];
      const mimeType =
        typeof MediaRecorder !== "undefined"
          ? preferredTypes.find((t) => MediaRecorder.isTypeSupported(t)) || ""
          : "";

      const recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
      mediaRecorderRef.current = recorder;

      recorder.ondataavailable = (ev: BlobEvent) => {
        if (ev.data && ev.data.size > 0) {
          audioChunksRef.current.push(ev.data);
        }
      };

      recorder.onstop = async () => {
        mediaStreamRef.current?.getTracks().forEach((t) => t.stop());
        mediaStreamRef.current = null;
        if (mountedRef.current) setActiveMicStream(null);
        const chunks = audioChunksRef.current;
        audioChunksRef.current = [];
        if (discardRecordingRef.current) {
          discardRecordingRef.current = false;
          return;
        }
        if (!chunks.length) return;

        const blob = new Blob(chunks, { type: recorder.mimeType || "audio/webm" });
        if (blob.size < 256) return;

        if (mountedRef.current) setIsTranscribing(true);
        try {
          const result = await transcribeVoiceAudio(blob, { language: sttLang });
          const text = (result.text || "").trim();
          if (mountedRef.current && text) {
            if (autoSendVoice) {
              setPrompt("");
              void onSend(text);
            } else {
              setPrompt((prev) => (prev.trim() ? `${prev.trim()} ${text}` : text));
            }
          } else if (mountedRef.current) {
            toast.info("No speech detected in recording.");
          }
        } catch (err) {
          if (mountedRef.current) {
            setVoiceError(
              err instanceof Error
                ? err.message
                : "Speech-to-text failed"
            );
          }
        } finally {
          if (mountedRef.current) setIsTranscribing(false);
        }
      };

      recorder.start(250);
      setRecordingSeconds(0);
      setIsRecording(true);
      recordingTimerRef.current = setInterval(() => {
        if (mountedRef.current) setRecordingSeconds((s) => s + 1);
      }, 1000);
    } catch (err) {
      setVoiceError(
        err instanceof Error
          ? err.message
          : "Microphone permission denied."
      );
    }
  }, [isRecording, sttLang, autoSendVoice, onSend]);

  const loadCycle = useCallback(
    async (opts?: { rotate?: boolean; useSystemOne?: boolean }) => {
      if (!mountedRef.current) return;
      setIsLoadingCycle(true);
      setCycleError(null);
      try {
        const exclude = opts?.rotate ? lastIdsRef.current : [];
        const data = await fetchProactiveScenarios({
          limit: 4,
          exclude,
          useSystemOne: Boolean(opts?.useSystemOne),
        });
        if (!mountedRef.current) return;
        setCycle(data);
        lastIdsRef.current = data.scenarios.map((s) => s.id);
      } catch (err) {
        if (!mountedRef.current) return;
        setCycleError(
          err instanceof Error
            ? err.message
            : "Live observer unavailable"
        );
      } finally {
        if (mountedRef.current) {
          setIsLoadingCycle(false);
        }
      }
    },
    []
  );

  // Fetch immediately when user opens the proactive panel
  useEffect(() => {
    if (showPresets && !cycle && !isLoadingCycle) {
      void loadCycle({ rotate: false, useSystemOne: false });
    }
  }, [showPresets, cycle, isLoadingCycle, loadCycle]);

  const isAutoPaused = isHovered || isSending || prompt.trim().length > 0;

  // Rolling proactive cycle timer (automatically pauses on hover, typing, sending, or hidden tab)
  useEffect(() => {
    if (!showPresets || isAutoPaused) return;
    const pollMs = Math.max(15, cycle?.recommended_poll_seconds ?? 25) * 1000;
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      void loadCycle({ rotate: true, useSystemOne: false });
    }, pollMs);
    return () => window.clearInterval(timer);
  }, [showPresets, isAutoPaused, cycle?.recommended_poll_seconds, loadCycle]);

  const handleSelectScenario = (card: ProactiveScenarioCard) => {
    setBusyCardId(card.id);
    const chosenPrompt = card.prompt_en;
    void sendProactiveScenarioFeedback(card, true)
      .then((res) => {
        if (!mountedRef.current) return;
        setCycle((prev) => (prev ? { ...prev, atlas_reflex: res.atlas_reflex } : prev));
      })
      .catch(() => {
        // Non-blocking feedback write
      });
    setPrompt(chosenPrompt);
    setShowPresets(false);
    promptInputRef.current?.focus();
    setBusyCardId(null);
  };

  const handleDismissScenario = async (card: ProactiveScenarioCard) => {
    setBusyCardId(card.id);
    try {
      await sendProactiveScenarioFeedback(card, false);
      await loadCycle({ rotate: true, useSystemOne: false });
    } catch {
      // Keep current state truthful if feedback fails
    } finally {
      if (mountedRef.current) {
        setBusyCardId(null);
      }
    }
  };

  const dispatchPrompt = async () => {
    if (!prompt.trim()) return;
    const text = prompt.trim();
    // Drop the continuously-saved draft before dispatch; on a 401 the
    // dispatcher re-preserves this exact text (see ChatConsole), and the
    // finally block below restores it into the box for an instant resend.
    clearPendingPrompt();
    isDispatchingRef.current = true;
    setPrompt("");
    try {
      await onSend(text);
    } finally {
      const preserved = peekPendingPrompt();
      isDispatchingRef.current = false;
      if (preserved === text) {
        setPrompt(text);
      }
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    await dispatchPrompt();
  };

  const handleSelectQuickCommand = (command: string) => {
    setPrompt(command);
    promptInputRef.current?.focus();
  };

  const handleToggleSttLanguage = () => {
    setSttLang((previous) => (previous === "auto" ? "en" : "auto"));
  };

  const scenarioCount = cycle?.scenarios.length ?? 0;

  return (
    <div dir="ltr" className="min-w-0 shrink-0 border-t border-border-subtle/80 bg-canvas">
      <QuickCommands
        open={showQuickCommands}
        onToggle={() => setShowQuickCommands((open) => !open)}
        onSelectCommand={handleSelectQuickCommand}
      />
      <div className="mx-auto flex w-full max-w-3xl flex-wrap items-center justify-between gap-2 px-4 pt-2 pb-1 font-mono text-[10px] text-ink-muted">
        <button
          type="button"
          onClick={() => setShowPresets((prev) => !prev)}
          aria-expanded={showPresets}
          className="inline-flex min-h-11 items-center gap-1.5 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9"
        >
          <Sparkles className="h-3 w-3 text-primary" />
          <span>
            {showPresets
              ? "Hide live scenarios"
              : scenarioCount > 0
                ? `Live scenarios (${scenarioCount})`
                : "Live scenarios"}
          </span>
        </button>

        <SegmentedControl
          value={executionMode}
          onChange={(mode) => {
            if (mode === "auto" || mode === "chat" || mode === "operator" || mode === "plan") {
              onExecutionModeChange(mode);
            }
          }}
          aria-label="Execution mode"
          size="sm"
          options={[
            { value: "auto", label: "Auto" },
            { value: "chat", label: "Chat" },
            { value: "operator", label: "Operator" },
            { value: "plan", label: "Plan" },
          ]}
        />

        <div className="flex flex-wrap items-center gap-2.5 text-[10px]">
          <span id="chat-input-shortcuts" className="inline-flex items-center gap-1 text-[9px] text-ink-muted">
            <kbd className="rounded border border-border-subtle bg-surface px-1 py-0.5">Enter</kbd>
            <span>send ·</span>
            <kbd className="rounded border border-border-subtle bg-surface px-1 py-0.5">Shift+Enter</kbd>
            <span>newline</span>
          </span>
          <button
            type="button"
            onClick={handleToggleSttLanguage}
            title="Toggle speech recognition between automatic and English"
            className="min-h-11 rounded border border-border-strong bg-surface px-2 text-ink-secondary transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9"
          >
            {`STT: ${sttLang === "auto" ? "AUTO" : "EN"}`}
          </button>
          <button
            type="button"
            onClick={() => setAutoSendVoice((v) => !v)}
            title="Automatically dispatch command right after voice transcription"
            className={cn(
              "rounded border px-1.5 py-0.5 transition-colors cursor-pointer",
              autoSendVoice
                ? "border-primary/50 bg-primary/10 text-primary"
                : "border-border-subtle bg-surface text-ink-muted hover:text-ink-primary"
            )}
          >
            {autoSendVoice ? "Auto-Send ON" : "Auto-Send"}
          </button>
        </div>
      </div>

      {showPresets && (
        <div
          onMouseEnter={() => setIsHovered(true)}
          onMouseLeave={() => setIsHovered(false)}
          className="mx-auto w-full max-w-3xl px-4 pb-2 pt-1"
        >
          <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2 font-mono text-[10px] text-ink-muted">
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <span className="inline-flex items-center gap-1 rounded border border-border-strong bg-surface px-1.5 py-0.5 text-ink-secondary">
                <Cpu className="h-3 w-3 text-cyan-accent" />
                {formatReflexBadge(cycle)}
              </span>
              {cycle && (
                <span
                  dir="ltr"
                  className="max-w-md truncate text-ink-secondary"
                  title={cycle.working_state_en}
                >
                  {cycle.working_state_en}
                </span>
              )}
            </div>

            <div className="flex items-center gap-2">
              {isAutoPaused && (
                <span className="inline-flex items-center gap-1 text-amber-accent">
                  <Pause className="h-2.5 w-2.5" />
                  Paused
                </span>
              )}
              <button
                type="button"
                disabled={isLoadingCycle}
                onClick={() => void loadCycle({ rotate: true, useSystemOne: true })}
                className="inline-flex min-h-11 items-center gap-1 rounded border border-border-strong bg-surface px-2 text-ink-secondary transition-colors hover:border-primary/50 hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-50 cursor-pointer @lg/workspace:min-h-9"
                title="Rotate to fresh suggestions with System-1 scoring"
              >
                <RefreshCw className={cn("h-3 w-3", isLoadingCycle && "animate-spin")} />
                <span>Next cycle</span>
              </button>
            </div>
          </div>

          {cycleError ? (
            <div className="flex items-center justify-between rounded-lg border border-rose-accent/30 bg-rose-accent/5 px-3 py-2 font-mono text-xs text-rose-accent">
              <span>{cycleError}</span>
              <button
                type="button"
                onClick={() => void loadCycle({ rotate: false, useSystemOne: false })}
                className="underline hover:opacity-80 cursor-pointer"
              >
                Retry
              </button>
            </div>
          ) : isLoadingCycle && !cycle ? (
            <div className="grid grid-cols-1 gap-2 @lg/workspace:grid-cols-2 @4xl/workspace:grid-cols-4">
              {[0, 1, 2, 3].map((idx) => (
                <div
                  key={idx}
                  className="h-16 animate-pulse rounded-lg border border-border-subtle bg-surface motion-reduce:animate-none"
                />
              ))}
            </div>
          ) : cycle?.silence_gate_active || (cycle && cycle.scenarios.length === 0) ? (
            <div className="flex items-center justify-between rounded-lg border border-border-subtle bg-surface px-3 py-2.5 text-xs text-ink-secondary">
              <span>
                Online Silence Gate active — no new high-utility suggestion above interruption threshold.
              </span>
              <button
                type="button"
                onClick={() => void loadCycle({ rotate: true, useSystemOne: true })}
                className="min-h-11 font-mono text-[11px] text-primary hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9"
              >
                Probe now
              </button>
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-2 @lg/workspace:grid-cols-2 @4xl/workspace:grid-cols-4">
              {(cycle?.scenarios ?? []).map((sc) => (
                <div
                  key={sc.id}
                  className="group relative rounded-lg border border-border-subtle bg-surface transition-colors hover:border-primary/45 hover:bg-surface-elevated"
                >
                  <button
                    type="button"
                    disabled={busyCardId === sc.id}
                    onClick={() => void handleSelectScenario(sc)}
                    className="block w-full px-3 py-2 pe-7 text-start disabled:opacity-50 cursor-pointer"
                  >
                    <div className="flex items-center gap-1.5">
                      <StatusBadge tone={mapBadgeTone(sc.badge_tone, sc.route)}>
                        {sc.badge}
                      </StatusBadge>
                      {typeof sc.atlas_prob === "number" && (
                        <span className="font-mono text-[10px] text-ink-muted">
                          {Math.round(sc.atlas_prob * 100)}%
                        </span>
                      )}
                    </div>
                    <p
                      dir="ltr"
                      className="mt-1.5 truncate font-sans text-xs font-medium text-ink-primary"
                    >
                      {sc.title_en}
                    </p>
                    <p
                      dir="ltr"
                      className="mt-0.5 truncate font-sans text-[11px] text-ink-muted"
                      title={sc.reason_en}
                    >
                      {sc.reason_en}
                    </p>
                  </button>

                  <button
                    type="button"
                    disabled={busyCardId === sc.id}
                    onClick={() => void handleDismissScenario(sc)}
                    aria-label="Dismiss suggestion"
                    title="Dismiss (train ATLAS personalization)"
                    className="absolute top-2 end-2 rounded p-0.5 text-ink-muted opacity-70 transition-opacity hover:bg-surface-subtle hover:text-rose-accent group-hover:opacity-100 cursor-pointer"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {voiceError && (
        <div className="mx-auto mb-1.5 flex w-[calc(100%-2rem)] max-w-3xl items-center justify-between gap-2 rounded-lg border border-accent-danger/30 bg-accent-danger/10 px-3 py-1.5 font-mono text-[11px] text-accent-danger">
          <span className="truncate">{voiceError}</span>
          <button
            type="button"
            onClick={() => setVoiceError(null)}
            className="shrink-0 rounded p-0.5 hover:bg-rose-accent/20 cursor-pointer"
          >
            <X className="h-3 w-3" />
          </button>
        </div>
      )}
      {(isRecording || isTranscribing) && (
        <div
          className={cn(
            "mx-auto mb-1.5 flex w-[calc(100%-2rem)] max-w-3xl flex-wrap items-center justify-between gap-3 rounded-xl border bg-surface px-3.5 py-2 font-mono text-[11px]",
            isRecording ? "border-accent-danger/35" : "border-primary/35"
          )}
        >
          <div className="flex items-center gap-2.5">
            <Matrix
              rows={5}
              cols={5}
              size={2.5}
              gap={1.5}
              mode={isRecording ? "pulse" : "loader"}
              activeColor={isRecording ? "#F87171" : "#38BDF8"}
              inactiveColor="#27272A"
              ariaLabel={isRecording ? "Microphone listening matrix" : "Transcribing speech matrix"}
            />
            <span className={cn("font-semibold", isRecording ? "text-accent-danger" : "text-primary")}>
              {isRecording ? "LISTENING..." : "TRANSCRIBING..."}
            </span>
            {isRecording && (
              <span dir="ltr" className="text-ink-muted tabular-nums">
                {String(Math.floor(recordingSeconds / 60)).padStart(2, "0")}:
                {String(recordingSeconds % 60).padStart(2, "0")}
              </span>
            )}
          </div>

          <div className="min-w-[120px] max-w-xs flex-1">
            <LiveWaveform
              active={isRecording}
              processing={isTranscribing}
              stream={activeMicStream}
              mode="scrolling"
              height={22}
              barWidth={2}
              barGap={2}
              barColor={isRecording ? "#F87171" : "#38BDF8"}
              secondaryColor={isRecording ? "#FCA5A5" : "#34D399"}
              fadeEdges
            />
          </div>

          {isRecording && (
            <button
              type="button"
              onClick={cancelVoiceRecording}
              className="inline-flex items-center gap-1 rounded border border-border-subtle bg-surface px-2 py-0.5 text-[10px] text-ink-secondary hover:border-accent-danger/45 hover:text-accent-danger cursor-pointer"
            >
              <X className="h-3 w-3" />
              <span>Cancel (Esc)</span>
            </button>
          )}
        </div>
      )}
      {queuedPrompts.length > 0 && (
        <div className="mx-auto mb-1.5 w-[calc(100%-2rem)] max-w-3xl rounded-xl border border-primary/25 bg-surface px-3 py-2">
          <div className="mb-1.5 flex items-center justify-between gap-2 font-mono text-[10px]">
            <span className="text-primary">
              {`Queued (${queuedPrompts.length})`}
            </span>
            <button
              type="button"
              onClick={onClearQueue}
              className="rounded border border-border-subtle px-1.5 py-0.5 text-ink-muted transition-colors hover:border-rose-accent/40 hover:text-rose-accent cursor-pointer"
            >
              Clear
            </button>
          </div>
          <div className="flex flex-col gap-1">
            {queuedPrompts.map((item, idx) => (
              <div
                key={item.id}
                className="flex items-center gap-2 rounded-md border border-border-subtle bg-canvas px-2 py-1"
              >
                <span className="w-4 shrink-0 font-mono text-[10px] text-ink-muted">{idx + 1}.</span>
                <span dir="ltr" className="min-w-0 flex-1 truncate font-sans text-[11px] text-ink-secondary">
                  {item.text}
                </span>
                <button
                  type="button"
                  onClick={() => onRemoveQueuedPrompt?.(item.id)}
                  aria-label="Remove from queue"
                  className="shrink-0 rounded p-0.5 text-ink-muted transition-colors hover:bg-surface-subtle hover:text-rose-accent cursor-pointer"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
            ))}
          </div>
        </div>
      )}
      <form
        onSubmit={handleSubmit}
        className="mx-auto mb-3 mt-1 flex w-[calc(100%-1.5rem)] max-w-3xl min-w-0 items-end gap-1.5 rounded-2xl border border-border-strong bg-surface p-2 shadow-lg transition-colors focus-within:border-primary/60 focus-within:ring-2 focus-within:ring-primary/20 motion-reduce:transition-none sm:w-[calc(100%-2rem)]"
      >
        <textarea
          ref={promptInputRef}
          rows={1}
          dir={inputCopy.dir}
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault();
              void dispatchPrompt();
            }
          }}
          aria-label={inputCopy.ariaLabel}
          aria-describedby="chat-input-shortcuts"
          placeholder={inputCopy.placeholder}
          className="min-h-11 max-h-36 min-w-0 flex-1 resize-none bg-transparent px-2.5 py-2 font-sans text-sm text-foreground placeholder:text-ink-muted focus:outline-none"
        />
        <button
          type="button"
          onClick={() => void toggleVoiceRecording()}
          disabled={isSending || isTranscribing}
          title={isRecording ? "Stop recording and transcribe" : "Local voice input (Whisper)"}
          aria-label={isRecording ? "Stop voice recording" : "Start voice recording"}
          className={cn(
            "inline-flex h-11 min-w-11 shrink-0 items-center justify-center gap-1.5 rounded-full border px-2.5 font-mono text-xs font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:h-9 @lg/workspace:min-w-9",
            isRecording
              ? "border-accent-danger/60 bg-accent-danger/15 text-accent-danger"
              : isTranscribing
              ? "border-primary/40 bg-primary/10 text-primary cursor-wait"
              : "border-transparent bg-transparent text-ink-secondary hover:bg-surface-elevated hover:text-primary"
          )}
        >
          {isTranscribing ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : isRecording ? (
            <>
              <Square className="h-3.5 w-3.5 fill-current" />
              <span dir="ltr" className="tabular-nums text-[11px]">
                {`${recordingSeconds}s`}
              </span>
            </>
          ) : (
            <Mic className="h-4 w-4" />
          )}
        </button>
        <button
          type="submit"
          disabled={!prompt.trim()}
          className={cn(
            "inline-flex h-11 min-w-11 shrink-0 items-center justify-center gap-1.5 rounded-full px-3 font-mono text-xs font-semibold uppercase tracking-wider transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer sm:px-4 @lg/workspace:h-9",
            !prompt.trim()
              ? "border border-border-subtle bg-surface-elevated text-ink-muted cursor-not-allowed"
              : isSending
              ? "border border-primary/45 bg-primary/15 text-primary hover:bg-primary/25"
              : "bg-primary text-primary-foreground hover:bg-primary/90"
          )}
        >
          {isSending && prompt.trim() ? (
            <>
              <Send className="h-4 w-4" />
              <span>Queue</span>
            </>
          ) : isSending ? (
            <>
              <Loader2 className="h-4 w-4 animate-spin" />
              <span className="hidden sm:inline">Routing...</span>
            </>
          ) : (
            <>
              <Send className="h-4 w-4" />
              <span>Dispatch</span>
            </>
          )}
        </button>
      </form>
    </div>
  );
});

export default ChatInputBar;
