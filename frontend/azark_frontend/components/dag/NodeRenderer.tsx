import React from "react";
import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import {
  AlertTriangle,
  CheckCircle2,
  CircleDashed,
  Clock,
  GitBranch,
  Loader2,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  Workflow,
} from "lucide-react";
import type {
  OperatorGraphNodeData,
  OperatorGraphNodeKind,
  OperatorGraphNodeStatus,
} from "@/lib/dag/buildOperatorTaskGraph";

type OperatorFlowNode = Node<OperatorGraphNodeData, "operator">;

const KIND_META: Record<
  OperatorGraphNodeKind,
  { label: string; icon: React.ReactNode; accent: string }
> = {
  TASK: {
    label: "TASK",
    icon: <Workflow className="h-3.5 w-3.5" />,
    accent: "border-primary/35 bg-primary/10 text-primary",
  },
  PLAN_STEP: {
    label: "PLAN",
    icon: <GitBranch className="h-3.5 w-3.5" />,
    accent: "border-info-accent/35 bg-info-accent/10 text-info-accent",
  },
  TOOL_CALL: {
    label: "TOOL",
    icon: <Terminal className="h-3.5 w-3.5" />,
    accent: "border-violet-accent/35 bg-violet-accent/10 text-violet-accent",
  },
  APPROVAL_GATE: {
    label: "GATE",
    icon: <ShieldAlert className="h-3.5 w-3.5" />,
    accent: "border-amber-accent/40 bg-amber-accent/10 text-amber-accent",
  },
  VERIFICATION: {
    label: "VERIFY",
    icon: <ShieldCheck className="h-3.5 w-3.5" />,
    accent: "border-emerald-accent/35 bg-emerald-accent/10 text-emerald-accent",
  },
};

const STATUS_META: Record<
  OperatorGraphNodeStatus,
  { card: string; text: string; label: string; icon: React.ReactNode }
> = {
  COMPLETED: {
    card: "border-emerald-accent/40",
    text: "text-emerald-accent",
    label: "COMPLETED",
    icon: <CheckCircle2 className="h-3.5 w-3.5" />,
  },
  RUNNING: {
    card: "border-primary ring-1 ring-primary/25",
    text: "text-primary",
    label: "RUNNING",
    icon: <Loader2 className="h-3.5 w-3.5 animate-spin" />,
  },
  PAUSED_FOR_APPROVAL: {
    card: "border-amber-accent/65",
    text: "text-amber-accent",
    label: "AWAITING APPROVAL",
    icon: <ShieldAlert className="h-3.5 w-3.5" />,
  },
  FAILED: {
    card: "border-rose-accent/55",
    text: "text-rose-accent",
    label: "FAILED",
    icon: <AlertTriangle className="h-3.5 w-3.5" />,
  },
  PENDING: {
    card: "border-border-subtle",
    text: "text-ink-muted",
    label: "PENDING",
    icon: <CircleDashed className="h-3.5 w-3.5" />,
  },
};

function riskTone(riskLevel?: string | null): string {
  const risk = String(riskLevel ?? "").toUpperCase();
  if (risk.includes("CRITICAL") || risk.includes("HIGH")) {
    return "border-rose-accent/45 bg-rose-accent/10 text-rose-accent";
  }
  if (risk.includes("MEDIUM")) {
    return "border-amber-accent/45 bg-amber-accent/10 text-amber-accent";
  }
  return "border-emerald-accent/40 bg-emerald-accent/10 text-emerald-accent";
}

export default function NodeRenderer({ data, selected }: NodeProps<OperatorFlowNode>) {
  const kind = KIND_META[data.kind];
  const status = STATUS_META[data.status];
  const isTopBottom = data.direction === "TB";
  const stepIndex = typeof data.meta?.stepIndex === "number" ? data.meta.stepIndex : null;
  const stepLabel = stepIndex !== null ? `STEP ${String(stepIndex).padStart(2, "0")}` : null;
  const duration =
    typeof data.meta?.duration === "string" && data.meta.duration.length > 0
      ? data.meta.duration
      : null;
  const showFooter = Boolean(data.riskLevel || (data.toolName && data.kind !== "PLAN_STEP" && data.kind !== "TOOL_CALL") || duration);

  return (
    <>
      <Handle
        type="target"
        position={isTopBottom ? Position.Top : Position.Left}
        isConnectable={false}
        className="!h-2 !w-2 !border !border-canvas !bg-primary"
      />
      <div
        role="group"
        aria-label={`${data.kind}, ${data.title}, ${data.status}`}
        className={`relative w-[288px] rounded-lg border bg-surface px-3 py-2.5 text-left transition-opacity duration-150 ${status.card} ${
          selected ? "border-primary ring-2 ring-primary/35" : "hover:border-border-strong"
        }`}
      >
        <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
          <span
            className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-md border px-1.5 py-0.5 font-mono text-[9px] font-semibold uppercase tracking-wider ${kind.accent}`}
          >
            {kind.icon}
            {kind.label}
          </span>
          <span
            className={`inline-flex items-center gap-1 whitespace-nowrap font-mono text-[9px] font-semibold uppercase tracking-wide ${status.text}`}
          >
            {status.icon}
            {status.label}
          </span>
        </div>

        <div className="mt-2 flex items-start gap-2">
          {stepLabel && (
            <span className="mt-px inline-flex shrink-0 items-center rounded-sm border border-border-subtle bg-canvas px-1.5 py-0.5 font-mono text-[9px] font-semibold leading-none text-ink-secondary tabular-nums">
              {stepLabel}
            </span>
          )}
          <h4
            dir="auto"
            title={data.title}
            style={{ unicodeBidi: "plaintext" }}
            className="min-w-0 flex-1 break-words font-mono text-xs font-semibold leading-snug text-ink-primary line-clamp-2"
          >
            {data.title}
          </h4>
        </div>

        {data.subtitle && (
          <p
            dir="auto"
            title={data.subtitle}
            style={{ unicodeBidi: "plaintext" }}
            className="mt-1.5 line-clamp-2 break-words text-[10px] leading-relaxed text-ink-secondary"
          >
            {data.subtitle}
          </p>
        )}

        {showFooter && (
          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            {data.riskLevel && (
              <span
                className={`whitespace-nowrap rounded-sm border px-1.5 py-0.5 font-mono text-[9px] uppercase ${riskTone(data.riskLevel)}`}
              >
                risk {data.riskLevel}
              </span>
            )}
            {data.toolName && data.kind !== "PLAN_STEP" && data.kind !== "TOOL_CALL" && (
              <span
                title={data.toolName}
                className="max-w-full truncate rounded-sm border border-border-subtle bg-canvas px-1.5 py-0.5 font-mono text-[9px] text-ink-secondary"
              >
                {data.toolName}
              </span>
            )}
            {duration && (
              <span className="inline-flex items-center gap-1 whitespace-nowrap rounded-sm border border-border-subtle bg-canvas px-1.5 py-0.5 font-mono text-[9px] font-medium text-ink-secondary tabular-nums">
                <Clock className="h-2.5 w-2.5" />
                {duration}
              </span>
            )}
          </div>
        )}
      </div>
      <Handle
        type="source"
        position={isTopBottom ? Position.Bottom : Position.Right}
        isConnectable={false}
        className="!h-2 !w-2 !border !border-canvas !bg-primary"
      />
    </>
  );
}
