"use client";

import dynamic from "next/dynamic";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowDownLeft,
  ArrowUpRight,
  Code2,
  FileCode2,
  Filter,
  Loader2,
  Network,
  Power,
  RefreshCw,
  RotateCcw,
  Save,
  Search,
  X,
} from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { SearchCommand, type CommandSection } from "@/components/search-command";
import { SegmentedControl } from "@/components/segmented-control";
import { SplitButton } from "@/components/split-button";
import {
  EmptyPlaceholder,
  InlineAlert,
  StatusBadge,
} from "@/components/ui/primitives";
import { Button } from "@/components/ui/button";
import {
  fetchCodebaseGraph,
  fetchCodebaseSnippet,
  saveCodebaseFileEdit,
  triggerCodebaseReindex,
  type CodebaseGraphNode,
  type CodebaseGraphResponse,
  type CodebaseSnippetResponse,
} from "@/services/codebaseGraphApi";
import {
  buildMacroGraphSummary,
  formatCompactCount,
  limitCodebaseGraph,
  splitFilePath,
  type MacroGraphSummary,
} from "@/components/graph/codeSynapseHelpers";
import {
  buildHierarchyIndex,
  mapWsEventToTrace,
  type ExecutionStageId,
} from "@/components/graph/waterfallHelpers";
import CodeSynapseCanvas2D from "@/components/graph/CodeSynapseCanvas2D";

const SigmaGraphCanvas = dynamic(() => import("@/components/graph/SigmaGraphCanvas"), {
  ssr: false,
  loading: () => (
    <div className="flex min-h-0 flex-1 items-center justify-center text-sm text-muted-foreground" role="status">
      Preparing WebGL renderer...
    </div>
  ),
});

type EngineState = "standby" | "loading" | "lightweight" | "webgl";
type SynapseView = "macro" | "synapse" | "full";
type DetailTab = "synapses" | "source";

interface LiveWsEventDetail {
  eventType?: string;
  payload?: Record<string, unknown>;
}

interface Neighbor {
  node: CodebaseGraphNode;
  edgeType: string;
}

const STAGE_LABELS: Record<ExecutionStageId, string> = {
  INGRESS: "INGRESS",
  ROUTING: "PLAN",
  MEMORY: "MEMORY",
  POLICY: "POLICYGATE",
  TOOL: "TOOL CALL",
  VERIFY: "VERIFY",
};

function getConnections(
  graph: CodebaseGraphResponse | null,
  selected: CodebaseGraphNode | null
): { incoming: Neighbor[]; outgoing: Neighbor[] } {
  const incoming: Neighbor[] = [];
  const outgoing: Neighbor[] = [];
  if (!graph || !selected) return { incoming, outgoing };
  const byId = new Map(graph.nodes.map((node) => [node.id, node]));
  for (const edge of graph.edges) {
    if (edge.source === selected.id) {
      const target = byId.get(edge.target);
      if (target) outgoing.push({ node: target, edgeType: edge.type });
    } else if (edge.target === selected.id) {
      const source = byId.get(edge.source);
      if (source) incoming.push({ node: source, edgeType: edge.type });
    }
  }
  return { incoming, outgoing };
}

function localizeLabel(label: string, isFa: boolean): string {
  if (!isFa) return label;
  const translations: Record<string, string> = {
    File: "فایل",
    Class: "کلاس",
    Function: "تابع",
    Method: "متد",
    Interface: "رابط",
    Route: "مسیر",
    Variable: "متغیر",
    Type: "نوع",
  };
  return translations[label] ?? label;
}

function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}

export default function CodeSynapseWorkspace() {
  const { locale, isRtl } = useAzarkLocale();
  const isFa = locale === "fa";
  const [engine, setEngine] = useState<EngineState>("standby");
  const [view, setView] = useState<SynapseView>("macro");
  const [macroSummary, setMacroSummary] = useState<MacroGraphSummary | null>(null);
  const [synapseGraph, setSynapseGraph] = useState<CodebaseGraphResponse | null>(null);
  const [fullGraph, setFullGraph] = useState<CodebaseGraphResponse | null>(null);
  const [selectedNode, setSelectedNode] = useState<CodebaseGraphNode | null>(null);
  const [detailTab, setDetailTab] = useState<DetailTab>("synapses");
  const [isFiltersOpen, setIsFiltersOpen] = useState(false);
  const [selectedNodeTypes, setSelectedNodeTypes] = useState<string[] | null>(null);
  const [selectedEdgeTypes, setSelectedEdgeTypes] = useState<string[] | null>(null);
  const [showLabels, setShowLabels] = useState(true);
  const [showBuiltins, setShowBuiltins] = useState(false);
  const [layoutVersion, setLayoutVersion] = useState(0);
  const [isSearchOpen, setIsSearchOpen] = useState(false);
  const [searchMatches, setSearchMatches] = useState<CodebaseGraphNode[]>([]);
  const [isSearching, setIsSearching] = useState(false);
  const [isReindexing, setIsReindexing] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [snippet, setSnippet] = useState<CodebaseSnippetResponse | null>(null);
  const [snippetContent, setSnippetContent] = useState("");
  const [snippetLoading, setSnippetLoading] = useState(false);
  const [snippetError, setSnippetError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [livePulseEnabled, setLivePulseEnabled] = useState(false);
  const [liveStage, setLiveStage] = useState<ExecutionStageId | null>(null);
  const graphControllersRef = useRef(new Set<AbortController>());
  const snippetControllerRef = useRef<AbortController | null>(null);

  const abortGraphRequests = useCallback(() => {
    graphControllersRef.current.forEach((controller) => controller.abort());
    graphControllersRef.current.clear();
  }, []);

  useEffect(() => () => abortGraphRequests(), [abortGraphRequests]);

  const requestGraph = useCallback(async (params: Parameters<typeof fetchCodebaseGraph>[0]) => {
    const controller = new AbortController();
    graphControllersRef.current.add(controller);
    try {
      return await fetchCodebaseGraph({ ...params, signal: controller.signal });
    } finally {
      graphControllersRef.current.delete(controller);
    }
  }, []);

  const igniteLightweight = useCallback(async () => {
    abortGraphRequests();
    setEngine("loading");
    setView("macro");
    setError(null);
    setMessage(null);
    setSelectedNode(null);
    setSynapseGraph(null);
    setFullGraph(null);
    try {
      const response = await requestGraph({ mode: "architecture" });
      setMacroSummary(buildMacroGraphSummary(response));
      setEngine("lightweight");
    } catch (requestError) {
      if (isAbortError(requestError)) return;
      setEngine("standby");
      setError(requestError instanceof Error ? requestError.message : isFa ? "بارگذاری گراف کدبیس ناموفق بود." : "Failed to load the codebase graph.");
    }
  }, [abortGraphRequests, isFa, requestGraph]);

  const igniteFullWebgl = useCallback(async () => {
    abortGraphRequests();
    setEngine("loading");
    setView("full");
    setError(null);
    setMessage(null);
    setSelectedNode(null);
    setFullGraph(null);
    try {
      const response = await requestGraph({ mode: "full" });
      setMacroSummary(buildMacroGraphSummary(response));
      setFullGraph(response);
      setEngine("webgl");
    } catch (requestError) {
      if (isAbortError(requestError)) return;
      setView("macro");
      setEngine(macroSummary ? "lightweight" : "standby");
      setError(requestError instanceof Error ? requestError.message : isFa ? "راه‌اندازی گراف کامل ناموفق بود." : "Failed to load the full graph.");
    }
  }, [abortGraphRequests, isFa, macroSummary, requestGraph]);

  const releaseEngine = useCallback(() => {
    abortGraphRequests();
    snippetControllerRef.current?.abort();
    snippetControllerRef.current = null;
    setEngine("standby");
    setView("macro");
    setMacroSummary(null);
    setSynapseGraph(null);
    setFullGraph(null);
    setSelectedNode(null);
    setDetailTab("synapses");
    setLivePulseEnabled(false);
    setLiveStage(null);
    setSearchMatches([]);
    setSnippet(null);
    setSnippetContent("");
    setSnippetError(null);
    setMessage(null);
    setError(null);
  }, [abortGraphRequests]);

  const openSynapse = useCallback(async (node: CodebaseGraphNode) => {
    if (engine === "standby" || engine === "loading") return;
    abortGraphRequests();
    setSelectedNode(node);
    setDetailTab("synapses");
    setView("synapse");
    setEngine("loading");
    setSynapseGraph(null);
    setFullGraph(null);
    setError(null);
    setMessage(null);
    try {
      const response = await requestGraph({
        mode: "full",
        focusId: node.id,
        hops: 2,
        maxNodes: 220,
        maxEdges: 700,
      });
      setSynapseGraph(limitCodebaseGraph(response, 180, 600));
      setEngine("lightweight");
    } catch (requestError) {
      if (isAbortError(requestError)) return;
      setView("macro");
      setEngine(macroSummary ? "lightweight" : "standby");
      setError(requestError instanceof Error ? requestError.message : isFa ? "بارگذاری همسایگی گره ناموفق بود." : "Failed to load the selected node's neighborhood.");
    }
  }, [abortGraphRequests, engine, isFa, macroSummary, requestGraph]);

  const handleViewChange = useCallback((value: string) => {
    if (engine === "standby" || engine === "loading") return;
    if (value === "macro") {
      abortGraphRequests();
      setFullGraph(null);
      setSynapseGraph(null);
      setView("macro");
      setEngine("lightweight");
      setError(null);
      return;
    }
    if (value === "synapse") {
      if (!selectedNode) {
        setError(isFa ? "ابتدا یک گره را با جستجو انتخاب کنید." : "Search for a node before opening its Synapse view.");
        return;
      }
      void openSynapse(selectedNode);
      return;
    }
    if (value === "full") {
      if (fullGraph) {
        setView("full");
        setEngine("webgl");
      } else {
        void igniteFullWebgl();
      }
    }
  }, [abortGraphRequests, engine, fullGraph, igniteFullWebgl, isFa, openSynapse, selectedNode]);

  const activeGraph = view === "full" ? fullGraph : view === "synapse" ? synapseGraph : null;
  const nodeTypes = useMemo(() => {
    if (view === "full" && fullGraph) {
      return [...new Set(fullGraph.nodes.map((node) => node.label))].sort();
    }
    if (view === "synapse" && synapseGraph) {
      return [...new Set(synapseGraph.nodes.map((node) => node.label))].sort();
    }
    return macroSummary?.nodeTypes ?? [];
  }, [fullGraph, macroSummary, synapseGraph, view]);
  const edgeTypes = useMemo(() => {
    if (view === "full" && fullGraph) {
      return [...new Set(fullGraph.edges.map((edge) => edge.type))].sort();
    }
    if (view === "synapse" && synapseGraph) {
      return [...new Set(synapseGraph.edges.map((edge) => edge.type))].sort();
    }
    return macroSummary?.edgeTypes ?? [];
  }, [fullGraph, macroSummary, synapseGraph, view]);
  const visibleNodeTypes = selectedNodeTypes ?? nodeTypes;
  const visibleEdgeTypes = selectedEdgeTypes ?? edgeTypes;
  const connections = useMemo(
    () => getConnections(activeGraph, selectedNode),
    [activeGraph, selectedNode]
  );
  const representativeNodes = useMemo(
    () => macroSummary?.domains.flatMap((domain) => Object.values(domain.representatives)) ?? [],
    [macroSummary]
  );
  const traceHierarchy = useMemo(
    () => buildHierarchyIndex(representativeNodes),
    [representativeNodes]
  );

  const searchSections = useMemo<CommandSection[]>(() => [{
    id: "code-neurons",
    heading: isFa ? "گره‌های کد" : "Code neurons",
    items: searchMatches.map((node) => ({
      id: String(node.id),
      label: node.name || node.qualified_name || `#${node.id}`,
      hint: `${node.label} · ${node.file_path}${node.start_line > 0 ? `:${node.start_line}` : ""}`,
      keywords: node.qualified_name,
      icon: <Code2 className="size-4" />,
    })),
  }], [isFa, searchMatches]);

  const runNodeSearch = useCallback(async (query: string) => {
    if (engine === "standby" || engine === "loading") return;
    setIsSearching(true);
    setError(null);
    try {
      const response = await requestGraph({
        mode: "architecture",
        search: query,
        maxNodes: 24,
      });
      setSearchMatches(response.nodes);
    } catch (requestError) {
      if (!isAbortError(requestError)) {
        setError(requestError instanceof Error ? requestError.message : isFa ? "جستجوی گره ناموفق بود." : "Node search failed.");
      }
    } finally {
      setIsSearching(false);
    }
  }, [engine, isFa, requestGraph]);

  const handleSearchSelection = useCallback((itemId: string) => {
    const node = searchMatches.find((match) => String(match.id) === itemId);
    if (node) void openSynapse(node);
  }, [openSynapse, searchMatches]);

  const loadSnippet = useCallback(async (node: CodebaseGraphNode, fullFile = false) => {
    if (!node.file_path) {
      setSnippet(null);
      setSnippetContent("");
      return;
    }
    snippetControllerRef.current?.abort();
    const controller = new AbortController();
    snippetControllerRef.current = controller;
    setSnippetLoading(true);
    setSnippetError(null);
    try {
      const response = await fetchCodebaseSnippet({
        filePath: node.file_path,
        startLine: node.start_line,
        endLine: node.end_line,
        fullFile,
        signal: controller.signal,
      });
      if (!controller.signal.aborted) {
        setSnippet(response);
        setSnippetContent(response.content);
      }
    } catch (requestError) {
      if (!controller.signal.aborted) {
        setSnippet(null);
        setSnippetContent("");
        setSnippetError(requestError instanceof Error ? requestError.message : isFa ? "خواندن فایل منبع ناموفق بود." : "Unable to load source file.");
      }
    } finally {
      if (snippetControllerRef.current === controller) {
        snippetControllerRef.current = null;
        setSnippetLoading(false);
      }
    }
  }, [isFa]);

  const handleDetailTabChange = (value: string) => {
    const nextTab = value as DetailTab;
    setDetailTab(nextTab);
    if (nextTab === "source" && selectedNode && canOperate) {
      void loadSnippet(selectedNode);
    } else {
      snippetControllerRef.current?.abort();
      snippetControllerRef.current = null;
    }
  };

  const saveEdit = useCallback(async () => {
    if (
      !snippet?.editable ||
      !selectedNode ||
      snippet.file_path !== selectedNode.file_path ||
      snippetContent === snippet.content ||
      isSaving
    ) return;
    setIsSaving(true);
    setError(null);
    try {
      const result = await saveCodebaseFileEdit({
        file_path: snippet.file_path,
        content: snippetContent,
      });
      setSnippet({ ...snippet, content: snippetContent });
      setMessage(isFa
        ? `ذخیره شد (${result.bytes_written} بایت، ${result.total_lines} خط).`
        : `Saved ${result.file_path} (${result.bytes_written} bytes, ${result.total_lines} lines).`);
    } catch (saveError) {
      setError(saveError instanceof Error ? saveError.message : isFa ? "ذخیره ویرایش ناموفق بود." : "Failed to save source edit.");
    } finally {
      setIsSaving(false);
    }
  }, [isFa, isSaving, selectedNode, snippet, snippetContent]);

  const reindexCodebase = useCallback(async () => {
    if (engine === "standby" || engine === "loading" || isReindexing) return;
    setIsReindexing(true);
    setError(null);
    setMessage(null);
    try {
      await triggerCodebaseReindex("incremental");
      setMessage(isFa ? "نمایه‌سازی مجدد درخواست شد." : "Codebase re-index requested.");
      if (view === "full") {
        await igniteFullWebgl();
      } else {
        await igniteLightweight();
      }
    } catch (reindexError) {
      setError(reindexError instanceof Error ? reindexError.message : isFa ? "نمایه‌سازی مجدد ناموفق بود." : "Codebase re-index failed.");
    } finally {
      setIsReindexing(false);
    }
  }, [engine, igniteFullWebgl, igniteLightweight, isFa, isReindexing, view]);

  useEffect(() => {
    if (engine === "standby" || !livePulseEnabled) return;
    const onLiveEvent = (event: Event) => {
      const detail = (event as CustomEvent<LiveWsEventDetail>).detail;
      if (!detail?.eventType) return;
      const entry = mapWsEventToTrace(
        detail.eventType,
        detail.payload ?? {},
        traceHierarchy
      );
      if (entry) setLiveStage(entry.stage);
    };
    window.addEventListener("azark:ws:live-event", onLiveEvent);
    return () => window.removeEventListener("azark:ws:live-event", onLiveEvent);
  }, [engine, livePulseEnabled, traceHierarchy]);

  const toggleNodeType = (nodeType: string) => {
    const current = new Set(visibleNodeTypes);
    if (current.has(nodeType)) current.delete(nodeType);
    else current.add(nodeType);
    setSelectedNodeTypes([...current]);
  };
  const toggleEdgeType = (edgeType: string) => {
    const current = new Set(visibleEdgeTypes);
    if (current.has(edgeType)) current.delete(edgeType);
    else current.add(edgeType);
    setSelectedEdgeTypes([...current]);
  };

  const modeOptions = [
    { value: "macro", label: isFa ? "Macro (معماری)" : "Macro", id: "code-synapse-tab-macro", controls: "code-synapse-panel" },
    { value: "synapse", label: isFa ? "Synapse (۱–۲ پرش)" : "Synapse (1–2 Hop)", id: "code-synapse-tab-synapse", controls: "code-synapse-panel" },
    { value: "full", label: isFa ? "Full WebGL (شبکه کامل)" : "Full WebGL", id: "code-synapse-tab-full", controls: "code-synapse-panel" },
  ];
  const canOperate = engine !== "standby" && engine !== "loading";
  const stats = view === "full" && fullGraph
    ? fullGraph.stats
    : macroSummary
      ? { total_nodes: macroSummary.indexedNodeCount, total_edges: macroSummary.indexedEdgeCount }
      : null;
  const activeSnippet = snippet?.file_path === selectedNode?.file_path ? snippet : null;
  const selectedPathParts = useMemo(
    () => (selectedNode ? splitFilePath(selectedNode.file_path) : null),
    [selectedNode]
  );

  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden bg-canvas text-foreground">
      <style>{`
        @keyframes azark-synapse-drawer-in-ltr {
          from { opacity: 0; transform: translate3d(14px, 0, 0); }
          to { opacity: 1; transform: translate3d(0, 0, 0); }
        }
        @keyframes azark-synapse-drawer-in-rtl {
          from { opacity: 0; transform: translate3d(-14px, 0, 0); }
          to { opacity: 1; transform: translate3d(0, 0, 0); }
        }
        .azark-synapse-drawer-ltr {
          animation: azark-synapse-drawer-in-ltr 200ms cubic-bezier(0.22, 1, 0.36, 1) both;
        }
        .azark-synapse-drawer-rtl {
          animation: azark-synapse-drawer-in-rtl 200ms cubic-bezier(0.22, 1, 0.36, 1) both;
        }
        @media (prefers-reduced-motion: reduce) {
          .azark-synapse-drawer-ltr,
          .azark-synapse-drawer-rtl {
            animation: none;
          }
        }
      `}</style>
      <header className="relative z-20 flex shrink-0 items-center justify-between gap-2 border-b border-border-subtle bg-surface px-2.5 py-1.5">
        <div className="azark-no-scrollbar flex min-w-0 items-center gap-1.5 overflow-x-auto">
          <SegmentedControl
            options={modeOptions.map((option) => ({
              ...option,
              disabled: !canOperate,
            }))}
            value={view}
            onChange={handleViewChange}
            selectionRole="tab"
            size="sm"
            aria-label={isFa ? "نمای گراف عصبی کد" : "Code Synapse view"}
            className="shrink-0"
          />
          <Button
            type="button"
            variant="outline"
            disabled={!canOperate}
            onClick={() => setIsSearchOpen(true)}
            aria-label={isFa ? "جستجو و پرش به گره کد" : "Search and jump to a code neuron"}
            className="min-h-11 shrink-0 gap-1.5 px-2.5 text-xs focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
          >
            <Search className="size-3.5" aria-hidden="true" />
            <span className="hidden sm:inline">{isFa ? "پرش به گره" : "Jump to node"}</span>
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={!canOperate}
            aria-expanded={isFiltersOpen}
            aria-controls="code-synapse-filters"
            onClick={() => setIsFiltersOpen((open) => !open)}
            className="min-h-11 shrink-0 gap-1.5 px-2.5 text-xs focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
          >
            <Filter className="size-3.5" aria-hidden="true" />
            <span>{isFa ? "فیلترها" : "Filters"}</span>
          </Button>
          <SplitButton
            variant="secondary"
            label={isFa ? "نمایه‌سازی" : "Reindex"}
            icon={<RefreshCw className="size-3.5" />}
            groupLabel={isFa ? "اقدامات گراف" : "Graph actions"}
            menuLabel={isFa ? "اقدامات بیشتر گراف" : "More graph actions"}
            disabled={!canOperate || isReindexing}
            primaryDisabled={!canOperate || isReindexing}
            onPrimary={() => void reindexCodebase()}
            items={[
              {
                id: "reset-layout",
                label: isFa ? "بازنشانی چیدمان" : "Reset Layout",
                description: isFa ? "بازنشانی جایگاه گره‌ها" : "Restore deterministic node positions",
                icon: <RotateCcw className="size-4" />,
                disabled: !canOperate,
              },
              {
                id: "toggle-live-pulse",
                label: livePulseEnabled
                  ? isFa ? "خاموش‌کردن ضربان زنده" : "Disable Live Execution Pulse"
                  : isFa ? "روشن‌کردن ضربان زنده" : "Enable Live Execution Pulse",
                description: isFa ? "نمایش مرحله رویدادهای واقعی" : "Show the last observed pipeline event",
                icon: <Network className="size-4" />,
                disabled: !canOperate,
              },
            ]}
            onSelect={(item) => {
              if (item.id === "reset-layout") setLayoutVersion((version) => version + 1);
              if (item.id === "toggle-live-pulse") {
                setLivePulseEnabled((enabled) => !enabled);
                setLiveStage(null);
              }
            }}
          />
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <StatusBadge tone={engine === "webgl" ? "emerald" : "neutral"} dot={engine === "webgl" || engine === "lightweight"}>
            {engine === "standby"
              ? isFa ? "موتور خاموش" : "ENGINE OFF"
              : engine === "loading"
                ? isFa ? "در حال بارگذاری" : "LOADING"
                : engine === "webgl"
                  ? "WEBGL ACTIVE"
                  : isFa ? "گراف سبک فعال" : "LIGHTWEIGHT ACTIVE"}
          </StatusBadge>
          {stats && (
            <span className="hidden whitespace-nowrap font-mono text-[10px] text-muted-foreground tabular-nums lg:inline">
              {formatCompactCount(stats.total_nodes)} / {formatCompactCount(stats.total_edges)}
            </span>
          )}
          {engine !== "standby" && (
            <Button
              type="button"
              variant="outline"
              onClick={releaseEngine}
              className="min-h-11 shrink-0 gap-1.5 border-border-strong px-2.5 text-xs focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
            >
              <Power className="size-3.5" aria-hidden="true" />
              <span className="hidden md:inline">{isFa ? "خواب و آزادسازی موتور" : "Release Engine / Sleep"}</span>
              <span className="md:hidden">{isFa ? "خواب" : "Sleep"}</span>
            </Button>
          )}
        </div>
        {/* Anchored directly to the header so horizontal scrolling in the toolbar never clips the filter popover. */}
        {isFiltersOpen && (
          <div
            id="code-synapse-filters"
            className="absolute end-2.5 top-[calc(100%+0.375rem)] z-40 max-h-[min(70vh,32rem)] w-[min(22rem,calc(100vw-1.5rem))] overflow-y-auto overscroll-contain rounded-lg border border-border-strong bg-popover p-3 text-popover-foreground shadow-[var(--az-shadow-menu)]"
          >
            <div className="space-y-4">
              <fieldset className="space-y-2">
                <legend className="text-xs font-semibold">{isFa ? "نوع گره" : "Node types"}</legend>
                {nodeTypes.length ? nodeTypes.map((nodeType) => (
                  <label key={nodeType} className="flex min-h-9 items-center gap-2 text-xs">
                    <input
                      type="checkbox"
                      checked={visibleNodeTypes.includes(nodeType)}
                      onChange={() => toggleNodeType(nodeType)}
                      className="size-4 accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                    />
                    <span>{localizeLabel(nodeType, isFa)}</span>
                  </label>
                )) : <p className="text-xs text-muted-foreground">{isFa ? "داده‌ای موجود نیست." : "No node types available."}</p>}
              </fieldset>
              <fieldset className="space-y-2 border-t border-border-subtle pt-3">
                <legend className="text-xs font-semibold">{isFa ? "نوع یال" : "Edge types"}</legend>
                {edgeTypes.length ? edgeTypes.map((edgeType) => (
                  <label key={edgeType} className="flex min-h-9 items-center gap-2 text-xs">
                    <input
                      type="checkbox"
                      checked={visibleEdgeTypes.includes(edgeType)}
                      onChange={() => toggleEdgeType(edgeType)}
                      className="size-4 accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                    />
                    <span dir="auto" className="font-mono text-[11px]">{edgeType}</span>
                  </label>
                )) : <p className="text-xs text-muted-foreground">{isFa ? "داده‌ای موجود نیست." : "No edge types available."}</p>}
              </fieldset>
              <div className="space-y-3 border-t border-border-subtle pt-3">
                <label className="flex min-h-9 items-center gap-2 text-xs">
                  <input
                    type="checkbox"
                    checked={showLabels}
                    onChange={(event) => setShowLabels(event.target.checked)}
                    className="size-4 accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                  />
                  <span>{isFa ? "نمایش برچسب‌ها" : "Show labels"}</span>
                </label>
                <label className="flex min-h-9 items-center gap-2 text-xs">
                  <input
                    type="checkbox"
                    checked={showBuiltins}
                    onChange={(event) => setShowBuiltins(event.target.checked)}
                    className="size-4 accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                  />
                  <span>{isFa ? "نمایش وابستگی‌های داخلی" : "Show built-ins"}</span>
                </label>
              </div>
            </div>
          </div>
        )}
      </header>

      <div
        id="code-synapse-panel"
        role="tabpanel"
        aria-labelledby={`code-synapse-tab-${view}`}
        tabIndex={0}
        className="relative min-h-0 min-w-0 flex-1 overflow-hidden focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-primary"
      >
        {(error || message) && (
          <div className="absolute inset-x-3 top-3 z-30 space-y-2">
            {error && <InlineAlert message={error} onRetry={() => void (view === "full" ? igniteFullWebgl() : igniteLightweight())} />}
            {message && (
              <div className="flex items-center justify-between gap-2 rounded-md border border-border-subtle bg-popover px-3 py-2 text-sm text-popover-foreground shadow-sm" role="status">
                <span>{message}</span>
                <button type="button" onClick={() => setMessage(null)} aria-label={isFa ? "بستن پیام" : "Dismiss message"} className="rounded p-1 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary">
                  <X className="size-4" />
                </button>
              </div>
            )}
          </div>
        )}

        {engine === "standby" ? (
          <section className="flex h-full min-h-0 flex-col items-center justify-center gap-5 overflow-y-auto p-5 text-center">
            <div className="grid size-14 place-items-center rounded-xl border border-border-strong bg-surface text-primary">
              <Network className="size-7" aria-hidden="true" />
            </div>
            <div className="max-w-xl space-y-2">
              <h1 className="text-xl font-semibold">{isFa ? "Code Synapse" : "Code Synapse"}</h1>
              <p className="text-sm leading-relaxed text-muted-foreground">
                {isFa
                  ? "موتور در حالت آماده‌به‌کار است. هیچ گرافی دریافت یا WebGL ایجاد نشده است."
                  : "The graph engine is in standby. No graph payload has been fetched and no WebGL context is allocated."}
              </p>
              <StatusBadge tone="neutral">
                {isFa ? "آماده‌به‌کار · موتور خاموش · ۰ مگابایت گراف" : "Standby · Engine Off · 0 MB graph loaded · 0 WebGL contexts"}
              </StatusBadge>
            </div>
            <div className="flex w-full max-w-xl flex-col justify-center gap-3 sm:flex-row">
              <Button
                type="button"
                onClick={() => void igniteLightweight()}
                className="min-h-12 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              >
                <Network className="size-4" aria-hidden="true" />
                <span>{isFa ? "روشن‌کردن گراف عصبی سبک" : "Ignite Neural Graph (Macro / Synapse)"}</span>
              </Button>
              <Button
                type="button"
                variant="outline"
                onClick={() => void igniteFullWebgl()}
                className="min-h-12 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              >
                <Code2 className="size-4" aria-hidden="true" />
                <span>{isFa ? "روشن‌کردن شبکه کامل WebGL" : "Ignite Full WebGL Network"}</span>
              </Button>
            </div>
          </section>
        ) : engine === "loading" ? (
          <div className="flex h-full min-h-0 flex-col items-center justify-center gap-3 text-sm text-muted-foreground" role="status" aria-live="polite">
            <Loader2 className="size-5 animate-spin text-primary" />
            <span>{isFa ? "در حال آماده‌سازی گراف درخواستی..." : "Preparing the requested graph..."}</span>
          </div>
        ) : view === "macro" && macroSummary ? (
          <div className="h-full min-h-0">
            {macroSummary.domains.length ? (
              <CodeSynapseCanvas2D
                key={`macro:${layoutVersion}`}
                mode="macro"
                macroSummary={macroSummary}
                selectedNode={selectedNode}
                onSelectNode={(node) => void openSynapse(node)}
                layoutVersion={layoutVersion}
                visibleNodeTypes={visibleNodeTypes}
                visibleEdgeTypes={visibleEdgeTypes}
                showBuiltins={showBuiltins}
                showLabels={showLabels}
              />
            ) : (
              <EmptyPlaceholder
                icon={<Network className="size-5" />}
                title={isFa ? "گراف معماری خالی است" : "Architecture graph is empty"}
                description={isFa ? "نمایه کدبیس هیچ گره‌ای برای نمایش برنگرداند." : "The codebase index returned no architecture nodes."}
              />
            )}
          </div>
        ) : view === "synapse" && synapseGraph ? (
          <div className="h-full min-h-0">
            {synapseGraph.nodes.length ? (
              <>
                <CodeSynapseCanvas2D
                  key={`synapse:${layoutVersion}:${selectedNode?.id ?? "none"}`}
                  mode="synapse"
                  data={synapseGraph}
                  selectedNode={selectedNode}
                  onSelectNode={(node) => void openSynapse(node)}
                  layoutVersion={layoutVersion}
                  visibleNodeTypes={visibleNodeTypes}
                  visibleEdgeTypes={visibleEdgeTypes}
                  showBuiltins={showBuiltins}
                  showLabels={showLabels}
                />
                <div className="pointer-events-none absolute start-3 top-3 flex items-center gap-3 rounded-md border border-border-strong bg-popover px-3 py-1.5 text-[11px] text-popover-foreground shadow-sm">
                  <span className="font-mono text-[10px] uppercase tracking-wider text-muted-foreground">
                    {isFa ? "دامنه اثر" : "Blast radius"}
                  </span>
                  <span className="flex items-center gap-1 font-mono tabular-nums text-[var(--chart-2)]">
                    <ArrowDownLeft className="size-3.5" aria-hidden="true" />
                    {formatCompactCount(connections.incoming.length)}
                  </span>
                  <span className="text-border-strong" aria-hidden="true">/</span>
                  <span className="flex items-center gap-1 font-mono tabular-nums text-primary">
                    <ArrowUpRight className="size-3.5" aria-hidden="true" />
                    {formatCompactCount(connections.outgoing.length)}
                  </span>
                </div>
              </>
            ) : (
              <EmptyPlaceholder
                icon={<Network className="size-5" />}
                title={isFa ? "همسایگی در دسترس نیست" : "No neighborhood returned"}
                description={isFa ? "برای گره انتخاب‌شده رابطه‌ای در محدوده درخواستی برنگشت." : "No related nodes were returned for the selected focus and hop depth."}
              />
            )}
          </div>
        ) : view === "full" && fullGraph ? (
          <SigmaGraphCanvas
            data={fullGraph}
            selectedNode={selectedNode}
            onSelectNode={(node) => {
              setSelectedNode(node);
              setDetailTab("synapses");
            }}
            onClearSelection={() => setSelectedNode(null)}
            visibleNodeTypes={visibleNodeTypes}
            visibleEdgeTypes={visibleEdgeTypes}
            showLabels={showLabels}
            showBuiltins={showBuiltins}
            layoutVersion={layoutVersion}
          />
        ) : null}

        {livePulseEnabled && liveStage && engine !== "standby" && (
          <div className="pointer-events-none absolute inset-x-3 bottom-3 z-10 flex flex-wrap items-center justify-center gap-1 rounded-lg border border-border-subtle bg-popover px-2 py-2 font-mono text-[10px] text-popover-foreground shadow-sm">
            {(["INGRESS", "ROUTING", "MEMORY", "POLICY", "TOOL", "VERIFY"] as const).map((stage, index) => (
              <span key={stage} className="flex items-center gap-1">
                {index > 0 && <span className="text-muted-foreground" aria-hidden="true">→</span>}
                <span className={liveStage === stage ? "rounded border border-primary/50 bg-primary/10 px-2 py-1 text-primary" : "px-2 py-1 text-muted-foreground"}>
                  {STAGE_LABELS[stage]}
                </span>
              </span>
            ))}
            <span className="sr-only" aria-live="polite">
              {isFa ? `آخرین مرحله مشاهده‌شده: ${STAGE_LABELS[liveStage]}` : `Last observed stage: ${STAGE_LABELS[liveStage]}`}
            </span>
          </div>
        )}

        {selectedNode && engine !== "standby" && engine !== "loading" && (
          <aside
            key={selectedNode.id}
            aria-label={isFa ? "جزئیات گره انتخاب‌شده" : "Selected neuron details"}
            className={`absolute inset-y-0 end-0 z-20 flex w-[min(25rem,94vw)] min-w-0 flex-col border-s border-border-strong bg-popover text-popover-foreground shadow-[var(--az-shadow-dialog)] ${isRtl ? "azark-synapse-drawer-rtl" : "azark-synapse-drawer-ltr"}`}
          >
            <header className="flex shrink-0 items-start justify-between gap-2.5 border-b border-border-subtle p-3.5">
              <div className="min-w-0 flex-1">
                <h2 dir="auto" className="break-words text-sm font-semibold leading-snug text-foreground">
                  {selectedNode.name || selectedNode.qualified_name || `#${selectedNode.id}`}
                </h2>
                {selectedPathParts?.fileName && (
                  <p dir="ltr" className="mt-1.5 break-all text-start font-mono text-[11px] font-medium leading-snug text-foreground">
                    {selectedPathParts.fileName}
                  </p>
                )}
                {selectedPathParts?.directory && (
                  <p dir="ltr" className="mt-0.5 break-all text-start font-mono text-[10px] leading-snug text-muted-foreground">
                    {selectedPathParts.directory}
                  </p>
                )}
                <div className="mt-2.5 flex flex-wrap gap-1.5">
                  <StatusBadge tone="neutral">{localizeLabel(selectedNode.label, isFa)}</StatusBadge>
                  <StatusBadge tone="neutral">{isFa ? `درجه ${formatCompactCount(selectedNode.degree)}` : `Degree ${formatCompactCount(selectedNode.degree)}`}</StatusBadge>
                  {selectedNode.start_line > 0 && (
                    <StatusBadge tone="neutral">
                      L{selectedNode.start_line}–{selectedNode.end_line || selectedNode.start_line}
                    </StatusBadge>
                  )}
                </div>
              </div>
              <Button
                type="button"
                variant="ghost"
                onClick={() => setSelectedNode(null)}
                aria-label={isFa ? "بستن جزئیات گره" : "Close neuron details"}
                className="size-9 shrink-0 p-0 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              >
                <X className="size-4" />
              </Button>
            </header>

            <div className="shrink-0 border-b border-border-subtle p-2">
              <SegmentedControl
                options={[
                  { value: "synapses", label: isFa ? "پیوندها و دامنه اثر" : "Synapses & Blast Radius" },
                  { value: "source", label: isFa ? "کد منبع" : "Source Code" },
                ]}
                value={detailTab}
                onChange={handleDetailTabChange}
                selectionRole="tab"
                size="sm"
                aria-label={isFa ? "جزئیات گره" : "Neuron detail"}
                fullWidth
              />
            </div>

            {detailTab === "synapses" ? (
              <div className="min-h-0 flex-1 space-y-4 overflow-y-auto overscroll-contain p-3.5">
                <div className="grid grid-cols-2 gap-2">
                  <div className="rounded-md border border-border-subtle border-s-2 border-s-[var(--chart-2)] bg-surface px-3 py-2">
                    <div className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-wider text-muted-foreground">
                      <ArrowDownLeft className="size-3.5 text-[var(--chart-2)]" aria-hidden="true" />
                      <span>{isFa ? "ورودی‌ها" : "Callers"}</span>
                    </div>
                    <p className="mt-1 font-mono text-lg font-semibold leading-none text-foreground tabular-nums">
                      {formatCompactCount(connections.incoming.length)}
                    </p>
                  </div>
                  <div className="rounded-md border border-border-subtle border-s-2 border-s-primary bg-surface px-3 py-2">
                    <div className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-wider text-muted-foreground">
                      <ArrowUpRight className="size-3.5 text-primary" aria-hidden="true" />
                      <span>{isFa ? "خروجی‌ها" : "Dependencies"}</span>
                    </div>
                    <p className="mt-1 font-mono text-lg font-semibold leading-none text-foreground tabular-nums">
                      {formatCompactCount(connections.outgoing.length)}
                    </p>
                  </div>
                </div>
                <div className="flex items-center justify-between gap-2 border-b border-border-subtle pb-3">
                  <span className="text-xs text-muted-foreground">{isFa ? "محدوده رابطه" : "Current graph neighborhood"}</span>
                  <Button
                    type="button"
                    variant="outline"
                    onClick={() => void openSynapse(selectedNode)}
                    className="min-h-9 shrink-0 px-2.5 text-xs focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                  >
                    {isFa ? "نمایش ۲ پرش" : "Open 2-hop view"}
                  </Button>
                </div>
                <section className="space-y-2">
                  <h3 className="flex items-center gap-2 text-xs font-semibold text-foreground">
                    <ArrowDownLeft className="size-4 text-[var(--chart-2)]" aria-hidden="true" />
                    <span>{isFa ? "ورودی‌ها" : "Incoming"}</span>
                    <span className="ms-auto font-mono text-[11px] font-medium text-[var(--chart-2)] tabular-nums">
                      {formatCompactCount(connections.incoming.length)}
                    </span>
                  </h3>
                  {connections.incoming.length ? connections.incoming.map(({ node, edgeType }) => {
                    const { fileName } = splitFilePath(node.file_path);
                    return (
                      <button
                        key={`in:${node.id}:${edgeType}`}
                        type="button"
                        onClick={() => void openSynapse(node)}
                        className="flex min-h-11 w-full flex-col gap-1 rounded-md border border-border-subtle border-s-2 border-s-[var(--chart-2)] bg-surface px-2.5 py-2 text-start text-xs transition-colors hover:border-[var(--chart-2)] hover:bg-surface-elevated focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                      >
                        <div className="flex w-full items-start justify-between gap-2">
                          <span dir="auto" className="min-w-0 flex-1 break-words font-medium leading-snug text-foreground">
                            {node.name || node.qualified_name || `#${node.id}`}
                          </span>
                          <span dir="auto" className="shrink-0 rounded border border-border-subtle bg-surface-elevated px-1.5 py-0.5 font-mono text-[9px] text-muted-foreground">
                            {edgeType}
                          </span>
                        </div>
                        {fileName && (
                          <span dir="ltr" className="w-full break-all font-mono text-[10px] leading-snug text-muted-foreground">
                            {fileName}{node.start_line > 0 ? `:${node.start_line}` : ""}
                          </span>
                        )}
                      </button>
                    );
                  }) : <p className="rounded-md border border-border-subtle bg-surface p-2.5 text-xs text-muted-foreground">{isFa ? "پیوند ورودی در نمای فعلی موجود نیست." : "No incoming links in this returned graph."}</p>}
                </section>
                <section className="space-y-2">
                  <h3 className="flex items-center gap-2 text-xs font-semibold text-foreground">
                    <ArrowUpRight className="size-4 text-primary" aria-hidden="true" />
                    <span>{isFa ? "خروجی‌ها" : "Outgoing"}</span>
                    <span className="ms-auto font-mono text-[11px] font-medium text-primary tabular-nums">
                      {formatCompactCount(connections.outgoing.length)}
                    </span>
                  </h3>
                  {connections.outgoing.length ? connections.outgoing.map(({ node, edgeType }) => {
                    const { fileName } = splitFilePath(node.file_path);
                    return (
                      <button
                        key={`out:${node.id}:${edgeType}`}
                        type="button"
                        onClick={() => void openSynapse(node)}
                        className="flex min-h-11 w-full flex-col gap-1 rounded-md border border-border-subtle border-s-2 border-s-primary bg-surface px-2.5 py-2 text-start text-xs transition-colors hover:border-primary hover:bg-surface-elevated focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                      >
                        <div className="flex w-full items-start justify-between gap-2">
                          <span dir="auto" className="min-w-0 flex-1 break-words font-medium leading-snug text-foreground">
                            {node.name || node.qualified_name || `#${node.id}`}
                          </span>
                          <span dir="auto" className="shrink-0 rounded border border-border-subtle bg-surface-elevated px-1.5 py-0.5 font-mono text-[9px] text-muted-foreground">
                            {edgeType}
                          </span>
                        </div>
                        {fileName && (
                          <span dir="ltr" className="w-full break-all font-mono text-[10px] leading-snug text-muted-foreground">
                            {fileName}{node.start_line > 0 ? `:${node.start_line}` : ""}
                          </span>
                        )}
                      </button>
                    );
                  }) : <p className="rounded-md border border-border-subtle bg-surface p-2.5 text-xs text-muted-foreground">{isFa ? "پیوند خروجی در نمای فعلی موجود نیست." : "No outgoing links in this returned graph."}</p>}
                </section>
              </div>
            ) : (
              <div className="flex min-h-0 flex-1 flex-col gap-2 p-3.5">
                <div className="flex shrink-0 items-start justify-between gap-2">
                  <div className="flex min-w-0 flex-1 items-start gap-2 text-xs text-muted-foreground">
                    <FileCode2 className="mt-0.5 size-4 shrink-0 text-primary" aria-hidden="true" />
                    <span dir="ltr" className="min-w-0 break-all font-mono text-[11px] leading-snug">
                      {selectedNode.file_path || (isFa ? "مسیر فایل موجود نیست" : "No source path")}
                    </span>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    {activeSnippet?.truncated && (
                      <Button type="button" variant="outline" onClick={() => void loadSnippet(selectedNode, true)} className="min-h-9 px-2 text-xs">
                        {isFa ? "فایل کامل" : "Full file"}
                      </Button>
                    )}
                    {activeSnippet?.editable && (
                      <Button
                        type="button"
                        variant="outline"
                        disabled={snippetContent === activeSnippet.content || isSaving}
                        onClick={() => void saveEdit()}
                        className="min-h-9 gap-1.5 px-2 text-xs focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                      >
                        <Save className="size-3.5" />
                        {isSaving ? isFa ? "در حال ذخیره" : "Saving" : isFa ? "ذخیره" : "Save"}
                      </Button>
                    )}
                  </div>
                </div>
                {snippetError && <InlineAlert message={snippetError} />}
                {snippetLoading ? (
                  <div className="flex min-h-0 flex-1 items-center justify-center gap-2 text-sm text-muted-foreground" role="status">
                    <Loader2 className="size-4 animate-spin" />
                    {isFa ? "در حال بارگذاری کد منبع..." : "Loading source code..."}
                  </div>
                ) : activeSnippet ? (
                  <textarea
                    dir="ltr"
                    spellCheck={false}
                    readOnly={!activeSnippet.editable}
                    value={snippetContent}
                    onChange={(event) => setSnippetContent(event.target.value)}
                    onKeyDown={(event) => {
                      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
                        event.preventDefault();
                        void saveEdit();
                      }
                    }}
                    aria-label={isFa ? "کد منبع" : "Source code"}
                    className="min-h-0 flex-1 resize-none overscroll-contain rounded-md border border-border-subtle bg-surface p-3 font-mono text-xs leading-relaxed text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                  />
                ) : (
                  <EmptyPlaceholder
                    icon={<FileCode2 className="size-5" />}
                    title={isFa ? "کد منبع در دسترس نیست" : "Source is unavailable"}
                    description={isFa ? "برای این گره مسیر فایل منبعی برنگشت." : "The selected graph node has no source file path or no snippet has been returned."}
                  />
                )}
              </div>
            )}
          </aside>
        )}
      </div>

      <SearchCommand
        open={isSearchOpen}
        onOpenChange={setIsSearchOpen}
        sections={searchSections}
        hotkey={false}
        locale={isFa ? "fa" : "en"}
        onQuerySubmit={runNodeSearch}
        onQueryChange={(query) => {
          if (!query) {
            setSearchMatches([]);
            setError(null);
          }
        }}
        onSelect={(item) => handleSearchSelection(item.id)}
        querySubmitLabel={isFa ? "جستجوی گره" : "Search nodes"}
        isQuerySubmitting={isSearching}
        keepOpenOnQuerySubmit
        placeholder={isFa ? "جستجو بر اساس فایل، کلاس یا تابع..." : "Search files, classes, and functions..."}
      />
    </div>
  );
}
