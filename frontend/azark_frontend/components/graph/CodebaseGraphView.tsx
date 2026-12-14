"use client";

import { toast } from "sonner";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { SPOTLIGHT_PENDING_NODE_KEY } from "@/components/shell/GlobalSpotlight";
import { assignArchitecturalIslands, type IslandClusterSummary } from "@/components/graph/islandLayout";
import CodebaseTree2D from "@/components/graph/CodebaseTree2D";
import Graph from "graphology";
import Sigma, { DEFAULT_STYLES } from "sigma";
import louvain from "graphology-communities-louvain";
import { useVirtualizer } from "@tanstack/react-virtual";
import { Group, Panel, Separator } from "react-resizable-panels";
import {
  ArrowDownLeft,
  ArrowUpRight,
  Crosshair,
  FileCode2,
  GitBranch,
  Layers,
  Link2,
  Maximize2,
  Network,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  RefreshCw,
  Save,
  Search,
  Sparkles,
  Tag,
  Wand2,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import {
  fetchCodebaseGraph,
  fetchCodebaseSnippet,
  saveCodebaseFileEdit,
  triggerCodebaseReindex,
  type CodebaseGraphNode,
  type CodebaseGraphResponse,
  type CodebaseSnippetResponse,
} from "@/services/codebaseGraphApi";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import {
  classifyEdgeLayer,
  extractLocalEgoSubgraph,
  normalizeAndDeduplicateGraph,
  type GraphEdgeLayer,
} from "@/lib/graph/graphPrecision";
import { cn } from "@/lib/ui/cn";

type ColorMode = "label" | "community";
type InspectorTab = "source" | "connections";
type NodeLookupMap = Map<string, CodebaseGraphNode>;

interface NeighborLink {
  node: CodebaseGraphNode;
  edgeType: string;
  edgeLayer: GraphEdgeLayer;
  direction: "in" | "out";
}

interface BannerState {
  tone: "success" | "error";
  message: string;
  filePath?: string;
}

// Cohesive Calm Cyberpunk palette: Electric Cyan, Turquoise, Neon Jade, Cobalt Blue, Crimson Red
const LABEL_COLORS: Record<string, string> = {
  Project: "#00E5FF",
  Branch: "#22C9BA",
  Package: "#38BDF8",
  Folder: "#47606E",
  Module: "#0EA5E9",
  File: "#39FF9C",
  Class: "#60A5FA",
  Interface: "#2DD4BF",
  Route: "#FF3B5C",
  Method: "#3B82F6",
  Function: "#10B981",
  Variable: "#64748B",
  Type: "#818CF8",
  EnvVar: "#F59E0B",
  Section: "#334155",
  Decorator: "#FB7185",
};

const COMMUNITY_PALETTE = [
  "#00E5FF",
  "#39FF9C",
  "#3B82F6",
  "#22C9BA",
  "#FF3B5C",
  "#60A5FA",
  "#2DD4BF",
  "#818CF8",
  "#34D399",
  "#F43F5E",
];

const DEFAULT_EDGE_COLOR = "rgba(148, 163, 184, 0.055)";
const DIMMED_NODE_COLOR = "rgba(39, 39, 42, 0.28)";
const DIMMED_EDGE_COLOR = "rgba(24, 24, 27, 0.025)";
const ACTIVE_EDGE_COLOR = "#34D399";

const EDGE_LAYER_COLORS: Record<GraphEdgeLayer, string> = {
  structural: "rgba(56, 189, 248, 0.13)",
  explicit: "rgba(52, 211, 153, 0.2)",
  semantic: "rgba(167, 139, 250, 0.18)",
};

const EDGE_LAYER_DOT: Record<GraphEdgeLayer, string> = {
  structural: "bg-[#38BDF8]",
  explicit: "bg-[#34D399]",
  semantic: "bg-[#A78BFA]",
};

const EDGE_LAYER_BADGE: Record<GraphEdgeLayer, string> = {
  structural: "border-[#38BDF8]/40 bg-[#38BDF8]/10 text-[#38BDF8]",
  explicit: "border-[#34D399]/40 bg-[#34D399]/10 text-[#34D399]",
  semantic: "border-[#A78BFA]/40 bg-[#A78BFA]/10 text-[#A78BFA]",
};

function isBuiltinNode(node: CodebaseGraphNode): boolean {
  return (
    node.file_path.includes("python-builtins") ||
    node.qualified_name.startsWith("builtins.") ||
    node.file_path === "<builtin>"
  );
}

function getLabelColor(label: string): string {
  return LABEL_COLORS[label] || "#64748B";
}

function getCommunityColor(idx: number): string {
  return COMMUNITY_PALETTE[Math.abs(idx) % COMMUNITY_PALETTE.length];
}

function localizeGraphLabel(label: string, isFa: boolean): string {
  if (!isFa) return label;
  const translations: Record<string, string> = {
    API: "رابط‌های API و شبکه",
    "API & Network Routes": "رابط‌های API و شبکه",
    "Operator & Agents": "اپراتورها و عامل‌ها",
    "Application Core": "هسته برنامه",
    "Data & Storage": "داده و ذخیره‌سازی",
    "Infrastructure & Config": "زیرساخت و پیکربندی",
    File: "فایل",
    Class: "کلاس",
    Function: "تابع",
    Method: "متد",
    Endpoint: "نقطه پایانی",
    Component: "کامپوننت",
    Doc: "مستند",
    Project: "پروژه",
    Branch: "شاخه",
    Package: "بسته",
    Folder: "پوشه",
    Module: "ماژول",
    Interface: "رابط",
    Route: "مسیر",
    Variable: "متغیر",
    Type: "نوع",
    EnvVar: "متغیر محیطی",
    Section: "بخش",
    Decorator: "دکوراتور",
    structural: "ساختاری",
    explicit: "صریح",
    semantic: "معنایی",
  };
  return translations[label] ?? label;
}

export default function CodebaseGraphView() {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";

  const [renderEngine, setRenderEngine] = useState<"tree2d" | "sigma">("tree2d");
  const [viewMode, setViewMode] = useState<"architecture" | "full">("architecture");
  const [colorMode, setColorMode] = useState<ColorMode>("label");
  const [showEdgeLabels, setShowEdgeLabels] = useState(false);
  const [showBuiltins, setShowBuiltins] = useState(false);
  const [showLabelFilters, setShowLabelFilters] = useState(false);
  const [focusId, setFocusId] = useState<number | null>(null);
  const [hops, setHops] = useState<1 | 2>(1);
  const [scopeMode, setScopeMode] = useState<"global" | "local">("global");
  const [showStructural, setShowStructural] = useState(true);
  const [showExplicit, setShowExplicit] = useState(true);
  const [showSemantic, setShowSemantic] = useState(false);
  const [semanticThreshold, setSemanticThreshold] = useState(0.82);
  const [hideReportNoise, setHideReportNoise] = useState(true);
  const [searchQuery, setSearchQuery] = useState("");
  const [activeLabels, setActiveLabels] = useState<string[]>([]);
  const [layoutSeed, setLayoutSeed] = useState(0);

  const [showExplorer, setShowExplorer] = useState(true);
  const [showInspector, setShowInspector] = useState(false);

  const [graphData, setGraphData] = useState<CodebaseGraphResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [reindexing, setReindexing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [banner, setBanner] = useState<BannerState | null>(null);

  const [selectedNode, setSelectedNode] = useState<CodebaseGraphNode | null>(null);
  const pendingSpotlightNodeIdRef = useRef<number | null>(null);
  const [hoveredNodeId, setHoveredNodeId] = useState<string | null>(null);
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>("source");

  // Operational live source editor state for the selected node
  const [snippet, setSnippet] = useState<CodebaseSnippetResponse | null>(null);
  const [snippetLoading, setSnippetLoading] = useState(false);
  const [editorContent, setEditorContent] = useState("");
  const [isDirty, setIsDirty] = useState(false);
  const [saving, setSaving] = useState(false);

  const canvasHostRef = useRef<HTMLDivElement | null>(null);
  const sigmaRef = useRef<Sigma | null>(null);
  const graphRef = useRef<Graph | null>(null);
  const nodeLookupRef = useRef<NodeLookupMap>(new Map());
  const listParentRef = useRef<HTMLDivElement | null>(null);

  const effectiveEdgeLabels =
    showEdgeLabels || (scopeMode === "local" && focusId !== null);

  const loadGraph = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await fetchCodebaseGraph({
        mode: viewMode,
        labels: activeLabels,
      });
      setGraphData(data);

      // Clear stale selection if the previously selected node is not in the new filtered view
      setSelectedNode((prev) => {
        if (!prev) return null;
        return data.nodes.some((n) => n.id === prev.id) ? prev : null;
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : locale === "fa" ? "بارگذاری گراف کدبیس ناموفق بود." : "Failed to load codebase graph.");
    } finally {
      setLoading(false);
    }
  }, [viewMode, activeLabels]);

  // Consume node selections handed off by Global Spotlight (both on mount and live)
  useEffect(() => {
    const applySpotlightNode = (detail: { id?: number | string; label?: string } | null) => {
      if (!detail) return;
      const numericId =
        typeof detail.id === "number"
          ? detail.id
          : typeof detail.id === "string" && /^\d+$/.test(detail.id)
            ? Number(detail.id)
            : null;
      if (numericId === null || !Number.isFinite(numericId)) return;

      pendingSpotlightNodeIdRef.current = numericId;
      setFocusId(numericId);
      setScopeMode("local");
      setHops(1);
      setViewMode("full");
      setActiveLabels([]);
      setShowInspector(true);
      if (typeof detail.label === "string" && detail.label.trim()) {
        setSearchQuery(detail.label.trim());
      }
    };

    try {
      const raw = window.sessionStorage.getItem(SPOTLIGHT_PENDING_NODE_KEY);
      if (raw) {
        window.sessionStorage.removeItem(SPOTLIGHT_PENDING_NODE_KEY);
        applySpotlightNode(JSON.parse(raw) as { id?: number | string; label?: string });
      }
    } catch {
      // Ignore malformed sessionStorage payload
    }

    const onSpotlightSelect = (ev: Event) => {
      const detail = (ev as CustomEvent<{ id?: number | string; label?: string }>).detail;
      applySpotlightNode(detail);
    };

    window.addEventListener("azark:spotlight:select-node", onSpotlightSelect);
    return () => {
      window.removeEventListener("azark:spotlight:select-node", onSpotlightSelect);
    };
  }, []);

  useEffect(() => {
    void loadGraph();
  }, [loadGraph]);

  // Precision pass: normalize POSIX paths, drop re-index artifacts, dedupe nodes/edges, classify 3 edge layers
  const precisionResult = useMemo(() => {
    if (!graphData) return null;
    return normalizeAndDeduplicateGraph(graphData.nodes, graphData.edges, {
      hideReportNoise,
      showStructural,
      showExplicit,
      showSemantic,
      semanticThreshold,
    });
  }, [graphData, hideReportNoise, showStructural, showExplicit, showSemantic, semanticThreshold]);

  const filteredGraphData = useMemo(() => {
    if (!precisionResult) return null;
    const nodes = showBuiltins
      ? precisionResult.nodes.slice()
      : precisionResult.nodes.filter((n) => !isBuiltinNode(n));
    const kept = new Set(nodes.map((n) => n.id));
    const edges = precisionResult.edges.filter(
      (e) => kept.has(e.source) && kept.has(e.target)
    );
    return { nodes, edges };
  }, [precisionResult, showBuiltins]);

  // Available edge-layer counts independent of the current toggles (shown next to each layer chip)
  const layerAvailability = useMemo<Record<GraphEdgeLayer, number>>(() => {
    const counts: Record<GraphEdgeLayer, number> = {
      structural: 0,
      explicit: 0,
      semantic: 0,
    };
    if (!graphData) return counts;
    const nodeIds = new Set(graphData.nodes.map((n) => n.id));
    for (const edge of graphData.edges) {
      if (!nodeIds.has(edge.source) || !nodeIds.has(edge.target)) continue;
      counts[classifyEdgeLayer(edge)] += 1;
    }
    return counts;
  }, [graphData]);

  const visibleGraphData = useMemo<CodebaseGraphResponse | null>(() => {
    if (!graphData || !filteredGraphData) return null;

    const localActive = scopeMode === "local" && focusId !== null;
    if (localActive) {
      const ego = extractLocalEgoSubgraph(
        filteredGraphData.nodes,
        filteredGraphData.edges,
        focusId,
        hops
      );
      if (ego.nodes.length > 0) {
        return {
          ...graphData,
          nodes: ego.nodes,
          edges: ego.edges,
          stats: {
            ...graphData.stats,
            returned_nodes: ego.nodes.length,
            returned_edges: ego.edges.length,
          },
        };
      }
    }

    return {
      ...graphData,
      nodes: filteredGraphData.nodes,
      edges: filteredGraphData.edges,
      stats: {
        ...graphData.stats,
        returned_nodes: filteredGraphData.nodes.length,
        returned_edges: filteredGraphData.edges.length,
      },
    };
  }, [graphData, filteredGraphData, scopeMode, focusId, hops]);

  // Resolve and open source inspector once the Spotlight node appears in the visible view
  useEffect(() => {
    const targetId = pendingSpotlightNodeIdRef.current;
    if (targetId === null || !visibleGraphData?.nodes?.length) return;
    const matched = visibleGraphData.nodes.find((n) => n.id === targetId);
    if (matched) {
      setSelectedNode(matched);
      setShowInspector(true);
      pendingSpotlightNodeIdRef.current = null;
    }
  }, [visibleGraphData]);

  const filteredNodes = useMemo(() => {
    const nodes = visibleGraphData?.nodes ?? [];
    const needle = searchQuery.trim().toLowerCase();
    const list = needle
      ? nodes.filter(
          (n) =>
            n.name.toLowerCase().includes(needle) ||
            n.qualified_name.toLowerCase().includes(needle) ||
            n.file_path.toLowerCase().includes(needle) ||
            n.label.toLowerCase().includes(needle)
        )
      : nodes;
    return [...list].sort((a, b) => b.degree - a.degree);
  }, [visibleGraphData, searchQuery]);

  const selectedConnections = useMemo(() => {
    const incoming: NeighborLink[] = [];
    const outgoing: NeighborLink[] = [];
    if (!selectedNode || !visibleGraphData) {
      return { incoming, outgoing };
    }

    const byId = new Map<number, CodebaseGraphNode>();
    for (const n of visibleGraphData.nodes) {
      byId.set(n.id, n);
    }

    for (const edge of visibleGraphData.edges) {
      if (edge.source === selectedNode.id) {
        const target = byId.get(edge.target);
        if (target) {
          outgoing.push({
            node: target,
            edgeType: edge.type,
            edgeLayer: classifyEdgeLayer(edge),
            direction: "out",
          });
        }
      } else if (edge.target === selectedNode.id) {
        const source = byId.get(edge.source);
        if (source) {
          incoming.push({
            node: source,
            edgeType: edge.type,
            edgeLayer: classifyEdgeLayer(edge),
            direction: "in",
          });
        }
      }
    }

    return { incoming, outgoing };
  }, [selectedNode, visibleGraphData]);

  const rowVirtualizer = useVirtualizer({
    count: filteredNodes.length,
    getScrollElement: () => listParentRef.current,
    estimateSize: () => 48,
    overscan: 12,
  });

  const loadNodeSnippet = useCallback(async (node: CodebaseGraphNode, fullFile = false) => {
    if (!node.file_path) {
      setSnippet(null);
      setEditorContent("");
      setIsDirty(false);
      return;
    }
    setSnippetLoading(true);
    try {
      const res = await fetchCodebaseSnippet({
        filePath: node.file_path,
        startLine: node.start_line,
        endLine: node.end_line,
        fullFile,
      });
      setSnippet(res);
      setEditorContent(res.content);
      setIsDirty(false);
    } catch (err) {
      setSnippet(null);
      setEditorContent("");
      setBanner({
        tone: "error",
        message: err instanceof Error ? err.message : locale === "fa" ? "خواندن فایل منبع ممکن نبود." : "Unable to read source file.",
      });
    } finally {
      setSnippetLoading(false);
    }
  }, []);

  useEffect(() => {
    if (selectedNode) {
      setShowInspector(true);
      void loadNodeSnippet(selectedNode, false);
    } else {
      setSnippet(null);
      setEditorContent("");
      setIsDirty(false);
    }
  }, [selectedNode, loadNodeSnippet]);

  // Build Graphology instance, compute CPU ForceAtlas2 layout, and mount Sigma v4 renderer
  useEffect(() => {
    const container = canvasHostRef.current;
    if (renderEngine !== "sigma" || !container || !visibleGraphData) return;

    if (sigmaRef.current) {
      try {
        sigmaRef.current.kill();
      } catch {
        // Ignore cleanup errors on already-disposed WebGL contexts
      }
      sigmaRef.current = null;
    }

    let renderer: Sigma | null = null;
    let resizeObserver: ResizeObserver | null = null;

    try {
      const graph = new Graph({ multi: false, allowSelfLoops: false });
      const lookup: NodeLookupMap = new Map();

      // Smaller, crisper node radii to keep dense 1k-5k graphs clean and readable
      const denseScale = visibleGraphData.nodes.length > 1500 ? 0.72 : 0.9;

      for (const node of visibleGraphData.nodes) {
        const key = String(node.id);
        lookup.set(key, node);
        const baseSize = Math.min(8.5, Math.max(2.0, (1.8 + Math.log2(node.degree + 1) * 1.1) * denseScale));
        const baseColor = getLabelColor(node.label);
        const baseLabel = node.name || node.qualified_name || key;
        graph.addNode(key, {
          label: baseLabel,
          baseLabel,
          nodeType: node.label,
          size: baseSize,
          baseSize,
          color: baseColor,
          baseColor,
          x: 0,
          y: 0,
        });
      }

      for (const edge of visibleGraphData.edges) {
        const src = String(edge.source);
        const dst = String(edge.target);
        if (graph.hasNode(src) && graph.hasNode(dst) && !graph.hasEdge(src, dst)) {
          const layer = classifyEdgeLayer(edge);
          const layerColor = EDGE_LAYER_COLORS[layer];
          graph.addEdge(src, dst, {
            label: edge.type,
            edgeType: edge.type,
            edgeLayer: layer,
            size: 0.65,
            color: layerColor,
            baseColor: layerColor,
          });
        }
      }

      if (graph.order > 0) {
        const islands: IslandClusterSummary[] = assignArchitecturalIslands(graph, lookup, {
          focusId,
          colorByIsland: colorMode === "community",
          seed: layoutSeed,
        });
        // Keep Louvain fallback only when a single-island subset is colored in community mode
        if (colorMode === "community" && islands.length <= 1 && graph.size > 0) {
          try {
            const communities = louvain(graph);
            graph.forEachNode((nodeKey) => {
              const cid = communities[nodeKey] ?? 0;
              const cColor = getCommunityColor(cid);
              graph.setNodeAttribute(nodeKey, "color", cColor);
              graph.setNodeAttribute(nodeKey, "baseColor", cColor);
            });
          } catch {
            // Keep island-based colors if community detection cannot partition the graph
          }
        }
      }

      nodeLookupRef.current = lookup;
      graphRef.current = graph;

      renderer = new Sigma(graph, container, {
        settings: {
          renderLabels: true,
          renderEdgeLabels: effectiveEdgeLabels,
          edgeLabelAnchors: "allNodes",
          hideEdgesOnMove: graph.size > 6000,
          hideLabelsOnMove: false,
          enableNodeDrag: true,
          dragPositionToAttributes: (position) => ({ x: position.x, y: position.y }),
          allowInvalidContainer: true,
          labelDensity: 0.05,
          labelGridCellSize: 95,
          labelRenderedSizeThreshold: 7.5,
          stagePadding: 36,
        },
        styles: {
          nodes: {
            ...DEFAULT_STYLES.nodes,
            labelColor: "#E8F4F6",
            backdropColor: "#0B1116",
            backdropShadowColor: "rgba(52, 211, 153, 0.26)",
          },
          edges: {
            ...DEFAULT_STYLES.edges,
            label: { attribute: "label" },
            labelColor: "#9AB3BC",
          },
        },
      });

      renderer.on("clickNode", ({ node }) => {
        const target = nodeLookupRef.current.get(node) || null;
        setSelectedNode(target);
        // In Local Ego scope, walking the graph by click re-centers the ego on the chosen node
        if (scopeMode === "local" && target && target.id !== focusId) {
          setFocusId(target.id);
        }
      });

      renderer.on("doubleClickNode", ({ node }) => {
        const target = nodeLookupRef.current.get(node);
        if (target) {
          setSelectedNode(target);
          setFocusId(target.id);
          setScopeMode("local");
        }
      });

      renderer.on("enterNode", ({ node }) => {
        setHoveredNodeId(node);
      });

      renderer.on("leaveNode", () => {
        setHoveredNodeId(null);
      });

      sigmaRef.current = renderer;
      setError(null);

      if (typeof ResizeObserver !== "undefined") {
        resizeObserver = new ResizeObserver(() => {
          try {
            sigmaRef.current?.resize();
          } catch {
            // Ignore transient resize errors during panel drags
          }
        });
        resizeObserver.observe(container);
      }
    } catch (initErr) {
      console.error("[CodebaseGraphView] Sigma initialization failed:", initErr);
      setError(initErr instanceof Error ? initErr.message : locale === "fa" ? "راه‌اندازی گراف WebGL2 ناموفق بود." : "WebGL2 graph initialization failed.");
      return;
    }

    return () => {
      resizeObserver?.disconnect();
      try {
        renderer?.kill();
      } catch {
        // Ignore WebGL2 teardown errors
      }
      // Explicitly release WebGL contexts so 4GB VRAM drops immediately on tab exit
      container.querySelectorAll("canvas").forEach((cv) => {
        try {
          const gl = cv.getContext("webgl2") || cv.getContext("webgl");
          gl?.getExtension("WEBGL_lose_context")?.loseContext();
        } catch {
          // Context already lost or 2D canvas
        }
      });
      sigmaRef.current = null;
      graphRef.current = null;
    };
  }, [visibleGraphData, colorMode, layoutSeed, focusId, scopeMode, renderEngine]);

  useEffect(() => {
    const renderer = sigmaRef.current;
    if (!renderer) return;
    try {
      renderer.setSetting("renderEdgeLabels", effectiveEdgeLabels);
      renderer.refresh({ skipIndexation: true });
    } catch (err) {
      console.error("[CodebaseGraphView] Failed to toggle edge labels:", err);
    }
  }, [effectiveEdgeLabels]);

  useEffect(() => {
    const renderer = sigmaRef.current;
    const graph = graphRef.current;
    if (!renderer || !graph) return;

    try {
      const activeKey = hoveredNodeId || (selectedNode ? String(selectedNode.id) : null);
      const needle = searchQuery.trim().toLowerCase();

      let neighbors: Set<string> | null = null;
      if (activeKey && graph.hasNode(activeKey)) {
        neighbors = new Set<string>(graph.neighbors(activeKey));
        neighbors.add(activeKey);
      }

      graph.forEachNode((nodeKey, attrs) => {
        const meta = nodeLookupRef.current.get(nodeKey);
        const baseColor = String(attrs.baseColor || "#64748B");
        const baseSize = Number(attrs.baseSize || 3.5);
        const baseLabel = String(attrs.baseLabel || "");

        let matchesSearch = true;
        if (needle && meta) {
          matchesSearch =
            meta.name.toLowerCase().includes(needle) ||
            meta.qualified_name.toLowerCase().includes(needle) ||
            meta.file_path.toLowerCase().includes(needle) ||
            meta.label.toLowerCase().includes(needle);
        }

        if (needle && !matchesSearch) {
          graph.setNodeAttribute(nodeKey, "color", DIMMED_NODE_COLOR);
          graph.setNodeAttribute(nodeKey, "size", Math.max(1.6, baseSize * 0.72));
          graph.setNodeAttribute(nodeKey, "label", "");
          renderer.setNodeState(nodeKey, { isHighlighted: false });
          return;
        }

        if (neighbors) {
          if (neighbors.has(nodeKey)) {
            const isPrimary = nodeKey === activeKey;
            graph.setNodeAttribute(nodeKey, "color", baseColor);
            graph.setNodeAttribute(nodeKey, "size", isPrimary ? baseSize * 1.45 : baseSize * 1.1);
            graph.setNodeAttribute(nodeKey, "label", baseLabel);
            renderer.setNodeState(nodeKey, { isHighlighted: isPrimary });
          } else {
            graph.setNodeAttribute(nodeKey, "color", DIMMED_NODE_COLOR);
            graph.setNodeAttribute(nodeKey, "size", Math.max(1.6, baseSize * 0.72));
            graph.setNodeAttribute(nodeKey, "label", "");
            renderer.setNodeState(nodeKey, { isHighlighted: false });
          }
          return;
        }

        graph.setNodeAttribute(nodeKey, "color", baseColor);
        graph.setNodeAttribute(nodeKey, "size", needle && matchesSearch ? baseSize * 1.25 : baseSize);
        graph.setNodeAttribute(nodeKey, "label", baseLabel);
        renderer.setNodeState(nodeKey, { isHighlighted: Boolean(needle && matchesSearch) });
      });

      graph.forEachEdge((edgeKey, attrs, source, target) => {
        if (neighbors) {
          const incident = source === activeKey || target === activeKey;
          graph.setEdgeAttribute(edgeKey, "color", incident ? ACTIVE_EDGE_COLOR : DIMMED_EDGE_COLOR);
          graph.setEdgeAttribute(edgeKey, "size", incident ? 1.4 : 0.35);
          renderer.setEdgeState(edgeKey, {
            isHidden: !incident,
            isHighlighted: incident,
          });
        } else {
          const baseEdgeColor = String(attrs.baseColor || DEFAULT_EDGE_COLOR);
          graph.setEdgeAttribute(edgeKey, "color", baseEdgeColor);
          graph.setEdgeAttribute(edgeKey, "size", 0.65);
          renderer.setEdgeState(edgeKey, {
            isHidden: false,
            isHighlighted: false,
          });
        }
      });

      renderer.refresh({ skipIndexation: true });
    } catch (err) {
      console.error("[CodebaseGraphView] Spotlight refresh failed:", err);
    }
  }, [hoveredNodeId, selectedNode, searchQuery, visibleGraphData, colorMode, layoutSeed]);

  const focusCameraOnNode = useCallback((node: CodebaseGraphNode) => {
    setSelectedNode(node);
    const renderer = sigmaRef.current;
    if (!renderer) return;
    const pos = renderer.getNodeDisplayData(String(node.id));
    if (pos) {
      renderer.getCamera().animate({ x: pos.x, y: pos.y, ratio: 0.24 }, { duration: 180 });
    }
  }, []);

  const focusLocalNode = useCallback((nodeId: number, nextHops?: 1 | 2) => {
    setFocusId(nodeId);
    setScopeMode("local");
    if (nextHops) setHops(nextHops);
  }, []);

  const handleSaveEdit = useCallback(async () => {
    if (!snippet || !snippet.editable || !isDirty || saving) return;
    setSaving(true);
    setBanner(null);
    try {
      const res = await saveCodebaseFileEdit({
        file_path: snippet.file_path,
        content: editorContent,
      });
      setIsDirty(false);
      setBanner({
        tone: "success",
        message: locale === "fa"
          ? `ذخیره شد (${res.bytes_written} بایت، ${res.total_lines} خط). برای همگام‌سازی گراف، نمایه‌سازی مجدد کنید:`
          : `Saved (${res.bytes_written} bytes, ${res.total_lines} lines). Click Re-index to sync graph:`,
        filePath: res.file_path,
      });
    } catch (err) {
      setBanner({
        tone: "error",
        message: err instanceof Error ? err.message : locale === "fa" ? "ذخیره ویرایش ناموفق بود." : "Failed to save edit.",
      });
    } finally {
      setSaving(false);
    }
  }, [snippet, isDirty, saving, editorContent]);

  const handleReindex = async () => {
    setReindexing(true);
    setBanner(null);
    try {
      await triggerCodebaseReindex("incremental");
      setBanner({
        tone: "success",
        message: "Repository re-indexed via codebase_memory_ro. Graph synced.",
      });
      toast.success(locale === "fa" ? "ایندکس گراف کدبیس با موفقیت به‌روزرسانی شد." : "Codebase graph re-indexed.");
      await loadGraph();
    } catch (err) {
      const msg = err instanceof Error ? err.message : locale === "fa" ? "نمایه‌سازی مجدد ناموفق بود." : "Re-index failed.";
      toast.error(msg);
      setBanner({
        tone: "error",
        message: msg,
      });
    } finally {
      setReindexing(false);
    }
  };

  const toggleLabelChip = (lbl: string) => {
    setFocusId(null);
    setScopeMode("global");
    setActiveLabels((prev) => (prev.includes(lbl) ? prev.filter((x) => x !== lbl) : [...prev, lbl]));
  };

  const enterLocalEgo = () => {
    const seedId = selectedNode?.id ?? focusId ?? filteredNodes[0]?.id ?? null;
    if (seedId === null) {
      toast.error(
        locale === "fa"
          ? "برای گراف محلی ابتدا یک نود انتخاب کنید."
          : "Select a node first to open the Local Ego graph."
      );
      return;
    }
    setFocusId(seedId);
    setScopeMode("local");
  };

  const labelEntries = useMemo(
    () => Object.entries(graphData?.stats.label_counts ?? {}).slice(0, 12),
    [graphData]
  );

  return (
    <div className="flex h-full min-h-0 flex-col bg-canvas text-ink-primary">
      {/* Top Operational Toolbar — flex-wrap & compact so nothing ever clips */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-surface px-3 py-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            onClick={() => setShowExplorer((v) => !v)}
            title={showExplorer ? (isFa ? "پنهان‌کردن کاوشگر گره‌ها" : "Hide node explorer") : (isFa ? "نمایش کاوشگر گره‌ها" : "Show node explorer")}
            className="inline-flex h-7 w-7 items-center justify-center rounded-md border border-border-subtle bg-surface-subtle text-ink-secondary hover:border-cyan-accent/50 hover:text-cyan-accent cursor-pointer"
          >
            {showExplorer ? <PanelLeftClose className="h-3.5 w-3.5" /> : <PanelLeftOpen className="h-3.5 w-3.5" />}
          </button>

          <div className="flex items-center rounded-md border border-white/10 bg-[#121214] p-0.5 font-mono text-[11px]">
            <button
              type="button"
              onClick={() => setRenderEngine("tree2d")}
              className={cn(
                "rounded px-2 py-0.5 transition-colors cursor-pointer",
                renderEngine === "tree2d"
                  ? "bg-[#34D399]/18 text-[#34D399]"
                  : "text-ink-secondary hover:text-[#EDEDEF]"
              )}
            >
              {isFa ? "درخت دوبعدی" : "Tree 2D"}
            </button>
            <button
              type="button"
              onClick={() => setRenderEngine("sigma")}
              className={cn(
                "rounded px-2 py-0.5 transition-colors cursor-pointer",
                renderEngine === "sigma"
                  ? "bg-[#34D399]/18 text-[#34D399]"
                  : "text-ink-secondary hover:text-[#EDEDEF]"
              )}
            >
              {isFa ? "گراف دوبعدی" : "Graph 2D"}
            </button>
          </div>

          <div className="flex items-center rounded-md border border-border-subtle bg-surface-subtle p-0.5 font-mono text-[11px]">
            <button
              type="button"
              onClick={() => {
                setFocusId(null);
                setScopeMode("global");
                setActiveLabels([]);
                setViewMode("architecture");
              }}
              className={cn(
                "rounded px-2 py-0.5 transition-colors cursor-pointer",
                viewMode === "architecture" && scopeMode === "global"
                  ? "bg-cyan-accent/15 text-cyan-accent"
                  : "text-ink-secondary hover:text-ink-primary"
              )}
            >
              {isFa ? "معماری" : "Architecture"}
            </button>
            <button
              type="button"
              onClick={() => {
                setFocusId(null);
                setScopeMode("global");
                setActiveLabels([]);
                setViewMode("full");
              }}
              className={cn(
                "rounded px-2 py-0.5 transition-colors cursor-pointer",
                viewMode === "full" && scopeMode === "global"
                  ? "bg-cyan-accent/15 text-cyan-accent"
                  : "text-ink-secondary hover:text-ink-primary"
              )}
            >
              {isFa ? "کامل" : "Full"} ({graphData?.stats.total_nodes ?? 0})
            </button>
          </div>

          <button
            type="button"
            onClick={() => setColorMode((m) => (m === "label" ? "community" : "label"))}
            className="inline-flex h-7 items-center gap-1.5 rounded-md border border-border-subtle bg-surface-subtle px-2 font-mono text-[11px] text-ink-secondary hover:border-cyan-accent/40 hover:text-ink-primary cursor-pointer"
          >
            <Sparkles className="h-3 w-3 text-cyan-accent" />
            <span>{colorMode === "label" ? (isFa ? "نوع" : "Type") : "Louvain"}</span>
          </button>

          <button
            type="button"
            onClick={() => setShowEdgeLabels((prev) => !prev)}
            className={cn(
              "inline-flex h-7 items-center gap-1.5 rounded-md border px-2 font-mono text-[11px] transition-colors cursor-pointer",
              effectiveEdgeLabels
                ? "border-cyan-accent/50 bg-cyan-accent/15 text-cyan-accent"
                : "border-border-subtle bg-surface-subtle text-ink-secondary hover:text-ink-primary"
            )}
          >
            <Tag className="h-3 w-3" />
            <span>{isFa ? "برچسب‌ها" : "Labels"}</span>
          </button>

          <button
            type="button"
            onClick={() => setShowBuiltins((prev) => !prev)}
            className={cn(
              "inline-flex h-7 items-center gap-1 rounded-md border px-2 font-mono text-[11px] transition-colors cursor-pointer",
              showBuiltins
                ? "border-amber-accent/60 bg-amber-accent/15 text-amber-accent"
                : "border-border-subtle bg-surface-subtle text-ink-muted hover:text-ink-primary"
            )}
          >
            <span>{isFa ? "توابع داخلی" : "Builtins"}</span>
          </button>

          <button
            type="button"
            onClick={() => setShowLabelFilters((prev) => !prev)}
            className={cn(
              "inline-flex h-7 items-center gap-1 rounded-md border px-2 font-mono text-[11px] transition-colors cursor-pointer",
              showLabelFilters || activeLabels.length > 0
                ? "border-[#34D399]/50 bg-[#34D399]/15 text-[#34D399]"
                : "border-border-subtle bg-surface-subtle text-ink-muted hover:text-ink-primary"
            )}
          >
            <Layers className="h-3 w-3" />
            <span>{isFa ? "فیلترها" : "Filters"}{activeLabels.length > 0 ? ` (${activeLabels.length})` : ""}</span>
          </button>

          {scopeMode === "local" && focusId !== null && (
            <div className="flex h-7 items-center gap-1 rounded-md border border-lime-accent/40 bg-lime-accent/10 px-2 font-mono text-[11px] text-lime-accent">
              <Crosshair className="h-3 w-3" />
              <span>{isFa ? "محلی" : "Local"} #{focusId}</span>
              <span className="rounded bg-black/40 px-1.5 py-0.5 text-[10px]">{hops}{isFa ? " پرش" : "-hop"}</span>
              <button
                type="button"
                onClick={() => {
                  setFocusId(null);
                  setScopeMode("global");
                }}
                className="rounded bg-black/40 px-1.5 py-0.5 text-[10px] hover:bg-black/60 cursor-pointer"
              >
                {isFa ? "خروج" : "Exit"}
              </button>
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5 font-mono text-[11px] tabular-nums">
          <span className="rounded border border-border-subtle bg-surface-subtle px-2 py-1 text-ink-secondary">
            <strong className="text-lime-accent">{visibleGraphData?.stats.returned_nodes ?? 0}</strong>
            <span className="text-ink-muted">/{graphData?.stats.total_nodes ?? 0}</span> {isFa ? "گره" : "nodes"}
          </span>
          <span className="hidden rounded border border-border-subtle bg-surface-subtle px-2 py-1 text-ink-secondary sm:inline-block">
            <strong className="text-cyan-accent">{visibleGraphData?.stats.returned_edges ?? 0}</strong> {isFa ? "یال" : "edges"}
          </span>
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={() => setLayoutSeed((s) => s + 1)}
            className="h-7 px-2.5 font-mono text-[11px]"
          >
            {isFa ? "چیدمان مجدد" : "Re-layout"}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={handleReindex}
            disabled={reindexing}
            className="h-7 gap-1.5 border-cyan-accent/35 px-2.5 font-mono text-[11px] text-cyan-accent hover:bg-cyan-accent/10"
          >
            <RefreshCw className={cn("h-3 w-3", reindexing && "animate-spin")} />
            <span>{reindexing ? (isFa ? "همگام‌سازی..." : "Syncing...") : (isFa ? "نمایه‌سازی مجدد" : "Re-index")}</span>
          </Button>
          <button
            type="button"
            onClick={() => setShowInspector((v) => !v)}
            title={showInspector ? (isFa ? "پنهان‌کردن بازرس" : "Hide inspector") : (isFa ? "نمایش بازرس" : "Show inspector")}
            className="inline-flex h-7 w-7 items-center justify-center rounded-md border border-border-subtle bg-surface-subtle text-ink-secondary hover:border-cyan-accent/50 hover:text-cyan-accent cursor-pointer"
          >
            {showInspector ? <PanelRightClose className="h-3.5 w-3.5" /> : <PanelRightOpen className="h-3.5 w-3.5" />}
          </button>
        </div>
      </div>

      {/* Precision Controls — Global/Local Ego scope, hop depth, 3-layer edges, report-noise filter */}
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-subtle bg-surface px-3 py-1.5 font-mono text-[10px]">
        <div className="flex items-center rounded-md border border-border-subtle bg-surface-subtle p-0.5">
          <button
            type="button"
            onClick={() => setScopeMode("global")}
            className={cn(
              "rounded px-2 py-0.5 transition-colors cursor-pointer",
              scopeMode === "global"
                ? "bg-cyan-accent/15 text-cyan-accent"
                : "text-ink-secondary hover:text-ink-primary"
            )}
          >
            {isFa ? "سراسری" : "Global"}
          </button>
          <button
            type="button"
            onClick={enterLocalEgo}
            className={cn(
              "rounded px-2 py-0.5 transition-colors cursor-pointer",
              scopeMode === "local"
                ? "bg-lime-accent/15 text-lime-accent"
                : "text-ink-secondary hover:text-ink-primary"
            )}
          >
            {isFa ? "همسایگی محلی" : "Local Ego"}
          </button>
        </div>

        {scopeMode === "local" && focusId !== null && (
          <div className="flex items-center rounded-md border border-border-subtle bg-surface-subtle p-0.5">
            <button
              type="button"
              onClick={() => setHops(1)}
              className={cn(
                "rounded px-2 py-0.5 transition-colors cursor-pointer",
                hops === 1 ? "bg-lime-accent/15 text-lime-accent" : "text-ink-secondary hover:text-ink-primary"
              )}
            >
              {isFa ? "۱ پرش" : "1-Hop"}
            </button>
            <button
              type="button"
              onClick={() => setHops(2)}
              className={cn(
                "rounded px-2 py-0.5 transition-colors cursor-pointer",
                hops === 2 ? "bg-lime-accent/15 text-lime-accent" : "text-ink-secondary hover:text-ink-primary"
              )}
            >
              {isFa ? "۲ پرش" : "2-Hop"}
            </button>
          </div>
        )}

        <span className="mx-0.5 h-4 w-px bg-border-subtle" aria-hidden />

        <button
          type="button"
          onClick={() => setShowStructural((v) => !v)}
          title={isFa ? "یال‌های ساختاری AST (واردسازی، فراخوانی، وراثت)" : "Structural AST edges (imports, calls, inheritance)"}
          className={cn(
            "inline-flex items-center gap-1 rounded-md border px-2 py-0.5 transition-colors cursor-pointer",
            showStructural
              ? "border-[#38BDF8]/50 bg-[#38BDF8]/10 text-[#38BDF8]"
              : "border-border-subtle bg-surface-subtle text-ink-muted hover:text-ink-primary"
          )}
        >
          <span className={cn("h-1.5 w-1.5 rounded-full", EDGE_LAYER_DOT.structural, !showStructural && "opacity-30")} />
          <span>AST</span>
          <span className="tabular-nums text-ink-muted">{layerAvailability.structural}</span>
        </button>

        <button
          type="button"
          onClick={() => setShowExplicit((v) => !v)}
          title={isFa ? "پیوندهای صریح (پیوندهای ویکی، ارجاع‌ها، شواهد)" : "Explicit links (wikilinks, references, evidence)"}
          className={cn(
            "inline-flex items-center gap-1 rounded-md border px-2 py-0.5 transition-colors cursor-pointer",
            showExplicit
              ? "border-[#34D399]/50 bg-[#34D399]/10 text-[#34D399]"
              : "border-border-subtle bg-surface-subtle text-ink-muted hover:text-ink-primary"
          )}
        >
          <span className={cn("h-1.5 w-1.5 rounded-full", EDGE_LAYER_DOT.explicit, !showExplicit && "opacity-30")} />
          <span>{isFa ? "صریح" : "Explicit"}</span>
          <span className="tabular-nums text-ink-muted">{layerAvailability.explicit}</span>
        </button>

        <button
          type="button"
          onClick={() => setShowSemantic((v) => !v)}
          title={isFa ? "یال‌های شباهت معنایی (برای کاهش شلوغی، به‌طور پیش‌فرض خاموش)" : "Semantic similarity edges (default off to reduce hairball)"}
          className={cn(
            "inline-flex items-center gap-1 rounded-md border px-2 py-0.5 transition-colors cursor-pointer",
            showSemantic
              ? "border-[#A78BFA]/50 bg-[#A78BFA]/10 text-[#A78BFA]"
              : "border-border-subtle bg-surface-subtle text-ink-muted hover:text-ink-primary"
          )}
        >
          <span className={cn("h-1.5 w-1.5 rounded-full", EDGE_LAYER_DOT.semantic, !showSemantic && "opacity-30")} />
          <span>{isFa ? "معنایی" : "Semantic"}</span>
          <span className="tabular-nums text-ink-muted">{layerAvailability.semantic}</span>
        </button>

        {showSemantic && (
          <select
            value={semanticThreshold}
            onChange={(e) => setSemanticThreshold(Number(e.target.value))}
            aria-label={isFa ? "آستانه شباهت معنایی" : "Semantic similarity threshold"}
            className="h-6 rounded-md border border-[#A78BFA]/40 bg-surface-subtle px-1.5 font-mono text-[10px] text-[#A78BFA] focus:outline-none"
          >
            <option value={0.75}>≥ 0.75</option>
            <option value={0.82}>≥ 0.82</option>
            <option value={0.9}>≥ 0.90</option>
          </select>
        )}

        <span className="mx-0.5 h-4 w-px bg-border-subtle" aria-hidden />

        <button
          type="button"
          onClick={() => setHideReportNoise((v) => !v)}
          title={isFa ? "گزارش‌های نمایه‌سازی، ممیزی‌ها، گزارش‌ها و فایل‌های ساخت را جمع کنید" : "Collapse re-index reports, audits, logs and build artifacts"}
          className={cn(
            "inline-flex items-center gap-1 rounded-md border px-2 py-0.5 transition-colors cursor-pointer",
            hideReportNoise
              ? "border-amber-accent/50 bg-amber-accent/10 text-amber-accent"
              : "border-border-subtle bg-surface-subtle text-ink-muted hover:text-ink-primary"
          )}
        >
          <Wand2 className="h-3 w-3" />
          <span>{isFa ? "پنهان‌کردن گزارش‌ها" : "Hide Reports"}</span>
          {(precisionResult?.filteredNoiseNodeCount ?? 0) > 0 && (
            <span className="tabular-nums text-ink-muted">({precisionResult?.filteredNoiseNodeCount})</span>
          )}
        </button>
      </div>

      {/* Filter Chips Row — clean wrapping with subtle scrollbar */}
      {(showLabelFilters || activeLabels.length > 0) && labelEntries.length > 0 && (
        <div className="flex items-center gap-1.5 overflow-x-auto border-b border-border-subtle bg-surface-subtle px-3 py-1.5">
          <Layers className="h-3.5 w-3.5 shrink-0 text-ink-muted" />
          {labelEntries.map(([lbl, count]) => {
            const active = activeLabels.includes(lbl);
            return (
              <button
                key={lbl}
                type="button"
                onClick={() => toggleLabelChip(lbl)}
                className={cn(
                  "inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2 py-0.5 font-mono text-[10px] tabular-nums transition-colors cursor-pointer",
                  active
                    ? "border-cyan-accent/70 bg-cyan-accent/15 text-cyan-accent"
                    : "border-border-subtle bg-surface text-ink-secondary hover:border-cyan-accent/35 hover:text-ink-primary"
                )}
              >
                <span className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: getLabelColor(lbl) }} />
                <span>{localizeGraphLabel(lbl, isFa)}</span>
                <span className="text-ink-muted">{count}</span>
              </button>
            );
          })}
          {activeLabels.length > 0 && (
            <button
              type="button"
              onClick={() => setActiveLabels([])}
              className="shrink-0 rounded px-1.5 py-0.5 font-mono text-[10px] text-rose-accent hover:bg-rose-accent/10 cursor-pointer"
            >
              {isFa ? "پاک‌کردن" : "Clear"}
            </button>
          )}
        </div>
      )}

      {/* Semantic Status / Error Banner */}
      {banner && (
        <div
          className={cn(
            "flex items-center justify-between gap-2 border-b px-3 py-1.5 font-mono text-[11px]",
            banner.tone === "error"
              ? "border-rose-accent/40 bg-rose-accent/12 text-rose-accent"
              : "border-lime-accent/35 bg-lime-accent/10 text-lime-accent"
          )}
        >
          <span className="min-w-0 flex-1 truncate text-start">
            {banner.message}
            {banner.filePath && <> <span dir="ltr" className="text-start">{banner.filePath}</span></>}
          </span>
          <button
            type="button"
            aria-label={isFa ? "بستن پیام" : "Dismiss message"}
            onClick={() => setBanner(null)}
            className="shrink-0 rounded p-0.5 hover:bg-white/10 cursor-pointer"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {/* Canvas-First Resizable Workspace */}
      <div className="min-h-0 flex-1 overflow-hidden">
        <Group orientation="horizontal" className="flex h-full min-h-0 w-full">
          {showExplorer && (
            <>
              <Panel id="graph-explorer" defaultSize="22%" minSize="16%" maxSize="36%" className="min-w-0">
                <div className="flex h-full min-h-0 flex-col bg-surface-subtle">
                  <div className="border-b border-border-subtle p-2">
                    <div className="relative">
                      <Search className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-ink-muted" />
                      <Input
                        value={searchQuery}
                        onChange={(e) => setSearchQuery(e.target.value)}
                        placeholder={locale === "fa" ? "جستجوی نود..." : "Search nodes..."}
                        className="h-8 border-border-subtle bg-canvas pl-8 font-mono text-xs focus-visible:ring-cyan-accent"
                      />
                    </div>
                  </div>
                  <div ref={listParentRef} className="min-h-0 flex-1 overflow-y-auto p-1.5">
                    <div style={{ height: `${rowVirtualizer.getTotalSize()}px`, position: "relative", width: "100%" }}>
                      {rowVirtualizer.getVirtualItems().map((vRow) => {
                        const node = filteredNodes[vRow.index];
                        if (!node) return null;
                        const isSelected = selectedNode?.id === node.id;
                        return (
                          <button
                            key={node.id}
                            type="button"
                            onClick={() => focusCameraOnNode(node)}
                            style={{
                              position: "absolute",
                              top: 0,
                              left: 0,
                              width: "100%",
                              height: `${vRow.size}px`,
                              transform: `translateY(${vRow.start}px)`,
                            }}
                            className={cn(
                              "flex flex-col justify-center rounded-md px-2 text-start font-mono transition-colors cursor-pointer",
                              isSelected
                                ? "bg-cyan-accent/15 text-cyan-accent"
                                : "hover:bg-white/5"
                            )}
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="flex items-center gap-1.5 truncate text-xs font-medium">
                                <span
                                  className="h-2 w-2 shrink-0 rounded-full"
                                  style={{ backgroundColor: getLabelColor(node.label) }}
                                />
                                <span dir="ltr" className="min-w-0 truncate text-start">{node.name || node.qualified_name}</span>
                              </span>
                              <span className="shrink-0 text-[10px] text-ink-muted tabular-nums">{node.degree}</span>
                            </div>
                            <div dir="ltr" className="truncate text-start text-[10px] text-ink-muted">
                              {localizeGraphLabel(node.label, isFa)} {node.file_path ? `• ${node.file_path}` : ""}
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                </div>
              </Panel>
              <Separator className="w-1 bg-border-subtle/50 transition-colors hover:bg-cyan-accent/60" />
            </>
          )}

          {/* Center: Dominant Sigma v4 WebGL2 Canvas */}
          <Panel id="graph-canvas" defaultSize={showInspector ? "52%" : "78%"} minSize="38%" className="min-w-0">
            <div className="relative h-full min-h-[420px] w-full bg-canvas">
              <div ref={canvasHostRef} className="absolute inset-0 h-full w-full" />
                {renderEngine === "tree2d" && visibleGraphData && (
                  <div className="absolute inset-0 z-20 bg-[#0A0A0C]">
                    <CodebaseTree2D
                      nodes={visibleGraphData.nodes}
                      edges={visibleGraphData.edges}
                      selectedNode={selectedNode}
                      searchQuery={searchQuery}
                      loading={loading}
                      locale={locale}
                      onSelectNode={setSelectedNode}
                    />
                  </div>
                )}

              {loading && (
                <div className="absolute inset-0 flex items-center justify-center bg-canvas/85 font-mono text-xs text-cyan-accent">
                  {isFa ? "محاسبه چیدمان ForceAtlas2 روی پردازنده..." : "Computing ForceAtlas2 layout on CPU (0% GPU load)..."}
                </div>
              )}

              {error && (
                <div className="absolute inset-x-4 top-4 rounded-lg border border-rose-accent/50 bg-surface p-3 font-mono text-xs text-rose-accent">
                  {error}
                </div>
              )}

              {/* Subtle bottom-left interaction hint */}
              <div className="pointer-events-none absolute bottom-3 left-3 hidden rounded-md border border-border-subtle bg-surface/85 px-2.5 py-1 font-mono text-[10px] text-ink-muted sm:block">
                {isFa
                  ? "کلیک: بررسی و ویرایش • دوبارکلیک: همسایگی محلی • کشیدن: جابه‌جایی گره"
                  : "Click: Inspect & Edit • Double-click: Local Ego • Drag: Move node"}
              </div>

              {/* Floating Camera Controls */}
              <div className="absolute bottom-3 right-3 flex items-center gap-1 rounded-lg border border-border-subtle bg-surface/90 p-1">
                <button
                  type="button"
                  aria-label={isFa ? "بزرگ‌نمایی" : "Zoom in"}
                  onClick={() => {
                    const cam = sigmaRef.current?.getCamera();
                    if (cam) cam.animate({ ratio: cam.getState().ratio / 1.4 }, { duration: 150 });
                  }}
                  className="rounded p-1.5 text-ink-secondary hover:bg-cyan-accent/15 hover:text-cyan-accent cursor-pointer"
                >
                  <ZoomIn className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  aria-label={isFa ? "کوچک‌نمایی" : "Zoom out"}
                  onClick={() => {
                    const cam = sigmaRef.current?.getCamera();
                    if (cam) cam.animate({ ratio: cam.getState().ratio * 1.4 }, { duration: 150 });
                  }}
                  className="rounded p-1.5 text-ink-secondary hover:bg-cyan-accent/15 hover:text-cyan-accent cursor-pointer"
                >
                  <ZoomOut className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  aria-label={isFa ? "بازنشانی دوربین" : "Reset camera"}
                  onClick={() =>
                    sigmaRef.current?.getCamera().animate({ x: 0.5, y: 0.5, ratio: 1, angle: 0 }, { duration: 180 })
                  }
                  className="rounded p-1.5 text-ink-secondary hover:bg-cyan-accent/15 hover:text-cyan-accent cursor-pointer"
                >
                  <Maximize2 className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          </Panel>

          {showInspector && (
            <>
              <Separator className="w-1 bg-border-subtle/50 transition-colors hover:bg-cyan-accent/60" />
              <Panel id="graph-inspector" defaultSize="26%" minSize="20%" maxSize="45%" className="min-w-0">
                <div className="flex h-full min-h-0 flex-col bg-surface-subtle">
                  {selectedNode ? (
                    <>
                      <div className="space-y-2 border-b border-border-subtle p-3 font-mono text-xs">
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center gap-1.5">
                              <span
                                className="h-2.5 w-2.5 shrink-0 rounded-full"
                                style={{ backgroundColor: getLabelColor(selectedNode.label) }}
                              />
                              <span dir="ltr" className="min-w-0 truncate text-start font-semibold text-ink-primary">{selectedNode.name}</span>
                            </div>
                            <div dir="ltr" className="mt-0.5 truncate text-start text-[10px] text-ink-muted">
                              {selectedNode.qualified_name}
                            </div>
                          </div>
                          <button
                            type="button"
                            aria-label={isFa ? "بستن بازرس" : "Close inspector"}
                            onClick={() => setShowInspector(false)}
                            className="shrink-0 rounded p-1 text-ink-muted hover:bg-white/10 hover:text-ink-primary cursor-pointer"
                          >
                            <X className="h-3.5 w-3.5" />
                          </button>
                        </div>

                        <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-ink-secondary tabular-nums">
                          <span className="rounded border border-border-subtle bg-surface px-1.5 py-0.5">
                            {localizeGraphLabel(selectedNode.label, isFa)}
                          </span>
                          <span className="rounded border border-border-subtle bg-surface px-1.5 py-0.5">
                            {isFa ? "درجه" : "Deg"}: {selectedNode.degree}
                          </span>
                          {selectedNode.start_line > 0 && (
                            <span className="rounded border border-border-subtle bg-surface px-1.5 py-0.5">
                              L{selectedNode.start_line}–{selectedNode.end_line || selectedNode.start_line}
                            </span>
                          )}
                          <div className="ml-auto flex items-center gap-1">
                            <button
                              type="button"
                              onClick={() => focusLocalNode(selectedNode.id, 1)}
                              title={isFa ? "نمایش همسایگی محلی یک‌پرشی این گره" : "Focus this node as a 1-hop Local Ego graph"}
                              className="inline-flex items-center gap-1 rounded border border-cyan-accent/40 bg-cyan-accent/10 px-2 py-0.5 text-[10px] text-cyan-accent hover:bg-cyan-accent/20 cursor-pointer"
                            >
                              <Crosshair className="h-3 w-3" />
                              <span>{isFa ? "۱ پرش" : "1-Hop"}</span>
                            </button>
                            <button
                              type="button"
                              onClick={() => focusLocalNode(selectedNode.id, 2)}
                              title={isFa ? "نمایش همسایگی محلی دوپرشی این گره" : "Focus this node as a 2-hop Local Ego graph"}
                              className="inline-flex items-center gap-1 rounded border border-lime-accent/40 bg-lime-accent/10 px-2 py-0.5 text-[10px] text-lime-accent hover:bg-lime-accent/20 cursor-pointer"
                            >
                              <Crosshair className="h-3 w-3" />
                              <span>{isFa ? "۲ پرش" : "2-Hop"}</span>
                            </button>
                          </div>
                        </div>

                        {/* Sub-tabs: Source Editor vs Connections */}
                        <div className="grid grid-cols-2 gap-1 rounded-md border border-border-subtle bg-canvas p-0.5">
                          <button
                            type="button"
                            onClick={() => setInspectorTab("source")}
                            className={cn(
                              "inline-flex items-center justify-center gap-1.5 rounded py-1 text-[10px] cursor-pointer",
                              inspectorTab === "source"
                                ? "bg-cyan-accent/15 text-cyan-accent"
                                : "text-ink-muted hover:text-ink-primary"
                            )}
                          >
                            <FileCode2 className="h-3 w-3" />
                            <span>{isFa ? "کد منبع" : "Source"}</span>
                          </button>
                          <button
                            type="button"
                            onClick={() => setInspectorTab("connections")}
                            className={cn(
                              "inline-flex items-center justify-center gap-1.5 rounded py-1 text-[10px] cursor-pointer",
                              inspectorTab === "connections"
                                ? "bg-cyan-accent/15 text-cyan-accent"
                                : "text-ink-muted hover:text-ink-primary"
                            )}
                          >
                            <Link2 className="h-3 w-3" />
                            <span>
                              {isFa ? "پیوندها" : "Links"} ({selectedConnections.incoming.length + selectedConnections.outgoing.length})
                            </span>
                          </button>
                        </div>

                        {inspectorTab === "source" && selectedNode.file_path && (
                          <div className="flex items-center justify-between gap-2 rounded border border-border-subtle bg-canvas px-2 py-1 text-[10px]">
                            <span className="flex min-w-0 items-center gap-1.5 text-lime-accent">
                              <FileCode2 className="h-3 w-3 shrink-0" />
                              <span dir="ltr" className="min-w-0 truncate text-start">{selectedNode.file_path}</span>
                            </span>
                            <div className="flex shrink-0 items-center gap-1">
                              {snippet?.truncated && (
                                <button
                                  type="button"
                                  onClick={() => void loadNodeSnippet(selectedNode, true)}
                                  className="rounded border border-border-subtle px-1.5 py-0.5 text-[10px] text-amber-accent hover:bg-white/5 cursor-pointer"
                                >
                                  {isFa ? "کامل" : "Full"}
                                </button>
                              )}
                              {snippet?.editable && (
                                <button
                                  type="button"
                                  disabled={!isDirty || saving}
                                  onClick={() => void handleSaveEdit()}
                                  className={cn(
                                    "inline-flex items-center gap-1 rounded px-2 py-0.5 text-[10px] font-semibold cursor-pointer",
                                    isDirty
                                      ? "bg-lime-accent text-black hover:opacity-90"
                                      : "bg-white/5 text-ink-muted cursor-not-allowed"
                                  )}
                                >
                                  <Save className="h-3 w-3" />
                                  <span>{saving ? "..." : isFa ? "ذخیره" : "Save"}</span>
                                </button>
                              )}
                            </div>
                          </div>
                        )}
                      </div>

                      {inspectorTab === "source" ? (
                        <div className="flex min-h-0 flex-1 flex-col p-2.5">
                          {snippetLoading ? (
                            <div className="flex flex-1 items-center justify-center font-mono text-xs text-ink-muted">
                              {isFa ? "بارگذاری کد منبع..." : "Loading live source..."}
                            </div>
                          ) : snippet ? (
                            <textarea
                              dir="ltr"
                              spellCheck={false}
                              value={editorContent}
                              readOnly={!snippet.editable}
                              onKeyDown={(e) => {
                                if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
                                  e.preventDefault();
                                  void handleSaveEdit();
                                }
                              }}
                              onChange={(e) => {
                                setEditorContent(e.target.value);
                                setIsDirty(true);
                              }}
                              className="h-full min-h-[240px] w-full flex-1 resize-none rounded-lg border border-border-subtle bg-canvas p-3 font-mono text-[11px] leading-5 text-ink-primary focus:border-cyan-accent/60 focus:outline-none"
                            />
                          ) : (
                            <div className="flex flex-1 flex-col items-center justify-center gap-2 text-center font-mono text-xs text-ink-muted">
                              <GitBranch className="h-5 w-5 text-ink-muted" />
                              <p>{isFa ? "برای این گره ساختاری فایل منبع مستقیمی وجود ندارد." : "No direct source file for this structural node."}</p>
                            </div>
                          )}
                        </div>
                      ) : (
                        <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3 font-mono text-xs">
                          <div>
                            <div className="mb-1.5 flex items-center gap-1.5 text-[10px] uppercase tracking-wider text-ink-muted tabular-nums">
                              <ArrowDownLeft className="h-3.5 w-3.5 text-cyan-accent" />
                              <span>{isFa ? "ورودی" : "Incoming"} ({selectedConnections.incoming.length})</span>
                            </div>
                            {selectedConnections.incoming.length === 0 ? (
                              <div className="rounded border border-border-subtle bg-canvas px-2.5 py-2 text-[11px] text-ink-muted">
                                {isFa ? "در نمای فعلی یال ورودی وجود ندارد." : "No incoming edges in current view."}
                              </div>
                            ) : (
                              <div className="space-y-1">
                                {selectedConnections.incoming.map((link, idx) => (
                                  <div
                                    key={`in-${link.node.id}-${link.edgeType}-${idx}`}
                                    role="button"
                                    tabIndex={0}
                                    onClick={() => focusCameraOnNode(link.node)}
                                    onKeyDown={(e) => {
                                      if (e.key === "Enter" || e.key === " ") {
                                        e.preventDefault();
                                        focusCameraOnNode(link.node);
                                      }
                                    }}
                                    className="flex w-full items-center justify-between gap-2 rounded border border-border-subtle bg-canvas px-2 py-1.5 text-start hover:border-cyan-accent/50 cursor-pointer"
                                  >
                                    <span className="flex min-w-0 items-center gap-1.5">
                                      <span
                                        className="h-2 w-2 shrink-0 rounded-full"
                                        style={{ backgroundColor: getLabelColor(link.node.label) }}
                                      />
                                      <span dir="ltr" className="min-w-0 truncate text-start text-[11px] text-ink-primary">{link.node.name}</span>
                                    </span>
                                    <span className="flex shrink-0 items-center gap-1">
                                      <span
                                        className={cn(
                                          "rounded border px-1.5 py-0.5 text-[9px] capitalize",
                                          EDGE_LAYER_BADGE[link.edgeLayer]
                                        )}
                                      >
                                        {localizeGraphLabel(link.edgeLayer, isFa)}
                                      </span>
                                      <span dir="ltr" className="rounded bg-cyan-accent/15 px-1.5 py-0.5 text-start text-[9px] text-cyan-accent">
                                        {link.edgeType}
                                      </span>
                                      <button
                                        type="button"
                                        title={isFa ? "نمایش همسایگی محلی این گره" : "Focus this neighbor as a Local Ego graph"}
                                        onClick={(e) => {
                                          e.stopPropagation();
                                          focusLocalNode(link.node.id, hops);
                                        }}
                                        className="rounded p-0.5 text-ink-muted hover:bg-cyan-accent/15 hover:text-cyan-accent cursor-pointer"
                                      >
                                        <Crosshair className="h-3 w-3" />
                                      </button>
                                    </span>
                                  </div>
                                ))}
                              </div>
                            )}
                          </div>

                          <div>
                            <div className="mb-1.5 flex items-center gap-1.5 text-[10px] uppercase tracking-wider text-ink-muted tabular-nums">
                              <ArrowUpRight className="h-3.5 w-3.5 text-lime-accent" />
                              <span>{isFa ? "خروجی" : "Outgoing"} ({selectedConnections.outgoing.length})</span>
                            </div>
                            {selectedConnections.outgoing.length === 0 ? (
                              <div className="rounded border border-border-subtle bg-canvas px-2.5 py-2 text-[11px] text-ink-muted">
                                {isFa ? "در نمای فعلی یال خروجی وجود ندارد." : "No outgoing edges in current view."}
                              </div>
                            ) : (
                              <div className="space-y-1">
                                {selectedConnections.outgoing.map((link, idx) => (
                                  <div
                                    key={`out-${link.node.id}-${link.edgeType}-${idx}`}
                                    role="button"
                                    tabIndex={0}
                                    onClick={() => focusCameraOnNode(link.node)}
                                    onKeyDown={(e) => {
                                      if (e.key === "Enter" || e.key === " ") {
                                        e.preventDefault();
                                        focusCameraOnNode(link.node);
                                      }
                                    }}
                                    className="flex w-full items-center justify-between gap-2 rounded border border-border-subtle bg-canvas px-2 py-1.5 text-start hover:border-lime-accent/50 cursor-pointer"
                                  >
                                    <span className="flex min-w-0 items-center gap-1.5">
                                      <span
                                        className="h-2 w-2 shrink-0 rounded-full"
                                        style={{ backgroundColor: getLabelColor(link.node.label) }}
                                      />
                                      <span dir="ltr" className="min-w-0 truncate text-start text-[11px] text-ink-primary">{link.node.name}</span>
                                    </span>
                                    <span className="flex shrink-0 items-center gap-1">
                                      <span
                                        className={cn(
                                          "rounded border px-1.5 py-0.5 text-[9px] capitalize",
                                          EDGE_LAYER_BADGE[link.edgeLayer]
                                        )}
                                      >
                                        {localizeGraphLabel(link.edgeLayer, isFa)}
                                      </span>
                                      <span dir="ltr" className="rounded bg-lime-accent/15 px-1.5 py-0.5 text-start text-[9px] text-lime-accent">
                                        {link.edgeType}
                                      </span>
                                      <button
                                        type="button"
                                        title={isFa ? "نمایش همسایگی محلی این گره" : "Focus this neighbor as a Local Ego graph"}
                                        onClick={(e) => {
                                          e.stopPropagation();
                                          focusLocalNode(link.node.id, hops);
                                        }}
                                        className="rounded p-0.5 text-ink-muted hover:bg-lime-accent/15 hover:text-lime-accent cursor-pointer"
                                      >
                                        <Crosshair className="h-3 w-3" />
                                      </button>
                                    </span>
                                  </div>
                                ))}
                              </div>
                            )}
                          </div>
                        </div>
                      )}
                    </>
                  ) : (
                    <div className="flex flex-1 flex-col items-center justify-center gap-2 p-6 text-center font-mono text-xs text-ink-muted">
                      <Network className="h-7 w-7 text-cyan-accent/70" />
                      <p className="text-ink-primary">{isFa ? "یک گره از بوم انتخاب کنید" : "Select any node on the canvas"}</p>
                      <p className="text-[11px]">
                        {isFa ? "پیوندهای ورودی و خروجی را بررسی یا کد منبع زنده را ویرایش کنید." : "Inspect incoming/outgoing links or edit live workspace source."}
                      </p>
                    </div>
                  )}
                </div>
              </Panel>
            </>
          )}
        </Group>
      </div>
    </div>
  );
}
