"use client";

import React, { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import ELK from "elkjs/lib/elk.bundled.js";
import {
  Background,
  BackgroundVariant,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import {
  Activity,
  ArrowDownLeft,
  ArrowUpRight,
  Crosshair,
  ExternalLink,
  FileCode2,
  FolderOpen,
  Layers,
  Play,
  Plus,
  RotateCcw,
  Send,
  X,
} from "lucide-react";
import type { CodebaseGraphNode } from "@/services/codebaseGraphApi";
import {
  buildDomainCanvasIndex,
  type DomainFileRecord,
  type DomainFolderRecord,
  type FileDependencyEdge,
} from "@/components/graph/domainCanvasHelpers";
import {
  buildHierarchyIndex,
  findMatchingItem,
  formatNowShort,
  mapWsEventToTrace,
  STAGE_META,
  STAGE_SEQUENCE,
  type ExecutionStageId,
  type LiveTraceEntry,
} from "@/components/graph/waterfallHelpers";
import { cn } from "@/lib/ui/cn";

export interface CodebaseTree2DEdgeInput {
  source: number;
  target: number;
  type: string;
}

export interface CodebaseTree2DProps {
  nodes: CodebaseGraphNode[];
  edges: CodebaseTree2DEdgeInput[];
  selectedNode: CodebaseGraphNode | null;
  searchQuery: string;
  loading?: boolean;
  locale: string;
  onSelectNode: (node: CodebaseGraphNode) => void;
}

interface LiveWsEventDetail {
  eventType?: string;
  payload?: Record<string, unknown>;
  ts?: string;
}

type FolderGroupData = {
  title: string;
  fileCount: number;
  totalFiles: number;
  accentColor: string;
  isDimmed: boolean;
};

type FileCardData = {
  fileKey: string;
  title: string;
  subtitle: string;
  accentColor: string;
  inCount: number;
  outCount: number;
  isSelected: boolean;
  isIncoming: boolean;
  isOutgoing: boolean;
  isSearchMatch: boolean;
  isDimmed: boolean;
  isLiveActive: boolean;
  liveBadge?: string;
  graphNode: CodebaseGraphNode;
};

type PortalCardData = {
  fileKey: string;
  title: string;
  targetDomainId: string;
  targetDomainLabel: string;
  accentColor: string;
  direction: "incoming" | "outgoing";
  edgeCount: number;
  graphNode: CodebaseGraphNode;
};

type FolderGroupFlowNode = Node<FolderGroupData, "folderGroup">;
type FileCardFlowNode = Node<FileCardData, "fileCard">;
type PortalCardFlowNode = Node<PortalCardData, "portalCard">;
type DomainCanvasFlowNode = FolderGroupFlowNode | FileCardFlowNode | PortalCardFlowNode;

// Shared ELK instance for hierarchical compound subflow layout
const elk = new ELK();

const FILE_CARD_W = 216;
const FILE_CARD_H = 54;
const PORTAL_CARD_W = 212;
const PORTAL_CARD_H = 50;
const DEFAULT_FOLDER_CAP = 6;
const DEFAULT_FILES_PER_FOLDER = 6;

function localizeDomainLabel(label: string, isFa: boolean): string {
  if (!isFa) return label;
  const translations: Record<string, string> = {
    "Operator & Agents": "اپراتورها و عامل‌ها",
    "API & Nexus Gateway": "API و دروازه نکسیس",
    "API & Network Routes": "API و مسیرهای شبکه",
    "Memory & RAG": "حافظه و بازیابی تقویت‌شده",
    "Security & PolicyGate": "امنیت و دروازه سیاست",
    "Tools, Voice & ATLAS": "ابزارها، صوت و اطلس",
    "Frontend Studio UI": "رابط کاربری استودیو",
    "Tests & Verification": "آزمون‌ها و راستی‌آزمایی",
    "Core Runtime": "زمان اجرای هسته",
  };
  return translations[label] ?? label;
}

const STAGE_ACTIVE_CLASSES: Record<ExecutionStageId, string> = {
  INGRESS: "border-accent-secondary/60 bg-accent-secondary/12 text-accent-secondary font-semibold",
  ROUTING: "border-primary/60 bg-[var(--az-accent-soft)] text-primary font-semibold",
  MEMORY: "border-accent-secondary/60 bg-accent-secondary/12 text-accent-secondary font-semibold",
  POLICY: "border-accent-warning/60 bg-accent-warning/12 text-accent-warning font-semibold",
  TOOL: "border-primary/60 bg-[var(--az-accent-soft)] text-primary font-semibold",
  VERIFY: "border-primary/60 bg-[var(--az-accent-soft)] text-primary font-semibold",
};

/**
 * Folder Subflow Container (Tree 2D containment inside focused domain canvas).
 */
const FolderGroupNodeView = memo(function FolderGroupNodeView({
  data,
}: NodeProps<FolderGroupFlowNode>) {
  return (
    <div
      className={cn(
        "relative h-full w-full rounded-2xl border bg-surface/90 transition-opacity duration-200",
        data.isDimmed ? "border-border-subtle/60 opacity-35" : "border-border-subtle"
      )}
    >
      <div className="flex items-center justify-between gap-2 border-b border-border-subtle px-3 py-2">
        <div className="flex min-w-0 items-center gap-1.5">
          <FolderOpen className="h-3.5 w-3.5 shrink-0" style={{ color: data.accentColor }} />
          <span
            title={data.title}
            className="truncate font-mono text-[11px] font-medium text-foreground"
          >
            {data.title}
          </span>
        </div>
        <span className="shrink-0 rounded border border-border-subtle bg-surface-elevated px-1.5 py-0.5 font-mono text-[9.5px] text-muted-foreground tabular-nums">
          {data.fileCount < data.totalFiles
            ? `${data.fileCount}/${data.totalFiles}`
            : data.totalFiles}
        </span>
      </div>
    </div>
  );
});

/**
 * File Node Card with Blast Radius highlighting (incoming callers vs outgoing deps).
 */
const FileCardNodeView = memo(function FileCardNodeView({
  data,
}: NodeProps<FileCardFlowNode>) {
  const borderClass = data.isSelected
    ? "border-primary bg-accent shadow-md ring-1 ring-primary/40"
    : data.isLiveActive
      ? "border-primary/80 bg-[var(--az-accent-soft-strong)] shadow-sm ring-1 ring-primary/30"
      : data.isIncoming
        ? "border-primary/70 bg-[var(--az-accent-soft)]"
        : data.isOutgoing
          ? "border-accent-secondary/70 bg-accent-secondary/10"
          : data.isSearchMatch
            ? "border-accent-warning/80 bg-accent-warning/10"
            : "border-border-subtle bg-card hover:border-border-strong hover:bg-surface-elevated";

  return (
    <div
      className={cn(
        "relative flex h-[54px] w-[216px] items-center justify-between gap-2 overflow-hidden rounded-xl border px-2.5 transition-all duration-150 cursor-pointer select-none",
        borderClass,
        data.isDimmed && !data.isSelected && !data.isLiveActive && "opacity-25"
      )}
    >
      {/* Left accent rail */}
      <span
        aria-hidden="true"
        className="absolute inset-y-0 start-0 w-[3px]"
        style={{
          backgroundColor: data.isSelected
            ? "var(--accent-primary)"
            : data.isIncoming
              ? "var(--accent-primary)"
              : data.isOutgoing
                ? "var(--accent-secondary)"
                : data.accentColor,
        }}
      />

      <Handle
        type="target"
        position={Position.Left}
        className="!h-1.5 !w-1.5 !border-0"
        style={{
          backgroundColor:
            data.isSelected || data.isIncoming ? "var(--accent-primary)" : "var(--border-strong)",
        }}
      />

      <div className="flex min-w-0 items-center gap-2 ps-0.5">
        <span className="relative flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-border-subtle bg-surface-elevated">
          <FileCode2
            className="h-3.5 w-3.5"
            style={{
              color: data.isOutgoing
                ? "var(--accent-secondary)"
                : data.isSelected || data.isIncoming
                  ? "var(--accent-primary)"
                  : data.accentColor,
            }}
          />
          {data.isLiveActive && (
            <span className="absolute -end-0.5 -top-0.5 h-2 w-2 rounded-full bg-primary animate-ping" />
          )}
        </span>

        <div className="min-w-0">
          <div
            title={data.title}
            className="truncate font-sans text-[12px] font-medium leading-4 text-foreground"
          >
            {data.title}
          </div>
          <div className="mt-0.5 truncate font-mono text-[9.5px] text-muted-foreground tabular-nums">
            {data.isLiveActive && data.liveBadge ? (
              <span className="font-semibold text-primary">● {data.liveBadge}</span>
            ) : (
              data.subtitle
            )}
          </div>
        </div>
      </div>

      {/* Compact degree counters */}
      <div className="flex shrink-0 flex-col items-end gap-0.5 font-mono text-[9px] tabular-nums">
        {data.inCount > 0 && (
          <span className="inline-flex items-center gap-0.5 text-primary" title="Incoming callers">
            <ArrowDownLeft className="h-2.5 w-2.5" />
            {data.inCount}
          </span>
        )}
        {data.outCount > 0 && (
          <span className="inline-flex items-center gap-0.5 text-accent-secondary" title="Outgoing imports/calls">
            <ArrowUpRight className="h-2.5 w-2.5" />
            {data.outCount}
          </span>
        )}
      </div>

      <Handle
        type="source"
        position={Position.Right}
        className="!h-1.5 !w-1.5 !border-0"
        style={{
          backgroundColor:
            data.isSelected || data.isOutgoing ? "var(--accent-secondary)" : "var(--border-strong)",
        }}
      />
    </div>
  );
});

/**
 * Cross-Domain External Portal Card (lets operator jump smoothly across domains).
 */
const PortalCardNodeView = memo(function PortalCardNodeView({
  data,
}: NodeProps<PortalCardFlowNode>) {
  const isIncoming = data.direction === "incoming";
  return (
    <div
      className={cn(
        "relative flex h-[50px] w-[212px] items-center justify-between gap-2 rounded-xl border border-dashed px-2.5 transition-colors cursor-pointer select-none",
        isIncoming
          ? "border-primary/60 bg-[var(--az-accent-soft)] hover:border-primary"
          : "border-accent-secondary/60 bg-accent-secondary/10 hover:border-accent-secondary"
      )}
    >
      <Handle
        type={isIncoming ? "source" : "target"}
        position={isIncoming ? Position.Right : Position.Left}
        className="!h-1.5 !w-1.5 !border-0"
        style={{ backgroundColor: isIncoming ? "var(--accent-primary)" : "var(--accent-secondary)" }}
      />
      <div className="min-w-0">
        <div className="flex items-center gap-1 font-mono text-[9px] uppercase tracking-wide text-muted-foreground">
          <span
            className="h-1.5 w-1.5 rounded-full"
            style={{ backgroundColor: data.accentColor }}
          />
          <span className="truncate">{data.targetDomainLabel}</span>
        </div>
        <div
          title={data.title}
          className="mt-0.5 truncate font-sans text-[11.5px] font-medium text-foreground"
        >
          {data.title}
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-1 font-mono text-[9.5px] text-ink-secondary">
        <span className="tabular-nums">×{data.edgeCount}</span>
        <ExternalLink className="h-3 w-3 opacity-75" />
      </div>
    </div>
  );
});

const NODE_TYPES = {
  folderGroup: FolderGroupNodeView,
  fileCard: FileCardNodeView,
  portalCard: PortalCardNodeView,
};

function CodebaseTree2DInner({
  nodes,
  edges,
  selectedNode,
  searchQuery,
  loading,
  locale,
  onSelectNode,
}: CodebaseTree2DProps) {
  const isFa = locale === "fa";
  const { fitView } = useReactFlow();

  const domainIndex = useMemo(() => buildDomainCanvasIndex(nodes, edges), [nodes, edges]);
  const traceHierarchy = useMemo(() => buildHierarchyIndex(nodes), [nodes]);

  // Focused domain state (defaults to Operator or first populated domain)
  const [activeDomainId, setActiveDomainId] = useState<string>("operator");
  const [folderLimit, setFolderLimit] = useState<number>(DEFAULT_FOLDER_CAP);
  const [filesPerFolder, setFilesPerFolder] = useState<number>(DEFAULT_FILES_PER_FOLDER);
  const [focusedFileKey, setFocusedFileKey] = useState<string | null>(null);
  const [liveTraceEnabled, setLiveTraceEnabled] = useState<boolean>(true);
  const [autoFollowLive, setAutoFollowLive] = useState<boolean>(false);

  // Live backend execution trace state
  const [activeTrace, setActiveTrace] = useState<LiveTraceEntry | null>(null);
  const [traceLog, setTraceLog] = useState<LiveTraceEntry[]>([]);
  const [visitedDomains, setVisitedDomains] = useState<Set<string>>(() => new Set<string>());
  const [visitedStages, setVisitedStages] = useState<Set<ExecutionStageId>>(
    () => new Set<ExecutionStageId>()
  );
  const [promptDraft, setPromptDraft] = useState("");

  // Computed ELK geometry cache (recomputed ONLY when visible domain slice changes)
  const [geometry, setGeometry] = useState<{
    folderBoxes: Map<string, { x: number; y: number; width: number; height: number }>;
    fileCoords: Map<string, { x: number; y: number }>;
    canvasBounds: { minX: number; maxX: number; minY: number; maxY: number };
  }>(() => ({
    folderBoxes: new Map(),
    fileCoords: new Map(),
    canvasBounds: { minX: 0, maxX: 800, minY: 0, maxY: 600 },
  }));

  const layoutRunIdRef = useRef(0);
  const pulseClearTimerRef = useRef<number | null>(null);
  const simTimersRef = useRef<number[]>([]);

  // Ensure activeDomainId always points to an existing populated domain
  if (domainIndex.domains.length > 0 && !domainIndex.domainById.has(activeDomainId)) {
    const preferred = domainIndex.domainById.get("operator")?.id ?? domainIndex.domains[0].id;
    setActiveDomainId(preferred);
  }

  // Sync focused domain & file when selectedNode changes externally (e.g. Sidebar search / Spotlight)
  const [prevSelectedNodeId, setPrevSelectedNodeId] = useState<string | null>(selectedNode?.id != null ? String(selectedNode.id) : null);
  const selectedNodeId = selectedNode?.id != null ? String(selectedNode.id) : null;
  if (selectedNodeId !== prevSelectedNodeId) {
    setPrevSelectedNodeId(selectedNodeId);
    if (selectedNodeId) {
      const numericNodeId = Number(selectedNodeId);
      const fKey = domainIndex.graphNodeIdToFileKey.get(Number.isFinite(numericNodeId) ? numericNodeId : -1);
      const fileRec = fKey ? domainIndex.filesByKey.get(fKey) : undefined;
      if (fKey && fileRec) {
        setFocusedFileKey(fKey);
        if (fileRec.domainId !== activeDomainId) {
          setActiveDomainId(fileRec.domainId);
          setFolderLimit(DEFAULT_FOLDER_CAP);
        }
      }
    }
  }

  const clearSimulationTimers = useCallback(() => {
    for (const tid of simTimersRef.current) {
      window.clearTimeout(tid);
    }
    simTimersRef.current = [];
  }, []);

  const recordTraceEntry = useCallback(
    (entry: LiveTraceEntry, ttlMs = 7000) => {
      setActiveTrace(entry);
      setTraceLog((prev) => [...prev.slice(-5), entry]);
      setVisitedDomains((prev) => {
        if (prev.has(entry.domainId)) return prev;
        const next = new Set(prev);
        next.add(entry.domainId);
        return next;
      });
      setVisitedStages((prev) => {
        if (prev.has(entry.stage)) return prev;
        const next = new Set(prev);
        next.add(entry.stage);
        return next;
      });

      if (autoFollowLive && domainIndex.domainById.has(entry.domainId)) {
        setActiveDomainId(entry.domainId);
      }

      if (pulseClearTimerRef.current !== null) {
        window.clearTimeout(pulseClearTimerRef.current);
      }
      pulseClearTimerRef.current = window.setTimeout(() => {
        setActiveTrace(null);
        pulseClearTimerRef.current = null;
      }, ttlMs);
    },
    [autoFollowLive, domainIndex]
  );

  const handleResetTrace = useCallback(() => {
    clearSimulationTimers();
    if (pulseClearTimerRef.current !== null) {
      window.clearTimeout(pulseClearTimerRef.current);
      pulseClearTimerRef.current = null;
    }
    setActiveTrace(null);
    setTraceLog([]);
    setVisitedDomains(new Set<string>());
    setVisitedStages(new Set<ExecutionStageId>());
  }, [clearSimulationTimers]);

  // Subscribe to decoupled live WS events from AzarkStreamContext
  useEffect(() => {
    if (!liveTraceEnabled) return;
    const onLiveWsEvent = (ev: Event) => {
      const detail = (ev as CustomEvent<LiveWsEventDetail>).detail;
      if (!detail?.eventType) return;
      const entry = mapWsEventToTrace(detail.eventType, detail.payload ?? {}, traceHierarchy);
      if (entry) {
        recordTraceEntry(entry);
      }
    };
    window.addEventListener("azark:ws:live-event", onLiveWsEvent);
    return () => window.removeEventListener("azark:ws:live-event", onLiveWsEvent);
  }, [liveTraceEnabled, recordTraceEntry, traceHierarchy]);

  useEffect(() => {
    return () => {
      clearSimulationTimers();
      if (pulseClearTimerRef.current !== null) {
        window.clearTimeout(pulseClearTimerRef.current);
      }
    };
  }, [clearSimulationTimers]);

  const handleDispatchLivePrompt = useCallback(
    (ev: React.FormEvent) => {
      ev.preventDefault();
      const text = promptDraft.trim();
      if (!text) return;
      handleResetTrace();
      setPromptDraft("");

      const seedMatched = findMatchingItem(traceHierarchy, "INGRESS");
      recordTraceEntry({
        id: `dispatch-${Date.now()}`,
        ts: formatNowShort(),
        stage: "INGRESS",
        badge: "DISPATCH",
        detail: text.length > 64 ? `${text.slice(0, 64)}…` : text,
        domainId: "api",
        matchedTreeId: seedMatched?.id ?? null,
        matchedGraphNode: seedMatched?.graphNode,
        accentColor: STAGE_META.INGRESS.color,
      });

      window.dispatchEvent(
        new CustomEvent("azark:live-trace:dispatch", {
          detail: { instruction: text },
        })
      );
    },
    [handleResetTrace, promptDraft, recordTraceEntry, traceHierarchy]
  );

  const handleSimulatePulse = useCallback(() => {
    handleResetTrace();
    const steps: Array<{ stage: ExecutionStageId; badge: string; detail: string; tool?: string }> = [
      { stage: "INGRESS", badge: "INGRESS", detail: "POST /api/operator/tasks -> Nexus Gateway" },
      { stage: "ROUTING", badge: "PLANNER", detail: "RAHC routing -> LOCAL_OPERATOR (Pydantic plan)" },
      { stage: "MEMORY", badge: "RAG", detail: "Context resolver -> Qdrant + Neo4j lookup" },
      { stage: "POLICY", badge: "POLICYGATE", detail: "TrustedExecutionRegistry fail-closed check" },
      { stage: "TOOL", badge: "TOOL CALL", detail: "ToolRegistry -> workspace_git_status", tool: "ToolRegistry" },
      { stage: "VERIFY", badge: "VERIFIED", detail: "Response verified & delivered to Command Center" },
    ];
    steps.forEach((st, idx) => {
      const tid = window.setTimeout(() => {
        const matched = findMatchingItem(traceHierarchy, st.stage, st.tool);
        recordTraceEntry(
          {
            id: `sim-${idx}-${Date.now()}`,
            ts: formatNowShort(),
            stage: st.stage,
            badge: st.badge,
            detail: st.detail,
            domainId: STAGE_META[st.stage].domainId,
            matchedTreeId: matched?.id ?? null,
            matchedGraphNode: matched?.graphNode,
            accentColor: STAGE_META[st.stage].color,
          },
          2600
        );
      }, idx * 800);
      simTimersRef.current.push(tid);
    });
  }, [handleResetTrace, recordTraceEntry, traceHierarchy]);

  // 1) Compute visible folders, files, and intra-domain dependency edges for the active domain
  const activeDomainSlice = useMemo(() => {
    const domain = domainIndex.domainById.get(activeDomainId);
    if (!domain) {
      return {
        domain: null,
        folders: [] as Array<{ folder: DomainFolderRecord; files: DomainFileRecord[] }>,
        visibleFileKeys: new Set<string>(),
        intraEdges: [] as FileDependencyEdge[],
        totalFolders: 0,
      };
    }

    const needle = searchQuery.trim().toLowerCase();
    const selectedFolderKey = focusedFileKey
      ? domainIndex.filesByKey.get(focusedFileKey)?.folderKey ?? null
      : null;

    // Prioritize folders containing the focused file or search matches
    const orderedFolderKeys = [...domain.folderKeys];
    if (selectedFolderKey && orderedFolderKeys.includes(selectedFolderKey)) {
      const idx = orderedFolderKeys.indexOf(selectedFolderKey);
      if (idx >= folderLimit) {
        orderedFolderKeys.splice(idx, 1);
        orderedFolderKeys.unshift(selectedFolderKey);
      }
    }

    const chosenFolderKeys = needle
      ? orderedFolderKeys
          .filter((fk) => {
            const folder = domainIndex.foldersByKey.get(fk);
            if (!folder) return false;
            if (folder.label.toLowerCase().includes(needle)) return true;
            return folder.fileKeys.some((fileK) => {
              const f = domainIndex.filesByKey.get(fileK);
              return Boolean(
                f &&
                  (f.title.toLowerCase().includes(needle) ||
                    f.filePath.toLowerCase().includes(needle))
              );
            });
          })
          .slice(0, Math.max(folderLimit, 8))
      : orderedFolderKeys.slice(0, folderLimit);

    const folders: Array<{ folder: DomainFolderRecord; files: DomainFileRecord[] }> = [];
    const visibleFileKeys = new Set<string>();

    for (const fKey of chosenFolderKeys) {
      const folder = domainIndex.foldersByKey.get(fKey);
      if (!folder) continue;

      let candidateFileKeys = folder.fileKeys;
      if (needle) {
        const matched = candidateFileKeys.filter((fk) => {
          const f = domainIndex.filesByKey.get(fk);
          return Boolean(
            f &&
              (f.title.toLowerCase().includes(needle) ||
                f.filePath.toLowerCase().includes(needle))
          );
        });
        if (matched.length > 0) candidateFileKeys = matched;
      }

      const picked = candidateFileKeys.slice(0, filesPerFolder);
      if (
        focusedFileKey &&
        folder.fileKeys.includes(focusedFileKey) &&
        !picked.includes(focusedFileKey)
      ) {
        picked[picked.length - 1] = focusedFileKey;
      }

      const fileRecords = picked
        .map((fk) => domainIndex.filesByKey.get(fk))
        .filter((f): f is DomainFileRecord => Boolean(f));

      if (fileRecords.length > 0) {
        folders.push({ folder, files: fileRecords });
        for (const f of fileRecords) visibleFileKeys.add(f.key);
      }
    }

    // Collect real file-to-file dependency edges between visible files in this domain
    const intraEdges: FileDependencyEdge[] = [];
    const seenEdgeIds = new Set<string>();
    for (const fileKey of visibleFileKeys) {
      const outEdges = domainIndex.outgoingByFileKey.get(fileKey) ?? [];
      for (const e of outEdges) {
        if (visibleFileKeys.has(e.targetKey) && !seenEdgeIds.has(e.id)) {
          seenEdgeIds.add(e.id);
          intraEdges.push(e);
        }
      }
    }

    return {
      domain,
      folders,
      visibleFileKeys,
      intraEdges,
      totalFolders: domain.folderKeys.length,
    };
  }, [activeDomainId, domainIndex, filesPerFolder, focusedFileKey, folderLimit, searchQuery]);

  // 2) Run ELK Compound Subflow layout ONLY when activeDomainSlice structure changes
  useEffect(() => {
    const runId = ++layoutRunIdRef.current;
    if (activeDomainSlice.folders.length === 0) {
      const t = setTimeout(() => {
        if (layoutRunIdRef.current !== runId) return;
        setGeometry({
          folderBoxes: new Map(),
          fileCoords: new Map(),
          canvasBounds: { minX: 0, maxX: 800, minY: 0, maxY: 600 },
        });
      }, 0);
      return () => clearTimeout(t);
    }

    const elkChildren = activeDomainSlice.folders.map(({ folder, files }) => ({
      id: folder.key,
      layoutOptions: {
        "elk.algorithm": "layered",
        "elk.direction": "DOWN",
        "elk.padding": "[top=42,left=14,bottom=14,right=14]",
        "elk.spacing.nodeNode": "12",
        "elk.layered.spacing.nodeNodeBetweenLayers": "24",
      },
      children: files.map((file) => ({
        id: file.key,
        width: FILE_CARD_W,
        height: FILE_CARD_H,
      })),
    }));

    // Cap edges passed into ELK routing to keep compound layout crisp and fast
    const elkEdges = activeDomainSlice.intraEdges.slice(0, 60).map((e) => ({
      id: e.id,
      sources: [e.sourceKey],
      targets: [e.targetKey],
    }));

    void elk
      .layout({
        id: `domain-compound-${activeDomainId}`,
        layoutOptions: {
          "elk.algorithm": "layered",
          "elk.direction": "RIGHT",
          "elk.hierarchyHandling": "INCLUDE_CHILDREN",
          "elk.spacing.nodeNode": "28",
          "elk.layered.spacing.nodeNodeBetweenLayers": "54",
          "elk.aspectRatio": "1.6",
        },
        children: elkChildren,
        edges: elkEdges,
      })
      .then((graph) => {
        if (runId !== layoutRunIdRef.current) return;
        const folderBoxes = new Map<string, { x: number; y: number; width: number; height: number }>();
        const fileCoords = new Map<string, { x: number; y: number }>();
        let minX = Number.POSITIVE_INFINITY;
        let maxX = Number.NEGATIVE_INFINITY;
        let minY = Number.POSITIVE_INFINITY;
        let maxY = Number.NEGATIVE_INFINITY;

        for (const folderNode of graph.children ?? []) {
          const fx = folderNode.x ?? 0;
          const fy = folderNode.y ?? 0;
          const fw = Math.max(folderNode.width ?? FILE_CARD_W + 28, FILE_CARD_W + 28);
          const fh = Math.max(folderNode.height ?? FILE_CARD_H + 56, FILE_CARD_H + 56);
          folderBoxes.set(folderNode.id, { x: fx, y: fy, width: fw, height: fh });

          minX = Math.min(minX, fx);
          maxX = Math.max(maxX, fx + fw);
          minY = Math.min(minY, fy);
          maxY = Math.max(maxY, fy + fh);

          for (const childFile of folderNode.children ?? []) {
            fileCoords.set(childFile.id, { x: childFile.x ?? 14, y: childFile.y ?? 42 });
          }
        }

        if (!Number.isFinite(minX)) {
          minX = 0;
          maxX = 800;
          minY = 0;
          maxY = 600;
        }

        setGeometry({
          folderBoxes,
          fileCoords,
          canvasBounds: { minX, maxX, minY, maxY },
        });

        window.requestAnimationFrame(() => {
          if (runId === layoutRunIdRef.current) {
            void fitView({ padding: 0.14, duration: 240, minZoom: 0.55, maxZoom: 1.05 });
          }
        });
      })
      .catch((err) => {
        console.error("[CodebaseTree2D] ELK compound subflow layout failed:", err);
      });
  }, [activeDomainId, activeDomainSlice, fitView]);

  // 3) Compute Blast Radius sets + Cross-Domain Portals for focusedFileKey
  const blastRadius = useMemo(() => {
    const incomingSet = new Set<string>();
    const outgoingSet = new Set<string>();
    const incomingPortals: Array<{ file: DomainFileRecord; edge: FileDependencyEdge }> = [];
    const outgoingPortals: Array<{ file: DomainFileRecord; edge: FileDependencyEdge }> = [];

    if (!focusedFileKey) {
      return { incomingSet, outgoingSet, incomingPortals, outgoingPortals };
    }

    const inEdges = domainIndex.incomingByFileKey.get(focusedFileKey) ?? [];
    for (const e of inEdges) {
      incomingSet.add(e.sourceKey);
      if (!activeDomainSlice.visibleFileKeys.has(e.sourceKey) && incomingPortals.length < 4) {
        const rec = domainIndex.filesByKey.get(e.sourceKey);
        if (rec) incomingPortals.push({ file: rec, edge: e });
      }
    }

    const outEdges = domainIndex.outgoingByFileKey.get(focusedFileKey) ?? [];
    for (const e of outEdges) {
      outgoingSet.add(e.targetKey);
      if (!activeDomainSlice.visibleFileKeys.has(e.targetKey) && outgoingPortals.length < 4) {
        const rec = domainIndex.filesByKey.get(e.targetKey);
        if (rec) outgoingPortals.push({ file: rec, edge: e });
      }
    }

    return { incomingSet, outgoingSet, incomingPortals, outgoingPortals };
  }, [activeDomainSlice.visibleFileKeys, domainIndex, focusedFileKey]);

  // 4) Build React Flow nodes (parents BEFORE children) & edges at 60fps
  const { flowNodes, flowEdges } = useMemo(() => {
    const needle = searchQuery.trim().toLowerCase();
    const hasBlastFocus = Boolean(
      focusedFileKey && activeDomainSlice.visibleFileKeys.has(focusedFileKey)
    );
    const liveMatchedFileKey = activeTrace?.matchedGraphNode
      ? domainIndex.graphNodeIdToFileKey.get(activeTrace.matchedGraphNode.id) ?? null
      : null;

    const outNodes: DomainCanvasFlowNode[] = [];
    const outEdges: Edge[] = [];

    // Emit Folder Subflow Containers first, followed by their File Card children
    for (const { folder, files } of activeDomainSlice.folders) {
      const box = geometry.folderBoxes.get(folder.key) ?? {
        x: 0,
        y: 0,
        width: FILE_CARD_W + 28,
        height: files.length * (FILE_CARD_H + 12) + 56,
      };

      const folderHasRelevantFile =
        !hasBlastFocus ||
        files.some(
          (f) =>
            f.key === focusedFileKey ||
            blastRadius.incomingSet.has(f.key) ||
            blastRadius.outgoingSet.has(f.key)
        );

      outNodes.push({
        id: folder.key,
        type: "folderGroup",
        position: { x: box.x, y: box.y },
        style: { width: box.width, height: box.height },
        zIndex: 0,
        selectable: false,
        data: {
          title: folder.label,
          fileCount: files.length,
          totalFiles: folder.fileKeys.length,
          accentColor: folder.accentColor,
          isDimmed: !folderHasRelevantFile,
        },
      });

      for (const file of files) {
        const relPos = geometry.fileCoords.get(file.key) ?? { x: 14, y: 42 };
        const isSelected = file.key === focusedFileKey;
        const isIncoming = blastRadius.incomingSet.has(file.key);
        const isOutgoing = blastRadius.outgoingSet.has(file.key);
        const isSearchMatch =
          Boolean(needle) &&
          (file.title.toLowerCase().includes(needle) ||
            file.filePath.toLowerCase().includes(needle));
        const isLiveActive = file.key === liveMatchedFileKey;
        const isDimmed =
          (hasBlastFocus && !isSelected && !isIncoming && !isOutgoing) ||
          (Boolean(needle) && !isSearchMatch);

        const inCount = (domainIndex.incomingByFileKey.get(file.key) ?? []).length;
        const outCount = (domainIndex.outgoingByFileKey.get(file.key) ?? []).length;

        outNodes.push({
          id: file.key,
          type: "fileCard",
          parentId: folder.key,
          position: relPos,
          zIndex: 10,
          selected: isSelected,
          data: {
            fileKey: file.key,
            title: file.title,
            subtitle:
              file.symbolCount > 0 ? `${file.symbolCount} symbols` : `deg ${file.weight}`,
            accentColor: file.accentColor,
            inCount,
            outCount,
            isSelected,
            isIncoming,
            isOutgoing,
            isSearchMatch,
            isDimmed,
            isLiveActive,
            liveBadge: isLiveActive ? activeTrace?.badge : undefined,
            graphNode: file.primaryGraphNode,
          },
        });
      }
    }

    // Intra-domain real dependency edges
    for (const dep of activeDomainSlice.intraEdges) {
      const isDirectIncoming = hasBlastFocus && dep.targetKey === focusedFileKey;
      const isDirectOutgoing = hasBlastFocus && dep.sourceKey === focusedFileKey;
      const isHighlighted = isDirectIncoming || isDirectOutgoing;

      // When no file is focused, show only subtle ambient wiring (capped for clarity)
      if (hasBlastFocus && !isHighlighted) {
        outEdges.push({
          id: dep.id,
          source: dep.sourceKey,
          target: dep.targetKey,
          type: "default",
          zIndex: 1,
          style: { stroke: "var(--border-subtle)", strokeWidth: 1, opacity: 0.45 },
        });
        continue;
      }

      const strokeColor = isDirectIncoming
        ? "var(--accent-primary)"
        : isDirectOutgoing
          ? "var(--accent-secondary)"
          : "var(--border-strong)";

      outEdges.push({
        id: dep.id,
        source: dep.sourceKey,
        target: dep.targetKey,
        type: "default",
        animated: isHighlighted,
        zIndex: isHighlighted ? 20 : 5,
        markerEnd: {
          type: MarkerType.ArrowClosed,
          width: 14,
          height: 14,
          color: strokeColor,
        },
        style: {
          stroke: strokeColor,
          strokeWidth: isHighlighted ? 2.1 : 1.15,
          opacity: isHighlighted ? 1 : 0.55,
        },
      });
    }

    // Cross-Domain External Portal cards & bridges for the selected file
    if (hasBlastFocus && focusedFileKey) {
      const { minX, maxX, minY, maxY } = geometry.canvasBounds;
      const midY = (minY + maxY) / 2;

      blastRadius.incomingPortals.forEach(({ file, edge }, idx) => {
        const portalId = `portal:in:${file.key}`;
        const y = midY - ((blastRadius.incomingPortals.length - 1) * 64) / 2 + idx * 64;
        const targetDomain = domainIndex.domainById.get(file.domainId);

        outNodes.push({
          id: portalId,
          type: "portalCard",
          position: { x: minX - PORTAL_CARD_W - 72, y },
          zIndex: 15,
          data: {
            fileKey: file.key,
            title: file.title,
            targetDomainId: file.domainId,
            targetDomainLabel: targetDomain?.label ?? file.domainId,
            accentColor: targetDomain?.color ?? "var(--accent-primary)",
            direction: "incoming",
            edgeCount: edge.count,
            graphNode: file.primaryGraphNode,
          },
        });
        outEdges.push({
          id: `portal-edge:in:${file.key}`,
          source: portalId,
          target: focusedFileKey,
          type: "default",
          animated: true,
          zIndex: 22,
          markerEnd: {
            type: MarkerType.ArrowClosed,
            width: 14,
            height: 14,
            color: "var(--accent-primary)",
          },
          style: { stroke: "var(--accent-primary)", strokeWidth: 1.8, strokeDasharray: "5 4" },
        });
      });

      blastRadius.outgoingPortals.forEach(({ file, edge }, idx) => {
        const portalId = `portal:out:${file.key}`;
        const y = midY - ((blastRadius.outgoingPortals.length - 1) * 64) / 2 + idx * 64;
        const targetDomain = domainIndex.domainById.get(file.domainId);

        outNodes.push({
          id: portalId,
          type: "portalCard",
          position: { x: maxX + 72, y },
          zIndex: 15,
          data: {
            fileKey: file.key,
            title: file.title,
            targetDomainId: file.domainId,
            targetDomainLabel: targetDomain?.label ?? file.domainId,
            accentColor: targetDomain?.color ?? "var(--accent-secondary)",
            direction: "outgoing",
            edgeCount: edge.count,
            graphNode: file.primaryGraphNode,
          },
        });
        outEdges.push({
          id: `portal-edge:out:${file.key}`,
          source: focusedFileKey,
          target: portalId,
          type: "default",
          animated: true,
          zIndex: 22,
          markerEnd: {
            type: MarkerType.ArrowClosed,
            width: 14,
            height: 14,
            color: "var(--accent-secondary)",
          },
          style: { stroke: "var(--accent-secondary)", strokeWidth: 1.8, strokeDasharray: "5 4" },
        });
      });
    }

    return { flowNodes: outNodes, flowEdges: outEdges };
  }, [
    activeDomainSlice,
    activeTrace,
    blastRadius,
    domainIndex,
    focusedFileKey,
    geometry,
    searchQuery,
  ]);

  const handleNodeClick = useCallback(
    (_ev: React.MouseEvent, node: DomainCanvasFlowNode) => {
      if (node.type === "fileCard") {
        setFocusedFileKey(node.data.fileKey);
        onSelectNode(node.data.graphNode);
      } else if (node.type === "portalCard") {
        // Jump seamlessly across domains to the external dependency target
        setActiveDomainId(node.data.targetDomainId);
        setFocusedFileKey(node.data.fileKey);
        setFolderLimit(DEFAULT_FOLDER_CAP);
        onSelectNode(node.data.graphNode);
      }
    },
    [onSelectNode]
  );

  const focusedFileRec = focusedFileKey ? domainIndex.filesByKey.get(focusedFileKey) ?? null : null;

  if (loading && nodes.length === 0) {
    return (
      <div className="flex h-full w-full items-center justify-center bg-canvas font-mono text-xs text-muted-foreground">
        {isFa ? "ساخت گراف زیرجریان دامنه..." : "Building domain subflow graph..."}
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 w-full overflow-hidden bg-canvas">
      {/* LEFT DOMAIN RAIL: Pick 1 domain at a time for crisp 80-100% zoom readability */}
      <aside className="flex w-52 shrink-0 flex-col border-e border-border-subtle bg-surface">
        <div className="flex items-center justify-between border-b border-border-subtle px-3 py-2 font-mono text-[10px] uppercase tracking-wider text-muted-foreground">
          <span className="inline-flex items-center gap-1.5">
            <Layers className="h-3 w-3 text-primary" />
            {isFa ? "دامنه‌های معماری" : "Domains"}
          </span>
          <span className="tabular-nums">{domainIndex.domains.length}</span>
        </div>

        <nav className="flex-1 space-y-1 overflow-y-auto p-2">
          {domainIndex.domains.map((dom) => {
            const isSelected = dom.id === activeDomainId;
            const isLiveHit = activeTrace?.domainId === dom.id;
            const isVisited = visitedDomains.has(dom.id);
            return (
              <button
                key={dom.id}
                type="button"
                onClick={() => {
                  setActiveDomainId(dom.id);
                  setFocusedFileKey(null);
                  setFolderLimit(DEFAULT_FOLDER_CAP);
                }}
                className={cn(
                  "flex w-full items-center justify-between gap-2 rounded-lg border px-2.5 py-2 text-start transition-colors cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
                  isSelected
                    ? "border-primary/60 bg-[var(--az-accent-soft)] text-foreground"
                    : isLiveHit
                      ? "border-primary/45 bg-[var(--az-accent-soft)] text-foreground"
                      : "border-transparent bg-transparent text-ink-secondary hover:border-border-subtle hover:bg-surface-elevated hover:text-foreground"
                )}
              >
                <div className="flex min-w-0 items-center gap-2">
                  <span
                    className={cn(
                      "h-2 w-2 shrink-0 rounded-full",
                      isLiveHit && "animate-ping"
                    )}
                    style={{
                      backgroundColor: isLiveHit ? "var(--accent-primary)" : dom.color,
                      opacity: isSelected || isLiveHit || isVisited ? 1 : 0.65,
                    }}
                  />
                  <div className="min-w-0">
                    <div className="truncate font-sans text-[11.5px] font-medium leading-4">
                      {localizeDomainLabel(dom.label, isFa)}
                    </div>
                    <div className="font-mono text-[9.5px] text-muted-foreground tabular-nums">
                      {dom.folderKeys.length} {isFa ? "پوشه" : "dirs"} · {dom.fileCount} {isFa ? "فایل" : "files"}
                    </div>
                  </div>
                </div>
              </button>
            );
          })}
        </nav>

        {/* Density & Live-Follow Controls */}
        <div className="space-y-1.5 border-t border-border-subtle p-2.5 font-mono text-[10px]">
          {activeDomainSlice.totalFolders > folderLimit && (
            <button
              type="button"
              onClick={() => setFolderLimit((n) => n + 4)}
              className="flex w-full items-center justify-center gap-1 rounded-lg border border-dashed border-border-strong bg-surface-elevated py-1.5 text-ink-secondary hover:border-primary hover:text-primary cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
            >
              <Plus className="h-3 w-3" />
              <span className="tabular-nums">
                +{activeDomainSlice.totalFolders - folderLimit}{" "}
                {isFa ? "پوشه دیگر" : "more folders"}
              </span>
            </button>
          )}
          <div className="flex items-center justify-between gap-1 text-muted-foreground">
            <span>{isFa ? "فایل/پوشه" : "Files/dir"}</span>
            <div className="flex items-center gap-1">
              {[4, 6, 10].map((cap) => (
                <button
                  key={cap}
                  type="button"
                  onClick={() => setFilesPerFolder(cap)}
                  className={cn(
                    "rounded border px-1.5 py-0.5 tabular-nums cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
                    filesPerFolder === cap
                      ? "border-primary/40 bg-[var(--az-accent-soft-strong)] text-primary"
                      : "border-transparent bg-surface-elevated text-muted-foreground hover:text-foreground"
                  )}
                >
                  {cap}
                </button>
              ))}
            </div>
          </div>
          <button
            type="button"
            onClick={() => setAutoFollowLive((v) => !v)}
            className={cn(
              "flex w-full items-center justify-between rounded-lg border px-2 py-1 transition-colors cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
              autoFollowLive
                ? "border-primary/50 bg-[var(--az-accent-soft)] text-primary"
                : "border-border-subtle bg-surface-elevated text-muted-foreground hover:border-border-strong hover:text-foreground"
            )}
          >
            <span>{isFa ? "دنبال کردن پالس" : "Auto-Follow Live"}</span>
            <span>{autoFollowLive ? "ON" : "OFF"}</span>
          </button>
        </div>
      </aside>

      {/* CENTER UNIFIED CANVAS: Compound Subflows + Dependency Blast Radius */}
      <div className="relative min-w-0 flex-1 bg-canvas">
        {/* Top Floating Controls: 6-Stage Execution Strip + Live Pulse + Fit */}
        <div className="pointer-events-none absolute inset-x-3 top-3 z-20 flex flex-col gap-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div
              dir="ltr"
              className="pointer-events-auto flex flex-wrap items-center gap-1 rounded-xl border border-border-subtle bg-popover/95 px-2 py-1 font-mono text-[10px] shadow-sm backdrop-blur-sm"
            >
              <Activity
                className={cn(
                  "me-1 h-3.5 w-3.5 shrink-0",
                  activeTrace ? "text-primary animate-pulse" : "text-muted-foreground"
                )}
              />
              {STAGE_SEQUENCE.map((st, idx) => {
                const meta = STAGE_META[st];
                const isCurrent = activeTrace?.stage === st;
                const isDone = visitedStages.has(st);
                return (
                  <React.Fragment key={st}>
                    {idx > 0 && <span className="text-muted-foreground/70">→</span>}
                    <button
                      type="button"
                      onClick={() => {
                        setActiveDomainId(meta.domainId);
                        const matched = findMatchingItem(traceHierarchy, st);
                        if (matched?.graphNode) onSelectNode(matched.graphNode);
                      }}
                      className={cn(
                        "rounded-md border px-1.5 py-0.5 text-[9.5px] transition-colors cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
                        isCurrent
                          ? STAGE_ACTIVE_CLASSES[st]
                          : isDone
                            ? "border-border-strong/60 bg-surface-elevated text-foreground"
                            : "border-transparent text-muted-foreground hover:bg-surface-elevated hover:text-foreground"
                      )}
                    >
                      {meta.label}
                    </button>
                  </React.Fragment>
                );
              })}
            </div>

            <div className="pointer-events-auto flex items-center gap-1.5 font-mono text-[10px]">
              <button
                type="button"
                onClick={() => setLiveTraceEnabled((v) => !v)}
                className={cn(
                  "inline-flex h-7 items-center gap-1.5 rounded-lg border px-2.5 transition-colors cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
                  liveTraceEnabled
                    ? "border-primary/50 bg-[var(--az-accent-soft)] text-primary"
                    : "border-border-subtle bg-popover/95 text-muted-foreground hover:border-border-strong hover:text-foreground"
                )}
              >
                <span
                  className={cn(
                    "h-1.5 w-1.5 rounded-full",
                    liveTraceEnabled ? "bg-primary animate-pulse" : "bg-border-strong"
                  )}
                />
                <span>{isFa ? "زنده" : "Live"}</span>
              </button>

              <button
                type="button"
                onClick={handleSimulatePulse}
                className="inline-flex h-7 items-center gap-1 rounded-lg border border-border-subtle bg-popover/95 px-2.5 text-ink-secondary hover:border-primary/60 hover:text-primary cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              >
                <Play className="h-3 w-3" />
                <span>{isFa ? "تست جریان" : "Test Pulse"}</span>
              </button>

              {(activeTrace || traceLog.length > 0) && (
                <button
                  type="button"
                  onClick={handleResetTrace}
                  title="Clear live trace highlights"
                  className="inline-flex h-7 w-7 items-center justify-center rounded-lg border border-border-subtle bg-popover/95 text-muted-foreground hover:border-border-strong hover:text-foreground cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                >
                  <RotateCcw className="h-3 w-3" />
                </button>
              )}

              <button
                type="button"
                onClick={() =>
                  void fitView({ padding: 0.14, duration: 240, minZoom: 0.55, maxZoom: 1.05 })
                }
                className="inline-flex h-7 items-center gap-1 rounded-lg border border-border-subtle bg-popover/95 px-2.5 text-ink-secondary hover:border-primary/60 hover:text-primary cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              >
                <span>{isFa ? "تطبیق" : "Fit"}</span>
              </button>
            </div>
          </div>

          {/* Blast Radius HUD Pill (appears when a file is focused) */}
          {focusedFileRec && (
            <div
              dir="ltr"
              className="pointer-events-auto inline-flex max-w-2xl items-center gap-2 self-start rounded-lg border border-primary/45 bg-popover/95 px-2.5 py-1 font-mono text-[10px] text-foreground shadow-sm backdrop-blur-sm"
            >
              <Crosshair className="h-3 w-3 shrink-0 text-primary" />
              <span className="truncate font-semibold">{focusedFileRec.title}</span>
              <span className="text-primary tabular-nums">
                ← {blastRadius.incomingSet.size} callers
              </span>
              <span className="text-accent-secondary tabular-nums">
                → {blastRadius.outgoingSet.size} deps
              </span>
              {(blastRadius.incomingPortals.length > 0 ||
                blastRadius.outgoingPortals.length > 0) && (
                <span className="text-muted-foreground tabular-nums">
                  · {blastRadius.incomingPortals.length + blastRadius.outgoingPortals.length}{" "}
                  portals
                </span>
              )}
              <button
                type="button"
                onClick={() => setFocusedFileKey(null)}
                title="Clear blast radius focus"
                className="ms-1 inline-flex h-4 w-4 items-center justify-center rounded hover:bg-surface-elevated cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              >
                <X className="h-3 w-3 text-muted-foreground" />
              </button>
            </div>
          )}
        </div>

        {/* Bottom-Center Live Prompt Dispatch Capsule */}
        <form
          onSubmit={handleDispatchLivePrompt}
          className="pointer-events-auto absolute bottom-3 left-1/2 z-20 flex w-[min(480px,calc(100%-10rem))] -translate-x-1/2 items-center gap-2 rounded-full border border-border-subtle bg-popover/95 py-1.5 pe-1.5 ps-3.5 shadow-lg backdrop-blur-md focus-within:border-primary focus-within:ring-2 focus-within:ring-primary/25"
        >
          <input
            type="text"
            dir="auto"
            value={promptDraft}
            onChange={(ev) => setPromptDraft(ev.target.value)}
            placeholder={
              isFa
                ? "پرامپت بفرست و مسیر زنده بک‌اند را روی دامنه‌ها ببین..."
                : "Send a prompt to watch live backend execution across domains..."
            }
            className="h-7 min-w-0 flex-1 bg-transparent font-sans text-xs text-foreground placeholder:text-muted-foreground focus:outline-none"
          />
          <button
            type="submit"
            disabled={!promptDraft.trim()}
            className="inline-flex h-7 items-center gap-1.5 rounded-full bg-primary px-3 font-mono text-[10px] font-semibold text-primary-foreground transition-opacity hover:opacity-90 disabled:opacity-40 cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
          >
            <Send className="h-3 w-3" />
            <span>{isFa ? "اجرا" : "Run"}</span>
          </button>
        </form>

        <ReactFlow
          nodes={flowNodes}
          edges={flowEdges}
          nodeTypes={NODE_TYPES}
          onNodeClick={handleNodeClick}
          onPaneClick={() => setFocusedFileKey(null)}
          nodesDraggable={false}
          nodesConnectable={false}
          elementsSelectable
          minZoom={0.35}
          maxZoom={1.6}
          proOptions={{ hideAttribution: true }}
          className="bg-canvas"
        >
          <Background variant={BackgroundVariant.Dots} gap={24} size={1} color="var(--border-subtle)" />
          <Controls
            showInteractive={false}
            className="!rounded-lg !border !border-border-subtle !bg-popover !shadow-md [&>button]:!border-border-subtle [&>button]:!bg-popover [&>button]:!text-foreground [&>button:hover]:!bg-surface-elevated [&>button:focus-visible]:!outline-2 [&>button:focus-visible]:!outline-offset-2 [&>button:focus-visible]:!outline-primary"
          />
          <MiniMap
            pannable
            zoomable
            nodeColor={(n) => {
              if (n.type === "folderGroup") return "var(--bg-surface-elevated)";
              if (n.type === "portalCard") return "var(--accent-secondary)";
              const d = n.data as FileCardData | undefined;
              if (d?.isSelected || d?.isLiveActive) return "var(--accent-primary)";
              return d?.accentColor || "var(--border-strong)";
            }}
            maskColor="var(--az-overlay-bg)"
            className="!rounded-xl !border !border-border-subtle !bg-popover/95 !shadow-md"
          />
        </ReactFlow>
      </div>
    </div>
  );
}

export default function CodebaseTree2D(props: CodebaseTree2DProps) {
  return (
    <ReactFlowProvider>
      <CodebaseTree2DInner {...props} />
    </ReactFlowProvider>
  );
}
