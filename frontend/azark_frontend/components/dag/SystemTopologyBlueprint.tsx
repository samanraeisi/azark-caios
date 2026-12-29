"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import ELK, { type ElkNode } from "elkjs/lib/elk.bundled.js";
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
import {
  ArrowDown,
  ArrowRight,
  BookOpen,
  Brain,
  Code2,
  Cpu,
  Eye,
  GitBranch,
  Layers,
  Plug,
  Radio,
  Server,
  ShieldCheck,
  Sparkles,
  Workflow,
  Zap,
} from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { fetchMcpServers, fetchSkillsCatalog } from "@/services/skillsMcpApi";

type ElkDirection = "RIGHT" | "DOWN";

interface ZoneSpec {
  id: string;
  labelEn: string;
  labelFa: string;
  borderClass: string;
  dotClass: string;
  labelAccentClass: string;
}

interface TopologyNodeSpec {
  id: string;
  zoneId: string;
  title: string;
  subtitle: string;
  routeKey?: string;
  icon: React.ComponentType<{ className?: string }>;
  description: string;
  contract: string;
}

interface TopologyEdgeSpec {
  id: string;
  from: string;
  to: string;
  label: string;
  route?: string;
}

interface ZoneNodeData extends Record<string, unknown> {
  label: string;
  borderClass: string;
  dotClass: string;
  labelAccentClass: string;
}

interface BlueprintNodeData extends Record<string, unknown> {
  spec: TopologyNodeSpec;
  status: string;
  latencyMs: number | null;
  liveMetric?: string;
  isSelected: boolean;
  isActiveRoute: boolean;
  direction: ElkDirection;
}

interface ComputedElkLayout {
  zones: Record<string, { x: number; y: number; width: number; height: number }>;
  nodes: Record<string, { x: number; y: number }>;
  computeMs: number;
}

const NODE_WIDTH = 236;
const NODE_HEIGHT = 92;

const ZONES: ZoneSpec[] = [
  {
    id: "zone_control",
    labelEn: "01 · INGRESS · CONTROL PLANE · MEMORY",
    labelFa: "۰۱ · ورودی · هسته کنترل · حافظه و مهارت‌ها",
    borderClass: "border-primary/45",
    dotClass: "bg-primary",
    labelAccentClass: "border-primary/35 text-primary",
  },
  {
    id: "zone_rahc",
    labelEn: "02 · RAHC MODEL CASCADE (D0–D3)",
    labelFa: "۰۲ · آبشار مسیریابی مدل RAHC (D0–D3)",
    borderClass: "border-accent-secondary/45",
    dotClass: "bg-accent-secondary",
    labelAccentClass: "border-accent-secondary/35 text-accent-secondary",
  },
  {
    id: "zone_execution",
    labelEn: "03 · GOVERNANCE & BOUNDED EXECUTION",
    labelFa: "۰۳ · حاکمیت PolicyGate و اجرای ابزارها",
    borderClass: "border-amber-accent/55",
    dotClass: "bg-amber-accent",
    labelAccentClass: "border-amber-accent/40 text-amber-accent",
  },
];

function blueprintStatusTone(status: string): { pill: string; dot: string } {
  const normalized = status.toUpperCase();
  if (/(FAIL|ERROR|OFFLINE|UNAVAILABLE)/.test(normalized)) {
    return {
      pill: "border-rose-accent/55 bg-rose-accent/10 text-rose-accent",
      dot: "bg-rose-accent",
    };
  }
  if (/(WAIT|PAUS|APPROVAL|PENDING)/.test(normalized)) {
    return {
      pill: "border-amber-accent/55 bg-amber-accent/10 text-amber-accent",
      dot: "bg-amber-accent",
    };
  }
  if (/(ACTIVE|RUNNING|EXEC)/.test(normalized)) {
    return {
      pill: "border-primary bg-primary/15 text-primary font-semibold",
      dot: "bg-primary",
    };
  }
  if (/(LIVE|COMPLETED|ONLINE|READY)/.test(normalized)) {
    return {
      pill: "border-emerald-accent/35 bg-emerald-accent/10 text-emerald-accent/85",
      dot: "bg-emerald-accent/70",
    };
  }
  return {
    pill: "border-border-subtle bg-canvas text-ink-secondary",
    dot: "bg-ink-muted",
  };
}

const RAW_EDGES: TopologyEdgeSpec[] = [
  { id: "e-gw-bus", from: "gateway", to: "event_bus", label: "request.received" },
  { id: "e-gw-hermes", from: "gateway", to: "hermes_core", label: "context + goal" },
  { id: "e-bus-hermes", from: "event_bus", to: "hermes_core", label: "pub/sub" },
  { id: "e-sb-hermes", from: "second_brain", to: "hermes_core", label: "tri-hybrid RAG" },
  { id: "e-skills-hermes", from: "skills_engine", to: "hermes_core", label: "SKILL.md" },
  { id: "e-hermes-router", from: "hermes_core", to: "rahc_router", label: "route.eval" },
  { id: "e-router-d0", from: "rahc_router", to: "route_d0", route: "D0", label: "EV=0.0" },
  { id: "e-router-d1", from: "rahc_router", to: "route_d1", route: "D1", label: "fast 1.7B" },
  { id: "e-router-d2", from: "rahc_router", to: "route_d2", route: "D2", label: "agentic" },
  { id: "e-router-d3", from: "rahc_router", to: "route_d3", route: "D3", label: "GPU lease" },
  { id: "e-d0-apps", from: "route_d0", to: "component_apps", route: "D0", label: "direct" },
  { id: "e-d1-apps", from: "route_d1", to: "component_apps", route: "D1", label: "response" },
  { id: "e-d2-gate", from: "route_d2", to: "policy_gate", route: "D2", label: "tool call" },
  { id: "e-d3-gate", from: "route_d3", to: "policy_gate", route: "D3", label: "deep plan" },
  { id: "e-gate-apps", from: "policy_gate", to: "component_apps", label: "verified grant" },
  { id: "e-gate-mcp", from: "policy_gate", to: "mcp_nexus", label: "fail-closed RW" },
];

const elkInstance = new ELK();

function ZoneGroupNode({ data }: NodeProps<Node<ZoneNodeData>>) {
  return (
    <div
      className={`pointer-events-none h-full w-full rounded-lg border border-dashed bg-surface/50 px-3 py-2.5 ${data.borderClass}`}
    >
      <span
        className={`inline-flex items-center gap-1.5 rounded-sm border bg-surface px-2 py-0.5 font-mono text-[10px] font-semibold uppercase tracking-[0.1em] ${data.labelAccentClass}`}
      >
        <span aria-hidden="true" className={`h-1.5 w-1.5 shrink-0 rounded-full ${data.dotClass}`} />
        {data.label}
      </span>
    </div>
  );
}

function BlueprintNodeCard({ data }: NodeProps<Node<BlueprintNodeData>>) {
  const { spec, status, latencyMs, liveMetric, isSelected, isActiveRoute, direction } = data;
  const Icon = spec.icon;
  const tone = blueprintStatusTone(status);
  const targetPos = direction === "RIGHT" ? Position.Left : Position.Top;
  const sourcePos = direction === "RIGHT" ? Position.Right : Position.Bottom;

  return (
    <div
      aria-label={`${spec.title}, ${status}${latencyMs !== null ? `, ${latencyMs}ms` : ""}`}
      className={`relative flex h-[92px] w-[236px] cursor-pointer flex-col rounded-md border px-3 py-2.5 text-start transition-opacity duration-150 ${
        isSelected
          ? "border-primary bg-surface-elevated ring-2 ring-primary/30"
          : isActiveRoute
            ? "border-primary/70 bg-surface ring-1 ring-primary/20"
            : "border-border-subtle bg-surface hover:border-border-strong"
      }`}
    >
      <span
        aria-hidden="true"
        className="pointer-events-none absolute start-1 top-1 h-1.5 w-1.5 border-s border-t border-primary/40"
      />
      <span
        aria-hidden="true"
        className="pointer-events-none absolute end-1 bottom-1 h-1.5 w-1.5 border-e border-b border-primary/40"
      />
      <Handle
        type="target"
        position={targetPos}
        className="!h-2 !w-2 !border !border-canvas !bg-primary"
      />
      <div className="flex items-center justify-between gap-1.5">
        <div className="flex min-w-0 items-center gap-1.5">
          <Icon className="h-3.5 w-3.5 shrink-0 text-primary" />
          <span className="truncate font-mono text-[11.5px] font-semibold leading-tight tracking-tight text-ink-primary">
            {spec.title}
          </span>
        </div>
        {liveMetric && (
          <span className="shrink-0 whitespace-nowrap rounded-sm border border-primary/35 bg-primary/10 px-1.5 py-0.5 font-mono text-[9.5px] font-semibold leading-none text-primary tabular-nums">
            {liveMetric}
          </span>
        )}
      </div>
      <p className="mt-1 truncate font-mono text-[10px] leading-tight text-ink-secondary">
        {spec.subtitle}
      </p>
      <div className="mt-auto flex items-center justify-between gap-1.5 pt-1.5 font-mono text-[9.5px] leading-none tabular-nums">
        <span
          className={`inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-sm border px-1.5 py-0.5 ${tone.pill}`}
        >
          <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${tone.dot}`} />
          {status}
        </span>
        {latencyMs !== null && (
          <span className="shrink-0 whitespace-nowrap rounded-sm border border-border-subtle bg-canvas px-1.5 py-0.5 font-medium text-ink-secondary tabular-nums">
            {latencyMs}ms
          </span>
        )}
      </div>
      <Handle
        type="source"
        position={sourcePos}
        className="!h-2 !w-2 !border !border-canvas !bg-primary"
      />
    </div>
  );
}

const nodeTypes = {
  groupZone: ZoneGroupNode,
  blueprint: BlueprintNodeCard,
};

interface ElkCanvasProps {
  nodes: Node[];
  edges: Edge[];
  direction: ElkDirection;
  onSelectNode: (nodeId: string) => void;
}

function ElkFlowCanvas({ nodes, edges, direction, onSelectNode }: ElkCanvasProps) {
  const { fitView } = useReactFlow();

  useEffect(() => {
    if (nodes.length === 0) return;
    const raf = requestAnimationFrame(() => {
      void fitView({ padding: 0.08, duration: 220 });
    });
    return () => cancelAnimationFrame(raf);
  }, [direction, nodes.length, fitView]);

  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      fitView
      fitViewOptions={{ padding: 0.08 }}
      minZoom={0.35}
      maxZoom={1.6}
      nodesDraggable={false}
      nodesConnectable={false}
      nodesFocusable
      onNodeClick={(_, node) => {
        if (node.type === "blueprint") {
          onSelectNode(node.id);
        }
      }}
      proOptions={{ hideAttribution: true }}
      className="azark-flow"
    >
      <Background
        id="blueprint-grid"
        variant={BackgroundVariant.Lines}
        gap={96}
        size={1}
        color="var(--az-grid-line)"
      />
      <Background
        id="blueprint-dots"
        variant={BackgroundVariant.Dots}
        gap={24}
        size={1}
        color="var(--border-subtle)"
      />
      <Controls showInteractive={false} position="bottom-left" />
    </ReactFlow>
  );
}

interface SystemTopologyBlueprintProps {
  selectedRoute: string;
  nodeStates: Record<string, { status: string; latencyMs: number | null }>;
}

/**
 * CPU-first, compound-hierarchical system topology powered by Eclipse Layout Kernel (elkjs)
 * and React Flow. Zero WebGL/VRAM overhead; live MCP and Skills counters.
 */
export default function SystemTopologyBlueprint({
  selectedRoute,
  nodeStates,
}: SystemTopologyBlueprintProps) {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";

  const [direction, setDirection] = useState<ElkDirection>("RIGHT");
  const [selectedNodeId, setSelectedNodeId] = useState<string>("hermes_core");
  const [mcpCount, setMcpCount] = useState<number | null>(null);
  const [skillsCount, setSkillsCount] = useState<number | null>(null);
  const [elkLayout, setElkLayout] = useState<ComputedElkLayout | null>(null);

  useEffect(() => {
    let active = true;
    void Promise.allSettled([fetchMcpServers(), fetchSkillsCatalog()]).then(([mRes, sRes]) => {
      if (!active) return;
      if (mRes.status === "fulfilled") setMcpCount(mRes.value.total);
      if (sRes.status === "fulfilled") setSkillsCount(sRes.value.total);
    });
    return () => {
      active = false;
    };
  }, []);

  const nodeSpecs = useMemo<TopologyNodeSpec[]>(
    () => [
      {
        id: "gateway",
        zoneId: "zone_control",
        title: "NexusGateway",
        subtitle: "Ingress & Composition Root",
        icon: Server,
        description:
          "Single canonical entry point. Initializes ResourceGovernor, ModelRouter, EventBus, and ToolRegistry.",
        contract: "submit(instruction: str, context_data: dict) -> Dict[str, Any]",
      },
      {
        id: "event_bus",
        zoneId: "zone_control",
        title: "Hermes Event Bus",
        subtitle: "Canonical Pub/Sub Broker",
        icon: Radio,
        description:
          "Decoupled asynchronous event spine broadcasting lifecycle, MCP, and reactive memory signals.",
        contract: "publish(event: AzarkEvent) / subscribe(topic, handler)",
      },
      {
        id: "second_brain",
        zoneId: "zone_control",
        title: "Second Brain RAG",
        subtitle: "Qdrant + Neo4j + Postgres",
        icon: Brain,
        description:
          "Tri-hybrid cognitive memory manager retrieving semantic vectors, graph relations, and episodic facts.",
        contract: "UnifiedContextResolver.resolve(query, depth=L0|L1|L2)",
      },
      {
        id: "skills_engine",
        zoneId: "zone_control",
        title: "Skills Engine",
        subtitle: "On-Demand SKILL.md Registry",
        icon: BookOpen,
        description:
          "Tier-aware SKILL.md loader injecting budget-capped operational playbooks based on bilingual triggers.",
        contract: "SkillRegistry.select_skills(query, tier, max_tokens)",
      },
      {
        id: "hermes_core",
        zoneId: "zone_control",
        title: "HermesCore Engine",
        subtitle: "DAG & Mission Orchestrator",
        icon: Workflow,
        description:
          "Orchestrates task lifecycle, enriches context from Second Brain and Skills, and delegates to RAHC.",
        contract: "process_request(user_request: str, context: Context)",
      },
      {
        id: "rahc_router",
        zoneId: "zone_rahc",
        title: "RAHC ModelRouter",
        subtitle: "3-Axis EV Decision Layer",
        icon: GitBranch,
        description:
          "Evaluates Complexity x Impact x Risk against ResourceGovernor hardware state to pick D0–D3.",
        contract: "route_and_generate(prompt, complexity, impact, risk)",
      },
      {
        id: "route_d0",
        zoneId: "zone_rahc",
        title: "D0: Deterministic",
        subtitle: "Zero-LLM Fast Passthrough",
        routeKey: "D0",
        icon: Zap,
        description: "Executes deterministic system capabilities directly without invoking any LLM.",
        contract: "OperationalPath.D0_DETERMINISTIC",
      },
      {
        id: "route_d1",
        zoneId: "zone_rahc",
        title: "D1: AirLLM Fast",
        subtitle: "qwen3-1.7b (vram_4bit)",
        routeKey: "D1",
        icon: Cpu,
        description: "Single-pass local inference via the serialized AirLLM worker.",
        contract: "OperationalPath.D1_FAST_SINGLE",
      },
      {
        id: "route_d2",
        zoneId: "zone_rahc",
        title: "D2: Multi-Step Planner",
        subtitle: "qwen3-1.7b (Agentic)",
        routeKey: "D2",
        icon: Layers,
        description: "Iterative task decomposition and bounded tool orchestration.",
        contract: "OperationalPath.D2_FAST_MULTI",
      },
      {
        id: "route_d3",
        zoneId: "zone_rahc",
        title: "D3: AirLLM Deep 27B",
        subtitle: "Qwen3.8-27B (68 Shards)",
        routeKey: "D3",
        icon: Sparkles,
        description: "Out-of-process 68-layer sharded deep reasoning under exclusive GPU Lease.",
        contract: "OperationalPath.D3_DEEP_WORKER",
      },
      {
        id: "policy_gate",
        zoneId: "zone_execution",
        title: "PolicyGate Security",
        subtitle: "Fail-Closed Action Grants",
        icon: ShieldCheck,
        description:
          "Enforces SHA-256 action fingerprint binding and single-use human approval before any RW mutation.",
        contract: "verify_authorization(tool_name, args) -> Tuple[bool, str]",
      },
      {
        id: "component_apps",
        zoneId: "zone_execution",
        title: "Native Tools",
        subtitle: "Bounded Local Capabilities",
        icon: Code2,
        description: "Audited local tools: workspace read/write, diagnostics, Kiwix, and ATLAS.",
        contract: "BaseTool.execute(execution_context=ctx, **args)",
      },
      {
        id: "mcp_nexus",
        zoneId: "zone_execution",
        title: "MCP Nexus Hub",
        subtitle: "Stdio & Streamable HTTP",
        icon: Plug,
        description:
          "Unified MCP runtime bridging filesystem, git, Postgres, Qdrant, Neo4j, Playwright, and Code Graph.",
        contract: "McpNexusAdapter.execute('call_tool' | 'list_tools', params)",
      },
    ],
    []
  );

  // Run Eclipse Layout Kernel (ELK) asynchronously on CPU whenever direction changes
  useEffect(() => {
    let cancelled = false;

    const runElk = async () => {
      const t0 = performance.now();
      const elkGraph: ElkNode = {
        id: "azark_root",
        layoutOptions: {
          "elk.algorithm": "layered",
          "elk.direction": direction,
          "elk.hierarchyHandling": "INCLUDE_CHILDREN",
          "elk.edgeRouting": "ORTHOGONAL",
          "elk.spacing.nodeNode": "32",
          "elk.spacing.componentComponent": "48",
          "elk.layered.spacing.nodeNodeBetweenLayers": "88",
          "elk.layered.crossingMinimization.strategy": "LAYER_SWEEP",
          "elk.layered.nodePlacement.strategy": "NETWORK_SIMPLEX",
        },
        children: ZONES.map((zone) => ({
          id: zone.id,
          layoutOptions: {
            "elk.padding": "[top=48,left=22,bottom=22,right=22]",
            "elk.spacing.nodeNode": "28",
            "elk.layered.spacing.nodeNodeBetweenLayers": "72",
          },
          children: nodeSpecs
            .filter((n) => n.zoneId === zone.id)
            .map((n) => ({
              id: n.id,
              width: NODE_WIDTH,
              height: NODE_HEIGHT,
            })),
        })),
        edges: RAW_EDGES.map((e) => ({
          id: e.id,
          sources: [e.from],
          targets: [e.to],
        })),
      };

      const laidOut = await elkInstance.layout(elkGraph);
      const computeMs = Math.round((performance.now() - t0) * 10) / 10;
      if (cancelled) return;

      const zonesMap: ComputedElkLayout["zones"] = {};
      const nodesMap: ComputedElkLayout["nodes"] = {};

      for (const group of laidOut.children || []) {
        zonesMap[group.id] = {
          x: Math.round(group.x ?? 0),
          y: Math.round(group.y ?? 0),
          width: Math.round(group.width ?? 260),
          height: Math.round(group.height ?? 160),
        };
        for (const child of group.children || []) {
          nodesMap[child.id] = {
            x: Math.round(child.x ?? 0),
            y: Math.round(child.y ?? 0),
          };
        }
      }

      setElkLayout({ zones: zonesMap, nodes: nodesMap, computeMs });
    };

    void runElk();
    return () => {
      cancelled = true;
    };
  }, [direction, nodeSpecs]);

  const flowNodes = useMemo<Node[]>(() => {
    if (!elkLayout) return [];

    // Parent zone nodes must precede child nodes in React Flow
    const groupNodes: Node<ZoneNodeData>[] = ZONES.map((zone) => {
      const box = elkLayout.zones[zone.id] || { x: 0, y: 0, width: 260, height: 160 };
      return {
        id: zone.id,
        type: "groupZone",
        position: { x: box.x, y: box.y },
        style: { width: box.width, height: box.height },
        selectable: false,
        draggable: false,
        zIndex: -1,
        data: {
          label: isFa ? zone.labelFa : zone.labelEn,
          borderClass: zone.borderClass,
          dotClass: zone.dotClass,
          labelAccentClass: zone.labelAccentClass,
        },
      };
    });

    const childNodes: Node<BlueprintNodeData>[] = nodeSpecs.map((spec) => {
      const st = nodeStates[spec.id] || { status: "LIVE", latencyMs: null };
      const liveMetric =
        spec.id === "mcp_nexus" && mcpCount !== null
          ? `${mcpCount} SRV`
          : spec.id === "skills_engine" && skillsCount !== null
            ? `${skillsCount} MD`
            : undefined;
      return {
        id: spec.id,
        type: "blueprint",
        parentId: spec.zoneId,
        extent: "parent",
        position: elkLayout.nodes[spec.id] || { x: 18, y: 40 },
        draggable: false,
        zIndex: 10,
        data: {
          spec,
          status: st.status,
          latencyMs: st.latencyMs,
          liveMetric,
          isSelected: selectedNodeId === spec.id,
          isActiveRoute: Boolean(spec.routeKey && spec.routeKey === selectedRoute),
          direction,
        },
      };
    });

    return [...groupNodes, ...childNodes];
  }, [direction, elkLayout, isFa, mcpCount, nodeSpecs, nodeStates, selectedNodeId, selectedRoute, skillsCount]);

  const flowEdges = useMemo<Edge[]>(
    () =>
      RAW_EDGES.map((edge) => {
        const isAct = Boolean(edge.route && edge.route === selectedRoute);
        const stroke = isAct ? "var(--primary)" : "var(--border-strong)";
        return {
          id: edge.id,
          source: edge.from,
          target: edge.to,
          type: "smoothstep",
          pathOptions: { borderRadius: 6 },
          animated: false,
          zIndex: isAct ? 8 : 5,
          label: edge.label,
          labelStyle: {
            fill: isAct ? "var(--primary)" : "var(--text-secondary)",
            fontSize: 9.5,
            fontFamily: 'var(--font-mono, "JetBrains Mono", ui-monospace, monospace)',
            fontWeight: 600,
            letterSpacing: "0.02em",
          },
          labelBgStyle: {
            fill: "var(--bg-surface)",
            fillOpacity: 0.96,
            stroke: isAct ? "var(--primary)" : "var(--border-subtle)",
            strokeWidth: isAct ? 0.9 : 0.6,
          },
          labelBgPadding: [6, 3] as [number, number],
          labelBgBorderRadius: 3,
          style: { stroke, strokeWidth: isAct ? 2 : 1.15, opacity: isAct ? 1 : 0.85 },
          markerEnd: { type: MarkerType.ArrowClosed, color: stroke, width: 14, height: 14 },
        };
      }),
    [selectedRoute]
  );

  const selectedSpec = useMemo(
    () => nodeSpecs.find((n) => n.id === selectedNodeId) || nodeSpecs[4],
    [nodeSpecs, selectedNodeId]
  );

  const handleSelectNode = useCallback((id: string) => {
    setSelectedNodeId(id);
  }, []);

  return (
    <div className="flex h-full min-h-0 flex-1 flex-col overflow-hidden bg-canvas">
      {/* Compact ELK Controls Bar */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-surface px-4 py-2">
        <div className="flex flex-wrap items-center gap-2 font-mono text-[10.5px] text-ink-secondary">
          <span className="inline-flex h-2 w-2 shrink-0 rounded-full bg-emerald-accent" />
          <span>
            {isFa ? "موتور چیدمان: Eclipse Layout Kernel (ELK · CPU-First)" : "Engine: Eclipse Layout Kernel (ELK · CPU-First)"}
          </span>
          {elkLayout && (
            <span className="shrink-0 whitespace-nowrap rounded-sm border border-border-subtle bg-canvas px-1.5 py-0.5 text-[10px] font-medium text-primary tabular-nums">
              {elkLayout.computeMs}ms
            </span>
          )}
          {selectedRoute && (
            <span className="shrink-0 whitespace-nowrap rounded-sm border border-primary/35 bg-primary/10 px-1.5 py-0.5 text-[10px] font-semibold text-primary tabular-nums">
              ROUTE · {selectedRoute}
            </span>
          )}
        </div>

        <div className="inline-flex rounded-md border border-border-subtle bg-canvas p-0.5 font-mono text-[10.5px]">
          <button
            type="button"
            aria-pressed={direction === "RIGHT"}
            onClick={() => setDirection("RIGHT")}
            className={`inline-flex items-center gap-1 rounded px-2 py-1 transition-opacity cursor-pointer ${
              direction === "RIGHT"
                ? "bg-primary/15 text-primary"
                : "text-ink-muted hover:text-ink-primary"
            }`}
          >
            <ArrowRight className="h-3 w-3" />
            <span>{isFa ? "افقی (LR)" : "Horizontal"}</span>
          </button>
          <button
            type="button"
            aria-pressed={direction === "DOWN"}
            onClick={() => setDirection("DOWN")}
            className={`inline-flex items-center gap-1 rounded px-2 py-1 transition-opacity cursor-pointer ${
              direction === "DOWN"
                ? "bg-primary/15 text-primary"
                : "text-ink-muted hover:text-ink-primary"
            }`}
          >
            <ArrowDown className="h-3 w-3" />
            <span>{isFa ? "عمودی (TB)" : "Vertical"}</span>
          </button>
        </div>
      </div>

      {/* ELK Compound Canvas */}
      <div dir="ltr" className="relative min-h-0 flex-1">
        <ReactFlowProvider>
          <ElkFlowCanvas
            nodes={flowNodes}
            edges={flowEdges}
            direction={direction}
            onSelectNode={handleSelectNode}
          />
        </ReactFlowProvider>
      </div>

      {/* Selected Node Contract & Architecture Inspector */}
      <div className="shrink-0 border-t border-border-subtle bg-surface px-4 py-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <Eye className="h-4 w-4 shrink-0 text-primary" />
            <span dir="ltr" className="font-mono text-xs font-bold text-ink-primary">
              {selectedSpec.title}
            </span>
            <code
              dir="ltr"
              className="rounded-sm border border-border-subtle bg-canvas px-2 py-0.5 font-mono text-[11px] text-primary"
            >
              {selectedSpec.contract}
            </code>
          </div>
          <span className="font-mono text-[10px] text-ink-muted">
            {isFa ? "مسیریابی یال: Orthogonal · ۳ زون معماری" : "Edge Routing: Orthogonal · 3 Compound Zones"}
          </span>
        </div>
        <p dir="ltr" className="mt-1 text-xs text-ink-secondary">
          {selectedSpec.description}
        </p>
      </div>
    </div>
  );
}
