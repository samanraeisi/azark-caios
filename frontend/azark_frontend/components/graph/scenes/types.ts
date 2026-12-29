import * as THREE from "three";
import type {
  CodebaseGraphNode,
  CodebaseGraphResponse,
} from "@/services/codebaseGraphApi";
import {
  getCodebaseDomain,
  isCodebaseBuiltin,
} from "@/components/graph/codeSynapseHelpers";
import type { Code3DWorkerOutput } from "@/components/graph/codeSynapse3dLayout.worker";
import type { ExecutionStageId } from "@/components/graph/waterfallHelpers";

export type Neural3DMode = "code3d" | "ml3d";
export type CameraPreset = "wide" | "orbit" | "tunnel";

/** Three studio-grade volumetric ML 3D concepts. */
export type MlConceptId = "transformer" | "cortical" | "moe";

/** Three architectural codebase 3D concepts. */
export type CodeConceptId = "constellation" | "city" | "strata";

export interface MlLayerInfo {
  id: string;
  name: string;
  nameFa: string;
  subtitle: string;
  subtitleFa: string;
  neuronCount: number;
  role: string;
  roleFa: string;
  stageIndex: number;
}

export interface ThemePalette {
  isDark: boolean;
  backdrop: THREE.Color;
  primary: THREE.Color;
  incoming: THREE.Color;
  outgoing: THREE.Color;
  mutual: THREE.Color;
  warning: THREE.Color;
  danger: THREE.Color;
  borderSubtle: THREE.Color;
  borderStrong: THREE.Color;
  textPrimary: string;
  textSecondary: string;
  surfaceBg: string;
  borderCss: string;
  /** Six distinct domain/concept jewel ink accents (WCAG AA on #ffffff in Light Mode). */
  domainColors: THREE.Color[];
}

export interface ProjectedLabelCandidate {
  text: string;
  sub?: string;
  pos: THREE.Vector3;
  isFocus: boolean;
  alwaysKeep?: boolean;
  clampToViewport?: boolean;
  tint: string;
}

export interface SceneCameraPresetView {
  position: THREE.Vector3;
  target: THREE.Vector3;
  minDistance: number;
  maxDistance: number;
}

export interface SceneRuntimeState {
  camDist: number;
  camera: THREE.PerspectiveCamera;
  controlsTarget: THREE.Vector3;
  viewportWidth: number;
  viewportHeight: number;
  pixelRatio: number;
  isFa: boolean;
  zenMode: boolean;
  showLabels: boolean;
  livePulseEnabled: boolean;
  liveStage: ExecutionStageId | null;
  selectedNodeId: number | null;
  visibleNodeTypes: Set<string>;
  visibleEdgeTypes: Set<string>;
  showBuiltins: boolean;
  waveStartMs: number;
  waveTargetedNorm: number | null;
  cascadeStartMs: number;
  nowMs: number;
}

export interface SceneSelectResult {
  kind: "code" | "ml" | "none";
  codeNode?: CodebaseGraphNode;
  mlLayer?: MlLayerInfo | null;
  focusPosition?: THREE.Vector3;
  focusDistance?: number;
}

export interface SceneController {
  readonly group: THREE.Group;
  readonly boundingRadius: number;
  readonly defaultCamera: SceneCameraPresetView;
  update(dt: number, elapsed: number, state: SceneRuntimeState): void;
  applyTheme(palette: ThemePalette): void;
  onPointerPick?(
    clientX: number,
    clientY: number,
    rect: DOMRect,
    camera: THREE.PerspectiveCamera,
    raycaster: THREE.Raycaster
  ): SceneSelectResult | null;
  onPointerHover?(
    clientX: number,
    clientY: number,
    rect: DOMRect,
    camera: THREE.PerspectiveCamera,
    raycaster: THREE.Raycaster
  ): ProjectedLabelCandidate | null;
  onFilterChange?(state: {
    visibleNodeTypes: Set<string>;
    visibleEdgeTypes: Set<string>;
    showBuiltins: boolean;
    selectedNodeId: number | null;
    liveStage: ExecutionStageId | null;
    livePulseEnabled: boolean;
  }): void;
  onResize?(width: number, height: number, pixelRatio: number): void;
  triggerPulse?(targetedNorm: number | null, nowMs: number): void;
  getProjectedLabels(state: SceneRuntimeState): ProjectedLabelCandidate[];
  getCameraPreset(preset: CameraPreset): SceneCameraPresetView;
  getFocusCameraView?(
    nodeId: number,
    currentCamPos: THREE.Vector3,
    isRtl: boolean
  ): SceneCameraPresetView | null;
  getNodeWorldPosition?(nodeId: number): THREE.Vector3 | null;
  dispose(): void;
}

export interface MlSceneContext {
  palette: ThemePalette;
  viewportWidth: number;
  viewportHeight: number;
  pixelRatio: number;
  onMlLayerSelect?: (layer: MlLayerInfo | null) => void;
}

export interface CodeSceneContext {
  data: CodebaseGraphResponse;
  layout: Code3DWorkerOutput;
  palette: ThemePalette;
  viewportWidth: number;
  viewportHeight: number;
  pixelRatio: number;
  visibleNodeTypes: Set<string>;
  visibleEdgeTypes: Set<string>;
  showBuiltins: boolean;
  selectedNodeId: number | null;
  liveStage: ExecutionStageId | null;
  livePulseEnabled: boolean;
}

export const MAX_PROJECTED_LABELS = 22;
export const MACRO_BACKBONE_CAP = 520;
export const MAX_SELECTED_RIBBONS = 140;
export const HIGH_DEGREE_NORMAL_BLEND_THRESHOLD = 45;

export const STAGE_TO_ML_LAYER: Record<ExecutionStageId, number> = {
  INGRESS: 0,
  ROUTING: 1,
  MEMORY: 2,
  POLICY: 3,
  TOOL: 4,
  VERIFY: 4,
};

export const STAGE_DOMAIN_PATTERNS: Record<ExecutionStageId, RegExp> = {
  INGRESS: /(?:api|gateway|route|ingress|http|ws|server|auth)/i,
  ROUTING: /(?:agent|plan|router|rahc|orchestr|graph|workflow|operator)/i,
  MEMORY: /(?:mem|vector|qdrant|neo4j|rag|vault|knowledge|store|context|kiwix)/i,
  POLICY: /(?:policy|security|sentinel|perm|guard|audit|approval|gate)/i,
  TOOL: /(?:tool|mcp|skill|shell|exec|sandbox|atlas|redesign)/i,
  VERIFY: /(?:verify|eval|test|check|health|monitor|telemetry)/i,
};

export const ML_CONCEPT_OPTIONS: ReadonlyArray<{
  id: MlConceptId;
  label: string;
  labelFa: string;
  description: string;
  descriptionFa: string;
}> = [
  {
    id: "transformer",
    label: "Transformer Studio",
    labelFa: "ترانسفورمر شیشه‌ای",
    description: "5-stage Q·K·V, SwiGLU FFN & hexagonal PolicyGate with dissection.",
    descriptionFa: "معماری ۵ مرحله‌ای Q·K·V، بلوک‌های FFN و سپر PolicyGate با جداسازی لایه‌ها.",
  },
  {
    id: "cortical",
    label: "Bio-Cortical Connectome",
    labelFa: "کورتکس عصبی زنده",
    description: "5-lobe volumetric brain silhouette with curved axonal tracts.",
    descriptionFa: "شبکه عصبی حجمی ۵ لوبی با مسیرهای آکسونی منحنی و موج الکتروشیمیایی.",
  },
  {
    id: "moe",
    label: "MoE Fusion Router",
    labelFa: "روتر متخصصان AZARK",
    description: "Central fusion router sparsely activating 2–3 expert pods per pulse.",
    descriptionFa: "روتر مرکزی با فعال‌سازی پراکنده ۲ تا ۳ متخصص هم‌زمان در هر پالس.",
  },
];

export const CODE_CONCEPT_OPTIONS: ReadonlyArray<{
  id: CodeConceptId;
  label: string;
  labelFa: string;
  description: string;
  descriptionFa: string;
}> = [
  {
    id: "constellation",
    label: "Architectural Galaxy",
    labelFa: "کهکشان معماری",
    description: "d3-force-3d semantic zoom galaxy with close-range 3D glyphs.",
    descriptionFa: "کهکشان سه‌بعدی d3-force-3d با زوم معنایی و هندسه جزئی در نمای نزدیک.",
  },
  {
    id: "city",
    label: "Code City 3D",
    labelFa: "کلان‌شهر کد",
    description: "Domain districts with centrality towers and arcing sky-bridges.",
    descriptionFa: "مناطق دامنه‌ای با برج‌های ماژول و پل‌های هوایی وابستگی.",
  },
  {
    id: "strata",
    label: "3-Tier Strata",
    labelFa: "طبقات معماری",
    description: "Frontend, Core & Infra decks linked by cross-layer light columns.",
    descriptionFa: "سه طبقه فرانت‌اند، هسته و زیرساخت با ستون‌های نوری میان‌لایه‌ای.",
  },
];

const EXTERNAL_PREFIX_RE = /^(?:python|node|std):/i;
const BUILTIN_WORD_RE = /\bbuiltins?\b/i;

export function isBuiltinOrExternalNode(node: CodebaseGraphNode): boolean {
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

export function sanitizeCodeGraph(
  data: CodebaseGraphResponse,
  showBuiltins: boolean
): CodebaseGraphResponse {
  if (showBuiltins) return data;
  const keptNodes = data.nodes.filter((node) => !isBuiltinOrExternalNode(node));
  const keptIds = new Set(keptNodes.map((node) => node.id));
  const keptEdges = data.edges.filter(
    (edge) => keptIds.has(edge.source) && keptIds.has(edge.target)
  );
  return { ...data, nodes: keptNodes, edges: keptEdges };
}

export function deterministicHash(seed: number): number {
  const x = Math.sin(seed * 127.1 + 311.7) * 43758.5453123;
  return x - Math.floor(x);
}

export function evalQuadBezier(
  p0: THREE.Vector3,
  ctrl: THREE.Vector3,
  p2: THREE.Vector3,
  t: number,
  out: THREE.Vector3
): THREE.Vector3 {
  const omt = 1 - t;
  return out.set(
    omt * omt * p0.x + 2 * omt * t * ctrl.x + t * t * p2.x,
    omt * omt * p0.y + 2 * omt * t * ctrl.y + t * t * p2.y,
    omt * omt * p0.z + 2 * omt * t * ctrl.z + t * t * p2.z
  );
}

export function evalCubicBezier(
  p0: THREE.Vector3,
  c1: THREE.Vector3,
  c2: THREE.Vector3,
  p3: THREE.Vector3,
  t: number,
  out: THREE.Vector3
): THREE.Vector3 {
  const omt = 1 - t;
  const omt2 = omt * omt;
  const t2 = t * t;
  const b0 = omt2 * omt;
  const b1 = 3 * omt2 * t;
  const b2 = 3 * omt * t2;
  const b3 = t2 * t;
  return out.set(
    b0 * p0.x + b1 * c1.x + b2 * c2.x + b3 * p3.x,
    b0 * p0.y + b1 * c1.y + b2 * c2.y + b3 * p3.y,
    b0 * p0.z + b1 * c1.z + b2 * c2.z + b3 * p3.z
  );
}

export function appendVolumetricRibbon(
  positions: number[],
  nexts: number[],
  sides: number[],
  widths: number[],
  progresses: number[],
  phases: number[],
  weights: number[],
  indices: number[],
  points: THREE.Vector3[],
  width: number,
  phase: number,
  weight: number,
  progStart: number,
  progEnd: number
): void {
  const baseV = positions.length / 3;
  const segs = points.length - 1;
  for (let k = 0; k <= segs; k += 1) {
    const pt = points[k];
    const nextPt = k < segs ? points[k + 1] : points[k - 1];
    const dirSign = k < segs ? 1 : -1;
    const prog = progStart + (progEnd - progStart) * (k / segs);
    for (let sIdx = 0; sIdx < 2; sIdx += 1) {
      positions.push(pt.x, pt.y, pt.z);
      nexts.push(nextPt.x, nextPt.y, nextPt.z);
      sides.push((sIdx === 0 ? -1 : 1) * dirSign);
      widths.push(width);
      progresses.push(prog);
      phases.push(phase);
      weights.push(weight);
    }
  }
  for (let k = 0; k < segs; k += 1) {
    const a0 = baseV + k * 2;
    indices.push(a0, a0 + 1, a0 + 2, a0 + 1, a0 + 3, a0 + 2);
  }
}

export function readThemePalette(): ThemePalette {
  const root = document.documentElement;
  const styles = getComputedStyle(root);
  const isDark = root.classList.contains("dark");
  const token = (name: string, fallback: string) =>
    styles.getPropertyValue(name).trim() || fallback;

  const backdrop = new THREE.Color(isDark ? "#07090b" : "#f8faf9");
  const primary = isDark
    ? new THREE.Color(token("--accent-primary", "#20bfa9"))
    : new THREE.Color("#047857");
  const incoming = isDark
    ? new THREE.Color(token("--chart-2", "#38bdf8"))
    : new THREE.Color("#0284c7");
  const mutual = isDark
    ? new THREE.Color(token("--accent-secondary", "#a78bfa"))
    : new THREE.Color("#6d28d9");
  const warning = isDark
    ? new THREE.Color(token("--accent-warning", "#f59e0b"))
    : new THREE.Color("#d97706");
  const danger = isDark
    ? new THREE.Color(token("--accent-danger", "#f87171"))
    : new THREE.Color("#be123c");
  const borderSubtle = isDark
    ? new THREE.Color(token("--border-subtle", "#2a3931"))
    : new THREE.Color("#94a3b8");
  const borderStrong = isDark
    ? new THREE.Color(token("--border-strong", "#5c7567"))
    : new THREE.Color("#475569");
  const emeraldBright = new THREE.Color(isDark ? "#34d399" : "#059669");

  const tintMix = isDark ? 0.14 : 0.0;
  const domainColors = isDark
    ? [
        primary.clone().lerp(backdrop, tintMix),
        incoming.clone().lerp(backdrop, tintMix + 0.04),
        emeraldBright.clone().lerp(backdrop, tintMix),
        mutual.clone().lerp(backdrop, tintMix + 0.08),
        warning.clone().lerp(primary, 0.42).lerp(backdrop, tintMix),
        borderStrong.clone().lerp(primary, 0.45),
      ]
    : [
        // Crisp jewel-tone ink palette (all verified WCAG AA >= 5.02:1 on #ffffff).
        new THREE.Color("#047857"),
        new THREE.Color("#1d4ed8"),
        new THREE.Color("#6d28d9"),
        new THREE.Color("#b45309"),
        new THREE.Color("#be123c"),
        new THREE.Color("#0f766e"),
      ];

  return {
    isDark,
    backdrop,
    primary,
    incoming,
    outgoing: isDark ? emeraldBright : new THREE.Color("#059669"),
    mutual,
    warning,
    danger,
    borderSubtle,
    borderStrong,
    textPrimary: isDark ? token("--text-primary", "#edf5f0") : "#0f172a",
    textSecondary: isDark ? token("--text-secondary", "#b7c8be") : "#334155",
    surfaceBg: isDark ? token("--bg-surface", "#111715") : "#ffffff",
    borderCss: isDark ? token("--border-subtle", "#2a3931") : "#cbd5e1",
    domainColors,
  };
}

export function disposeObjectTree(root: THREE.Object3D): void {
  root.traverse((obj) => {
    const meshLike = obj as THREE.Mesh & {
      geometry?: THREE.BufferGeometry;
      material?: THREE.Material | THREE.Material[];
    };
    if (meshLike.geometry && typeof meshLike.geometry.dispose === "function") {
      meshLike.geometry.dispose();
    }
    const materials = Array.isArray(meshLike.material)
      ? meshLike.material
      : meshLike.material
        ? [meshLike.material]
        : [];
    for (const mat of materials) {
      const shaderMat = mat as THREE.ShaderMaterial & {
        map?: THREE.Texture | null;
        emissiveMap?: THREE.Texture | null;
        normalMap?: THREE.Texture | null;
        roughnessMap?: THREE.Texture | null;
      };
      shaderMat.map?.dispose();
      shaderMat.emissiveMap?.dispose();
      shaderMat.normalMap?.dispose();
      shaderMat.roughnessMap?.dispose();
      if (shaderMat.uniforms) {
        for (const uniform of Object.values(shaderMat.uniforms)) {
          const val = uniform?.value as unknown;
          if (
            val &&
            typeof val === "object" &&
            "isTexture" in val &&
            typeof (val as THREE.Texture).dispose === "function"
          ) {
            (val as THREE.Texture).dispose();
          }
        }
      }
      mat.dispose();
    }
    if (obj instanceof THREE.InstancedMesh) {
      obj.dispose();
    }
  });
}
