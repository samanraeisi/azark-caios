"use client";

import { useEffect, useRef, useState } from "react";
import Graph from "graphology";
import Sigma, { DEFAULT_STYLES } from "sigma";
import type {
  CodebaseGraphNode,
  CodebaseGraphResponse,
} from "@/services/codebaseGraphApi";

interface SigmaNodeAttributes {
  label: string;
  color: string;
  labelColor: string;
  backdropColor: string;
  backdropShadowColor: string;
  filePath: string;
  nodeType: string;
  domain: string;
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
  primary: string;
  secondary: string;
  border: string;
  text: string;
  surface: string;
}

function readThemeColors(): ThemeColors {
  const styles = getComputedStyle(document.documentElement);
  const token = (name: string, fallback: string) =>
    styles.getPropertyValue(name).trim() || fallback;
  const primary = token("--accent-primary", "currentColor");
  return {
    primary,
    secondary: token("--accent-secondary", primary),
    border: token("--border-strong", primary),
    text: token("--text-primary", primary),
    surface: token("--bg-surface", primary),
  };
}

function isBuiltinPath(filePath: string): boolean {
  return /(?:^|\/)(?:node_modules|\.venv|vendor|dist|build)(?:\/|$)/i.test(filePath);
}

export default function SigmaGraphCanvas({
  data,
  selectedNode,
  onSelectNode,
  visibleNodeTypes,
  visibleEdgeTypes,
  showLabels,
  showBuiltins,
  layoutVersion,
}: {
  data: CodebaseGraphResponse;
  selectedNode: CodebaseGraphNode | null;
  onSelectNode: (node: CodebaseGraphNode) => void;
  visibleNodeTypes: string[];
  visibleEdgeTypes: string[];
  showLabels: boolean;
  showBuiltins: boolean;
  layoutVersion: number;
}) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const rendererRef = useRef<Sigma<SigmaNodeAttributes, SigmaEdgeAttributes> | null>(null);
  const graphRef = useRef<Graph<SigmaNodeAttributes, SigmaEdgeAttributes> | null>(null);
  const nodeLookupRef = useRef(new Map<string, CodebaseGraphNode>());
  const hoveredNodeRef = useRef<string | null>(null);
  const onSelectNodeRef = useRef(onSelectNode);
  const filtersRef = useRef({
    selectedNodeId: selectedNode ? String(selectedNode.id) : null,
    visibleNodeTypes: new Set(visibleNodeTypes),
    visibleEdgeTypes: new Set(visibleEdgeTypes),
    showLabels,
    showBuiltins,
  });
  const themeColorsRef = useRef<ThemeColors | null>(null);
  const [canvasError, setCanvasError] = useState<string | null>(null);

  useEffect(() => {
    onSelectNodeRef.current = onSelectNode;
    filtersRef.current = {
      selectedNodeId: selectedNode ? String(selectedNode.id) : null,
      visibleNodeTypes: new Set(visibleNodeTypes),
      visibleEdgeTypes: new Set(visibleEdgeTypes),
      showLabels,
      showBuiltins,
    };
    rendererRef.current?.refresh({ skipIndexation: true });
  }, [onSelectNode, selectedNode, showBuiltins, showLabels, visibleEdgeTypes, visibleNodeTypes]);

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
          const positions = new Map(event.data.map((node) => [String(node.id), node]));
          const representatives = new Set<string>();
          for (const node of event.data) {
            if (!representatives.has(node.domain)) representatives.add(String(node.id));
          }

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
            graph.addNode(key, {
              label: node.name || node.qualified_name || key,
              color: colors.primary,
              labelColor: colors.text,
              backdropColor: colors.surface,
              backdropShadowColor: colors.surface,
              filePath: node.file_path,
              nodeType: node.label,
              domain: layout.domain,
              degree: node.degree,
              size: Math.min(7, Math.max(1.7, 1.6 + Math.log2(node.degree + 1))),
              x: layout.x,
              y: layout.y,
              isRepresentative: representatives.has(key),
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

          renderer = new Sigma(graph, container, {
            settings: {
              renderLabels: true,
              hideEdgesOnMove: graph.size > 6000,
              hideLabelsOnMove: true,
              labelDensity: 0.06,
              labelGridCellSize: 90,
              labelRenderedSizeThreshold: 7,
              stagePadding: 32,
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
              const focus = hoveredNodeRef.current || filters.selectedNodeId;
              let color = activeColors.primary;
              if (focus && graph?.hasNode(focus) && key !== focus) {
                const neighbors = graph.neighbors(focus);
                if (!neighbors.includes(key)) color = activeColors.border;
              }
              if (key === focus) color = activeColors.secondary;

              const zoom = renderer?.getCamera().getState().ratio ?? 1;
              let label = "";
              if (filters.showLabels) {
                if (zoom > 1.35) label = attributes.isRepresentative ? attributes.domain : "";
                else if (zoom < 0.42) label = attributes.label;
                else if (attributes.isRepresentative) label = attributes.domain;
              }
              return {
                color,
                label,
                labelColor: activeColors.text,
                backdropColor: activeColors.surface,
                backdropShadowColor: activeColors.surface,
                size: attributes.size,
                labelVisibility: label ? "auto" : "hidden",
              };
            },
            edgeReducer: (_key, _displayData, attributes) => {
              const activeColors = themeColorsRef.current ?? colors;
              if (!filtersRef.current.visibleEdgeTypes.has(attributes.edgeType)) {
                return { visibility: "hidden" };
              }
              const focus = hoveredNodeRef.current || filtersRef.current.selectedNodeId;
              if (focus && graph?.hasNode(focus)) {
                const extremities = graph.extremities(_key);
                if (extremities[0] !== focus && extremities[1] !== focus) {
                  return { color: activeColors.border, opacity: 0.12 };
                }
              }
              return { color: activeColors.primary, opacity: 0.7 };
            },
          });

          renderer.on("clickNode", ({ node }) => {
            const selected = nodeLookupRef.current.get(node);
            if (selected) onSelectNodeRef.current(selected);
          });
          renderer.on("enterNode", ({ node }) => {
            hoveredNodeRef.current = node;
            renderer?.refresh({ skipIndexation: true });
          });
          renderer.on("leaveNode", () => {
            hoveredNodeRef.current = null;
            renderer?.refresh({ skipIndexation: true });
          });

          rendererRef.current = renderer;
          graphRef.current = graph;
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
    <div ref={containerRef} className="relative h-full min-h-0 min-w-0 flex-1 bg-canvas">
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
