"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import dynamic from "next/dynamic";
import {
  Background,
  BackgroundVariant,
  Controls,
  MarkerType,
  MiniMap,
  ReactFlow,
  type Edge,
  type Node,
} from "@xyflow/react";
import {
  ArrowDown,
  ArrowRight,
  CheckCircle2,
  GitBranch,
  LayoutDashboard,
  Loader2,
  Network,
  RefreshCw,
  ShieldCheck,
  X,
} from "lucide-react";
import { useAzarkStreamControl } from "@/context/AzarkStreamContext";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { fetchActiveDag } from "@/services/dagApi";
import {
  escalateOperatorTaskBoost,
  fetchOperatorTasks,
  retryOperatorTask,
  type OperatorTaskRecord,
  type OperatorTaskState,
} from "@/services/operatorApi";
import type { DagPlan } from "@/types/dag";
import {
  buildOperatorTaskGraph,
  layoutOperatorTaskGraph,
  type OperatorGraphDirection,
  type OperatorGraphEdge,
  type OperatorGraphEdgeKind,
  type OperatorGraphNode,
  type OperatorGraphNodeData,
  type OperatorGraphNodeStatus,
  type OperatorTaskGraph,
} from "@/lib/dag/buildOperatorTaskGraph";
import { Button } from "@/components/ui/button";
import {
  EmptyPlaceholder,
  InlineAlert,
  StatusBadge,
  type StatusTone,
} from "@/components/ui/primitives";
import { cn } from "@/lib/ui/cn";
import NodeRenderer from "./NodeRenderer";

const WorkInspector = dynamic(() => import("@/components/chat/WorkInspector"), {
  ssr: false,
  loading: () => (
    <div className="flex h-full items-center justify-center font-mono text-[10px] text-ink-muted">
      Loading Work Inspector...
    </div>
  ),
});

type GraphSourceMode = "missions" | "dag";

interface TaskGraphConsoleProps {
  initialTaskId?: string | null;
  compact?: boolean;
  onSelectTaskForInspector?: (task: OperatorTaskRecord) => void;
}

const nodeTypes = { operator: NodeRenderer };

const EDGE_COLORS: Record<OperatorGraphEdgeKind, string> = {
  DEPENDS_ON: "var(--chart-2)",
  TRIGGERED: "var(--primary)",
  GATED_BY: "var(--accent-warning)",
  PRODUCED: "var(--accent-secondary)",
};

const STATUS_LEGEND = [
  { key: "completed", dot: "bg-emerald-accent/50 ring-1 ring-emerald-accent/40", en: "COMPLETED", fa: "تکمیل‌شده" },
  { key: "running", dot: "bg-primary", en: "RUNNING", fa: "در حال اجرا" },
  { key: "approval", dot: "bg-amber-accent", en: "APPROVAL", fa: "انتظار تأیید" },
  { key: "failed", dot: "bg-rose-accent", en: "FAILED", fa: "خطا" },
] as const;

function taskStateTone(state?: string | null): StatusTone {
  const normalized = String(state ?? "").toUpperCase();
  if (normalized === "COMPLETED") return "emerald";
  if (normalized === "PAUSED_FOR_APPROVAL") return "amber";
  if (normalized === "FAILED" || normalized === "CANCELLED" || normalized === "INTERRUPTED") return "rose";
  if (
    normalized === "RECEIVED" ||
    normalized === "OBSERVING" ||
    normalized === "UNDERSTANDING" ||
    normalized === "DIAGNOSING" ||
    normalized === "VERIFYING" ||
    normalized === "EXECUTING"
  ) {
    return "cyan";
  }
  return "neutral";
}

function dagNodeStatus(status: string): OperatorGraphNodeStatus {
  const normalized = String(status ?? "").toUpperCase();
  if (normalized === "COMPLETED") return "COMPLETED";
  if (normalized === "EXECUTING" || normalized === "RUNNING") return "RUNNING";
  if (normalized === "PAUSED_FOR_APPROVAL") return "PAUSED_FOR_APPROVAL";
  if (normalized === "FAILED" || normalized === "BLOCKED") return "FAILED";
  return "PENDING";
}

function dagPlanState(status: string): OperatorTaskState {
  const normalized = String(status ?? "").toUpperCase();
  if (normalized === "COMPLETED") return "COMPLETED";
  if (normalized === "FAILED" || normalized === "BLOCKED") return "FAILED";
  if (normalized === "PAUSED_FOR_APPROVAL") return "PAUSED_FOR_APPROVAL";
  if (normalized === "EXECUTING" || normalized === "RUNNING") return "OBSERVING";
  return "RECEIVED";
}

function shortInstruction(value: string, max = 64): string {
  const normalized = value.replace(/\s+/g, " ").trim();
  if (normalized.length <= max) return normalized;
  return `${normalized.slice(0, max - 3)}...`;
}

function buildActiveDagTaskGraph(plan: DagPlan): OperatorTaskGraph {
  const taskNodeId = `dag-task:${plan.plan_id}`;
  const verificationNodeId = `dag-verify:${plan.plan_id}`;
  const gateNodeId = `dag-gate:${plan.plan_id}`;
  const nodes: OperatorGraphNode[] = [];
  const edges: OperatorGraphEdge[] = [];
  const idMap = new Map<string, string>();

  const addEdge = (
    source: string,
    target: string,
    kind: OperatorGraphEdgeKind,
    animated = false
  ) => {
    edges.push({
      id: `edge:${source}:${kind}:${target}`,
      source,
      target,
      kind,
      label: kind,
      animated,
    });
  };

  const planStatus = dagPlanState(plan.status);

  nodes.push({
    id: taskNodeId,
    kind: "TASK",
    position: { x: 0, y: 0 },
    data: {
      kind: "TASK",
      title: plan.goal,
      subtitle: plan.plan_id,
      status: dagNodeStatus(plan.status),
      instruction: plan.goal,
      payload: {
        plan_id: plan.plan_id,
        task_id: plan.task_id ?? null,
        version: plan.version,
        status: plan.status,
        created_at: plan.created_at,
        updated_at: plan.updated_at ?? null,
        step_count: plan.steps.length,
      },
      meta: {
        source: "active_dag",
        planId: plan.plan_id,
        version: plan.version,
        state: plan.status,
      },
    },
  });

  plan.steps.forEach((step, index) => {
    const nodeId = `dag:${plan.plan_id}:${index}:${step.id}`;
    idMap.set(step.id, nodeId);
  });

  plan.steps.forEach((step, index) => {
    const nodeId = idMap.get(step.id);
    if (!nodeId) return;
    const status = dagNodeStatus(step.status);

    nodes.push({
      id: nodeId,
      kind: "PLAN_STEP",
      position: { x: 0, y: 0 },
      data: {
        kind: "PLAN_STEP",
        title: step.name,
        subtitle: step.action,
        status,
        riskLevel: step.risk_level ?? null,
        stepId: step.id,
        toolName: step.action,
        payload: step as unknown as Record<string, unknown>,
        meta: {
          source: "active_dag",
          stepIndex: index + 1,
          stepCount: plan.steps.length,
          waveIndex: step.wave_index ?? 0,
          agentId: step.agent_id ?? null,
          dependencies: step.dependencies,
          impactedEntities: step.impacted_entities ?? [],
          requiresHumanApproval: step.requires_human_approval ?? false,
        },
      },
    });

    const dependencies = Array.isArray(step.dependencies) ? step.dependencies : [];
    const knownDependencies = dependencies
      .map((dependencyId) => idMap.get(dependencyId))
      .filter((dependencyId): dependencyId is string => Boolean(dependencyId));

    if (knownDependencies.length > 0) {
      knownDependencies.forEach((dependencyId) => {
        addEdge(dependencyId, nodeId, "DEPENDS_ON", status === "RUNNING");
      });
    } else if (index === 0) {
      addEdge(taskNodeId, nodeId, "TRIGGERED", status === "RUNNING");
    }
  });

  const requiresGate =
    planStatus === "PAUSED_FOR_APPROVAL" ||
    plan.steps.some((step) => step.requires_human_approval || String(step.risk_level ?? "").toUpperCase().includes("HIGH"));

  if (requiresGate) {
    nodes.push({
      id: gateNodeId,
      kind: "APPROVAL_GATE",
      position: { x: 0, y: 0 },
      data: {
        kind: "APPROVAL_GATE",
        title: "Owner approval gate",
        subtitle: "Active DAG plan requires confirmation",
        status: planStatus === "PAUSED_FOR_APPROVAL" ? "PAUSED_FOR_APPROVAL" : "PENDING",
        riskLevel: plan.steps.find((step) => String(step.risk_level ?? "").toUpperCase().includes("HIGH"))?.risk_level ?? null,
        payload: {
          plan_id: plan.plan_id,
          gated_step_ids: plan.steps
            .filter((step) => step.requires_human_approval || String(step.risk_level ?? "").toUpperCase().includes("HIGH"))
            .map((step) => step.id),
        },
        meta: {
          source: "active_dag",
          awaitingOwner: planStatus === "PAUSED_FOR_APPROVAL",
        },
      },
    });
    addEdge(taskNodeId, gateNodeId, "GATED_BY", planStatus === "PAUSED_FOR_APPROVAL");
    plan.steps.forEach((step) => {
      const nodeId = idMap.get(step.id);
      if (!nodeId) return;
      if (step.requires_human_approval || String(step.risk_level ?? "").toUpperCase().includes("HIGH")) {
        addEdge(gateNodeId, nodeId, "GATED_BY", planStatus === "PAUSED_FOR_APPROVAL");
      }
    });
  }

  const verifiedStatus: OperatorGraphNodeStatus =
    planStatus === "COMPLETED" ? "COMPLETED" : planStatus === "FAILED" ? "FAILED" : "PENDING";

  nodes.push({
    id: verificationNodeId,
    kind: "VERIFICATION",
    position: { x: 0, y: 0 },
    data: {
      kind: "VERIFICATION",
      title: planStatus === "COMPLETED" ? "Plan completed" : planStatus === "FAILED" ? "Plan failed" : "Verification pending",
      subtitle: `${plan.steps.length} plan steps`,
      status: verifiedStatus,
      payload: {
        plan_id: plan.plan_id,
        status: plan.status,
        step_count: plan.steps.length,
      },
      meta: {
        source: "active_dag",
        evidenceCount: 0,
        verified: false,
      },
    },
  });

  const lastStep = plan.steps[plan.steps.length - 1];
  const lastNodeId = lastStep ? idMap.get(lastStep.id) : null;
  addEdge(lastNodeId ?? taskNodeId, verificationNodeId, "PRODUCED", planStatus === "OBSERVING");

  return {
    taskId: plan.task_id ?? plan.plan_id,
    instruction: plan.goal,
    state: planStatus,
    nodes,
    edges,
  };
}

export default function TaskGraphConsole({
  initialTaskId,
  compact = false,
  onSelectTaskForInspector,
}: TaskGraphConsoleProps) {
  const { status: streamStatus, subscribe } = useAzarkStreamControl();
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";

  const [missions, setMissions] = useState<OperatorTaskRecord[]>([]);
  const [activeDag, setActiveDag] = useState<DagPlan | null>(null);
  const [sourceMode, setSourceMode] = useState<GraphSourceMode>("missions");
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(initialTaskId ?? null);
  const [direction, setDirection] = useState<OperatorGraphDirection>("LR");
  const [graph, setGraph] = useState<OperatorTaskGraph | null>(null);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [showMissionInspector, setShowMissionInspector] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [isLayouting, setIsLayouting] = useState(false);
  const [isBusy, setIsBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const selectedTask = useMemo(
    () => missions.find((task) => task.task_id === selectedTaskId) ?? null,
    [missions, selectedTaskId]
  );

  const loadGraph = useCallback(
    async (background = false) => {
      if (background) {
        setIsRefreshing(true);
      } else {
        setIsLoading(true);
      }
      try {
        const [tasks, dagResponse] = await Promise.all([
          fetchOperatorTasks(25, 0).catch(() => [] as OperatorTaskRecord[]),
          fetchActiveDag().catch(() => null),
        ]);

        setMissions(tasks);
        const plan =
          dagResponse?.active_plan &&
          Array.isArray(dagResponse.active_plan.steps) &&
          dagResponse.active_plan.steps.length > 0
            ? dagResponse.active_plan
            : null;
        setActiveDag(plan);

        setSelectedTaskId((previous) => {
          if (initialTaskId && tasks.some((task) => task.task_id === initialTaskId)) {
            return initialTaskId;
          }
          if (previous && tasks.some((task) => task.task_id === previous)) {
            return previous;
          }
          return tasks[0]?.task_id ?? null;
        });

        setSourceMode((previous) => {
          if (initialTaskId) return "missions";
          if (previous === "dag" && plan) return "dag";
          if (tasks.length > 0) return "missions";
          if (plan) return "dag";
          return previous;
        });

        setError(null);
      } catch (err: unknown) {
        setError(err instanceof Error ? err.message : "Failed to fetch operator task graph.");
      } finally {
        setIsLoading(false);
        setIsRefreshing(false);
      }
    },
    [initialTaskId]
  );

  const [prevInitialTaskId, setPrevInitialTaskId] = useState<string | undefined>(initialTaskId ?? undefined);
  if (initialTaskId !== prevInitialTaskId) {
    setPrevInitialTaskId(initialTaskId ?? undefined);
    if (initialTaskId) {
      setSourceMode("missions");
      setSelectedTaskId(initialTaskId);
    }
  }

  useEffect(() => {
    const initTimer = setTimeout(() => {
      void loadGraph();
    }, 0);
    const unsubOperator = subscribe("operator.*", () => void loadGraph(true));
    const unsubTask = subscribe("task.*", () => void loadGraph(true));
    const unsubApproval = subscribe("*", (event) => {
      if (event.eventType.startsWith("security.approval_")) {
        void loadGraph(true);
      }
    });
    const interval = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      void loadGraph(true);
    }, streamStatus === "CONNECTED" ? 30000 : 8000);

    return () => {
      clearTimeout(initTimer);
      unsubOperator();
      unsubTask();
      unsubApproval();
      clearInterval(interval);
    };
  }, [loadGraph, streamStatus, subscribe]);

  const rawGraph = useMemo<OperatorTaskGraph | null>(() => {
    if (sourceMode === "dag") {
      return activeDag ? buildActiveDagTaskGraph(activeDag) : null;
    }
    return selectedTask ? buildOperatorTaskGraph(selectedTask) : null;
  }, [activeDag, selectedTask, sourceMode]);

  useEffect(() => {
    let active = true;
    if (!rawGraph) {
      const t = setTimeout(() => {
        if (!active) return;
        setGraph(null);
        setSelectedNodeId(null);
      }, 0);
      return () => { active = false; clearTimeout(t); };
    }

    const startTimer = setTimeout(() => { if (active) setIsLayouting(true); }, 0);
    void layoutOperatorTaskGraph(rawGraph.nodes, rawGraph.edges, direction)
      .then((laidOut) => {
        if (!active) return;
        setGraph({ ...rawGraph, nodes: laidOut.nodes, edges: laidOut.edges });
        setSelectedNodeId((previous) => {
          if (previous && laidOut.nodes.some((node) => node.id === previous)) return previous;
          return laidOut.nodes[0]?.id ?? null;
        });
      })
      .catch(() => {
        if (!active) return;
        setGraph(rawGraph);
        setSelectedNodeId((previous) => {
          if (previous && rawGraph.nodes.some((node) => node.id === previous)) return previous;
          return rawGraph.nodes[0]?.id ?? null;
        });
      })
      .finally(() => {
        if (active) setIsLayouting(false);
      });

    return () => {
      active = false;
      clearTimeout(startTimer);
    };
  }, [rawGraph, direction]);

  const selectedNode = useMemo(
    () => graph?.nodes.find((node) => node.id === selectedNodeId) ?? null,
    [graph, selectedNodeId]
  );

  const flowNodes = useMemo<Node<OperatorGraphNodeData, "operator">[]>(
    () =>
      graph?.nodes.map((node) => ({
        id: node.id,
        type: "operator",
        position: node.position,
        data: { ...node.data, direction },
      })) ?? [],
    [direction, graph]
  );

  const flowEdges = useMemo<Edge[]>(
    () =>
      graph?.edges.map((edge) => {
        const color = EDGE_COLORS[edge.kind];
        const isActive = Boolean(edge.animated);
        return {
          id: edge.id,
          source: edge.source,
          target: edge.target,
          type: "smoothstep",
          pathOptions: { borderRadius: 6 },
          label: edge.label.replace(/_/g, " "),
          animated: false,
          zIndex: isActive ? 6 : 4,
          labelStyle: {
            fill: isActive ? "var(--primary)" : "var(--text-secondary)",
            fontSize: 9.5,
            fontFamily: 'var(--font-mono, "JetBrains Mono", ui-monospace, monospace)',
            fontWeight: 600,
            letterSpacing: "0.03em",
          },
          labelBgStyle: {
            fill: "var(--bg-surface)",
            fillOpacity: 0.96,
            stroke: isActive ? color : "var(--border-subtle)",
            strokeWidth: isActive ? 0.9 : 0.6,
          },
          labelBgPadding: [6, 3] as [number, number],
          labelBgBorderRadius: 3,
          style: {
            stroke: color,
            strokeWidth: isActive ? 2 : 1.25,
            opacity: isActive ? 1 : 0.85,
          },
          markerEnd: { type: MarkerType.ArrowClosed, color, width: 14, height: 14 },
        };
      }) ?? [],
    [graph]
  );

  const handleMissionChange = useCallback((taskId: string) => {
    setSourceMode("missions");
    setSelectedTaskId(taskId);
    setShowMissionInspector(false);
  }, []);

  const handleRetryTask = useCallback(
    async (taskId: string) => {
      setIsBusy(true);
      try {
        await retryOperatorTask(taskId);
        await loadGraph(true);
      } catch (err: unknown) {
        setError(err instanceof Error ? err.message : "Failed to retry mission.");
      } finally {
        setIsBusy(false);
      }
    },
    [loadGraph]
  );

  const handleBoostTask = useCallback(
    async (taskId: string) => {
      setIsBusy(true);
      try {
        await escalateOperatorTaskBoost(taskId);
        await loadGraph(true);
      } catch (err: unknown) {
        setError(err instanceof Error ? err.message : "Failed to escalate mission boost.");
      } finally {
        setIsBusy(false);
      }
    },
    [loadGraph]
  );

  const graphTitle =
    sourceMode === "dag"
      ? activeDag?.goal ?? null
      : selectedTask?.instruction ?? null;
  const graphState =
    sourceMode === "dag" ? activeDag?.status ?? null : selectedTask?.state ?? null;

  return (
    <div className="@container/graph flex h-full min-h-0 flex-col bg-surface text-ink-primary">
      <div className="border-b border-border-subtle bg-surface">
        <div className={cn("flex flex-wrap items-center gap-2", compact ? "px-3 py-2" : "px-3.5 py-2.5")}>
          <LayoutDashboard className="h-4 w-4 shrink-0 text-primary" />
          <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-primary">
            {isFa ? "گراف وظایف اپراتور" : "OPERATOR TASK GRAPH"}
          </span>
          {graphState && (
            <StatusBadge tone={taskStateTone(graphState)} className="text-[9px]">
              {graphState}
            </StatusBadge>
          )}
          <span className="shrink-0 whitespace-nowrap rounded-sm border border-border-subtle bg-canvas px-1.5 py-0.5 font-mono text-[9.5px] font-medium text-ink-secondary tabular-nums">
            {graph ? `${graph.nodes.length}N · ${graph.edges.length}E` : "--"}
          </span>

          <div className="ms-auto flex flex-wrap items-center gap-1.5">
            <div className="flex items-center rounded-md border border-border-subtle bg-canvas p-0.5 font-mono text-[9px]">
              <button
                type="button"
                aria-pressed={sourceMode === "missions"}
                onClick={() => {
                  setSourceMode("missions");
                  setShowMissionInspector(false);
                }}
                className={cn(
                  "rounded px-2 py-1 uppercase transition-opacity cursor-pointer",
                  sourceMode === "missions"
                    ? "bg-primary/15 text-primary"
                    : "text-ink-muted hover:text-ink-primary"
                )}
              >
                {isFa ? "مأموریت‌ها" : "Missions"}
              </button>
              <button
                type="button"
                aria-pressed={sourceMode === "dag"}
                disabled={!activeDag}
                onClick={() => {
                  setSourceMode("dag");
                  setShowMissionInspector(false);
                }}
                className={cn(
                  "rounded px-2 py-1 uppercase transition-opacity cursor-pointer disabled:cursor-not-allowed disabled:opacity-40",
                  sourceMode === "dag"
                    ? "bg-primary/15 text-primary"
                    : "text-ink-muted hover:text-ink-primary"
                )}
              >
                {isFa ? "DAG فعال" : "Active DAG"}
              </button>
            </div>

            <div className="flex items-center rounded-md border border-border-subtle bg-canvas p-0.5">
              <button
                type="button"
                aria-pressed={direction === "LR"}
                onClick={() => setDirection("LR")}
                aria-label="Layout left to right"
                title="Layout left to right"
                className={cn(
                  "inline-flex items-center gap-1 rounded px-2 py-1 font-mono text-[9px] uppercase transition-opacity cursor-pointer",
                  direction === "LR"
                    ? "bg-primary/15 text-primary"
                    : "text-ink-muted hover:text-ink-primary"
                )}
              >
                <ArrowRight className="h-3 w-3" />
                LR
              </button>
              <button
                type="button"
                aria-pressed={direction === "TB"}
                onClick={() => setDirection("TB")}
                aria-label="Layout top to bottom"
                title="Layout top to bottom"
                className={cn(
                  "inline-flex items-center gap-1 rounded px-2 py-1 font-mono text-[9px] uppercase transition-opacity cursor-pointer",
                  direction === "TB"
                    ? "bg-primary/15 text-primary"
                    : "text-ink-muted hover:text-ink-primary"
                )}
              >
                <ArrowDown className="h-3 w-3" />
                TB
              </button>
            </div>

            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              onClick={() => void loadGraph(true)}
              disabled={isRefreshing}
              className="azark-dag-icon-button"
              aria-label={isFa ? "به‌روزرسانی گراف" : "Refresh graph"}
              title={isFa ? "به‌روزرسانی گراف" : "Refresh graph"}
            >
              <RefreshCw className={cn("h-3.5 w-3.5", isRefreshing && "animate-spin")} />
            </Button>
          </div>
        </div>

        <div className={cn("flex flex-wrap items-center gap-2 border-t border-border-subtle", compact ? "px-3 py-2" : "px-3.5 py-2.5")}>
          {sourceMode === "missions" ? (
            <>
              <select
                value={selectedTaskId ?? ""}
                onChange={(event) => handleMissionChange(event.target.value)}
                aria-label={isFa ? "انتخاب مأموریت" : "Select mission"}
                className="h-7 min-w-[220px] max-w-full flex-1 rounded-md border border-border-subtle bg-canvas px-2 font-mono text-[10px] text-ink-primary outline-none hover:border-primary/45 focus:border-primary/60 sm:max-w-[460px]"
              >
                {missions.length === 0 && (
                  <option value="">
                    {isFa ? "مأموریتی موجود نیست" : "No operator missions"}
                  </option>
                )}
                {missions.map((mission) => (
                  <option key={mission.task_id} value={mission.task_id}>
                    {`${mission.state} · ${mission.task_id} · ${shortInstruction(mission.instruction)}`}
                  </option>
                ))}
              </select>
              {selectedTask?.verification?.verified && (
                <StatusBadge tone="emerald" className="text-[9px]">
                  <CheckCircle2 className="h-3 w-3" />
                  {isFa ? "تأییدشده" : "VERIFIED"}
                </StatusBadge>
              )}
            </>
          ) : (
            <div className="flex min-w-0 flex-wrap items-center gap-2 font-mono text-[10px] text-ink-muted">
              <Network className="h-3.5 w-3.5 shrink-0 text-primary" />
              <span>{isFa ? "طرح DAG فعال" : "ACTIVE DAG PLAN"}</span>
              {activeDag && (
                <span dir="ltr" className="shrink-0 whitespace-nowrap text-ink-secondary tabular-nums">
                  {activeDag.plan_id} · v{activeDag.version}
                </span>
              )}
            </div>
          )}
        </div>

        {graphTitle && (
          <div className={cn("border-t border-border-subtle", compact ? "px-3 py-1.5" : "px-3.5 py-2")}>
            <p
              dir="auto"
              title={graphTitle}
              style={{ unicodeBidi: "plaintext" }}
              className="line-clamp-2 text-xs font-medium text-ink-primary"
            >
              {graphTitle}
            </p>
          </div>
        )}
      </div>

      {error && (
        <InlineAlert
          message={error}
          onRetry={() => void loadGraph(true)}
          className="mx-3 mt-2.5 shrink-0"
        />
      )}

      <div className="flex min-h-0 flex-1 flex-col @2xl/graph:flex-row">
        <div
          className={cn(
            "relative min-h-[300px] flex-1 overflow-hidden bg-canvas",
            compact ? "min-h-[280px]" : "min-h-[360px]"
          )}
        >
          {isLayouting && (
            <div className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center bg-canvas/40">
              <div className="inline-flex items-center gap-2 rounded-md border border-primary/30 bg-surface px-3 py-1.5 font-mono text-[10px] text-primary">
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                {isFa ? "چیدمان ELK..." : "ELK LAYOUT..."}
              </div>
            </div>
          )}

          {isLoading && !graph ? (
            <div className="flex h-full min-h-[280px] items-center justify-center font-mono text-xs text-ink-secondary">
              <RefreshCw className="me-2 h-4 w-4 animate-spin text-primary" />
              {isFa ? "همگام‌سازی گراف وظایف..." : "SYNCING OPERATOR TASK GRAPH..."}
            </div>
          ) : flowNodes.length > 0 ? (
            <>
              <div className="pointer-events-none absolute start-2.5 top-2.5 z-10 flex max-w-[calc(100%-1.25rem)] flex-wrap items-center gap-x-3 gap-y-1 rounded-md border border-border-subtle bg-surface px-2.5 py-1.5 font-mono text-[9.5px] font-medium text-ink-secondary">
                {STATUS_LEGEND.map((item) => (
                  <span key={item.key} className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap">
                    <span className={cn("h-1.5 w-1.5 shrink-0 rounded-full", item.dot)} />
                    {isFa ? item.fa : item.en}
                  </span>
                ))}
              </div>
              <ReactFlow
                nodes={flowNodes}
                edges={flowEdges}
                nodeTypes={nodeTypes}
                className="azark-flow"
                proOptions={{ hideAttribution: true }}
                onNodeClick={(_, node) => {
                  setSelectedNodeId(node.id);
                  setShowMissionInspector(false);
                }}
                onPaneClick={() => {
                  setSelectedNodeId(null);
                  setShowMissionInspector(false);
                }}
                nodesConnectable={false}
                fitView
                fitViewOptions={{ padding: 0.18, minZoom: 0.5, maxZoom: 1.05 }}
                minZoom={0.25}
                maxZoom={1.8}
                nodesFocusable
                edgesFocusable={false}
                aria-label="Deterministic operator task graph"
              >
                <Background
                  id="dag-grid"
                  variant={BackgroundVariant.Lines}
                  gap={96}
                  size={1}
                  color="var(--az-grid-line)"
                />
                <Background
                  id="dag-dots"
                  variant={BackgroundVariant.Dots}
                  gap={22}
                  size={1}
                  color="var(--border-subtle)"
                />
                <Controls position="bottom-left" showInteractive={false} />
                {!compact && (
                  <MiniMap
                    pannable
                    zoomable
                    position="top-right"
                    nodeBorderRadius={3}
                    nodeStrokeWidth={2}
                    nodeStrokeColor="var(--bg-surface)"
                    nodeColor={(node) => {
                      const data = node.data as OperatorGraphNodeData;
                      if (data.status === "FAILED") return "var(--accent-danger)";
                      if (data.status === "PAUSED_FOR_APPROVAL") return "var(--accent-warning)";
                      if (data.status === "RUNNING") return "var(--primary)";
                      if (data.status === "COMPLETED") {
                        return "color-mix(in srgb, var(--accent-primary) 52%, var(--bg-surface))";
                      }
                      return "var(--border-strong)";
                    }}
                  />
                )}
              </ReactFlow>
            </>
          ) : (
            <div className="flex h-full min-h-[280px] items-center justify-center p-5">
              <EmptyPlaceholder
                icon={<GitBranch className="h-5 w-5" />}
                title={
                  sourceMode === "dag"
                    ? isFa ? "طرح DAG فعالی وجود ندارد" : "No active DAG plan"
                    : isFa ? "مأموریت قابل نمایشی وجود ندارد" : "No operator mission selected"
                }
                description={
                  sourceMode === "dag"
                    ? isFa ? "پس از ثبت یک مأموریت، طرح اجرایی در اینجا نمایش داده می‌شود." : "Dispatch a mission to populate the active execution plan."
                    : isFa ? "از انتخابگر بالا یک مأموریت واقعی را انتخاب کنید." : "Choose a real mission from the selector above."
                }
                action={(
                  <Button type="button" variant="outline" size="sm" onClick={() => void loadGraph(true)}>
                    {isFa ? "به‌روزرسانی" : "Refresh"}
                  </Button>
                )}
              />
            </div>
          )}
        </div>

        <aside
          className={cn(
            "flex min-h-0 shrink-0 flex-col border-t border-border-subtle bg-canvas @2xl/graph:border-s @2xl/graph:border-t-0",
            compact ? "w-full @2xl/graph:w-[300px]" : "w-full @2xl/graph:w-[350px]"
          )}
        >
          {showMissionInspector && selectedTask ? (
            <div className="min-h-0 flex-1 overflow-hidden">
              <WorkInspector
                task={selectedTask}
                locale={locale}
                isBusy={isBusy}
                onClose={() => setShowMissionInspector(false)}
                onRetryTask={handleRetryTask}
                onBoostTask={handleBoostTask}
                embedded
              />
            </div>
          ) : selectedNode ? (
            <>
              <div className="flex items-start justify-between gap-2 border-b border-border-subtle px-3 py-2.5">
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5 font-mono text-[9px] uppercase tracking-wider text-primary">
                    <ShieldCheck className="h-3.5 w-3.5" />
                    <span>{isFa ? "بازرس گره" : "NODE INSPECTOR"}</span>
                  </div>
                  <div dir="auto" style={{ unicodeBidi: "plaintext" }} className="mt-1 line-clamp-2 text-xs font-semibold text-ink-primary">
                    {selectedNode.data.title}
                  </div>
                  <div dir="ltr" className="mt-0.5 truncate font-mono text-[9px] text-ink-muted">
                    {selectedNode.id}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setSelectedNodeId(null)}
                  aria-label="Close node inspector"
                  className="rounded p-1 text-ink-muted hover:bg-surface-elevated hover:text-ink-primary cursor-pointer"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>

              <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3">
                <div className="flex flex-wrap items-center gap-1.5">
                  <StatusBadge tone={taskStateTone(selectedNode.data.status)} className="text-[9px]">
                    {selectedNode.data.status}
                  </StatusBadge>
                  <span className="shrink-0 whitespace-nowrap rounded border border-border-subtle bg-surface px-1.5 py-0.5 font-mono text-[9.5px] uppercase text-ink-secondary">
                    {selectedNode.data.kind}
                  </span>
                  {typeof selectedNode.data.meta?.stepIndex === "number" && (
                    <span className="shrink-0 whitespace-nowrap rounded border border-border-subtle bg-surface px-1.5 py-0.5 font-mono text-[9.5px] font-medium text-ink-secondary tabular-nums">
                      {typeof selectedNode.data.meta?.stepCount === "number"
                        ? `STEP ${String(selectedNode.data.meta.stepIndex).padStart(2, "0")}/${String(selectedNode.data.meta.stepCount).padStart(2, "0")}`
                        : `STEP ${String(selectedNode.data.meta.stepIndex).padStart(2, "0")}`}
                    </span>
                  )}
                  {typeof selectedNode.data.meta?.duration === "string" &&
                    selectedNode.data.meta.duration.length > 0 && (
                      <span className="shrink-0 whitespace-nowrap rounded border border-border-subtle bg-surface px-1.5 py-0.5 font-mono text-[9.5px] font-medium text-ink-secondary tabular-nums">
                        {selectedNode.data.meta.duration}
                      </span>
                    )}
                  {selectedNode.data.riskLevel && (
                    <StatusBadge tone={String(selectedNode.data.riskLevel).toUpperCase().includes("HIGH") ? "rose" : "amber"} className="shrink-0 whitespace-nowrap text-[9.5px]">
                      {isFa ? "ریسک" : "RISK"} {selectedNode.data.riskLevel}
                    </StatusBadge>
                  )}
                </div>

                {selectedNode.data.subtitle && (
                  <p dir="auto" style={{ unicodeBidi: "plaintext" }} className="text-[11px] leading-relaxed text-ink-secondary">
                    {selectedNode.data.subtitle}
                  </p>
                )}

                <div>
                  <div className="mb-1 font-mono text-[9px] uppercase tracking-wider text-ink-muted">
                    {isFa ? "داده گره" : "NODE PAYLOAD"}
                  </div>
                  <pre
                    dir="ltr"
                    className="max-h-72 overflow-auto whitespace-pre-wrap break-all rounded-md border border-border-subtle bg-surface p-2.5 text-[10px] leading-4 text-ink-secondary"
                  >
                    {JSON.stringify(
                      {
                        id: selectedNode.id,
                        kind: selectedNode.data.kind,
                        title: selectedNode.data.title,
                        status: selectedNode.data.status,
                        riskLevel: selectedNode.data.riskLevel ?? null,
                        stepId: selectedNode.data.stepId ?? null,
                        toolName: selectedNode.data.toolName ?? null,
                        payload: selectedNode.data.payload ?? null,
                        meta: selectedNode.data.meta ?? null,
                      },
                      null,
                      2
                    )}
                  </pre>
                </div>

                {selectedTask && (
                  <button
                    type="button"
                    onClick={() => {
                      setShowMissionInspector(true);
                      onSelectTaskForInspector?.(selectedTask);
                    }}
                    className="inline-flex w-full items-center justify-center gap-1.5 rounded-md border border-primary/35 bg-primary/10 px-2.5 py-1.5 font-mono text-[10px] text-primary transition-opacity hover:bg-primary/20 cursor-pointer"
                  >
                    <LayoutDashboard className="h-3.5 w-3.5" />
                    {isFa ? "بازرسی کامل مأموریت" : "Inspect full mission"}
                  </button>
                )}
              </div>
            </>
          ) : (
            <div className="flex h-full min-h-[180px] flex-col items-center justify-center gap-2 p-4 text-center">
              <ShieldCheck className="h-5 w-5 text-ink-muted" />
              <div className="font-mono text-[10px] uppercase tracking-wider text-ink-muted">
                {isFa ? "یک گره را انتخاب کنید" : "Select a node"}
              </div>
              <p className="max-w-[220px] text-[10px] leading-relaxed text-ink-muted">
                {isFa
                  ? "برای مشاهده داده دقیق گره، روی هر کارت در گراف کلیک کنید."
                  : "Click any graph card to inspect its exact metadata and execution payload."}
              </p>
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}
