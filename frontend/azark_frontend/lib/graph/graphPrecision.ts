export type GraphEdgeLayer = "structural" | "explicit" | "semantic";

export interface GraphPrecisionNode {
  id: string | number;
  file_path?: string;
  label?: string;
  name?: string;
  qualified_name?: string;
  degree?: number;
  start_line?: number;
  end_line?: number;
}

export interface GraphPrecisionEdge {
  id: string | number;
  source: string | number;
  target: string | number;
  type: string;
  edge_type?: string;
  kind?: string;
  weight?: number;
  score?: number;
  similarity?: number;
  semantic?: boolean;
}

export interface GraphPrecisionOptions {
  hideReportNoise?: boolean;
  showStructural?: boolean;
  showExplicit?: boolean;
  showSemantic?: boolean;
  semanticThreshold?: number;
}

export interface GraphPrecisionLayerCounts {
  structural: number;
  explicit: number;
  semantic: number;
}

export interface NormalizedGraphResult<
  TNode extends GraphPrecisionNode,
  TEdge extends GraphPrecisionEdge,
> {
  nodes: TNode[];
  edges: TEdge[];
  canonicalIdMap: Map<string | number, string | number>;
  filteredNoiseNodeCount: number;
  mergedNodeCount: number;
  droppedEdgeCount: number;
  layerCounts: GraphPrecisionLayerCounts;
}

export interface EgoSubgraphResult<
  TNode extends GraphPrecisionNode,
  TEdge extends GraphPrecisionEdge,
> {
  nodes: Array<TNode & { hopDistance: number }>;
  edges: TEdge[];
  focusNodeId: string | number;
}

const SEMANTIC_EDGE_TYPES = new Set([
  "SEMANTIC",
  "SEMANTIC_NEAR",
  "SEMANTIC_SIMILARITY",
  "SIMILAR",
  "SIMILARITY",
  "COSINE",
  "COSINE_SIMILARITY",
  "EMBEDDING_NEAR",
  "EMBEDDING_SIMILARITY",
  "VECTOR_NEAR",
  "VECTOR_SIMILARITY",
]);

const EXPLICIT_EDGE_TYPES = new Set([
  "EXPLICIT_LINK",
  "EXPLICIT",
  "WIKILINK",
  "WIKI_LINK",
  "EVIDENCE",
  "REFERENCES",
  "REFERENCE",
  "PRODUCED",
  "DOC_LINK",
  "DOCUMENT_LINK",
  "MENTIONS",
  "CITES",
  "BACKLINK",
]);

const STRUCTURAL_EDGE_TYPES = new Set([
  "IMPORTS",
  "IMPORT",
  "IMPORTS_FROM",
  "CALLS",
  "CALL",
  "EXTENDS",
  "IMPLEMENTS",
  "INHERITS",
  "USES",
  "CONTAINS",
  "DEPENDS_ON",
  "DEPENDS",
  "DEFINES",
  "DECLARES",
  "EXPORTS",
  "INSTANTIATES",
  "OVERRIDES",
  "RETURNS",
  "TYPE_OF",
  "ANNOTATES",
  "HAS_METHOD",
  "HAS_FIELD",
]);

const ARTIFACT_DIRECTORIES = new Set([
  ".next",
  "__pycache__",
  "node_modules",
  ".git",
  "dist",
  "build",
  "coverage",
  ".turbo",
  ".pytest_cache",
  ".mypy_cache",
  ".cache",
]);

function edgeTypeOf(edge: GraphPrecisionEdge): string {
  const raw = edge as unknown as Record<string, unknown>;
  const candidate =
    raw.type ?? raw.edge_type ?? raw.kind ?? raw.label ?? raw.relation ?? "";
  return String(candidate).trim().toUpperCase();
}

function readNumber(
  record: Record<string, unknown>,
  keys: string[]
): number | null {
  for (const key of keys) {
    const value = record[key];
    if (typeof value === "number" && Number.isFinite(value)) return value;
    if (typeof value === "string" && value.trim()) {
      const parsed = Number(value);
      if (Number.isFinite(parsed)) return parsed;
    }
  }
  return null;
}

export function getEdgeSemanticScore(edge: GraphPrecisionEdge): number | null {
  const raw = edge as unknown as Record<string, unknown>;
  return readNumber(raw, [
    "similarity",
    "semantic_score",
    "score",
    "weight",
    "cosine",
    "distance_similarity",
  ]);
}

export function normalizePosixPath(raw: string): string {
  let normalized = String(raw ?? "").replace(/\\/g, "/");
  normalized = normalized.replace(/\/{2,}/g, "/");
  while (normalized.startsWith("./")) {
    normalized = normalized.slice(2);
  }
  if (normalized === ".") return "";
  return normalized;
}

export function isNoisyReportOrArtifactPath(path: string): boolean {
  const normalized = normalizePosixPath(path).toLowerCase();
  if (!normalized) return false;

  const segments = normalized.split("/").filter(Boolean);
  if (segments.some((segment) => ARTIFACT_DIRECTORIES.has(segment))) {
    return true;
  }

  const base = segments[segments.length - 1] ?? "";
  if (
    base.endsWith(".log") ||
    base.endsWith(".dump") ||
    base.endsWith(".tmp") ||
    base.endsWith(".bak") ||
    base.endsWith(".pyc")
  ) {
    return true;
  }

  if (!base.endsWith(".md")) return false;

  const stem = base.slice(0, -3);
  if (/(?:^|_)AG_REPORT(?:[_-]|$)/i.test(stem)) return true;
  if (/(?:^|_)REPORT(?:[_-]|\d|$)/i.test(stem)) return true;
  if (/(?:^|_)AUDIT(?:[_-]|\d|$)/i.test(stem)) return true;
  if (/(?:^|_)(DUMP|DIAGNOSTIC|BUILD_LOG|CI_LOG|TEST_LOG)(?:[_-]|\d|$)/i.test(stem)) {
    return true;
  }
  if (/(?:^|\/)(reports|dumps|artifacts)\//.test(normalized)) return true;

  return false;
}

export function classifyEdgeLayer(edge: GraphPrecisionEdge): GraphEdgeLayer {
  const raw = edge as unknown as Record<string, unknown>;
  const type = edgeTypeOf(edge);

  if (
    edge.semantic === true ||
    raw.semantic === true ||
    raw.is_semantic === true ||
    type.includes("SEMANTIC") ||
    type.includes("SIMILAR") ||
    type.includes("COSINE") ||
    type.includes("EMBEDDING") ||
    SEMANTIC_EDGE_TYPES.has(type)
  ) {
    return "semantic";
  }

  if (
    EXPLICIT_EDGE_TYPES.has(type) ||
    type.startsWith("EXPLICIT_") ||
    type.includes("WIKILINK") ||
    type.includes("EVIDENCE")
  ) {
    return "explicit";
  }

  if (STRUCTURAL_EDGE_TYPES.has(type)) {
    return "structural";
  }

  return "structural";
}

function normalizeNodeFields<TNode extends GraphPrecisionNode>(node: TNode): TNode {
  const normalized = { ...node } as TNode;
  const record = normalized as unknown as Record<string, unknown>;

  for (const key of ["file_path", "label", "name", "qualified_name"]) {
    if (typeof record[key] === "string") {
      record[key] = normalizePosixPath(record[key] as string);
    }
  }

  return normalized;
}

function nodeIdentity(node: GraphPrecisionNode): string {
  const filePath = normalizePosixPath(node.file_path ?? "");
  const label = normalizePosixPath(node.label ?? "");
  const name = normalizePosixPath(node.name ?? "");
  const qualifiedName = normalizePosixPath(node.qualified_name ?? "");
  const startLine = typeof node.start_line === "number" ? node.start_line : "";
  const endLine = typeof node.end_line === "number" ? node.end_line : "";

  if (!filePath && !qualifiedName && !name) {
    return `id:${String(node.id)}`;
  }

  return [filePath, label, name, qualifiedName, startLine, endLine].join("|");
}

function nodeNoisePath(node: GraphPrecisionNode): string {
  const candidates = [node.file_path, node.name, node.qualified_name];
  for (const candidate of candidates) {
    if (typeof candidate === "string" && candidate.trim()) return candidate;
  }
  return "";
}

export function normalizeAndDeduplicateGraph<
  TNode extends GraphPrecisionNode,
  TEdge extends GraphPrecisionEdge,
>(
  nodes: readonly TNode[],
  edges: readonly TEdge[],
  options: GraphPrecisionOptions = {}
): NormalizedGraphResult<TNode, TEdge> {
  const hideReportNoise = options.hideReportNoise !== false;
  const showStructural = options.showStructural !== false;
  const showExplicit = options.showExplicit !== false;
  const showSemantic = options.showSemantic === true;
  const semanticThreshold = Number.isFinite(options.semanticThreshold)
    ? Number(options.semanticThreshold)
    : 0.82;

  const canonicalIdMap = new Map<string | number, string | number>();
  const groups = new Map<
    string,
    { node: TNode; canonicalId: string | number }
  >();
  const canonicalNodes: TNode[] = [];
  let filteredNoiseNodeCount = 0;
  let mergedNodeCount = 0;

  for (const sourceNode of nodes) {
    const node = normalizeNodeFields(sourceNode);

    if (hideReportNoise && isNoisyReportOrArtifactPath(nodeNoisePath(node))) {
      filteredNoiseNodeCount += 1;
      continue;
    }

    const identity = nodeIdentity(node);
    const existing = groups.get(identity);

    if (existing) {
      mergedNodeCount += 1;
      const existingDegree =
        typeof existing.node.degree === "number" ? existing.node.degree : 0;
      const incomingDegree =
        typeof node.degree === "number" ? node.degree : 0;
      if (incomingDegree > existingDegree) {
        existing.node.degree = incomingDegree;
      }
      canonicalIdMap.set(node.id, existing.canonicalId);
      continue;
    }

    groups.set(identity, { node, canonicalId: node.id });
    canonicalNodes.push(node);
    canonicalIdMap.set(node.id, node.id);
  }

  const canonicalIds = new Set(canonicalNodes.map((node) => String(node.id)));
  const seenEdges = new Set<string>();
  const keptEdges: TEdge[] = [];
  const layerCounts: GraphPrecisionLayerCounts = {
    structural: 0,
    explicit: 0,
    semantic: 0,
  };
  let droppedEdgeCount = 0;

  for (const edge of edges) {
    const source = canonicalIdMap.get(edge.source) ?? edge.source;
    const target = canonicalIdMap.get(edge.target) ?? edge.target;

    if (
      !canonicalIds.has(String(source)) ||
      !canonicalIds.has(String(target)) ||
      String(source) === String(target)
    ) {
      droppedEdgeCount += 1;
      continue;
    }

    const layer = classifyEdgeLayer(edge);

    if (layer === "structural" && !showStructural) {
      droppedEdgeCount += 1;
      continue;
    }
    if (layer === "explicit" && !showExplicit) {
      droppedEdgeCount += 1;
      continue;
    }
    if (layer === "semantic") {
      if (!showSemantic) {
        droppedEdgeCount += 1;
        continue;
      }
      const score = getEdgeSemanticScore(edge);
      if (score !== null && score < semanticThreshold) {
        droppedEdgeCount += 1;
        continue;
      }
    }

    const edgeType = edgeTypeOf(edge) || "UNKNOWN";
    const dedupeKey = `${String(source)}|${String(target)}|${edgeType}|${layer}`;
    if (seenEdges.has(dedupeKey)) {
      droppedEdgeCount += 1;
      continue;
    }
    seenEdges.add(dedupeKey);
    layerCounts[layer] += 1;

    keptEdges.push({
      ...edge,
      source,
      target,
    } as TEdge);
  }

  return {
    nodes: canonicalNodes,
    edges: keptEdges,
    canonicalIdMap,
    filteredNoiseNodeCount,
    mergedNodeCount,
    droppedEdgeCount,
    layerCounts,
  };
}

export function extractLocalEgoSubgraph<
  TNode extends GraphPrecisionNode,
  TEdge extends GraphPrecisionEdge,
>(
  nodes: readonly TNode[],
  edges: readonly TEdge[],
  focusNodeId: string | number,
  hops: 1 | 2
): EgoSubgraphResult<TNode, TEdge> {
  const key = (id: string | number) => String(id);
  const nodeByKey = new Map<string, TNode>();
  for (const node of nodes) {
    nodeByKey.set(key(node.id), node);
  }

  const focusKey = key(focusNodeId);
  if (!nodeByKey.has(focusKey)) {
    return { nodes: [], edges: [], focusNodeId };
  }

  const adjacency = new Map<string, Set<string>>();
  for (const edge of edges) {
    const source = key(edge.source);
    const target = key(edge.target);
    if (!nodeByKey.has(source) || !nodeByKey.has(target)) continue;

    let sourceNeighbors = adjacency.get(source);
    if (!sourceNeighbors) {
      sourceNeighbors = new Set<string>();
      adjacency.set(source, sourceNeighbors);
    }
    sourceNeighbors.add(target);

    let targetNeighbors = adjacency.get(target);
    if (!targetNeighbors) {
      targetNeighbors = new Set<string>();
      adjacency.set(target, targetNeighbors);
    }
    targetNeighbors.add(source);
  }

  const hopDistances = new Map<string, number>();
  hopDistances.set(focusKey, 0);
  let frontier: string[] = [focusKey];

  for (let depth = 1; depth <= hops; depth += 1) {
    const nextFrontier: string[] = [];
    for (const nodeKey of frontier) {
      const neighbors = adjacency.get(nodeKey);
      if (!neighbors) continue;
      for (const neighbor of neighbors) {
        if (hopDistances.has(neighbor)) continue;
        hopDistances.set(neighbor, depth);
        nextFrontier.push(neighbor);
      }
    }
    frontier = nextFrontier;
    if (frontier.length === 0) break;
  }

  const included = new Set(hopDistances.keys());
  const egoNodes = nodes
    .filter((node) => included.has(key(node.id)))
    .map(
      (node) =>
        ({
          ...node,
          hopDistance: hopDistances.get(key(node.id)) ?? 0,
        }) as TNode & { hopDistance: number }
    );

  const egoEdges = edges.filter(
    (edge) =>
      included.has(key(edge.source)) && included.has(key(edge.target))
  );

  return {
    nodes: egoNodes,
    edges: egoEdges,
    focusNodeId,
  };
}
