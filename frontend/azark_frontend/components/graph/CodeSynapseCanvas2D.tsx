"use client";

import { useMemo } from "react";
import {
  Background,
  BackgroundVariant,
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  ReactFlowProvider,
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
  isCodebaseBuiltin,
  type MacroGraphSummary,
} from "@/components/graph/codeSynapseHelpers";

type CanvasMode = "macro" | "synapse";

interface DomainNodeData {
  [key: string]: unknown;
  domain: string;
  count: number;
  representative: CodebaseGraphNode;
  onSelect: (node: CodebaseGraphNode) => void;
  sourcePosition: Position;
  targetPosition: Position;
}

interface NeuronNodeData {
  [key: string]: unknown;
  node: CodebaseGraphNode;
  isSelected: boolean;
  isDimmed: boolean;
  onSelect: (node: CodebaseGraphNode) => void;
  sourcePosition: Position;
  targetPosition: Position;
}

type DomainFlowNode = Node<DomainNodeData, "domain">;
type NeuronFlowNode = Node<NeuronNodeData, "neuron">;

function DomainNodeView({ data }: NodeProps<DomainFlowNode>) {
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
      className="relative flex min-h-20 min-w-44 flex-col items-start justify-center gap-2 rounded-lg border border-border-strong bg-surface px-4 py-3 text-start text-foreground shadow-sm transition-colors hover:border-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
    >
      <Handle type="target" position={data.targetPosition} className="!border-border-strong !bg-surface-elevated" />
      <span className="truncate text-sm font-semibold">{data.domain}</span>
      <span className="font-mono text-xs text-muted-foreground tabular-nums">
        {data.count} indexed nodes
      </span>
      <Handle type="source" position={data.sourcePosition} className="!border-border-strong !bg-surface-elevated" />
    </div>
  );
}

function NeuronNodeView({ data }: NodeProps<NeuronFlowNode>) {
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
      className={`relative flex min-h-16 w-52 flex-col items-start justify-center gap-1 rounded-lg border bg-surface px-3 py-2 text-start shadow-sm transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary ${
        data.isSelected ? "border-primary ring-1 ring-primary/40" : "border-border-subtle hover:border-primary/60"
      } ${data.isDimmed ? "opacity-35" : ""}`}
    >
      <Handle type="target" position={data.targetPosition} className="!border-border-strong !bg-surface-elevated" />
      <span dir="auto" className="w-full truncate text-xs font-semibold text-foreground">
        {data.node.name || data.node.qualified_name || `#${data.node.id}`}
      </span>
      <span dir="ltr" className="w-full truncate font-mono text-[10px] text-muted-foreground">
        {data.node.file_path}
      </span>
      <Handle type="source" position={data.sourcePosition} className="!border-border-strong !bg-surface-elevated" />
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
  const radius = Math.max(220, domains.length * 22);
  const nodes = domains.map((domain, index) => {
    const angle = (index / Math.max(domains.length, 1)) * Math.PI * 2;
    const x = Math.cos(angle) * radius * (isRtl ? -1 : 1);
    const y = Math.sin(angle) * radius;
    const summary = visibleDomains[index];
    return {
      id: `domain:${domain}`,
      type: "domain" as const,
      position: { x, y },
      data: {
        domain,
        count: summary.count,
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
    return [{
    id: `domain-edge:${source}:${target}`,
    source: `domain:${source}`,
    target: `domain:${target}`,
    label: showLabels ? String(count) : "",
    markerEnd: { type: MarkerType.ArrowClosed, color: "var(--border-strong)" },
    style: { stroke: "var(--border-strong)", strokeWidth: 1.2 },
    labelStyle: { fill: "var(--text-secondary)", fontSize: 10 },
    }];
  });
  return { nodes, edges };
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
  const directNeighbors = new Set(
    selectedNode
      ? data.edges
          .filter((edge) => edge.source === selectedNode.id || edge.target === selectedNode.id)
          .flatMap((edge) => [edge.source, edge.target])
      : []
  );
  const edgeCounts = data.edges.filter(
    (edge) =>
      visibleIds.has(edge.source) &&
      visibleIds.has(edge.target) &&
      visibleEdgeTypes.has(edge.type)
  );
  const radius = Math.max(150, visibleNodes.length * 4);
  const nodes = visibleNodes.map((node, index) => {
    const angle = index * Math.PI * (3 - Math.sqrt(5));
    const distance = 55 + Math.sqrt(index) * 24;
    const isSelected = selectedNode?.id === node.id;
    return {
      id: String(node.id),
      type: "neuron" as const,
      position: {
        x: isSelected ? 0 : Math.cos(angle) * Math.min(distance, radius) * (isRtl ? -1 : 1),
        y: isSelected ? 0 : Math.sin(angle) * Math.min(distance, radius),
      },
      data: {
        node,
        isSelected,
        isDimmed: Boolean(selectedNode && !isSelected && !directNeighbors.has(node.id)),
        onSelect: onSelectNode,
        sourcePosition: isRtl ? Position.Left : Position.Right,
        targetPosition: isRtl ? Position.Right : Position.Left,
      },
    };
  });
  const edges = edgeCounts.map((edge) => ({
    id: `synapse:${edge.id}`,
    source: String(edge.source),
    target: String(edge.target),
    label: showLabels ? edge.type : "",
    markerEnd: { type: MarkerType.ArrowClosed, color: "var(--accent-primary)" },
    style: { stroke: "var(--accent-primary)", strokeWidth: 1 },
    labelStyle: { fill: "var(--text-secondary)", fontSize: 9 },
  }));
  return { nodes, edges };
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

  return (
    <ReactFlow
      key={`${mode}:${layoutVersion}`}
      nodes={flow.nodes}
      edges={flow.edges}
      nodeTypes={NODE_TYPES}
      nodesDraggable={false}
      nodesConnectable={false}
      elementsSelectable
      minZoom={0.25}
      maxZoom={1.8}
      fitView
      fitViewOptions={{ padding: 0.18, maxZoom: 1.1 }}
      proOptions={{ hideAttribution: true }}
      className="bg-canvas"
    >
      <Background variant={BackgroundVariant.Dots} gap={24} size={1} color="var(--border-subtle)" />
      <Controls
        showInteractive={false}
        className="!rounded-md !border !border-border-strong !bg-popover [&>button]:!border-border-subtle [&>button]:!bg-popover [&>button]:!text-foreground [&>button:hover]:!bg-surface-elevated [&>button:focus-visible]:!outline-2 [&>button:focus-visible]:!outline-offset-2 [&>button:focus-visible]:!outline-primary"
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
