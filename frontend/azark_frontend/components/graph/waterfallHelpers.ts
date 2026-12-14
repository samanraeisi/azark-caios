import type { CodebaseGraphNode } from "@/services/codebaseGraphApi";
import {
  ARCHITECTURAL_ISLANDS,
  classifyNodeIsland,
  type ArchitecturalIslandSpec,
} from "@/components/graph/islandLayout";

export type TreeItemKind = "root" | "domain" | "folder" | "file" | "symbol" | "more";
export type ExecutionStageId = "INGRESS" | "ROUTING" | "MEMORY" | "POLICY" | "TOOL" | "VERIFY";

export interface LiveTraceEntry {
  id: string;
  ts: string;
  stage: ExecutionStageId;
  badge: string;
  detail: string;
  domainId: string;
  matchedTreeId: string | null;
  matchedGraphNode?: CodebaseGraphNode;
  accentColor: string;
}

export interface InternalTreeItem {
  id: string;
  parentId: string | null;
  kind: Exclude<TreeItemKind, "more">;
  title: string;
  subtitle?: string;
  badge?: string;
  accentColor: string;
  weight: number;
  graphNode?: CodebaseGraphNode;
  children: string[];
}

export interface HierarchyIndex {
  rootId: string;
  items: Map<string, InternalTreeItem>;
  graphIdToTreeId: Map<number, string>;
  searchableItems: InternalTreeItem[];
}

export const ROOT_ID = "tree:root";
export const DEFAULT_PAGE_LIMIT = 8;

const STRUCTURAL_LABELS = new Set(["Project", "Branch", "Package", "Folder", "Module"]);

// Order domains left-to-right to mirror the live AZARK backend execution pipeline
const WATERFALL_DOMAIN_ORDER: readonly string[] = [
  "api",
  "operator",
  "memory",
  "security",
  "tools",
  "frontend",
  "core",
  "tests",
];

export const STAGE_SEQUENCE: readonly ExecutionStageId[] = [
  "INGRESS",
  "ROUTING",
  "MEMORY",
  "POLICY",
  "TOOL",
  "VERIFY",
];

export const STAGE_META: Record<
  ExecutionStageId,
  { label: string; domainId: string; color: string; hints: string[] }
> = {
  INGRESS: {
    label: "INGRESS",
    domainId: "api",
    color: "#38BDF8",
    hints: ["gateway.py", "operator_router.py", "websocket_router.py", "views.py"],
  },
  ROUTING: {
    label: "PLAN / LLM",
    domainId: "operator",
    color: "#34D399",
    hints: ["orchestrator.py", "pydantic_planner.py", "planner", "router"],
  },
  MEMORY: {
    label: "MEMORY / RAG",
    domainId: "memory",
    color: "#A78BFA",
    hints: ["context_resolver", "memory_engine", "local_kb", "qdrant", "graph_sync"],
  },
  POLICY: {
    label: "POLICYGATE",
    domainId: "security",
    color: "#F59E0B",
    hints: ["TrustedExecutionRegistry", "permission_bridge", "policy", "sentinel"],
  },
  TOOL: {
    label: "TOOL CALL",
    domainId: "tools",
    color: "#2DD4BF",
    hints: ["ToolRegistry", "BaseTool", "sandbox", "atlas", "voice"],
  },
  VERIFY: {
    label: "VERIFY / UI",
    domainId: "frontend",
    color: "#34D399",
    hints: ["ChatConsole.tsx", "AzarkAssistantThread.tsx", "orchestrator.py"],
  },
};

// Compact 3-tier dimensions calibrated for top-to-bottom waterfall readability
export const TIER_DIMENSIONS: Record<TreeItemKind, { width: number; height: number }> = {
  root: { width: 224, height: 52 },
  domain: { width: 194, height: 54 },
  folder: { width: 184, height: 42 },
  file: { width: 178, height: 42 },
  symbol: { width: 168, height: 32 },
  more: { width: 132, height: 32 },
};

export function formatNowShort(): string {
  return new Date().toLocaleTimeString("en-GB", { hour12: false });
}

function normalizeFolderPath(filePath: string, domainId: string): string {
  const clean = filePath.replace(/\\/g, "/").replace(/^\/+/, "");
  if (!clean) {
    return domainId === "api" ? "routes/endpoints" : "workspace/general";
  }
  const slashIdx = clean.lastIndexOf("/");
  if (slashIdx === -1) return "root";

  const dir = clean
    .slice(0, slashIdx)
    .replace(/^backend\/azark_backend\//, "")
    .replace(/^frontend\/azark_frontend\//, "");
  return dir || "root";
}

function getFileBasename(filePath: string, fallback: string): string {
  const clean = filePath.replace(/\\/g, "/");
  const idx = clean.lastIndexOf("/");
  return idx >= 0 ? clean.slice(idx + 1) : clean || fallback;
}

/**
 * Finds the best matching codebase file/symbol item for a live stage or tool name.
 */
export function findMatchingItem(
  hierarchy: HierarchyIndex,
  stage: ExecutionStageId,
  toolName?: string
): InternalTreeItem | null {
  const hints = [
    ...(toolName ? [toolName.toLowerCase()] : []),
    ...STAGE_META[stage].hints.map((h) => h.toLowerCase()),
  ];

  for (const hint of hints) {
    if (!hint) continue;
    for (const item of hierarchy.searchableItems) {
      const title = item.title.toLowerCase();
      const path = (item.graphNode?.file_path || "").toLowerCase();
      const qn = (item.graphNode?.qualified_name || "").toLowerCase();
      if (title.includes(hint) || path.includes(hint) || qn.includes(hint)) {
        return item;
      }
    }
  }
  return null;
}

/**
 * Maps a live backend WebSocket event onto an execution stage and codebase target.
 */
export function mapWsEventToTrace(
  eventType: string,
  payload: Record<string, unknown>,
  hierarchy: HierarchyIndex
): LiveTraceEntry | null {
  const toolName = String(payload.tool_name || payload.tool || "");
  const stageRaw = String(payload.stage || "");
  const detailRaw = String(payload.detail || "");
  const combined = `${eventType} ${toolName} ${stageRaw} ${detailRaw}`.toLowerCase();

  let stage: ExecutionStageId | null = null;
  let badge = "";
  let detail = "";

  if (eventType === "security.approval_required" || eventType === "policy.approval_required") {
    stage = "POLICY";
    badge = "APPROVAL";
    detail = toolName ? `PolicyGate paused: ${toolName}` : "PolicyGate awaiting owner grant";
  } else if (eventType === "request.received") {
    stage = "INGRESS";
    badge = "INGRESS";
    detail = "Prompt received at Nexus Gateway";
  } else if (eventType === "routing.started" || eventType === "routing.completed") {
    stage = "ROUTING";
    badge = eventType === "routing.completed" ? "ROUTED" : "ROUTING";
    const route = String(payload.route || "LOCAL");
    detail = eventType === "routing.completed" ? `RAHC route locked [${route}]` : "Evaluating RAHC routing";
  } else if (eventType === "tool.invoked" || eventType === "operator.tool.invoked") {
    stage =
      combined.includes("memory") || combined.includes("qdrant") || combined.includes("kiwix")
        ? "MEMORY"
        : combined.includes("policy") || combined.includes("security")
          ? "POLICY"
          : "TOOL";
    badge = "TOOL CALL";
    detail = toolName ? `Executing ${toolName}` : "Executing workspace tool";
  } else if (eventType === "tool.completed" || eventType === "operator.tool.completed") {
    stage = "TOOL";
    badge = "TOOL OK";
    detail = toolName ? `Verified tool: ${toolName}` : "Tool execution complete";
  } else if (eventType === "inference.started") {
    stage = "ROUTING";
    badge = "LLM";
    detail = `Local inference (${String(payload.provider || "ollama")})`;
  } else if (eventType === "inference.completed") {
    stage = "VERIFY";
    badge = "VERIFY";
    detail = "Verifying evidence & delivering reply";
  } else if (eventType === "operator.task.progress") {
    if (combined.includes("memory") || combined.includes("rag") || combined.includes("qdrant")) {
      stage = "MEMORY";
    } else if (combined.includes("policy") || combined.includes("guard")) {
      stage = "POLICY";
    } else if (combined.includes("tool") || combined.includes("git") || combined.includes("shell")) {
      stage = "TOOL";
    } else if (combined.includes("verify")) {
      stage = "VERIFY";
    } else {
      stage = "ROUTING";
    }
    badge = stageRaw ? stageRaw.toUpperCase() : STAGE_META[stage].label;
    detail = detailRaw || "Executing operator cycle step";
  }

  if (!stage) return null;

  const meta = STAGE_META[stage];
  const matched = findMatchingItem(hierarchy, stage, toolName);

  return {
    id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
    ts: formatNowShort(),
    stage,
    badge,
    detail,
    domainId: meta.domainId,
    matchedTreeId: matched?.id ?? null,
    matchedGraphNode: matched?.graphNode,
    accentColor: meta.color,
  };
}

/**
 * Builds a deterministic 5-level waterfall hierarchy (Root -> Domain -> Folder -> File -> Symbols)
 * ordered along the live AZARK backend execution pipeline.
 */
export function buildHierarchyIndex(nodes: CodebaseGraphNode[]): HierarchyIndex {
  const items = new Map<string, InternalTreeItem>();
  const graphIdToTreeId = new Map<number, string>();

  items.set(ROOT_ID, {
    id: ROOT_ID,
    parentId: null,
    kind: "root",
    title: "AZARK OS",
    subtitle: `${nodes.length.toLocaleString()} indexed nodes`,
    badge: "CONTROL PLANE",
    accentColor: "#34D399",
    weight: Number.MAX_SAFE_INTEGER,
    children: [],
  });

  const domainSpecs = new Map<string, ArchitecturalIslandSpec>(
    ARCHITECTURAL_ISLANDS.map((spec) => [spec.id, spec])
  );

  const explicitFileByPath = new Map<string, CodebaseGraphNode>();
  const symbolNodes: CodebaseGraphNode[] = [];
  const standaloneNodes: CodebaseGraphNode[] = [];

  for (const node of nodes) {
    const lbl = node.label || "";
    if (lbl === "File" && node.file_path) {
      explicitFileByPath.set(node.file_path, node);
    } else if (STRUCTURAL_LABELS.has(lbl)) {
      continue;
    } else if (node.file_path) {
      symbolNodes.push(node);
    } else {
      standaloneNodes.push(node);
    }
  }

  const ensureDomain = (spec: ArchitecturalIslandSpec): InternalTreeItem => {
    const id = `domain:${spec.id}`;
    let entry = items.get(id);
    if (!entry) {
      entry = {
        id,
        parentId: ROOT_ID,
        kind: "domain",
        title: spec.label,
        accentColor: spec.color,
        weight: 0,
        children: [],
      };
      items.set(id, entry);
      items.get(ROOT_ID)!.children.push(id);
    }
    return entry;
  };

  const ensureFolder = (domain: InternalTreeItem, folderLabel: string): InternalTreeItem => {
    const id = `folder:${domain.id}:${folderLabel}`;
    let entry = items.get(id);
    if (!entry) {
      entry = {
        id,
        parentId: domain.id,
        kind: "folder",
        title: folderLabel,
        accentColor: domain.accentColor,
        weight: 0,
        children: [],
      };
      items.set(id, entry);
      domain.children.push(id);
    }
    return entry;
  };

  const ensureFile = (
    folder: InternalTreeItem,
    filePath: string,
    graphNode?: CodebaseGraphNode
  ): InternalTreeItem => {
    const id = `file:${folder.id}:${filePath}`;
    let entry = items.get(id);
    if (!entry) {
      const title = graphNode?.name || getFileBasename(filePath, filePath);
      entry = {
        id,
        parentId: folder.id,
        kind: "file",
        title,
        subtitle: graphNode ? `deg ${graphNode.degree}` : undefined,
        badge: "FILE",
        accentColor: folder.accentColor,
        weight: graphNode?.degree ?? 1,
        graphNode,
        children: [],
      };
      items.set(id, entry);
      folder.children.push(id);
      if (graphNode) {
        graphIdToTreeId.set(graphNode.id, id);
      }
    } else if (graphNode && !entry.graphNode) {
      entry.graphNode = graphNode;
      entry.weight += graphNode.degree;
      entry.subtitle = `deg ${graphNode.degree}`;
      graphIdToTreeId.set(graphNode.id, id);
    }
    return entry;
  };

  for (const [filePath, fileNode] of explicitFileByPath.entries()) {
    const spec = classifyNodeIsland(fileNode);
    const domain = ensureDomain(spec);
    const folderLabel = normalizeFolderPath(filePath, spec.id);
    const folder = ensureFolder(domain, folderLabel);
    ensureFile(folder, filePath, fileNode);
    folder.weight += Math.max(1, fileNode.degree);
    domain.weight += Math.max(1, fileNode.degree);
  }

  for (const sym of symbolNodes) {
    const fileNode = explicitFileByPath.get(sym.file_path);
    const spec = classifyNodeIsland(fileNode ?? sym);
    const domain = ensureDomain(spec);
    const folderLabel = normalizeFolderPath(sym.file_path, spec.id);
    const folder = ensureFolder(domain, folderLabel);
    const fileItem = ensureFile(folder, sym.file_path, fileNode);

    const symId = `sym:${sym.id}`;
    const displayName = sym.name || sym.qualified_name || `#${sym.id}`;
    const lineSubtitle = sym.start_line > 0 ? `L${sym.start_line}` : undefined;

    items.set(symId, {
      id: symId,
      parentId: fileItem.id,
      kind: "symbol",
      title: displayName,
      subtitle: lineSubtitle,
      badge: (sym.label || "SYM").toUpperCase(),
      accentColor: domain.accentColor,
      weight: sym.degree,
      graphNode: sym,
      children: [],
    });
    fileItem.children.push(symId);
    fileItem.weight += Math.max(1, sym.degree);
    folder.weight += Math.max(1, sym.degree);
    domain.weight += Math.max(1, sym.degree);
    graphIdToTreeId.set(sym.id, symId);
  }

  for (const node of standaloneNodes) {
    const spec = classifyNodeIsland(node);
    const domain = ensureDomain(spec);
    const folderLabel =
      node.label === "Route"
        ? "routes/endpoints"
        : node.label === "EnvVar"
          ? "config/env"
          : "symbols/shared";
    const folder = ensureFolder(domain, folderLabel);

    let title = node.name || node.qualified_name || `#${node.id}`;
    if (node.label === "Route" && node.qualified_name?.startsWith("__route__")) {
      const parts = node.qualified_name.split("__").filter(Boolean);
      if (parts.length >= 3) {
        title = `${parts[1]} ${parts.slice(2).join("__")}`;
      }
    }

    const symId = `sym:${node.id}`;
    items.set(symId, {
      id: symId,
      parentId: folder.id,
      kind: "symbol",
      title,
      badge: (node.label || "NODE").toUpperCase(),
      accentColor: domain.accentColor,
      weight: node.degree,
      graphNode: node,
      children: [],
    });
    folder.children.push(symId);
    folder.weight += Math.max(1, node.degree);
    domain.weight += Math.max(1, node.degree);
    graphIdToTreeId.set(node.id, symId);
  }

  const orderIndex = new Map<string, number>(
    WATERFALL_DOMAIN_ORDER.map((id, idx) => [`domain:${id}`, idx])
  );
  const root = items.get(ROOT_ID)!;
  root.children.sort((a, b) => (orderIndex.get(a) ?? 99) - (orderIndex.get(b) ?? 99));

  const searchableItems: InternalTreeItem[] = [];
  for (const item of items.values()) {
    if (item.id === ROOT_ID) continue;
    item.children.sort((a, b) => (items.get(b)?.weight ?? 0) - (items.get(a)?.weight ?? 0));

    if (item.kind === "domain") {
      const folderCount = item.children.length;
      const spec = domainSpecs.get(item.id.replace("domain:", ""));
      item.subtitle = `${folderCount} ${folderCount === 1 ? "folder" : "folders"}`;
      item.badge = spec ? spec.id.toUpperCase() : "DOMAIN";
    } else if (item.kind === "folder") {
      item.subtitle = `${item.children.length} ${item.children.length === 1 ? "item" : "items"}`;
      item.badge = "DIR";
    } else if (item.kind === "file" && item.children.length > 0) {
      item.subtitle = `${item.children.length} symbols`;
    }

    if (item.kind === "file" || item.kind === "symbol") {
      searchableItems.push(item);
    }
  }
  searchableItems.sort((a, b) => b.weight - a.weight);

  return { rootId: ROOT_ID, items, graphIdToTreeId, searchableItems };
}
