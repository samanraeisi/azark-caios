"use client";

import { toast } from "sonner";
import React, { useState, useEffect, useCallback, useMemo, useRef } from "react";
import {
  Activity,
  CheckCircle2,
  AudioLines,
  Cpu,
  MessageSquare,
  MessageSquarePlus,
  PanelLeft,
  PanelRightClose,
  PanelRightOpen,
  Volume2,
  VolumeX,
} from "lucide-react";
import type { ChatMessage } from "@/types/chat";
import { dispatchChatCommand, type ChatDispatchMode } from "@/services/chatDispatchService";
import {
  OperatorTaskRecord,
  fetchOperatorTasks,
  resumeOperatorTask,
  cancelOperatorTask,
  retryOperatorTask,
  escalateOperatorTaskBoost,
  extractChatSources,
  formatOperatorTaskText,
} from "@/services/operatorApi";
import { useAzarkStreamControl } from "@/context/AzarkStreamContext";
import type { LiveProgressStep } from "./ChatMessageList";
import AzarkAssistantThread, { type AzarkThreadSummary } from "./AzarkAssistantThread";
import ChatInputBar from "./ChatInputBar";
import VoicePresenceDock from "./VoicePresenceDock";
import AzarkBrainStage from "./AzarkBrainStage";
import WorkInspector from "./WorkInspector";
import { fetchVoiceStatus, type VoiceStatusResponse } from "@/services/voiceApi";
import { voiceController } from "@/lib/voice/voiceController";
import { InlineAlert } from "@/components/ui/primitives";
import {
  isOwnerAuthRequiredError,
  notifySessionExpired,
  preservePendingPrompt,
  SESSION_EXPIRED_NOTICE_EN,
} from "@/lib/bff/authExpired";

const THREADS_STORAGE_KEY = "azark_chat_threads_v1";
const HISTORY_THREAD_ID = "thread-operator-main";

interface ChatConsoleProps {
  inspectorOpenInCompactLayout?: boolean;
  onCloseOperationalInspector?: () => void;
}

interface StoredChatThread {
  id: string;
  title: string;
  updatedAt: string;
  messages: ChatMessage[];
}

const TEHRAN_TIME_FMT = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Tehran",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

function formatTehranTime(isoString?: string): string {
  const dt = isoString ? new Date(isoString) : new Date();
  if (Number.isNaN(dt.getTime())) return "";
  return `${TEHRAN_TIME_FMT.format(dt)} IRST`;
}

function deriveThreadTitle(text: string, fallback: string): string {
  const cleaned = text.replace(/\s+/g, " ").trim();
  if (!cleaned) return fallback;
  return cleaned.length > 38 ? `${cleaned.slice(0, 38)}...` : cleaned;
}

function taskRecordToMessages(task: OperatorTaskRecord): ChatMessage[] {
  const retrievalRaw = task.understanding?.retrieval_status;
  const retrievalStatus =
    retrievalRaw === "grounded" || retrievalRaw === "none" || retrievalRaw === "failed"
      ? retrievalRaw
      : undefined;

  const userMsg: ChatMessage = {
    id: `hist-usr-${task.task_id}`,
    sender: "user",
    text: task.instruction,
    time: formatTehranTime(task.created_at),
  };

  const botMsg: ChatMessage = {
    id: `hist-op-${task.task_id}`,
    sender: "hermes",
    text: formatOperatorTaskText(task),
    time: formatTehranTime(task.updated_at || task.created_at),
    agent: task.engine.toUpperCase(),
    route: `OP:${task.state}`,
    retrievalStatus,
    sources: extractChatSources(task),
    task,
  };

  return [userMsg, botMsg];
}

function createDefaultThread(): StoredChatThread {
  return {
    id: HISTORY_THREAD_ID,
    title: "Operator Session",
    updatedAt: "",
    messages: [],
  };
}

function readStoredThreads(): StoredChatThread[] | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(THREADS_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (Array.isArray(parsed) && parsed.length > 0) {
      return parsed.map((thread: StoredChatThread) => ({
        ...thread,
        title: thread.title === "مکالمه جدید" ? "New Conversation" : thread.title,
      }));
    }
  } catch {
    // Ignore malformed localStorage cache
  }
  return null;
}

export default function ChatConsole({
  inspectorOpenInCompactLayout = false,
  onCloseOperationalInspector,
}: ChatConsoleProps = {}) {
  const { status: streamStatus, subscribe } = useAzarkStreamControl();
  const locale = "en";
  const wsConnected = streamStatus === "CONNECTED";

  // Deterministic SSR initial state prevents React hydration mismatches
  const [threads, setThreads] = useState<StoredChatThread[]>(() => [createDefaultThread()]);
  const [activeThreadId, setActiveThreadId] = useState<string>(HISTORY_THREAD_ID);
  const [threadRail, setThreadRail] = useState(() => ({
    compactInspectorOpen: inspectorOpenInCompactLayout,
    open: false,
  }));
  if (threadRail.compactInspectorOpen !== inspectorOpenInCompactLayout) {
    setThreadRail((current) => ({
      compactInspectorOpen: inspectorOpenInCompactLayout,
      open: inspectorOpenInCompactLayout ? false : current.open,
    }));
  }
  const showThreadSidebar = threadRail.open;

  const [isSending, setIsSending] = useState(false);
  const [liveSteps, setLiveSteps] = useState<LiveProgressStep[]>([]);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [activeTask, setActiveTask] = useState<OperatorTaskRecord | null>(null);
  const [inspectedTask, setInspectedTask] = useState<OperatorTaskRecord | null>(null);
  const [voiceStatus, setVoiceStatus] = useState<VoiceStatusResponse | null>(null);
  const [interfaceMode, setInterfaceMode] = useState<"brain" | "chat">("brain");
  const [dispatchMode, setDispatchMode] = useState<ChatDispatchMode>("auto");
  const [autoSpeak, setAutoSpeak] = useState<boolean>(true);
  const [queuedPrompts, setQueuedPrompts] = useState<Array<{ id: string; text: string }>>([]);

  const storageHydratedRef = useRef<boolean>(false);
  const liveStepsRef = useRef<LiveProgressStep[]>([]);
  const activeThreadIdRef = useRef<string>(activeThreadId);
  const activeTaskRef = useRef<OperatorTaskRecord | null>(null);
  const isSendingRef = useRef(false);
  const autoSpeakRef = useRef(autoSpeak);
  const interfaceModeRef = useRef(interfaceMode);
  const dispatchModeRef = useRef<ChatDispatchMode>(dispatchMode);
  const threadsRef = useRef<StoredChatThread[]>(threads);
  const queuedPromptsRef = useRef<Array<{ id: string; text: string }>>([]);
  const handleSendInstructionRef = useRef<(instructionText: string) => Promise<void>>(async () => {});

  const handleToggleThreadSidebar = () => {
    const nextOpen = !showThreadSidebar;
    if (nextOpen && inspectorOpenInCompactLayout) onCloseOperationalInspector?.();
    setThreadRail((current) => ({ ...current, open: nextOpen }));
  };

  // Hydrate persisted client preferences & threads strictly after mount
  useEffect(() => {
    const t = setTimeout(() => {
      const stored = readStoredThreads();
      if (stored && stored.length > 0) {
        setThreads(stored);
        setActiveThreadId(stored[0].id);
      }
      try {
        const savedVoice = window.localStorage.getItem("azark_voice_autospeak");
        if (savedVoice !== null) {
          setAutoSpeak(savedVoice === "true");
        }
      } catch {
        // Ignore storage access errors
      }
      storageHydratedRef.current = true;
    }, 0);
    return () => clearTimeout(t);
  }, []);

  useEffect(() => {
    activeThreadIdRef.current = activeThreadId;
  }, [activeThreadId]);

  useEffect(() => {
    interfaceModeRef.current = interfaceMode;
  }, [interfaceMode]);

  useEffect(() => {
    autoSpeakRef.current = autoSpeak;
    if (!storageHydratedRef.current || typeof window === "undefined") return;
    window.localStorage.setItem("azark_voice_autospeak", String(autoSpeak));
  }, [autoSpeak]);

  // Persist thread store safely to localStorage (trimmed to avoid quota overflow)
  useEffect(() => {
    if (!storageHydratedRef.current || typeof window === "undefined") return;
    try {
      const compact = threads.slice(0, 25).map((t) => ({
        ...t,
        messages: t.messages.slice(-60),
      }));
      window.localStorage.setItem(THREADS_STORAGE_KEY, JSON.stringify(compact));
    } catch {
      // Ignore storage quota errors
    }
  }, [threads]);

  useEffect(() => {
    let active = true;
    fetchVoiceStatus()
      .then((res) => {
        if (active) setVoiceStatus(res);
      })
      .catch(() => {
        if (active) setVoiceStatus(null);
      });
    return () => {
      active = false;
      voiceController.stop();
    };
  }, []);

  useEffect(() => {
    activeTaskRef.current = activeTask;
  }, [activeTask]);

  useEffect(() => {
    isSendingRef.current = isSending;
  }, [isSending]);

  useEffect(() => {
    dispatchModeRef.current = dispatchMode;
  }, [dispatchMode]);

  useEffect(() => {
    threadsRef.current = threads;
  }, [threads]);

  useEffect(() => {
    queuedPromptsRef.current = queuedPrompts;
  }, [queuedPrompts]);

  const handleRemoveQueuedPrompt = useCallback((id: string) => {
    setQueuedPrompts((prev) => prev.filter((q) => q.id !== id));
  }, []);

  const handleClearQueue = useCallback(() => {
    setQueuedPrompts([]);
  }, []);

  // Hydrate primary Operator History thread from backend persistence on first mount
  useEffect(() => {
    let cancelled = false;
    async function loadPersistedHistory() {
      try {
        const tasks = await fetchOperatorTasks(40, 0);
        if (cancelled || !Array.isArray(tasks) || tasks.length === 0) return;

        const chronological = [...tasks].sort(
          (a, b) => new Date(a.created_at).getTime() - new Date(b.created_at).getTime()
        );
        const restoredMessages = chronological.flatMap(taskRecordToMessages);
        const latest = chronological[chronological.length - 1];
        if (latest) {
          setActiveTask(latest);
        }

        if (restoredMessages.length > 0) {
          setThreads((prev) => {
            const exists = prev.some((t) => t.id === HISTORY_THREAD_ID);
            if (!exists) {
              return [
                {
                  id: HISTORY_THREAD_ID,
                  title: "Operator Session",
                  updatedAt: latest?.updated_at || new Date().toISOString(),
                  messages: restoredMessages,
                },
                ...prev,
              ];
            }
            return prev.map((t) =>
              t.id === HISTORY_THREAD_ID && t.messages.length === 0
                ? {
                    ...t,
                    updatedAt: latest?.updated_at || t.updatedAt,
                    messages: restoredMessages,
                  }
                : t
            );
          });
        }
      } catch {
        // Keep empty thread ready if backend is still booting
      }
    }
    void loadPersistedHistory();
    return () => {
      cancelled = true;
    };
  }, []);

  const appendMessageToThread = useCallback(
    (targetThreadId: string, newMsg: ChatMessage, maybeTitle?: string) => {
      const nowIso = new Date().toISOString();
      setThreads((prev) =>
        prev.map((t) => {
          if (t.id !== targetThreadId) return t;
          const isUntitleDefault =
            t.messages.length === 0 &&
            (t.title === "New Conversation" || t.title === "Operator Session");
          return {
            ...t,
            title: isUntitleDefault && maybeTitle ? deriveThreadTitle(maybeTitle, t.title) : t.title,
            updatedAt: nowIso,
            messages: [...t.messages, newMsg],
          };
        })
      );
    },
    []
  );

  const appendTaskMessage = useCallback(
    (targetThreadId: string, task: OperatorTaskRecord, latencyMs?: number) => {
      const retrievalRaw = task.understanding?.retrieval_status;
      const retrievalStatus =
        retrievalRaw === "grounded" || retrievalRaw === "none" || retrievalRaw === "failed"
          ? retrievalRaw
          : undefined;

      const msg: ChatMessage = {
        id: `op-${task.task_id}-${Date.now()}`,
        sender: "hermes",
        text: formatOperatorTaskText(task),
        time: formatTehranTime(task.updated_at || task.created_at),
        agent: task.engine.toUpperCase(),
        route: `OP:${task.state}`,
        latencyMs,
        retrievalStatus,
        sources: extractChatSources(task),
        task,
        thinkingSteps: liveStepsRef.current.length > 0 ? [...liveStepsRef.current] : undefined,
      };
      appendMessageToThread(targetThreadId, msg);
      setInspectedTask((prev) => (prev ? task : null));
    },
    [appendMessageToThread]
  );

  const handleCreateThread = useCallback(() => {
    const id = `thread-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    const fresh: StoredChatThread = {
      id,
      title: "New Conversation",
      updatedAt: new Date().toISOString(),
      messages: [],
    };
    setThreads((prev) => [fresh, ...prev]);
    setActiveThreadId(id);
    setErrorBanner(null);
    setLiveSteps([]);
  }, []);

  const handleSelectThread = useCallback((threadId: string) => {
    setActiveThreadId(threadId);
    setErrorBanner(null);
  }, []);

  // Respond to Global Spotlight quick actions (thread jump, new thread, voice core)
  useEffect(() => {
    const onSelectThreadEvt = (ev: Event) => {
      const detail = (ev as CustomEvent<{ threadId?: string }>).detail;
      if (detail?.threadId) {
        setInterfaceMode("chat");
        setActiveThreadId(detail.threadId);
      }
    };
    const onNewThreadEvt = () => {
      setInterfaceMode("chat");
      handleCreateThread();
    };
    const onOpenBrainEvt = () => {
      setInterfaceMode("brain");
    };
    window.addEventListener("azark:spotlight:select-thread", onSelectThreadEvt);
    window.addEventListener("azark:spotlight:new-thread", onNewThreadEvt);
    window.addEventListener("azark:spotlight:open-brain", onOpenBrainEvt);
    return () => {
      window.removeEventListener("azark:spotlight:select-thread", onSelectThreadEvt);
      window.removeEventListener("azark:spotlight:new-thread", onNewThreadEvt);
      window.removeEventListener("azark:spotlight:open-brain", onOpenBrainEvt);
    };
  }, [handleCreateThread]);

  const handleDeleteThread = useCallback(
    (threadId: string) => {
      setThreads((prev) => {
        if (prev.length <= 1) return prev;
        const next = prev.filter((t) => t.id !== threadId);
        if (activeThreadIdRef.current === threadId && next[0]) {
          setActiveThreadId(next[0].id);
        }
        return next;
      });
    },
    []
  );

  const handleResumeTask = useCallback(
    async (taskId: string) => {
      if (isSendingRef.current) return;
      const targetThreadId = activeThreadIdRef.current;
      isSendingRef.current = true;
      setLiveSteps([]);
      setIsSending(true);
      setErrorBanner(null);
      const startTs = performance.now();
      try {
        const res = await resumeOperatorTask(taskId);
        const elapsed = Math.round(performance.now() - startTs);
        setActiveTask(res.task);
        appendTaskMessage(targetThreadId, res.task, elapsed);
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : "Task resume failed";
        setErrorBanner(
          isOwnerAuthRequiredError(err)
            ? SESSION_EXPIRED_NOTICE_EN
            : `Operator resume failed: ${msg}`
        );
      } finally {
        isSendingRef.current = false;
        setIsSending(false);
      }
    },
    [appendTaskMessage]
  );

  const handleCancelTask = useCallback(
    async (taskId: string) => {
      if (isSendingRef.current) return;
      const targetThreadId = activeThreadIdRef.current;
      isSendingRef.current = true;
      setIsSending(true);
      setErrorBanner(null);
      try {
        const res = await cancelOperatorTask(taskId);
        setActiveTask(res.task);
        appendTaskMessage(targetThreadId, res.task);
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : "Task cancel failed";
        setErrorBanner(
          isOwnerAuthRequiredError(err)
            ? SESSION_EXPIRED_NOTICE_EN
            : `Operator cancel failed: ${msg}`
        );
      } finally {
        isSendingRef.current = false;
        setIsSending(false);
      }
    },
    [appendTaskMessage]
  );

  const handleRetryTask = useCallback(
    async (taskId: string) => {
      if (isSendingRef.current) return;
      const targetThreadId = activeThreadIdRef.current;
      isSendingRef.current = true;
      setLiveSteps([]);
      setIsSending(true);
      setErrorBanner(null);
      const startTs = performance.now();
      try {
        const res = await retryOperatorTask(taskId);
        const elapsed = Math.round(performance.now() - startTs);
        setActiveTask(res.task);
        appendTaskMessage(targetThreadId, res.task, elapsed);
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : "Task retry failed";
        setErrorBanner(
          isOwnerAuthRequiredError(err)
            ? SESSION_EXPIRED_NOTICE_EN
            : `Operator retry failed: ${msg}`
        );
      } finally {
        isSendingRef.current = false;
        setIsSending(false);
      }
    },
    [appendTaskMessage]
  );

  const handleBoostTask = useCallback(
    async (taskId: string) => {
      if (isSendingRef.current) return;
      const targetThreadId = activeThreadIdRef.current;
      isSendingRef.current = true;
      setIsSending(true);
      setErrorBanner(null);
      const startTs = performance.now();
      try {
        const res = await escalateOperatorTaskBoost(taskId);
        const elapsed = Math.round(performance.now() - startTs);
        setActiveTask(res.task);
        appendTaskMessage(targetThreadId, res.task, elapsed);
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : "Boost escalation failed";
        setErrorBanner(
          isOwnerAuthRequiredError(err)
            ? SESSION_EXPIRED_NOTICE_EN
            : `Operator Boost 27B failed: ${msg}`
        );
      } finally {
        isSendingRef.current = false;
        setIsSending(false);
      }
    },
    [appendTaskMessage]
  );

  useEffect(() => {
    return subscribe("*", (evt) => {
      if (evt.eventType === "chat.instruction.completed") {
        setErrorBanner(null);
      }
      const payload = (evt.payload ?? {}) as Record<string, unknown>;
      const pushLiveStep = (stage: string, detail: string) => {
        if (!detail) return;
        const entry: LiveProgressStep = { time: formatTehranTime(), stage, detail };
        setLiveSteps((prev) => {
          const last = prev[prev.length - 1];
          if (last && last.stage === stage && last.detail === detail) return prev;
          const next = [...prev.slice(-49), entry];
          liveStepsRef.current = next;
          return next;
        });
      };

      if (evt.eventType === "operator.task.progress") {
        pushLiveStep(String(payload.stage || "STEP"), String(payload.detail || ""));
      } else if (isSendingRef.current) {
        if (evt.eventType === "request.received") {
          pushLiveStep("OBSERVE", "Request accepted by Nexus Gateway; capturing workspace context...");
        } else if (evt.eventType === "routing.started") {
          pushLiveStep("UNDERSTAND", "Evaluating RAHC routing matrix & context grounding...");
        } else if (evt.eventType === "routing.completed") {
          const route = String(payload.route || "LOCAL");
          const provider = String(payload.provider || "ollama");
          pushLiveStep("DIAGNOSE", `Route locked [${route}] via ${provider}`);
        } else if (evt.eventType === "inference.started") {
          const provider = String(payload.provider || "local model");
          pushLiveStep("DIAGNOSE", `Running local inference on ${provider}...`);
        } else if (evt.eventType === "tool.invoked" || evt.eventType === "operator.tool.invoked") {
          const toolName = String(payload.tool_name || payload.tool || "workspace_tool");
          pushLiveStep("EXECUTE", `Executing fail-closed tool: ${toolName}`);
        } else if (evt.eventType === "tool.completed" || evt.eventType === "operator.tool.completed") {
          const toolName = String(payload.tool_name || payload.tool || "workspace_tool");
          pushLiveStep("VERIFY", `Tool completed: ${toolName}`);
        } else if (evt.eventType === "inference.completed") {
          pushLiveStep("VERIFY", "Inference complete; verifying evidence & synthesizing response...");
        } else if (
          evt.eventType === "security.approval_required" ||
          evt.eventType === "policy.approval_required"
        ) {
          const toolName = String(payload.tool_name || "privileged tool");
          pushLiveStep("POLICY", `PolicyGate armed: awaiting owner approval for ${toolName}`);
        }
      }
      const current = activeTaskRef.current;
      if (
        current &&
        current.state === "PAUSED_FOR_APPROVAL" &&
        (evt.eventType === "security.approval_approved" ||
          evt.eventType === "security.approval_rejected")
      ) {
        void handleResumeTask(current.task_id);
      }
    });
  }, [subscribe, handleResumeTask]);

  const handleSendInstruction = useCallback(
    async (instructionText: string) => {
      const trimmed = instructionText.trim();
      if (!trimmed) return;
      if (isSendingRef.current) {
        if (queuedPromptsRef.current.length >= 5) {
          toast.info("Queue is full (max 5).");
          return;
        }
        const item = {
          id: `q-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
          text: trimmed,
        };
        setQueuedPrompts((prev) => [...prev, item]);
        return;
      }
      const targetThreadId = activeThreadIdRef.current;
      isSendingRef.current = true;

      const userMsg: ChatMessage = {
        id: `usr-${Date.now()}`,
        sender: "user",
        text: trimmed,
        time: formatTehranTime(),
      };
      appendMessageToThread(targetThreadId, userMsg, trimmed);
      const initialStep: LiveProgressStep = {
        time: formatTehranTime(),
        stage: "OBSERVE",
        detail: "Dispatching request to local AZARK Operator...",
      };
      liveStepsRef.current = [initialStep];
      setLiveSteps([initialStep]);
      setIsSending(true);
      setErrorBanner(null);
      let sessionExpiredDuringDispatch = false;
      try {
        const currentThread = threadsRef.current.find((t) => t.id === targetThreadId);
        const recentHistory = (currentThread?.messages ?? [])
          .slice(-6)
          .filter((m) => m.text && m.route !== "FAIL_CLOSED")
          .map((m) => ({
            role: (m.sender === "user" ? "user" : "assistant") as "user" | "assistant",
            content: m.text,
          }));

        const dispatched = await dispatchChatCommand(trimmed, {
          mode: dispatchModeRef.current,
          locale,
          targetAgent: "azark-dev-01",
          history: recentHistory,
        });

        if (dispatched.route === "direct_instruct") {
          const { response, elapsedMs } = dispatched;
          appendMessageToThread(targetThreadId, {
            id: `hrm-${Date.now()}`,
            sender: "hermes",
            text: response.result,
            time: formatTehranTime(),
            agent: response.agent_used || "KERNEL-D0",
            route: "D0",
            latencyMs: elapsedMs,
            retrievalStatus: response.retrieval_status,
            sources: response.sources,
          });
          return;
        }

        if (dispatched.route === "health_snapshot") {
          appendMessageToThread(targetThreadId, {
            id: `hlth-${Date.now()}`,
            sender: "hermes",
            text: dispatched.report,
            time: formatTehranTime(),
            agent: "TELEMETRY-D0",
            route: "D0",
            latencyMs: dispatched.elapsedMs,
          });
          if (autoSpeakRef.current || interfaceModeRef.current === "brain") {
            void voiceController
              .speak(
                "Live system health assessment completed.",
                { sourceId: `health-${Date.now()}`, language: "auto" }
              )
              .catch(() => {});
          }
          return;
        }

        if (dispatched.route === "fast_chat") {
          appendMessageToThread(targetThreadId, {
            id: `chat-${Date.now()}`,
            sender: "hermes",
            text: dispatched.reply,
            time: formatTehranTime(),
            agent: dispatched.model.toUpperCase(),
            route: "D1",
            latencyMs: dispatched.elapsedMs,
          });
          if (autoSpeakRef.current || interfaceModeRef.current === "brain") {
            void voiceController
              .speak(dispatched.reply, { sourceId: `chat-${Date.now()}`, language: "auto" })
              .catch(() => {});
          }
          return;
        }

        const { task, elapsedMs } = dispatched;
        setActiveTask(task);
        appendTaskMessage(targetThreadId, task, elapsedMs);
        if (
          (autoSpeakRef.current || interfaceModeRef.current === "brain") &&
          task.state !== "PAUSED_FOR_APPROVAL"
        ) {
          const spokenText = formatOperatorTaskText(task);
          if (spokenText) {
            void voiceController
              .speak(spokenText, { sourceId: `task-${task.task_id}`, language: "auto" })
              .catch(() => {
                // Keep text response unobstructed if local TTS is temporarily offline
              });
          }
        }
      } catch (err: unknown) {
        if (isOwnerAuthRequiredError(err)) {
          // Owner session expired mid-dispatch: preserve the attempted
          // prompt for instant resend after unlock and show the calm
          // re-authentication notice instead of a runtime diagnostic.
          // bffFetch already notified the shell; re-notifying with the
          // prompt guarantees it is stored before the gate locks.
          sessionExpiredDuringDispatch = true;
          preservePendingPrompt(trimmed);
          notifySessionExpired({
            prompt: trimmed,
            message: err instanceof Error ? err.message : undefined,
          });
          setErrorBanner(
            `${SESSION_EXPIRED_NOTICE_EN} Your prompt was saved and will be restored after you unlock.`
          );
          return;
        }
        const msg = err instanceof Error ? err.message : "Network connection error";
        setErrorBanner(`Operator dispatch failed: ${msg}`);
        appendMessageToThread(targetThreadId, {
          id: `err-${Date.now()}`,
          sender: "hermes",
          text: `[RUNTIME DIAGNOSTIC]: Unable to execute operator task. Verify backend FastAPI server and local runtime are online. Details: ${msg}`,
          time: formatTehranTime(),
          route: "FAIL_CLOSED",
          agent: "SYSTEM GUARD",
        });
      } finally {
        isSendingRef.current = false;
        setIsSending(false);
        // Never auto-dispatch the next queued prompt into an expired
        // session; queued drafts stay queued for after unlock.
        const nextItem = sessionExpiredDuringDispatch ? undefined : queuedPromptsRef.current[0];
        if (nextItem) {
          setQueuedPrompts((prev) => prev.filter((q) => q.id !== nextItem.id));
          setTimeout(() => {
            void handleSendInstructionRef.current(nextItem.text);
          }, 0);
        }
      }
    },
    [appendMessageToThread, appendTaskMessage]
  );

  const toggleInspector = () => {
    if (inspectedTask) {
      setInspectedTask(null);
    } else if (activeTask) {
      setInspectedTask(activeTask);
    } else {
      toast.info("No mission available to inspect yet. Send a command first.");
    }
  };

  const activeThread = useMemo(
    () => threads.find((t) => t.id === activeThreadId) ?? threads[0],
    [threads, activeThreadId]
  );
  const messages = useMemo(() => activeThread?.messages ?? [], [activeThread]);

  useEffect(() => {
    handleSendInstructionRef.current = handleSendInstruction;
  }, [handleSendInstruction]);

  const threadSummaries = useMemo<AzarkThreadSummary[]>(
    () =>
      threads.map((t) => ({
        id: t.id,
        title: t.title,
        updatedAt: t.updatedAt,
        messageCount: t.messages.length,
      })),
    [threads]
  );

  const lastUserMsg = [...messages].reverse().find((m) => m.sender === "user")?.text ?? "";
  const lastAssistantMsg = [...messages].reverse().find((m) => m.sender !== "user")?.text ?? "";

  // Allow live prompt dispatch from the Waterfall Codebase Graph while keeping ChatConsole mounted
  useEffect(() => {
    const onLiveTraceDispatch = (ev: Event) => {
      const detail = (ev as CustomEvent<{ instruction?: string }>).detail;
      const text = detail?.instruction?.trim();
      if (text) {
        void handleSendInstruction(text);
      }
    };
    window.addEventListener("azark:live-trace:dispatch", onLiveTraceDispatch);
    return () => {
      window.removeEventListener("azark:live-trace:dispatch", onLiveTraceDispatch);
    };
  }, [handleSendInstruction]);

  return (
    <div dir="ltr" className="relative flex h-full min-h-0 min-w-0 flex-1 overflow-hidden bg-canvas text-foreground">
      {interfaceMode === "brain" ? (
        <AzarkBrainStage
          locale={locale}
          wsConnected={wsConnected}
          isThinking={isSending}
          liveStep={liveSteps.length > 0 ? liveSteps[liveSteps.length - 1] : null}
          voiceStatus={voiceStatus}
          lastUserText={lastUserMsg}
          lastAssistantText={lastAssistantMsg}
          onSendVoiceCommand={handleSendInstruction}
          onSwitchToChat={() => setInterfaceMode("chat")}
        />
      ) : (
        <div className="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-canvas">
          {/* Minimalist Editorial Header unified with AzarkBrainStage */}
          <header className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-surface px-3 py-2">
            <div className="flex min-w-0 flex-1 items-center gap-2">
              <button
                type="button"
                onClick={handleToggleThreadSidebar}
                title={showThreadSidebar ? "Hide conversation list" : "Show conversation list"}
                aria-label={showThreadSidebar ? "Hide conversation list" : "Show conversation list"}
                aria-expanded={showThreadSidebar}
                className="inline-flex h-9 min-h-11 w-9 min-w-11 shrink-0 items-center justify-center rounded-lg border border-border-subtle bg-surface text-ink-secondary transition-colors hover:border-primary/45 hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9 @lg/workspace:min-w-9"
              >
                <PanelLeft className="h-3.5 w-3.5" />
              </button>
              <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-primary/30 bg-primary/10 text-primary">
                <MessageSquare className="h-3.5 w-3.5" />
              </span>
              <div className="min-w-0">
                <h2 className="truncate font-sans text-sm font-semibold text-foreground">
                  {activeThread?.title || "Operator Session"}
                </h2>
                <div className="mt-0.5 flex flex-wrap items-center gap-1.5 font-mono text-[9px] text-ink-muted">
                  <span className="inline-flex items-center gap-1 rounded-full border border-primary/30 bg-primary/5 px-1.5 py-0.5 text-primary">
                    <CheckCircle2 className="h-3 w-3" />
                    PolicyGate · fail-closed
                  </span>
                  <span className="hidden items-center gap-1 @sm/workspace:inline-flex">
                    <Activity className="h-3 w-3" />
                    {isSending ? "Runtime active" : "Operator workspace"}
                  </span>
                </div>
              </div>
            </div>

            <div className="flex min-w-0 flex-1 flex-wrap items-center justify-end gap-1.5">
              {!showThreadSidebar && (
                <button
                  type="button"
                  onClick={handleCreateThread}
                  title="Start new conversation"
                  aria-label="Start new conversation"
                  className="inline-flex h-9 min-h-11 items-center gap-1 rounded-lg border border-border-subtle bg-surface px-2 font-mono text-[10px] text-ink-secondary transition-colors hover:border-primary/45 hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9"
                >
                  <MessageSquarePlus className="h-3.5 w-3.5" />
                  <span className="hidden @xl/workspace:inline">
                    New
                  </span>
                </button>
              )}

              <button
                type="button"
                onClick={() => setInterfaceMode("brain")}
                title="Open AZARK Brain Voice Core"
                className="inline-flex h-9 min-h-11 items-center gap-1.5 rounded-lg border border-primary/40 bg-primary/10 px-2.5 font-mono text-[10px] font-semibold text-primary transition-colors hover:bg-primary/20 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9"
              >
                <AudioLines className="h-3.5 w-3.5" />
                <span>AZARK Brain</span>
              </button>

              {activeTask?.boost_recommendation?.recommended && (
                <button
                  type="button"
                  disabled={isSending}
                  onClick={() => void handleBoostTask(activeTask.task_id)}
                  className="inline-flex h-9 min-h-11 items-center gap-1 rounded-lg border border-primary/35 bg-surface px-2.5 font-mono text-[10px] text-primary hover:border-primary/60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-50 cursor-pointer @lg/workspace:min-h-9"
                >
                  <Cpu className="h-3 w-3" />
                  <span>27B Boost</span>
                </button>
              )}

              <button
                type="button"
                onClick={() => {
                  const next = !autoSpeak;
                  setAutoSpeak(next);
                  if (!next) voiceController.stop();
                  toast.info(
                    next ? "AZARK Auto-Speak enabled." : "AZARK Auto-Speak muted."
                  );
                }}
                className={
                  "inline-flex h-9 min-h-11 items-center gap-1.5 rounded-lg border px-2 font-mono text-[10px] transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9 " +
                  (autoSpeak
                    ? "border-primary/45 bg-primary/10 text-primary hover:bg-primary/15"
                    : "border-border-subtle bg-surface text-ink-muted hover:border-border-strong hover:text-foreground")
                }
              >
                {autoSpeak ? <Volume2 className="h-3.5 w-3.5" /> : <VolumeX className="h-3.5 w-3.5" />}
                <span>{autoSpeak ? "Voice ON" : "Voice OFF"}</span>
                {voiceStatus && (
                  voiceStatus.stt_ready ? (
                    <CheckCircle2 className="h-3 w-3" aria-label="Voice service ready" />
                  ) : voiceStatus.voice_autostart_enabled ? (
                    <Activity className="h-3 w-3 text-amber-accent" aria-label="Voice service standby (auto-wake)" />
                  ) : (
                    <Activity className="h-3 w-3 text-amber-accent" aria-label="Voice service checking" />
                  )
                )}
              </button>

              <button
                type="button"
                onClick={toggleInspector}
                aria-expanded={Boolean(inspectedTask)}
                aria-label={inspectedTask ? "Close Work Inspector" : "Open Work Inspector"}
                className="inline-flex h-9 min-h-11 items-center gap-1.5 rounded-lg border border-border-subtle bg-surface px-2.5 font-mono text-[10px] text-ink-secondary transition-colors hover:border-primary/45 hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary cursor-pointer @lg/workspace:min-h-9"
              >
                {inspectedTask ? <PanelRightClose className="h-3.5 w-3.5" /> : <PanelRightOpen className="h-3.5 w-3.5" />}
                <span>Inspector</span>
              </button>
            </div>
          </header>

          {errorBanner && (
            <div className="px-4 pt-2.5">
              <InlineAlert message={errorBanner} className="mx-4 mt-3 shrink-0" />
            </div>
          )}

          <AzarkAssistantThread
            threads={threadSummaries}
            activeThreadId={activeThread?.id || HISTORY_THREAD_ID}
            messages={messages}
            isSending={isSending}
            liveSteps={liveSteps}
            inspectedTaskId={inspectedTask?.task_id ?? null}
            showThreadSidebar={showThreadSidebar}
            onSelectThread={handleSelectThread}
            onCreateThread={handleCreateThread}
            onDeleteThread={handleDeleteThread}
            onSendInstruction={handleSendInstruction}
            onInspectTask={(t) => setInspectedTask(t)}
            onRetryTask={handleRetryTask}
            onResumeTask={handleResumeTask}
            onCancelTask={handleCancelTask}
            footerSlot={
              <>
                <VoicePresenceDock locale={locale} />
                <ChatInputBar
                  onSend={handleSendInstruction}
                  isSending={isSending}
                  queuedPrompts={queuedPrompts}
                  onRemoveQueuedPrompt={handleRemoveQueuedPrompt}
                  onClearQueue={handleClearQueue}
                  isEmptyState={messages.length === 0}
                  executionMode={dispatchMode}
                  onExecutionModeChange={setDispatchMode}
                />
              </>
            }
          />
        </div>
      )}

      {inspectedTask && interfaceMode === "chat" && (
        <>
          <button
            type="button"
            aria-label="Close Work Inspector"
            onClick={() => setInspectedTask(null)}
            className="absolute inset-0 z-20 cursor-default bg-[var(--az-overlay-bg)] backdrop-blur-[1px] @4xl/workspace:hidden"
          />
          <WorkInspector
            task={inspectedTask}
            locale={locale}
            isBusy={isSending}
            onClose={() => setInspectedTask(null)}
            onRetryTask={handleRetryTask}
            onBoostTask={handleBoostTask}
          />
        </>
      )}
    </div>
  );
}
