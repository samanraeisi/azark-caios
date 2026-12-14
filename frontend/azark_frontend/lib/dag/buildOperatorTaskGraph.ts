import type {
  OperatorTaskRecord,
  OperatorTaskState,
  ValidatedActionStep,
} from "@/services/operatorApi";
import ELK from "elkjs/lib/elk.bundled.js";

export type OperatorGraphDirection = "LR" | "TB";

export type OperatorGraphNodeKind =
  | "TASK"
  | "PLAN_STEP"
  | "TOOL_CALL"
  | "APPROVAL_GATE"
  | "VERIFICATION";

export type OperatorGraphNodeStatus =
  | "PENDING"
  | "RUNNING"
  | "COMPLETED"
  | "FAILED"
  | "PAUSED_FOR_APPROVAL";

export type OperatorGraphEdgeKind =
  | "DEPENDS_ON"
  | "TRIGGERED"
  | "GATED_BY"
  | "PRODUCED";

export interface OperatorGraphNodeData {
  [key: string]: unknown;
  kind: OperatorGraphNodeKind;
  title: string;
  subtitle?: string;
  status: OperatorGraphNodeStatus;
  riskLevel?: string | null;
  stepId?: string;
  toolName?: string;
  instruction?: string;
  payload?: Record<string, unknown> | null;
  meta?: Record<string, unknown>;
  direction?: OperatorGraphDirection;
}

export interface OperatorGraphNode {
  id: string;
  kind: OperatorGraphNodeKind;
  position: { x: number; y: number };
  data: OperatorGraphNodeData;
}

export interface OperatorGraphEdge {
  id: string;
  source: string;
  target: string;
  kind: OperatorGraphEdgeKind;
  label: OperatorGraphEdgeKind;
  animated?: boolean;
}

export interface OperatorTaskGraph {
  taskId: string;
  instruction: string;
  state: OperatorTaskState;
  nodes: OperatorGraphNode[];
  edges: OperatorGraphEdge[];
}

export interface LaidOutOperatorTaskGraph {
  nodes: OperatorGraphNode[];
  edges: OperatorGraphEdge[];
}

const NODE_WIDTH = 272;

const NODE_HEIGHT: Record<OperatorGraphNodeKind, number> = {
  TASK: 156,
  PLAN_STEP: 142,
  TOOL_CALL: 128,
  APPROVAL_GATE: 132,
  VERIFICATION: 136,
};

const ACTIVE_STATES = new Set<OperatorTaskState>([
  "RECEIVED",
  "OBSERVING",
  "UNDERSTANDING",
  "DIAGNOSING",
  "VERIFYING",
]);

function toRecord(value: unknown): Record<string, unknown> | null {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return null;
  return value as Record<string, unknown>;
}

function parseTime(value?: string | null): number | null {
  if (!value) return null;
  const parsed = new Date(value).getTime();
  return Number.isNaN(parsed) ? null : parsed;
}

function formatDuration(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return "--";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  const seconds = ms / 1000;
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  const minutes = Math.floor(seconds / 60);
  const remaining = Math.round(seconds % 60);
  return `${minutes}m ${remaining}s`;
}

function isHighRisk(riskLevel?: string | null): boolean {
  const risk = String(riskLevel ?? "").toUpperCase();
  return risk === "HIGH" || risk === "CRITICAL" || risk.includes("HIGH");
}

function mapTaskStatus(state: OperatorTaskState): OperatorGraphNodeStatus {
  if (state === "COMPLETED") return "COMPLETED";
  if (state === "FAILED" || state === "CANCELLED" || state === "INTERRUPTED") return "FAILED";
  if (state === "PAUSED_FOR_APPROVAL") return "PAUSED_FOR_APPROVAL";
  if (ACTIVE_STATES.has(state)) return "RUNNING";
  return "PENDING";
}

function mapVerificationStatus(task: OperatorTaskRecord): OperatorGraphNodeStatus {
  if (task.verification?.verified) return "COMPLETED";
  if (task.state === "FAILED" || task.state === "CANCELLED" || task.state === "INTERRUPTED") return "FAILED";
  if (task.state === "VERIFYING") return "RUNNING";
  return "PENDING";
}

function mapGateStatus(task: OperatorTaskRecord): OperatorGraphNodeStatus {
  if (task.state === "PAUSED_FOR_APPROVAL" || Boolean(task.pending_approval_id)) return "PAUSED_FOR_APPROVAL";
  if (task.state === "COMPLETED") return "COMPLETED";
  if (task.state === "FAILED" || task.state === "CANCELLED" || task.state === "INTERRUPTED") return "FAILED";
  return "PENDING";
}

function resolvePendingStep(task: OperatorTaskRecord, step: ValidatedActionStep, index: number, stepCount: number): boolean {
  if (task.pending_step?.step_id && step.step_id) {
    return task.pending_step.step_id === step.step_id;
  }
  if (task.state === "PAUSED_FOR_APPROVAL") {
    return index === Math.max(0, stepCount - 1);
  }
  return false;
}

function resolveStepOutput(
  task: OperatorTaskRecord,
  step: ValidatedActionStep,
  index: number,
  stepCount: number
): Record<string, unknown> | null {
  const outputs = toRecord(task.step_execution_output);
  if (!outputs) return null;

  const candidates = [
    step.step_id,
    step.tool_name,
    String(index),
    String(index + 1),
  ].filter((key): key is string => Boolean(key));

  for (const key of candidates) {
    if (!(key in outputs)) continue;
    const value = outputs[key];
    return toRecord(value) ?? { value };
  }

  if (stepCount === 1) {
    const keys = Object.keys(outputs);
    if (keys.length === 1) {
      const value = outputs[keys[0]];
      return toRecord(value) ?? { value };
    }
  }

  return null;
}

function resolveStepStatus(
  task: OperatorTaskRecord,
  step: ValidatedActionStep,
  index: number,
  stepCount: number,
  hasOutput: boolean,
  isPendingStep: boolean
): OperatorGraphNodeStatus {
  if (hasOutput) return "COMPLETED";
  if (task.state === "COMPLETED") return "COMPLETED";
  if (task.state === "FAILED" || task.state === "CANCELLED" || task.state === "INTERRUPTED") return "FAILED";
  if (task.state === "PAUSED_FOR_APPROVAL") {
    return isPendingStep ? "PAUSED_FOR_APPROVAL" : "PENDING";
  }
  if (ACTIVE_STATES.has(task.state)) {
    return index === 0 ? "RUNNING" : "PENDING";
  }
  return "PENDING";
}

function previewArguments(args?: Record<string, unknown> | null): string | null {
  if (!args) return null;
  try {
    const serialized = JSON.stringify(args);
    if (!serialized || serialized === "{}") return null;
    return serialized.length > 140 ? `${serialized.slice(0, 137)}...` : serialized;
  } catch {
    return null;
  }
}

function stepSubtitle(step: ValidatedActionStep): string {
  const rationale = String(step.rationale ?? "").trim();
  if (rationale) return rationale;
  const args = previewArguments(step.arguments);
  if (args) return args;
  return step.requires_human_approval ? "Owner approval required" : "Deterministic plan step";
}

function highestRisk(steps: ValidatedActionStep[]): string | null {
  const order = ["CRITICAL", "HIGH", "MEDIUM", "LOW"];
  for (const level of order) {
    const match = steps.find((step) => String(step.risk_level ?? "").toUpperCase().includes(level));
    if (match) return match.risk_level;
  }
  return steps[0]?.risk_level ?? null;
}

/**
 * Deterministically builds a semantic Operator Task Graph from a real task record.
 * The builder never derives nodes or labels from free-form text: every node maps to
 * an explicit lifecycle state, approved plan step, execution output, approval gate,
 * or verification record present on the OperatorTaskRecord.
 */
export function buildOperatorTaskGraph(task: OperatorTaskRecord): OperatorTaskGraph {
  const taskNodeId = `task:${task.task_id}`;
  const steps = Array.isArray(task.validated_plan?.approved_steps)
    ? task.validated_plan.approved_steps
    : [];

  const createdAt = parseTime(task.created_at);
  const updatedAt = parseTime(task.updated_at);
  const durationMs =
    createdAt !== null && updatedAt !== null && updatedAt >= createdAt
      ? updatedAt - createdAt
      : null;
  const durationLabel = durationMs !== null ? formatDuration(durationMs) : null;

  const nodes: OperatorGraphNode[] = [];
  const edges: OperatorGraphEdge[] = [];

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

  nodes.push({
    id: taskNodeId,
    kind: "TASK",
    position: { x: 0, y: 0 },
    data: {
      kind: "TASK",
      title: task.instruction || task.task_id,
      subtitle: `${task.task_id} · ${task.lifecycle_stage ?? task.state}`,
      status: mapTaskStatus(task.state),
      instruction: task.instruction,
      payload: {
        task_id: task.task_id,
        session_id: task.session_id,
        engine: task.engine,
        state: task.state,
        lifecycle_stage: task.lifecycle_stage ?? null,
        require_verification: task.require_verification,
        created_at: task.created_at,
        updated_at: task.updated_at,
      },
      meta: {
        taskId: task.task_id,
        engine: task.engine,
        state: task.state,
        lifecycleStage: task.lifecycle_stage ?? null,
        durationMs,
        duration: durationLabel,
        retryOfTaskId: task.retry_of_task_id ?? null,
      },
    },
  });

  const planNodeIds: string[] = [];
  const toolNodeIds: string[] = [];
  const gatedPlanNodeIds: string[] = [];
  let previousPlanNodeId: string | null = null;

  steps.forEach((step, index) => {
    const stepKey = step.step_id || `step-${index + 1}`;
    const nodeKey = `${index}:${stepKey}`;
    const planNodeId = `plan:${task.task_id}:${nodeKey}`;
    const toolNodeId = `tool:${task.task_id}:${nodeKey}`;

    const output = resolveStepOutput(task, step, index, steps.length);
    const pendingStep = resolvePendingStep(task, step, index, steps.length);
    const status = resolveStepStatus(
      task,
      step,
      index,
      steps.length,
      Boolean(output),
      pendingStep
    );

    nodes.push({
      id: planNodeId,
      kind: "PLAN_STEP",
      position: { x: 0, y: 0 },
      data: {
        kind: "PLAN_STEP",
        title: step.tool_name || `Step ${index + 1}`,
        subtitle: stepSubtitle(step),
        status,
        riskLevel: step.risk_level ?? null,
        stepId: stepKey,
        toolName: step.tool_name,
        payload: {
          step_id: step.step_id,
          tool_name: step.tool_name,
          arguments: step.arguments,
          rationale: step.rationale,
          risk_level: step.risk_level,
          requires_human_approval: step.requires_human_approval,
        },
        meta: {
          stepIndex: index + 1,
          stepCount: steps.length,
          rationale: step.rationale,
          argumentsPreview: previewArguments(step.arguments),
          requiresHumanApproval: step.requires_human_approval,
        },
      },
    });

    if (previousPlanNodeId) {
      addEdge(previousPlanNodeId, planNodeId, "DEPENDS_ON", status === "RUNNING");
    } else {
      addEdge(taskNodeId, planNodeId, "TRIGGERED", status === "RUNNING");
    }

    nodes.push({
      id: toolNodeId,
      kind: "TOOL_CALL",
      position: { x: 0, y: 0 },
      data: {
        kind: "TOOL_CALL",
        title: step.tool_name || `Tool call ${index + 1}`,
        subtitle: output
          ? "Execution output captured"
          : status === "PAUSED_FOR_APPROVAL"
            ? "Awaiting owner approval"
            : status === "FAILED"
              ? "Execution failed before output"
              : "No execution output recorded",
        status,
        riskLevel: step.risk_level ?? null,
        stepId: stepKey,
        toolName: step.tool_name,
        payload: output,
        meta: {
          stepIndex: index + 1,
          stepId: stepKey,
          toolName: step.tool_name,
          hasOutput: Boolean(output),
          durationMs,
          duration: durationLabel,
        },
      },
    });

    addEdge(planNodeId, toolNodeId, "TRIGGERED", status === "RUNNING");

    if (
      step.requires_human_approval ||
      isHighRisk(step.risk_level) ||
      pendingStep
    ) {
      gatedPlanNodeIds.push(planNodeId);
    }

    planNodeIds.push(planNodeId);
    toolNodeIds.push(toolNodeId);
    previousPlanNodeId = planNodeId;
  });

  const requiresGate =
    task.state === "PAUSED_FOR_APPROVAL" ||
    Boolean(task.pending_step) ||
    steps.some((step) => step.requires_human_approval || isHighRisk(step.risk_level));

  if (requiresGate) {
    const gateNodeId = `gate:${task.task_id}`;
    const pendingStep = task.pending_step ?? null;
    const gateTargets = gatedPlanNodeIds.length
      ? gatedPlanNodeIds
      : planNodeIds.length
        ? [planNodeIds[0]]
        : [];

    nodes.push({
      id: gateNodeId,
      kind: "APPROVAL_GATE",
      position: { x: 0, y: 0 },
      data: {
        kind: "APPROVAL_GATE",
        title: "Owner approval gate",
        subtitle: pendingStep
          ? `${pendingStep.tool_name} · ${pendingStep.risk_level}`
          : "High-risk action confirmation",
        status: mapGateStatus(task),
        riskLevel: pendingStep?.risk_level ?? highestRisk(steps),
        stepId: pendingStep?.step_id,
        toolName: pendingStep?.tool_name,
        payload: {
          pending_approval_id: task.pending_approval_id ?? null,
          pending_step: pendingStep,
          gated_step_ids: steps
            .filter((step) => step.requires_human_approval || isHighRisk(step.risk_level))
            .map((step) => step.step_id),
        },
        meta: {
          pendingApprovalId: task.pending_approval_id ?? null,
          pendingStepId: pendingStep?.step_id ?? null,
          awaitingOwner: task.state === "PAUSED_FOR_APPROVAL",
        },
      },
    });

    addEdge(
      taskNodeId,
      gateNodeId,
      "GATED_BY",
      task.state === "PAUSED_FOR_APPROVAL"
    );

    gateTargets.forEach((targetId) => {
      addEdge(gateNodeId, targetId, "GATED_BY", task.state === "PAUSED_FOR_APPROVAL");
    });
  }

  const verificationNodeId = `verify:${task.task_id}`;
  const evidence = task.verification?.evidence ?? [];
  const checksRun = task.verification?.checks_run ?? [];
  const failureReason =
    task.error_message ||
    (task.verification?.verified === false ? task.verification?.summary ?? null : null);

  nodes.push({
    id: verificationNodeId,
    kind: "VERIFICATION",
    position: { x: 0, y: 0 },
    data: {
      kind: "VERIFICATION",
      title: task.verification?.verified
        ? "Verification passed"
        : task.state === "FAILED"
          ? "Verification failed"
          : "Verification pending",
      subtitle: `${evidence.length} evidence · ${checksRun.length} checks`,
      status: mapVerificationStatus(task),
      payload: {
        verified: Boolean(task.verification?.verified),
        checks_run: checksRun,
        evidence,
        summary: task.verification?.summary ?? null,
        failure_reason: failureReason,
      },
      meta: {
        verified: Boolean(task.verification?.verified),
        evidenceCount: evidence.length,
        checksRunCount: checksRun.length,
        failureReason,
      },
    },
  });

  if (toolNodeIds.length > 0) {
    toolNodeIds.forEach((toolNodeId) => {
      addEdge(toolNodeId, verificationNodeId, "PRODUCED", task.state === "VERIFYING");
    });
  } else {
    addEdge(taskNodeId, verificationNodeId, "PRODUCED", task.state === "VERIFYING");
  }

  return {
    taskId: task.task_id,
    instruction: task.instruction,
    state: task.state,
    nodes,
    edges,
  };
}

function gridFallback(
  nodes: OperatorGraphNode[],
  direction: OperatorGraphDirection
): OperatorGraphNode[] {
  const columnWidth = direction === "LR" ? 320 : 288;
  const rowHeight = direction === "LR" ? 176 : 176;
  const columnCount =
    direction === "LR"
      ? Math.min(4, Math.max(1, Math.ceil(Math.sqrt(nodes.length))))
      : Math.min(3, Math.max(1, Math.ceil(Math.sqrt(nodes.length))));

  return nodes.map((node, index) => ({
    ...node,
    position: {
      x: 40 + (index % columnCount) * columnWidth,
      y: 40 + Math.floor(index / columnCount) * rowHeight,
    },
  }));
}

/**
 * Runs ELK layout in the browser-safe bundled build. Importing the bundled entry
 * prevents Next.js/Turbopack from resolving the Node-only web-worker dependency.
 * If ELK throws for any reason, a deterministic grid layout is returned instead.
 */
export async function layoutOperatorTaskGraph(
  nodes: OperatorGraphNode[],
  edges: OperatorGraphEdge[],
  direction: OperatorGraphDirection
): Promise<LaidOutOperatorTaskGraph> {
  if (nodes.length === 0) return { nodes, edges };

  try {
    const elk = new ELK();
    const graph = {
      id: "operator-task-graph",
      layoutOptions: {
        "elk.algorithm": "layered",
        "elk.direction": direction === "LR" ? "RIGHT" : "DOWN",
        "elk.edgeRouting": "ORTHOGONAL",
        "elk.spacing.nodeNode": "44",
        "elk.layered.spacing.nodeNodeBetweenLayers": "96",
        "elk.layered.nodePlacement.strategy": "NETWORK_SIMPLEX",
        "elk.padding": "[top=40,left=40,bottom=40,right=40]",
        "elk.layered.considerModelOrder.strategy": "NODES_AND_EDGES",
        "elk.randomSeed": "1",
      },
      children: nodes.map((node) => ({
        id: node.id,
        width: NODE_WIDTH,
        height: NODE_HEIGHT[node.kind] ?? 136,
      })),
      edges: edges.map((edge) => ({
        id: edge.id,
        sources: [edge.source],
        targets: [edge.target],
      })),
    };

    const laidOut = await elk.layout(graph);
    const children = Array.isArray(laidOut.children) ? laidOut.children : [];
    const positions = new Map<string, { x: number; y: number }>();

    children.forEach((child) => {
      if (typeof child.id === "string") {
        positions.set(child.id, {
          x: typeof child.x === "number" ? child.x : 0,
          y: typeof child.y === "number" ? child.y : 0,
        });
      }
    });

    return {
      nodes: nodes.map((node) => ({
        ...node,
        position: positions.get(node.id) ?? node.position,
      })),
      edges,
    };
  } catch {
    return { nodes: gridFallback(nodes, direction), edges };
  }
}
