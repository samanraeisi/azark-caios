import React from "react";
import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import {
  AlertTriangle,
  CheckCircle2,
  CircleDashed,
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
    accent: "border-[#34D399]/30 bg-[#34D399]/10 text-[#34D399]",
  },
  PLAN_STEP: {
    label: "PLAN",
    icon: <GitBranch className="h-3.5 w-3.5" />,
    accent: "border-[#38BDF8]/30 bg-[#38BDF8]/10 text-[#38BDF8]",
  },
  TOOL_CALL: {
    label: "TOOL",
    icon: <Terminal className="h-3.5 w-3.5" />,
    accent: "border-[#A78BFA]/30 bg-[#A78BFA]/10 text-[#A78BFA]",
  },
  APPROVAL_GATE: {
    label: "GATE",
    icon: <ShieldAlert className="h-3.5 w-3.5" />,
    accent: "border-[#F59E0B]/35 bg-[#F59E0B]/10 text-[#F59E0B]",
  },
  VERIFICATION: {
    label: "VERIFY",
    icon: <ShieldCheck className="h-3.5 w-3.5" />,
    accent: "border-[#34D399]/30 bg-[#34D399]/10 text-[#34D399]",
  },
};

const STATUS_META: Record<
  OperatorGraphNodeStatus,
  { ring: string; text: string; icon: React.ReactNode }
> = {
  COMPLETED: {
    ring: "border-[#34D399]/45 ring-[#34D399]/30",
    text: "text-[#34D399]",
    icon: <CheckCircle2 className="h-3.5 w-3.5" />,
  },
  RUNNING: {
    ring: "border-[#38BDF8]/55 ring-[#38BDF8]/35",
    text: "text-[#38BDF8]",
    icon: <Loader2 className="h-3.5 w-3.5 animate-spin" />,
  },
  PAUSED_FOR_APPROVAL: {
    ring: "border-[#F59E0B]/60 ring-[#F59E0B]/40",
    text: "text-[#F59E0B]",
    icon: <ShieldAlert className="h-3.5 w-3.5" />,
  },
  FAILED: {
    ring: "border-[#F87171]/55 ring-[#F87171]/35",
    text: "text-[#F87171]",
    icon: <AlertTriangle className="h-3.5 w-3.5" />,
  },
  PENDING: {
    ring: "border-border-strong ring-white/5",
    text: "text-ink-muted",
    icon: <CircleDashed className="h-3.5 w-3.5" />,
  },
};

function riskTone(riskLevel?: string | null): string {
  const risk = String(riskLevel ?? "").toUpperCase();
  if (risk.includes("CRITICAL") || risk.includes("HIGH")) {
    return "border-[#F87171]/40 bg-[#F87171]/10 text-[#F87171]";
  }
  if (risk.includes("MEDIUM")) {
    return "border-[#F59E0B]/40 bg-[#F59E0B]/10 text-[#F59E0B]";
  }
  return "border-[#34D399]/35 bg-[#34D399]/10 text-[#34D399]";
}

export default function NodeRenderer({ data, selected }: NodeProps<OperatorFlowNode>) {
  const kind = KIND_META[data.kind];
  const status = STATUS_META[data.status];
  const isTopBottom = data.direction === "TB";

  return (
    <>
      <Handle
        type="target"
        position={isTopBottom ? Position.Top : Position.Left}
        isConnectable={false}
        className="!h-2 !w-2 !border !border-[#34D399]/55 !bg-[#0A0A0C]"
      />
      <div
        role="group"
        aria-label={`${data.kind}, ${data.title}, ${data.status}`}
        className={`relative w-[272px] rounded-xl border bg-[#121214] px-3 py-2.5 text-left shadow-lg ring-1 transition-colors duration-200 ${status.ring} ${selected ? "ring-2 ring-[#34D399]/60" : "hover:border-[#34D399]/45"}`}
      >
        <div className="mb-2 flex items-center justify-between gap-2">
          <span
            className={`inline-flex items-center gap-1.5 rounded-md border px-1.5 py-0.5 font-mono text-[9px] font-semibold uppercase tracking-wider ${kind.accent}`}
          >
            {kind.icon}
            {kind.label}
          </span>
          <span className={`inline-flex items-center gap-1 font-mono text-[9px] uppercase ${status.text}`}>
            {status.icon}
            {data.status.replace(/_/g, " ")}
          </span>
        </div>

        <h4
          dir={data.kind === "TASK" ? "auto" : "ltr"}
          title={data.title}
          style={data.kind === "TASK" ? { unicodeBidi: "plaintext" } : undefined}
          className={`font-mono text-xs font-semibold text-ink-primary ${data.kind === "TASK" ? "line-clamp-2" : "truncate"}`}
        >
          {data.title}
        </h4>

        {data.subtitle && (
          <p
            dir="auto"
            title={data.subtitle}
            style={{ unicodeBidi: "plaintext" }}
            className="mt-1.5 line-clamp-2 text-[10px] leading-relaxed text-ink-secondary"
          >
            {data.subtitle}
          </p>
        )}

        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          {data.riskLevel && (
            <span
              className={`rounded border px-1.5 py-0.5 font-mono text-[9px] uppercase ${riskTone(data.riskLevel)}`}
            >
              risk {data.riskLevel}
            </span>
          )}
          {data.toolName && data.kind !== "PLAN_STEP" && (
            <span className="max-w-full truncate rounded border border-border-subtle bg-[#0A0A0C] px-1.5 py-0.5 font-mono text-[9px] text-ink-secondary">
              {data.toolName}
            </span>
          )}
          {typeof data.meta?.duration === "string" && data.meta.duration.length > 0 && (
            <span className="rounded border border-border-subtle bg-[#0A0A0C] px-1.5 py-0.5 font-mono text-[9px] text-ink-muted tabular-nums">
              {data.meta.duration}
            </span>
          )}
        </div>
      </div>
      <Handle
        type="source"
        position={isTopBottom ? Position.Bottom : Position.Right}
        isConnectable={false}
        className="!h-2 !w-2 !border !border-[#34D399]/55 !bg-[#0A0A0C]"
      />
    </>
  );
}
