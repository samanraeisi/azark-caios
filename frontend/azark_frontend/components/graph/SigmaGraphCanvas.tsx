"use client";

import { useEffect, useRef, useState } from "react";
import Graph from "graphology";
import Sigma, { DEFAULT_STYLES } from "sigma";
import type {
  CodebaseGraphNode,
  CodebaseGraphResponse,
} from "@/services/codebaseGraphApi";
import { getDomainColorSlot } from "@/components/graph/codeSynapseHelpers";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";

interface SigmaNodeAttributes {
  label: string;
  color: string;
  labelColor: string;
  backdropColor: string;
  backdropShadowColor: string;
  filePath: string;
  nodeType: string;
  domain: string;
  domainSlot: number;
  degree: number;
  size: number;
  x: number;
  y: number;
  isRepresentative: boolean;
  isBuiltin: boolean;
}

interface SigmaEdgeAttributes {
  label: string;
  edgeType: string;
}

interface LayoutNode extends CodebaseGraphNode {
  x: number;
  y: number;
  domain: string;
}

interface ThemeColors {
  isDark: boolean;
  canvas: string;
  surface: string;
  primary: string;
  incoming: string;
  outgoing: string;
  mutual: string;
  warning: string;
  borderStrong: string;
  borderSubtle: string;
  text: string;
  textSecondary: string;
  textMuted: string;
  edgeRest: string;
  edgeDim: string;
  nodeDim: string;
  domainPalette: string[];
}

interface FocusIndex {
  focusId: string | null;
  incoming: Set<string>;
  outgoing: Set<string>;
  mutual: Set<string>;
}

const EMPTY_FOCUS_INDEX: FocusIndex = {
  focusId: null,
  incoming: new Set<string>(),
  outgoing: new Set<string>(),
  mutual: new Set<string>(),
};

function parseHexColor(color: string): [number, number, number] | null {
  const clean = color.trim().replace(/^#/, "");
  if (clean.length === 3) {
    const r = Number.parseInt(clean[0] + clean[0], 16);
    const g = Number.parseInt(clean[1] + clean[1], 16);
    const b = Number.parseInt(clean[2] + clean[2], 16);
    if (Number.isFinite(r) && Number.isFinite(g) && Number.isFinite(b)) return [r, g, b];
  }
  if (clean.length === 6) {
    const r = Number.parseInt(clean.slice(0, 2), 16);
    const g = Number.parseInt(clean.slice(2, 4), 16);
    const b = Number.parseInt(clean.slice(4, 6), 16);
    if (Number.isFinite(r) && Number.isFinite(g) && Number.isFinite(b)) return [r, g, b];
  }
  return null;
}

function toHexByte(value: number): string {
  return Math.max(0, Math.min(255, Math.round(value))).toString(16).padStart(2, "0");
}

/**
 * Blend two hex colors linearly so resting graph layers stay restrained and
 * harmonious with the active AZARK Jade light or dark canvas.
 */
function mixHexColors(colorA: string, colorB: string, weightB: number): string {
  const a = parseHexColor(colorA);
  const b = parseHexColor(colorB);
  if (!a || !b) return colorB;
  const t = Math.max(0, Math.min(1, weightB));
  const r = a[0] + (b[0] - a[0]) * t;
  const g = a[1] + (b[1] - a[1]) * t;
  const bl = a[2] + (b[2] - a[2]) * t;
  return `#${toHexByte(r)}${toHexByte(g)}${toHexByte(bl)}`;
}

function readThemeColors(): ThemeColors {
  const root = document.documentElement;
  const styles = getComputedStyle(root);
  const isDark = root.classList.contains("dark");
  const token = (name: string, fallback: string) =>
    styles.getPropertyValue(name).trim() || fallback;

  const canvas = token("--bg-canvas", isDark ? "#101513" : "#f5f8f6");
  const surface = token("--bg-surface", isDark ? "#17211d" : "#ffffff");
  const primary = token("--accent-primary", isDark ? "#20bfa9" : "#076e61");
  const incoming = token("--chart-2", isDark ? "#38bdf8" : "#0284c7");
  const mutual = token("--accent-secondary", isDark ? "#a78bfa" : "#6d28d9");
  const warning = token("--accent-warning", isDark ? "#f59e0b" : "#924e00");
  const borderStrong = token("--border-strong", isDark ? "#5c7567" : "#708277");
  const borderSubtle = token("--border-subtle", isDark ? "#2a3931" : "#c2d0c7");
  const text = token("--text-primary", isDark ? "#edf5f0" : "#14221b");
  const textSecondary = token("--text-secondary", isDark ? "#b7c8be" : "#405248");
  const textMuted = token("--text-muted", isDark ? "#94aa9e" : "#4f6257");

  const nodeStrength = isDark ? 0.72 : 0.78;
  const domainPalette = [
    mixHexColors(canvas, primary, nodeStrength),
    mixHexColors(canvas, incoming, isDark ? 0.68 : 0.72),
    mixHexColors(canvas, mixHexColors(primary, textSecondary, 0.36), isDark ? 0.72 : 0.76),
    mixHexColors(canvas, mutual, isDark ? 0.62 : 0.66),
    mixHexColors(canvas, mixHexColors(warning, primary, 0.48), isDark ? 0.68 : 0.72),
    mixHexColors(canvas, mixHexColors(textMuted, primary, 0.42), isDark ? 0.74 : 0.76),
  ];

  return {
    isDark,
    canvas,
    surface,
    primary,
    incoming,
    outgoing: primary,
    mutual,
    warning,
    borderStrong,
    borderSubtle,
    text,
    textSecondary,
    textMuted,
    edgeRest: mixHexColors(canvas, borderStrong, isDark ? 0.56 : 0.62),
    edgeDim: mixHexColors(canvas, borderSubtle, isDark ? 0.5 : 0.55),
    nodeDim: mixHexColors(canvas, borderSubtle, isDark ? 0.55 : 0.62),
    domainPalette,
  };
}

function isBuiltinPath(filePath: string): boolean {
  return /(?:^|\/)(?:node_modules|\.venv|vendor|dist|build)(?:\/|$)/i.test(filePath);
}

function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    window.matchMedia?.("(prefers-reduced-motion: reduce)").matches
  );
}

function computeFocusIndex(
  graph: Graph<SigmaNodeAttributes, SigmaEdgeAttributes> | null,
  focusId: string | null
): FocusIndex {
  if (!graph || !focusId || !graph.hasNode(focusId)) return EMPTY_FOCUS_INDEX;
  const incoming = new Set<string>();
  const outgoing = new Set<string>();
  const mutual = new Set<string>();

  graph.forEachInNeighbor(focusId, (neighbor) => {
    incoming.add(neighbor);
  });
  graph.forEachOutNeighbor(focusId, (neighbor) => {
    if (incoming.has(neighbor)) {
      incoming.delete(neighbor);
      mutual.add(neighbor);
    } else {
      outgoing.add(neighbor);
    }
  });

  return { focusId, incoming, outgoing, mutual };
}

export default function SigmaGraphCanvas({
  data,
  selectedNode,
  onSelectNode,
  onClearSelection,
  visibleNodeTypes,
  visibleEdgeTypes,
  showLabels,
  showBuiltins,
  layoutVersion,
}: {
  data: CodebaseGraphResponse;
  selectedNode: CodebaseGraphNode | null;
  onSelectNode: (node: CodebaseGraphNode) => void;
  onClearSelection?: () => void;
  visibleNodeTypes: string[];
  visibleEdgeTypes: string[];
  showLabels: boolean;
  showBuiltins: boolean;
  layoutVersion: number;
}) {
  const { locale, isRtl } = useAzarkLocale();
  const isFa = locale === "fa";
  const containerRef = useRef<HTMLDivElement | null>(null);
  const rendererRef = useRef<Sigma<SigmaNodeAttributes, SigmaEdgeAttributes> | null>(null);
  const graphRef = useRef<Graph<SigmaNodeAttributes, SigmaEdgeAttributes> | null>(null);
  const nodeLookupRef = useRef(new Map<string, CodebaseGraphNode>());
  const hoveredNodeRef = useRef<string | null>(null);
  const focusIndexRef = useRef<FocusIndex>(EMPTY_FOCUS_INDEX);
  const onSelectNodeRef = useRef(onSelectNode);
  const onClearSelectionRef = useRef(onClearSelection);
  const isRtlRef = useRef(isRtl);
  const prevSelectedIdRef = useRef<string | null>(null);
  const filtersRef = useRef({
    selectedNodeId: selectedNode ? String(selectedNode.id) : null,
    visibleNodeTypes: new Set(visibleNodeTypes),
    visibleEdgeTypes: new Set(visibleEdgeTypes),
    showLabels,
    showBuiltins,
  });
  const themeColorsRef = useRef<ThemeColors | null>(null);
  const [canvasError, setCanvasError] = useState<string | null>(null);
  const [isReady, setIsReady] = useState(false);

  useEffect(() => {
    onSelectNodeRef.current = onSelectNode;
    onClearSelectionRef.current = onClearSelection;
    isRtlRef.current = isRtl;
    const nextSelectedId = selectedNode ? String(selectedNode.id) : null;
    filtersRef.current = {
      selectedNodeId: nextSelectedId,
      visibleNodeTypes: new Set(visibleNodeTypes),
      visibleEdgeTypes: new Set(visibleEdgeTypes),
      showLabels,
      showBuiltins,
    };

    const graph = graphRef.current;
    const renderer = rendererRef.current;
    const activeFocus = hoveredNodeRef.current || nextSelectedId;
    focusIndexRef.current = computeFocusIndex(graph, activeFocus);
    renderer?.refresh({ skipIndexation: true });

    if (renderer && graph && prevSelectedIdRef.current !== nextSelectedId) {
      const reduced = prefersReducedMotion();
      const camera = renderer.getCamera();
      if (nextSelectedId && graph.hasNode(nextSelectedId)) {
        const display = renderer.getNodeDisplayData(nextSelectedId);
        if (display) {
          const targetRatio = camera.getBoundedRatio(Math.min(camera.ratio, 0.56));
          // Slightly shift camera toward the slide-over drawer side so the focused node sits centered in the open viewport.
          const offsetX = isRtlRef.current ? -0.055 * targetRatio : 0.055 * targetRatio;
          void camera.animate(
            { x: display.x + offsetX, y: display.y, ratio: targetRatio },
            { duration: reduced ? 0 : 420, easing: "cubicOut" }
          );
        }
      } else if (prevSelectedIdRef.current && !nextSelectedId) {
        void camera.reset({ duration: reduced ? 0 : 380, easing: "cubicInOut" });
      }
      prevSelectedIdRef.current = nextSelectedId;
    }
  }, [
    isRtl,
    onClearSelection,
    onSelectNode,
    selectedNode,
    showBuiltins,
    showLabels,
    visibleEdgeTypes,
    visibleNodeTypes,
  ]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    let worker: Worker | null = null;
    let resizeObserver: ResizeObserver | null = null;
    let renderer: Sigma<SigmaNodeAttributes, SigmaEdgeAttributes> | null = null;
    let graph: Graph<SigmaNodeAttributes, SigmaEdgeAttributes> | null = null;
    let themeObserver: MutationObserver | null = null;
    let errorTimer: ReturnType<typeof setTimeout> | null = null;
    let disposed = false;

    const dispose = () => {
      disposed = true;
      worker?.terminate();
      resizeObserver?.disconnect();
      themeObserver?.disconnect();
      if (errorTimer) clearTimeout(errorTimer);
      try {
        renderer?.getCamera().cancelAnimation();
      } catch {
        // Ignore cancellation errors during teardown.
      }
      const contexts = Array.from(container.querySelectorAll("canvas")).flatMap((canvas) => {
        const context = canvas.getContext("webgl2") || canvas.getContext("webgl");
        return context ? [context] : [];
      });
      try {
        renderer?.kill();
      } catch (error) {
        console.error("[CodeSynapse] Sigma teardown failed.", error);
      } finally {
        for (const context of contexts) {
          try {
            context.getExtension("WEBGL_lose_context")?.loseContext();
          } catch (error) {
            console.error("[CodeSynapse] WebGL context release failed.", error);
          }
        }
        graph?.clear();
        rendererRef.current = null;
        graphRef.current = null;
        nodeLookupRef.current.clear();
        hoveredNodeRef.current = null;
        focusIndexRef.current = EMPTY_FOCUS_INDEX;
      }
    };

    try {
      themeColorsRef.current = readThemeColors();
      worker = new Worker(new URL("./codeSynapseLayout.worker.ts", import.meta.url), {
        type: "module",
      });

      worker.onerror = (event) => {
        if (!disposed) {
          setCanvasError(event.message || "Unable to prepare the WebGL layout.");
          dispose();
        }
      };

      worker.onmessage = (event: MessageEvent<LayoutNode[]>) => {
        if (disposed) return;
        setCanvasError(null);
        try {
          const degreeById = new Map<string, number>();
          for (const node of data.nodes) {
            degreeById.set(String(node.id), node.degree);
          }

          const positions = new Map(event.data.map((node) => [String(node.id), node]));
          // Select exactly one highest-degree representative per domain so cluster labels stay architectural and uncrowded.
          const domainTopNode = new Map<string, { id: string; degree: number }>();
          for (const node of event.data) {
            const key = String(node.id);
            const degree = degreeById.get(key) ?? 0;
            const currentTop = domainTopNode.get(node.domain);
            if (!currentTop || degree > currentTop.degree) {
              domainTopNode.set(node.domain, { id: key, degree });
            }
          }
          const representatives = new Set(
            [...domainTopNode.values()].map((entry) => entry.id)
          );

          graph = new Graph<SigmaNodeAttributes, SigmaEdgeAttributes>({
            type: "directed",
            multi: false,
            allowSelfLoops: false,
          });
          const colors = themeColorsRef.current ?? readThemeColors();
          for (const node of data.nodes) {
            const key = String(node.id);
            const layout = positions.get(key);
            if (!layout) continue;
            const domainSlot = getDomainColorSlot(layout.domain);
            const isRep = representatives.has(key);
            const baseSize = Math.min(6.4, Math.max(1.6, 1.55 + Math.log2(node.degree + 1) * 0.92));
            graph.addNode(key, {
              label: node.name || node.qualified_name || key,
              color: colors.domainPalette[domainSlot] ?? colors.primary,
              labelColor: colors.text,
              backdropColor: colors.canvas,
              backdropShadowColor: colors.canvas,
              filePath: node.file_path,
              nodeType: node.label,
              domain: layout.domain,
              domainSlot,
              degree: node.degree,
              size: isRep ? Math.max(baseSize + 1.3, 4.4) : baseSize,
              x: layout.x,
              y: layout.y,
              isRepresentative: isRep,
              isBuiltin: isBuiltinPath(node.file_path),
            });
            nodeLookupRef.current.set(key, node);
          }

          for (const edge of data.edges) {
            const source = String(edge.source);
            const target = String(edge.target);
            if (graph.hasNode(source) && graph.hasNode(target) && !graph.hasEdge(source, target)) {
              graph.addEdge(source, target, { label: edge.type, edgeType: edge.type });
            }
          }

          focusIndexRef.current = computeFocusIndex(graph, filtersRef.current.selectedNodeId);

          renderer = new Sigma(graph, container, {
            settings: {
              renderLabels: true,
              hideEdgesOnMove: graph.size > 6000,
              hideLabelsOnMove: true,
              labelDensity: 0.08,
              labelGridCellSize: 112,
              labelRenderedSizeThreshold: 6,
              stagePadding: 52,
              minCameraRatio: 0.08,
              maxCameraRatio: 2.2,
              minEdgeThickness: 0.45,
            },
            styles: {
              nodes: {
                ...DEFAULT_STYLES.nodes,
                color: { attribute: "color" },
                labelColor: { attribute: "labelColor" },
                backdropColor: { attribute: "backdropColor" },
                backdropShadowColor: { attribute: "backdropShadowColor" },
                backdropShadowBlur: 0,
              },
              edges: {
                ...DEFAULT_STYLES.edges,
                color: { attribute: "color" },
              },
            },
            nodeReducer: (key, _displayData, attributes) => {
              const filters = filtersRef.current;
              if (!filters.visibleNodeTypes.has(attributes.nodeType)) return { visibility: "hidden" };
              if (!filters.showBuiltins && attributes.isBuiltin) return { visibility: "hidden" };

              const activeColors = themeColorsRef.current ?? colors;
              const focusIndex = focusIndexRef.current;
              const focusId = focusIndex.focusId;

              if (focusId) {
                if (key === focusId) {
                  return {
                    color: activeColors.primary,
                    size: Math.max(attributes.size * 1.5, 7.5),
                    opacity: 1,
                    zIndex: 4,
                    depth: "topNodes",
                    label: attributes.label,
                    labelColor: activeColors.text,
                    labelVisibility: "visible",
                    backdropVisibility: "visible",
                    backdropColor: activeColors.surface,
                    backdropBorderColor: activeColors.primary,
                    backdropBorderWidth: 1.5,
                    backdropShadowBlur: 0,
                    backdropPadding: 5,
                    backdropCornerRadius: 4,
                  };
                }
                if (focusIndex.mutual.has(key)) {
                  return {
                    color: activeColors.mutual,
                    size: Math.max(attributes.size * 1.28, 5.2),
                    opacity: 1,
                    zIndex: 3,
                    depth: "topNodes",
                    label: filters.showLabels ? attributes.label : "",
                    labelColor: activeColors.text,
                    labelVisibility: filters.showLabels ? "visible" : "hidden",
                    backdropVisibility: filters.showLabels ? "visible" : "hidden",
                    backdropColor: activeColors.surface,
                    backdropBorderColor: activeColors.mutual,
                    backdropBorderWidth: 1,
                    backdropShadowBlur: 0,
                    backdropPadding: 3,
                    backdropCornerRadius: 3,
                  };
                }
                if (focusIndex.incoming.has(key)) {
                  return {
                    color: activeColors.incoming,
                    size: Math.max(attributes.size * 1.22, 4.8),
                    opacity: 1,
                    zIndex: 3,
                    depth: "topNodes",
                    label: filters.showLabels ? attributes.label : "",
                    labelColor: activeColors.text,
                    labelVisibility: filters.showLabels ? "visible" : "hidden",
                    backdropVisibility: filters.showLabels ? "visible" : "hidden",
                    backdropColor: activeColors.surface,
                    backdropBorderColor: activeColors.incoming,
                    backdropBorderWidth: 1,
                    backdropShadowBlur: 0,
                    backdropPadding: 3,
                    backdropCornerRadius: 3,
                  };
                }
                if (focusIndex.outgoing.has(key)) {
                  return {
                    color: activeColors.outgoing,
                    size: Math.max(attributes.size * 1.22, 4.8),
                    opacity: 1,
                    zIndex: 3,
                    depth: "topNodes",
                    label: filters.showLabels ? attributes.label : "",
                    labelColor: activeColors.text,
                    labelVisibility: filters.showLabels ? "visible" : "hidden",
                    backdropVisibility: filters.showLabels ? "visible" : "hidden",
                    backdropColor: activeColors.surface,
                    backdropBorderColor: activeColors.outgoing,
                    backdropBorderWidth: 1,
                    backdropShadowBlur: 0,
                    backdropPadding: 3,
                    backdropCornerRadius: 3,
                  };
                }
                // Lateral inhibition: cleanly recede non-neighbor nodes so active synapses pop unmistakably.
                return {
                  color: activeColors.nodeDim,
                  size: Math.max(1.2, attributes.size * 0.72),
                  opacity: activeColors.isDark ? 0.14 : 0.18,
                  zIndex: 0,
                  depth: "nodes",
                  label: "",
                  labelVisibility: "hidden",
                  backdropVisibility: "hidden",
                };
              }

              const zoom = renderer?.getCamera().getState().ratio ?? 1;
              let label = "";
              let labelVisibility: "auto" | "visible" | "hidden" = "hidden";
              if (filters.showLabels) {
                if (attributes.isRepresentative && zoom >= 0.45) {
                  label = attributes.domain;
                  labelVisibility = zoom > 0.75 ? "visible" : "auto";
                } else if (zoom < 0.45) {
                  label = attributes.label;
                  labelVisibility = "auto";
                }
              }

              return {
                color: activeColors.domainPalette[attributes.domainSlot] ?? activeColors.primary,
                size: attributes.size,
                opacity: attributes.isRepresentative ? 1 : activeColors.isDark ? 0.86 : 0.9,
                zIndex: attributes.isRepresentative ? 2 : 1,
                depth: "nodes",
                label,
                labelColor: attributes.isRepresentative ? activeColors.text : activeColors.textSecondary,
                labelVisibility,
                backdropVisibility: attributes.isRepresentative && label ? "visible" : "hidden",
                backdropColor: activeColors.canvas,
                backdropBorderColor: activeColors.borderSubtle,
                backdropBorderWidth: attributes.isRepresentative ? 1 : 0,
                backdropShadowBlur: 0,
                backdropPadding: 4,
                backdropCornerRadius: 3,
              };
            },
            edgeReducer: (edgeKey, _displayData, attributes) => {
              const activeColors = themeColorsRef.current ?? colors;
              if (!filtersRef.current.visibleEdgeTypes.has(attributes.edgeType)) {
                return { visibility: "hidden" };
              }
              const focusIndex = focusIndexRef.current;
              const focusId = focusIndex.focusId;
              if (focusId && graph?.hasNode(focusId)) {
                const [source, target] = graph.extremities(edgeKey);
                if (source === focusId && focusIndex.mutual.has(target)) {
                  return {
                    color: activeColors.mutual,
                    size: 1.7,
                    opacity: 0.94,
                    zIndex: 2,
                    depth: "topEdges",
                  };
                }
                if (target === focusId && focusIndex.mutual.has(source)) {
                  return {
                    color: activeColors.mutual,
                    size: 1.7,
                    opacity: 0.94,
                    zIndex: 2,
                    depth: "topEdges",
                  };
                }
                if (target === focusId) {
                  // Incoming caller -> focused node.
                  return {
                    color: activeColors.incoming,
                    size: 1.7,
                    opacity: 0.94,
                    zIndex: 2,
                    depth: "topEdges",
                  };
                }
                if (source === focusId) {
                  // Focused node -> outgoing dependency.
                  return {
                    color: activeColors.outgoing,
                    size: 1.7,
                    opacity: 0.94,
                    zIndex: 2,
                    depth: "topEdges",
                  };
                }
                return {
                  color: activeColors.edgeDim,
                  size: 0.35,
                  opacity: activeColors.isDark ? 0.035 : 0.05,
                  zIndex: 0,
                  depth: "edges",
                };
              }
              return {
                color: activeColors.edgeRest,
                size: 0.45,
                opacity: activeColors.isDark ? 0.16 : 0.22,
                zIndex: 0,
                depth: "edges",
              };
            },
          });

          renderer.on("clickNode", ({ node }) => {
            const selected = nodeLookupRef.current.get(node);
            if (selected) onSelectNodeRef.current(selected);
          });
          renderer.on("clickStage", () => {
            if (filtersRef.current.selectedNodeId && onClearSelectionRef.current) {
              onClearSelectionRef.current();
            }
          });
          renderer.on("enterNode", ({ node }) => {
            hoveredNodeRef.current = node;
            focusIndexRef.current = computeFocusIndex(graph, node);
            renderer?.refresh({ skipIndexation: true });
          });
          renderer.on("leaveNode", () => {
            hoveredNodeRef.current = null;
            focusIndexRef.current = computeFocusIndex(graph, filtersRef.current.selectedNodeId);
            renderer?.refresh({ skipIndexation: true });
          });

          rendererRef.current = renderer;
          graphRef.current = graph;
          prevSelectedIdRef.current = filtersRef.current.selectedNodeId;
          setIsReady(true);

          if (typeof ResizeObserver !== "undefined") {
            resizeObserver = new ResizeObserver(() => renderer?.resize());
            resizeObserver.observe(container);
          }

          themeObserver = new MutationObserver(() => {
            themeColorsRef.current = readThemeColors();
            renderer?.refresh({ skipIndexation: true });
          });
          themeObserver.observe(document.documentElement, {
            attributes: true,
            attributeFilter: ["class", "style", "data-theme"],
          });
        } catch (error) {
          if (!disposed) {
            setCanvasError(error instanceof Error ? error.message : "Unable to initialize the WebGL graph.");
            dispose();
          }
        }
      };

      worker.postMessage({
        nodes: data.nodes.map(({ id, file_path }) => ({ id, file_path })),
      });
    } catch (error) {
      const message = error instanceof Error ? error.message : "Unable to initialize the WebGL graph.";
      errorTimer = setTimeout(() => {
        if (!disposed) setCanvasError(message);
      }, 0);
    }

    return dispose;
  }, [data, layoutVersion]);

  return (
    <div
      ref={containerRef}
      className="relative h-full min-h-0 min-w-0 flex-1 bg-canvas transition-opacity duration-200"
      style={{ opacity: isReady || canvasError ? 1 : 0.92 }}
    >
      {selectedNode && isReady && !canvasError && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute bottom-3 start-3 z-10 flex items-center gap-3 rounded-md border border-border-subtle bg-popover px-2.5 py-1.5 font-mono text-[10px] text-foreground shadow-sm"
        >
          <span className="flex items-center gap-1.5">
            <span className="size-2 rounded-full bg-[var(--chart-2)]" />
            <span>{isFa ? "ورودی" : "Incoming"}</span>
          </span>
          <span className="flex items-center gap-1.5">
            <span className="size-2 rounded-full bg-primary" />
            <span>{isFa ? "خروجی" : "Outgoing"}</span>
          </span>
          <span className="flex items-center gap-1.5">
            <span className="size-2 rounded-full bg-[var(--accent-secondary)]" />
            <span>{isFa ? "دوطرفه" : "Mutual"}</span>
          </span>
        </div>
      )}
      {canvasError && (
        <div
          role="alert"
          className="absolute inset-x-3 top-3 z-10 rounded-md border border-destructive/40 bg-popover px-3 py-2 text-sm text-foreground shadow-sm"
        >
          {canvasError}
        </div>
      )}
    </div>
  );
}
