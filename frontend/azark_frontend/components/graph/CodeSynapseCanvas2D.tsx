"use client";

import { useEffect, useMemo } from "react";
import {
  Background,
  BackgroundVariant,
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import type {
  CodebaseGraphNode,
  CodebaseGraphResponse,
} from "@/services/codebaseGraphApi";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import {
  formatCompactCount,
  getDomainColorSlot,
  isCodebaseBuiltin,
  splitFilePath,
  type MacroGraphSummary,
} from "@/components/graph/codeSynapseHelpers";

type CanvasMode = "macro" | "synapse";
type SynapseRole = "focus" | "incoming" | "outgoing" | "mutual" | "secondary";

const DOMAIN_ACCENT_BORDERS = [
  "border-s-primary",
  "border-s-[var(--chart-2)]",
  "border-s-primary/70",
  "border-s-[var(--accent-secondary)]",
  "border-s-[var(--accent-warning)]",
  "border-s-border-strong",
] as const;

interface DomainNodeData {
  [key: string]: unknown;
  domain: string;
  count: number;
  accentSlot: number;
  representative: CodebaseGraphNode;
  onSelect: (node: CodebaseGraphNode) => void;
  sourcePosition: Position;
  targetPosition: Position;
}

interface NeuronNodeData {
  [key: string]: unknown;
  node: CodebaseGraphNode;
  role: SynapseRole;
  onSelect: (node: CodebaseGraphNode) => void;
  sourcePosition: Position;
  targetPosition: Position;
}

type DomainFlowNode = Node<DomainNodeData, "domain">;
type NeuronFlowNode = Node<NeuronNodeData, "neuron">;

function DomainNodeView({ data }: NodeProps<DomainFlowNode>) {
  const accentBorder = DOMAIN_ACCENT_BORDERS[data.accentSlot] ?? "border-s-primary";
  return (
    <div
      role="button"
      tabIndex={0}
      aria-label={`${data.domain}, ${data.count} indexed nodes`}
      onClick={() => data.onSelect(data.representative)}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          data.onSelect(data.representative);
        }
      }}
      className={`relative flex min-h-18 w-48 flex-col items-start justify-center gap-1.5 rounded-md border border-s-[3px] border-border-subtle ${accentBorder} bg-surface px-3.5 py-2.5 text-start text-foreground transition-colors hover:border-border-strong hover:bg-surface-elevated focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary`}
    >
      <Handle type="target" position={data.targetPosition} className="!size-1.5 !border-border-strong !bg-surface-elevated" />
      <span className="w-full break-words font-mono text-xs font-semibold leading-snug tracking-tight">
        {data.domain}
      </span>
      <span className="font-mono text-[10px] text-muted-foreground tabular-nums">
        {formatCompactCount(data.count)} nodes
      </span>
      <Handle type="source" position={data.sourcePosition} className="!size-1.5 !border-border-strong !bg-surface-elevated" />
    </div>
  );
}

function NeuronNodeView({ data }: NodeProps<NeuronFlowNode>) {
  const { fileName } = splitFilePath(data.node.file_path);
  const roleClass =
    data.role === "focus"
      ? "border-primary bg-surface-elevated ring-1 ring-primary/40"
      : data.role === "incoming"
        ? "border-border-subtle border-s-[3px] border-s-[var(--chart-2)] bg-surface hover:border-[var(--chart-2)]"
        : data.role === "outgoing"
          ? "border-border-subtle border-s-[3px] border-s-primary bg-surface hover:border-primary"
          : data.role === "mutual"
            ? "border-border-subtle border-s-[3px] border-s-[var(--accent-secondary)] bg-surface hover:border-[var(--accent-secondary)]"
            : "border-border-subtle bg-surface opacity-25 hover:opacity-80";

  const dotClass =
    data.role === "incoming"
      ? "bg-[var(--chart-2)]"
      : data.role === "outgoing" || data.role === "focus"
        ? "bg-primary"
        : data.role === "mutual"
          ? "bg-[var(--accent-secondary)]"
          : "bg-border-strong";

  return (
    <div
      role="button"
      tabIndex={0}
      aria-label={`${data.node.name || data.node.qualified_name}, ${data.node.label}`}
      onClick={() => data.onSelect(data.node)}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          data.onSelect(data.node);
        }
      }}
      className={`relative flex min-h-14 w-52 flex-col items-start justify-center gap-1 rounded-md border px-3 py-2 text-start transition-opacity duration-200 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary ${roleClass}`}
    >
      <Handle type="target" position={data.targetPosition} className="!size-1.5 !border-border-strong !bg-surface-elevated" />
      <div className="flex w-full items-center gap-1.5">
        <span className={`size-1.5 shrink-0 rounded-full ${dotClass}`} aria-hidden="true" />
        <span dir="auto" className="min-w-0 flex-1 break-words text-xs font-semibold leading-snug text-foreground">
          {data.node.name || data.node.qualified_name || `#${data.node.id}`}
        </span>
      </div>
      <div className="flex w-full items-center justify-between gap-2 font-mono text-[10px] text-muted-foreground">
        <span dir="ltr" className="min-w-0 truncate">
          {fileName || data.node.file_path}
        </span>
        {data.node.start_line > 0 && (
          <span className="shrink-0 tabular-nums">:{data.node.start_line}</span>
        )}
      </div>
      <Handle type="source" position={data.sourcePosition} className="!size-1.5 !border-border-strong !bg-surface-elevated" />
    </div>
  );
}

const NODE_TYPES = {
  domain: DomainNodeView,
  neuron: NeuronNodeView,
};

function buildMacroFlow(
  data: MacroGraphSummary,
  onSelectNode: (node: CodebaseGraphNode) => void,
  isRtl: boolean,
  visibleNodeTypes: Set<string>,
  visibleEdgeTypes: Set<string>,
  showBuiltins: boolean,
  showLabels: boolean
): { nodes: DomainFlowNode[]; edges: Edge[] } {
  const visibleDomains = data.domains.flatMap((domain) => {
    const nodeCounts: Record<string, number> = {};
    const representatives: CodebaseGraphNode[] = [];
    for (const type of visibleNodeTypes) {
      const count = (domain.nodeCounts[type] ?? 0) +
        (showBuiltins ? domain.builtinNodeCounts[type] ?? 0 : 0);
      if (count === 0) continue;
      nodeCounts[type] = count;
      const representative =
        domain.representatives[type] ??
        (showBuiltins ? domain.builtinRepresentatives[type] : undefined);
      if (representative) representatives.push(representative);
    }
    if (representatives.length === 0) return [];
    representatives.sort((a, b) => b.degree - a.degree);
    return [{
      id: domain.id,
      count: Object.values(nodeCounts).reduce((total, count) => total + count, 0),
      representative: representatives[0],
    }];
  });
  const domains = visibleDomains.map((domain) => domain.id);
  // Elliptical layout fills wide 16:9 frames cleanly without domain card overlap.
  const radiusX = Math.max(300, domains.length * 40);
  const radiusY = Math.max(200, domains.length * 26);
  const nodes = domains.map((domain, index) => {
    const angle = (index / Math.max(domains.length, 1)) * Math.PI * 2 - Math.PI / 2;
    const x = Math.cos(angle) * radiusX * (isRtl ? -1 : 1);
    const y = Math.sin(angle) * radiusY;
    const summary = visibleDomains[index];
    return {
      id: `domain:${domain}`,
      type: "domain" as const,
      position: { x, y },
      data: {
        domain,
        count: summary.count,
        accentSlot: getDomainColorSlot(domain),
        representative: summary.representative,
        onSelect: onSelectNode,
        sourcePosition: isRtl ? Position.Left : Position.Right,
        targetPosition: isRtl ? Position.Right : Position.Left,
      },
    };
  });

  const visibleDomainSet = new Set(domains);
  const edges = data.edges.flatMap(({ source, target, edgeTypeCounts }) => {
    if (!visibleDomainSet.has(source) || !visibleDomainSet.has(target)) return [];
    const count = Object.entries(edgeTypeCounts)
      .filter(([type]) => visibleEdgeTypes.has(type))
      .reduce((total, [, edgeCount]) => total + edgeCount, 0);
    if (!count) return [];
    const strokeWidth = Math.min(2.2, Math.max(0.95, 0.8 + Math.log2(count + 1) * 0.25));
    return [{
      id: `domain-edge:${source}:${target}`,
      source: `domain:${source}`,
      target: `domain:${target}`,
      label: showLabels ? formatCompactCount(count) : "",
      markerEnd: { type: MarkerType.ArrowClosed, width: 12, height: 12, color: "var(--border-strong)" },
      style: { stroke: "var(--border-strong)", strokeWidth, opacity: 0.45 },
      labelStyle: { fill: "var(--text-secondary)", fontSize: 9, fontFamily: "var(--font-mono)" },
      labelBgStyle: { fill: "var(--bg-canvas)", fillOpacity: 0.96 },
      labelBgPadding: [4, 2] as [number, number],
      labelBgBorderRadius: 3,
    }];
  });
  return { nodes, edges };
}

function layoutColumnStack(
  nodes: CodebaseGraphNode[],
  baseX: number,
  maxPerColumn: number,
  colStepX: number,
  rowStepY: number,
  isRtl: boolean
): Map<number, { x: number; y: number }> {
  const positions = new Map<number, { x: number; y: number }>();
  const sign = isRtl ? -1 : 1;
  nodes.forEach((node, index) => {
    const col = Math.floor(index / maxPerColumn);
    const row = index % maxPerColumn;
    const countInCol = Math.min(maxPerColumn, nodes.length - col * maxPerColumn);
    const y = (row - (countInCol - 1) / 2) * rowStepY;
    const x = baseX * sign + col * colStepX * sign;
    positions.set(node.id, { x, y });
  });
  return positions;
}

function buildSynapseFlow(
  data: CodebaseGraphResponse,
  selectedNode: CodebaseGraphNode | null,
  onSelectNode: (node: CodebaseGraphNode) => void,
  isRtl: boolean,
  visibleNodeTypes: Set<string>,
  visibleEdgeTypes: Set<string>,
  showBuiltins: boolean,
  showLabels: boolean
): { nodes: NeuronFlowNode[]; edges: Edge[] } {
  const visibleNodes = data.nodes
    .filter((node) =>
      visibleNodeTypes.has(node.label) &&
      (showBuiltins || !isCodebaseBuiltin(node.file_path))
    )
    .sort((a, b) => Number(b.id === selectedNode?.id) - Number(a.id === selectedNode?.id))
    .slice(0, 180);
  const visibleIds = new Set(visibleNodes.map((node) => node.id));
  const filteredEdges = data.edges.filter(
    (edge) =>
      visibleIds.has(edge.source) &&
      visibleIds.has(edge.target) &&
      visibleEdgeTypes.has(edge.type)
  );

  const incomingIds = new Set<number>();
  const outgoingIds = new Set<number>();
  const mutualIds = new Set<number>();
  if (selectedNode) {
    for (const edge of filteredEdges) {
      if (edge.target === selectedNode.id && edge.source !== selectedNode.id) {
        incomingIds.add(edge.source);
      } else if (edge.source === selectedNode.id && edge.target !== selectedNode.id) {
        outgoingIds.add(edge.target);
      }
    }
    for (const id of [...incomingIds]) {
      if (outgoingIds.has(id)) {
        incomingIds.delete(id);
        outgoingIds.delete(id);
        mutualIds.add(id);
      }
    }
  }

  const incomingNodes = visibleNodes.filter((node) => incomingIds.has(node.id));
  const outgoingNodes = visibleNodes.filter((node) => outgoingIds.has(node.id));
  const mutualNodes = visibleNodes.filter((node) => mutualIds.has(node.id));
  const secondaryNodes = visibleNodes.filter(
    (node) =>
      node.id !== selectedNode?.id &&
      !incomingIds.has(node.id) &&
      !outgoingIds.has(node.id) &&
      !mutualIds.has(node.id)
  );

  // Place incoming callers on the start side, focus at center, and outgoing dependencies on the end side.
  const positionMap = new Map<number, { x: number; y: number }>();
  if (selectedNode) {
    positionMap.set(selectedNode.id, { x: 0, y: 0 });
  }
  const incomingPositions = layoutColumnStack(incomingNodes, -340, 7, -250, 92, isRtl);
  const outgoingPositions = layoutColumnStack(outgoingNodes, 340, 7, 250, 92, isRtl);
  incomingPositions.forEach((pos, id) => positionMap.set(id, pos));
  outgoingPositions.forEach((pos, id) => positionMap.set(id, pos));

  mutualNodes.forEach((node, index) => {
    const row = index % 2 === 0 ? -1 : 1;
    const tier = Math.floor(index / 2) + 1;
    positionMap.set(node.id, { x: 0, y: row * (130 + (tier - 1) * 90) });
  });

  const maxDirectCols = Math.max(
    Math.ceil(incomingNodes.length / 7),
    Math.ceil(outgoingNodes.length / 7),
    1
  );
  const outerRadiusX = 320 + maxDirectCols * 260;
  const outerRadiusY = Math.max(380, Math.min(760, 260 + secondaryNodes.length * 10));
  secondaryNodes.forEach((node, index) => {
    const angle = (index / Math.max(secondaryNodes.length, 1)) * Math.PI * 2;
    positionMap.set(node.id, {
      x: Math.cos(angle) * outerRadiusX * (isRtl ? -1 : 1),
      y: Math.sin(angle) * outerRadiusY,
    });
  });

  const nodes = visibleNodes.map((node) => {
    const role: SynapseRole =
      selectedNode?.id === node.id
        ? "focus"
        : mutualIds.has(node.id)
          ? "mutual"
          : incomingIds.has(node.id)
            ? "incoming"
            : outgoingIds.has(node.id)
              ? "outgoing"
              : "secondary";
    return {
      id: String(node.id),
      type: "neuron" as const,
      position: positionMap.get(node.id) ?? { x: 0, y: 0 },
      data: {
        node,
        role,
        onSelect: onSelectNode,
        sourcePosition: isRtl ? Position.Left : Position.Right,
        targetPosition: isRtl ? Position.Right : Position.Left,
      },
    };
  });

  const edges = filteredEdges.map((edge) => {
    const isMutual =
      (edge.source === selectedNode?.id && mutualIds.has(edge.target)) ||
      (edge.target === selectedNode?.id && mutualIds.has(edge.source));
    const isIncoming = !isMutual && selectedNode?.id === edge.target;
    const isOutgoing = !isMutual && selectedNode?.id === edge.source;
    const stroke = isMutual
      ? "var(--accent-secondary)"
      : isIncoming
        ? "var(--chart-2)"
        : isOutgoing
          ? "var(--accent-primary)"
          : "var(--border-subtle)";
    const isDirect = isMutual || isIncoming || isOutgoing;

    return {
      id: `synapse:${edge.id}`,
      source: String(edge.source),
      target: String(edge.target),
      zIndex: isDirect ? 10 : 1,
      label: showLabels && isDirect ? edge.type : "",
      markerEnd: {
        type: MarkerType.ArrowClosed,
        width: isDirect ? 13 : 10,
        height: isDirect ? 13 : 10,
        color: stroke,
      },
      style: {
        stroke,
        strokeWidth: isDirect ? 1.8 : 0.9,
        opacity: isDirect ? 0.95 : 0.24,
      },
      labelStyle: {
        fill: "var(--text-secondary)",
        fontSize: 9,
        fontFamily: "var(--font-mono)",
      },
      labelBgStyle: { fill: "var(--bg-canvas)", fillOpacity: 0.96 },
      labelBgPadding: [4, 2] as [number, number],
      labelBgBorderRadius: 3,
    };
  });

  return { nodes, edges };
}

function FitViewController({ fitKey }: { fitKey: string }) {
  const { fitView } = useReactFlow();
  useEffect(() => {
    const reduced =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    const timer = window.requestAnimationFrame(() => {
      void fitView({
        padding: 0.14,
        maxZoom: 1.08,
        duration: reduced ? 0 : 380,
      });
    });
    return () => window.cancelAnimationFrame(timer);
  }, [fitKey, fitView]);
  return null;
}

function CodeSynapseCanvas2DInner({
  data,
  mode,
  macroSummary,
  selectedNode,
  onSelectNode,
  layoutVersion,
  visibleNodeTypes,
  visibleEdgeTypes,
  showBuiltins,
  showLabels,
}: {
  data?: CodebaseGraphResponse;
  mode: CanvasMode;
  macroSummary?: MacroGraphSummary;
  selectedNode: CodebaseGraphNode | null;
  onSelectNode: (node: CodebaseGraphNode) => void;
  layoutVersion: number;
  visibleNodeTypes: string[];
  visibleEdgeTypes: string[];
  showBuiltins: boolean;
  showLabels: boolean;
}) {
  const { isRtl } = useAzarkLocale();
  const flow: { nodes: Node[]; edges: Edge[] } = useMemo(
    () =>
      mode === "macro"
        ? buildMacroFlow(
            macroSummary ?? { domains: [], edges: [], nodeTypes: [], edgeTypes: [], indexedNodeCount: 0, indexedEdgeCount: 0 },
            onSelectNode,
            isRtl,
            new Set(visibleNodeTypes),
            new Set(visibleEdgeTypes),
            showBuiltins,
            showLabels
          )
        : data
          ? buildSynapseFlow(
              data,
              selectedNode,
              onSelectNode,
              isRtl,
              new Set(visibleNodeTypes),
              new Set(visibleEdgeTypes),
              showBuiltins,
              showLabels
            )
          : { nodes: [], edges: [] },
    [data, isRtl, macroSummary, mode, onSelectNode, selectedNode, showBuiltins, showLabels, visibleEdgeTypes, visibleNodeTypes]
  );

  const fitKey = `${mode}:${layoutVersion}:${selectedNode?.id ?? "none"}:${flow.nodes.length}`;

  return (
    <ReactFlow
      key={`${mode}:${layoutVersion}`}
      nodes={flow.nodes}
      edges={flow.edges}
      nodeTypes={NODE_TYPES}
      nodesDraggable={false}
      nodesConnectable={false}
      elementsSelectable
      minZoom={0.2}
      maxZoom={1.8}
      fitView
      fitViewOptions={{ padding: 0.14, maxZoom: 1.08 }}
      proOptions={{ hideAttribution: true }}
      className="bg-canvas"
    >
      <FitViewController fitKey={fitKey} />
      <Background variant={BackgroundVariant.Dots} gap={28} size={1} color="var(--border-subtle)" style={{ opacity: 0.45 }} />
      <Controls
        showInteractive={false}
        className="!rounded-md !border !border-border-subtle !bg-popover [&>button]:!border-border-subtle [&>button]:!bg-popover [&>button]:!text-foreground [&>button:hover]:!bg-surface-elevated [&>button:focus-visible]:!outline-2 [&>button:focus-visible]:!outline-offset-2 [&>button:focus-visible]:!outline-primary"
      />
    </ReactFlow>
  );
}

export default function CodeSynapseCanvas2D(props: {
  data?: CodebaseGraphResponse;
  mode: CanvasMode;
  macroSummary?: MacroGraphSummary;
  selectedNode: CodebaseGraphNode | null;
  onSelectNode: (node: CodebaseGraphNode) => void;
  layoutVersion: number;
  visibleNodeTypes: string[];
  visibleEdgeTypes: string[];
  showBuiltins: boolean;
  showLabels: boolean;
}) {
  return (
    <ReactFlowProvider>
      <CodeSynapseCanvas2DInner {...props} />
    </ReactFlowProvider>
  );
}
