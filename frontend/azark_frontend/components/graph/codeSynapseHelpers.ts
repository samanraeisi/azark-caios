import type {
  CodebaseGraphEdge,
  CodebaseGraphNode,
  CodebaseGraphResponse,
} from "@/services/codebaseGraphApi";

export interface MacroDomainSummary {
  id: string;
  nodeCounts: Record<string, number>;
  builtinNodeCounts: Record<string, number>;
  representatives: Record<string, CodebaseGraphNode>;
  builtinRepresentatives: Record<string, CodebaseGraphNode>;
}

export interface MacroEdgeSummary {
  source: string;
  target: string;
  edgeTypeCounts: Record<string, number>;
}

export interface MacroGraphSummary {
  domains: MacroDomainSummary[];
  edges: MacroEdgeSummary[];
  nodeTypes: string[];
  edgeTypes: string[];
  indexedNodeCount: number;
  indexedEdgeCount: number;
}

export function getCodebaseDomain(filePath: string): string {
  const cleanPath = filePath
    .replace(/\\/g, "/")
    .replace(/^frontend\/azark_frontend\//, "")
    .replace(/^backend\/azark_backend\//, "");
  return cleanPath.split("/")[0] || "workspace";
}

export function splitFilePath(filePath: string): { directory: string; fileName: string } {
  const normalized = filePath.replace(/\\/g, "/").replace(/^\/+/, "");
  if (!normalized) return { directory: "", fileName: "" };
  const lastSlash = normalized.lastIndexOf("/");
  if (lastSlash === -1) return { directory: "", fileName: normalized };
  return {
    directory: normalized.slice(0, lastSlash),
    fileName: normalized.slice(lastSlash + 1),
  };
}

export function getDomainColorSlot(domain: string): number {
  let hash = 2166136261;
  for (let i = 0; i < domain.length; i += 1) {
    hash ^= domain.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return Math.abs(hash) % 6;
}

export function formatCompactCount(value: number): string {
  return value.toLocaleString("en-US");
}

export function isCodebaseBuiltin(filePath: string): boolean {
  return /(?:^|\/)(?:node_modules|\.venv|vendor|dist|build)(?:\/|$)/i.test(filePath);
}

export function buildMacroGraphSummary(data: CodebaseGraphResponse): MacroGraphSummary {
  const byId = new Map<number, CodebaseGraphNode>();
  const domains = new Map<string, MacroDomainSummary>();
  const nodeTypes = new Set<string>();

  for (const node of data.nodes) {
    byId.set(node.id, node);
    nodeTypes.add(node.label);
    const domainId = getCodebaseDomain(node.file_path);
    let domain = domains.get(domainId);
    if (!domain) {
      domain = {
        id: domainId,
        nodeCounts: {},
        builtinNodeCounts: {},
        representatives: {},
        builtinRepresentatives: {},
      };
      domains.set(domainId, domain);
    }

    const builtin = isCodebaseBuiltin(node.file_path);
    const counts = builtin ? domain.builtinNodeCounts : domain.nodeCounts;
    const representatives = builtin ? domain.builtinRepresentatives : domain.representatives;
    counts[node.label] = (counts[node.label] ?? 0) + 1;
    if (!representatives[node.label] || representatives[node.label].degree < node.degree) {
      representatives[node.label] = node;
    }
  }

  const edgeGroups = new Map<string, MacroEdgeSummary>();
  const edgeTypes = new Set<string>();
  for (const edge of data.edges) {
    const sourceNode = byId.get(edge.source);
    const targetNode = byId.get(edge.target);
    if (!sourceNode || !targetNode) continue;
    const source = getCodebaseDomain(sourceNode.file_path);
    const target = getCodebaseDomain(targetNode.file_path);
    if (source === target) continue;
    const key = `${source}\u0000${target}`;
    let group = edgeGroups.get(key);
    if (!group) {
      group = { source, target, edgeTypeCounts: {} };
      edgeGroups.set(key, group);
    }
    group.edgeTypeCounts[edge.type] = (group.edgeTypeCounts[edge.type] ?? 0) + 1;
    edgeTypes.add(edge.type);
  }

  return {
    domains: [...domains.values()].sort((a, b) => a.id.localeCompare(b.id)),
    edges: [...edgeGroups.values()],
    nodeTypes: [...nodeTypes].sort(),
    edgeTypes: [...edgeTypes].sort(),
    indexedNodeCount: data.stats.total_nodes,
    indexedEdgeCount: data.stats.total_edges,
  };
}

export function limitCodebaseGraph(
  data: CodebaseGraphResponse,
  maxNodes: number,
  maxEdges: number
): CodebaseGraphResponse {
  const nodes = data.nodes.slice(0, maxNodes);
  const visibleIds = new Set(nodes.map((node) => node.id));
  const edges = data.edges
    .filter((edge: CodebaseGraphEdge) => visibleIds.has(edge.source) && visibleIds.has(edge.target))
    .slice(0, maxEdges);
  return {
    ...data,
    nodes,
    edges,
    stats: {
      ...data.stats,
      returned_nodes: nodes.length,
      returned_edges: edges.length,
    },
  };
}
