import * as THREE from "three";
import type {
  CodebaseGraphNode,
  CodebaseGraphResponse,
} from "@/services/codebaseGraphApi";
import {
  getCodebaseDomain,
  getDomainColorSlot,
} from "@/components/graph/codeSynapseHelpers";
import type { DomainLayoutMeta } from "@/components/graph/codeSynapse3dLayout.worker";
import type { ExecutionStageId } from "@/components/graph/waterfallHelpers";
import {
  type CameraPreset,
  type CodeConceptId,
  type CodeSceneContext,
  type ProjectedLabelCandidate,
  type SceneCameraPresetView,
  type SceneController,
  type SceneRuntimeState,
  type SceneSelectResult,
  type ThemePalette,
  HIGH_DEGREE_NORMAL_BLEND_THRESHOLD,
  MACRO_BACKBONE_CAP,
  MAX_SELECTED_RIBBONS,
  STAGE_DOMAIN_PATTERNS,
  deterministicHash,
  disposeObjectTree,
  evalQuadBezier,
  isBuiltinOrExternalNode,
  sanitizeCodeGraph,
} from "@/components/graph/scenes/types";

type NodeRole = "file" | "class" | "fn";

interface CodeNodeMeta {
  node: CodebaseGraphNode;
  domain: string;
  domainSlot: number;
  role: NodeRole;
  isBuiltin: boolean;
  isDomainHub: boolean;
  tier: number;
  isPyramidApex: boolean;
  towerHeight: number;
  towerWidth: number;
}

interface FocusSnapshot {
  focusIdx: number;
  hop1In: Set<number>;
  hop1Out: Set<number>;
  hop1Mutual: Set<number>;
  hop2: Set<number>;
  neighborPriority: number[];
  activeEdgeCount: number;
  incomingCount: number;
  outgoingCount: number;
  mutualCount: number;
  cleaveRadius: number;
}

interface EdgeRecord {
  s: number;
  t: number;
  type: string;
  segs: number;
  isBackbone: boolean;
  isCrossLayer: boolean;
  isStrataSpine: boolean;
  p0: THREE.Vector3;
  ctrl: THREE.Vector3;
  p2: THREE.Vector3;
  baseP0: THREE.Vector3;
  baseCtrl: THREE.Vector3;
  baseP2: THREE.Vector3;
  speed: number;
  phase: number;
}

interface DistrictRecord {
  domain: string;
  domainSlot: number;
  nodeCount: number;
  crossDegree: number;
  cx: number;
  cz: number;
  width: number;
  depth: number;
  hubHeight: number;
  hubIdx: number;
  gatewayX: number;
  gatewayZ: number;
  isDowntown: boolean;
}

interface CityPcbPlan {
  ringHalfX: number;
  ringHalfZ: number;
  ringY: number;
}

interface StrataDeckSpec {
  tier: number;
  y: number;
  labelEn: string;
  labelFa: string;
  subEn: string;
  subFa: string;
  nodeCount: number;
  colorSlot: number;
}

interface StudioLights {
  hemi: THREE.HemisphereLight;
  ambient: THREE.AmbientLight;
  key: THREE.DirectionalLight;
  fill: THREE.DirectionalLight;
  rim: THREE.DirectionalLight;
}

const MAX_GLYPH_INSTANCES = 144;
const MAX_PULSE_BEADS = 96;
const GLYPH_REVEAL_FAR_RATIO = 0.48;
const GLYPH_REVEAL_NEAR_RATIO = 0.30;
const GLYPH_ACTIVE_RATIO = 0.44;
const STRATA_DECK_Y: readonly [number, number, number] = [215, 0, -215];
const STRATA_DECK_WIDTH = 490;
const STRATA_DECK_DEPTH = 420;
const STRATA_INTERFLOOR_CAP = 90;
const CITY_PLINTH_HEIGHT = 10;
const CLEAVE_OUT_DURATION_MS = 550;
const CLEAVE_IN_DURATION_MS = 500;
const MAX_FOCUS_LABELS = 13;

const STRATA_FRONTEND_RE =
  /(?:^|\/)(?:frontend|ui|app|components?|pages?|context|hooks?|styles?|public)(?:\/|$)/i;
const STRATA_CORE_RE =
  /(?:^|\/)(?:core|api|agents?|cognitive|services?|graph|lib|workflows?|backend|server|routers?|orchestr)(?:\/|$)/i;

// ---------------------------------------------------------------------------
// Shaders (Crisp Dark Mode ACES + High-Contrast Editorial Light Mode Ink)
// ---------------------------------------------------------------------------

const NODE_VERTEX_SHADER = /* glsl */ `
  attribute float aSize;
  attribute float aAlpha;
  attribute float aActivation;
  attribute float aSeed;
  attribute vec3 aColor;

  uniform float uTime;
  uniform float uPixelRatio;
  uniform float uCascade;
  uniform float uFocusActive;
  uniform float uModuleFade;
  uniform float uDriftScale;
  uniform float uIsDark;

  varying vec3 vColor;
  varying float vAlpha;
  varying float vActivation;
  varying float vFogDepth;

  void main() {
    vec3 animated = position;
    if (uDriftScale > 0.001) {
      animated += vec3(
        cos(uTime * 0.25 + aSeed * 11.7) * 0.42,
        sin(uTime * 0.42 + aSeed * 6.2831853) * 0.60,
        sin(uTime * 0.29 + aSeed * 9.3) * 0.42
      ) * uDriftScale;
    }

    vec4 mvPosition = modelViewMatrix * vec4(animated, 1.0);
    float dist = max(-mvPosition.z, 16.0);
    float waveBoost = 1.0 + aActivation * 0.36 * clamp(uCascade, 0.0, 1.0);
    float sizeFactor = uIsDark > 0.5 ? 1.0 : 1.08;
    float pointSize = aSize * sizeFactor * waveBoost * uPixelRatio * (420.0 / dist);
    float minPt = uFocusActive > 0.5 && aAlpha < 0.2 ? 2.0 : (uIsDark > 0.5 ? 3.4 : 4.2);
    gl_PointSize = clamp(pointSize, minPt, 44.0);
    gl_Position = projectionMatrix * mvPosition;

    vColor = aColor;
    vAlpha = aAlpha * (uFocusActive > 0.5 ? 1.0 : mix(0.68, 1.0, uModuleFade));
    vActivation = aActivation * clamp(uCascade, 0.0, 1.0);
    vFogDepth = -mvPosition.z;
  }
`;

const NODE_FRAGMENT_SHADER = /* glsl */ `
  uniform float uIsDark;
  uniform vec3 uFogColor;
  uniform float uFogDensity;

  varying vec3 vColor;
  varying float vAlpha;
  varying float vActivation;
  varying float vFogDepth;

  void main() {
    vec2 centered = gl_PointCoord - vec2(0.5);
    float r = length(centered) * 2.0;
    if (r > 1.0) discard;

    vec3 finalColor;
    float shape;

    if (uIsDark > 0.5) {
      float core = 1.0 - smoothstep(0.0, 0.54, r);
      float halo = exp(-r * r * 3.8) * (0.28 + vActivation * 0.24);
      shape = clamp(core * 0.96 + halo * 0.52, 0.0, 1.0);
      // Calibrated cool-jade core keeps focused hubs crisp with zero whiteout bloom glare.
      vec3 activeTint = mix(vColor, vec3(0.68, 0.96, 0.88), 0.14 + vActivation * 0.24);
      finalColor = mix(vColor, activeTint, core);
      finalColor *= (1.0 + vActivation * 0.16);
    } else {
      // Crisp dark-rimmed jewel dots for paper-white Light Mode deep-zoom clarity.
      float body = 1.0 - smoothstep(0.66, 0.98, r);
      float core = 1.0 - smoothstep(0.0, 0.58, r);
      float rim = smoothstep(0.46, 0.70, r) * (1.0 - smoothstep(0.76, 0.99, r));
      vec3 deepInk = mix(vec3(0.059, 0.090, 0.165), vColor * 0.46, 0.52);
      vec3 jewelBody = mix(vColor * 0.92, vColor * 1.06, core * 0.5);
      finalColor = mix(jewelBody, deepInk, rim * 0.92);
      shape = clamp(body * 0.98 + rim * 0.35, 0.0, 1.0);
    }

    if (uFogDensity > 0.0) {
      float fogFactor = 1.0 - exp(-uFogDensity * uFogDensity * vFogDepth * vFogDepth);
      finalColor = mix(finalColor, uFogColor, clamp(fogFactor * 0.55, 0.0, 0.52));
    }

    float alpha = shape * vAlpha;
    if (alpha < 0.01) discard;

    gl_FragColor = vec4(finalColor, alpha);
  }
`;

const MACRO_HALO_VERTEX_SHADER = /* glsl */ `
  attribute float aSize;
  attribute vec3 aColor;

  uniform float uPixelRatio;
  uniform float uMacroFade;

  varying vec3 vColor;
  varying float vMacroFade;

  void main() {
    vec4 mvPos = modelViewMatrix * vec4(position, 1.0);
    float dist = max(-mvPos.z, 24.0);
    gl_PointSize = clamp(aSize * uPixelRatio * (760.0 / dist), 18.0, 165.0);
    gl_Position = projectionMatrix * mvPos;
    vColor = aColor;
    vMacroFade = uMacroFade;
  }
`;

const MACRO_HALO_FRAGMENT_SHADER = /* glsl */ `
  uniform float uIsDark;

  varying vec3 vColor;
  varying float vMacroFade;

  void main() {
    if (vMacroFade < 0.01) discard;
    vec2 c = gl_PointCoord - vec2(0.5);
    float r = length(c) * 2.0;
    if (r > 1.0) discard;
    float disc = 1.0 - smoothstep(0.0, 1.0, r);
    float alpha = disc * disc * vMacroFade * (uIsDark > 0.5 ? 0.18 : 0.12);
    gl_FragColor = vec4(vColor, alpha);
  }
`;

const RIBBON_REST_VERTEX_SHADER = /* glsl */ `
  attribute vec3 aNext;
  attribute float aSide;
  attribute float aWidth;
  attribute vec3 aColor;
  attribute float aAlpha;
  attribute float aTier;

  uniform float uViewportHeight;
  uniform float uIsDark;

  varying vec3 vColor;
  varying float vAlpha;
  varying float vSide;
  varying float vTier;
  varying float vCamDist;

  void main() {
    vec4 worldPos = modelMatrix * vec4(position, 1.0);
    vec4 mvPos = viewMatrix * worldPos;
    vec4 mvNext = modelViewMatrix * vec4(aNext, 1.0);
    vec2 dir2 = mvNext.xy - mvPos.xy;
    float dlen = length(dir2);
    vec2 perp = dlen > 0.0001 ? vec2(-dir2.y, dir2.x) / dlen : vec2(0.0, 1.0);

    float camDist = distance(cameraPosition, worldPos.xyz);
    float widthScale = clamp(camDist / 160.0, uIsDark > 0.5 ? 0.08 : 0.12, 1.0);
    float maxPx = aTier < 0.5
      ? (uIsDark > 0.5 ? 2.5 : 2.8)
      : (uIsDark > 0.5 ? 1.25 : 1.55);
    float depth = max(-mvPos.z, 1.0);
    float pxPerWorld = max(0.0001, uViewportHeight * projectionMatrix[1][1] * 0.5 / depth);
    float minWorld = (uIsDark > 0.5 ? 0.65 : 0.95) / pxPerWorld;
    float finalWidth = clamp(aWidth * widthScale, minWorld * (aTier < 0.5 ? 1.0 : 0.72), maxPx / pxPerWorld);

    mvPos.xy += perp * aSide * finalWidth * 0.5;

    vCamDist = camDist;
    vColor = aColor;
    vAlpha = aAlpha;
    vSide = aSide;
    vTier = aTier;
    gl_Position = projectionMatrix * mvPos;
  }
`;

const RIBBON_REST_FRAGMENT_SHADER = /* glsl */ `
  uniform vec3 uFogColor;
  uniform float uFogDensity;
  uniform float uCloseRevealFar;
  uniform float uCloseRevealNear;
  uniform float uModuleFade;
  uniform float uIsDark;

  varying vec3 vColor;
  varying float vAlpha;
  varying float vSide;
  varying float vTier;
  varying float vCamDist;

  void main() {
    float tierReveal = vTier < 0.5
      ? mix(uIsDark > 0.5 ? 0.28 : 0.42, 1.0, uModuleFade)
      : smoothstep(uCloseRevealFar, uCloseRevealNear, vCamDist);
    if (tierReveal < 0.01) discard;

    float nearFade = smoothstep(uIsDark > 0.5 ? 10.0 : 6.0, uIsDark > 0.5 ? 42.0 : 24.0, vCamDist);
    if (nearFade < 0.01) discard;

    float edgeMask = 1.0 - smoothstep(uIsDark > 0.5 ? 0.32 : 0.44, 1.0, abs(vSide));
    float alpha = vAlpha * edgeMask * tierReveal * nearFade;
    if (alpha < 0.008) discard;

    vec3 col = vColor;
    if (uFogDensity > 0.0) {
      float fogFactor = 1.0 - exp(-uFogDensity * uFogDensity * vCamDist * vCamDist);
      col = mix(col, uFogColor, clamp(fogFactor * 0.8, 0.0, 0.78));
    }

    gl_FragColor = vec4(col, alpha);
  }
`;

const RIBBON_PULSE_VERTEX_SHADER = /* glsl */ `
  attribute vec3 aNext;
  attribute float aSide;
  attribute float aWidth;
  attribute vec3 aColor;
  attribute float aAlpha;
  attribute float aProgress;
  attribute float aSpeed;
  attribute float aPhase;
  attribute float aPulse;
  attribute float aTier;

  uniform float uViewportHeight;
  uniform float uIsDark;

  varying vec3 vColor;
  varying float vAlpha;
  varying float vSide;
  varying float vProgress;
  varying float vSpeed;
  varying float vPhase;
  varying float vPulse;
  varying float vTier;
  varying float vCamDist;

  void main() {
    vec4 worldPos = modelMatrix * vec4(position, 1.0);
    vec4 mvPos = viewMatrix * worldPos;
    vec4 mvNext = modelViewMatrix * vec4(aNext, 1.0);
    vec2 dir2 = mvNext.xy - mvPos.xy;
    float dlen = length(dir2);
    vec2 perp = dlen > 0.0001 ? vec2(-dir2.y, dir2.x) / dlen : vec2(0.0, 1.0);

    float camDist = distance(cameraPosition, worldPos.xyz);
    float widthScale = clamp(camDist / 160.0, 0.08, 1.0);
    float maxPx = aTier < -0.5 ? 4.2 : (aTier < 0.5 ? 2.8 : 1.5);
    float depth = max(-mvPos.z, 1.0);
    float pxPerWorld = max(0.0001, uViewportHeight * projectionMatrix[1][1] * 0.5 / depth);
    float minWorld = (uIsDark > 0.5 ? 0.7 : 1.1) / pxPerWorld;
    float finalWidth = clamp(aWidth * widthScale, minWorld * (aTier < -0.5 ? 1.4 : 0.85), maxPx / pxPerWorld);

    mvPos.xy += perp * aSide * finalWidth * 0.5;

    vCamDist = camDist;
    vColor = aColor;
    vAlpha = aAlpha;
    vSide = aSide;
    vProgress = aProgress;
    vSpeed = aSpeed;
    vPhase = aPhase;
    vPulse = aPulse;
    vTier = aTier;
    gl_Position = projectionMatrix * mvPos;
  }
`;

const RIBBON_PULSE_FRAGMENT_SHADER = /* glsl */ `
  uniform float uTime;
  uniform float uIsDark;
  uniform float uCloseRevealFar;
  uniform float uCloseRevealNear;
  uniform float uSelectedDensityAtten;

  varying vec3 vColor;
  varying float vAlpha;
  varying float vSide;
  varying float vProgress;
  varying float vSpeed;
  varying float vPhase;
  varying float vPulse;
  varying float vTier;
  varying float vCamDist;

  void main() {
    if (vPulse < 0.01 && vAlpha < 0.01) discard;

    float tierReveal = vTier < 0.5 ? 1.0 : smoothstep(uCloseRevealFar, uCloseRevealNear, vCamDist);
    if (tierReveal < 0.01) discard;

    float nearFade = smoothstep(uIsDark > 0.5 ? 10.0 : 6.0, uIsDark > 0.5 ? 42.0 : 24.0, vCamDist);
    if (nearFade < 0.01) discard;

    float head = fract(uTime * vSpeed + vPhase);
    float delta = head - vProgress;
    if (delta < 0.0) delta += 1.0;

    float cometHead = exp(-pow(min(delta, 1.0 - delta) * 18.0, 2.0));
    float cometTail = exp(-delta * 7.2) * step(delta, 0.55);
    float pulse = (cometHead * 0.96 + cometTail * 0.52) * vPulse;

    float edgeMask = 1.0 - smoothstep(0.28, 1.0, abs(vSide));
    float coreGlow = 1.0 - smoothstep(0.0, 0.55, abs(vSide));

    float densityScale = vTier < -0.5 ? uSelectedDensityAtten : 1.0;
    float whiteMix = uIsDark > 0.5
      ? (0.40 * coreGlow + pulse * 0.16) * mix(0.32, 1.0, densityScale)
      : 0.06;
    vec3 pulseColor = mix(vColor, vec3(0.92, 0.99, 0.98), whiteMix);
    vec3 color = mix(vColor, pulseColor, clamp(pulse, 0.0, 1.0));
    float alpha = clamp(
      (vAlpha + pulse * (uIsDark > 0.5 ? 0.68 : 0.58)) * edgeMask * tierReveal * nearFade * densityScale,
      0.0,
      0.94
    );
    if (alpha < 0.01) discard;

    gl_FragColor = vec4(color, alpha);
  }
`;

const MACRO_TRUNK_VERTEX_SHADER = /* glsl */ `
  attribute vec3 aNext;
  attribute float aSide;
  attribute float aWidth;
  attribute vec3 aColor;
  attribute float aProgress;
  attribute float aPhase;

  uniform float uViewportHeight;

  varying vec3 vColor;
  varying float vSide;
  varying float vProgress;
  varying float vPhase;

  void main() {
    vec4 mvPos = modelViewMatrix * vec4(position, 1.0);
    vec4 mvNext = modelViewMatrix * vec4(aNext, 1.0);
    vec2 dir2 = mvNext.xy - mvPos.xy;
    float dlen = length(dir2);
    vec2 perp = dlen > 0.0001 ? vec2(-dir2.y, dir2.x) / dlen : vec2(0.0, 1.0);

    float depth = max(-mvPos.z, 1.0);
    float pxPerWorld = max(0.0001, uViewportHeight * projectionMatrix[1][1] * 0.5 / depth);
    float finalWidth = min(aWidth, 5.5 / pxPerWorld);
    mvPos.xy += perp * aSide * finalWidth * 0.5;

    vColor = aColor;
    vSide = aSide;
    vProgress = aProgress;
    vPhase = aPhase;
    gl_Position = projectionMatrix * mvPos;
  }
`;

const MACRO_TRUNK_FRAGMENT_SHADER = /* glsl */ `
  uniform float uTime;
  uniform float uMacroFade;
  uniform float uIsDark;

  varying vec3 vColor;
  varying float vSide;
  varying float vProgress;
  varying float vPhase;

  void main() {
    if (uMacroFade < 0.01) discard;
    float edgeMask = 1.0 - smoothstep(0.3, 1.0, abs(vSide));
    float flow = exp(-pow(abs(fract(uTime * 0.18 + vPhase) - vProgress) * 9.0, 2.0));
    vec3 col = mix(vColor, vec3(0.92, 0.99, 0.98), uIsDark > 0.5 ? flow * 0.28 : 0.04);
    float alpha = (uIsDark > 0.5 ? (0.32 + flow * 0.24) : (0.48 + flow * 0.28)) * edgeMask * uMacroFade;
    gl_FragColor = vec4(col, alpha);
  }
`;

// Orthogonal ground-level PCB data bus shader for Code City 3D (y = 1.6).
const CITY_PCB_VERTEX_SHADER = /* glsl */ `
  attribute vec3 aColor;
  attribute float aProgress;
  attribute float aPhase;
  attribute float aWeight;
  attribute float aSide;

  varying vec3 vColor;
  varying float vProgress;
  varying float vPhase;
  varying float vWeight;
  varying float vSide;

  void main() {
    vColor = aColor;
    vProgress = aProgress;
    vPhase = aPhase;
    vWeight = aWeight;
    vSide = aSide;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

const CITY_PCB_FRAGMENT_SHADER = /* glsl */ `
  uniform float uTime;
  uniform float uIsDark;
  uniform float uFocusDim;
  uniform vec3 uPulseColor;

  varying vec3 vColor;
  varying float vProgress;
  varying float vPhase;
  varying float vWeight;
  varying float vSide;

  void main() {
    float edgeMask = 1.0 - smoothstep(0.42, 1.0, abs(vSide));
    float speed = 0.09 + vWeight * 0.08;
    float head = fract(uTime * speed + vPhase);
    float delta = head - vProgress;
    if (delta < 0.0) delta += 1.0;

    float microPulse = exp(-pow(min(delta, 1.0 - delta) * 22.0, 2.0));
    float trail = exp(-delta * 8.5) * step(delta, 0.38);
    float energy = clamp(microPulse * 0.96 + trail * 0.48, 0.0, 1.0);

    vec3 col = mix(vColor, uPulseColor, energy * (uIsDark > 0.5 ? 0.78 : 0.54));
    float baseAlpha = uIsDark > 0.5
      ? (0.40 + vWeight * 0.28)
      : (0.46 + vWeight * 0.30);
    float alpha = (baseAlpha + energy * (uIsDark > 0.5 ? 0.38 : 0.30)) * edgeMask * uFocusDim;
    if (alpha < 0.01) discard;
    gl_FragColor = vec4(col, clamp(alpha, 0.0, 0.95));
  }
`;

// Restrained elevated inter-district backbone skyway shader for Code City 3D.
const CITY_SKYWAY_FRAGMENT_SHADER = /* glsl */ `
  uniform float uTime;
  uniform float uIsDark;
  uniform float uFocusDim;

  varying vec3 vColor;
  varying float vSide;
  varying float vProgress;
  varying float vPhase;

  void main() {
    float edgeMask = 1.0 - smoothstep(0.28, 1.0, abs(vSide));
    float head = fract(uTime * 0.14 + vPhase);
    float delta = head - vProgress;
    if (delta < 0.0) delta += 1.0;
    float pulse = exp(-pow(min(delta, 1.0 - delta) * 18.0, 2.0)) * 0.72
      + exp(-delta * 8.0) * step(delta, 0.36) * 0.30;
    vec3 col = mix(vColor, vec3(0.76, 0.96, 0.92), uIsDark > 0.5 ? pulse * 0.30 : 0.04);
    float baseAlpha = uIsDark > 0.5 ? 0.24 : 0.34;
    float alpha = (baseAlpha + pulse * (uIsDark > 0.5 ? 0.20 : 0.18)) * edgeMask * uFocusDim;
    if (alpha < 0.008) discard;
    gl_FragColor = vec4(col, clamp(alpha, 0.0, 0.78));
  }
`;

// ---------------------------------------------------------------------------
// Geometry & Classification Helpers
// ---------------------------------------------------------------------------

function classifyNodeRole(label: string): NodeRole {
  const lower = label.toLowerCase();
  if (
    lower.includes("file") ||
    lower.includes("module") ||
    lower.includes("package") ||
    lower.includes("folder") ||
    lower.includes("dir") ||
    lower.includes("namespace")
  ) {
    return "file";
  }
  if (
    lower.includes("class") ||
    lower.includes("component") ||
    lower.includes("interface") ||
    lower.includes("struct") ||
    lower.includes("type") ||
    lower.includes("enum")
  ) {
    return "class";
  }
  return "fn";
}

function formatRoleChip(role: NodeRole, degree: number): string {
  return `${role} · deg ${degree}`;
}

function classifyStrataTier(domain: string, filePath: string): number {
  const cleanDomain = `/${domain.toLowerCase()}/`;
  if (STRATA_FRONTEND_RE.test(cleanDomain)) return 0;
  if (STRATA_CORE_RE.test(cleanDomain)) return 1;
  const normPath = `/${filePath.replace(/\\/g, "/").toLowerCase()}`;
  if (STRATA_FRONTEND_RE.test(normPath)) return 0;
  if (STRATA_CORE_RE.test(normPath)) return 1;
  return 2;
}

function smoothstep(edge0: number, edge1: number, x: number): number {
  const t = Math.max(0, Math.min(1, (x - edge0) / (edge1 - edge0)));
  return t * t * (3 - 2 * t);
}

/**
 * Merges simple indexed or non-indexed BufferGeometries sharing position and normal attributes
 * into a single non-indexed BufferGeometry for pooled InstancedMesh rendering.
 */
function mergeSimpleGeometries(geometries: THREE.BufferGeometry[]): THREE.BufferGeometry {
  const nonIndexed = geometries.map((g) => {
    const copy = g.index ? g.toNonIndexed() : g.clone();
    if (!copy.getAttribute("normal")) copy.computeVertexNormals();
    return copy;
  });

  let totalVerts = 0;
  for (const g of nonIndexed) {
    totalVerts += g.getAttribute("position").count;
  }

  const positions = new Float32Array(totalVerts * 3);
  const normals = new Float32Array(totalVerts * 3);
  let offset = 0;

  for (const g of nonIndexed) {
    const pos = g.getAttribute("position");
    const norm = g.getAttribute("normal");
    for (let i = 0; i < pos.count; i += 1) {
      const o = (offset + i) * 3;
      positions[o] = pos.getX(i);
      positions[o + 1] = pos.getY(i);
      positions[o + 2] = pos.getZ(i);
      normals[o] = norm.getX(i);
      normals[o + 1] = norm.getY(i);
      normals[o + 2] = norm.getZ(i);
    }
    offset += pos.count;
    g.dispose();
  }

  const merged = new THREE.BufferGeometry();
  merged.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  merged.setAttribute("normal", new THREE.BufferAttribute(normals, 3));
  return merged;
}

function createStudioLights(palette: ThemePalette): StudioLights {
  const hemi = new THREE.HemisphereLight(0xffffff, 0xe2e8f0, 0);
  const ambient = new THREE.AmbientLight(0xffffff, 0.55);
  const key = new THREE.DirectionalLight(0xffffff, 1.55);
  const fill = new THREE.DirectionalLight(0xf1f5f9, 0);
  const rim = new THREE.DirectionalLight(palette.primary.getHex(), 0.9);
  const lights: StudioLights = { hemi, ambient, key, fill, rim };
  updateStudioLights(lights, palette);
  return lights;
}

function updateStudioLights(lights: StudioLights, palette: ThemePalette): void {
  if (palette.isDark) {
    lights.hemi.color.setHex(0xcbd5e1);
    lights.hemi.groundColor.setHex(0x0f172a);
    lights.hemi.intensity = 0.28;
    lights.ambient.intensity = 0.42;
    lights.key.color.setHex(0xf8fafc);
    lights.key.intensity = 1.48;
    lights.key.position.set(220, 320, 260);
    lights.fill.color.setHex(0x94a3b8);
    lights.fill.intensity = 0.34;
    lights.fill.position.set(-260, 140, -180);
    lights.rim.color.copy(palette.primary);
    lights.rim.intensity = 0.85;
    lights.rim.position.set(-180, 90, -260);
  } else {
    lights.hemi.color.setHex(0xffffff);
    lights.hemi.groundColor.setHex(0xdce4ee);
    lights.hemi.intensity = 1.38;
    lights.ambient.intensity = 0.52;
    lights.key.color.setHex(0xffffff);
    lights.key.intensity = 1.72;
    lights.key.position.set(220, 340, 280);
    lights.fill.color.setHex(0xf1f5f9);
    lights.fill.intensity = 0.82;
    lights.fill.position.set(-260, 160, 240);
    lights.rim.color.setHex(0xe0f2fe);
    lights.rim.intensity = 0.62;
    lights.rim.position.set(-190, 60, -260);
  }
}

function getRestingEdgeColor(
  palette: ThemePalette,
  srcDomainColor: THREE.Color,
  isBackbone: boolean,
  out: THREE.Color
): THREE.Color {
  if (palette.isDark) {
    out.copy(palette.borderStrong).lerp(palette.primary, 0.26);
    out.lerp(srcDomainColor, isBackbone ? 0.42 : 0.28);
    return out;
  }
  // Crisp editorial blueprint slate ink tinted gently toward the domain jewel color.
  out.set("#334155");
  const deepDomain = srcDomainColor.clone().multiplyScalar(0.84);
  out.lerp(deepDomain, isBackbone ? 0.38 : 0.26);
  return out;
}

function getRestingEdgeAlpha(
  palette: ThemePalette,
  isBackbone: boolean,
  maxDeg: number,
  isCrossLayer: boolean
): number {
  if (palette.isDark) {
    if (isCrossLayer) return 0.28 * (0.58 + 0.85 / Math.sqrt(Math.max(1, maxDeg)));
    return isBackbone
      ? 0.23 * (0.55 + 0.9 / Math.sqrt(Math.max(1, maxDeg)))
      : 0.16;
  }
  if (isCrossLayer) return 0.50 * (0.65 + 0.72 / Math.sqrt(Math.max(1, maxDeg)));
  return isBackbone
    ? 0.44 * (0.64 + 0.75 / Math.sqrt(Math.max(1, maxDeg)))
    : 0.32;
}

function getNodeColorHex(palette: ThemePalette, slot: number): string {
  const c = palette.domainColors[slot] ?? palette.primary;
  return `#${c.getHexString()}`;
}

/**
 * Extracts sanitized graph data paired with aligned layout positions so callers
 * passing either pre-sanitized or raw graphs always maintain strict index parity.
 */
function prepareSanitizedGraph(ctx: CodeSceneContext): {
  graph: CodebaseGraphResponse;
  rawPositions: Float32Array;
} {
  const rawNodes = ctx.data.nodes;
  const origPos = ctx.layout.positions;
  const hasAlignedLayout = origPos.length === rawNodes.length * 3;
  const clean = sanitizeCodeGraph(ctx.data, ctx.showBuiltins);

  if (clean.nodes.length === rawNodes.length && hasAlignedLayout) {
    return { graph: clean, rawPositions: origPos };
  }

  const origIndexById = new Map<number, number>();
  for (let i = 0; i < rawNodes.length; i += 1) {
    origIndexById.set(rawNodes[i].id, i);
  }

  const outPositions = new Float32Array(clean.nodes.length * 3);
  const goldenAngle = Math.PI * (3 - Math.sqrt(5));
  for (let i = 0; i < clean.nodes.length; i += 1) {
    const origIdx = origIndexById.get(clean.nodes[i].id);
    if (hasAlignedLayout && origIdx !== undefined) {
      outPositions[i * 3] = origPos[origIdx * 3];
      outPositions[i * 3 + 1] = origPos[origIdx * 3 + 1];
      outPositions[i * 3 + 2] = origPos[origIdx * 3 + 2];
    } else {
      const y = 1 - (i / Math.max(1, clean.nodes.length - 1)) * 2;
      const rr = Math.sqrt(Math.max(0, 1 - y * y));
      const th = goldenAngle * i;
      const rad = 110;
      outPositions[i * 3] = Math.cos(th) * rr * rad;
      outPositions[i * 3 + 1] = y * rad * 0.72;
      outPositions[i * 3 + 2] = Math.sin(th) * rr * rad;
    }
  }
  return { graph: clean, rawPositions: outPositions };
}

const CITY_DOWNTOWN_DOMAIN_RE =
  /(?:^|[-_/])(?:core|api|cognitive|backend|server|orchestr|agents?|services?)(?:$|[-_/])/i;

/**
 * Builds a flat horizontal quad-strip polyline at fixed elevation y along XZ waypoints
 * with optional bevel/chamfer at corners for clean orthogonal PCB traces.
 */
function appendFlatPcbPolyline(
  positions: number[],
  colors: number[],
  progresses: number[],
  phases: number[],
  weights: number[],
  sides: number[],
  indices: number[],
  pts: Array<{ x: number; z: number }>,
  y: number,
  halfWidth: number,
  color: THREE.Color,
  phase: number,
  weight: number
): void {
  if (pts.length < 2) return;
  let totalLen = 0;
  const cumLen: number[] = [0];
  for (let i = 1; i < pts.length; i += 1) {
    totalLen += Math.hypot(pts[i].x - pts[i - 1].x, pts[i].z - pts[i - 1].z);
    cumLen.push(totalLen);
  }
  if (totalLen < 0.5) return;

  const baseV = positions.length / 3;
  for (let i = 0; i < pts.length; i += 1) {
    const prev = pts[Math.max(0, i - 1)];
    const next = pts[Math.min(pts.length - 1, i + 1)];
    let tx = next.x - prev.x;
    let tz = next.z - prev.z;
    const tLen = Math.hypot(tx, tz);
    if (tLen < 0.0001) {
      tx = 1;
      tz = 0;
    } else {
      tx /= tLen;
      tz /= tLen;
    }
    const nx = -tz;
    const nz = tx;
    const prog = cumLen[i] / totalLen;

    positions.push(pts[i].x + nx * halfWidth, y, pts[i].z + nz * halfWidth);
    positions.push(pts[i].x - nx * halfWidth, y, pts[i].z - nz * halfWidth);
    colors.push(color.r, color.g, color.b, color.r, color.g, color.b);
    progresses.push(prog, prog);
    phases.push(phase, phase);
    weights.push(weight, weight);
    sides.push(1, -1);
  }

  for (let i = 0; i < pts.length - 1; i += 1) {
    const a0 = baseV + i * 2;
    indices.push(a0, a0 + 1, a0 + 2, a0 + 1, a0 + 3, a0 + 2);
  }
}

/**
 * Generates an orthogonal Manhattan + 45-degree chamfered PCB trace between two XZ points.
 */
function buildManhattanChamferPath(
  ax: number,
  az: number,
  bx: number,
  bz: number,
  preferHorizontalFirst: boolean,
  laneOffset: number
): Array<{ x: number; z: number }> {
  const dx = bx - ax;
  const dz = bz - az;
  const chamfer = Math.min(12, Math.abs(dx) * 0.35, Math.abs(dz) * 0.35);
  if (chamfer < 1.5) {
    return [
      { x: ax, z: az },
      { x: bx, z: bz },
    ];
  }
  const sx = dx >= 0 ? 1 : -1;
  const sz = dz >= 0 ? 1 : -1;
  if (preferHorizontalFirst) {
    const elbowX = bx + laneOffset;
    const cx = Math.min(Math.abs(elbowX - ax) * 0.4, Math.abs(dz) * 0.4, 11);
    return [
      { x: ax, z: az },
      { x: elbowX - sx * cx, z: az },
      { x: elbowX, z: az + sz * cx },
      { x: elbowX, z: bz },
      { x: bx, z: bz },
    ];
  }
  const elbowZ = bz + laneOffset;
  const cz = Math.min(Math.abs(elbowZ - az) * 0.4, Math.abs(dx) * 0.4, 11);
  return [
    { x: ax, z: az },
    { x: ax, z: elbowZ - sz * cz },
    { x: ax + sx * cz, z: elbowZ },
    { x: bx, z: elbowZ },
    { x: bx, z: bz },
  ];
}

function getCityPcbPalette(palette: ThemePalette): {
  tracePrimary: THREE.Color;
  traceSecondary: THREE.Color;
  pulse: THREE.Color;
  skywayTint: THREE.Color;
} {
  if (palette.isDark) {
    return {
      tracePrimary: new THREE.Color("#20bfa9"),
      traceSecondary: new THREE.Color("#0f766e"),
      pulse: new THREE.Color("#38bdf8"),
      skywayTint: new THREE.Color("#2dd4bf"),
    };
  }
  return {
    tracePrimary: new THREE.Color("#047857"),
    traceSecondary: new THREE.Color("#334155"),
    pulse: new THREE.Color("#0284c7"),
    skywayTint: new THREE.Color("#0f766e"),
  };
}

/**
 * Dependency-ordered Widescreen 16:9 Radial-Grid Urban Masterplan for Code City 3D.
 * Places the highest real cross-domain hub domains inside a Central Downtown Core
 * framed by an open ring-bus boulevard, then expands satellite districts horizontally
 * into a 1.65:1 widescreen architectural metropolis closest to connected partners.
 */
function computeDistrictLayout(
  nodeMetas: CodeNodeMeta[],
  domainGroups: Map<string, number[]>,
  rawEdges: CodebaseGraphResponse["edges"],
  nodeIndexById: Map<number, number>
): {
  districts: DistrictRecord[];
  positions: Float32Array;
  boundingRadius: number;
  pcbPlan: CityPcbPlan;
  crossWeights: Map<string, { a: string; b: string; count: number }>;
  halfX: number;
  halfZ: number;
  maxTowerHeight: number;
} {
  const nodeCount = nodeMetas.length;
  const positions = new Float32Array(nodeCount * 3);

  // Measure real cross-domain dependency weights (excluding builtins when filtered out).
  const crossWeights = new Map<string, { a: string; b: string; count: number }>();
  const crossDegreeByDomain = new Map<string, number>();
  const adjByDomain = new Map<string, Array<{ partner: string; weight: number }>>();

  for (let i = 0; i < rawEdges.length; i += 1) {
    const edge = rawEdges[i];
    const s = nodeIndexById.get(edge.source);
    const t = nodeIndexById.get(edge.target);
    if (s === undefined || t === undefined || s === t) continue;
    const ms = nodeMetas[s];
    const mt = nodeMetas[t];
    if (ms.domain === mt.domain) continue;
    const a = ms.domain < mt.domain ? ms.domain : mt.domain;
    const b = ms.domain < mt.domain ? mt.domain : ms.domain;
    const key = `${a}\u0000${b}`;
    const existing = crossWeights.get(key);
    if (existing) existing.count += 1;
    else crossWeights.set(key, { a, b, count: 1 });
  }

  for (const w of crossWeights.values()) {
    crossDegreeByDomain.set(w.a, (crossDegreeByDomain.get(w.a) ?? 0) + w.count);
    crossDegreeByDomain.set(w.b, (crossDegreeByDomain.get(w.b) ?? 0) + w.count);
    const la = adjByDomain.get(w.a);
    if (la) la.push({ partner: w.b, weight: w.count });
    else adjByDomain.set(w.a, [{ partner: w.b, weight: w.count }]);
    const lb = adjByDomain.get(w.b);
    if (lb) lb.push({ partner: w.a, weight: w.count });
    else adjByDomain.set(w.b, [{ partner: w.a, weight: w.count }]);
  }

  const entries = [...domainGroups.entries()].map(([domain, members]) => {
    members.sort((a, b) => nodeMetas[b].node.degree - nodeMetas[a].node.degree);
    const count = members.length;
    const cols = Math.max(2, Math.ceil(Math.sqrt(count)));
    const rows = Math.max(2, Math.ceil(count / cols));
    const cellSpacing = 13.5;
    const width = Math.max(48, cols * cellSpacing + 22);
    const depth = Math.max(48, rows * cellSpacing + 22);
    const crossDeg = crossDegreeByDomain.get(domain) ?? 0;
    const isCoreNamed = CITY_DOWNTOWN_DOMAIN_RE.test(domain);
    const downtownScore = crossDeg * 1.0 + (isCoreNamed ? 24 : 0) + Math.sqrt(count) * 2.2;
    return {
      domain,
      members,
      cols,
      rows,
      cellSpacing,
      width,
      depth,
      crossDeg,
      downtownScore,
      hubIdx: members[0] ?? 0,
    };
  });

  entries.sort((a, b) => {
    if (b.downtownScore !== a.downtownScore) return b.downtownScore - a.downtownScore;
    return b.members.length - a.members.length;
  });

  const avenueGap = 24;
  const downtownAvenueX = 36;
  const downtownAvenueZ = 24;
  const downtownCount = entries.length <= 2 ? entries.length : Math.min(4, entries.length);
  const placedMap = new Map<
    string,
    typeof entries[number] & { cx: number; cz: number; isDowntown: boolean }
  >();
  const placedBoxes: Array<{ minX: number; maxX: number; minZ: number; maxZ: number }> = [];

  const registerBox = (cx: number, cz: number, w: number, d: number) => {
    placedBoxes.push({
      minX: cx - w * 0.5,
      maxX: cx + w * 0.5,
      minZ: cz - d * 0.5,
      maxZ: cz + d * 0.5,
    });
  };

  const isBoxFree = (cx: number, cz: number, w: number, d: number, pad: number): boolean => {
    const minX = cx - w * 0.5 - pad;
    const maxX = cx + w * 0.5 + pad;
    const minZ = cz - d * 0.5 - pad;
    const maxZ = cz + d * 0.5 + pad;
    for (let i = 0; i < placedBoxes.length; i += 1) {
      const b = placedBoxes[i];
      if (minX < b.maxX && maxX > b.minX && minZ < b.maxZ && maxZ > b.minZ) return false;
    }
    return true;
  };

  // Phase 1: Anchor Central Downtown Core around (0, 0) with a wide central fly-through boulevard.
  const downtown = entries.slice(0, downtownCount);
  if (downtown.length === 1) {
    const e = downtown[0];
    placedMap.set(e.domain, { ...e, cx: 0, cz: 0, isDowntown: true });
    registerBox(0, 0, e.width, e.depth);
  } else if (downtown.length === 2) {
    const a = downtown[0];
    const b = downtown[1];
    const cxA = -(a.width * 0.5 + downtownAvenueX * 0.5);
    const cxB = b.width * 0.5 + downtownAvenueX * 0.5;
    placedMap.set(a.domain, { ...a, cx: cxA, cz: 0, isDowntown: true });
    placedMap.set(b.domain, { ...b, cx: cxB, cz: 0, isDowntown: true });
    registerBox(cxA, 0, a.width, a.depth);
    registerBox(cxB, 0, b.width, b.depth);
  } else if (downtown.length === 3) {
    const a = downtown[0];
    const b = downtown[1];
    const c = downtown[2];
    const czA = -(a.depth * 0.5 + downtownAvenueZ * 0.5);
    const czBottom = Math.max(b.depth, c.depth) * 0.5 + downtownAvenueZ * 0.5;
    const cxB = -(b.width * 0.5 + downtownAvenueX * 0.5);
    const cxC = c.width * 0.5 + downtownAvenueX * 0.5;
    placedMap.set(a.domain, { ...a, cx: 0, cz: czA, isDowntown: true });
    placedMap.set(b.domain, { ...b, cx: cxB, cz: czBottom, isDowntown: true });
    placedMap.set(c.domain, { ...c, cx: cxC, cz: czBottom, isDowntown: true });
    registerBox(0, czA, a.width, a.depth);
    registerBox(cxB, czBottom, b.width, b.depth);
    registerBox(cxC, czBottom, c.width, c.depth);
  } else if (downtown.length >= 4) {
    // Clean 2x2 Downtown Core quadrants framing a wide central avenue along X = 0.
    const qCoords = [
      { sx: -1, sz: -1 },
      { sx: 1, sz: -1 },
      { sx: -1, sz: 1 },
      { sx: 1, sz: 1 },
    ];
    for (let i = 0; i < 4; i += 1) {
      const e = downtown[i];
      const cx = qCoords[i].sx * (e.width * 0.5 + downtownAvenueX * 0.5);
      const cz = qCoords[i].sz * (e.depth * 0.5 + downtownAvenueZ * 0.5);
      placedMap.set(e.domain, { ...e, cx, cz, isDowntown: true });
      registerBox(cx, cz, e.width, e.depth);
    }
  }

  // Compute Central Urban Ring Bus right outside Downtown Core inside the boulevard corridor.
  let coreHalfX = 68;
  let coreHalfZ = 56;
  for (const b of placedBoxes) {
    coreHalfX = Math.max(coreHalfX, Math.abs(b.minX), Math.abs(b.maxX));
    coreHalfZ = Math.max(coreHalfZ, Math.abs(b.minZ), Math.abs(b.maxZ));
  }
  const pcbPlan: CityPcbPlan = {
    ringHalfX: coreHalfX + 16,
    ringHalfZ: coreHalfZ + 14,
    ringY: 1.85,
  };

  // Phase 2: Place satellite districts into a 1.65:1 widescreen rectangular metropolis
  // pulled toward their connected already-placed partner districts.
  const ringCorridorPad = 24;
  const satellites = entries.slice(downtownCount);
  satellites.sort((a, b) => {
    if (b.crossDeg !== a.crossDeg) return b.crossDeg - a.crossDeg;
    return b.members.length - a.members.length;
  });

  const blockStepX = 40;
  const blockStepZ = 22;
  for (let si = 0; si < satellites.length; si += 1) {
    const e = satellites[si];
    const links = adjByDomain.get(e.domain) ?? [];
    let wx = 0;
    let wz = 0;
    let totalW = 0;
    for (const l of links) {
      const partner = placedMap.get(l.partner);
      if (!partner) continue;
      wx += partner.cx * l.weight;
      wz += partner.cz * l.weight;
      totalW += l.weight;
    }

    // Ideal angle biased cleanly onto the horizontal widescreen band when unlinked.
    const preferredAngle =
      totalW > 0
        ? Math.atan2(wz / totalW, (wx / totalW) * 0.72)
        : ((si * 2.39996) % (Math.PI * 2));

    let bestX = Math.cos(preferredAngle) * (pcbPlan.ringHalfX + e.width * 0.5 + 36);
    let bestZ = Math.sin(preferredAngle) * (pcbPlan.ringHalfZ + e.depth * 0.5 + 24);
    let bestScore = Infinity;

    const minClearX = pcbPlan.ringHalfX + ringCorridorPad;
    const minClearZ = pcbPlan.ringHalfZ + ringCorridorPad;
    const maxSearchRing = 10;

    for (let ring = 0; ring <= maxSearchRing; ring += 1) {
      const radiusX = minClearX + e.width * 0.5 + ring * blockStepX;
      const radiusZ = minClearZ + e.depth * 0.5 + ring * blockStepZ;
      const samples = 28 + ring * 8;
      for (let k = 0; k < samples; k += 1) {
        const ang = (k / samples) * Math.PI * 2;
        // High-exponent superellipse gives a crisp 1.65:1 rectangular urban block silhouette.
        const ca = Math.cos(ang);
        const sa = Math.sin(ang);
        const pNorm = Math.pow(Math.pow(Math.abs(ca), 5) + Math.pow(Math.abs(sa), 5), 0.2);
        const cx = (ca / pNorm) * radiusX;
        const cz = (sa / pNorm) * radiusZ;

        // Ensure candidate plinth stays strictly outside the Central Ring Bus corridor.
        const hitsRing =
          Math.abs(cx) - e.width * 0.5 < pcbPlan.ringHalfX + 14 &&
          Math.abs(cz) - e.depth * 0.5 < pcbPlan.ringHalfZ + 12;
        if (hitsRing) continue;
        if (!isBoxFree(cx, cz, e.width, e.depth, avenueGap)) continue;

        let linkCost = 0;
        if (totalW > 0) {
          for (const l of links) {
            const partner = placedMap.get(l.partner);
            if (!partner) continue;
            linkCost += l.weight * Math.hypot((cx - partner.cx) * 0.72, (cz - partner.cz) * 1.15);
          }
          linkCost /= totalW;
        }
        // Favor 1.65:1 horizontal X elongation so the metropolis fills a 16:9 screen.
        const widescreenCost = Math.hypot(cx * 0.62, cz * 1.08) * 0.85;
        const angDiff = Math.abs(Math.atan2(Math.sin(ang - preferredAngle), Math.cos(ang - preferredAngle)));
        const score = linkCost * 0.66 + widescreenCost + angDiff * 16;
        if (score < bestScore) {
          bestScore = score;
          bestX = cx;
          bestZ = cz;
        }
      }
      if (bestScore < Infinity && ring >= 1) break;
    }

    placedMap.set(e.domain, { ...e, cx: bestX, cz: bestZ, isDowntown: false });
    registerBox(bestX, bestZ, e.width, e.depth);
  }

  // Re-center world around bounding box midpoint? Keep (0,0) anchored to Downtown Ring Bus
  // so camera presets and ring bus stay cleanly symmetrical.
  const districts: DistrictRecord[] = [];
  let maxR = Math.hypot(pcbPlan.ringHalfX, pcbPlan.ringHalfZ) + 40;

  for (const p of placedMap.values()) {
    const { members, cols, rows, cellSpacing, cx, cz } = p;
    const centerC = (cols - 1) * 0.5;
    const centerR = (rows - 1) * 0.5;
    const slots: Array<{ gx: number; gz: number; dist: number }> = [];
    for (let r = 0; r < rows; r += 1) {
      for (let c = 0; c < cols; c += 1) {
        const dx = c - centerC;
        const dz = r - centerR;
        slots.push({ gx: c, gz: r, dist: dx * dx + dz * dz });
      }
    }
    slots.sort((a, b) => a.dist - b.dist);

    let maxTowerH = 16;
    for (let rank = 0; rank < members.length; rank += 1) {
      const idx = members[rank];
      const slot = slots[rank];
      const x = cx + (slot.gx - centerC) * cellSpacing;
      const z = cz + (slot.gz - centerR) * cellSpacing;
      const meta = nodeMetas[idx];
      const h = meta.towerHeight;
      positions[idx * 3] = x;
      positions[idx * 3 + 1] = h;
      positions[idx * 3 + 2] = z;
      if (h > maxTowerH) maxTowerH = h;
      const d = Math.hypot(x, h * 0.72, z);
      if (d > maxR) maxR = d;
    }

    // Place District Gateway Substation on the plinth's inner edge facing the Central Ring Bus.
    const dirToCenterX = -cx;
    const dirToCenterZ = -cz;
    let gwX = cx;
    let gwZ = cz;
    if (Math.hypot(dirToCenterX, dirToCenterZ) < 1) {
      gwZ = cz + p.depth * 0.5 - 3;
    } else if (Math.abs(dirToCenterX) / p.width >= Math.abs(dirToCenterZ) / p.depth) {
      gwX = cx + (dirToCenterX >= 0 ? p.width * 0.5 - 1.5 : -p.width * 0.5 + 1.5);
      gwZ = cz;
    } else {
      gwX = cx;
      gwZ = cz + (dirToCenterZ >= 0 ? p.depth * 0.5 - 1.5 : -p.depth * 0.5 + 1.5);
    }

    const cornerDist = Math.hypot(
      Math.abs(cx) + p.width * 0.5,
      maxTowerH * 0.36,
      Math.abs(cz) + p.depth * 0.5
    );
    if (cornerDist > maxR) maxR = cornerDist;

    districts.push({
      domain: p.domain,
      domainSlot: getDomainColorSlot(p.domain),
      nodeCount: members.length,
      crossDegree: p.crossDeg,
      cx,
      cz,
      width: p.width,
      depth: p.depth,
      hubHeight: maxTowerH,
      hubIdx: p.hubIdx,
      gatewayX: gwX,
      gatewayZ: gwZ,
      isDowntown: p.isDowntown,
    });
  }

  districts.sort((a, b) => b.crossDegree - a.crossDegree || b.nodeCount - a.nodeCount);
  let cityHalfX = pcbPlan.ringHalfX + 36;
  let cityHalfZ = pcbPlan.ringHalfZ + 32;
  let maxTowerHeight = 60;
  for (const d of districts) {
    cityHalfX = Math.max(cityHalfX, Math.abs(d.cx) + d.width * 0.5);
    cityHalfZ = Math.max(cityHalfZ, Math.abs(d.cz) + d.depth * 0.5);
    if (d.hubHeight > maxTowerHeight) maxTowerHeight = d.hubHeight;
  }
  return {
    districts,
    positions,
    boundingRadius: Math.max(175, maxR),
    pcbPlan,
    crossWeights,
    halfX: cityHalfX,
    halfZ: cityHalfZ,
    maxTowerHeight,
  };
}

function computeStrataLayout(
  nodeMetas: CodeNodeMeta[]
): { positions: Float32Array; deckCounts: [number, number, number]; boundingRadius: number } {
  const nodeCount = nodeMetas.length;
  const positions = new Float32Array(nodeCount * 3);
  const deckCounts: [number, number, number] = [0, 0, 0];
  const goldenAngle = Math.PI * (3 - Math.sqrt(5));

  for (let tier = 0; tier < 3; tier += 1) {
    const members: number[] = [];
    for (let i = 0; i < nodeCount; i += 1) {
      if (nodeMetas[i].tier === tier) members.push(i);
    }
    deckCounts[tier] = members.length;
    if (members.length === 0) continue;

    // Sort highest-degree orchestrators first so each floor forms a top-to-bottom 3D pyramid.
    members.sort((a, b) => nodeMetas[b].node.degree - nodeMetas[a].node.degree);
    const deckY = STRATA_DECK_Y[tier];
    const total = members.length;
    const apexCount = Math.max(1, Math.min(24, Math.ceil(total * 0.08)));
    const midCount = Math.max(0, Math.ceil(total * 0.32));

    for (let k = 0; k < total; k += 1) {
      const idx = members[k];
      const meta = nodeMetas[idx];
      const slotOffset = (meta.domainSlot / 6) * Math.PI * 2;
      const jitter = deterministicHash(idx * 2.17 + tier * 13.7);

      let r = 0;
      let yOffset = 8;
      let angle = k * goldenAngle + slotOffset * 0.35;

      if (k < apexCount) {
        // Apex tier (top ~8% orchestrators/entry hubs): tight core at the top of the floor.
        meta.isPyramidApex = true;
        const frac = apexCount === 1 ? 0 : k / (apexCount - 1);
        r = k === 0 ? 0 : 12 + Math.sqrt(frac) * 26;
        yOffset = k === 0 ? 115 : 112 - frac * 22;
        angle = k * goldenAngle + slotOffset * 0.15;
      } else if (k < apexCount + midCount) {
        // Mid-pyramid tiers (middle ~32% services/modules): stepped concentric rings.
        meta.isPyramidApex = false;
        const mk = k - apexCount;
        const frac = midCount <= 1 ? 0.5 : mk / (midCount - 1);
        r = 45 + Math.sqrt(frac) * 70;
        yOffset = 82 - frac * 48;
        angle = mk * goldenAngle + slotOffset * 0.45 + (jitter - 0.5) * 0.16;
      } else {
        // Pyramid base (bottom ~60% leaves/helpers/tests): widest domain-grouped apron.
        meta.isPyramidApex = false;
        const bk = k - apexCount - midCount;
        const baseTotal = Math.max(1, total - apexCount - midCount);
        const frac = baseTotal <= 1 ? 0.5 : bk / (baseTotal - 1);
        r = 115 + Math.sqrt(frac) * 80;
        yOffset = 30 - frac * 22;
        angle = slotOffset + (bk * goldenAngle) * 0.28 + (jitter - 0.5) * 0.55;
      }

      positions[idx * 3] = Math.cos(angle) * r;
      positions[idx * 3 + 1] = deckY + yOffset;
      positions[idx * 3 + 2] = Math.sin(angle) * r;
    }
  }

  const boundingRadius = Math.hypot(
    STRATA_DECK_WIDTH * 0.5,
    STRATA_DECK_Y[0] + 120,
    STRATA_DECK_DEPTH * 0.5
  );
  return { positions, deckCounts, boundingRadius: Math.max(360, boundingRadius) };
}

function createEmptySceneController(palette: ThemePalette): SceneController {
  const group = new THREE.Group();
  const lights = createStudioLights(palette);
  group.add(lights.hemi, lights.ambient, lights.key, lights.fill, lights.rim);
  const defaultCamera: SceneCameraPresetView = {
    position: new THREE.Vector3(0, 60, 260),
    target: new THREE.Vector3(0, 0, 0),
    minDistance: 24,
    maxDistance: 800,
  };
  return {
    group,
    boundingRadius: 120,
    defaultCamera,
    update: () => {},
    applyTheme: (nextPalette) => updateStudioLights(lights, nextPalette),
    getProjectedLabels: () => [],
    getCameraPreset: () => ({
      position: defaultCamera.position.clone(),
      target: defaultCamera.target.clone(),
      minDistance: defaultCamera.minDistance,
      maxDistance: defaultCamera.maxDistance,
    }),
    dispose: () => {
      disposeObjectTree(group);
      group.clear();
    },
  };
}

// ---------------------------------------------------------------------------
// Main Export: buildCodeConceptScene
// ---------------------------------------------------------------------------

export function buildCodeConceptScene(
  concept: CodeConceptId,
  ctx: CodeSceneContext
): SceneController {
  const { graph, rawPositions } = prepareSanitizedGraph(ctx);
  const nodeCount = graph.nodes.length;
  if (nodeCount === 0) {
    return createEmptySceneController(ctx.palette);
  }

  let activePalette = ctx.palette;
  let activeViewportHeight = Math.max(1, ctx.viewportHeight);
  let activePixelRatio = Math.min(ctx.pixelRatio || 1, 2);
  let visibleNodeTypes = new Set(ctx.visibleNodeTypes);
  let visibleEdgeTypes = new Set(ctx.visibleEdgeTypes);
  let showBuiltins = ctx.showBuiltins;
  let selectedNodeId: number | null = ctx.selectedNodeId;
  let liveStage: ExecutionStageId | null = ctx.liveStage;
  let livePulseEnabled = ctx.livePulseEnabled;

  const group = new THREE.Group();
  const lights = createStudioLights(activePalette);
  group.add(lights.hemi, lights.ambient, lights.key, lights.fill, lights.rim);

  // Build node metadata and domain membership.
  const nodeIndexById = new Map<number, number>();
  const domainGroups = new Map<string, number[]>();
  const nodeMetas: CodeNodeMeta[] = new Array(nodeCount);

  for (let i = 0; i < nodeCount; i += 1) {
    const node = graph.nodes[i];
    nodeIndexById.set(node.id, i);
    const domain = getCodebaseDomain(node.file_path);
    const grp = domainGroups.get(domain);
    if (grp) grp.push(i);
    else domainGroups.set(domain, [i]);

    const deg = node.degree;
    nodeMetas[i] = {
      node,
      domain,
      domainSlot: getDomainColorSlot(domain),
      role: classifyNodeRole(node.label),
      isBuiltin: isBuiltinOrExternalNode(node),
      isDomainHub: false,
      tier: classifyStrataTier(domain, node.file_path),
      isPyramidApex: false,
      towerHeight: Math.max(9, Math.min(182, 11 + Math.log(1 + deg) * 26)),
      towerWidth: Math.max(3.8, Math.min(14.5, 3.8 + Math.sqrt(deg) * 1.05)),
    };
  }

  for (const members of domainGroups.values()) {
    members.sort((a, b) => nodeMetas[b].node.degree - nodeMetas[a].node.degree);
    if (members.length > 0) {
      nodeMetas[members[0]].isDomainHub = true;
      nodeMetas[members[0]].towerHeight = Math.min(198, nodeMetas[members[0]].towerHeight + 16);
    }
  }

  // Compute concept-specific world coordinates & bounding radius.
  let positions: Float32Array;
  let boundingRadius: number;
  let districts: DistrictRecord[] = [];
  let cityPcbPlan: CityPcbPlan = { ringHalfX: 80, ringHalfZ: 80, ringY: 1.85 };
  let cityCrossWeights = new Map<string, { a: string; b: string; count: number }>();
  let cityHalfX = 180;
  let cityHalfZ = 120;
  let cityMaxTowerH = 120;
  let galaxyExtentX = 240;
  let galaxyExtentY = 120;
  let galaxyExtentZ = 180;
  let deckSpecs: StrataDeckSpec[] = [];
  const recomputedDomains: DomainLayoutMeta[] = [];

  if (concept === "city") {
    const cityLayout = computeDistrictLayout(nodeMetas, domainGroups, graph.edges, nodeIndexById);
    positions = cityLayout.positions;
    districts = cityLayout.districts;
    boundingRadius = cityLayout.boundingRadius;
    cityPcbPlan = cityLayout.pcbPlan;
    cityCrossWeights = cityLayout.crossWeights;
    cityHalfX = cityLayout.halfX;
    cityHalfZ = cityLayout.halfZ;
    cityMaxTowerH = cityLayout.maxTowerHeight;
  } else if (concept === "strata") {
    const strataLayout = computeStrataLayout(nodeMetas);
    positions = strataLayout.positions;
    boundingRadius = strataLayout.boundingRadius;
    deckSpecs = [
      {
        tier: 0,
        y: STRATA_DECK_Y[0],
        labelEn: "Frontend / UI  +215",
        labelFa: "فرانت‌اند / رابط  +215",
        subEn: `${strataLayout.deckCounts[0]} nodes`,
        subFa: `${strataLayout.deckCounts[0]} گره`,
        nodeCount: strataLayout.deckCounts[0],
        colorSlot: 1,
      },
      {
        tier: 1,
        y: STRATA_DECK_Y[1],
        labelEn: "Core / API / Agents  0",
        labelFa: "هسته / API / عامل‌ها  0",
        subEn: `${strataLayout.deckCounts[1]} nodes`,
        subFa: `${strataLayout.deckCounts[1]} گره`,
        nodeCount: strataLayout.deckCounts[1],
        colorSlot: 0,
      },
      {
        tier: 2,
        y: STRATA_DECK_Y[2],
        labelEn: "Memory / Security / Infra  -215",
        labelFa: "حافظه / امنیت / زیرساخت  -215",
        subEn: `${strataLayout.deckCounts[2]} nodes`,
        subFa: `${strataLayout.deckCounts[2]} گره`,
        nodeCount: strataLayout.deckCounts[2],
        colorSlot: 3,
      },
    ];
  } else {
    // Expand settled d3-force-3d coordinates into a sweeping 16:9 panoramic elliptical galaxy
    // (X ~1.58x, Z ~1.18x, Y sculpted ~0.78x with a gentle galactic disk tilt).
    positions = new Float32Array(rawPositions);
    const tiltRad = 0.14;
    const cosTilt = Math.cos(tiltRad);
    const sinTilt = Math.sin(tiltRad);
    let calcMaxR = Math.max(150, ctx.layout.boundingRadius * 1.28);
    let maxAbsX = 160;
    let maxAbsY = 90;
    let maxAbsZ = 120;
    for (let i = 0; i < nodeCount; i += 1) {
      const sx = positions[i * 3] * 1.58;
      const syRaw = positions[i * 3 + 1] * 0.78;
      const sz = positions[i * 3 + 2] * 1.18;
      // Gentle disk tilt around X axis so sweeping spiral arms span diagonally across 16:9.
      const sy = syRaw * cosTilt - sz * sinTilt * 0.22;
      const szTilted = sz * cosTilt + syRaw * sinTilt * 0.22;
      positions[i * 3] = sx;
      positions[i * 3 + 1] = sy;
      positions[i * 3 + 2] = szTilted;
      const d = Math.hypot(sx, sy, szTilted);
      if (d > calcMaxR) calcMaxR = d;
      if (Math.abs(sx) > maxAbsX) maxAbsX = Math.abs(sx);
      if (Math.abs(sy) > maxAbsY) maxAbsY = Math.abs(sy);
      if (Math.abs(szTilted) > maxAbsZ) maxAbsZ = Math.abs(szTilted);
    }
    boundingRadius = calcMaxR;
    galaxyExtentX = maxAbsX;
    galaxyExtentY = maxAbsY;
    galaxyExtentZ = maxAbsZ;

    for (const [domain, members] of domainGroups) {
      if (members.length === 0) continue;
      let sx = 0;
      let sy = 0;
      let sz = 0;
      for (const idx of members) {
        sx += positions[idx * 3];
        sy += positions[idx * 3 + 1];
        sz += positions[idx * 3 + 2];
      }
      const cnt = members.length;
      const cx = sx / cnt;
      const cy = sy / cnt;
      const cz = sz / cnt;
      const dists = members.map((idx) =>
        Math.hypot(positions[idx * 3] - cx, positions[idx * 3 + 1] - cy, positions[idx * 3 + 2] - cz)
      );
      dists.sort((a, b) => a - b);
      const p92 = dists[Math.floor(dists.length * 0.92)] ?? 28;
      const maxEnvR = Math.max(54, Math.min(112, boundingRadius * 0.23));
      recomputedDomains.push({
        domain,
        nodeCount: cnt,
        cx,
        cy,
        cz,
        radius: Math.max(24, Math.min(maxEnvR, p92 + 11)),
      });
    }
    recomputedDomains.sort((a, b) => b.nodeCount - a.nodeCount);
  }

  // Deduplicate & score edges, building concept-appropriate Bezier curve control points.
  interface RawEdgeCand {
    s: number;
    t: number;
    type: string;
    segs: number;
    score: number;
    isCrossLayer: boolean;
  }
  const edgeCands: RawEdgeCand[] = [];
  const inAdj: number[][] = Array.from({ length: nodeCount }, () => []);
  const outAdj: number[][] = Array.from({ length: nodeCount }, () => []);
  const seenEdgeKeys = new Set<number>();
  const crossDomainWeights = new Map<string, { a: string; b: string; count: number }>();
  let totalVerts = 0;
  let totalIndices = 0;

  for (let i = 0; i < graph.edges.length; i += 1) {
    const edge = graph.edges[i];
    const s = nodeIndexById.get(edge.source);
    const t = nodeIndexById.get(edge.target);
    if (s === undefined || t === undefined || s === t) continue;
    const hashKey = s * 100003 + t;
    if (seenEdgeKeys.has(hashKey)) continue;
    seenEdgeKeys.add(hashKey);

    const ms = nodeMetas[s];
    const mt = nodeMetas[t];
    const isCrossLayer = concept === "strata" && ms.tier !== mt.tier;

    if (ms.domain !== mt.domain && !ms.isBuiltin && !mt.isBuiltin) {
      const a = ms.domain < mt.domain ? ms.domain : mt.domain;
      const b = ms.domain < mt.domain ? mt.domain : ms.domain;
      const key = `${a}\u0000${b}`;
      const existing = crossDomainWeights.get(key);
      if (existing) existing.count += 1;
      else crossDomainWeights.set(key, { a, b, count: 1 });
    }

    const dx = positions[t * 3] - positions[s * 3];
    const dy = positions[t * 3 + 1] - positions[s * 3 + 1];
    const dz = positions[t * 3 + 2] - positions[s * 3 + 2];
    const dist = Math.hypot(dx, dy, dz);
    const segs =
      concept === "city"
        ? 8
        : isCrossLayer
          ? 8
          : ms.domain !== mt.domain || dist > 85
            ? 5
            : 1;

    let score = Math.log2(ms.node.degree + 1) + Math.log2(mt.node.degree + 1);
    if (ms.isDomainHub || mt.isDomainHub) score += 10;
    if (ms.domain !== mt.domain) score += 5;
    if (isCrossLayer) score += 7;
    if (ms.isBuiltin || mt.isBuiltin) score -= 24;

    edgeCands.push({ s, t, type: edge.type, segs, score, isCrossLayer });
    outAdj[s].push(edgeCands.length - 1);
    inAdj[t].push(edgeCands.length - 1);
    totalVerts += (segs + 1) * 2;
    totalIndices += segs * 6;
  }

  const edgeCount = edgeCands.length;
  const edgeOrder = Array.from({ length: edgeCount }, (_, idx) => idx);
  edgeOrder.sort((a, b) => edgeCands[b].score - edgeCands[a].score);
  const edgeIsBackbone = new Uint8Array(edgeCount);
  const edgeIsStrataSpine = new Uint8Array(edgeCount);
  const backboneLimit = Math.min(MACRO_BACKBONE_CAP, edgeCount);
  for (let i = 0; i < backboneLimit; i += 1) {
    edgeIsBackbone[edgeOrder[i]] = 1;
  }
  if (concept === "strata") {
    // Cap inter-floor resting connections to top 90 spine trunks to eliminate vertical rain clutter.
    let spineCount = 0;
    for (let i = 0; i < edgeOrder.length && spineCount < STRATA_INTERFLOOR_CAP; i += 1) {
      const eIdx = edgeOrder[i];
      if (edgeCands[eIdx].isCrossLayer) {
        edgeIsStrataSpine[eIdx] = 1;
        spineCount += 1;
      }
    }
  }

  const ribbonPositions = new Float32Array(totalVerts * 3);
  const ribbonNext = new Float32Array(totalVerts * 3);
  const ribbonSide = new Float32Array(totalVerts);
  const ribbonIndices = new Uint32Array(totalIndices);

  const restColors = new Float32Array(totalVerts * 3);
  const baseRestColors = new Float32Array(totalVerts * 3);
  const restAlphas = new Float32Array(totalVerts);
  const baseRestAlphas = new Float32Array(totalVerts);
  const restWidths = new Float32Array(totalVerts);
  const baseRestWidths = new Float32Array(totalVerts);
  const restTiers = new Float32Array(totalVerts);
  const baseRestTiers = new Float32Array(totalVerts);

  const pulseColors = new Float32Array(totalVerts * 3);
  const basePulseColors = new Float32Array(totalVerts * 3);
  const pulseAlphas = new Float32Array(totalVerts);
  const basePulseAlphas = new Float32Array(totalVerts);
  const pulseWidths = new Float32Array(totalVerts);
  const basePulseWidths = new Float32Array(totalVerts);
  const pulseProgress = new Float32Array(totalVerts);
  const pulseSpeed = new Float32Array(totalVerts);
  const basePulseSpeed = new Float32Array(totalVerts);
  const pulsePhase = new Float32Array(totalVerts);
  const pulseIntensity = new Float32Array(totalVerts);
  const basePulseIntensity = new Float32Array(totalVerts);
  const pulseTiers = new Float32Array(totalVerts);
  const basePulseTiers = new Float32Array(totalVerts);

  const edgeVertOffsets = new Int32Array(edgeCount);
  const edgeVertCounts = new Uint8Array(edgeCount);
  const edges: EdgeRecord[] = new Array(edgeCount);

  const dirVec = new THREE.Vector3();
  const perpVec = new THREE.Vector3();
  const upVec = new THREE.Vector3(0, 1, 0);
  const tmpRestColor = new THREE.Color();
  const curvePts: THREE.Vector3[] = Array.from({ length: 10 }, () => new THREE.Vector3());

  let vCursor = 0;
  let iCursor = 0;

  for (let i = 0; i < edgeCount; i += 1) {
    const { s, t, type, segs, isCrossLayer } = edgeCands[i];
    const isStrataSpine = edgeIsStrataSpine[i] === 1;
    const isBackbone =
      concept === "strata"
        ? isCrossLayer
          ? isStrataSpine
          : edgeIsBackbone[i] === 1
        : edgeIsBackbone[i] === 1;
    const tierValue = isBackbone ? 0.0 : 1.0;
    const vertsForEdge = (segs + 1) * 2;
    edgeVertOffsets[i] = vCursor;
    edgeVertCounts[i] = vertsForEdge;

    const p0 = new THREE.Vector3(positions[s * 3], positions[s * 3 + 1], positions[s * 3 + 2]);
    const p2 = new THREE.Vector3(positions[t * 3], positions[t * 3 + 1], positions[t * 3 + 2]);
    const ctrl = p0.clone().add(p2).multiplyScalar(0.5);

    if (segs > 1) {
      dirVec.copy(p2).sub(p0);
      const chordLen = dirVec.length();
      if (chordLen > 0.001) dirVec.divideScalar(chordLen);
      perpVec.crossVectors(dirVec, upVec);
      if (perpVec.lengthSq() < 0.01) perpVec.set(1, 0, 0);
      else perpVec.normalize();

      if (concept === "city") {
        const apexBase = Math.max(p0.y, p2.y);
        const skyLift = Math.min(138, 22 + chordLen * 0.25);
        ctrl.y = apexBase + skyLift;
        ctrl.addScaledVector(perpVec, (deterministicHash(i * 1.91) - 0.5) * chordLen * 0.09);
      } else if (concept === "strata") {
        if (isCrossLayer) {
          // Outer bowed architectural spine arcs frame the 3 pyramidal floors instead of slicing straight down.
          const mx = (p0.x + p2.x) * 0.5;
          const mz = (p0.z + p2.z) * 0.5;
          const radLen = Math.hypot(mx, mz);
          const outwardAngle = radLen > 4 ? Math.atan2(mz, mx) : deterministicHash(i * 3.1) * Math.PI * 2;
          const outerR = Math.max(205, radLen + 72);
          ctrl.x = Math.cos(outwardAngle) * outerR;
          ctrl.z = Math.sin(outwardAngle) * outerR;
          ctrl.y = (p0.y + p2.y) * 0.5;
        } else {
          // Intra-floor hierarchy curves flow downward cleanly from apex to base.
          const highPt = p0.y >= p2.y ? p0 : p2;
          ctrl.x = highPt.x * 0.55 + ctrl.x * 0.45;
          ctrl.z = highPt.z * 0.55 + ctrl.z * 0.45;
          ctrl.y = Math.max(p0.y, p2.y) - Math.abs(p0.y - p2.y) * 0.22;
        }
      } else {
        const midLen = ctrl.length();
        const lift = Math.min(95, chordLen * 0.2);
        const twist = (deterministicHash(i * 1.73) - 0.5) * chordLen * 0.16;
        if (midLen > 1) ctrl.addScaledVector(ctrl.clone().normalize(), lift);
        else ctrl.y += lift;
        ctrl.addScaledVector(perpVec, twist);
      }
    }

    const spd = 0.17 + deterministicHash(i * 1.17) * 0.18;
    const ph = deterministicHash(i * 2.31);
    edges[i] = {
      s,
      t,
      type,
      segs,
      isBackbone,
      isCrossLayer,
      isStrataSpine,
      p0,
      ctrl,
      p2,
      baseP0: p0.clone(),
      baseCtrl: ctrl.clone(),
      baseP2: p2.clone(),
      speed: spd,
      phase: ph,
    };

    for (let k = 0; k <= segs; k += 1) {
      if (segs === 1) curvePts[k].copy(k === 0 ? p0 : p2);
      else evalQuadBezier(p0, ctrl, p2, k / segs, curvePts[k]);
    }

    const srcColor = activePalette.domainColors[nodeMetas[s].domainSlot] ?? activePalette.primary;
    getRestingEdgeColor(activePalette, srcColor, isBackbone, tmpRestColor);
    const maxDeg = Math.max(1, nodeMetas[s].node.degree, nodeMetas[t].node.degree);
    const baseRestAlpha =
      concept === "strata" && isCrossLayer
        ? isStrataSpine
          ? activePalette.isDark
            ? 0.22
            : 0.34
          : 0.0
        : concept === "strata"
          ? activePalette.isDark
            ? isBackbone
              ? 0.14
              : 0.08
            : isBackbone
              ? 0.24
              : 0.14
          : concept === "city"
            ? // Keep raw node-to-node links quiet at rest so PCB bus + backbone skyways lead.
              activePalette.isDark
                ? isBackbone
                  ? 0.06
                  : 0.0
                : isBackbone
                  ? 0.09
                  : 0.0
            : getRestingEdgeAlpha(activePalette, isBackbone, maxDeg, isCrossLayer);
    const restW = isStrataSpine ? 1.5 : isBackbone ? (concept === "city" ? 0.92 : 1.18) : 0.78;
    const pulseW = isStrataSpine ? 2.35 : isBackbone ? 2.0 : 1.25;
    const hasAmbientPulse =
      concept === "strata"
        ? isStrataSpine && i % 3 === 0
          ? 0.52
          : 0.0
        : concept === "city"
          ? 0.0
          : (isBackbone || isCrossLayer) && i % 4 === 0
            ? 0.5
            : 0.0;

    for (let k = 0; k <= segs; k += 1) {
      const pt = curvePts[k];
      const nextPt = k < segs ? curvePts[k + 1] : curvePts[k - 1];
      const dirSign = k < segs ? 1 : -1;
      const frac = k / segs;

      for (let sideIdx = 0; sideIdx < 2; sideIdx += 1) {
        const v = vCursor + k * 2 + sideIdx;
        ribbonPositions[v * 3] = pt.x;
        ribbonPositions[v * 3 + 1] = pt.y;
        ribbonPositions[v * 3 + 2] = pt.z;
        ribbonNext[v * 3] = nextPt.x;
        ribbonNext[v * 3 + 1] = nextPt.y;
        ribbonNext[v * 3 + 2] = nextPt.z;
        ribbonSide[v] = (sideIdx === 0 ? -1 : 1) * dirSign;

        restColors[v * 3] = tmpRestColor.r;
        restColors[v * 3 + 1] = tmpRestColor.g;
        restColors[v * 3 + 2] = tmpRestColor.b;
        baseRestColors[v * 3] = tmpRestColor.r;
        baseRestColors[v * 3 + 1] = tmpRestColor.g;
        baseRestColors[v * 3 + 2] = tmpRestColor.b;
        restAlphas[v] = baseRestAlpha;
        baseRestAlphas[v] = baseRestAlpha;
        restWidths[v] = restW;
        baseRestWidths[v] = restW;
        restTiers[v] = tierValue;
        baseRestTiers[v] = tierValue;

        pulseColors[v * 3] = srcColor.r;
        pulseColors[v * 3 + 1] = srcColor.g;
        pulseColors[v * 3 + 2] = srcColor.b;
        basePulseColors[v * 3] = srcColor.r;
        basePulseColors[v * 3 + 1] = srcColor.g;
        basePulseColors[v * 3 + 2] = srcColor.b;
        pulseAlphas[v] = 0;
        basePulseAlphas[v] = 0;
        pulseWidths[v] = pulseW;
        basePulseWidths[v] = pulseW;
        pulseProgress[v] = frac;
        pulseSpeed[v] = spd;
        basePulseSpeed[v] = spd;
        pulsePhase[v] = ph;
        pulseIntensity[v] = hasAmbientPulse;
        basePulseIntensity[v] = hasAmbientPulse;
        pulseTiers[v] = tierValue;
        basePulseTiers[v] = tierValue;
      }
    }

    for (let k = 0; k < segs; k += 1) {
      const a0 = vCursor + k * 2;
      const a1 = a0 + 1;
      const b0 = a0 + 2;
      const b1 = a0 + 3;
      ribbonIndices[iCursor++] = a0;
      ribbonIndices[iCursor++] = a1;
      ribbonIndices[iCursor++] = b0;
      ribbonIndices[iCursor++] = a1;
      ribbonIndices[iCursor++] = b1;
      ribbonIndices[iCursor++] = b0;
    }

    vCursor += vertsForEdge;
  }

  // Save immutable rest buffers so World Cleave dissection smoothly re-merges on deselect.
  const restPositions = new Float32Array(positions);
  const cleaveFromPositions = new Float32Array(positions);
  const cleaveTargetPositions = new Float32Array(positions);
  const baseRibbonPositions = new Float32Array(ribbonPositions);
  const baseRibbonNext = new Float32Array(ribbonNext);

  // Ribbons
  const closeRevealFar = boundingRadius * 0.65;
  const closeRevealNear = boundingRadius * 0.24;

  const restGeo = new THREE.BufferGeometry();
  restGeo.setIndex(new THREE.BufferAttribute(ribbonIndices, 1));
  restGeo.setAttribute("position", new THREE.BufferAttribute(ribbonPositions, 3));
  restGeo.setAttribute("aNext", new THREE.BufferAttribute(ribbonNext, 3));
  restGeo.setAttribute("aSide", new THREE.BufferAttribute(ribbonSide, 1));
  restGeo.setAttribute("aTier", new THREE.BufferAttribute(restTiers, 1));
  restGeo.setAttribute("aColor", new THREE.BufferAttribute(restColors, 3));
  restGeo.setAttribute("aAlpha", new THREE.BufferAttribute(restAlphas, 1));
  restGeo.setAttribute("aWidth", new THREE.BufferAttribute(restWidths, 1));

  const restMat = new THREE.ShaderMaterial({
    vertexShader: RIBBON_REST_VERTEX_SHADER,
    fragmentShader: RIBBON_REST_FRAGMENT_SHADER,
    uniforms: {
      uFogColor: { value: activePalette.backdrop.clone() },
      uFogDensity: { value: activePalette.isDark && concept === "constellation" ? 0.00055 : 0.0 },
      uViewportHeight: { value: activeViewportHeight },
      uCloseRevealFar: { value: closeRevealFar },
      uCloseRevealNear: { value: closeRevealNear },
      uModuleFade: { value: 1 },
      uIsDark: { value: activePalette.isDark ? 1 : 0 },
    },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: THREE.NormalBlending,
  });
  const restRibbons = new THREE.Mesh(restGeo, restMat);
  restRibbons.frustumCulled = false;

  const pulseGeo = new THREE.BufferGeometry();
  pulseGeo.setIndex(restGeo.getIndex());
  pulseGeo.setAttribute("position", restGeo.getAttribute("position"));
  pulseGeo.setAttribute("aNext", restGeo.getAttribute("aNext"));
  pulseGeo.setAttribute("aSide", restGeo.getAttribute("aSide"));
  pulseGeo.setAttribute("aColor", new THREE.BufferAttribute(pulseColors, 3));
  pulseGeo.setAttribute("aAlpha", new THREE.BufferAttribute(pulseAlphas, 1));
  pulseGeo.setAttribute("aWidth", new THREE.BufferAttribute(pulseWidths, 1));
  pulseGeo.setAttribute("aProgress", new THREE.BufferAttribute(pulseProgress, 1));
  pulseGeo.setAttribute("aSpeed", new THREE.BufferAttribute(pulseSpeed, 1));
  pulseGeo.setAttribute("aPhase", new THREE.BufferAttribute(pulsePhase, 1));
  pulseGeo.setAttribute("aPulse", new THREE.BufferAttribute(pulseIntensity, 1));
  pulseGeo.setAttribute("aTier", new THREE.BufferAttribute(pulseTiers, 1));

  const pulseMat = new THREE.ShaderMaterial({
    vertexShader: RIBBON_PULSE_VERTEX_SHADER,
    fragmentShader: RIBBON_PULSE_FRAGMENT_SHADER,
    uniforms: {
      uTime: { value: 0 },
      uIsDark: { value: activePalette.isDark ? 1 : 0 },
      uViewportHeight: { value: activeViewportHeight },
      uCloseRevealFar: { value: closeRevealFar },
      uCloseRevealNear: { value: closeRevealNear },
      uSelectedDensityAtten: { value: 1.0 },
    },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: activePalette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending,
  });
  const pulseRibbons = new THREE.Mesh(pulseGeo, pulseMat);
  pulseRibbons.frustumCulled = false;

  // Jewel-dot Points layer (always active for constellation & strata; rooftop markers for city)
  const sizes = new Float32Array(nodeCount);
  const alphas = new Float32Array(nodeCount);
  const activations = new Float32Array(nodeCount);
  const seeds = new Float32Array(nodeCount);
  const nodeColors = new Float32Array(nodeCount * 3);
  const baseNodeColors = new Float32Array(nodeCount * 3);
  const baseNodeAlphas = new Float32Array(nodeCount);

  for (let i = 0; i < nodeCount; i += 1) {
    const meta = nodeMetas[i];
    const deg = meta.node.degree;
    sizes[i] =
      concept === "city"
        ? Math.min(8.5, Math.max(2.6, 2.8 + Math.log2(deg + 1) * 0.85))
        : Math.min(14.5, Math.max(3.6, 3.6 + Math.log2(deg + 1) * 1.42 + (meta.isDomainHub ? 2.6 : 0)));
    seeds[i] = deterministicHash(i + 3.7);
    activations[i] = meta.isDomainHub ? 0.34 : 0.06;

    const c = activePalette.domainColors[meta.domainSlot] ?? activePalette.primary;
    nodeColors[i * 3] = c.r;
    nodeColors[i * 3 + 1] = c.g;
    nodeColors[i * 3 + 2] = c.b;
    baseNodeColors[i * 3] = c.r;
    baseNodeColors[i * 3 + 1] = c.g;
    baseNodeColors[i * 3 + 2] = c.b;

    const a = meta.isDomainHub ? 1.0 : activePalette.isDark ? 0.88 : 0.96;
    alphas[i] = a;
    baseNodeAlphas[i] = a;
  }

  const nodeGeo = new THREE.BufferGeometry();
  nodeGeo.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  nodeGeo.setAttribute("aColor", new THREE.BufferAttribute(nodeColors, 3));
  nodeGeo.setAttribute("aSize", new THREE.BufferAttribute(sizes, 1));
  nodeGeo.setAttribute("aAlpha", new THREE.BufferAttribute(alphas, 1));
  nodeGeo.setAttribute("aActivation", new THREE.BufferAttribute(activations, 1));
  nodeGeo.setAttribute("aSeed", new THREE.BufferAttribute(seeds, 1));

  const nodeMat = new THREE.ShaderMaterial({
    vertexShader: NODE_VERTEX_SHADER,
    fragmentShader: NODE_FRAGMENT_SHADER,
    uniforms: {
      uTime: { value: 0 },
      uPixelRatio: { value: activePixelRatio },
      uCascade: { value: 0 },
      uFocusActive: { value: 0 },
      uModuleFade: { value: 1 },
      uDriftScale: { value: concept === "constellation" ? 1.0 : 0.0 },
      uIsDark: { value: activePalette.isDark ? 1 : 0 },
      uFogColor: { value: activePalette.backdrop.clone() },
      uFogDensity: { value: activePalette.isDark && concept === "constellation" ? 0.00055 : 0.0 },
    },
    transparent: true,
    depthWrite: false,
    blending: activePalette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending,
  });

  const points = new THREE.Points(nodeGeo, nodeMat);
  points.frustumCulled = false;

  // -------------------------------------------------------------------------
  // Concept-Specific Architectural Structures
  // -------------------------------------------------------------------------

  // Constellation macro objects
  let macroEnvelopes: THREE.LineSegments<THREE.BufferGeometry, THREE.LineBasicMaterial> | null = null;
  let macroHalos: THREE.Points<THREE.BufferGeometry, THREE.ShaderMaterial> | null = null;
  let macroTrunks: THREE.Mesh<THREE.BufferGeometry, THREE.ShaderMaterial> | null = null;

  // City objects
  let cityTowers: THREE.InstancedMesh<THREE.BoxGeometry, THREE.MeshPhysicalMaterial> | null = null;
  let citySetbacks: THREE.InstancedMesh<THREE.BoxGeometry, THREE.MeshPhysicalMaterial> | null = null;
  let cityCrowns: THREE.InstancedMesh<THREE.BoxGeometry, THREE.MeshPhysicalMaterial> | null = null;
  let cityPlinths: THREE.InstancedMesh<THREE.BoxGeometry, THREE.MeshStandardMaterial> | null = null;
  let cityGatewayPads: THREE.InstancedMesh<THREE.CylinderGeometry, THREE.MeshStandardMaterial> | null = null;
  let cityGatewayPylons: THREE.InstancedMesh<THREE.CylinderGeometry, THREE.MeshPhysicalMaterial> | null = null;
  let cityPcbTraces: THREE.Mesh<THREE.BufferGeometry, THREE.ShaderMaterial> | null = null;
  let citySkyways: THREE.Mesh<THREE.BufferGeometry, THREE.ShaderMaterial> | null = null;
  let cityFrames: THREE.LineSegments<THREE.BufferGeometry, THREE.LineBasicMaterial> | null = null;
  const cityDiscs: THREE.Mesh<THREE.BufferGeometry, THREE.MeshBasicMaterial>[] = [];
  let cityGroundGrid: THREE.LineSegments<THREE.BufferGeometry, THREE.LineBasicMaterial> | null = null;
  let cityBeaconRing: THREE.Mesh<THREE.RingGeometry, THREE.MeshBasicMaterial> | null = null;
  let citySelectionCollars: THREE.LineSegments<THREE.BufferGeometry, THREE.LineBasicMaterial> | null = null;
  let citySetbackIndices: number[] = [];
  let cityCrownIndices: number[] = [];
  let citySkywayPairs: Array<{ a: string; b: string }> = [];
  let cityPcbColorMeta: Array<{ isRing: boolean; domainSlot: number; vertCount: number }> = [];

  // Strata objects
  const strataPlates: THREE.Mesh<THREE.BoxGeometry, THREE.MeshPhysicalMaterial>[] = [];
  const strataGrids: THREE.LineSegments<THREE.BufferGeometry, THREE.LineBasicMaterial>[] = [];
  const strataFrames: THREE.LineSegments<THREE.BufferGeometry, THREE.LineBasicMaterial>[] = [];
  let strataPillars: THREE.LineSegments<THREE.BufferGeometry, THREE.LineBasicMaterial> | null = null;

  if (concept === "constellation") {
    const envVerts: number[] = [];
    const envColors: number[] = [];
    const haloPos: number[] = [];
    const haloColors: number[] = [];
    const haloSizes: number[] = [];
    const domainMetaByName = new Map(recomputedDomains.map((d) => [d.domain, d]));

    const pushTiltRing = (
      cx: number,
      cy: number,
      cz: number,
      radius: number,
      axis: "xy" | "xz",
      col: THREE.Color
    ) => {
      const segs = 36;
      for (let i = 0; i < segs; i += 1) {
        const a0 = (i / segs) * Math.PI * 2;
        const a1 = ((i + 1) / segs) * Math.PI * 2;
        if (axis === "xy") {
          envVerts.push(cx + Math.cos(a0) * radius, cy + Math.sin(a0) * radius, cz);
          envVerts.push(cx + Math.cos(a1) * radius, cy + Math.sin(a1) * radius, cz);
        } else {
          envVerts.push(cx + Math.cos(a0) * radius, cy, cz + Math.sin(a0) * radius);
          envVerts.push(cx + Math.cos(a1) * radius, cy, cz + Math.sin(a1) * radius);
        }
        envColors.push(col.r, col.g, col.b, col.r, col.g, col.b);
      }
    };

    for (const d of recomputedDomains.slice(0, 20)) {
      const col = activePalette.domainColors[getDomainColorSlot(d.domain)] ?? activePalette.primary;
      pushTiltRing(d.cx, d.cy, d.cz, d.radius, "xz", col);
      pushTiltRing(d.cx, d.cy, d.cz, d.radius, "xy", col);
      haloPos.push(d.cx, d.cy, d.cz);
      haloColors.push(col.r, col.g, col.b);
      haloSizes.push(d.radius * 2.1);
    }

    const envGeo = new THREE.BufferGeometry();
    envGeo.setAttribute("position", new THREE.Float32BufferAttribute(envVerts, 3));
    envGeo.setAttribute("color", new THREE.Float32BufferAttribute(envColors, 3));
    const envMat = new THREE.LineBasicMaterial({
      vertexColors: true,
      transparent: true,
      opacity: 0,
      depthWrite: false,
      fog: false,
    });
    macroEnvelopes = new THREE.LineSegments(envGeo, envMat);
    macroEnvelopes.frustumCulled = false;

    const haloGeo = new THREE.BufferGeometry();
    haloGeo.setAttribute("position", new THREE.Float32BufferAttribute(haloPos, 3));
    haloGeo.setAttribute("aColor", new THREE.Float32BufferAttribute(haloColors, 3));
    haloGeo.setAttribute("aSize", new THREE.Float32BufferAttribute(haloSizes, 1));
    const haloMat = new THREE.ShaderMaterial({
      vertexShader: MACRO_HALO_VERTEX_SHADER,
      fragmentShader: MACRO_HALO_FRAGMENT_SHADER,
      uniforms: {
        uPixelRatio: { value: activePixelRatio },
        uMacroFade: { value: 0 },
        uIsDark: { value: activePalette.isDark ? 1 : 0 },
      },
      transparent: true,
      depthWrite: false,
      blending: THREE.NormalBlending,
    });
    macroHalos = new THREE.Points(haloGeo, haloMat);
    macroHalos.frustumCulled = false;

    const topTrunks = [...crossDomainWeights.values()]
      .sort((a, b) => b.count - a.count)
      .slice(0, 68);
    const tPos: number[] = [];
    const tNext: number[] = [];
    const tSide: number[] = [];
    const tWidth: number[] = [];
    const tColor: number[] = [];
    const tProg: number[] = [];
    const tPhase: number[] = [];
    const tIdx: number[] = [];

    topTrunks.forEach((tr, ti) => {
      const da = domainMetaByName.get(tr.a);
      const db = domainMetaByName.get(tr.b);
      if (!da || !db) return;
      const pa = new THREE.Vector3(da.cx, da.cy, da.cz);
      const pb = new THREE.Vector3(db.cx, db.cy, db.cz);
      const mid = pa.clone().add(pb).multiplyScalar(0.5);
      if (mid.length() > 1) mid.addScaledVector(mid.clone().normalize(), 42);
      const w = Math.min(7.5, 1.8 + Math.log2(tr.count + 1) * 0.95);
      const col = activePalette.domainColors[getDomainColorSlot(tr.a)] ?? activePalette.primary;
      const ph = deterministicHash(ti * 1.7);
      const baseV = tPos.length / 3;
      const segs = 8;
      const pts: THREE.Vector3[] = [];
      for (let k = 0; k <= segs; k += 1) {
        pts.push(evalQuadBezier(pa, mid, pb, k / segs, new THREE.Vector3()));
      }
      for (let k = 0; k <= segs; k += 1) {
        const pt = pts[k];
        const np = k < segs ? pts[k + 1] : pts[k - 1];
        const sign = k < segs ? 1 : -1;
        for (let sIdx = 0; sIdx < 2; sIdx += 1) {
          tPos.push(pt.x, pt.y, pt.z);
          tNext.push(np.x, np.y, np.z);
          tSide.push((sIdx === 0 ? -1 : 1) * sign);
          tWidth.push(w);
          tColor.push(col.r, col.g, col.b);
          tProg.push(k / segs);
          tPhase.push(ph);
        }
      }
      for (let k = 0; k < segs; k += 1) {
        const a0 = baseV + k * 2;
        tIdx.push(a0, a0 + 1, a0 + 2, a0 + 1, a0 + 3, a0 + 2);
      }
    });

    const trunkGeo = new THREE.BufferGeometry();
    trunkGeo.setIndex(tIdx);
    trunkGeo.setAttribute("position", new THREE.Float32BufferAttribute(tPos, 3));
    trunkGeo.setAttribute("aNext", new THREE.Float32BufferAttribute(tNext, 3));
    trunkGeo.setAttribute("aSide", new THREE.Float32BufferAttribute(tSide, 1));
    trunkGeo.setAttribute("aWidth", new THREE.Float32BufferAttribute(tWidth, 1));
    trunkGeo.setAttribute("aColor", new THREE.Float32BufferAttribute(tColor, 3));
    trunkGeo.setAttribute("aProgress", new THREE.Float32BufferAttribute(tProg, 1));
    trunkGeo.setAttribute("aPhase", new THREE.Float32BufferAttribute(tPhase, 1));

    const trunkMat = new THREE.ShaderMaterial({
      vertexShader: MACRO_TRUNK_VERTEX_SHADER,
      fragmentShader: MACRO_TRUNK_FRAGMENT_SHADER,
      uniforms: {
        uTime: { value: 0 },
        uMacroFade: { value: 0 },
        uIsDark: { value: activePalette.isDark ? 1 : 0 },
        uViewportHeight: { value: activeViewportHeight },
      },
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
      blending: THREE.NormalBlending,
    });
    macroTrunks = new THREE.Mesh(trunkGeo, trunkMat);
    macroTrunks.frustumCulled = false;

    group.add(macroHalos, macroEnvelopes, macroTrunks);
  } else if (concept === "city") {
    const dummy = new THREE.Object3D();

    // Ground architectural grid beneath the district plinths.
    const gridExtent = Math.ceil(boundingRadius * 1.45 / 40) * 40;
    const gridStep = 40;
    const gridVerts: number[] = [];
    const gridY = -CITY_PLINTH_HEIGHT - 0.5;
    for (let x = -gridExtent; x <= gridExtent; x += gridStep) {
      gridVerts.push(x, gridY, -gridExtent, x, gridY, gridExtent);
    }
    for (let z = -gridExtent; z <= gridExtent; z += gridStep) {
      gridVerts.push(-gridExtent, gridY, z, gridExtent, gridY, z);
    }
    const gridGeo = new THREE.BufferGeometry();
    gridGeo.setAttribute("position", new THREE.Float32BufferAttribute(gridVerts, 3));
    cityGroundGrid = new THREE.LineSegments(
      gridGeo,
      new THREE.LineBasicMaterial({
        color: activePalette.isDark ? 0x1e293b : 0xcbd5e1,
        transparent: true,
        opacity: activePalette.isDark ? 0.52 : 0.72,
      })
    );
    group.add(cityGroundGrid);

    // Architectural district plinths (y = 0 top surface).
    const plinthGeo = new THREE.BoxGeometry(1, 1, 1);
    const plinthMat = new THREE.MeshStandardMaterial({
      color: 0xffffff,
      roughness: 0.78,
      metalness: 0.08,
    });
    cityPlinths = new THREE.InstancedMesh(plinthGeo, plinthMat, Math.max(1, districts.length));
    const frameVerts: number[] = [];
    const frameColors: number[] = [];
    const plinthCol = new THREE.Color();

    districts.forEach((d, di) => {
      dummy.position.set(d.cx, -CITY_PLINTH_HEIGHT * 0.5, d.cz);
      dummy.scale.set(d.width, CITY_PLINTH_HEIGHT, d.depth);
      dummy.rotation.set(0, 0, 0);
      dummy.updateMatrix();
      cityPlinths!.setMatrixAt(di, dummy.matrix);
      plinthCol.set(
        activePalette.isDark
          ? d.isDowntown
            ? "#131e24"
            : "#0f171c"
          : d.isDowntown
            ? "#e2ecef"
            : "#edf2f4"
      );
      cityPlinths!.setColorAt(di, plinthCol);

      // Crisp hairline perimeter frame along top surface of each district plinth.
      const x0 = d.cx - d.width * 0.5;
      const x1 = d.cx + d.width * 0.5;
      const z0 = d.cz - d.depth * 0.5;
      const z1 = d.cz + d.depth * 0.5;
      const fy = 0.28;
      const dc = activePalette.domainColors[d.domainSlot] ?? activePalette.primary;
      frameVerts.push(x0, fy, z0, x1, fy, z0, x1, fy, z0, x1, fy, z1, x1, fy, z1, x0, fy, z1, x0, fy, z1, x0, fy, z0);
      for (let k = 0; k < 8; k += 1) {
        frameColors.push(dc.r, dc.g, dc.b);
      }

      // Subtle district civic ground disc under the hub plaza.
      const discGeo = new THREE.CircleGeometry(Math.min(d.width, d.depth) * 0.34, 36);
      discGeo.rotateX(-Math.PI / 2);
      const discMat = new THREE.MeshBasicMaterial({
        color: dc.clone(),
        transparent: true,
        opacity: activePalette.isDark ? 0.14 : 0.12,
        depthWrite: false,
      });
      const disc = new THREE.Mesh(discGeo, discMat);
      disc.position.set(d.cx, 0.16, d.cz);
      disc.userData.domainSlot = d.domainSlot;
      cityDiscs.push(disc);
      group.add(disc);
    });
    cityPlinths.instanceMatrix.needsUpdate = true;
    if (cityPlinths.instanceColor) cityPlinths.instanceColor.needsUpdate = true;
    group.add(cityPlinths);

    const frameGeo = new THREE.BufferGeometry();
    frameGeo.setAttribute("position", new THREE.Float32BufferAttribute(frameVerts, 3));
    frameGeo.setAttribute("color", new THREE.Float32BufferAttribute(frameColors, 3));
    cityFrames = new THREE.LineSegments(
      frameGeo,
      new THREE.LineBasicMaterial({
        vertexColors: true,
        transparent: true,
        opacity: activePalette.isDark ? 0.80 : 0.88,
      })
    );
    group.add(cityFrames);

    // District Gateway Substations (chamfered pylon + pad on inner edge facing the Central Ring Bus).
    const districtByName = new Map(districts.map((d) => [d.domain, d]));
    const gwPadGeo = new THREE.CylinderGeometry(5.0, 5.6, 0.85, 6);
    const gwPadMat = new THREE.MeshStandardMaterial({
      color: 0xffffff,
      roughness: 0.48,
      metalness: 0.25,
    });
    cityGatewayPads = new THREE.InstancedMesh(gwPadGeo, gwPadMat, Math.max(1, districts.length));

    const gwPylonGeo = new THREE.CylinderGeometry(2.0, 3.0, 4.4, 6);
    gwPylonGeo.translate(0, 2.2, 0);
    const gwPylonMat = new THREE.MeshPhysicalMaterial({
      color: 0xffffff,
      roughness: 0.26,
      metalness: 0.28,
      clearcoat: 0.55,
      clearcoatRoughness: 0.2,
    });
    cityGatewayPylons = new THREE.InstancedMesh(gwPylonGeo, gwPylonMat, Math.max(1, districts.length));

    districts.forEach((d, di) => {
      const dc = activePalette.domainColors[d.domainSlot] ?? activePalette.primary;
      dummy.position.set(d.gatewayX, 0.42, d.gatewayZ);
      dummy.scale.setScalar(1.0);
      dummy.rotation.set(0, Math.PI / 6, 0);
      dummy.updateMatrix();
      cityGatewayPads!.setMatrixAt(di, dummy.matrix);
      cityGatewayPads!.setColorAt(
        di,
        new THREE.Color(activePalette.isDark ? "#17252b" : "#cbd5e1")
      );

      dummy.position.set(d.gatewayX, 0.78, d.gatewayZ);
      dummy.scale.setScalar(d.isDowntown ? 1.15 : 0.96);
      dummy.rotation.set(0, Math.PI / 6, 0);
      dummy.updateMatrix();
      cityGatewayPylons!.setMatrixAt(di, dummy.matrix);
      cityGatewayPylons!.setColorAt(di, dc);
    });
    cityGatewayPads.instanceMatrix.needsUpdate = true;
    if (cityGatewayPads.instanceColor) cityGatewayPads.instanceColor.needsUpdate = true;
    cityGatewayPylons.instanceMatrix.needsUpdate = true;
    if (cityGatewayPylons.instanceColor) cityGatewayPylons.instanceColor.needsUpdate = true;
    group.add(cityGatewayPads, cityGatewayPylons);

    // Layer 1: Ground-Level Orthogonal PCB Data Bus (y = 1.6, always visible at rest).
    const pcbPalette = getCityPcbPalette(activePalette);
    const pcbPos: number[] = [];
    const pcbCol: number[] = [];
    const pcbProg: number[] = [];
    const pcbPhase: number[] = [];
    const pcbWeight: number[] = [];
    const pcbSide: number[] = [];
    const pcbIdx: number[] = [];
    cityPcbColorMeta = [];

    const ringY = cityPcbPlan.ringY;
    const rx = cityPcbPlan.ringHalfX;
    const rz = cityPcbPlan.ringHalfZ;
    const ch = Math.min(20, rx * 0.2, rz * 0.2);

    // Central Urban Ring Bus circling Downtown Core with 45-degree chamfered corners.
    const ringPts = [
      { x: -rx + ch, z: -rz },
      { x: rx - ch, z: -rz },
      { x: rx, z: -rz + ch },
      { x: rx, z: rz - ch },
      { x: rx - ch, z: rz },
      { x: -rx + ch, z: rz },
      { x: -rx, z: rz - ch },
      { x: -rx, z: -rz + ch },
      { x: -rx + ch, z: -rz },
    ];
    const vBeforeRing = pcbPos.length / 3;
    appendFlatPcbPolyline(
      pcbPos, pcbCol, pcbProg, pcbPhase, pcbWeight, pcbSide, pcbIdx,
      ringPts, ringY, 2.15, pcbPalette.tracePrimary, 0.0, 0.96
    );
    cityPcbColorMeta.push({ isRing: true, domainSlot: 0, vertCount: pcbPos.length / 3 - vBeforeRing });

    // Subtle secondary parallel inner rail on the Central Ring Bus for PCB authenticity.
    const irx = Math.max(20, rx - 6.0);
    const irz = Math.max(20, rz - 6.0);
    const ich = Math.min(16, irx * 0.2, irz * 0.2);
    const innerRingPts = [
      { x: -irx + ich, z: -irz },
      { x: irx - ich, z: -irz },
      { x: irx, z: -irz + ich },
      { x: irx, z: irz - ich },
      { x: irx - ich, z: irz },
      { x: -irx + ich, z: irz },
      { x: -irx, z: irz - ich },
      { x: -irx, z: -irz + ich },
      { x: -irx + ich, z: -irz },
    ];
    const vBeforeInner = pcbPos.length / 3;
    appendFlatPcbPolyline(
      pcbPos, pcbCol, pcbProg, pcbPhase, pcbWeight, pcbSide, pcbIdx,
      innerRingPts, ringY - 0.06, 1.05, pcbPalette.traceSecondary, 0.45, 0.68
    );
    cityPcbColorMeta.push({ isRing: true, domainSlot: 0, vertCount: pcbPos.length / 3 - vBeforeInner });

    // Gateway Feeder PCB traces linking every District Gateway Substation to the Central Ring Bus.
    districts.forEach((d, di) => {
      const clampX = Math.max(-rx + ch, Math.min(rx - ch, d.gatewayX));
      const clampZ = Math.max(-rz + ch, Math.min(rz - ch, d.gatewayZ));
      let dockX = clampX;
      let dockZ = clampZ;
      if (Math.abs(d.gatewayX) / rx >= Math.abs(d.gatewayZ) / rz) {
        dockX = d.gatewayX >= 0 ? rx : -rx;
      } else {
        dockZ = d.gatewayZ >= 0 ? rz : -rz;
      }
      const wNorm = Math.min(1.0, Math.log1p(d.crossDegree) / 4.2);
      const halfW = 0.85 + wNorm * 1.0;
      const preferH = Math.abs(dockX - d.gatewayX) >= Math.abs(dockZ - d.gatewayZ);
      const feederPts = buildManhattanChamferPath(
        d.gatewayX,
        d.gatewayZ,
        dockX,
        dockZ,
        preferH,
        ((di % 3) - 1) * 2.4
      );
      const dc = activePalette.domainColors[d.domainSlot] ?? pcbPalette.tracePrimary;
      const traceCol = pcbPalette.traceSecondary.clone().lerp(dc, activePalette.isDark ? 0.62 : 0.48);
      const vStart = pcbPos.length / 3;
      appendFlatPcbPolyline(
        pcbPos, pcbCol, pcbProg, pcbPhase, pcbWeight, pcbSide, pcbIdx,
        feederPts, ringY, halfW, traceCol, deterministicHash(di * 1.93), 0.42 + wNorm * 0.58
      );
      cityPcbColorMeta.push({ isRing: false, domainSlot: d.domainSlot, vertCount: pcbPos.length / 3 - vStart });
    });

    // Direct cross-domain PCB ground corridors (real cross-domain edges only, top 44 pairs).
    const sortedCrossPairs = [...cityCrossWeights.values()]
      .sort((a, b) => b.count - a.count);
    const directPcbPairs = sortedCrossPairs.slice(0, 44);
    directPcbPairs.forEach((pair, pi) => {
      const da = districtByName.get(pair.a);
      const db = districtByName.get(pair.b);
      if (!da || !db) return;
      const wNorm = Math.min(1.0, Math.log1p(pair.count) / 3.8);
      const halfW = 0.68 + wNorm * 0.78;
      const laneOff = ((pi % 5) - 2) * 3.0;
      const pts = buildManhattanChamferPath(
        da.gatewayX,
        da.gatewayZ,
        db.gatewayX,
        db.gatewayZ,
        pi % 2 === 0,
        laneOff
      );
      const dc = activePalette.domainColors[da.domainSlot] ?? pcbPalette.tracePrimary;
      const traceCol = pcbPalette.traceSecondary.clone().lerp(dc, activePalette.isDark ? 0.42 : 0.35);
      const vStart = pcbPos.length / 3;
      appendFlatPcbPolyline(
        pcbPos, pcbCol, pcbProg, pcbPhase, pcbWeight, pcbSide, pcbIdx,
        pts, ringY - 0.12, halfW, traceCol, deterministicHash(pi * 2.71 + 0.5), 0.25 + wNorm * 0.7
      );
      cityPcbColorMeta.push({ isRing: false, domainSlot: da.domainSlot, vertCount: pcbPos.length / 3 - vStart });
    });

    if (pcbIdx.length > 0) {
      const pcbGeo = new THREE.BufferGeometry();
      pcbGeo.setIndex(pcbIdx);
      pcbGeo.setAttribute("position", new THREE.Float32BufferAttribute(pcbPos, 3));
      pcbGeo.setAttribute("aColor", new THREE.Float32BufferAttribute(pcbCol, 3));
      pcbGeo.setAttribute("aProgress", new THREE.Float32BufferAttribute(pcbProg, 1));
      pcbGeo.setAttribute("aPhase", new THREE.Float32BufferAttribute(pcbPhase, 1));
      pcbGeo.setAttribute("aWeight", new THREE.Float32BufferAttribute(pcbWeight, 1));
      pcbGeo.setAttribute("aSide", new THREE.Float32BufferAttribute(pcbSide, 1));
      const pcbMat = new THREE.ShaderMaterial({
        vertexShader: CITY_PCB_VERTEX_SHADER,
        fragmentShader: CITY_PCB_FRAGMENT_SHADER,
        uniforms: {
          uTime: { value: 0 },
          uIsDark: { value: activePalette.isDark ? 1 : 0 },
          uFocusDim: { value: 1.0 },
          uPulseColor: { value: pcbPalette.pulse.clone() },
        },
        transparent: true,
        depthWrite: false,
        side: THREE.DoubleSide,
        blending: THREE.NormalBlending,
      });
      cityPcbTraces = new THREE.Mesh(pcbGeo, pcbMat);
      cityPcbTraces.frustumCulled = false;
      group.add(cityPcbTraces);
    }

    // Layer 2: Resting Inter-District Backbone Skyways (top 58 real cross-domain highways).
    const topSkywayPairs = sortedCrossPairs.slice(0, 58);
    citySkywayPairs = [];
    const swPos: number[] = [];
    const swNext: number[] = [];
    const swSide: number[] = [];
    const swWidth: number[] = [];
    const swColor: number[] = [];
    const swProg: number[] = [];
    const swPhase: number[] = [];
    const swIdx: number[] = [];

    topSkywayPairs.forEach((pair, si) => {
      const da = districtByName.get(pair.a);
      const db = districtByName.get(pair.b);
      if (!da || !db) return;
      citySkywayPairs.push({ a: pair.a, b: pair.b });
      // Anchor graceful elevated skyways between Gateway Substations & inner hub shoulders.
      const pa = new THREE.Vector3(da.gatewayX, 5.2, da.gatewayZ);
      const pb = new THREE.Vector3(db.gatewayX, 5.2, db.gatewayZ);
      const dist = pa.distanceTo(pb);
      const arcLift = Math.min(132, 34 + dist * 0.24 + (si % 4) * 9);
      const mid = pa.clone().add(pb).multiplyScalar(0.5);
      mid.y = Math.max(da.hubHeight, db.hubHeight) * 0.56 + arcLift;
      const w = Math.min(3.4, 1.0 + Math.log1p(pair.count) * 0.42);
      const col = (activePalette.domainColors[da.domainSlot] ?? pcbPalette.skywayTint)
        .clone()
        .lerp(pcbPalette.skywayTint, 0.35);
      const ph = deterministicHash(si * 1.83);
      const baseV = swPos.length / 3;
      const segs = 12;
      const pts: THREE.Vector3[] = [];
      for (let k = 0; k <= segs; k += 1) {
        pts.push(evalQuadBezier(pa, mid, pb, k / segs, new THREE.Vector3()));
      }
      for (let k = 0; k <= segs; k += 1) {
        const pt = pts[k];
        const np = k < segs ? pts[k + 1] : pts[k - 1];
        const sign = k < segs ? 1 : -1;
        for (let sIdx = 0; sIdx < 2; sIdx += 1) {
          swPos.push(pt.x, pt.y, pt.z);
          swNext.push(np.x, np.y, np.z);
          swSide.push((sIdx === 0 ? -1 : 1) * sign);
          swWidth.push(w);
          swColor.push(col.r, col.g, col.b);
          swProg.push(k / segs);
          swPhase.push(ph);
        }
      }
      for (let k = 0; k < segs; k += 1) {
        const a0 = baseV + k * 2;
        swIdx.push(a0, a0 + 1, a0 + 2, a0 + 1, a0 + 3, a0 + 2);
      }
    });

    if (swIdx.length > 0) {
      const swGeo = new THREE.BufferGeometry();
      swGeo.setIndex(swIdx);
      swGeo.setAttribute("position", new THREE.Float32BufferAttribute(swPos, 3));
      swGeo.setAttribute("aNext", new THREE.Float32BufferAttribute(swNext, 3));
      swGeo.setAttribute("aSide", new THREE.Float32BufferAttribute(swSide, 1));
      swGeo.setAttribute("aWidth", new THREE.Float32BufferAttribute(swWidth, 1));
      swGeo.setAttribute("aColor", new THREE.Float32BufferAttribute(swColor, 3));
      swGeo.setAttribute("aProgress", new THREE.Float32BufferAttribute(swProg, 1));
      swGeo.setAttribute("aPhase", new THREE.Float32BufferAttribute(swPhase, 1));
      const swMat = new THREE.ShaderMaterial({
        vertexShader: MACRO_TRUNK_VERTEX_SHADER,
        fragmentShader: CITY_SKYWAY_FRAGMENT_SHADER,
        uniforms: {
          uTime: { value: 0 },
          uIsDark: { value: activePalette.isDark ? 1 : 0 },
          uFocusDim: { value: 1.0 },
          uViewportHeight: { value: activeViewportHeight },
        },
        transparent: true,
        depthWrite: false,
        side: THREE.DoubleSide,
        blending: THREE.NormalBlending,
      });
      citySkyways = new THREE.Mesh(swGeo, swMat);
      citySkyways.frustumCulled = false;
      group.add(citySkyways);
    }

    // Vertical towers (base anchored at y = 0).
    const towerGeo = new THREE.BoxGeometry(1, 1, 1);
    towerGeo.translate(0, 0.5, 0);
    const towerMat = new THREE.MeshPhysicalMaterial({
      color: 0xffffff,
      roughness: activePalette.isDark ? 0.30 : 0.34,
      metalness: activePalette.isDark ? 0.18 : 0.08,
      clearcoat: 0.42,
      clearcoatRoughness: 0.24,
      transparent: true,
      opacity: activePalette.isDark ? 0.94 : 0.98,
    });
    cityTowers = new THREE.InstancedMesh(towerGeo, towerMat, nodeCount);

    citySetbackIndices = [];
    cityCrownIndices = [];
    for (let i = 0; i < nodeCount; i += 1) {
      const m = nodeMetas[i];
      if (m.isDomainHub || m.node.degree >= 6) {
        citySetbackIndices.push(i);
      }
      if (m.isDomainHub || m.node.degree >= 5 || m.role === "class") {
        cityCrownIndices.push(i);
      }
      // Slight base/podium scale on setback towers gives stronger stepped skyscraper silhouette.
      const baseH = m.isDomainHub || m.node.degree >= 6 ? m.towerHeight * 0.78 : m.towerHeight;
      dummy.position.set(positions[i * 3], 0, positions[i * 3 + 2]);
      dummy.scale.set(m.towerWidth, baseH, m.towerWidth);
      dummy.rotation.set(0, m.role === "file" ? 0 : Math.PI * 0.25, 0);
      dummy.updateMatrix();
      cityTowers.setMatrixAt(i, dummy.matrix);
      cityTowers.setColorAt(i, activePalette.domainColors[m.domainSlot] ?? activePalette.primary);
    }
    cityTowers.instanceMatrix.needsUpdate = true;
    if (cityTowers.instanceColor) cityTowers.instanceColor.needsUpdate = true;
    group.add(cityTowers);

    // Tiered architectural upper setbacks on taller hub skyscrapers.
    if (citySetbackIndices.length > 0) {
      const setbackGeo = new THREE.BoxGeometry(1, 1, 1);
      setbackGeo.translate(0, 0.5, 0);
      const setbackMat = new THREE.MeshPhysicalMaterial({
        color: 0xffffff,
        roughness: activePalette.isDark ? 0.26 : 0.30,
        metalness: activePalette.isDark ? 0.28 : 0.14,
        clearcoat: 0.55,
        clearcoatRoughness: 0.20,
      });
      citySetbacks = new THREE.InstancedMesh(setbackGeo, setbackMat, citySetbackIndices.length);
      citySetbackIndices.forEach((nodeIdx, si) => {
        const m = nodeMetas[nodeIdx];
        const baseH = m.towerHeight * 0.78;
        const setH = m.towerHeight * 0.22;
        const setW = m.towerWidth * 0.74;
        dummy.position.set(positions[nodeIdx * 3], baseH, positions[nodeIdx * 3 + 2]);
        dummy.scale.set(setW, setH, setW);
        dummy.rotation.set(0, m.role === "file" ? 0 : Math.PI * 0.25, 0);
        dummy.updateMatrix();
        citySetbacks!.setMatrixAt(si, dummy.matrix);
        const col = activePalette.domainColors[m.domainSlot] ?? activePalette.primary;
        citySetbacks!.setColorAt(
          si,
          col.clone().lerp(new THREE.Color(activePalette.isDark ? "#99f6e4" : "#0f172a"), activePalette.isDark ? 0.14 : 0.12)
        );
      });
      citySetbacks.instanceMatrix.needsUpdate = true;
      if (citySetbacks.instanceColor) citySetbacks.instanceColor.needsUpdate = true;
      group.add(citySetbacks);
    }

    // Luminous rooftop rim caps for hubs and high-degree structures.
    if (cityCrownIndices.length > 0) {
      const crownGeo = new THREE.BoxGeometry(1, 1, 1);
      crownGeo.translate(0, 0.5, 0);
      const crownMat = new THREE.MeshPhysicalMaterial({
        color: 0xffffff,
        roughness: 0.18,
        metalness: 0.36,
        clearcoat: 0.75,
        clearcoatRoughness: 0.14,
      });
      cityCrowns = new THREE.InstancedMesh(crownGeo, crownMat, cityCrownIndices.length);
      cityCrownIndices.forEach((nodeIdx, ci) => {
        const m = nodeMetas[nodeIdx];
        const hasSetback = m.isDomainHub || m.node.degree >= 6;
        const cw = (hasSetback ? m.towerWidth * 0.80 : m.towerWidth * 0.86);
        const ch = m.isDomainHub ? 3.8 : 2.2;
        dummy.position.set(positions[nodeIdx * 3], m.towerHeight, positions[nodeIdx * 3 + 2]);
        dummy.scale.set(cw, ch, cw);
        dummy.rotation.set(0, m.role === "file" ? 0 : Math.PI * 0.25, 0);
        dummy.updateMatrix();
        cityCrowns!.setMatrixAt(ci, dummy.matrix);
        const col = activePalette.domainColors[m.domainSlot] ?? activePalette.primary;
        cityCrowns!.setColorAt(ci, col.clone().lerp(new THREE.Color("#99f6e4"), activePalette.isDark ? 0.28 : 0.04));
      });
      cityCrowns.instanceMatrix.needsUpdate = true;
      if (cityCrowns.instanceColor) cityCrowns.instanceColor.needsUpdate = true;
      group.add(cityCrowns);
    }

    // Selected/hovered tower beacon collar on the ground plinth.
    const beaconGeo = new THREE.RingGeometry(0.95, 1.24, 32);
    beaconGeo.rotateX(-Math.PI / 2);
    cityBeaconRing = new THREE.Mesh(
      beaconGeo,
      new THREE.MeshBasicMaterial({
        color: activePalette.primary.clone(),
        side: THREE.DoubleSide,
        transparent: true,
        opacity: 0.78,
        depthWrite: false,
      })
    );
    cityBeaconRing.visible = false;
    group.add(cityBeaconRing);

    // Crisp glowing Selection Collar Rings framing the selected tower's rooftop & base perimeter.
    const collarGeo = new THREE.BufferGeometry();
    const collarVerts = new Float32Array(16 * 3); // 8 base segments + 8 rooftop segments
    collarGeo.setAttribute("position", new THREE.BufferAttribute(collarVerts, 3));
    citySelectionCollars = new THREE.LineSegments(
      collarGeo,
      new THREE.LineBasicMaterial({
        color: activePalette.primary.clone(),
        transparent: true,
        opacity: 0.96,
        depthWrite: false,
      })
    );
    citySelectionCollars.visible = false;
    citySelectionCollars.frustumCulled = false;
    group.add(citySelectionCollars);
  } else if (concept === "strata") {
    const hw = STRATA_DECK_WIDTH * 0.5;
    const hd = STRATA_DECK_DEPTH * 0.5;

    for (const spec of deckSpecs) {
      const col = activePalette.domainColors[spec.colorSlot] ?? activePalette.primary;

      // Translucent architectural deck slab.
      const plateGeo = new THREE.BoxGeometry(STRATA_DECK_WIDTH, 2.8, STRATA_DECK_DEPTH);
      const plateMat = new THREE.MeshPhysicalMaterial({
        color: activePalette.isDark ? 0x0f171a : 0xf1f5f9,
        roughness: 0.36,
        metalness: 0.08,
        clearcoat: 0.32,
        transparent: true,
        opacity: activePalette.isDark ? 0.42 : 0.68,
        depthWrite: false,
      });
      const plate = new THREE.Mesh(plateGeo, plateMat);
      plate.position.set(0, spec.y - 1.5, 0);
      strataPlates.push(plate);
      group.add(plate);

      // Hairline deck surface grid + corner registration ticks + pyramid footprint guide rings.
      const gVerts: number[] = [];
      const gxStep = 49;
      const gzStep = 42;
      for (let x = -hw; x <= hw + 0.1; x += gxStep) {
        gVerts.push(x, spec.y + 0.1, -hd, x, spec.y + 0.1, hd);
      }
      for (let z = -hd; z <= hd + 0.1; z += gzStep) {
        gVerts.push(-hw, spec.y + 0.1, z, hw, spec.y + 0.1, z);
      }
      // Subtle stepped pyramid guide rings on the floor plane (apex r=40, mid r=115, base r=195).
      const ringSegs = 48;
      for (const rr of [40, 115, 195]) {
        for (let k = 0; k < ringSegs; k += 1) {
          const a0 = (k / ringSegs) * Math.PI * 2;
          const a1 = ((k + 1) / ringSegs) * Math.PI * 2;
          gVerts.push(
            Math.cos(a0) * rr, spec.y + 0.25, Math.sin(a0) * rr,
            Math.cos(a1) * rr, spec.y + 0.25, Math.sin(a1) * rr
          );
        }
      }
      const gGeo = new THREE.BufferGeometry();
      gGeo.setAttribute("position", new THREE.Float32BufferAttribute(gVerts, 3));
      const gMesh = new THREE.LineSegments(
        gGeo,
        new THREE.LineBasicMaterial({
          color: activePalette.isDark ? 0x334155 : 0x94a3b8,
          transparent: true,
          opacity: activePalette.isDark ? 0.42 : 0.50,
          depthWrite: false,
        })
      );
      strataGrids.push(gMesh);
      group.add(gMesh);

      // Hairline perimeter accent frame + crisp corner registration ticks around each deck.
      const tick = 18;
      const fVerts = [
        -hw, spec.y + 0.3, -hd, hw, spec.y + 0.3, -hd,
        hw, spec.y + 0.3, -hd, hw, spec.y + 0.3, hd,
        hw, spec.y + 0.3, hd, -hw, spec.y + 0.3, hd,
        -hw, spec.y + 0.3, hd, -hw, spec.y + 0.3, -hd,
        // Corner registration ticks extending outward and vertically upward to mark floor elevation.
        -hw - tick, spec.y + 0.4, -hd, -hw, spec.y + 0.4, -hd,
        -hw, spec.y + 0.4, -hd - tick, -hw, spec.y + 0.4, -hd,
        -hw, spec.y + 0.4, -hd, -hw, spec.y + tick, -hd,
        hw + tick, spec.y + 0.4, -hd, hw, spec.y + 0.4, -hd,
        hw, spec.y + 0.4, -hd - tick, hw, spec.y + 0.4, -hd,
        hw, spec.y + 0.4, -hd, hw, spec.y + tick, -hd,
        hw + tick, spec.y + 0.4, hd, hw, spec.y + 0.4, hd,
        hw, spec.y + 0.4, hd + tick, hw, spec.y + 0.4, hd,
        hw, spec.y + 0.4, hd, hw, spec.y + tick, hd,
        -hw - tick, spec.y + 0.4, hd, -hw, spec.y + 0.4, hd,
        -hw, spec.y + 0.4, hd + tick, -hw, spec.y + 0.4, hd,
        -hw, spec.y + 0.4, hd, -hw, spec.y + tick, hd,
      ];
      const fGeo = new THREE.BufferGeometry();
      fGeo.setAttribute("position", new THREE.Float32BufferAttribute(fVerts, 3));
      const fMesh = new THREE.LineSegments(
        fGeo,
        new THREE.LineBasicMaterial({
          color: col.clone(),
          transparent: true,
          opacity: activePalette.isDark ? 0.78 : 0.90,
        })
      );
      fMesh.userData.colorSlot = spec.colorSlot;
      strataFrames.push(fMesh);
      group.add(fMesh);
    }

    // Subtle dashed-style corner registration masts (no hanging per-node vertical rain stems).
    const topY = STRATA_DECK_Y[0] + 18;
    const botY = STRATA_DECK_Y[2];
    const pVerts = [
      -hw, botY, -hd, -hw, topY, -hd,
      hw, botY, -hd, hw, topY, -hd,
      hw, botY, hd, hw, topY, hd,
      -hw, botY, hd, -hw, topY, hd,
    ];
    const pGeo = new THREE.BufferGeometry();
    pGeo.setAttribute("position", new THREE.Float32BufferAttribute(pVerts, 3));
    strataPillars = new THREE.LineSegments(
      pGeo,
      new THREE.LineBasicMaterial({
        color: activePalette.isDark ? 0x334155 : 0x94a3b8,
        transparent: true,
        opacity: activePalette.isDark ? 0.36 : 0.46,
      })
    );
    group.add(strataPillars);
  }

  group.add(restRibbons, pulseRibbons, points);

  // Calibrated Heartbeat Core & Orbital Focus Reference Rings (constellation & strata dissection).
  const focusCoreGroup = new THREE.Group();
  focusCoreGroup.visible = false;
  const hbInnerRing = new THREE.Mesh(
    new THREE.RingGeometry(11.5, 13.0, 64),
    new THREE.MeshBasicMaterial({
      color: activePalette.primary.clone(),
      side: THREE.DoubleSide,
      transparent: true,
      opacity: 0.64,
      depthWrite: false,
      blending: activePalette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending,
    })
  );
  const hbOuterRing = new THREE.Mesh(
    new THREE.RingGeometry(16.5, 17.5, 64),
    new THREE.MeshBasicMaterial({
      color: activePalette.primary.clone(),
      side: THREE.DoubleSide,
      transparent: true,
      opacity: 0.34,
      depthWrite: false,
      blending: activePalette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending,
    })
  );
  focusCoreGroup.add(hbInnerRing, hbOuterRing);

  const focusGuideLinesGroup = new THREE.Group();
  focusGuideLinesGroup.visible = false;
  const buildFocusEquatorialRing = (radius: number, yOff: number, col: THREE.Color) => {
    const segs = 64;
    const verts: number[] = [];
    for (let k = 0; k < segs; k += 1) {
      const a0 = (k / segs) * Math.PI * 2;
      const a1 = ((k + 1) / segs) * Math.PI * 2;
      verts.push(
        Math.cos(a0) * radius, yOff, Math.sin(a0) * radius,
        Math.cos(a1) * radius, yOff, Math.sin(a1) * radius
      );
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.Float32BufferAttribute(verts, 3));
    return new THREE.LineSegments(
      geo,
      new THREE.LineBasicMaterial({
        color: col.clone(),
        transparent: true,
        opacity: activePalette.isDark ? 0.24 : 0.32,
        depthWrite: false,
      })
    );
  };
  const isConstellation = concept === "constellation";
  const focusIncomingRing = buildFocusEquatorialRing(
    isConstellation ? 84 : 116,
    isConstellation ? 0 : 86,
    activePalette.incoming
  );
  const focusOutgoingRing1 = buildFocusEquatorialRing(
    isConstellation ? 98 : 104,
    isConstellation ? 0 : -58,
    isConstellation ? activePalette.mutual : activePalette.outgoing
  );
  const focusOutgoingRing2 = buildFocusEquatorialRing(
    isConstellation ? 130 : 162,
    isConstellation ? 0 : -112,
    activePalette.outgoing
  );
  const focusOutgoingRing3 = buildFocusEquatorialRing(226, -168, activePalette.outgoing);
  focusGuideLinesGroup.add(
    focusIncomingRing,
    focusOutgoingRing1,
    focusOutgoingRing2,
    focusOutgoingRing3
  );
  group.add(focusCoreGroup, focusGuideLinesGroup);

  // -------------------------------------------------------------------------
  // Deep-Zoom Pooled 3D Architectural Glyphs & Directional Pulse Beads
  // -------------------------------------------------------------------------

  const glyphFileGeo = new THREE.OctahedronGeometry(1.02, 0);
  const glyphClassCore = new THREE.CylinderGeometry(0.56, 0.56, 1.18, 6);
  const glyphClassRing = new THREE.TorusGeometry(0.98, 0.14, 10, 24);
  glyphClassRing.rotateX(Math.PI / 2);
  const glyphClassGeo = mergeSimpleGeometries([glyphClassCore, glyphClassRing]);
  glyphClassCore.dispose();
  glyphClassRing.dispose();
  const glyphFnGeo = new THREE.IcosahedronGeometry(0.76, 2);

  const makeGlyphMat = (flatShading: boolean) =>
    new THREE.MeshPhysicalMaterial({
      color: 0xffffff,
      flatShading,
      roughness: activePalette.isDark ? 0.24 : 0.28,
      metalness: activePalette.isDark ? 0.30 : 0.16,
      clearcoat: 0.55,
      clearcoatRoughness: 0.18,
      transparent: true,
      opacity: 0.96,
    });

  const fileGlyphs = new THREE.InstancedMesh(glyphFileGeo, makeGlyphMat(true), MAX_GLYPH_INSTANCES);
  const classGlyphs = new THREE.InstancedMesh(glyphClassGeo, makeGlyphMat(false), MAX_GLYPH_INSTANCES);
  const fnGlyphs = new THREE.InstancedMesh(glyphFnGeo, makeGlyphMat(false), MAX_GLYPH_INSTANCES);
  fileGlyphs.count = 0;
  classGlyphs.count = 0;
  fnGlyphs.count = 0;
  fileGlyphs.frustumCulled = false;
  classGlyphs.frustumCulled = false;
  fnGlyphs.frustumCulled = false;
  fileGlyphs.visible = concept !== "city";
  classGlyphs.visible = concept !== "city";
  fnGlyphs.visible = concept !== "city";

  const beadGeo = new THREE.SphereGeometry(1.0, 10, 8);
  const beadMat = new THREE.MeshBasicMaterial({
    color: 0xffffff,
    transparent: true,
    opacity: activePalette.isDark ? 0.92 : 0.98,
    blending: activePalette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending,
    depthWrite: false,
  });
  const pulseBeads = new THREE.InstancedMesh(beadGeo, beadMat, MAX_PULSE_BEADS);
  pulseBeads.count = 0;
  pulseBeads.frustumCulled = false;

  // Pre-seed instance colors once so Three.js allocates instanceColor buffers upfront.
  const seedColor = new THREE.Color("#ffffff");
  for (let i = 0; i < MAX_GLYPH_INSTANCES; i += 1) {
    fileGlyphs.setColorAt(i, seedColor);
    classGlyphs.setColorAt(i, seedColor);
    fnGlyphs.setColorAt(i, seedColor);
  }
  for (let i = 0; i < MAX_PULSE_BEADS; i += 1) {
    pulseBeads.setColorAt(i, seedColor);
  }

  group.add(fileGlyphs, classGlyphs, fnGlyphs, pulseBeads);

  // -------------------------------------------------------------------------
  // Runtime State, Filtering & Lateral Inhibition Focus
  // -------------------------------------------------------------------------

  const nodeVisible = new Uint8Array(nodeCount).fill(1);
  let focus: FocusSnapshot | null = null;
  let hoveredNodeIdx: number | null = null;
  let activeBeadEdges: number[] = [];
  let activeTopDirectEdges = new Set<number>();
  const supportsWorldCleave = concept === "constellation" || concept === "strata";
  let lastFocusIdx: number | null = null;
  let cleaveStartMs = 0;
  let cleaveDurationMs = 0;
  let cleaveAnimating = false;
  let cleaveActive = false;
  const focusOrigin = new THREE.Vector3();

  const prefersReducedMotionLocal = (): boolean =>
    typeof window !== "undefined" &&
    window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

  const morphActiveEdgesFromPositions = (edgeIndices: Set<number>): void => {
    const rPosAttr = restGeo.getAttribute("position") as THREE.BufferAttribute;
    const rNextAttr = restGeo.getAttribute("aNext") as THREE.BufferAttribute;
    const rPosArr = rPosAttr.array as Float32Array;
    const rNextArr = rNextAttr.array as Float32Array;
    const p0 = new THREE.Vector3();
    const p2 = new THREE.Vector3();
    const ctrl = new THREE.Vector3();
    const pts: THREE.Vector3[] = Array.from({ length: 10 }, () => new THREE.Vector3());

    for (const edgeIdx of edgeIndices) {
      const e = edges[edgeIdx];
      p0.set(positions[e.s * 3], positions[e.s * 3 + 1], positions[e.s * 3 + 2]);
      p2.set(positions[e.t * 3], positions[e.t * 3 + 1], positions[e.t * 3 + 2]);
      ctrl.copy(p0).add(p2).multiplyScalar(0.5);
      if (e.segs > 1) {
        const chordLen = p0.distanceTo(p2);
        const mx = ctrl.x - focusOrigin.x;
        const mz = ctrl.z - focusOrigin.z;
        const mr = Math.hypot(mx, mz);
        const outward = mr > 1 ? 1 / mr : 0;
        const bow = Math.min(48, chordLen * 0.22);
        if (p2.y > p0.y) {
          ctrl.y += bow * 0.55;
        } else {
          ctrl.y -= bow * 0.35;
        }
        ctrl.x += mx * outward * bow * 0.45;
        ctrl.z += mz * outward * bow * 0.45;
      }
      e.p0.copy(p0);
      e.ctrl.copy(ctrl);
      e.p2.copy(p2);

      for (let k = 0; k <= e.segs; k += 1) {
        if (e.segs === 1) pts[k].copy(k === 0 ? p0 : p2);
        else evalQuadBezier(p0, ctrl, p2, k / e.segs, pts[k]);
      }
      const vStart = edgeVertOffsets[edgeIdx];
      for (let k = 0; k <= e.segs; k += 1) {
        const pt = pts[k];
        const nextPt = k < e.segs ? pts[k + 1] : pts[k - 1];
        const dirSign = k < e.segs ? 1 : -1;
        for (let sIdx = 0; sIdx < 2; sIdx += 1) {
          const v = vStart + k * 2 + sIdx;
          rPosArr[v * 3] = pt.x;
          rPosArr[v * 3 + 1] = pt.y;
          rPosArr[v * 3 + 2] = pt.z;
          rNextArr[v * 3] = nextPt.x;
          rNextArr[v * 3 + 1] = nextPt.y;
          rNextArr[v * 3 + 2] = nextPt.z;
          // Preserve ribbon winding parity from baseRibbonSide.
          void dirSign;
        }
      }
    }
    rPosAttr.needsUpdate = true;
    rNextAttr.needsUpdate = true;
  };

  const restoreAllBaseRibbons = (): void => {
    const rPosAttr = restGeo.getAttribute("position") as THREE.BufferAttribute;
    const rNextAttr = restGeo.getAttribute("aNext") as THREE.BufferAttribute;
    (rPosAttr.array as Float32Array).set(baseRibbonPositions);
    (rNextAttr.array as Float32Array).set(baseRibbonNext);
    rPosAttr.needsUpdate = true;
    rNextAttr.needsUpdate = true;
    for (let i = 0; i < edgeCount; i += 1) {
      edges[i].p0.copy(edges[i].baseP0);
      edges[i].ctrl.copy(edges[i].baseCtrl);
      edges[i].p2.copy(edges[i].baseP2);
    }
  };

  /**
   * Stratifies selected-tower sky-bridges in Code City 3D by direction and distance,
   * fanning endpoint anchors around the selected tower's rooftop perimeter so arcs
   * never clump into a single white hotspot.
   */
  const morphCitySelectedArcs = (
    nextFocus: FocusSnapshot,
    topEdgeSet: Set<number>
  ): void => {
    if (concept !== "city") return;
    restoreAllBaseRibbons();
    const fIdx = nextFocus.focusIdx;
    const fMeta = nodeMetas[fIdx];
    const perimR = Math.max(1.8, fMeta.towerWidth * 0.42);

    const rPosAttr = restGeo.getAttribute("position") as THREE.BufferAttribute;
    const rNextAttr = restGeo.getAttribute("aNext") as THREE.BufferAttribute;
    const rPosArr = rPosAttr.array as Float32Array;
    const rNextArr = rNextAttr.array as Float32Array;
    const pts: THREE.Vector3[] = Array.from({ length: 10 }, () => new THREE.Vector3());

    const inEdges: number[] = [];
    const mutEdges: number[] = [];
    const outEdges: number[] = [];
    for (const eIdx of topEdgeSet) {
      const e = edges[eIdx];
      const other = e.s === fIdx ? e.t : e.s;
      if (nextFocus.hop1Mutual.has(other)) mutEdges.push(eIdx);
      else if (e.t === fIdx) inEdges.push(eIdx);
      else outEdges.push(eIdx);
    }

    const layoutGroup = (groupEdges: number[], tier: "in" | "mut" | "out") => {
      const total = Math.max(1, groupEdges.length);
      groupEdges.forEach((eIdx, rank) => {
        const e = edges[eIdx];
        const otherIdx = e.s === fIdx ? e.t : e.s;
        const otherMeta = nodeMetas[otherIdx];
        const fx = positions[fIdx * 3];
        const fy = positions[fIdx * 3 + 1] + (fMeta.isDomainHub ? 4.4 : 2.2);
        const fz = positions[fIdx * 3 + 2];
        const ox = positions[otherIdx * 3];
        const oy = positions[otherIdx * 3 + 1] + (otherMeta.isDomainHub ? 3.8 : 1.8);
        const oz = positions[otherIdx * 3 + 2];

        // Fan endpoints smoothly around the rooftop perimeter toward the neighbor azimuth.
        const baseAng = Math.atan2(oz - fz, ox - fx);
        const fanSpread = ((rank / total) - 0.5) * 0.42;
        const anchorAng = baseAng + fanSpread;
        const afx = fx + Math.cos(anchorAng) * perimR;
        const afz = fz + Math.sin(anchorAng) * perimR;
        const otherR = Math.max(1.2, otherMeta.towerWidth * 0.34);
        const aox = ox - Math.cos(baseAng) * otherR;
        const aoz = oz - Math.sin(baseAng) * otherR;

        const p0 = e.s === fIdx
          ? new THREE.Vector3(afx, fy, afz)
          : new THREE.Vector3(aox, oy, aoz);
        const p2 = e.t === fIdx
          ? new THREE.Vector3(afx, fy, afz)
          : new THREE.Vector3(aox, oy, aoz);
        const chordLen = p0.distanceTo(p2);
        const apexBase = Math.max(p0.y, p2.y);

        // Stratified tiers: Incoming high, Mutual bridge, Outgoing mid.
        const tierLift =
          tier === "in"
            ? 68 + Math.min(92, chordLen * 0.24) + (rank % 3) * 8
            : tier === "mut"
              ? 46 + Math.min(72, chordLen * 0.19) + (rank % 2) * 7
              : 28 + Math.min(54, chordLen * 0.15) + (rank % 3) * 6;

        const ctrl = p0.clone().add(p2).multiplyScalar(0.5);
        ctrl.y = apexBase + tierLift;
        e.p0.copy(p0);
        e.ctrl.copy(ctrl);
        e.p2.copy(p2);

        for (let k = 0; k <= e.segs; k += 1) {
          evalQuadBezier(p0, ctrl, p2, k / e.segs, pts[k]);
        }
        const vStart = edgeVertOffsets[eIdx];
        for (let k = 0; k <= e.segs; k += 1) {
          const pt = pts[k];
          const nextPt = k < e.segs ? pts[k + 1] : pts[k - 1];
          for (let sIdx = 0; sIdx < 2; sIdx += 1) {
            const v = vStart + k * 2 + sIdx;
            rPosArr[v * 3] = pt.x;
            rPosArr[v * 3 + 1] = pt.y;
            rPosArr[v * 3 + 2] = pt.z;
            rNextArr[v * 3] = nextPt.x;
            rNextArr[v * 3 + 1] = nextPt.y;
            rNextArr[v * 3 + 2] = nextPt.z;
          }
        }
      });
    };

    layoutGroup(inEdges, "in");
    layoutGroup(mutEdges, "mut");
    layoutGroup(outEdges, "out");
    rPosAttr.needsUpdate = true;
    rNextAttr.needsUpdate = true;
  };

  const updateCitySelectionCollars = (markerIdx: number | null): void => {
    if (!citySelectionCollars) return;
    if (markerIdx === null || !nodeVisible[markerIdx]) {
      citySelectionCollars.visible = false;
      return;
    }
    const m = nodeMetas[markerIdx];
    const cx = positions[markerIdx * 3];
    const cz = positions[markerIdx * 3 + 2];
    const hw = m.towerWidth * 0.62;
    const rot = m.role === "file" ? 0 : Math.PI * 0.25;
    const ca = Math.cos(rot);
    const sa = Math.sin(rot);
    const corners = [
      [-hw, -hw],
      [hw, -hw],
      [hw, hw],
      [-hw, hw],
    ].map(([lx, lz]) => ({
      x: cx + lx * ca - lz * sa,
      z: cz + lx * sa + lz * ca,
    }));

    const posAttr = citySelectionCollars.geometry.getAttribute("position") as THREE.BufferAttribute;
    const arr = posAttr.array as Float32Array;
    const baseY = 0.72;
    const topY = m.towerHeight + 0.65;
    let o = 0;
    for (const y of [baseY, topY]) {
      for (let k = 0; k < 4; k += 1) {
        const a = corners[k];
        const b = corners[(k + 1) % 4];
        arr[o++] = a.x;
        arr[o++] = y;
        arr[o++] = a.z;
        arr[o++] = b.x;
        arr[o++] = y;
        arr[o++] = b.z;
      }
    }
    posAttr.needsUpdate = true;
    citySelectionCollars.material.color.copy(activePalette.primary);
    citySelectionCollars.visible = true;
  };

  const computeFocusSnapshot = (focusIdx: number): FocusSnapshot => {
    const hop1In = new Set<number>();
    const hop1Out = new Set<number>();
    const hop1Mutual = new Set<number>();
    const hop2 = new Set<number>();

    for (const edgeIdx of inAdj[focusIdx] ?? []) {
      const src = edges[edgeIdx].s;
      if (nodeVisible[src]) hop1In.add(src);
    }
    for (const edgeIdx of outAdj[focusIdx] ?? []) {
      const tgt = edges[edgeIdx].t;
      if (!nodeVisible[tgt]) continue;
      if (hop1In.has(tgt)) {
        hop1In.delete(tgt);
        hop1Mutual.add(tgt);
      } else {
        hop1Out.add(tgt);
      }
    }

    const hop1All = [...hop1Mutual, ...hop1In, ...hop1Out];
    for (const mid of hop1All) {
      for (const edgeIdx of inAdj[mid] ?? []) {
        const src = edges[edgeIdx].s;
        if (
          src !== focusIdx &&
          !hop1In.has(src) &&
          !hop1Out.has(src) &&
          !hop1Mutual.has(src) &&
          nodeVisible[src]
        ) {
          hop2.add(src);
        }
      }
      for (const edgeIdx of outAdj[mid] ?? []) {
        const tgt = edges[edgeIdx].t;
        if (
          tgt !== focusIdx &&
          !hop1In.has(tgt) &&
          !hop1Out.has(tgt) &&
          !hop1Mutual.has(tgt) &&
          nodeVisible[tgt]
        ) {
          hop2.add(tgt);
        }
      }
    }

    // Balance focus labels cleanly between callers and callees (capped at MAX_FOCUS_LABELS).
    const sortedIn = [...hop1In].sort(
      (a, b) => nodeMetas[b].node.degree - nodeMetas[a].node.degree
    );
    const sortedOut = [...hop1Out].sort(
      (a, b) => nodeMetas[b].node.degree - nodeMetas[a].node.degree
    );
    const sortedMut = [...hop1Mutual].sort(
      (a, b) => nodeMetas[b].node.degree - nodeMetas[a].node.degree
    );
    const neighborPriority: number[] = [];
    for (let k = 0; k < Math.max(sortedMut.length, sortedIn.length, sortedOut.length); k += 1) {
      if (k < sortedMut.length && neighborPriority.length < MAX_FOCUS_LABELS) {
        neighborPriority.push(sortedMut[k]);
      }
      if (k < sortedIn.length && neighborPriority.length < MAX_FOCUS_LABELS) {
        neighborPriority.push(sortedIn[k]);
      }
      if (k < sortedOut.length && neighborPriority.length < MAX_FOCUS_LABELS) {
        neighborPriority.push(sortedOut[k]);
      }
    }

    return {
      focusIdx,
      hop1In,
      hop1Out,
      hop1Mutual,
      hop2,
      neighborPriority,
      activeEdgeCount: 0,
      incomingCount: sortedIn.length,
      outgoingCount: sortedOut.length,
      mutualCount: sortedMut.length,
      cleaveRadius: 210,
    };
  };

  const configureWorldCleave = (nextFocus: FocusSnapshot | null, topEdgeSet: Set<number>): void => {
    if (!supportsWorldCleave) return;
    const now = performance.now();
    const reduced = prefersReducedMotionLocal();
    const posAttr = nodeGeo.getAttribute("position") as THREE.BufferAttribute;

    if (nextFocus) {
      cleaveFromPositions.set(positions);
      const fIdx = nextFocus.focusIdx;
      const fx = restPositions[fIdx * 3];
      const fy = restPositions[fIdx * 3 + 1];
      const fz = restPositions[fIdx * 3 + 2];
      focusOrigin.set(fx, fy, fz);

      // Partition rendered top-140 direct neighbors into incoming, mutual, and outgoing groups.
      const renderedIn = new Set<number>();
      const renderedOut = new Set<number>();
      const renderedMut = new Set<number>();
      for (const eIdx of topEdgeSet) {
        const e = edges[eIdx];
        const other = e.s === fIdx ? e.t : e.s;
        if (nextFocus.hop1Mutual.has(other)) renderedMut.add(other);
        else if (nextFocus.hop1In.has(other)) renderedIn.add(other);
        else if (nextFocus.hop1Out.has(other)) renderedOut.add(other);
      }

      const incomingArr = [...renderedIn].sort(
        (a, b) => nodeMetas[b].node.degree - nodeMetas[a].node.degree
      );
      const mutualArr = [...renderedMut].sort(
        (a, b) => nodeMetas[b].node.degree - nodeMetas[a].node.degree
      );
      const outgoingArr = [...renderedOut].sort((a, b) => {
        const domCmp = nodeMetas[a].domain.localeCompare(nodeMetas[b].domain);
        return domCmp !== 0 ? domCmp : nodeMetas[b].node.degree - nodeMetas[a].node.degree;
      });

      const placedSet = new Set<number>([fIdx]);
      // Focus hub anchored cleanly at the center of the cleaved universe.
      cleaveTargetPositions[fIdx * 3] = fx;
      cleaveTargetPositions[fIdx * 3 + 1] = fy;
      cleaveTargetPositions[fIdx * 3 + 2] = fz;

      const inTotal = incomingArr.length;
      const mutTotal = mutualArr.length;
      let maxOutR = 148;
      let inRingR = 96;

      if (concept === "constellation") {
        // True 3D Radial Orbital Star-System around the clicked hub (NO vertical +Y/-Y tier stacking).
        const placeOrbitalShell = (
          indices: number[],
          rMin: number,
          rMax: number,
          minChordDist: number
        ): number => {
          const n = indices.length;
          if (n === 0) return rMin;
          const dirs: number[] = new Array(n * 3);
          for (let i = 0; i < n; i += 1) {
            const nIdx = indices[i];
            let dx = restPositions[nIdx * 3] - fx;
            let dy = restPositions[nIdx * 3 + 1] - fy;
            let dz = restPositions[nIdx * 3 + 2] - fz;
            let len = Math.hypot(dx, dy, dz);
            if (len < 0.001) {
              const a = deterministicHash(nIdx * 5.3 + 1.1) * Math.PI * 2;
              const z = (deterministicHash(nIdx * 7.9 + 2.3) - 0.5) * 1.4;
              const s = Math.sqrt(Math.max(0.04, 1 - Math.min(0.96, z * z)));
              dx = Math.cos(a) * s;
              dy = z * 0.65;
              dz = Math.sin(a) * s;
              len = Math.hypot(dx, dy, dz);
            }
            dirs[i * 3] = dx / len;
            dirs[i * 3 + 1] = dy / len;
            dirs[i * 3 + 2] = dz / len;
          }

          // Angular repulsion smoothing on the unit sphere so neighbors never collide.
          const meanR = (rMin + rMax) * 0.5;
          const minAngle = Math.min(0.9, minChordDist / Math.max(40, meanR));
          for (let iter = 0; iter < 12; iter += 1) {
            for (let i = 0; i < n; i += 1) {
              for (let j = i + 1; j < n; j += 1) {
                const vx = dirs[i * 3] - dirs[j * 3];
                const vy = dirs[i * 3 + 1] - dirs[j * 3 + 1];
                const vz = dirs[i * 3 + 2] - dirs[j * 3 + 2];
                const d = Math.hypot(vx, vy, vz);
                if (d < minAngle) {
                  const push = (minAngle - d) * 0.36;
                  const inv = d > 1e-4 ? 1 / d : 0;
                  const px = d > 1e-4 ? vx * inv : Math.cos(i * 2.4 + j);
                  const py = d > 1e-4 ? vy * inv : 0.35 * Math.sin(i + j * 1.7);
                  const pz = d > 1e-4 ? vz * inv : Math.sin(i * 2.4 + j);
                  dirs[i * 3] += px * push;
                  dirs[i * 3 + 1] += py * push;
                  dirs[i * 3 + 2] += pz * push;
                  dirs[j * 3] -= px * push;
                  dirs[j * 3 + 1] -= py * push;
                  dirs[j * 3 + 2] -= pz * push;
                }
              }
            }
            for (let i = 0; i < n; i += 1) {
              const l = Math.hypot(dirs[i * 3], dirs[i * 3 + 1], dirs[i * 3 + 2]) || 1;
              dirs[i * 3] /= l;
              dirs[i * 3 + 1] /= l;
              dirs[i * 3 + 2] /= l;
            }
          }

          let maxUsedR = rMin;
          for (let i = 0; i < n; i += 1) {
            const nIdx = indices[i];
            placedSet.add(nIdx);
            const frac = n <= 1 ? 0.5 : i / (n - 1);
            const r = rMin + frac * (rMax - rMin);
            if (r > maxUsedR) maxUsedR = r;
            cleaveTargetPositions[nIdx * 3] = fx + dirs[i * 3] * r;
            cleaveTargetPositions[nIdx * 3 + 1] = fy + dirs[i * 3 + 1] * r;
            cleaveTargetPositions[nIdx * 3 + 2] = fz + dirs[i * 3 + 2] * r;
          }
          return maxUsedR;
        };

        // Inner shell: Incoming Callers (r ~ 72..96), Mid: Mutual (r ~ 98), Outer: Outgoing (r ~ 112..148).
        inRingR = placeOrbitalShell(incomingArr, 72, 96, 20);
        placeOrbitalShell(mutualArr, 98, 98, 22);
        maxOutR = placeOrbitalShell(outgoingArr, 112, 148, 24);

        nextFocus.cleaveRadius = Math.max(190, maxOutR + 40);
        focusIncomingRing.visible = inTotal > 0;
        focusOutgoingRing1.visible = mutTotal > 0;
        focusOutgoingRing2.visible = outgoingArr.length > 0;
        focusOutgoingRing3.visible = false;
        focusIncomingRing.scale.setScalar(1);
        focusIncomingRing.position.set(0, 0, 0);
        focusIncomingRing.rotation.set(0.14, 0, 0.08);
        focusOutgoingRing1.scale.setScalar(1);
        focusOutgoingRing1.position.set(0, 0, 0);
        focusOutgoingRing1.rotation.set(-0.08, 0, 0.12);
        focusOutgoingRing2.scale.setScalar(1);
        focusOutgoingRing2.position.set(0, 0, 0);
        focusOutgoingRing2.rotation.set(0.12, 0, -0.06);
      } else {
        // Strata keeps its vertical pyramidal dissection intact.
        inRingR = inTotal > 18 ? 148 : 116;
        for (let i = 0; i < inTotal; i += 1) {
          const nIdx = incomingArr[i];
          placedSet.add(nIdx);
          const layer = inTotal > 22 && i >= Math.ceil(inTotal * 0.5) ? 1 : 0;
          const idxInLayer = layer === 0 ? i : i - Math.ceil(inTotal * 0.5);
          const cntInLayer = layer === 0 ? Math.min(inTotal, Math.ceil(inTotal * 0.5)) : inTotal - Math.ceil(inTotal * 0.5);
          const frac = cntInLayer <= 1 ? 0.5 : idxInLayer / (cntInLayer - 1);
          const theta = -Math.PI * 0.88 + frac * Math.PI * 1.76;
          const r = layer === 0 ? inRingR : inRingR + 48;
          const yOff = layer === 0 ? 86 : 124;
          cleaveTargetPositions[nIdx * 3] = fx + Math.cos(theta) * r;
          cleaveTargetPositions[nIdx * 3 + 1] = fy + yOff;
          cleaveTargetPositions[nIdx * 3 + 2] = fz + Math.sin(theta) * r * 0.72;
        }

        const mutR = Math.max(106, Math.min(162, 92 + mutTotal * 4.5));
        for (let i = 0; i < mutTotal; i += 1) {
          const nIdx = mutualArr[i];
          placedSet.add(nIdx);
          const theta = (i / Math.max(1, mutTotal)) * Math.PI * 2;
          cleaveTargetPositions[nIdx * 3] = fx + Math.cos(theta) * mutR;
          cleaveTargetPositions[nIdx * 3 + 1] = fy + 8;
          cleaveTargetPositions[nIdx * 3 + 2] = fz + Math.sin(theta) * mutR;
        }

        const outRings = [
          { cap: 16, yOff: -58, r: 104 },
          { cap: 36, yOff: -112, r: 162 },
          { cap: 999, yOff: -168, r: 226 },
        ];
        let cursor = 0;
        maxOutR = 120;
        for (const ring of outRings) {
          if (cursor >= outgoingArr.length) break;
          const slice = outgoingArr.slice(cursor, cursor + ring.cap);
          cursor += slice.length;
          const ringR = Math.max(ring.r, (slice.length * 24) / (Math.PI * 2));
          if (ringR > maxOutR) maxOutR = ringR;
          for (let i = 0; i < slice.length; i += 1) {
            const nIdx = slice[i];
            placedSet.add(nIdx);
            const theta = (i / Math.max(1, slice.length)) * Math.PI * 2;
            cleaveTargetPositions[nIdx * 3] = fx + Math.cos(theta) * ringR;
            cleaveTargetPositions[nIdx * 3 + 1] = fy + ring.yOff;
            cleaveTargetPositions[nIdx * 3 + 2] = fz + Math.sin(theta) * ringR;
          }
        }

        nextFocus.cleaveRadius = Math.max(210, maxOutR + 24, inTotal > 22 ? inRingR + 68 : inRingR + 28);
        focusIncomingRing.visible = inTotal > 0;
        focusOutgoingRing1.visible = outgoingArr.length > 0;
        focusOutgoingRing2.visible = outgoingArr.length > 16;
        focusOutgoingRing3.visible = outgoingArr.length > 52;
      }

      focusGuideLinesGroup.position.copy(focusOrigin);
      focusGuideLinesGroup.visible = true;
      focusCoreGroup.position.copy(focusOrigin);
      focusCoreGroup.visible = true;

      // Part all non-rendered background nodes radially outward into a clean peripheral shell.
      for (let i = 0; i < nodeCount; i += 1) {
        if (placedSet.has(i)) continue;
        let dx = restPositions[i * 3] - fx;
        let dy = restPositions[i * 3 + 1] - fy;
        let dz = restPositions[i * 3 + 2] - fz;
        let dist = Math.hypot(dx, dy, dz);
        if (dist < 0.5) {
          const a = deterministicHash(i * 4.7) * Math.PI * 2;
          const z = (deterministicHash(i * 7.3) - 0.5) * 2;
          const s = Math.sqrt(Math.max(0, 1 - z * z));
          dx = Math.cos(a) * s;
          dy = z;
          dz = Math.sin(a) * s;
          dist = 1;
        }
        const pushExtra = 260 + deterministicHash(i * 3.17) * 160;
        const targetDist = Math.max(dist + 260, nextFocus.cleaveRadius + pushExtra);
        const scale = targetDist / dist;
        cleaveTargetPositions[i * 3] = fx + dx * scale;
        cleaveTargetPositions[i * 3 + 1] = fy + dy * scale;
        cleaveTargetPositions[i * 3 + 2] = fz + dz * scale;
      }

      cleaveActive = true;
      if (reduced) {
        positions.set(cleaveTargetPositions);
        posAttr.needsUpdate = true;
        morphActiveEdgesFromPositions(topEdgeSet);
        cleaveAnimating = false;
      } else {
        cleaveStartMs = now;
        cleaveDurationMs = CLEAVE_OUT_DURATION_MS;
        cleaveAnimating = true;
      }
    } else if (cleaveActive) {
      // Smoothly re-merge back to exact settled rest positions.
      cleaveFromPositions.set(positions);
      cleaveTargetPositions.set(restPositions);
      focusCoreGroup.visible = false;
      focusGuideLinesGroup.visible = false;
      if (reduced) {
        positions.set(restPositions);
        posAttr.needsUpdate = true;
        restoreAllBaseRibbons();
        cleaveAnimating = false;
        cleaveActive = false;
      } else {
        cleaveStartMs = now;
        cleaveDurationMs = CLEAVE_IN_DURATION_MS;
        cleaveAnimating = true;
      }
    }
  };

  const applyFiltersAndFocus = () => {
    const nColAttr = nodeGeo.getAttribute("aColor") as THREE.BufferAttribute;
    const nAlphaAttr = nodeGeo.getAttribute("aAlpha") as THREE.BufferAttribute;
    const nActAttr = nodeGeo.getAttribute("aActivation") as THREE.BufferAttribute;

    const rColAttr = restGeo.getAttribute("aColor") as THREE.BufferAttribute;
    const rAlphaAttr = restGeo.getAttribute("aAlpha") as THREE.BufferAttribute;
    const rWidthAttr = restGeo.getAttribute("aWidth") as THREE.BufferAttribute;
    const rTierAttr = restGeo.getAttribute("aTier") as THREE.BufferAttribute;

    const pColAttr = pulseGeo.getAttribute("aColor") as THREE.BufferAttribute;
    const pAlphaAttr = pulseGeo.getAttribute("aAlpha") as THREE.BufferAttribute;
    const pWidthAttr = pulseGeo.getAttribute("aWidth") as THREE.BufferAttribute;
    const pPulseAttr = pulseGeo.getAttribute("aPulse") as THREE.BufferAttribute;
    const pSpeedAttr = pulseGeo.getAttribute("aSpeed") as THREE.BufferAttribute;
    const pTierAttr = pulseGeo.getAttribute("aTier") as THREE.BufferAttribute;

    const nCol = nColAttr.array as Float32Array;
    const nAlpha = nAlphaAttr.array as Float32Array;
    const nAct = nActAttr.array as Float32Array;

    const rCol = rColAttr.array as Float32Array;
    const rAlpha = rAlphaAttr.array as Float32Array;
    const rWidth = rWidthAttr.array as Float32Array;
    const rTier = rTierAttr.array as Float32Array;

    const pCol = pColAttr.array as Float32Array;
    const pAlpha = pAlphaAttr.array as Float32Array;
    const pWidth = pWidthAttr.array as Float32Array;
    const pPulse = pPulseAttr.array as Float32Array;
    const pSpeed = pSpeedAttr.array as Float32Array;
    const pTier = pTierAttr.array as Float32Array;

    for (let i = 0; i < nodeCount; i += 1) {
      const m = nodeMetas[i];
      nodeVisible[i] =
        visibleNodeTypes.has(m.node.label) && (showBuiltins || !m.isBuiltin) ? 1 : 0;
    }

    const focusIdx =
      selectedNodeId !== null ? nodeIndexById.get(selectedNodeId) ?? null : null;
    focus = focusIdx !== null && nodeVisible[focusIdx] ? computeFocusSnapshot(focusIdx) : null;

    const liveStagePattern =
      livePulseEnabled && liveStage ? STAGE_DOMAIN_PATTERNS[liveStage] : null;

    const dimNodeAlpha =
      supportsWorldCleave && focus
        ? activePalette.isDark
          ? 0.035
          : 0.05
        : activePalette.isDark
          ? 0.09
          : 0.14;
    const dimEdgeAlpha =
      supportsWorldCleave && focus
        ? activePalette.isDark
          ? 0.008
          : 0.015
        : activePalette.isDark
          ? 0.018
          : 0.036;
    const focusHighlight = activePalette.isDark
      ? new THREE.Color("#6ee7b7")
      : activePalette.primary.clone();

    // Cap simultaneous selected-node ribbons to MAX_SELECTED_RIBBONS sorted by neighbor degree.
    const topDirectEdgeSet = new Set<number>();
    if (focus) {
      const candidates: Array<{ edgeIdx: number; neighborDeg: number }> = [];
      for (const edgeIdx of inAdj[focus.focusIdx] ?? []) {
        const s = edges[edgeIdx].s;
        if (!visibleEdgeTypes.has(edges[edgeIdx].type) || nodeVisible[s] !== 1) continue;
        candidates.push({ edgeIdx, neighborDeg: nodeMetas[s].node.degree });
      }
      for (const edgeIdx of outAdj[focus.focusIdx] ?? []) {
        const t = edges[edgeIdx].t;
        if (!visibleEdgeTypes.has(edges[edgeIdx].type) || nodeVisible[t] !== 1) continue;
        candidates.push({ edgeIdx, neighborDeg: nodeMetas[t].node.degree });
      }
      candidates.sort((a, b) => b.neighborDeg - a.neighborDeg);
      for (let k = 0; k < candidates.length && topDirectEdgeSet.size < MAX_SELECTED_RIBBONS; k += 1) {
        topDirectEdgeSet.add(candidates[k].edgeIdx);
      }
      focus.activeEdgeCount = topDirectEdgeSet.size;
    }
    activeTopDirectEdges = topDirectEdgeSet;

    // Trigger World Cleave dissection/re-merge or City stratified sky-bridges on selection change.
    const nextFocusIdx = focus ? focus.focusIdx : null;
    if (nextFocusIdx !== lastFocusIdx) {
      lastFocusIdx = nextFocusIdx;
      if (concept === "city") {
        if (focus) morphCitySelectedArcs(focus, topDirectEdgeSet);
        else restoreAllBaseRibbons();
      } else {
        configureWorldCleave(focus, topDirectEdgeSet);
      }
    } else if (focus && supportsWorldCleave && cleaveActive) {
      // Ensure newly toggled edge-type filters morph active ribbons immediately.
      morphActiveEdgesFromPositions(topDirectEdgeSet);
    } else if (focus && concept === "city") {
      morphCitySelectedArcs(focus, topDirectEdgeSet);
    }

    if (cityPcbTraces) {
      cityPcbTraces.material.uniforms.uFocusDim.value = focus ? 0.44 : 1.0;
    }
    if (citySkyways) {
      citySkyways.material.uniforms.uFocusDim.value = focus ? 0.16 : 1.0;
    }

    const activeEdgeCount = focus ? focus.activeEdgeCount : 0;
    const selectedDensityAtten = focus
      ? Math.min(1.0, 1.0 / Math.sqrt(Math.max(1, activeEdgeCount / 18)))
      : 1.0;
    pulseMat.uniforms.uSelectedDensityAtten.value = selectedDensityAtten;
    pulseMat.blending =
      (focus && activeEdgeCount > HIGH_DEGREE_NORMAL_BLEND_THRESHOLD) || !activePalette.isDark
        ? THREE.NormalBlending
        : THREE.AdditiveBlending;

    // Prevent City micro-beads from additively stacking into white blobs on selected towers.
    beadMat.blending =
      concept === "city" || !activePalette.isDark
        ? THREE.NormalBlending
        : THREE.AdditiveBlending;

    // Update jewel points & City tower/crown colors.
    const towerTmpCol = new THREE.Color();
    const towerSelectedCol =
      concept === "city"
        ? activePalette.primary.clone().lerp(new THREE.Color(activePalette.isDark ? "#0d9488" : "#047857"), 0.25)
        : focusHighlight;
    const towerDimCol = activePalette.isDark
      ? new THREE.Color("#1f2933")
      : new THREE.Color("#cbd5e1");
    const towerDummy = new THREE.Object3D();

    for (let i = 0; i < nodeCount; i += 1) {
      const visible = nodeVisible[i] === 1;
      const m = nodeMetas[i];
      const matchesStage = !focus && liveStagePattern ? liveStagePattern.test(m.domain) : false;

      if (!visible) {
        nAlpha[i] = 0;
        nAct[i] = 0;
        if (cityTowers) {
          towerDummy.position.set(0, -1000, 0);
          towerDummy.scale.setScalar(0.001);
          towerDummy.updateMatrix();
          cityTowers.setMatrixAt(i, towerDummy.matrix);
        }
        continue;
      }

      if (!focus) {
        if (matchesStage) {
          nCol[i * 3] = activePalette.primary.r;
          nCol[i * 3 + 1] = activePalette.primary.g;
          nCol[i * 3 + 2] = activePalette.primary.b;
          nAlpha[i] = 1.0;
          nAct[i] = 0.72;
          towerTmpCol.copy(activePalette.primary);
        } else {
          nCol[i * 3] = baseNodeColors[i * 3];
          nCol[i * 3 + 1] = baseNodeColors[i * 3 + 1];
          nCol[i * 3 + 2] = baseNodeColors[i * 3 + 2];
          nAlpha[i] = liveStagePattern ? baseNodeAlphas[i] * 0.48 : baseNodeAlphas[i];
          nAct[i] = m.isDomainHub ? 0.25 : 0;
          towerTmpCol.setRGB(baseNodeColors[i * 3], baseNodeColors[i * 3 + 1], baseNodeColors[i * 3 + 2]);
          if (liveStagePattern) towerTmpCol.lerp(towerDimCol, 0.52);
        }
      } else if (i === focus.focusIdx) {
        nCol[i * 3] = focusHighlight.r;
        nCol[i * 3 + 1] = focusHighlight.g;
        nCol[i * 3 + 2] = focusHighlight.b;
        nAlpha[i] = 1.0;
        nAct[i] = concept === "city" ? 0.55 : 1.0;
        towerTmpCol.copy(towerSelectedCol);
      } else if (focus.hop1Mutual.has(i)) {
        nCol[i * 3] = activePalette.mutual.r;
        nCol[i * 3 + 1] = activePalette.mutual.g;
        nCol[i * 3 + 2] = activePalette.mutual.b;
        nAlpha[i] = 1.0;
        nAct[i] = 0.94;
        towerTmpCol.copy(activePalette.mutual);
      } else if (focus.hop1In.has(i)) {
        nCol[i * 3] = activePalette.incoming.r;
        nCol[i * 3 + 1] = activePalette.incoming.g;
        nCol[i * 3 + 2] = activePalette.incoming.b;
        nAlpha[i] = 1.0;
        nAct[i] = 0.9;
        towerTmpCol.copy(activePalette.incoming);
      } else if (focus.hop1Out.has(i)) {
        nCol[i * 3] = activePalette.outgoing.r;
        nCol[i * 3 + 1] = activePalette.outgoing.g;
        nCol[i * 3 + 2] = activePalette.outgoing.b;
        nAlpha[i] = 1.0;
        nAct[i] = 0.9;
        towerTmpCol.copy(activePalette.outgoing);
      } else if (focus.hop2.has(i)) {
        nCol[i * 3] = baseNodeColors[i * 3];
        nCol[i * 3 + 1] = baseNodeColors[i * 3 + 1];
        nCol[i * 3 + 2] = baseNodeColors[i * 3 + 2];
        nAlpha[i] = activePalette.isDark ? 0.36 : 0.44;
        nAct[i] = 0.38;
        towerTmpCol.setRGB(baseNodeColors[i * 3], baseNodeColors[i * 3 + 1], baseNodeColors[i * 3 + 2]).lerp(towerDimCol, 0.36);
      } else {
        nCol[i * 3] = activePalette.borderSubtle.r;
        nCol[i * 3 + 1] = activePalette.borderSubtle.g;
        nCol[i * 3 + 2] = activePalette.borderSubtle.b;
        nAlpha[i] = dimNodeAlpha;
        nAct[i] = 0;
        towerTmpCol.copy(towerDimCol);
      }

      if (cityTowers) {
        const baseH = m.isDomainHub || m.node.degree >= 6 ? m.towerHeight * 0.78 : m.towerHeight;
        towerDummy.position.set(positions[i * 3], 0, positions[i * 3 + 2]);
        towerDummy.scale.set(m.towerWidth, baseH, m.towerWidth);
        towerDummy.rotation.set(0, m.role === "file" ? 0 : Math.PI * 0.25, 0);
        towerDummy.updateMatrix();
        cityTowers.setMatrixAt(i, towerDummy.matrix);
        cityTowers.setColorAt(i, towerTmpCol);
      }
    }

    if (cityTowers) {
      cityTowers.instanceMatrix.needsUpdate = true;
      if (cityTowers.instanceColor) cityTowers.instanceColor.needsUpdate = true;
    }

    if (citySetbacks) {
      citySetbackIndices.forEach((nodeIdx, si) => {
        const m = nodeMetas[nodeIdx];
        if (!nodeVisible[nodeIdx]) {
          towerDummy.position.set(0, -1000, 0);
          towerDummy.scale.setScalar(0.001);
        } else {
          const baseH = m.towerHeight * 0.78;
          const setH = m.towerHeight * 0.22;
          const setW = m.towerWidth * 0.74;
          towerDummy.position.set(positions[nodeIdx * 3], baseH, positions[nodeIdx * 3 + 2]);
          towerDummy.scale.set(setW, setH, setW);
          towerDummy.rotation.set(0, m.role === "file" ? 0 : Math.PI * 0.25, 0);
        }
        towerDummy.updateMatrix();
        citySetbacks!.setMatrixAt(si, towerDummy.matrix);
        if (focus && nodeIdx === focus.focusIdx) {
          towerTmpCol.copy(towerSelectedCol);
        } else if (focus && focus.hop1Mutual.has(nodeIdx)) {
          towerTmpCol.copy(activePalette.mutual);
        } else if (focus && focus.hop1In.has(nodeIdx)) {
          towerTmpCol.copy(activePalette.incoming);
        } else if (focus && focus.hop1Out.has(nodeIdx)) {
          towerTmpCol.copy(activePalette.outgoing);
        } else if (focus) {
          towerTmpCol.copy(towerDimCol);
        } else {
          const base = activePalette.domainColors[m.domainSlot] ?? activePalette.primary;
          towerTmpCol
            .copy(base)
            .lerp(
              new THREE.Color(activePalette.isDark ? "#99f6e4" : "#0f172a"),
              activePalette.isDark ? 0.14 : 0.12
            );
        }
        citySetbacks!.setColorAt(si, towerTmpCol);
      });
      citySetbacks.instanceMatrix.needsUpdate = true;
      if (citySetbacks.instanceColor) citySetbacks.instanceColor.needsUpdate = true;
    }

    if (cityCrowns) {
      cityCrownIndices.forEach((nodeIdx, ci) => {
        const m = nodeMetas[nodeIdx];
        if (!nodeVisible[nodeIdx]) {
          towerDummy.position.set(0, -1000, 0);
          towerDummy.scale.setScalar(0.001);
        } else {
          const hasSetback = m.isDomainHub || m.node.degree >= 6;
          const cw = hasSetback ? m.towerWidth * 0.80 : m.towerWidth * 0.86;
          const ch = m.isDomainHub ? 3.8 : 2.2;
          towerDummy.position.set(positions[nodeIdx * 3], m.towerHeight, positions[nodeIdx * 3 + 2]);
          towerDummy.scale.set(cw, ch, cw);
          towerDummy.rotation.set(0, m.role === "file" ? 0 : Math.PI * 0.25, 0);
        }
        towerDummy.updateMatrix();
        cityCrowns!.setMatrixAt(ci, towerDummy.matrix);
        if (focus && nodeIdx === focus.focusIdx) {
          towerTmpCol.copy(towerSelectedCol);
        } else if (focus && focus.hop1Mutual.has(nodeIdx)) {
          towerTmpCol.copy(activePalette.mutual);
        } else if (focus && focus.hop1In.has(nodeIdx)) {
          towerTmpCol.copy(activePalette.incoming);
        } else if (focus && focus.hop1Out.has(nodeIdx)) {
          towerTmpCol.copy(activePalette.outgoing);
        } else if (focus) {
          towerTmpCol.copy(towerDimCol);
        } else {
          const base = activePalette.domainColors[m.domainSlot] ?? activePalette.primary;
          towerTmpCol.copy(base).lerp(new THREE.Color("#99f6e4"), activePalette.isDark ? 0.28 : 0.04);
        }
        cityCrowns!.setColorAt(ci, towerTmpCol);
      });
      cityCrowns.instanceMatrix.needsUpdate = true;
      if (cityCrowns.instanceColor) cityCrowns.instanceColor.needsUpdate = true;
    }

    if (cityBeaconRing) {
      const markerIdx = focus ? focus.focusIdx : hoveredNodeIdx;
      if (markerIdx !== null && nodeVisible[markerIdx]) {
        const m = nodeMetas[markerIdx];
        cityBeaconRing.position.set(positions[markerIdx * 3], 0.55, positions[markerIdx * 3 + 2]);
        cityBeaconRing.scale.setScalar(m.towerWidth * 0.92);
        cityBeaconRing.material.color.copy(focus ? activePalette.primary : activePalette.incoming);
        cityBeaconRing.visible = true;
      } else {
        cityBeaconRing.visible = false;
      }
      updateCitySelectionCollars(markerIdx);
    }

    // Update ribbons.
    for (let i = 0; i < edgeCount; i += 1) {
      const e = edges[i];
      const vStart = edgeVertOffsets[i];
      const vEnd = vStart + edgeVertCounts[i];

      const edgeAllowed =
        visibleEdgeTypes.has(e.type) &&
        nodeVisible[e.s] === 1 &&
        nodeVisible[e.t] === 1;

      if (!edgeAllowed) {
        for (let v = vStart; v < vEnd; v += 1) {
          rAlpha[v] = 0;
          pAlpha[v] = 0;
          pPulse[v] = 0;
        }
        continue;
      }

      if (!focus) {
        const stageHit =
          liveStagePattern &&
          (liveStagePattern.test(nodeMetas[e.s].domain) ||
            liveStagePattern.test(nodeMetas[e.t].domain));
        for (let v = vStart; v < vEnd; v += 1) {
          rCol[v * 3] = baseRestColors[v * 3];
          rCol[v * 3 + 1] = baseRestColors[v * 3 + 1];
          rCol[v * 3 + 2] = baseRestColors[v * 3 + 2];
          rAlpha[v] = baseRestAlphas[v];
          rWidth[v] = baseRestWidths[v];
          rTier[v] = baseRestTiers[v];

          if (stageHit) {
            pCol[v * 3] = activePalette.primary.r;
            pCol[v * 3 + 1] = activePalette.primary.g;
            pCol[v * 3 + 2] = activePalette.primary.b;
            pAlpha[v] = activePalette.isDark ? 0.18 : 0.28;
            pWidth[v] = basePulseWidths[v] * 1.15;
            pPulse[v] = 0.78;
            pSpeed[v] = 0.42;
            pTier[v] = 0.0;
          } else {
            pCol[v * 3] = basePulseColors[v * 3];
            pCol[v * 3 + 1] = basePulseColors[v * 3 + 1];
            pCol[v * 3 + 2] = basePulseColors[v * 3 + 2];
            pAlpha[v] = basePulseAlphas[v];
            pWidth[v] = basePulseWidths[v];
            pPulse[v] = basePulseIntensity[v];
            pSpeed[v] = basePulseSpeed[v];
            pTier[v] = basePulseTiers[v];
          }
        }
      } else {
        const isDirectEdge = topDirectEdgeSet.has(i);
        const isDirectMutual =
          isDirectEdge &&
          ((e.s === focus.focusIdx && focus.hop1Mutual.has(e.t)) ||
            (e.t === focus.focusIdx && focus.hop1Mutual.has(e.s)));
        const isDirectIn = isDirectEdge && !isDirectMutual && e.t === focus.focusIdx;
        const isDirectOut = isDirectEdge && !isDirectMutual && e.s === focus.focusIdx;
        const isHop2Bridge =
          !isDirectEdge &&
          e.s !== focus.focusIdx &&
          e.t !== focus.focusIdx &&
          (focus.hop1In.has(e.s) ||
            focus.hop1Out.has(e.s) ||
            focus.hop1Mutual.has(e.s) ||
            focus.hop1In.has(e.t) ||
            focus.hop1Out.has(e.t) ||
            focus.hop1Mutual.has(e.t));

        if (isDirectMutual || isDirectIn || isDirectOut) {
          const col = isDirectMutual
            ? activePalette.mutual
            : isDirectIn
              ? activePalette.incoming
              : activePalette.outgoing;
          for (let v = vStart; v < vEnd; v += 1) {
            rAlpha[v] = 0;
            pCol[v * 3] = col.r;
            pCol[v * 3 + 1] = col.g;
            pCol[v * 3 + 2] = col.b;
            pAlpha[v] = activePalette.isDark ? 0.56 : 0.80;
            pWidth[v] = Math.max(2.1, basePulseWidths[v] * 1.5);
            pPulse[v] = 1.0;
            pSpeed[v] = isDirectOut ? 0.54 : 0.48;
            pTier[v] = -1.0;
          }
        } else if (isHop2Bridge) {
          for (let v = vStart; v < vEnd; v += 1) {
            rCol[v * 3] = baseRestColors[v * 3];
            rCol[v * 3 + 1] = baseRestColors[v * 3 + 1];
            rCol[v * 3 + 2] = baseRestColors[v * 3 + 2];
            rAlpha[v] = activePalette.isDark ? 0.14 : 0.22;
            rWidth[v] = baseRestWidths[v];
            rTier[v] = 0.0;
            pAlpha[v] = 0;
            pPulse[v] = 0.22;
            pSpeed[v] = 0.24;
            pTier[v] = 0.0;
          }
        } else {
          for (let v = vStart; v < vEnd; v += 1) {
            rAlpha[v] = dimEdgeAlpha;
            rTier[v] = 0.0;
            pAlpha[v] = 0;
            pPulse[v] = 0;
          }
        }
      }
    }

    nColAttr.needsUpdate = true;
    nAlphaAttr.needsUpdate = true;
    nActAttr.needsUpdate = true;
    rColAttr.needsUpdate = true;
    rAlphaAttr.needsUpdate = true;
    rWidthAttr.needsUpdate = true;
    rTierAttr.needsUpdate = true;
    pColAttr.needsUpdate = true;
    pAlphaAttr.needsUpdate = true;
    pWidthAttr.needsUpdate = true;
    pPulseAttr.needsUpdate = true;
    pSpeedAttr.needsUpdate = true;
    pTierAttr.needsUpdate = true;
    nodeMat.uniforms.uFocusActive.value = focus ? 1 : 0;

    // Refresh pool of animated pulse-bead edge indices.
    activeBeadEdges = [];
    if (focus) {
      for (const idx of topDirectEdgeSet) {
        if (activeBeadEdges.length >= MAX_PULSE_BEADS) break;
        activeBeadEdges.push(idx);
      }
    } else {
      for (let i = 0; i < edgeOrder.length && activeBeadEdges.length < MAX_PULSE_BEADS; i += 1) {
        const edgeIdx = edgeOrder[i];
        const e = edges[edgeIdx];
        if (!visibleEdgeTypes.has(e.type) || nodeVisible[e.s] !== 1 || nodeVisible[e.t] !== 1) continue;
        activeBeadEdges.push(edgeIdx);
      }
    }
  };

  // Run initial filter & focus setup.
  applyFiltersAndFocus();

  // -------------------------------------------------------------------------
  // Camera Presets per Concept
  // -------------------------------------------------------------------------

  const getCameraPreset = (preset: CameraPreset): SceneCameraPresetView => {
    const minDistance = concept === "city" ? 24 : 14;
    const maxDistance = Math.max(300, boundingRadius * 2.55);
    if (concept === "city") {
      // Dramatic 34-degree elevated 3/4 panoramic framing for the 16:9 widescreen metropolis.
      const wideDistX = cityHalfX / 0.68;
      const wideHoriz = Math.max(wideDistX * 0.88, cityHalfZ * 1.48, 220);
      if (preset === "tunnel") {
        // Low-altitude central downtown avenue fly-through beneath the arching sky-bridges.
        return {
          position: new THREE.Vector3(0, Math.min(34, Math.max(20, cityMaxTowerH * 0.24)), cityHalfZ * 0.84),
          target: new THREE.Vector3(0, Math.min(24, Math.max(14, cityMaxTowerH * 0.16)), -cityHalfZ * 0.42),
          minDistance,
          maxDistance,
        };
      }
      if (preset === "orbit") {
        const orbitR = Math.max(cityHalfX * 0.96, cityHalfZ * 1.38, 200);
        return {
          position: new THREE.Vector3(orbitR * 0.62, orbitR * 0.56, orbitR * 0.88),
          target: new THREE.Vector3(0, cityMaxTowerH * 0.14, 0),
          minDistance,
          maxDistance,
        };
      }
      return {
        position: new THREE.Vector3(wideHoriz * 0.34, wideHoriz * 0.6745, wideHoriz * 0.96),
        target: new THREE.Vector3(0, cityMaxTowerH * 0.12, 0),
        minDistance,
        maxDistance,
      };
    }

    if (concept === "strata") {
      if (preset === "tunnel") {
        return {
          position: new THREE.Vector3(boundingRadius * 0.24, 54, boundingRadius * 0.72),
          target: new THREE.Vector3(0, 0, 0),
          minDistance,
          maxDistance,
        };
      }
      if (preset === "orbit") {
        return {
          position: new THREE.Vector3(boundingRadius * 0.80, boundingRadius * 0.36, boundingRadius * 1.05),
          target: new THREE.Vector3(0, 14, 0),
          minDistance,
          maxDistance,
        };
      }
      // Dramatic 3/4 isometric-like elevation showcasing all 3 pyramidal floors & spacing.
      return {
        position: new THREE.Vector3(boundingRadius * 0.92, boundingRadius * 0.48, boundingRadius * 1.18),
        target: new THREE.Vector3(0, 16, 0),
        minDistance,
        maxDistance,
      };
    }

    // Constellation (16:9 panoramic elliptical galaxy presets).
    const galWideZ = Math.max(galaxyExtentX / 0.69, galaxyExtentZ * 1.28, galaxyExtentY * 2.2, 240);
    if (preset === "tunnel") {
      // Dramatic low-angle fly-through inside the outer arm looking straight through the Core.
      return {
        position: new THREE.Vector3(galaxyExtentX * 0.66, -galaxyExtentY * 0.08, galaxyExtentZ * 0.30),
        target: new THREE.Vector3(-galaxyExtentX * 0.22, galaxyExtentY * 0.05, -galaxyExtentZ * 0.08),
        minDistance,
        maxDistance,
      };
    }
    if (preset === "orbit") {
      return {
        position: new THREE.Vector3(galaxyExtentX * 0.32, Math.max(galaxyExtentY * 0.82, galWideZ * 0.26), galWideZ * 0.90),
        target: new THREE.Vector3(0, 0, 0),
        minDistance,
        maxDistance,
      };
    }
    return {
      position: new THREE.Vector3(galaxyExtentX * 0.14, Math.max(galaxyExtentY * 0.72, galWideZ * 0.24), galWideZ * 1.02),
      target: new THREE.Vector3(0, 0, 0),
      minDistance,
      maxDistance,
    };
  };

  const defaultCamera = getCameraPreset("orbit");

  // -------------------------------------------------------------------------
  // Reusable scratch math objects for 60fps zero-GC update & picking
  // -------------------------------------------------------------------------

  const tmpDummy = new THREE.Object3D();
  const tmpPos = new THREE.Vector3();
  const tmpNext = new THREE.Vector3();
  const tmpDir = new THREE.Vector3();
  const tmpColor = new THREE.Color();
  const tmpWhite = new THREE.Color("#f0fffb");
  const projVec = new THREE.Vector3();
  const pointerNdc = new THREE.Vector2();
  const nearScores: Array<{ idx: number; dSq: number }> = [];
  const nearNodeSet = new Set<number>();

  let localWaveStartMs = 0;

  const pickNodeIdx = (
    clientX: number,
    clientY: number,
    rect: DOMRect,
    camera: THREE.PerspectiveCamera,
    raycaster: THREE.Raycaster
  ): number => {
    const px = clientX - rect.left;
    const py = clientY - rect.top;

    // In City mode, raycast against real 3D tower geometry first.
    if (concept === "city" && cityTowers) {
      pointerNdc.x = (px / rect.width) * 2 - 1;
      pointerNdc.y = -(py / rect.height) * 2 + 1;
      raycaster.setFromCamera(pointerNdc, camera);
      const hits = raycaster.intersectObject(cityTowers, false);
      if (hits.length > 0 && hits[0].instanceId !== undefined) {
        const idx = hits[0].instanceId;
        if (idx >= 0 && idx < nodeCount && nodeVisible[idx]) return idx;
      }
    }

    // Screen-space picking fallback with depth tie-breaking.
    let bestIdx = -1;
    let bestDistSq = 22 * 22;
    let bestZ = Infinity;
    for (let i = 0; i < nodeCount; i += 1) {
      if (!nodeVisible[i]) continue;
      projVec.set(positions[i * 3], positions[i * 3 + 1], positions[i * 3 + 2]);
      projVec.project(camera);
      if (projVec.z < -1 || projVec.z > 1) continue;
      const sx = (projVec.x * 0.5 + 0.5) * rect.width;
      const sy = (-projVec.y * 0.5 + 0.5) * rect.height;
      const distSq = (sx - px) * (sx - px) + (sy - py) * (sy - py);
      if (distSq < bestDistSq || (Math.abs(distSq - bestDistSq) < 16 && projVec.z < bestZ)) {
        bestDistSq = distSq;
        bestZ = projVec.z;
        bestIdx = i;
      }
    }
    return bestIdx;
  };

  // -------------------------------------------------------------------------
  // SceneController Implementation
  // -------------------------------------------------------------------------

  const update = (_dt: number, elapsed: number, state: SceneRuntimeState): void => {
    const camDist = state.camDist;
    const R = boundingRadius;

    // Step World Cleave position & active ribbon morph tween smoothly at 60fps.
    if (cleaveAnimating && supportsWorldCleave) {
      const rawT = Math.min(1, Math.max(0, (state.nowMs - cleaveStartMs) / Math.max(1, cleaveDurationMs)));
      const eased = 1 - Math.pow(1 - rawT, 3);
      for (let i = 0; i < nodeCount * 3; i += 1) {
        positions[i] =
          cleaveFromPositions[i] + (cleaveTargetPositions[i] - cleaveFromPositions[i]) * eased;
      }
      (nodeGeo.getAttribute("position") as THREE.BufferAttribute).needsUpdate = true;
      if (focus) {
        morphActiveEdgesFromPositions(activeTopDirectEdges);
      }
      if (rawT >= 1) {
        cleaveAnimating = false;
        if (!focus) {
          positions.set(restPositions);
          (nodeGeo.getAttribute("position") as THREE.BufferAttribute).needsUpdate = true;
          restoreAllBaseRibbons();
          cleaveActive = false;
        }
      }
    }

    // Calibrated Heartbeat Core rhythm reflecting selected node capacity (no white bloom glare).
    if (focus && focusCoreGroup.visible) {
      focusCoreGroup.lookAt(state.camera.position);
      const deg = nodeMetas[focus.focusIdx].node.degree;
      const beatHz = 0.85 + Math.min(0.65, Math.log2(deg + 1) * 0.09);
      const phase = (elapsed * beatHz) % 1;
      const lub = Math.exp(-Math.pow((phase - 0.14) * 14, 2));
      const dub = Math.exp(-Math.pow((phase - 0.30) * 16, 2)) * 0.65;
      const beat = Math.min(1, lub + dub);
      hbInnerRing.scale.setScalar(1.0 + beat * 0.18);
      hbOuterRing.scale.setScalar(1.0 + beat * 0.32 + phase * 0.08);
      (hbInnerRing.material as THREE.MeshBasicMaterial).opacity =
        (activePalette.isDark ? 0.48 : 0.62) + beat * 0.24;
      (hbOuterRing.material as THREE.MeshBasicMaterial).opacity =
        (activePalette.isDark ? 0.16 : 0.22) + (1 - phase) * 0.22;
    }

    const macroFade =
      concept === "constellation" && !focus
        ? Math.max(0, Math.min(1, (camDist - 1.02 * R) / (0.36 * R)))
        : 0;
    const moduleFade = 1 - macroFade;

    nodeMat.uniforms.uTime.value = elapsed;
    nodeMat.uniforms.uModuleFade.value = moduleFade;
    nodeMat.uniforms.uPixelRatio.value = Math.min(state.pixelRatio || activePixelRatio, 2);

    restMat.uniforms.uModuleFade.value = moduleFade;
    restMat.uniforms.uViewportHeight.value = Math.max(1, state.viewportHeight);
    pulseMat.uniforms.uTime.value = elapsed;
    pulseMat.uniforms.uViewportHeight.value = Math.max(1, state.viewportHeight);

    const cascadeStart = Math.max(state.cascadeStartMs, localWaveStartMs);
    const cascadeProgress = Math.min(1, Math.max(0, (state.nowMs - cascadeStart) / 480));
    nodeMat.uniforms.uCascade.value =
      focus || (state.livePulseEnabled && state.liveStage) || state.nowMs - localWaveStartMs < 1400
        ? cascadeProgress
        : 0;

    if (macroEnvelopes && macroHalos && macroTrunks) {
      macroTrunks.material.uniforms.uTime.value = elapsed;
      macroTrunks.material.uniforms.uMacroFade.value = macroFade;
      macroTrunks.material.uniforms.uViewportHeight.value = Math.max(1, state.viewportHeight);
      macroHalos.material.uniforms.uMacroFade.value = macroFade;
      macroHalos.material.uniforms.uPixelRatio.value = Math.min(state.pixelRatio || activePixelRatio, 2);
      macroEnvelopes.material.opacity = macroFade * (activePalette.isDark ? 0.44 : 0.56);
      macroEnvelopes.visible = macroFade > 0.01;
      macroHalos.visible = macroFade > 0.01;
      macroTrunks.visible = macroFade > 0.01;
    }

    // Update City PCB ground bus, backbone skyways, and beacon ring.
    if (cityPcbTraces) {
      cityPcbTraces.material.uniforms.uTime.value = elapsed;
    }
    if (citySkyways) {
      citySkyways.material.uniforms.uTime.value = elapsed;
      citySkyways.material.uniforms.uViewportHeight.value = Math.max(1, state.viewportHeight);
    }
    if (cityBeaconRing && cityBeaconRing.visible) {
      const markerIdx = focus ? focus.focusIdx : hoveredNodeIdx;
      if (markerIdx !== null && nodeVisible[markerIdx]) {
        const pulse = 1.0 + Math.sin(elapsed * 3.2) * 0.08;
        cityBeaconRing.scale.setScalar(nodeMetas[markerIdx].towerWidth * 0.92 * pulse);
      }
    }

    // Deep-zoom 3D architectural glyphs (plus permanent apex crowns for pyramidal Strata floors).
    const strataApexWide = concept === "strata" && !focus && camDist >= GLYPH_ACTIVE_RATIO * R;
    const glyphReveal =
      concept === "city"
        ? 0
        : focus || strataApexWide
          ? 1
          : 1 - smoothstep(GLYPH_REVEAL_NEAR_RATIO * R, GLYPH_REVEAL_FAR_RATIO * R, camDist);
    const shouldShowGlyphs =
      concept !== "city" &&
      (strataApexWide || camDist < GLYPH_ACTIVE_RATIO * R || focus !== null) &&
      glyphReveal > 0.01;

    nearNodeSet.clear();
    if (shouldShowGlyphs) {
      nearScores.length = 0;
      const tx = state.controlsTarget.x;
      const ty = state.controlsTarget.y;
      const tz = state.controlsTarget.z;
      const maxSearchSq = focus ? Infinity : R * R * 0.42;
      const renderedMaxSq = focus ? (focus.cleaveRadius + 40) * (focus.cleaveRadius + 40) : Infinity;

      for (let i = 0; i < nodeCount; i += 1) {
        if (!nodeVisible[i]) continue;
        if (focus) {
          if (i === focus.focusIdx) {
            nearScores.push({ idx: i, dSq: -1 });
            continue;
          }
          if (
            activeTopDirectEdges.size > 0 &&
            (focus.hop1Mutual.has(i) || focus.hop1In.has(i) || focus.hop1Out.has(i))
          ) {
            const distFromCoreSq =
              (positions[i * 3] - focusOrigin.x) ** 2 +
              (positions[i * 3 + 1] - focusOrigin.y) ** 2 +
              (positions[i * 3 + 2] - focusOrigin.z) ** 2;
            if (distFromCoreSq <= renderedMaxSq) {
              nearScores.push({ idx: i, dSq: Math.min(9000, distFromCoreSq * 0.01) - nodeMetas[i].node.degree * 0.2 });
            }
            continue;
          }
          continue;
        }
        if (strataApexWide) {
          if (nodeMetas[i].isPyramidApex) {
            nearScores.push({ idx: i, dSq: -nodeMetas[i].node.degree });
          }
          continue;
        }
        const dx = positions[i * 3] - tx;
        const dy = positions[i * 3 + 1] - ty;
        const dz = positions[i * 3 + 2] - tz;
        const dSq = dx * dx + dy * dy + dz * dz;
        if (dSq <= maxSearchSq) {
          nearScores.push({ idx: i, dSq });
        }
      }
      nearScores.sort((a, b) => a.dSq - b.dSq);
      const countLimit = Math.min(MAX_GLYPH_INSTANCES, nearScores.length);

      let fCount = 0;
      let cCount = 0;
      let fnCount = 0;
      const baseScale = focus ? 1.0 : 0.35 + 0.65 * Math.min(1, glyphReveal);

      for (let k = 0; k < countLimit; k += 1) {
        const idx = nearScores[k].idx;
        nearNodeSet.add(idx);
        const m = nodeMetas[idx];
        const isFocusNode = focus?.focusIdx === idx;
        const degScale = Math.min(4.6, 1.85 + Math.log2(m.node.degree + 1) * 0.42);
        const s = degScale * baseScale * (isFocusNode ? 1.38 : 1.0);

        tmpDummy.position.set(positions[idx * 3], positions[idx * 3 + 1], positions[idx * 3 + 2]);
        tmpDummy.scale.setScalar(s);

        if (isFocusNode) {
          tmpColor.copy(activePalette.isDark ? tmpWhite : activePalette.primary);
        } else if (focus?.hop1Mutual.has(idx)) {
          tmpColor.copy(activePalette.mutual);
        } else if (focus?.hop1In.has(idx)) {
          tmpColor.copy(activePalette.incoming);
        } else if (focus?.hop1Out.has(idx)) {
          tmpColor.copy(activePalette.outgoing);
        } else {
          tmpColor.copy(activePalette.domainColors[m.domainSlot] ?? activePalette.primary);
          if (!activePalette.isDark) tmpColor.multiplyScalar(0.94);
        }

        if (m.role === "file" && fCount < MAX_GLYPH_INSTANCES) {
          tmpDummy.rotation.set(elapsed * 0.16 + idx * 0.1, elapsed * 0.28 + idx * 0.3, 0);
          tmpDummy.updateMatrix();
          fileGlyphs.setMatrixAt(fCount, tmpDummy.matrix);
          fileGlyphs.setColorAt(fCount, tmpColor);
          fCount += 1;
        } else if (m.role === "class" && cCount < MAX_GLYPH_INSTANCES) {
          tmpDummy.rotation.set(Math.sin(elapsed * 0.3 + idx) * 0.18, elapsed * 0.36 + idx * 0.5, 0);
          tmpDummy.updateMatrix();
          classGlyphs.setMatrixAt(cCount, tmpDummy.matrix);
          classGlyphs.setColorAt(cCount, tmpColor);
          cCount += 1;
        } else if (fnCount < MAX_GLYPH_INSTANCES) {
          tmpDummy.rotation.set(0, elapsed * 0.22 + idx, 0);
          tmpDummy.updateMatrix();
          fnGlyphs.setMatrixAt(fnCount, tmpDummy.matrix);
          fnGlyphs.setColorAt(fnCount, tmpColor);
          fnCount += 1;
        }
      }

      fileGlyphs.count = fCount;
      classGlyphs.count = cCount;
      fnGlyphs.count = fnCount;
      fileGlyphs.instanceMatrix.needsUpdate = true;
      classGlyphs.instanceMatrix.needsUpdate = true;
      fnGlyphs.instanceMatrix.needsUpdate = true;
      if (fileGlyphs.instanceColor) fileGlyphs.instanceColor.needsUpdate = true;
      if (classGlyphs.instanceColor) classGlyphs.instanceColor.needsUpdate = true;
      if (fnGlyphs.instanceColor) fnGlyphs.instanceColor.needsUpdate = true;
    } else {
      fileGlyphs.count = 0;
      classGlyphs.count = 0;
      fnGlyphs.count = 0;
    }

    // Animated directional pulse beads gliding caller -> callee along close-range / active edges.
    const showBeads =
      focus !== null ||
      (concept === "city" && camDist < R * 1.15) ||
      (concept === "strata" && camDist < R * 1.15) ||
      camDist < GLYPH_ACTIVE_RATIO * R;

    if (showBeads && activeBeadEdges.length > 0) {
      let bCount = 0;
      const isCity = concept === "city";
      const cityDistClamp = isCity
        ? Math.min(1.0, Math.max(0.32, camDist / Math.max(1, R * 0.58)))
        : 1.0;
      const beadBaseR = isCity
        ? 0.62 * cityDistClamp
        : concept === "strata"
          ? 1.35
          : 0.95;

      for (let i = 0; i < activeBeadEdges.length && bCount < MAX_PULSE_BEADS; i += 1) {
        const edgeIdx = activeBeadEdges[i];
        const e = edges[edgeIdx];
        if (!focus && nearNodeSet.size > 0 && !nearNodeSet.has(e.s) && !nearNodeSet.has(e.t)) {
          continue;
        }
        if (isCity && !focus && !e.isBackbone) {
          continue;
        }
        const t = (elapsed * e.speed * (focus ? 1.45 : 0.92) + e.phase) % 1;
        const tNext = Math.min(0.999, t + 0.03);
        if (e.segs === 1) {
          tmpPos.lerpVectors(e.p0, e.p2, t);
          tmpDir.subVectors(e.p2, e.p0).normalize();
        } else {
          evalQuadBezier(e.p0, e.ctrl, e.p2, t, tmpPos);
          evalQuadBezier(e.p0, e.ctrl, e.p2, tNext, tmpNext);
          tmpDir.subVectors(tmpNext, tmpPos).normalize();
        }

        tmpDummy.position.copy(tmpPos);
        tmpDummy.lookAt(tmpPos.x + tmpDir.x, tmpPos.y + tmpDir.y, tmpPos.z + tmpDir.z);
        if (isCity) {
          const r = Math.min(0.84, Math.max(0.34, beadBaseR * (focus ? 1.08 : 0.90)));
          // Sleek fiber-optic dart proportions (prevents giant white eggs on close zoom).
          tmpDummy.scale.set(r * 0.72, r * 0.62, r * 2.15);
        } else {
          const r = beadBaseR * (focus ? 1.18 : 0.92);
          tmpDummy.scale.set(r, r, r * 2.25);
        }
        tmpDummy.updateMatrix();
        pulseBeads.setMatrixAt(bCount, tmpDummy.matrix);

        if (focus && activeTopDirectEdges.has(edgeIdx)) {
          const isMutual =
            (e.s === focus.focusIdx && focus.hop1Mutual.has(e.t)) ||
            (e.t === focus.focusIdx && focus.hop1Mutual.has(e.s));
          tmpColor.copy(
            isMutual
              ? activePalette.mutual
              : e.t === focus.focusIdx
                ? activePalette.incoming
                : activePalette.outgoing
          );
        } else {
          tmpColor.copy(activePalette.domainColors[nodeMetas[e.s].domainSlot] ?? activePalette.primary);
        }
        if (activePalette.isDark) tmpColor.lerp(tmpWhite, isCity ? 0.14 : 0.38);
        pulseBeads.setColorAt(bCount, tmpColor);
        bCount += 1;
      }

      pulseBeads.count = bCount;
      pulseBeads.instanceMatrix.needsUpdate = true;
      if (pulseBeads.instanceColor) pulseBeads.instanceColor.needsUpdate = true;
    } else {
      pulseBeads.count = 0;
    }
  };

  const applyTheme = (palette: ThemePalette): void => {
    activePalette = palette;
    updateStudioLights(lights, palette);

    nodeMat.uniforms.uIsDark.value = palette.isDark ? 1 : 0;
    nodeMat.uniforms.uFogColor.value.copy(palette.backdrop);
    nodeMat.uniforms.uFogDensity.value = palette.isDark && concept === "constellation" ? 0.00055 : 0.0;
    nodeMat.blending = palette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending;

    restMat.uniforms.uIsDark.value = palette.isDark ? 1 : 0;
    restMat.uniforms.uFogColor.value.copy(palette.backdrop);
    restMat.uniforms.uFogDensity.value = palette.isDark && concept === "constellation" ? 0.00055 : 0.0;

    pulseMat.uniforms.uIsDark.value = palette.isDark ? 1 : 0;
    const highDegFocus =
      focus !== null && focus.activeEdgeCount > HIGH_DEGREE_NORMAL_BLEND_THRESHOLD;
    pulseMat.blending =
      highDegFocus || !palette.isDark ? THREE.NormalBlending : THREE.AdditiveBlending;

    for (const mesh of [fileGlyphs, classGlyphs, fnGlyphs]) {
      const mat = mesh.material as THREE.MeshPhysicalMaterial;
      mat.roughness = palette.isDark ? 0.24 : 0.28;
      mat.metalness = palette.isDark ? 0.30 : 0.16;
    }
    beadMat.opacity = palette.isDark ? 0.92 : 0.98;
    beadMat.blending = palette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending;

    // Recompute base node and resting ribbon ink colors for the new theme.
    for (let i = 0; i < nodeCount; i += 1) {
      const m = nodeMetas[i];
      const c = palette.domainColors[m.domainSlot] ?? palette.primary;
      baseNodeColors[i * 3] = c.r;
      baseNodeColors[i * 3 + 1] = c.g;
      baseNodeColors[i * 3 + 2] = c.b;
      baseNodeAlphas[i] = m.isDomainHub ? 1.0 : palette.isDark ? 0.88 : 0.96;
    }

    const tmpEdgeCol = new THREE.Color();
    for (let i = 0; i < edgeCount; i += 1) {
      const e = edges[i];
      const srcColor = palette.domainColors[nodeMetas[e.s].domainSlot] ?? palette.primary;
      getRestingEdgeColor(palette, srcColor, e.isBackbone, tmpEdgeCol);
      const maxDeg = Math.max(1, nodeMetas[e.s].node.degree, nodeMetas[e.t].node.degree);
      const alphaVal =
        concept === "city"
          ? palette.isDark
            ? e.isBackbone
              ? 0.06
              : 0.0
            : e.isBackbone
              ? 0.09
              : 0.0
          : getRestingEdgeAlpha(palette, e.isBackbone, maxDeg, e.isCrossLayer);
      const vStart = edgeVertOffsets[i];
      const vEnd = vStart + edgeVertCounts[i];
      for (let v = vStart; v < vEnd; v += 1) {
        baseRestColors[v * 3] = tmpEdgeCol.r;
        baseRestColors[v * 3 + 1] = tmpEdgeCol.g;
        baseRestColors[v * 3 + 2] = tmpEdgeCol.b;
        baseRestAlphas[v] = alphaVal;
        basePulseColors[v * 3] = srcColor.r;
        basePulseColors[v * 3 + 1] = srcColor.g;
        basePulseColors[v * 3 + 2] = srcColor.b;
      }
    }

    if (macroEnvelopes) {
      const envColAttr = macroEnvelopes.geometry.getAttribute("color") as THREE.BufferAttribute;
      const envArr = envColAttr.array as Float32Array;
      const ringVerts = 36 * 2 * 2;
      const displayed = recomputedDomains.slice(0, 20);
      displayed.forEach((d, di) => {
        const col = palette.domainColors[getDomainColorSlot(d.domain)] ?? palette.primary;
        for (let k = 0; k < ringVerts; k += 1) {
          const o = (di * ringVerts + k) * 3;
          envArr[o] = col.r;
          envArr[o + 1] = col.g;
          envArr[o + 2] = col.b;
        }
      });
      envColAttr.needsUpdate = true;
    }
    if (macroHalos && macroTrunks) {
      macroHalos.material.uniforms.uIsDark.value = palette.isDark ? 1 : 0;
      macroTrunks.material.uniforms.uIsDark.value = palette.isDark ? 1 : 0;
    }

    if (cityGroundGrid) {
      cityGroundGrid.material.color.setHex(palette.isDark ? 0x1e293b : 0xcbd5e1);
      cityGroundGrid.material.opacity = palette.isDark ? 0.52 : 0.72;
    }
    if (cityPlinths) {
      const pDowntown = new THREE.Color(palette.isDark ? "#131e24" : "#e2ecef");
      const pSat = new THREE.Color(palette.isDark ? "#0f171c" : "#edf2f4");
      for (let di = 0; di < districts.length; di += 1) {
        cityPlinths.setColorAt(di, districts[di].isDowntown ? pDowntown : pSat);
      }
      if (cityPlinths.instanceColor) cityPlinths.instanceColor.needsUpdate = true;
    }
    if (cityGatewayPads && cityGatewayPylons) {
      const padCol = new THREE.Color(palette.isDark ? "#17252b" : "#cbd5e1");
      districts.forEach((d, di) => {
        cityGatewayPads!.setColorAt(di, padCol);
        cityGatewayPylons!.setColorAt(di, palette.domainColors[d.domainSlot] ?? palette.primary);
      });
      if (cityGatewayPads.instanceColor) cityGatewayPads.instanceColor.needsUpdate = true;
      if (cityGatewayPylons.instanceColor) cityGatewayPylons.instanceColor.needsUpdate = true;
    }
    if (cityPcbTraces) {
      const pcbPalette = getCityPcbPalette(palette);
      cityPcbTraces.material.uniforms.uIsDark.value = palette.isDark ? 1 : 0;
      cityPcbTraces.material.uniforms.uPulseColor.value.copy(pcbPalette.pulse);
      const colAttr = cityPcbTraces.geometry.getAttribute("aColor") as THREE.BufferAttribute;
      const arr = colAttr.array as Float32Array;
      let vCur = 0;
      const tmpC = new THREE.Color();
      for (let i = 0; i < cityPcbColorMeta.length; i += 1) {
        const meta = cityPcbColorMeta[i];
        if (meta.isRing) {
          tmpC.copy(i === 0 ? pcbPalette.tracePrimary : pcbPalette.traceSecondary);
        } else {
          const dc = palette.domainColors[meta.domainSlot] ?? pcbPalette.tracePrimary;
          tmpC.copy(pcbPalette.traceSecondary).lerp(dc, palette.isDark ? 0.50 : 0.40);
        }
        for (let k = 0; k < meta.vertCount; k += 1) {
          const o = (vCur + k) * 3;
          arr[o] = tmpC.r;
          arr[o + 1] = tmpC.g;
          arr[o + 2] = tmpC.b;
        }
        vCur += meta.vertCount;
      }
      colAttr.needsUpdate = true;
    }
    if (citySkyways) {
      const pcbPalette = getCityPcbPalette(palette);
      const districtByName = new Map(districts.map((d) => [d.domain, d]));
      citySkyways.material.uniforms.uIsDark.value = palette.isDark ? 1 : 0;
      const colAttr = citySkyways.geometry.getAttribute("aColor") as THREE.BufferAttribute;
      const arr = colAttr.array as Float32Array;
      const vertsPerSkyway = 13 * 2;
      citySkywayPairs.forEach((pair, si) => {
        const da = districtByName.get(pair.a);
        const slot = da?.domainSlot ?? 0;
        const c = (palette.domainColors[slot] ?? pcbPalette.skywayTint)
          .clone()
          .lerp(pcbPalette.skywayTint, 0.35);
        for (let k = 0; k < vertsPerSkyway; k += 1) {
          const o = (si * vertsPerSkyway + k) * 3;
          arr[o] = c.r;
          arr[o + 1] = c.g;
          arr[o + 2] = c.b;
        }
      });
      colAttr.needsUpdate = true;
    }
    if (cityFrames) {
      const fColAttr = cityFrames.geometry.getAttribute("color") as THREE.BufferAttribute;
      const fArr = fColAttr.array as Float32Array;
      districts.forEach((d, di) => {
        const dc = palette.domainColors[d.domainSlot] ?? palette.primary;
        for (let k = 0; k < 8; k += 1) {
          const o = (di * 8 + k) * 3;
          fArr[o] = dc.r;
          fArr[o + 1] = dc.g;
          fArr[o + 2] = dc.b;
        }
      });
      fColAttr.needsUpdate = true;
      cityFrames.material.opacity = palette.isDark ? 0.80 : 0.88;
    }
    if (citySelectionCollars) {
      citySelectionCollars.material.color.copy(palette.primary);
    }
    for (const disc of cityDiscs) {
      const slot = Number(disc.userData.domainSlot ?? 0);
      disc.material.color.copy(palette.domainColors[slot] ?? palette.primary);
      disc.material.opacity = palette.isDark ? 0.14 : 0.12;
    }
    if (cityTowers) {
      const mat = cityTowers.material;
      mat.roughness = palette.isDark ? 0.30 : 0.34;
      mat.metalness = palette.isDark ? 0.18 : 0.08;
      mat.opacity = palette.isDark ? 0.94 : 0.98;
    }
    if (citySetbacks) {
      const mat = citySetbacks.material;
      mat.roughness = palette.isDark ? 0.26 : 0.30;
      mat.metalness = palette.isDark ? 0.28 : 0.14;
    }

    for (const plate of strataPlates) {
      plate.material.color.setHex(palette.isDark ? 0x0f171a : 0xf1f5f9);
      plate.material.opacity = palette.isDark ? 0.42 : 0.68;
    }
    for (const grid of strataGrids) {
      grid.material.color.setHex(palette.isDark ? 0x334155 : 0x94a3b8);
      grid.material.opacity = palette.isDark ? 0.42 : 0.48;
    }
    for (const frame of strataFrames) {
      const slot = Number(frame.userData.colorSlot ?? 0);
      frame.material.color.copy(palette.domainColors[slot] ?? palette.primary);
      frame.material.opacity = palette.isDark ? 0.72 : 0.88;
    }
    if (strataPillars) {
      strataPillars.material.color.setHex(palette.isDark ? 0x334155 : 0x94a3b8);
      strataPillars.material.opacity = palette.isDark ? 0.36 : 0.46;
    }
    (hbInnerRing.material as THREE.MeshBasicMaterial).color.copy(palette.primary);
    (hbInnerRing.material as THREE.MeshBasicMaterial).blending = palette.isDark
      ? THREE.AdditiveBlending
      : THREE.NormalBlending;
    (hbOuterRing.material as THREE.MeshBasicMaterial).color.copy(palette.primary);
    (hbOuterRing.material as THREE.MeshBasicMaterial).blending = palette.isDark
      ? THREE.AdditiveBlending
      : THREE.NormalBlending;
    (focusIncomingRing.material as THREE.LineBasicMaterial).color.copy(palette.incoming);
    (focusIncomingRing.material as THREE.LineBasicMaterial).opacity = palette.isDark ? 0.24 : 0.32;
    (focusOutgoingRing1.material as THREE.LineBasicMaterial).color.copy(
      isConstellation ? palette.mutual : palette.outgoing
    );
    (focusOutgoingRing1.material as THREE.LineBasicMaterial).opacity = palette.isDark ? 0.24 : 0.32;
    for (const rLine of [focusOutgoingRing2, focusOutgoingRing3]) {
      (rLine.material as THREE.LineBasicMaterial).color.copy(palette.outgoing);
      (rLine.material as THREE.LineBasicMaterial).opacity = palette.isDark ? 0.24 : 0.32;
    }

    applyFiltersAndFocus();
  };

  const onPointerPick = (
    clientX: number,
    clientY: number,
    rect: DOMRect,
    camera: THREE.PerspectiveCamera,
    raycaster: THREE.Raycaster
  ): SceneSelectResult | null => {
    const idx = pickNodeIdx(clientX, clientY, rect, camera, raycaster);
    if (idx < 0) return null;
    const node = nodeMetas[idx].node;
    const focusPosition = new THREE.Vector3(
      positions[idx * 3],
      positions[idx * 3 + 1],
      positions[idx * 3 + 2]
    );
    const focusDistance =
      concept === "city"
        ? Math.min(140, Math.max(68, boundingRadius * 0.36))
        : Math.min(125, Math.max(58, boundingRadius * 0.35));
    return {
      kind: "code",
      codeNode: node,
      focusPosition,
      focusDistance,
    };
  };

  const onPointerHover = (
    clientX: number,
    clientY: number,
    rect: DOMRect,
    camera: THREE.PerspectiveCamera,
    raycaster: THREE.Raycaster
  ): ProjectedLabelCandidate | null => {
    const idx = pickNodeIdx(clientX, clientY, rect, camera, raycaster);
    if (idx < 0) {
      if (hoveredNodeIdx !== null) {
        hoveredNodeIdx = null;
        if (cityBeaconRing && !focus) cityBeaconRing.visible = false;
        if (citySelectionCollars && !focus) citySelectionCollars.visible = false;
      }
      return null;
    }
    hoveredNodeIdx = idx;
    const m = nodeMetas[idx];
    if (cityBeaconRing && !focus) {
      cityBeaconRing.position.set(positions[idx * 3], 0.55, positions[idx * 3 + 2]);
      cityBeaconRing.scale.setScalar(m.towerWidth * 0.92);
      cityBeaconRing.material.color.copy(activePalette.incoming);
      cityBeaconRing.visible = true;
      updateCitySelectionCollars(idx);
    }
    return {
      text: m.node.name || m.node.qualified_name || `#${m.node.id}`,
      sub: formatRoleChip(m.role, m.node.degree),
      pos: new THREE.Vector3(positions[idx * 3], positions[idx * 3 + 1], positions[idx * 3 + 2]),
      isFocus: true,
      alwaysKeep: true,
      clampToViewport: true,
      tint: getNodeColorHex(activePalette, m.domainSlot),
    };
  };

  const onFilterChange = (filterState: {
    visibleNodeTypes: Set<string>;
    visibleEdgeTypes: Set<string>;
    showBuiltins: boolean;
    selectedNodeId: number | null;
    liveStage: ExecutionStageId | null;
    livePulseEnabled: boolean;
  }): void => {
    visibleNodeTypes = new Set(filterState.visibleNodeTypes);
    visibleEdgeTypes = new Set(filterState.visibleEdgeTypes);
    showBuiltins = filterState.showBuiltins;
    selectedNodeId = filterState.selectedNodeId;
    liveStage = filterState.liveStage;
    livePulseEnabled = filterState.livePulseEnabled;
    applyFiltersAndFocus();
  };

  const onResize = (_width: number, height: number, pixelRatio: number): void => {
    activeViewportHeight = Math.max(1, height);
    activePixelRatio = Math.min(pixelRatio || 1, 2);
    nodeMat.uniforms.uPixelRatio.value = activePixelRatio;
    restMat.uniforms.uViewportHeight.value = activeViewportHeight;
    pulseMat.uniforms.uViewportHeight.value = activeViewportHeight;
    if (macroHalos) macroHalos.material.uniforms.uPixelRatio.value = activePixelRatio;
    if (macroTrunks) macroTrunks.material.uniforms.uViewportHeight.value = activeViewportHeight;
    if (citySkyways) citySkyways.material.uniforms.uViewportHeight.value = activeViewportHeight;
  };

  const triggerPulse = (_targetedNorm: number | null, nowMs: number): void => {
    localWaveStartMs = nowMs;
  };

  const getProjectedLabels = (state: SceneRuntimeState): ProjectedLabelCandidate[] => {
    if (!state.showLabels) return [];
    const candidates: ProjectedLabelCandidate[] = [];
    const R = boundingRadius;

    if (focus) {
      const fMeta = nodeMetas[focus.focusIdx];
      candidates.push({
        text: fMeta.node.name || fMeta.node.qualified_name || `#${fMeta.node.id}`,
        sub: formatRoleChip(fMeta.role, fMeta.node.degree),
        pos: new THREE.Vector3(
          positions[focus.focusIdx * 3],
          positions[focus.focusIdx * 3 + 1],
          positions[focus.focusIdx * 3 + 2]
        ),
        isFocus: true,
        alwaysKeep: true,
        clampToViewport: true,
        tint: `#${activePalette.primary.getHexString()}`,
      });
      for (const nIdx of focus.neighborPriority) {
        const m = nodeMetas[nIdx];
        const col = focus.hop1Mutual.has(nIdx)
          ? activePalette.mutual
          : focus.hop1In.has(nIdx)
            ? activePalette.incoming
            : activePalette.outgoing;
        candidates.push({
          text: m.node.name || m.node.qualified_name || `#${m.node.id}`,
          sub: state.camDist < 0.72 * R ? formatRoleChip(m.role, m.node.degree) : undefined,
          pos: new THREE.Vector3(positions[nIdx * 3], positions[nIdx * 3 + 1], positions[nIdx * 3 + 2]),
          isFocus: false,
          tint: `#${col.getHexString()}`,
        });
      }
      return candidates;
    }

    if (concept === "strata") {
      if (!state.zenMode) {
        for (const spec of deckSpecs) {
          candidates.push({
            text: state.isFa ? spec.labelFa : spec.labelEn,
            sub: state.isFa ? spec.subFa : spec.subEn,
            pos: new THREE.Vector3(-STRATA_DECK_WIDTH * 0.5 - 18, spec.y + 18, STRATA_DECK_DEPTH * 0.5),
            isFocus: true,
            alwaysKeep: true,
            clampToViewport: true,
            tint: getNodeColorHex(activePalette, spec.colorSlot),
          });
        }
      }
      if (state.camDist < 0.92 * R && !state.zenMode) {
        const limit = state.camDist < GLYPH_ACTIVE_RATIO * R ? 12 : 9;
        const hubs: Array<{ idx: number; deg: number }> = [];
        for (let i = 0; i < nodeCount; i += 1) {
          if (!nodeVisible[i]) continue;
          if (state.camDist >= GLYPH_ACTIVE_RATIO * R && !nodeMetas[i].isPyramidApex) continue;
          hubs.push({ idx: i, deg: nodeMetas[i].node.degree });
        }
        hubs.sort((a, b) => b.deg - a.deg);
        for (let k = 0; k < Math.min(limit, hubs.length); k += 1) {
          const idx = hubs[k].idx;
          const m = nodeMetas[idx];
          candidates.push({
            text: m.node.name || m.node.qualified_name || `#${m.node.id}`,
            sub: state.camDist < GLYPH_ACTIVE_RATIO * R ? formatRoleChip(m.role, m.node.degree) : undefined,
            pos: new THREE.Vector3(positions[idx * 3], positions[idx * 3 + 1], positions[idx * 3 + 2]),
            isFocus: m.isPyramidApex,
            tint: getNodeColorHex(activePalette, m.domainSlot),
          });
        }
      }
      return candidates;
    }

    if (concept === "city") {
      if (state.zenMode) return [];
      if (state.camDist > 0.62 * R) {
        for (const d of districts.slice(0, 14)) {
          candidates.push({
            text: d.domain.toUpperCase(),
            sub: String(d.nodeCount),
            pos: new THREE.Vector3(d.cx, d.hubHeight + 18, d.cz),
            isFocus: d.isDowntown,
            tint: getNodeColorHex(activePalette, d.domainSlot),
          });
        }
      } else {
        const scored: Array<{ idx: number; dSq: number; deg: number }> = [];
        const tx = state.controlsTarget.x;
        const ty = state.controlsTarget.y;
        const tz = state.controlsTarget.z;
        for (let i = 0; i < nodeCount; i += 1) {
          if (!nodeVisible[i]) continue;
          const dx = positions[i * 3] - tx;
          const dy = positions[i * 3 + 1] - ty;
          const dz = positions[i * 3 + 2] - tz;
          scored.push({ idx: i, dSq: dx * dx + dy * dy + dz * dz, deg: nodeMetas[i].node.degree });
        }
        scored.sort((a, b) => (a.dSq - a.deg * 120) - (b.dSq - b.deg * 120));
        for (let k = 0; k < Math.min(14, scored.length); k += 1) {
          const idx = scored[k].idx;
          const m = nodeMetas[idx];
          candidates.push({
            text: m.node.name || m.node.qualified_name || `#${m.node.id}`,
            sub: formatRoleChip(m.role, m.node.degree),
            pos: new THREE.Vector3(positions[idx * 3], positions[idx * 3 + 1] + 8, positions[idx * 3 + 2]),
            isFocus: m.isDomainHub,
            tint: getNodeColorHex(activePalette, m.domainSlot),
          });
        }
      }
      return candidates;
    }

    // Constellation 3-level semantic zoom labels.
    if (state.zenMode) return [];
    if (state.camDist > 1.25 * R) {
      for (const d of recomputedDomains.slice(0, 16)) {
        candidates.push({
          text: d.domain.toUpperCase(),
          sub: String(d.nodeCount),
          pos: new THREE.Vector3(d.cx, d.cy + d.radius * 0.45, d.cz),
          isFocus: true,
          tint: getNodeColorHex(activePalette, getDomainColorSlot(d.domain)),
        });
      }
    } else if (state.camDist > GLYPH_ACTIVE_RATIO * R) {
      for (let i = 0; i < nodeCount; i += 1) {
        const m = nodeMetas[i];
        if (!m.isDomainHub || !nodeVisible[i]) continue;
        candidates.push({
          text: m.node.name || m.domain,
          pos: new THREE.Vector3(positions[i * 3], positions[i * 3 + 1], positions[i * 3 + 2]),
          isFocus: false,
          tint: getNodeColorHex(activePalette, m.domainSlot),
        });
      }
    } else {
      const scored: Array<{ idx: number; dSq: number }> = [];
      const tx = state.controlsTarget.x;
      const ty = state.controlsTarget.y;
      const tz = state.controlsTarget.z;
      for (let i = 0; i < nodeCount; i += 1) {
        if (!nodeVisible[i]) continue;
        const dx = positions[i * 3] - tx;
        const dy = positions[i * 3 + 1] - ty;
        const dz = positions[i * 3 + 2] - tz;
        const dSq = dx * dx + dy * dy + dz * dz;
        if (dSq < R * R * 0.18) scored.push({ idx: i, dSq });
      }
      scored.sort((a, b) => a.dSq - b.dSq);
      for (let k = 0; k < Math.min(16, scored.length); k += 1) {
        const idx = scored[k].idx;
        const m = nodeMetas[idx];
        candidates.push({
          text: m.node.name || m.node.qualified_name || `#${m.node.id}`,
          sub: formatRoleChip(m.role, m.node.degree),
          pos: new THREE.Vector3(positions[idx * 3], positions[idx * 3 + 1], positions[idx * 3 + 2]),
          isFocus: false,
          tint: getNodeColorHex(activePalette, m.domainSlot),
        });
      }
    }
    return candidates;
  };

  const getFocusCameraView = (
    nodeId: number,
    currentCamPos: THREE.Vector3,
    isRtl: boolean
  ): SceneCameraPresetView | null => {
    if (!supportsWorldCleave) return null;
    const idx = nodeIndexById.get(nodeId);
    if (idx === undefined) return null;
    const origin = new THREE.Vector3(
      restPositions[idx * 3],
      restPositions[idx * 3 + 1],
      restPositions[idx * 3 + 2]
    );
    const activeCount = focus?.focusIdx === idx ? focus.activeEdgeCount : Math.min(MAX_SELECTED_RIBBONS, nodeMetas[idx].node.degree);
    const cleaveR = focus?.focusIdx === idx ? focus.cleaveRadius : Math.max(210, 140 + Math.sqrt(activeCount) * 14);
    const dir = currentCamPos.clone().sub(origin);
    if (dir.lengthSq() < 0.01) dir.set(0.32, 0.24, 0.91);
    dir.normalize();
    // Slight elevated 3/4 view frames Upper Caller Dome, Heartbeat Core & Lower Outgoing Pyramid cleanly.
    dir.y = Math.max(0.18, Math.min(0.42, dir.y));
    dir.normalize();
    const sideOffset = isRtl ? -26 : 26;
    const target = origin.clone().add(new THREE.Vector3(sideOffset, isConstellation ? 0 : -14, 0));
    const flyDist = Math.min(540, Math.max(360, cleaveR * 1.95));
    return {
      position: target.clone().addScaledVector(dir, flyDist),
      target,
      minDistance: 24,
      maxDistance: Math.max(boundingRadius * 2.6, 980),
    };
  };

  const getNodeWorldPosition = (nodeId: number): THREE.Vector3 | null => {
    const idx = nodeIndexById.get(nodeId);
    if (idx === undefined) return null;
    return new THREE.Vector3(positions[idx * 3], positions[idx * 3 + 1], positions[idx * 3 + 2]);
  };

  const dispose = (): void => {
    disposeObjectTree(group);
    group.clear();
  };

  return {
    group,
    boundingRadius,
    defaultCamera,
    update,
    applyTheme,
    onPointerPick,
    onPointerHover,
    onFilterChange,
    onResize,
    triggerPulse,
    getProjectedLabels,
    getCameraPreset,
    getFocusCameraView,
    getNodeWorldPosition,
    dispose,
  };
}
