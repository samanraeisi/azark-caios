import type { CodebaseGraphNode } from "@/services/codebaseGraphApi";
import {
  ARCHITECTURAL_ISLANDS,
  classifyNodeIsland,
  type ArchitecturalIslandSpec,
} from "@/components/graph/islandLayout";

export interface DomainEdgeInput {
  source: number;
  target: number;
  type: string;
}

export interface DomainFileRecord {
  key: string;
  title: string;
  filePath: string;
  domainId: string;
  folderKey: string;
  folderLabel: string;
  accentColor: string;
  weight: number;
  symbolCount: number;
  primaryGraphNode: CodebaseGraphNode;
  graphNodeIds: number[];
}

export interface DomainFolderRecord {
  key: string;
  domainId: string;
  label: string;
  accentColor: string;
  weight: number;
  fileKeys: string[];
}

export interface DomainBucket {
  id: string;
  label: string;
  color: string;
  folderKeys: string[];
  fileCount: number;
  symbolCount: number;
  weight: number;
}

export interface FileDependencyEdge {
  id: string;
  sourceKey: string;
  targetKey: string;
  count: number;
  types: string[];
}

export interface DomainCanvasIndex {
  domains: DomainBucket[];
  domainById: Map<string, DomainBucket>;
  foldersByKey: Map<string, DomainFolderRecord>;
  filesByKey: Map<string, DomainFileRecord>;
  graphNodeIdToFileKey: Map<number, string>;
  outgoingByFileKey: Map<string, FileDependencyEdge[]>;
  incomingByFileKey: Map<string, FileDependencyEdge[]>;
}

const STRUCTURAL_LABELS = new Set(["Project", "Branch", "Package", "Folder", "Module"]);

// Order architectural domains to mirror live AZARK backend execution order
export const DOMAIN_PIPELINE_ORDER: readonly string[] = [
  "api",
  "operator",
  "memory",
  "security",
  "tools",
  "frontend",
  "core",
  "tests",
];

function normalizeFolderLabel(filePath: string, domainId: string): string {
  const clean = filePath.replace(/\\/g, "/").replace(/^\/+/, "");
  if (!clean) {
    return domainId === "api" ? "routes/endpoints" : "workspace/shared";
  }
  const slashIdx = clean.lastIndexOf("/");
  if (slashIdx === -1) return "root";

  const dir = clean
    .slice(0, slashIdx)
    .replace(/^backend\/azark_backend\//, "")
    .replace(/^frontend\/azark_frontend\//, "");
  return dir || "root";
}

function extractBasename(filePath: string, fallback: string): string {
  const clean = filePath.replace(/\\/g, "/");
  const idx = clean.lastIndexOf("/");
  return idx >= 0 ? clean.slice(idx + 1) : clean || fallback;
}

/**
 * Builds a domain-scoped architectural index combining folder containment
 * with real file-level dependency edges rolled up from symbol-level graph links.
 */
export function buildDomainCanvasIndex(
  nodes: CodebaseGraphNode[],
  edges: DomainEdgeInput[]
): DomainCanvasIndex {
  const specMap = new Map<string, ArchitecturalIslandSpec>(
    ARCHITECTURAL_ISLANDS.map((spec) => [spec.id, spec])
  );
  const domainById = new Map<string, DomainBucket>();
  const foldersByKey = new Map<string, DomainFolderRecord>();
  const filesByKey = new Map<string, DomainFileRecord>();
  const graphNodeIdToFileKey = new Map<number, string>();

  const explicitFileByPath = new Map<string, CodebaseGraphNode>();
  const nonFileNodes: CodebaseGraphNode[] = [];

  for (const node of nodes) {
    const lbl = node.label || "";
    if (lbl === "File" && node.file_path) {
      explicitFileByPath.set(node.file_path, node);
    } else if (!STRUCTURAL_LABELS.has(lbl)) {
      nonFileNodes.push(node);
    }
  }

  const ensureDomain = (spec: ArchitecturalIslandSpec): DomainBucket => {
    let bucket = domainById.get(spec.id);
    if (!bucket) {
      bucket = {
        id: spec.id,
        label: spec.label,
        color: spec.color,
        folderKeys: [],
        fileCount: 0,
        symbolCount: 0,
        weight: 0,
      };
      domainById.set(spec.id, bucket);
    }
    return bucket;
  };

  const ensureFolder = (domain: DomainBucket, folderLabel: string): DomainFolderRecord => {
    const key = `folder:${domain.id}:${folderLabel}`;
    let folder = foldersByKey.get(key);
    if (!folder) {
      folder = {
        key,
        domainId: domain.id,
        label: folderLabel,
        accentColor: domain.color,
        weight: 0,
        fileKeys: [],
      };
      foldersByKey.set(key, folder);
      domain.folderKeys.push(key);
    }
    return folder;
  };

  const ensureFile = (
    domain: DomainBucket,
    folder: DomainFolderRecord,
    filePath: string,
    graphNode: CodebaseGraphNode,
    isExplicitFile: boolean
  ): DomainFileRecord => {
    const key = `file:${domain.id}:${filePath}`;
    let file = filesByKey.get(key);
    if (!file) {
      file = {
        key,
        title: isExplicitFile
          ? graphNode.name || extractBasename(filePath, filePath)
          : extractBasename(filePath, graphNode.name || `#${graphNode.id}`),
        filePath,
        domainId: domain.id,
        folderKey: folder.key,
        folderLabel: folder.label,
        accentColor: domain.color,
        weight: Math.max(1, graphNode.degree),
        symbolCount: isExplicitFile ? 0 : 1,
        primaryGraphNode: graphNode,
        graphNodeIds: [graphNode.id],
      };
      filesByKey.set(key, file);
      folder.fileKeys.push(key);
      domain.fileCount += 1;
    } else {
      file.graphNodeIds.push(graphNode.id);
      file.weight += Math.max(1, graphNode.degree);
      if (isExplicitFile) {
        file.primaryGraphNode = graphNode;
        file.title = graphNode.name || file.title;
      } else {
        file.symbolCount += 1;
        if (
          file.primaryGraphNode.label !== "File" &&
          graphNode.degree > file.primaryGraphNode.degree
        ) {
          file.primaryGraphNode = graphNode;
        }
      }
    }
    graphNodeIdToFileKey.set(graphNode.id, key);
    return file;
  };

  // 1) Register explicit File nodes first
  for (const [filePath, fileNode] of explicitFileByPath.entries()) {
    const spec = classifyNodeIsland(fileNode);
    const domain = ensureDomain(spec);
    const folderLabel = normalizeFolderLabel(filePath, spec.id);
    const folder = ensureFolder(domain, folderLabel);
    ensureFile(domain, folder, filePath, fileNode, true);
    folder.weight += Math.max(1, fileNode.degree);
    domain.weight += Math.max(1, fileNode.degree);
  }

  // 2) Roll up symbols into their owning files (or synthetic standalone buckets)
  for (const sym of nonFileNodes) {
    const explicitFile = sym.file_path ? explicitFileByPath.get(sym.file_path) : undefined;
    const spec = classifyNodeIsland(explicitFile ?? sym);
    const domain = ensureDomain(spec);

    if (sym.file_path) {
      const folderLabel = normalizeFolderLabel(sym.file_path, spec.id);
      const folder = ensureFolder(domain, folderLabel);
      ensureFile(domain, folder, sym.file_path, sym, false);
      folder.weight += Math.max(1, sym.degree);
      domain.weight += Math.max(1, sym.degree);
      domain.symbolCount += 1;
    } else {
      const folderLabel =
        sym.label === "Route"
          ? "routes/endpoints"
          : sym.label === "EnvVar"
            ? "config/env"
            : "symbols/shared";
      const folder = ensureFolder(domain, folderLabel);
      const syntheticPath = `${folderLabel}/${sym.name || sym.qualified_name || sym.id}`;
      ensureFile(domain, folder, syntheticPath, sym, false);
      folder.weight += Math.max(1, sym.degree);
      domain.weight += Math.max(1, sym.degree);
      domain.symbolCount += 1;
    }
  }

  // 3) Sort domains in execution pipeline order, folders & files by architectural weight
  const orderMap = new Map<string, number>(
    DOMAIN_PIPELINE_ORDER.map((id, idx) => [id, idx])
  );
  const domains = Array.from(domainById.values()).sort(
    (a, b) => (orderMap.get(a.id) ?? 99) - (orderMap.get(b.id) ?? 99)
  );

  for (const domain of domains) {
    domain.folderKeys.sort(
      (a, b) => (foldersByKey.get(b)?.weight ?? 0) - (foldersByKey.get(a)?.weight ?? 0)
    );
    for (const fKey of domain.folderKeys) {
      const folder = foldersByKey.get(fKey);
      if (!folder) continue;
      folder.fileKeys.sort(
        (a, b) => (filesByKey.get(b)?.weight ?? 0) - (filesByKey.get(a)?.weight ?? 0)
      );
    }
  }

  // 4) Aggregate symbol & file edges into deduplicated file-to-file dependency edges
  const edgeAccumulator = new Map<
    string,
    { sourceKey: string; targetKey: string; count: number; types: Set<string> }
  >();

  for (const edge of edges) {
    const srcKey = graphNodeIdToFileKey.get(edge.source);
    const tgtKey = graphNodeIdToFileKey.get(edge.target);
    if (!srcKey || !tgtKey || srcKey === tgtKey) continue;

    const pairId = `${srcKey}=>${tgtKey}`;
    let acc = edgeAccumulator.get(pairId);
    if (!acc) {
      acc = { sourceKey: srcKey, targetKey: tgtKey, count: 0, types: new Set<string>() };
      edgeAccumulator.set(pairId, acc);
    }
    acc.count += 1;
    if (edge.type) acc.types.add(edge.type);
  }

  const outgoingByFileKey = new Map<string, FileDependencyEdge[]>();
  const incomingByFileKey = new Map<string, FileDependencyEdge[]>();

  for (const [pairId, acc] of edgeAccumulator.entries()) {
    const depEdge: FileDependencyEdge = {
      id: `dep:${pairId}`,
      sourceKey: acc.sourceKey,
      targetKey: acc.targetKey,
      count: acc.count,
      types: Array.from(acc.types),
    };
    const outList = outgoingByFileKey.get(acc.sourceKey) ?? [];
    outList.push(depEdge);
    outgoingByFileKey.set(acc.sourceKey, outList);

    const inList = incomingByFileKey.get(acc.targetKey) ?? [];
    inList.push(depEdge);
    incomingByFileKey.set(acc.targetKey, inList);
  }

  // Sort dependency adjacency lists by edge strength (highest coupling first)
  for (const list of outgoingByFileKey.values()) {
    list.sort((a, b) => b.count - a.count);
  }
  for (const list of incomingByFileKey.values()) {
    list.sort((a, b) => b.count - a.count);
  }

  // Ensure canonical domain specs stay referenced if needed
  void specMap;

  return {
    domains,
    domainById,
    foldersByKey,
    filesByKey,
    graphNodeIdToFileKey,
    outgoingByFileKey,
    incomingByFileKey,
  };
}
