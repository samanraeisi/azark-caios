"use client";

import dynamic from "next/dynamic";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowDownLeft,
  ArrowUpRight,
  Brain,
  Building2,
  Camera,
  ChevronDown,
  Code2,
  FileCode2,
  Filter,
  GitBranch,
  Layers,
  Layers3,
  Loader2,
  Maximize2,
  Minimize2,
  Network,
  Orbit,
  Power,
  RefreshCw,
  Save,
  Search,
  Sparkles,
  X,
  Zap,
} from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { SearchCommand, type CommandSection } from "@/components/search-command";
import { SegmentedControl } from "@/components/segmented-control";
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
  fetchOverviewTelemetry,
  getLastOverviewSnapshot,
  subscribeOverviewSnapshot,
} from "@/services/overviewApi";
import {
  buildMacroGraphSummary,
  formatCompactCount,
  getCodebaseDomain,
  isCodebaseBuiltin,
  splitFilePath,
  type MacroGraphSummary,
} from "@/components/graph/codeSynapseHelpers";
import {
  buildHierarchyIndex,
  mapWsEventToTrace,
  type ExecutionStageId,
} from "@/components/graph/waterfallHelpers";
import {
  CODE_CONCEPT_OPTIONS,
  ML_CONCEPT_OPTIONS,
  type CameraPreset,
  type CodeConceptId,
  type MlConceptId,
  type MlLayerInfo,
} from "@/components/graph/scenes/types";

const NeuralSynapse3DCanvas = dynamic(
  () => import("@/components/graph/NeuralSynapse3DCanvas"),
  {
    ssr: false,
    loading: () => (
      <div
        className="flex min-h-0 flex-1 items-center justify-center gap-2 font-mono text-xs text-muted-foreground"
        role="status"
      >
        <Loader2 className="size-4 animate-spin text-primary" />
        <span>Initializing 3D WebGL2 engine...</span>
      </div>
    ),
  }
);

type EngineState = "loading" | "active" | "paused";
type WorkspaceMode = "code3d" | "ml3d";
type DetailTab = "synapses" | "source";

const EXTERNAL_PREFIX_RE = /^(?:python|node|std):/i;
const BUILTIN_WORD_RE = /\bbuiltins?\b/i;

function isBuiltinOrExternalNode(node: CodebaseGraphNode): boolean {
  if (isCodebaseBuiltin(node.file_path)) return true;
  const extra = node as CodebaseGraphNode & { kind?: string; domain?: string };
  const kind = (extra.kind ?? "").toLowerCase();
  if (kind === "builtin" || kind === "external") return true;
  const domain = (extra.domain ?? getCodebaseDomain(node.file_path)).toLowerCase();
  if (domain === "builtins" || domain === "builtin" || domain === "external") return true;
  const idText = String(node.id);
  const label = node.label ?? "";
  const name = node.name ?? "";
  const qname = node.qualified_name ?? "";
  const filePath = node.file_path ?? "";
  return (
    EXTERNAL_PREFIX_RE.test(idText) ||
    EXTERNAL_PREFIX_RE.test(label) ||
    EXTERNAL_PREFIX_RE.test(name) ||
    EXTERNAL_PREFIX_RE.test(qname) ||
    EXTERNAL_PREFIX_RE.test(filePath) ||
    BUILTIN_WORD_RE.test(idText) ||
    BUILTIN_WORD_RE.test(label) ||
    BUILTIN_WORD_RE.test(name) ||
    BUILTIN_WORD_RE.test(qname) ||
    BUILTIN_WORD_RE.test(filePath)
  );
}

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

  const [engine, setEngine] = useState<EngineState>("loading");
  const [mode, setMode] = useState<WorkspaceMode>("code3d");
  const [mlConcept, setMlConcept] = useState<MlConceptId>("transformer");
  const [codeConcept, setCodeConcept] = useState<CodeConceptId>("constellation");

  const [fullGraph, setFullGraph] = useState<CodebaseGraphResponse | null>(null);
  const [macroSummary, setMacroSummary] = useState<MacroGraphSummary | null>(null);

  const [selectedNode, setSelectedNode] = useState<CodebaseGraphNode | null>(null);
  const [selectedMlLayer, setSelectedMlLayer] = useState<MlLayerInfo | null>(null);
  const [detailTab, setDetailTab] = useState<DetailTab>("synapses");

  const [isFiltersOpen, setIsFiltersOpen] = useState(false);
  const [isViewMenuOpen, setIsViewMenuOpen] = useState(false);
  const [isConceptMenuOpen, setIsConceptMenuOpen] = useState(false);
  const [isZenMode, setIsZenMode] = useState(false);
  const [isZenCursorIdle, setIsZenCursorIdle] = useState(false);
  const [selectedNodeTypes, setSelectedNodeTypes] = useState<string[] | null>(null);
  const [selectedEdgeTypes, setSelectedEdgeTypes] = useState<string[] | null>(null);
  const [showLabels, setShowLabels] = useState(true);
  const [showBuiltins, setShowBuiltins] = useState(false);

  const [layoutVersion, setLayoutVersion] = useState(0);
  const [cameraPreset, setCameraPreset] = useState<CameraPreset>("orbit");
  const [cameraPresetNonce, setCameraPresetNonce] = useState(0);
  const [mlPulseVersion, setMlPulseVersion] = useState(0);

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
  const [livePulseEnabled, setLivePulseEnabled] = useState(true);
  const [liveStage, setLiveStage] = useState<ExecutionStageId | null>(null);
  const [livePulseNonce, setLivePulseNonce] = useState(0);

  const [runtimeLabel, setRuntimeLabel] = useState<string | null>(() => {
    const snap = getLastOverviewSnapshot()?.data;
    return snap?.ai_core?.fast_model || snap?.ai_core?.state || null;
  });

  const headerRef = useRef<HTMLElement | null>(null);
  const graphControllersRef = useRef(new Set<AbortController>());
  const snippetControllerRef = useRef<AbortController | null>(null);
  const didAutoLoadRef = useRef(false);

  const abortAllRequests = useCallback(() => {
    graphControllersRef.current.forEach((controller) => controller.abort());
    graphControllersRef.current.clear();
    snippetControllerRef.current?.abort();
    snippetControllerRef.current = null;
  }, []);

  useEffect(() => () => abortAllRequests(), [abortAllRequests]);

  const requestGraph = useCallback(async (params: Parameters<typeof fetchCodebaseGraph>[0]) => {
    const controller = new AbortController();
    graphControllersRef.current.add(controller);
    try {
      return await fetchCodebaseGraph({ ...params, signal: controller.signal });
    } finally {
      graphControllersRef.current.delete(controller);
    }
  }, []);

  const loadFullGraph = useCallback(
    async (targetMode: WorkspaceMode = "code3d") => {
      abortAllRequests();
      setEngine("loading");
      setMode(targetMode);
      setError(null);
      setMessage(null);
      setSelectedNode(null);
      setSelectedMlLayer(null);
      try {
        const response = await requestGraph({ mode: "full" });
        setFullGraph(response);
        setMacroSummary(buildMacroGraphSummary(response));
        setEngine("active");
      } catch (requestError) {
        if (isAbortError(requestError)) return;
        setEngine("active");
        setError(
          requestError instanceof Error
            ? requestError.message
            : isFa
              ? "بارگذاری گراف کدبیس ناموفق بود."
              : "Failed to load the codebase graph."
        );
      }
    },
    [abortAllRequests, isFa, requestGraph]
  );

  // Auto-ignite the 3D engine and fetch /api/codebase/graph immediately on tab entry.
  useEffect(() => {
    if (didAutoLoadRef.current) return;
    didAutoLoadRef.current = true;
    const timer = window.setTimeout(() => {
      void loadFullGraph("code3d");
    }, 0);
    return () => window.clearTimeout(timer);
  }, [loadFullGraph]);

  // Read-only runtime/model metadata for ML Neural Net 3D mode (zero fabricated values).
  useEffect(() => {
    const unsub = subscribeOverviewSnapshot((env) => {
      const core = env.data?.ai_core;
      setRuntimeLabel(core?.fast_model || core?.state || null);
    });
    if (!getLastOverviewSnapshot()) {
      void fetchOverviewTelemetry()
        .then((snap) => {
          const core = snap?.ai_core;
          setRuntimeLabel(core?.fast_model || core?.state || null);
        })
        .catch(() => {
          // Leave runtime label unavailable when overview endpoint cannot be reached.
        });
    }
    return unsub;
  }, []);

  const releaseGpu = useCallback(() => {
    abortAllRequests();
    setEngine("paused");
    setFullGraph(null);
    setMacroSummary(null);
    setSelectedNode(null);
    setSelectedMlLayer(null);
    setDetailTab("synapses");
    setLivePulseEnabled(false);
    setLiveStage(null);
    setLivePulseNonce(0);
    setSearchMatches([]);
    setSnippet(null);
    setSnippetContent("");
    setSnippetError(null);
    setIsFiltersOpen(false);
    setIsViewMenuOpen(false);
    setIsConceptMenuOpen(false);
    setIsZenMode(false);
    setIsZenCursorIdle(false);
    setMessage(null);
    setError(null);
  }, [abortAllRequests]);

  const handleModeChange = useCallback(
    (value: string) => {
      const next = value as WorkspaceMode;
      setMode(next);
      setError(null);
      setIsFiltersOpen(false);
      setIsViewMenuOpen(false);
      setIsConceptMenuOpen(false);
      if (next === "ml3d") {
        setSelectedNode(null);
        setMlPulseVersion((v) => v + 1);
      } else {
        setSelectedMlLayer(null);
        if (!fullGraph && engine === "active") {
          void loadFullGraph(next);
        }
      }
    },
    [engine, fullGraph, loadFullGraph]
  );

  const handleSelect3DNode = useCallback((node: CodebaseGraphNode) => {
    setSelectedNode(node);
    setDetailTab("synapses");
    setError(null);
  }, []);

  const activeGraph = fullGraph;

  const sceneGraph = useMemo<CodebaseGraphResponse | null>(() => {
    if (!fullGraph) return null;
    if (showBuiltins) return fullGraph;
    const keptNodes = fullGraph.nodes.filter((node) => !isBuiltinOrExternalNode(node));
    const keptIds = new Set(keptNodes.map((node) => node.id));
    const keptEdges = fullGraph.edges.filter(
      (edge) => keptIds.has(edge.source) && keptIds.has(edge.target)
    );
    return { ...fullGraph, nodes: keptNodes, edges: keptEdges };
  }, [fullGraph, showBuiltins]);

  const nodeTypes = useMemo(() => {
    if (activeGraph) {
      return [...new Set(activeGraph.nodes.map((node) => node.label))].sort();
    }
    return macroSummary?.nodeTypes ?? [];
  }, [activeGraph, macroSummary]);

  const edgeTypes = useMemo(() => {
    if (activeGraph) {
      return [...new Set(activeGraph.edges.map((edge) => edge.type))].sort();
    }
    return macroSummary?.edgeTypes ?? [];
  }, [activeGraph, macroSummary]);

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

  const searchSections = useMemo<CommandSection[]>(
    () => [
      {
        id: "code-neurons",
        heading: isFa ? "گره‌های کد" : "Code neurons",
        items: searchMatches.map((node) => ({
          id: String(node.id),
          label: node.name || node.qualified_name || `#${node.id}`,
          hint: `${node.label} · ${node.file_path}${node.start_line > 0 ? `:${node.start_line}` : ""}`,
          keywords: node.qualified_name,
          icon: <Code2 className="size-4" />,
        })),
      },
    ],
    [isFa, searchMatches]
  );

  const runNodeSearch = useCallback(
    async (query: string) => {
      if (engine === "paused") return;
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
          setError(
            requestError instanceof Error
              ? requestError.message
              : isFa
                ? "جستجوی گره ناموفق بود."
                : "Node search failed."
          );
        }
      } finally {
        setIsSearching(false);
      }
    },
    [engine, isFa, requestGraph]
  );

  const handleSearchSelection = useCallback(
    (itemId: string) => {
      const node = searchMatches.find((match) => String(match.id) === itemId);
      if (!node) return;
      setMode("code3d");
      setSelectedNode(node);
      setDetailTab("synapses");
    },
    [searchMatches]
  );

  const loadSnippet = useCallback(
    async (node: CodebaseGraphNode, fullFile = false) => {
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
          setSnippetError(
            requestError instanceof Error
              ? requestError.message
              : isFa
                ? "خواندن فایل منبع ناموفق بود."
                : "Unable to load source file."
          );
        }
      } finally {
        if (snippetControllerRef.current === controller) {
          snippetControllerRef.current = null;
          setSnippetLoading(false);
        }
      }
    },
    [isFa]
  );

  const handleDetailTabChange = (value: string) => {
    const nextTab = value as DetailTab;
    setDetailTab(nextTab);
    if (nextTab === "source" && selectedNode && engine === "active") {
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
    ) {
      return;
    }
    setIsSaving(true);
    setError(null);
    try {
      const result = await saveCodebaseFileEdit({
        file_path: snippet.file_path,
        content: snippetContent,
      });
      setSnippet({ ...snippet, content: snippetContent });
      setMessage(
        isFa
          ? `ذخیره شد (${result.bytes_written} بایت، ${result.total_lines} خط).`
          : `Saved ${result.file_path} (${result.bytes_written} bytes, ${result.total_lines} lines).`
      );
    } catch (saveError) {
      setError(
        saveError instanceof Error
          ? saveError.message
          : isFa
            ? "ذخیره ویرایش ناموفق بود."
            : "Failed to save source edit."
      );
    } finally {
      setIsSaving(false);
    }
  }, [isFa, isSaving, selectedNode, snippet, snippetContent]);

  const reindexCodebase = useCallback(async () => {
    if (engine !== "active" || isReindexing) return;
    setIsReindexing(true);
    setError(null);
    setMessage(null);
    try {
      await triggerCodebaseReindex("incremental");
      setMessage(isFa ? "نمایه‌سازی مجدد درخواست شد." : "Codebase re-index requested.");
      await loadFullGraph(mode);
    } catch (reindexError) {
      setError(
        reindexError instanceof Error
          ? reindexError.message
          : isFa
            ? "نمایه‌سازی مجدد ناموفق بود."
            : "Codebase re-index failed."
      );
    } finally {
      setIsReindexing(false);
    }
  }, [engine, isFa, isReindexing, loadFullGraph, mode]);

  useEffect(() => {
    if (engine !== "active" || !livePulseEnabled) return;
    const onLiveEvent = (event: Event) => {
      const detail = (event as CustomEvent<LiveWsEventDetail>).detail;
      if (!detail?.eventType) return;
      const entry = mapWsEventToTrace(
        detail.eventType,
        detail.payload ?? {},
        traceHierarchy
      );
      if (entry) {
        setLiveStage(entry.stage);
        setLivePulseNonce((nonce) => nonce + 1);
      }
    };
    window.addEventListener("azark:ws:live-event", onLiveEvent);
    return () => window.removeEventListener("azark:ws:live-event", onLiveEvent);
  }, [engine, livePulseEnabled, traceHierarchy]);

  useEffect(() => {
    if (!liveStage) return;
    const timer = window.setTimeout(() => setLiveStage(null), 4200);
    return () => window.clearTimeout(timer);
  }, [liveStage, livePulseNonce]);

  useEffect(() => {
    if (engine !== "active") return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
      const target = event.target as HTMLElement | null;
      if (target) {
        const tag = target.tagName;
        if (
          tag === "INPUT" ||
          tag === "TEXTAREA" ||
          tag === "SELECT" ||
          target.isContentEditable
        ) {
          return;
        }
      }
      if (event.key === "Escape") {
        if (isFiltersOpen || isViewMenuOpen || isConceptMenuOpen) {
          event.preventDefault();
          setIsFiltersOpen(false);
          setIsViewMenuOpen(false);
          setIsConceptMenuOpen(false);
          return;
        }
        if (isZenMode) {
          event.preventDefault();
          setIsZenMode(false);
          setIsZenCursorIdle(false);
          return;
        }
      }
      if (event.key.toLowerCase() === "h") {
        event.preventDefault();
        const next = !isZenMode;
        if (next) {
          setIsFiltersOpen(false);
          setIsViewMenuOpen(false);
          setIsConceptMenuOpen(false);
          setIsSearchOpen(false);
        }
        setIsZenMode(next);
        setIsZenCursorIdle(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [engine, isConceptMenuOpen, isFiltersOpen, isViewMenuOpen, isZenMode]);

  useEffect(() => {
    if (!isFiltersOpen && !isViewMenuOpen && !isConceptMenuOpen) return;
    const onPointerDown = (event: PointerEvent) => {
      const header = headerRef.current;
      if (header && !header.contains(event.target as Node)) {
        setIsFiltersOpen(false);
        setIsViewMenuOpen(false);
        setIsConceptMenuOpen(false);
      }
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [isConceptMenuOpen, isFiltersOpen, isViewMenuOpen]);

  useEffect(() => {
    if (!isZenMode) return;
    let idleTimer: number | null = null;
    const markActive = () => {
      setIsZenCursorIdle(false);
      if (idleTimer !== null) window.clearTimeout(idleTimer);
      idleTimer = window.setTimeout(() => setIsZenCursorIdle(true), 1800);
    };
    idleTimer = window.setTimeout(() => setIsZenCursorIdle(true), 1800);
    window.addEventListener("pointermove", markActive, { passive: true });
    window.addEventListener("pointerdown", markActive, { passive: true });
    window.addEventListener("keydown", markActive);
    return () => {
      if (idleTimer !== null) window.clearTimeout(idleTimer);
      window.removeEventListener("pointermove", markActive);
      window.removeEventListener("pointerdown", markActive);
      window.removeEventListener("keydown", markActive);
    };
  }, [isZenMode]);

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
    {
      value: "code3d",
      label: isFa ? "مغز کد سه‌بعدی" : "Code Neural 3D",
      id: "code-synapse-tab-code3d",
      controls: "code-synapse-panel",
    },
    {
      value: "ml3d",
      label: isFa ? "شبکه عصبی ML" : "ML Neural Net 3D",
      id: "code-synapse-tab-ml3d",
      controls: "code-synapse-panel",
    },
  ];

  const isPaused = engine === "paused";
  const canOperateCode = engine === "active" && mode !== "ml3d";
  const activeMlConceptOption =
    ML_CONCEPT_OPTIONS.find((item) => item.id === mlConcept) ?? ML_CONCEPT_OPTIONS[0];
  const activeCodeConceptOption =
    CODE_CONCEPT_OPTIONS.find((item) => item.id === codeConcept) ?? CODE_CONCEPT_OPTIONS[0];
  const renderMlConceptIcon = (id: MlConceptId) => {
    if (id === "cortical") return <Brain className="size-4 shrink-0" aria-hidden="true" />;
    if (id === "moe") return <GitBranch className="size-4 shrink-0" aria-hidden="true" />;
    return <Layers className="size-4 shrink-0" aria-hidden="true" />;
  };
  const renderCodeConceptIcon = (id: CodeConceptId) => {
    if (id === "city") return <Building2 className="size-4 shrink-0" aria-hidden="true" />;
    if (id === "strata") return <Layers3 className="size-4 shrink-0" aria-hidden="true" />;
    return <Orbit className="size-4 shrink-0" aria-hidden="true" />;
  };
  const cameraPresetOptions: Array<{
    value: CameraPreset;
    label: string;
    hint: string;
  }> = [
    {
      value: "wide",
      label: isFa ? "گسترده" : "Wide",
      hint: isFa ? "نمای کامل و بازنشانی" : "Full optimal view & reset",
    },
    {
      value: "orbit",
      label: isFa ? "مداری" : "Orbit",
      hint: isFa ? "چرخش سینمایی پیوسته" : "Continuous 3D cinema orbit",
    },
    {
      value: "tunnel",
      label: isFa ? "تونل" : "Tunnel",
      hint: isFa ? "عبور درون کریدور شبکه" : "Deep immersive corridor angle",
    },
  ];
  const stats = fullGraph?.stats ?? null;
  const activeSnippet = snippet?.file_path === selectedNode?.file_path ? snippet : null;
  const selectedPathParts = useMemo(
    () => (selectedNode ? splitFilePath(selectedNode.file_path) : null),
    [selectedNode]
  );

  return (
    <div
      className={`group/zen relative flex h-full min-h-0 min-w-0 flex-col overflow-hidden bg-canvas text-foreground ${
        isZenMode && isZenCursorIdle ? "cursor-none" : ""
      }`}
    >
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
        @keyframes azark-live-pulse-fade {
          0%, 78% { opacity: 1; }
          100% { opacity: 0; }
        }
        .azark-live-pulse {
          animation: azark-live-pulse-fade 4200ms ease-out both;
        }
        @media (prefers-reduced-motion: reduce) {
          .azark-synapse-drawer-ltr,
          .azark-synapse-drawer-rtl,
          .azark-live-pulse {
            animation: none;
          }
        }
      `}</style>

      {/* Ultra-slim single-row toolbar leaving >= 88% unobstructed viewport for 3D rendering */}
      {!isZenMode && (
        <>
      <header
        ref={headerRef}
        className="relative z-20 flex shrink-0 items-center justify-between gap-2 border-b border-border-subtle bg-surface px-2.5 py-1 shadow-[0_1px_2px_rgba(15,23,42,0.04)]"
      >
        <div className="azark-no-scrollbar flex min-w-0 items-center gap-1.5 overflow-x-auto">
          <SegmentedControl
            options={modeOptions.map((option) => ({
              ...option,
              disabled: isPaused,
            }))}
            value={mode}
            onChange={handleModeChange}
            selectionRole="tab"
            size="sm"
            aria-label={isFa ? "نمای شبکه عصبی کد" : "Neural Synapse view"}
            className="shrink-0"
          />

          {!isPaused && (
            <Button
              type="button"
              variant="outline"
              aria-expanded={isConceptMenuOpen}
              aria-controls="code-synapse-concept-menu"
              onClick={() => {
                setIsConceptMenuOpen((open) => !open);
                setIsFiltersOpen(false);
                setIsViewMenuOpen(false);
              }}
              className="min-h-10 shrink-0 gap-1.5 border-border-strong bg-surface-elevated px-2.5 text-xs font-medium text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
            >
              {mode === "ml3d"
                ? renderMlConceptIcon(mlConcept)
                : renderCodeConceptIcon(codeConcept)}
              <span className="hidden md:inline">
                {mode === "ml3d"
                  ? isFa
                    ? activeMlConceptOption.labelFa
                    : activeMlConceptOption.label
                  : isFa
                    ? activeCodeConceptOption.labelFa
                    : activeCodeConceptOption.label}
              </span>
              <span className="md:hidden">
                {isFa ? "سبک نمایش" : "Concept"}
              </span>
              <ChevronDown
                className={`size-3.5 text-muted-foreground transition-transform duration-150 ${
                  isConceptMenuOpen ? "rotate-180" : ""
                }`}
                aria-hidden="true"
              />
            </Button>
          )}

          {mode !== "ml3d" && (
            <>
              <Button
                type="button"
                variant="outline"
                disabled={!canOperateCode}
                onClick={() => {
                  setIsFiltersOpen(false);
                  setIsViewMenuOpen(false);
                  setIsConceptMenuOpen(false);
                  setIsSearchOpen(true);
                }}
                aria-label={isFa ? "جستجو و پرش به گره کد" : "Search and jump to a code neuron"}
                className="min-h-10 shrink-0 gap-1.5 px-2.5 text-xs focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              >
                <Search className="size-3.5" aria-hidden="true" />
                <span className="hidden sm:inline">{isFa ? "پرش به گره" : "Jump"}</span>
              </Button>
              <Button
                type="button"
                variant="outline"
                disabled={!canOperateCode}
                aria-expanded={isFiltersOpen}
                aria-controls="code-synapse-filters"
                onClick={() => {
                  setIsFiltersOpen((open) => !open);
                  setIsViewMenuOpen(false);
                  setIsConceptMenuOpen(false);
                }}
                className="min-h-10 shrink-0 gap-1.5 px-2.5 text-xs focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              >
                <Filter className="size-3.5" aria-hidden="true" />
                <span className="hidden sm:inline">{isFa ? "فیلترها" : "Filters"}</span>
              </Button>
            </>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          {mode === "ml3d" && !isPaused ? (
            <>
              {runtimeLabel && (
                <StatusBadge tone="neutral" className="hidden max-w-44 truncate lg:inline-flex">
                  {runtimeLabel}
                </StatusBadge>
              )}
              <Button
                type="button"
                size="sm"
                onClick={() => setMlPulseVersion((version) => version + 1)}
                className="min-h-10 shrink-0 gap-1.5 bg-primary px-3 text-xs font-semibold text-primary-foreground hover:opacity-90 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              >
                <Zap className="size-3.5" aria-hidden="true" />
                <span>{isFa ? "ارسال پالس رو‌به‌جلو" : "Fire Forward Pass"}</span>
              </Button>
            </>
          ) : (
            <>
              {stats && !isPaused && (
                <span className="hidden whitespace-nowrap font-mono text-[10px] text-muted-foreground tabular-nums xl:inline">
                  {formatCompactCount(stats.total_nodes)} / {formatCompactCount(stats.total_edges)}
                </span>
              )}
              {!isPaused && (
                <Button
                  type="button"
                  variant="secondary"
                  disabled={!canOperateCode || isReindexing}
                  onClick={() => void reindexCodebase()}
                  className="min-h-10 shrink-0 gap-1.5 px-2.5 text-xs focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                >
                  <RefreshCw
                    className={`size-3.5 ${isReindexing ? "animate-spin" : ""}`}
                    aria-hidden="true"
                  />
                  <span className="hidden sm:inline">{isFa ? "نمایه‌سازی" : "Reindex"}</span>
                </Button>
              )}
            </>
          )}

          {!isPaused && (
            <Button
              type="button"
              variant="outline"
              aria-expanded={isViewMenuOpen}
              aria-controls="code-synapse-view-menu"
              onClick={() => {
                setIsViewMenuOpen((open) => !open);
                setIsFiltersOpen(false);
                setIsConceptMenuOpen(false);
              }}
              className="min-h-10 shrink-0 gap-1.5 px-2.5 text-xs focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
            >
              <Camera className="size-3.5" aria-hidden="true" />
              <span className="hidden sm:inline">{isFa ? "نما" : "View"}</span>
            </Button>
          )}

          {!isPaused && (
            <Button
              type="button"
              variant="outline"
              onClick={releaseGpu}
              className="min-h-10 shrink-0 gap-1.5 border-border-strong px-2.5 text-xs focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
            >
              <Power className="size-3.5" aria-hidden="true" />
              <span className="hidden md:inline">{isFa ? "آزادسازی GPU" : "Release GPU"}</span>
              <span className="md:hidden">{isFa ? "توقف" : "Pause"}</span>
            </Button>
          )}
        </div>

        {/* Anchored directly to the header so horizontal toolbar scrolling never clips popovers. */}
        {isConceptMenuOpen && !isPaused && (
          <div
            id="code-synapse-concept-menu"
            role="menu"
            aria-label={isFa ? "انتخاب سبک نمایش سه‌بعدی" : "Select 3D visual concept"}
            className="absolute start-2.5 top-[calc(100%+0.375rem)] z-40 w-[min(23rem,calc(100vw-1.5rem))] overflow-y-auto overscroll-contain rounded-lg border border-border-strong bg-popover p-3 text-popover-foreground shadow-[var(--az-shadow-menu)]"
          >
            <p className="mb-2 text-xs font-semibold text-foreground">
              {mode === "ml3d"
                ? isFa
                  ? "سبک نمایش شبکه عصبی ML"
                  : "Visual Concept · ML Architecture"
                : isFa
                  ? "سبک نمایش گراف کدبیس"
                  : "Visual Concept · Code Topology"}
            </p>
            <div className="space-y-1.5">
              {mode === "ml3d"
                ? ML_CONCEPT_OPTIONS.map((option) => {
                    const active = mlConcept === option.id;
                    return (
                      <button
                        key={option.id}
                        type="button"
                        role="menuitemradio"
                        aria-checked={active}
                        onClick={() => {
                          setMlConcept(option.id);
                          setSelectedMlLayer(null);
                          setMlPulseVersion((version) => version + 1);
                          setIsConceptMenuOpen(false);
                        }}
                        className={`flex min-h-12 w-full items-start gap-2.5 rounded-md border px-2.5 py-2 text-start transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary ${
                          active
                            ? "border-primary bg-primary/10 text-foreground"
                            : "border-border-subtle bg-surface text-muted-foreground hover:border-border-strong hover:text-foreground"
                        }`}
                      >
                        <span
                          className={`mt-0.5 grid size-7 shrink-0 place-items-center rounded-md border ${
                            active
                              ? "border-primary/40 bg-primary/15 text-primary"
                              : "border-border-subtle bg-surface-elevated text-muted-foreground"
                          }`}
                        >
                          {renderMlConceptIcon(option.id)}
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="block text-xs font-semibold text-foreground">
                            {isFa ? option.labelFa : option.label}
                          </span>
                          <span className="mt-0.5 block text-[10px] leading-snug text-muted-foreground">
                            {isFa ? option.descriptionFa : option.description}
                          </span>
                        </span>
                      </button>
                    );
                  })
                : CODE_CONCEPT_OPTIONS.map((option) => {
                    const active = codeConcept === option.id;
                    return (
                      <button
                        key={option.id}
                        type="button"
                        role="menuitemradio"
                        aria-checked={active}
                        onClick={() => {
                          setCodeConcept(option.id);
                          setIsConceptMenuOpen(false);
                        }}
                        className={`flex min-h-12 w-full items-start gap-2.5 rounded-md border px-2.5 py-2 text-start transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary ${
                          active
                            ? "border-primary bg-primary/10 text-foreground"
                            : "border-border-subtle bg-surface text-muted-foreground hover:border-border-strong hover:text-foreground"
                        }`}
                      >
                        <span
                          className={`mt-0.5 grid size-7 shrink-0 place-items-center rounded-md border ${
                            active
                              ? "border-primary/40 bg-primary/15 text-primary"
                              : "border-border-subtle bg-surface-elevated text-muted-foreground"
                          }`}
                        >
                          {renderCodeConceptIcon(option.id)}
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="block text-xs font-semibold text-foreground">
                            {isFa ? option.labelFa : option.label}
                          </span>
                          <span className="mt-0.5 block text-[10px] leading-snug text-muted-foreground">
                            {isFa ? option.descriptionFa : option.description}
                          </span>
                        </span>
                      </button>
                    );
                  })}
            </div>
          </div>
        )}
        {isFiltersOpen && mode !== "ml3d" && (
          <div
            id="code-synapse-filters"
            className="absolute end-2.5 top-[calc(100%+0.375rem)] z-40 max-h-[min(70vh,32rem)] w-[min(22rem,calc(100vw-1.5rem))] overflow-y-auto overscroll-contain rounded-lg border border-border-strong bg-popover p-3 text-popover-foreground shadow-[var(--az-shadow-menu)]"
          >
            <div className="space-y-4">
              <fieldset className="space-y-2">
                <legend className="text-xs font-semibold">{isFa ? "نوع گره" : "Node types"}</legend>
                {nodeTypes.length ? (
                  nodeTypes.map((nodeType) => (
                    <label key={nodeType} className="flex min-h-9 items-center gap-2 text-xs">
                      <input
                        type="checkbox"
                        checked={visibleNodeTypes.includes(nodeType)}
                        onChange={() => toggleNodeType(nodeType)}
                        className="size-4 accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                      />
                      <span>{localizeLabel(nodeType, isFa)}</span>
                    </label>
                  ))
                ) : (
                  <p className="text-xs text-muted-foreground">
                    {isFa ? "داده‌ای موجود نیست." : "No node types available."}
                  </p>
                )}
              </fieldset>
              <fieldset className="space-y-2 border-t border-border-subtle pt-3">
                <legend className="text-xs font-semibold">{isFa ? "نوع یال" : "Edge types"}</legend>
                {edgeTypes.length ? (
                  edgeTypes.map((edgeType) => (
                    <label key={edgeType} className="flex min-h-9 items-center gap-2 text-xs">
                      <input
                        type="checkbox"
                        checked={visibleEdgeTypes.includes(edgeType)}
                        onChange={() => toggleEdgeType(edgeType)}
                        className="size-4 accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                      />
                      <span dir="auto" className="font-mono text-[11px]">{edgeType}</span>
                    </label>
                  ))
                ) : (
                  <p className="text-xs text-muted-foreground">
                    {isFa ? "داده‌ای موجود نیست." : "No edge types available."}
                  </p>
                )}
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

        {isViewMenuOpen && !isPaused && (
          <div
            id="code-synapse-view-menu"
            className="absolute end-2.5 top-[calc(100%+0.375rem)] z-40 w-[min(21rem,calc(100vw-1.5rem))] overflow-y-auto overscroll-contain rounded-lg border border-border-strong bg-popover p-3 text-popover-foreground shadow-[var(--az-shadow-menu)]"
          >
            <div className="space-y-3">
              <fieldset className="space-y-1.5">
                <legend className="mb-1 text-xs font-semibold">
                  {isFa ? "نمای دوربین" : "Camera view"}
                </legend>
                {cameraPresetOptions.map((option) => (
                  <button
                    key={option.value}
                    type="button"
                    aria-pressed={cameraPreset === option.value}
                    onClick={() => {
                      setCameraPreset(option.value);
                      setCameraPresetNonce((nonce) => nonce + 1);
                      setIsViewMenuOpen(false);
                    }}
                    className={`flex min-h-11 w-full items-center justify-between gap-2 rounded-md border px-2.5 py-1.5 text-start transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary ${
                      cameraPreset === option.value
                        ? "border-primary bg-primary/10 text-foreground"
                        : "border-border-subtle bg-surface text-muted-foreground hover:border-border-strong hover:text-foreground"
                    }`}
                  >
                    <span className="text-xs font-semibold">{option.label}</span>
                    <span className="text-end text-[10px] leading-snug text-muted-foreground">
                      {option.hint}
                    </span>
                  </button>
                ))}
              </fieldset>
              <div className="space-y-1.5 border-t border-border-subtle pt-3">
                <label className="flex min-h-10 w-full cursor-pointer items-center justify-between gap-2 rounded-md border border-border-subtle bg-surface px-2.5 text-xs text-foreground hover:border-border-strong">
                  <span className="flex items-center gap-2">
                    <Network className="size-3.5 text-muted-foreground" aria-hidden="true" />
                    <span>{isFa ? "ضربان زنده" : "Live Pulse"}</span>
                  </span>
                  <input
                    type="checkbox"
                    checked={livePulseEnabled}
                    onChange={(event) => {
                      setLivePulseEnabled(event.target.checked);
                      setLiveStage(null);
                      setLivePulseNonce(0);
                    }}
                    className="size-4 accent-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                  />
                </label>
                {mode === "code3d" && codeConcept === "constellation" && (
                  <Button
                    type="button"
                    variant="outline"
                    disabled={!canOperateCode}
                    onClick={() => {
                      setLayoutVersion((version) => version + 1);
                      setIsViewMenuOpen(false);
                    }}
                    className="min-h-10 w-full justify-start gap-2 text-xs focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                  >
                    <Sparkles className="size-3.5" aria-hidden="true" />
                    <span>{isFa ? "محاسبه مجدد چیدمان" : "Recalculate Layout"}</span>
                  </Button>
                )}
              </div>
              <div className="space-y-1.5 border-t border-border-subtle pt-3">
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => {
                    setIsViewMenuOpen(false);
                    setIsZenCursorIdle(false);
                    setIsZenMode(true);
                  }}
                  className="min-h-10 w-full justify-start gap-2 text-xs focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                >
                  <Maximize2 className="size-3.5" aria-hidden="true" />
                  <span>{isFa ? "حالت تمرکز" : "Zen Mode"}</span>
                  <kbd className="ms-auto rounded border border-border-subtle bg-surface px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                    H
                  </kbd>
                </Button>
                <p className="text-[10px] leading-relaxed text-muted-foreground">
                  {isFa
                    ? "برای ورود یا خروج H و برای خروج فوری Esc را بزنید."
                    : "Press H to toggle Zen Mode. Press Esc to exit immediately."}
                </p>
              </div>
            </div>
          </div>
        )}
      </header>
        </>
      )}

      <div
        id="code-synapse-panel"
        role="tabpanel"
        aria-labelledby={`code-synapse-tab-${mode}`}
        tabIndex={0}
        className="relative min-h-0 min-w-0 flex-1 overflow-hidden focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-primary"
      >
        {(error || (!isZenMode && message)) && (
          <div className="absolute inset-x-3 top-3 z-30 space-y-2">
            {error && (
              <InlineAlert
                message={error}
                onRetry={() => void loadFullGraph(mode)}
              />
            )}
            {message && (
              <div
                className="flex items-center justify-between gap-2 rounded-md border border-border-subtle bg-popover px-3 py-2 text-sm text-popover-foreground shadow-sm"
                role="status"
              >
                <span>{message}</span>
                <button
                  type="button"
                  onClick={() => setMessage(null)}
                  aria-label={isFa ? "بستن پیام" : "Dismiss message"}
                  className="rounded p-1 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                >
                  <X className="size-4" />
                </button>
              </div>
            )}
          </div>
        )}

        {engine === "paused" ? (
          <section className="flex h-full min-h-0 flex-col items-center justify-center gap-4 overflow-y-auto p-6 text-center">
            <div className="grid size-12 place-items-center rounded-xl border border-border-strong bg-surface text-primary">
              <Power className="size-6" aria-hidden="true" />
            </div>
            <div className="max-w-md space-y-1.5">
              <h1 className="text-lg font-semibold">
                {isFa ? "موتور گراف متوقف شد · GPU آزاد است" : "GPU Released · Engine Paused"}
              </h1>
              <p className="text-xs leading-relaxed text-muted-foreground">
                {isFa
                  ? "تمام بافرهای WebGL2، بافت‌ها و درخواست‌های شبکه پاک‌سازی شدند."
                  : "All Three.js geometries, shaders, bloom passes, and WebGL2 contexts have been disposed."}
              </p>
            </div>
            <div className="flex flex-wrap justify-center gap-2.5">
              <Button
                type="button"
                onClick={() => void loadFullGraph("code3d")}
                className="min-h-11 gap-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              >
                <Network className="size-4" aria-hidden="true" />
                <span>{isFa ? "راه‌اندازی مجدد موتور سه‌بعدی" : "Resume 3D Engine"}</span>
              </Button>
            </div>
          </section>
        ) : mode === "ml3d" ? (
          <NeuralSynapse3DCanvas
            mode="ml3d"
            mlConcept={mlConcept}
            codeConcept={codeConcept}
            visibleNodeTypes={visibleNodeTypes}
            visibleEdgeTypes={visibleEdgeTypes}
            showLabels={showLabels}
            showBuiltins={showBuiltins}
            layoutVersion={layoutVersion}
            cameraResetVersion={0}
            cameraPreset={cameraPreset}
            cameraPresetNonce={cameraPresetNonce}
            mlPulseVersion={mlPulseVersion}
            livePulseEnabled={livePulseEnabled}
            liveStage={livePulseEnabled ? liveStage : null}
            liveStageVersion={livePulseNonce}
            zenMode={isZenMode}
            onMlLayerSelect={setSelectedMlLayer}
          />
        ) : engine === "loading" && !fullGraph ? (
          <div
            className="flex h-full min-h-0 flex-col items-center justify-center gap-3 text-xs text-muted-foreground"
            role="status"
            aria-live="polite"
          >
            <Loader2 className="size-5 animate-spin text-primary" />
            <span className="font-mono">
              {isFa ? "در حال مقداردهی موتور سه‌بعدی کدبیس..." : "Loading 3D codebase neural graph..."}
            </span>
          </div>
        ) : mode === "code3d" && sceneGraph ? (
          sceneGraph.nodes.length ? (
            <NeuralSynapse3DCanvas
              mode="code3d"
              mlConcept={mlConcept}
              codeConcept={codeConcept}
              data={sceneGraph}
              selectedNode={selectedNode}
              onSelectNode={handleSelect3DNode}
              onClearSelection={() => setSelectedNode(null)}
              visibleNodeTypes={visibleNodeTypes}
              visibleEdgeTypes={visibleEdgeTypes}
              showLabels={showLabels}
              showBuiltins={showBuiltins}
              layoutVersion={layoutVersion}
              cameraResetVersion={0}
              cameraPreset={cameraPreset}
              cameraPresetNonce={cameraPresetNonce}
              mlPulseVersion={mlPulseVersion}
              livePulseEnabled={livePulseEnabled}
              liveStage={livePulseEnabled ? liveStage : null}
              liveStageVersion={livePulseNonce}
              zenMode={isZenMode}
            />
          ) : (
            <EmptyPlaceholder
              icon={<Network className="size-5" />}
              title={isFa ? "گراف کدبیس خالی است" : "Codebase graph is empty"}
              description={
                isFa
                  ? "نمایه کدبیس هیچ گره‌ای برای نمایش برنگرداند."
                  : "The codebase index returned no nodes."
              }
            />
          )
        ) : null}

        {livePulseEnabled && liveStage && engine === "active" && !isZenMode && (
          <div
            key={`${liveStage}:${livePulseNonce}`}
            className="azark-live-pulse pointer-events-none absolute inset-x-3 bottom-3 z-10 flex flex-wrap items-center justify-center gap-1 rounded-lg border border-border-subtle bg-popover px-2 py-2 font-mono text-[10px] text-popover-foreground shadow-sm"
          >
            {(["INGRESS", "ROUTING", "MEMORY", "POLICY", "TOOL", "VERIFY"] as const).map(
              (stage, index) => (
                <span key={stage} className="flex items-center gap-1">
                  {index > 0 && (
                    <span className="text-muted-foreground" aria-hidden="true">
                      →
                    </span>
                  )}
                  <span
                    className={
                      liveStage === stage
                        ? "rounded border border-primary/50 bg-primary/10 px-2 py-1 text-primary"
                        : "px-2 py-1 text-muted-foreground"
                    }
                  >
                    {STAGE_LABELS[stage]}
                  </span>
                </span>
              )
            )}
            <span className="sr-only" aria-live="polite">
              {isFa
                ? `آخرین مرحله مشاهده‌شده: ${STAGE_LABELS[liveStage]}`
                : `Last observed stage: ${STAGE_LABELS[liveStage]}`}
            </span>
          </div>
        )}

        {selectedNode && mode !== "ml3d" && engine === "active" && !isZenMode && (
          <aside
            key={selectedNode.id}
            aria-label={isFa ? "جزئیات گره انتخاب‌شده" : "Selected neuron details"}
            className={`absolute inset-y-0 end-0 z-20 flex w-[min(25rem,94vw)] min-w-0 flex-col border-s border-border-strong bg-popover text-popover-foreground shadow-[var(--az-shadow-dialog)] ${
              isRtl ? "azark-synapse-drawer-rtl" : "azark-synapse-drawer-ltr"
            }`}
          >
            <header className="flex shrink-0 items-start justify-between gap-2.5 border-b border-border-subtle p-3.5">
              <div className="min-w-0 flex-1">
                <h2
                  dir="auto"
                  className="break-words text-sm font-semibold leading-snug text-foreground"
                >
                  {selectedNode.name || selectedNode.qualified_name || `#${selectedNode.id}`}
                </h2>
                {selectedPathParts?.fileName && (
                  <p
                    dir="ltr"
                    className="mt-1.5 break-all text-start font-mono text-[11px] font-medium leading-snug text-foreground"
                  >
                    {selectedPathParts.fileName}
                  </p>
                )}
                {selectedPathParts?.directory && (
                  <p
                    dir="ltr"
                    className="mt-0.5 break-all text-start font-mono text-[10px] leading-snug text-muted-foreground"
                  >
                    {selectedPathParts.directory}
                  </p>
                )}
                <div className="mt-2.5 flex flex-wrap gap-1.5">
                  <StatusBadge tone="neutral">{localizeLabel(selectedNode.label, isFa)}</StatusBadge>
                  <StatusBadge tone="neutral">
                    {isFa
                      ? `درجه ${formatCompactCount(selectedNode.degree)}`
                      : `Degree ${formatCompactCount(selectedNode.degree)}`}
                  </StatusBadge>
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
                  {
                    value: "synapses",
                    label: isFa ? "پیوندها و دامنه اثر" : "Synapses & Blast Radius",
                  },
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
                <section className="space-y-2">
                  <h3 className="flex items-center gap-2 text-xs font-semibold text-foreground">
                    <ArrowDownLeft className="size-4 text-[var(--chart-2)]" aria-hidden="true" />
                    <span>{isFa ? "ورودی‌ها" : "Incoming"}</span>
                    <span className="ms-auto font-mono text-[11px] font-medium text-[var(--chart-2)] tabular-nums">
                      {formatCompactCount(connections.incoming.length)}
                    </span>
                  </h3>
                  {connections.incoming.length ? (
                    connections.incoming.slice(0, 60).map(({ node, edgeType }) => {
                      const { fileName } = splitFilePath(node.file_path);
                      return (
                        <button
                          key={`in:${node.id}:${edgeType}`}
                          type="button"
                          onClick={() => handleSelect3DNode(node)}
                          className="flex min-h-11 w-full flex-col gap-1 rounded-md border border-border-subtle border-s-2 border-s-[var(--chart-2)] bg-surface px-2.5 py-2 text-start text-xs transition-colors hover:border-[var(--chart-2)] hover:bg-surface-elevated focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                        >
                          <div className="flex w-full items-start justify-between gap-2">
                            <span
                              dir="auto"
                              className="min-w-0 flex-1 break-words font-medium leading-snug text-foreground"
                            >
                              {node.name || node.qualified_name || `#${node.id}`}
                            </span>
                            <span
                              dir="auto"
                              className="shrink-0 rounded border border-border-subtle bg-surface-elevated px-1.5 py-0.5 font-mono text-[9px] text-muted-foreground"
                            >
                              {edgeType}
                            </span>
                          </div>
                          {fileName && (
                            <span
                              dir="ltr"
                              className="w-full break-all font-mono text-[10px] leading-snug text-muted-foreground"
                            >
                              {fileName}
                              {node.start_line > 0 ? `:${node.start_line}` : ""}
                            </span>
                          )}
                        </button>
                      );
                    })
                  ) : (
                    <p className="rounded-md border border-border-subtle bg-surface p-2.5 text-xs text-muted-foreground">
                      {isFa
                        ? "پیوند ورودی در نمای فعلی موجود نیست."
                        : "No incoming links in this returned graph."}
                    </p>
                  )}
                </section>
                <section className="space-y-2">
                  <h3 className="flex items-center gap-2 text-xs font-semibold text-foreground">
                    <ArrowUpRight className="size-4 text-primary" aria-hidden="true" />
                    <span>{isFa ? "خروجی‌ها" : "Outgoing"}</span>
                    <span className="ms-auto font-mono text-[11px] font-medium text-primary tabular-nums">
                      {formatCompactCount(connections.outgoing.length)}
                    </span>
                  </h3>
                  {connections.outgoing.length ? (
                    connections.outgoing.slice(0, 60).map(({ node, edgeType }) => {
                      const { fileName } = splitFilePath(node.file_path);
                      return (
                        <button
                          key={`out:${node.id}:${edgeType}`}
                          type="button"
                          onClick={() => handleSelect3DNode(node)}
                          className="flex min-h-11 w-full flex-col gap-1 rounded-md border border-border-subtle border-s-2 border-s-primary bg-surface px-2.5 py-2 text-start text-xs transition-colors hover:border-primary hover:bg-surface-elevated focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                        >
                          <div className="flex w-full items-start justify-between gap-2">
                            <span
                              dir="auto"
                              className="min-w-0 flex-1 break-words font-medium leading-snug text-foreground"
                            >
                              {node.name || node.qualified_name || `#${node.id}`}
                            </span>
                            <span
                              dir="auto"
                              className="shrink-0 rounded border border-border-subtle bg-surface-elevated px-1.5 py-0.5 font-mono text-[9px] text-muted-foreground"
                            >
                              {edgeType}
                            </span>
                          </div>
                          {fileName && (
                            <span
                              dir="ltr"
                              className="w-full break-all font-mono text-[10px] leading-snug text-muted-foreground"
                            >
                              {fileName}
                              {node.start_line > 0 ? `:${node.start_line}` : ""}
                            </span>
                          )}
                        </button>
                      );
                    })
                  ) : (
                    <p className="rounded-md border border-border-subtle bg-surface p-2.5 text-xs text-muted-foreground">
                      {isFa
                        ? "پیوند خروجی در نمای فعلی موجود نیست."
                        : "No outgoing links in this returned graph."}
                    </p>
                  )}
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
                      <Button
                        type="button"
                        variant="outline"
                        onClick={() => void loadSnippet(selectedNode, true)}
                        className="min-h-9 px-2 text-xs"
                      >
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
                        {isSaving ? (isFa ? "در حال ذخیره" : "Saving") : isFa ? "ذخیره" : "Save"}
                      </Button>
                    )}
                  </div>
                </div>
                {snippetError && <InlineAlert message={snippetError} />}
                {snippetLoading ? (
                  <div
                    className="flex min-h-0 flex-1 items-center justify-center gap-2 text-sm text-muted-foreground"
                    role="status"
                  >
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
                    description={
                      isFa
                        ? "برای این گره مسیر فایل منبعی برنگشت."
                        : "The selected graph node has no source file path or no snippet has been returned."
                    }
                  />
                )}
              </div>
            )}
          </aside>
        )}

        {mode === "ml3d" && selectedMlLayer && engine === "active" && (
          <span className="sr-only" aria-live="polite">
            {isFa ? selectedMlLayer.nameFa : selectedMlLayer.name}
          </span>
        )}

        {isZenMode && (
          <button
            type="button"
            onClick={() => {
              setIsZenMode(false);
              setIsZenCursorIdle(false);
            }}
            className="pointer-events-none absolute inset-x-0 top-3 z-50 mx-auto flex w-fit items-center gap-1.5 rounded-full border border-border-strong bg-popover px-3 py-1.5 text-[11px] font-medium text-popover-foreground opacity-0 shadow-[var(--az-shadow-menu)] transition-opacity duration-150 group-hover/zen:pointer-events-auto group-hover/zen:opacity-100 focus-visible:pointer-events-auto focus-visible:opacity-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
          >
            <Minimize2 className="size-3.5" aria-hidden="true" />
            <span>{isFa ? "خروج از حالت تمرکز" : "Exit Zen"}</span>
            <kbd className="rounded border border-border-subtle bg-surface px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
              Esc
            </kbd>
          </button>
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
        placeholder={
          isFa ? "جستجو بر اساس فایل، کلاس یا تابع..." : "Search files, classes, and functions..."
        }
      />
    </div>
  );
}
