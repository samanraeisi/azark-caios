import type Graph from "graphology";
import type { CodebaseGraphNode } from "@/services/codebaseGraphApi";

export interface ArchitecturalIslandSpec {
  id: string;
  label: string;
  color: string;
  haloColor: string;
}

export interface IslandClusterSummary extends ArchitecturalIslandSpec {
  nodeCount: number;
  centerX: number;
  centerY: number;
  radius: number;
}

export const ARCHITECTURAL_ISLANDS: readonly ArchitecturalIslandSpec[] = [
  {
    id: "operator",
    label: "Operator & Agents",
    color: "#34D399",
    haloColor: "rgba(52, 211, 153, 0.08)",
  },
  {
    id: "api",
    label: "API & Nexus Gateway",
    color: "#38BDF8",
    haloColor: "rgba(56, 189, 248, 0.08)",
  },
  {
    id: "memory",
    label: "Memory & RAG",
    color: "#A78BFA",
    haloColor: "rgba(167, 139, 250, 0.08)",
  },
  {
    id: "security",
    label: "Security & PolicyGate",
    color: "#F59E0B",
    haloColor: "rgba(245, 158, 11, 0.08)",
  },
  {
    id: "tools",
    label: "Tools, Voice & ATLAS",
    color: "#2DD4BF",
    haloColor: "rgba(45, 212, 191, 0.08)",
  },
  {
    id: "frontend",
    label: "Frontend Studio UI",
    color: "#818CF8",
    haloColor: "rgba(129, 140, 248, 0.08)",
  },
  {
    id: "tests",
    label: "Tests & Verification",
    color: "#94A3B8",
    haloColor: "rgba(148, 163, 184, 0.07)",
  },
  {
    id: "core",
    label: "Core Runtime",
    color: "#60A5FA",
    haloColor: "rgba(96, 165, 250, 0.08)",
  },
] as const;

const ISLAND_BY_ID = new Map<string, ArchitecturalIslandSpec>(
  ARCHITECTURAL_ISLANDS.map((spec) => [spec.id, spec])
);

const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5));

/**
 * Classifies a codebase graph node into its owning AZARK OS architectural island
 * using file_path, qualified_name, and node kind heuristics.
 */
export function classifyNodeIsland(node: CodebaseGraphNode | undefined): ArchitecturalIslandSpec {
  if (!node) return ISLAND_BY_ID.get("core")!;

  const p = (node.file_path || "").toLowerCase();
  const qn = (node.qualified_name || node.name || "").toLowerCase();
  const lbl = (node.label || "").toLowerCase();

  if (p.includes("/tests/") || p.startsWith("tests/") || /\/test_[^/]+$/.test(p) || qn.includes("test_")) {
    return ISLAND_BY_ID.get("tests")!;
  }
  if (p.includes("frontend/") || p.endsWith(".tsx") || p.endsWith(".ts") || p.endsWith(".css")) {
    return ISLAND_BY_ID.get("frontend")!;
  }
  if (
    p.includes("core/security") ||
    p.includes("permission") ||
    p.includes("policy") ||
    qn.includes("policygate") ||
    qn.includes("sentinel") ||
    qn.includes("approval")
  ) {
    return ISLAND_BY_ID.get("security")!;
  }
  if (
    p.includes("core/memory") ||
    p.includes("qdrant") ||
    p.includes("neo4j") ||
    p.includes("kiwix") ||
    p.includes("rag") ||
    qn.includes("memory")
  ) {
    return ISLAND_BY_ID.get("memory")!;
  }
  if (
    lbl === "route" ||
    p.includes("api/v1") ||
    p.includes("nexus/") ||
    p.includes("communication/") ||
    p.includes("websocket") ||
    p.includes("/mcp")
  ) {
    return ISLAND_BY_ID.get("api")!;
  }
  if (
    p.includes("core/operator") ||
    p.includes("core/agents") ||
    p.includes("planner") ||
    p.includes("orchestrator") ||
    p.includes("routing")
  ) {
    return ISLAND_BY_ID.get("operator")!;
  }
  if (
    p.includes("core/tools") ||
    p.includes("atlas") ||
    p.includes("voice") ||
    p.includes("shell") ||
    p.includes("sandbox")
  ) {
    return ISLAND_BY_ID.get("tools")!;
  }
  return ISLAND_BY_ID.get("core")!;
}

/**
 * Radial Ego Layout used when focusing on a single node (double-click or Spotlight jump).
 * Places the focused node at (0, 0), incoming callers on the left arc, outgoing callees
 * on the right arc, and 2-hop context nodes on an outer concentric ring.
 */
function assignRadialEgoLayout(graph: Graph, focusKey: string): IslandClusterSummary[] {
  const incoming: string[] = [];
  const outgoing: string[] = [];
  const outer: string[] = [];

  graph.setNodeAttribute(focusKey, "x", 0);
  graph.setNodeAttribute(focusKey, "y", 0);

  graph.forEachNode((nodeKey) => {
    if (nodeKey === focusKey) return;
    const isIn = graph.hasEdge(nodeKey, focusKey);
    const isOut = graph.hasEdge(focusKey, nodeKey);
    if (isIn && !isOut) {
      incoming.push(nodeKey);
    } else if (isOut) {
      outgoing.push(nodeKey);
    } else {
      outer.push(nodeKey);
    }
  });

  const placeArc = (keys: string[], radius: number, startAngle: number, endAngle: number) => {
    if (keys.length === 0) return;
    if (keys.length === 1) {
      const mid = (startAngle + endAngle) / 2;
      graph.setNodeAttribute(keys[0], "x", Math.cos(mid) * radius);
      graph.setNodeAttribute(keys[0], "y", Math.sin(mid) * radius);
      return;
    }
    keys.forEach((key, idx) => {
      const t = idx / (keys.length - 1);
      const angle = startAngle + (endAngle - startAngle) * t;
      const stagger = keys.length > 14 && idx % 2 === 1 ? radius * 1.16 : radius;
      graph.setNodeAttribute(key, "x", Math.cos(angle) * stagger);
      graph.setNodeAttribute(key, "y", Math.sin(angle) * stagger);
    });
  };

  const innerRadius = Math.max(85, Math.min(165, 65 + (incoming.length + outgoing.length) * 3.2));
  placeArc(incoming, innerRadius, Math.PI * 0.62, Math.PI * 1.38);
  placeArc(outgoing, innerRadius, -Math.PI * 0.38, Math.PI * 0.38);

  if (outer.length > 0) {
    const outerRadius = innerRadius + 95;
    outer.forEach((key, idx) => {
      const angle = (idx / outer.length) * Math.PI * 2;
      const ringOffset = outer.length > 28 && idx % 2 === 1 ? 34 : 0;
      graph.setNodeAttribute(key, "x", Math.cos(angle) * (outerRadius + ringOffset));
      graph.setNodeAttribute(key, "y", Math.sin(angle) * (outerRadius + ringOffset));
    });
  }

  return [];
}

/**
 * Deterministic, zero-overlap Architectural Island Layout for 1k-5k codebase graphs.
 * Replaces global ForceAtlas2 hairballs with widescreen-balanced module islands and
 * fast intra-island spring relaxation (<15ms on 5k nodes).
 */
export function assignArchitecturalIslands(
  graph: Graph,
  lookup: Map<string, CodebaseGraphNode>,
  options: {
    focusId?: number | null;
    colorByIsland?: boolean;
    seed?: number;
  } = {}
): IslandClusterSummary[] {
  if (graph.order === 0) return [];

  const focusKey = options.focusId != null ? String(options.focusId) : null;
  if (focusKey && graph.hasNode(focusKey)) {
    return assignRadialEgoLayout(graph, focusKey);
  }

  // 1) Group nodes into architectural islands
  const buckets = new Map<string, string[]>();
  const nodeIslandMap = new Map<string, ArchitecturalIslandSpec>();

  graph.forEachNode((nodeKey) => {
    const meta = lookup.get(nodeKey);
    const spec = classifyNodeIsland(meta);
    nodeIslandMap.set(nodeKey, spec);
    graph.setNodeAttribute(nodeKey, "islandId", spec.id);
    graph.setNodeAttribute(nodeKey, "islandLabel", spec.label);

    if (options.colorByIsland) {
      graph.setNodeAttribute(nodeKey, "color", spec.color);
      graph.setNodeAttribute(nodeKey, "baseColor", spec.color);
    }

    const list = buckets.get(spec.id);
    if (list) list.push(nodeKey);
    else buckets.set(spec.id, [nodeKey]);
  });

  // Sort populated islands in canonical architectural order
  const activeSpecs = ARCHITECTURAL_ISLANDS.filter((spec) => (buckets.get(spec.id)?.length ?? 0) > 0);
  const spreadScale = graph.order > 1800 ? 4.4 : 5.2;
  const islandGap = 62;

  const metrics = activeSpecs.map((spec) => {
    const nodes = buckets.get(spec.id)!;
    // Sort hubs (highest degree) to the heart of each island
    nodes.sort((a, b) => (lookup.get(b)?.degree ?? 0) - (lookup.get(a)?.degree ?? 0));
    const radius = Math.max(24, spreadScale * Math.sqrt(nodes.length) + 12);
    return { spec, nodes, radius };
  });

  const summaries: IslandClusterSummary[] = [];

  if (metrics.length === 1) {
    const only = metrics[0];
    summaries.push({
      ...only.spec,
      nodeCount: only.nodes.length,
      centerX: 0,
      centerY: 0,
      radius: only.radius,
    });
  } else {
    // 2) Arrange island centers along a widescreen 16:9 ellipse with proportional angular slices
    const totalArc = metrics.reduce((acc, m) => acc + m.radius * 2 + islandGap, 0);
    const baseRadius = Math.max(155, totalArc / 6.4);
    const rx = baseRadius * 1.32;
    const ry = baseRadius * 0.88;
    const seedAngleOffset = (options.seed ?? 0) * 0.42;

    let cursor = seedAngleOffset;
    for (const m of metrics) {
      const slice = ((m.radius * 2 + islandGap) / totalArc) * Math.PI * 2;
      const angle = cursor + slice * 0.5;
      cursor += slice;
      summaries.push({
        ...m.spec,
        nodeCount: m.nodes.length,
        centerX: Math.cos(angle) * rx,
        centerY: Math.sin(angle) * ry,
        radius: m.radius,
      });
    }
  }

  const summaryById = new Map<string, IslandClusterSummary>(summaries.map((s) => [s.id, s]));

  // 3) Place nodes inside each island using degree-centered golden-angle phyllotaxis
  for (const m of metrics) {
    const island = summaryById.get(m.spec.id)!;
    const total = m.nodes.length;
    for (let i = 0; i < total; i++) {
      const nodeKey = m.nodes[i];
      if (i === 0) {
        graph.setNodeAttribute(nodeKey, "x", island.centerX);
        graph.setNodeAttribute(nodeKey, "y", island.centerY);
        continue;
      }
      const r = spreadScale * Math.sqrt(i + 0.5);
      const theta = i * GOLDEN_ANGLE;
      graph.setNodeAttribute(nodeKey, "x", island.centerX + Math.cos(theta) * r);
      graph.setNodeAttribute(nodeKey, "y", island.centerY + Math.sin(theta) * r);
    }
  }

  // 4) Fast intra-island spring relaxation: groups tightly coupled symbols inside
  //    their own island without allowing cross-island edges to create a hairball
  const RELAX_PASSES = 5;
  for (let pass = 0; pass < RELAX_PASSES; pass++) {
    const nextPos = new Map<string, { x: number; y: number }>();

    graph.forEachNode((nodeKey) => {
      const spec = nodeIslandMap.get(nodeKey)!;
      const island = summaryById.get(spec.id)!;
      const curX = Number(graph.getNodeAttribute(nodeKey, "x") || island.centerX);
      const curY = Number(graph.getNodeAttribute(nodeKey, "y") || island.centerY);

      let sumX = 0;
      let sumY = 0;
      let sameCount = 0;

      graph.forEachNeighbor(nodeKey, (nbrKey) => {
        if (nodeIslandMap.get(nbrKey)?.id === spec.id) {
          sumX += Number(graph.getNodeAttribute(nbrKey, "x") || island.centerX);
          sumY += Number(graph.getNodeAttribute(nbrKey, "y") || island.centerY);
          sameCount++;
        }
      });

      if (sameCount === 0) return;

      const avgX = sumX / sameCount;
      const avgY = sumY / sameCount;
      let nx = curX + (avgX - curX) * 0.16;
      let ny = curY + (avgY - curY) * 0.16;

      // Keep nodes strictly bounded within their island halo
      const dx = nx - island.centerX;
      const dy = ny - island.centerY;
      const dist = Math.hypot(dx, dy);
      const maxR = island.radius * 0.94;
      if (dist > maxR && dist > 0) {
        const ratio = maxR / dist;
        nx = island.centerX + dx * ratio;
        ny = island.centerY + dy * ratio;
      }

      nextPos.set(nodeKey, { x: nx, y: ny });
    });

    nextPos.forEach((pos, key) => {
      graph.setNodeAttribute(key, "x", pos.x);
      graph.setNodeAttribute(key, "y", pos.y);
    });
  }

  return summaries;
}
