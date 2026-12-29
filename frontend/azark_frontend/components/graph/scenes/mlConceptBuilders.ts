import * as THREE from "three";
import {
  STAGE_TO_ML_LAYER,
  appendVolumetricRibbon,
  deterministicHash,
  disposeObjectTree,
  evalCubicBezier,
  evalQuadBezier,
  type CameraPreset,
  type MlConceptId,
  type MlLayerInfo,
  type MlSceneContext,
  type ProjectedLabelCandidate,
  type SceneCameraPresetView,
  type SceneController,
  type SceneRuntimeState,
  type SceneSelectResult,
  type ThemePalette,
} from "./types";

/** Maximum HDR channel multiplier allowed in Dark Mode to prevent white FFN glare. */
const DARK_HDR_CAP = 1.16;
const SIGNAL_PACKET_COUNT = 52;

const LIGHT_JEWEL = {
  cerulean: new THREE.Color("#0284c7"),
  azure: new THREE.Color("#0ea5e9"),
  indigo: new THREE.Color("#4f46e5"),
  teal: new THREE.Color("#0d9488"),
  cobalt: new THREE.Color("#2563eb"),
  amethyst: new THREE.Color("#6d28d9"),
  emerald: new THREE.Color("#059669"),
  jadeBright: new THREE.Color("#10b981"),
  gold: new THREE.Color("#d97706"),
  amberBright: new THREE.Color("#f59e0b"),
  slateMask: new THREE.Color("#cbd5e1"),
  slateWire: new THREE.Color("#64748b"),
  slateFrame: new THREE.Color("#475569"),
} as const;

const SHARED_WHITE = new THREE.Color(0xffffff);

const ML_RIBBON_VERTEX_SHADER = /* glsl */ `
  attribute vec3 aNext;
  attribute float aSide;
  attribute float aWidth;
  attribute float aLayerProgress;
  attribute float aWeight;
  attribute float aPhase;

  uniform float uViewportHeight;

  varying float vSide;
  varying float vLayerProgress;
  varying float vWeight;
  varying float vPhase;
  varying float vCamDist;

  void main() {
    vec4 worldPos = modelMatrix * vec4(position, 1.0);
    vec4 mvPos = viewMatrix * worldPos;
    vec4 mvNext = modelViewMatrix * vec4(aNext, 1.0);
    vec2 dir2 = mvNext.xy - mvPos.xy;
    float dlen = length(dir2);
    vec2 perp = dlen > 0.0001 ? vec2(-dir2.y, dir2.x) / dlen : vec2(0.0, 1.0);

    float camDist = distance(cameraPosition, worldPos.xyz);
    float widthScale = clamp(camDist / 260.0, 0.32, 1.0);
    float depth = max(-mvPos.z, 1.0);
    float pxPerWorld = max(0.0001, uViewportHeight * projectionMatrix[1][1] * 0.5 / depth);
    float finalWidth = min(aWidth * widthScale, 5.2 / pxPerWorld);

    mvPos.xy += perp * aSide * finalWidth * 0.5;
    vSide = aSide;
    vLayerProgress = aLayerProgress;
    vWeight = aWeight;
    vPhase = aPhase;
    vCamDist = camDist;
    gl_Position = projectionMatrix * mvPos;
  }
`;

const ML_RIBBON_FRAGMENT_SHADER = /* glsl */ `
  uniform float uTime;
  uniform float uWaveProgress;
  uniform float uIsDark;
  uniform float uActivity;
  uniform vec3 uBaseColor;
  uniform vec3 uPulseColor;
  uniform vec3 uPolicyColor;

  varying float vSide;
  varying float vLayerProgress;
  varying float vWeight;
  varying float vPhase;
  varying float vCamDist;

  void main() {
    float waveDist = vLayerProgress - uWaveProgress;
    float forwardHead = exp(-pow(waveDist * 10.5, 2.0));
    float forwardTail = exp(waveDist * 4.8) * step(waveDist, 0.0) * step(-0.34, waveDist);

    float idlePos = fract(uTime * 0.22 + vPhase);
    float idlePulse = exp(-pow(abs(vLayerProgress - idlePos) * 14.0, 2.0)) * 0.22;

    float isPolicyBand = smoothstep(0.64, 0.74, vLayerProgress) * (1.0 - smoothstep(0.82, 0.92, vLayerProgress));
    vec3 activeTint = mix(uPulseColor, uPolicyColor, isPolicyBand * 0.65);

    float edgeMask = 1.0 - smoothstep(0.24, 1.0, abs(vSide));
    float coreMask = 1.0 - smoothstep(0.0, 0.55, abs(vSide));
    float rawEnergy = (forwardHead * 0.98 + forwardTail * 0.52) * (0.65 + vWeight * 0.5) + idlePulse;
    float energy = clamp(rawEnergy * uActivity, 0.0, 1.0);

    vec3 highlightTint = mix(activeTint, vec3(0.92, 0.99, 0.98), uIsDark > 0.5 ? (forwardHead * 0.16 * coreMask) : 0.06);
    vec3 finalColor = mix(uBaseColor, highlightTint, energy);
    // Keep ribbon brightness controlled inside Dark Mode bloom pipeline.
    if (uIsDark > 0.5) {
      float peak = max(finalColor.r, max(finalColor.g, finalColor.b));
      if (peak > 1.12) finalColor *= (1.12 / peak);
    }

    float baseAlpha = uIsDark > 0.5 ? (0.14 + vWeight * 0.14) : (0.34 + vWeight * 0.2);
    float alpha = clamp((baseAlpha * mix(0.28, 1.0, uActivity) + energy * (uIsDark > 0.5 ? 0.58 : 0.56)) * edgeMask, 0.0, 1.0);
    if (alpha < 0.008) discard;

    gl_FragColor = vec4(finalColor, alpha);
  }
`;

const ML_ZOOM_GRID_VERTEX_SHADER = /* glsl */ `
  varying float vReveal;

  void main() {
    vec4 worldPos = modelMatrix * vec4(position, 1.0);
    float camDist = distance(cameraPosition, worldPos.xyz);
    vReveal = smoothstep(240.0, 92.0, camDist);
    gl_Position = projectionMatrix * viewMatrix * worldPos;
  }
`;

const ML_ZOOM_GRID_FRAGMENT_SHADER = /* glsl */ `
  uniform vec3 uColor;
  uniform float uIsDark;

  varying float vReveal;

  void main() {
    if (vReveal < 0.01) discard;
    float alpha = vReveal * (uIsDark > 0.5 ? 0.24 : 0.34);
    gl_FragColor = vec4(uColor, alpha);
  }
`;

const CORTICAL_NODE_VERTEX_SHADER = /* glsl */ `
  attribute float aSize;
  attribute float aSeed;
  attribute vec3 aColor;

  uniform float uTime;
  uniform float uPixelRatio;
  uniform float uActivation;
  uniform float uOpacity;

  varying vec3 vColor;
  varying float vActivation;
  varying float vPulse;
  varying float vOpacity;

  void main() {
    float breath = sin(uTime * 1.15 + aSeed * 6.2831853) * 0.5 + 0.5;
    vec3 radial = normalize(position + vec3(0.0001));
    vec3 displaced = position + radial * (breath * 0.72 + uActivation * 1.15);

    vec4 mvPosition = modelViewMatrix * vec4(displaced, 1.0);
    float dist = max(-mvPosition.z, 26.0);
    float pSize = aSize * (1.0 + uActivation * 0.28 + breath * 0.08) * uPixelRatio * (340.0 / dist);
    gl_PointSize = clamp(pSize, 2.2, 10.5);
    gl_Position = projectionMatrix * mvPosition;

    vColor = aColor;
    vActivation = clamp(uActivation, 0.0, 1.0);
    vPulse = breath;
    vOpacity = uOpacity;
  }
`;

const CORTICAL_NODE_FRAGMENT_SHADER = /* glsl */ `
  uniform float uIsDark;

  varying vec3 vColor;
  varying float vActivation;
  varying float vPulse;
  varying float vOpacity;

  void main() {
    if (vOpacity < 0.01) discard;
    vec2 c = gl_PointCoord - vec2(0.5);
    float r = length(c) * 2.0;
    if (r > 1.0) discard;

    // Crisp micro-star Gaussian core with zero hollow bullseye ring.
    float tightCore = exp(-r * r * 6.8);
    float softHalo = exp(-r * r * 2.8) * (0.24 + vActivation * 0.34);
    float starH = exp(-abs(c.y) * 14.0) * exp(-abs(c.x) * 4.5);
    float starV = exp(-abs(c.x) * 14.0) * exp(-abs(c.y) * 4.5);
    float microStar = (starH + starV) * 0.22 * (0.35 + vActivation * 0.65);

    vec3 col;
    float alpha;
    if (uIsDark > 0.5) {
      vec3 sparkTint = mix(vColor, vec3(0.92, 0.99, 0.98), 0.18 + vActivation * 0.24);
      col = mix(vColor, sparkTint, clamp(tightCore + microStar, 0.0, 1.0));
      col *= (0.82 + vActivation * 0.26 + vPulse * 0.08);
      float peak = max(col.r, max(col.g, col.b));
      if (peak > 1.12) col *= (1.12 / peak);
      alpha = clamp((tightCore * 0.94 + softHalo * 0.45 + microStar * 0.55) * vOpacity, 0.0, 0.96);
    } else {
      // Solid high-contrast jewel micro-dot with subtle crisp outer edge on #f8faf9.
      float disc = 1.0 - smoothstep(0.58, 0.94, r);
      float edgeDarken = smoothstep(0.45, 0.82, r);
      vec3 jewelCol = mix(vColor, vColor * 0.58, edgeDarken * 0.48);
      col = mix(jewelCol, vec3(1.0), tightCore * 0.12 * vActivation);
      alpha = clamp(disc * 0.96 * vOpacity, 0.0, 0.96);
    }

    if (alpha < 0.012) discard;
    gl_FragColor = vec4(col, alpha);
  }
`;

const CORTICAL_TRACT_FRAGMENT_SHADER = /* glsl */ `
  uniform float uTime;
  uniform float uWaveProgress;
  uniform float uIsDark;
  uniform float uActivity;
  uniform float uIsPulsePass;
  uniform vec3 uBaseColor;
  uniform vec3 uPulseColor;
  uniform vec3 uPolicyColor;

  varying float vSide;
  varying float vLayerProgress;
  varying float vWeight;
  varying float vPhase;
  varying float vCamDist;

  void main() {
    if (uActivity < 0.01) discard;
    float waveDist = vLayerProgress - uWaveProgress;
    float forwardHead = exp(-pow(waveDist * 8.2, 2.0));
    float forwardTail = exp(waveDist * 4.2) * step(waveDist, 0.0) * step(-0.36, waveDist);
    float idleFlow = exp(-pow(abs(fract(uTime * 0.2 + vPhase) - vLayerProgress) * 12.0, 2.0));
    float isPolicyBand = smoothstep(0.58, 0.7, vLayerProgress) * (1.0 - smoothstep(0.8, 0.9, vLayerProgress));
    vec3 activeTint = mix(uPulseColor, uPolicyColor, isPolicyBand * 0.65);

    float edgeMask = 1.0 - smoothstep(0.26, 1.0, abs(vSide));
    float alpha;
    vec3 col;

    if (uIsPulsePass > 0.5) {
      float energy = clamp((forwardHead * 0.96 + forwardTail * 0.52 + idleFlow * 0.34) * uActivity, 0.0, 1.0);
      if (energy < 0.04) discard;
      col = mix(uPulseColor, activeTint, 0.65);
      col = mix(col, vec3(0.94, 0.99, 0.98), uIsDark > 0.5 ? forwardHead * 0.14 : 0.04);
      if (uIsDark > 0.5) {
        float peak = max(col.r, max(col.g, col.b));
        if (peak > 1.12) col *= (1.12 / peak);
      }
      alpha = clamp(energy * (uIsDark > 0.5 ? 0.58 : 0.56) * edgeMask, 0.0, 0.85);
    } else {
      // Anti-whiteout structural resting white-matter strands (NormalBlending).
      col = uBaseColor;
      float baseAlpha = uIsDark > 0.5 ? (0.09 + vWeight * 0.09) : (0.16 + vWeight * 0.14);
      alpha = clamp(baseAlpha * uActivity * edgeMask, 0.0, 0.44);
    }

    if (alpha < 0.008) discard;
    gl_FragColor = vec4(col, alpha);
  }
`;

interface FresnelUniforms {
  uIsDark: { value: number };
  uRimColor: { value: THREE.Color };
  uRimStrength: { value: number };
  uRimPower: { value: number };
}

function attachFresnelRim(
  material: THREE.MeshPhysicalMaterial,
  cacheKey: string,
  palette: ThemePalette,
  darkRimStrength: number,
  lightRimStrength: number,
  rimPower = 2.6
): FresnelUniforms {
  const uniforms: FresnelUniforms = {
    uIsDark: { value: palette.isDark ? 1 : 0 },
    uRimColor: { value: palette.isDark ? palette.primary.clone() : LIGHT_JEWEL.slateFrame.clone() },
    uRimStrength: { value: palette.isDark ? darkRimStrength : lightRimStrength },
    uRimPower: { value: rimPower },
  };
  material.userData.fresnelUniforms = uniforms;
  material.customProgramCacheKey = () => cacheKey;
  material.onBeforeCompile = (shader) => {
    shader.uniforms.uIsDark = uniforms.uIsDark;
    shader.uniforms.uRimColor = uniforms.uRimColor;
    shader.uniforms.uRimStrength = uniforms.uRimStrength;
    shader.uniforms.uRimPower = uniforms.uRimPower;

    shader.fragmentShader =
      `uniform float uIsDark;\nuniform vec3 uRimColor;\nuniform float uRimStrength;\nuniform float uRimPower;\n` +
      shader.fragmentShader;

    shader.fragmentShader = shader.fragmentShader.replace(
      "#include <opaque_fragment>",
      `
      float azNdotV = clamp(abs(dot(normalize(normal), normalize(vViewPosition))), 0.0, 1.0);
      float azFresnel = pow(1.0 - azNdotV, uRimPower);
      vec3 azRimTint = mix(uRimColor, diffuseColor.rgb, uIsDark > 0.5 ? 0.42 : 0.35);
      outgoingLight += azRimTint * azFresnel * uRimStrength;
      if (uIsDark > 0.5) {
        float azPeak = max(outgoingLight.r, max(outgoingLight.g, outgoingLight.b));
        if (azPeak > 1.15) outgoingLight *= (1.15 / azPeak);
      }
      #include <opaque_fragment>
      `
    );
  };
  return uniforms;
}

function clampColorHdr(color: THREE.Color, maxVal = DARK_HDR_CAP): void {
  const peak = Math.max(color.r, color.g, color.b);
  if (peak > maxVal && peak > 0) {
    color.multiplyScalar(maxVal / peak);
  }
}

interface SceneLightRig {
  hemi: THREE.HemisphereLight;
  ambient: THREE.AmbientLight;
  key: THREE.DirectionalLight;
  fill: THREE.DirectionalLight;
  rim: THREE.DirectionalLight;
}

function createSceneLightRig(group: THREE.Group, palette: ThemePalette): SceneLightRig {
  const rig: SceneLightRig = {
    hemi: new THREE.HemisphereLight(0xffffff, 0xe2e8f0, 0),
    ambient: new THREE.AmbientLight(0xffffff, 0.52),
    key: new THREE.DirectionalLight(0xffffff, 1.45),
    fill: new THREE.DirectionalLight(0xf1f5f9, 0),
    rim: new THREE.DirectionalLight(palette.primary.getHex(), 0.85),
  };
  applyLightRigTheme(rig, palette);
  group.add(rig.hemi, rig.ambient, rig.key, rig.fill, rig.rim);
  return rig;
}

function applyLightRigTheme(rig: SceneLightRig, palette: ThemePalette): void {
  if (palette.isDark) {
    rig.hemi.intensity = 0;
    rig.fill.intensity = 0;
    rig.ambient.color.setHex(0xffffff);
    rig.ambient.intensity = 0.5;
    rig.key.color.setHex(0xffffff);
    rig.key.intensity = 1.38;
    rig.key.position.set(160, 220, 340);
    rig.rim.color.copy(palette.primary);
    rig.rim.intensity = 0.88;
    rig.rim.position.set(-220, -60, -240);
  } else {
    // Bright crisp 3-point studio + hemisphere lighting for Light Mode.
    rig.hemi.color.setHex(0xffffff);
    rig.hemi.groundColor.setHex(0xe2e8f0);
    rig.hemi.intensity = 1.38;
    rig.ambient.color.setHex(0xffffff);
    rig.ambient.intensity = 0.55;
    rig.key.color.setHex(0xffffff);
    rig.key.intensity = 1.85;
    rig.key.position.set(180, 260, 360);
    rig.fill.color.setHex(0xf1f5f9);
    rig.fill.intensity = 0.88;
    rig.fill.position.set(-240, 120, 260);
    rig.rim.color.setHex(0xe0f2fe);
    rig.rim.intensity = 0.78;
    rig.rim.position.set(-200, -40, -240);
  }
}

function createRibbonMaterial(
  palette: ThemePalette,
  viewportHeight: number,
  baseColor: THREE.Color,
  pulseColor: THREE.Color,
  policyColor: THREE.Color,
  fragmentShader = ML_RIBBON_FRAGMENT_SHADER
): THREE.ShaderMaterial {
  return new THREE.ShaderMaterial({
    vertexShader: ML_RIBBON_VERTEX_SHADER,
    fragmentShader,
    uniforms: {
      uTime: { value: 0 },
      uWaveProgress: { value: -0.2 },
      uIsDark: { value: palette.isDark ? 1 : 0 },
      uActivity: { value: 1.0 },
      uHighlightLobe: { value: 0.0 },
      uViewportHeight: { value: Math.max(1, viewportHeight) },
      uBaseColor: { value: baseColor.clone() },
      uPulseColor: { value: pulseColor.clone() },
      uPolicyColor: { value: policyColor.clone() },
    },
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: palette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending,
  });
}

function createFloorGridLines(
  yPos: number,
  sizeX: number,
  sizeZ: number,
  divisions: number,
  palette: ThemePalette
): THREE.LineSegments<THREE.BufferGeometry, THREE.LineBasicMaterial> {
  const verts: number[] = [];
  const halfX = sizeX * 0.5;
  const halfZ = sizeZ * 0.5;
  for (let i = 0; i <= divisions; i += 1) {
    const fx = -halfX + (sizeX * i) / divisions;
    const fz = -halfZ + (sizeZ * i) / divisions;
    verts.push(fx, yPos, -halfZ, fx, yPos, halfZ);
    verts.push(-halfX, yPos, fz, halfX, yPos, fz);
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.Float32BufferAttribute(verts, 3));
  const mat = new THREE.LineBasicMaterial({
    color: palette.isDark ? palette.borderSubtle.clone() : LIGHT_JEWEL.slateMask.clone(),
    transparent: true,
    opacity: palette.isDark ? 0.16 : 0.34,
    depthWrite: false,
  });
  return new THREE.LineSegments(geo, mat);
}

/* ============================================================================
 * 1. TRANSFORMER STUDIO (5-stage Q·K·V, SwiGLU FFN, Hex PolicyGate, Dissection)
 * ============================================================================ */

const TRANSFORMER_LAYERS: readonly MlLayerInfo[] = [
  {
    id: "embeddings",
    name: "Input Embeddings",
    nameFa: "تعبیه ورودی",
    subtitle: "Token × d_model",
    subtitleFa: "توکن × بعد تعبیه",
    neuronCount: 96,
    role: "Volumetric 8×12 token embedding matrix encoding prompt tokens, context spans, and positional vectors.",
    roleFa: "ماتریس حجمی ۸×۱۲ تعبیه توکن‌ها شامل توکن‌های ورودی، زمینه و بردارهای موقعیتی.",
    stageIndex: 0,
  },
  {
    id: "attention",
    name: "Q·K·V Attention",
    nameFa: "توجه Q·K·V",
    subtitle: "4 Heads · Causal Mask",
    subtitleFa: "۴ سر · ماسک علّی",
    neuronCount: 288,
    role: "Parallel Query, Key, and Value projection slabs driving 4 masked causal attention head score matrices.",
    roleFa: "صفحات موازی Q، K و V به همراه ۴ ماتریس امتیاز توجه با ماسک علّی.",
    stageIndex: 1,
  },
  {
    id: "ffn",
    name: "FFN / MLP Blocks",
    nameFa: "بلوک‌های FFN / MLP",
    subtitle: "Up · SwiGLU · Down",
    subtitleFa: "ارتقا · SwiGLU · فشرده‌سازی",
    neuronCount: 296,
    role: "Two stacked Transformer feed-forward blocks expanding dimensions through SwiGLU before down-projection.",
    roleFa: "دو بلوک پشته‌ای پیش‌خور ترنسفورمر با بسط ابعادی، فعال‌سازی SwiGLU و فشرده‌سازی خروجی.",
    stageIndex: 2,
  },
  {
    id: "policy",
    name: "PolicyGate Shield",
    nameFa: "سپر PolicyGate",
    subtitle: "Fail-Closed Gate",
    subtitleFa: "گیت قفل امن",
    neuronCount: 19,
    role: "Deterministic hexagonal security barrier separating probabilistic neural inference from side-effect execution.",
    roleFa: "سپر امنیتی شش‌ضلعی قطعی میان استنتاج احتمالی و اجرای عملیات حساس.",
    stageIndex: 3,
  },
  {
    id: "output",
    name: "Output / Tool Head",
    nameFa: "خروجی / سر ابزار",
    subtitle: "Logits · Tool Call",
    subtitleFa: "لاجیت‌ها · فراخوانی ابزار",
    neuronCount: 20,
    role: "Symmetric 4×4 probability logit bars paired with verified tool-dispatch output nodes.",
    roleFa: "ستون‌های متقارن ۴×۴ توزیع احتمال به همراه گره‌های ارسال ابزار راستی‌آزمایی‌شده.",
    stageIndex: 4,
  },
];

const TRANSFORMER_TOKEN_RAILS = [
  { tag: "[SYS]", rowY: 35 },
  { tag: "[CTX]", rowY: 17 },
  { tag: "[PLAN]", rowY: 0 },
  { tag: "[GATE]", rowY: -18 },
  { tag: "[TOOL]", rowY: -35 },
] as const;

interface TransformerCellMeta {
  stage: number;
  subIndex: number;
  basePos: THREE.Vector3;
  dissectOffset: THREE.Vector3;
  baseScale: THREE.Vector3;
  baseColor: THREE.Color;
  isCausalMask?: boolean;
  isLogitBar?: boolean;
  logitSeed?: number;
  slabRole?: "q" | "k" | "v" | "head" | "ffn-edge" | "ffn-mid" | "tool" | "hex-core" | "hex-ring";
  colorT?: number;
}

interface TransformerPacketPath {
  segStart: number;
  segEnd: number;
  p0: THREE.Vector3;
  ctrl: THREE.Vector3;
  p2: THREE.Vector3;
  phaseOffset: number;
  baseColor: THREE.Color;
}

function transformerBaseColor(meta: TransformerCellMeta, palette: ThemePalette): THREE.Color {
  if (palette.isDark) {
    if (meta.stage === 0) {
      return palette.incoming.clone().lerp(palette.primary, (meta.colorT ?? 0) * 0.32);
    }
    if (meta.stage === 1) {
      if (meta.isCausalMask) return palette.borderSubtle.clone().multiplyScalar(0.85);
      if (meta.slabRole === "q") return palette.incoming.clone();
      if (meta.slabRole === "k") return palette.primary.clone();
      if (meta.slabRole === "v") return palette.mutual.clone();
      return palette.primary.clone().lerp(palette.incoming, (meta.colorT ?? 0) * 0.18);
    }
    if (meta.stage === 2) {
      // Slightly deeper saturation inside dense SwiGLU cores to keep laser-etched contrast.
      if (meta.slabRole === "ffn-mid") {
        return palette.mutual.clone().lerp(palette.primary, (meta.colorT ?? 0) * 0.28).multiplyScalar(0.82);
      }
      return palette.primary.clone().multiplyScalar(0.88);
    }
    if (meta.stage === 3) {
      return palette.warning.clone().lerp(palette.primary, meta.slabRole === "hex-core" ? 0.38 : 0.08);
    }
    if (meta.isLogitBar) {
      return palette.outgoing.clone().lerp(palette.primary, (meta.logitSeed ?? 0) * 0.36);
    }
    return palette.outgoing.clone();
  }

  // Exact Light Mode jewel palette specification.
  if (meta.stage === 0) return LIGHT_JEWEL.cerulean.clone().lerp(LIGHT_JEWEL.azure, meta.colorT ?? 0);
  if (meta.stage === 1) {
    if (meta.isCausalMask) return LIGHT_JEWEL.slateMask.clone();
    if (meta.slabRole === "q") return LIGHT_JEWEL.indigo.clone();
    if (meta.slabRole === "k") return LIGHT_JEWEL.teal.clone();
    if (meta.slabRole === "v") return LIGHT_JEWEL.cobalt.clone();
    return LIGHT_JEWEL.teal.clone().lerp(LIGHT_JEWEL.indigo, (meta.colorT ?? 0) * 0.35);
  }
  if (meta.stage === 2) {
    if (meta.slabRole === "ffn-mid") {
      return LIGHT_JEWEL.amethyst.clone().lerp(LIGHT_JEWEL.emerald, (meta.colorT ?? 0) * 0.22);
    }
    return LIGHT_JEWEL.emerald.clone();
  }
  if (meta.stage === 3) {
    return meta.slabRole === "hex-core"
      ? LIGHT_JEWEL.amberBright.clone()
      : LIGHT_JEWEL.gold.clone().lerp(LIGHT_JEWEL.amberBright, 0.32);
  }
  if (meta.isLogitBar) {
    return LIGHT_JEWEL.emerald.clone().lerp(LIGHT_JEWEL.jadeBright, meta.logitSeed ?? 0.3);
  }
  return LIGHT_JEWEL.emerald.clone();
}

function buildTransformerScene(ctx: MlSceneContext): SceneController {
  const palette = ctx.palette;
  const group = new THREE.Group();
  const lightRig = createSceneLightRig(group, palette);

  const stageX = [-225, -115, 0, 120, 225];
  const layerHeaderHeights = [66, 76, 82, 66, 68];
  const layerCenters = stageX.map((x) => new THREE.Vector3(x, 0, 0));

  const boxMetas: TransformerCellMeta[] = [];
  const hexMetas: TransformerCellMeta[] = [];
  const frameVerts: number[] = [];
  const zoomGridVerts: number[] = [];

  const pushBoxOutline = (cx: number, cy: number, cz: number, sx: number, sy: number, sz: number) => {
    const x0 = cx - sx * 0.5;
    const x1 = cx + sx * 0.5;
    const y0 = cy - sy * 0.5;
    const y1 = cy + sy * 0.5;
    const z0 = cz - sz * 0.5;
    const z1 = cz + sz * 0.5;
    frameVerts.push(
      x0, y0, z0, x1, y0, z0, x1, y0, z0, x1, y0, z1, x1, y0, z1, x0, y0, z1, x0, y0, z1, x0, y0, z0,
      x0, y1, z0, x1, y1, z0, x1, y1, z0, x1, y1, z1, x1, y1, z1, x0, y1, z1, x0, y1, z1, x0, y1, z0,
      x0, y0, z0, x0, y1, z0, x1, y0, z0, x1, y1, z0, x1, y0, z1, x1, y1, z1, x0, y0, z1, x0, y1, z1
    );
  };

  const pushGridPlaneYZ = (x: number, rows: number, cols: number, stepY: number, stepZ: number) => {
    const h = rows * stepY;
    const w = cols * stepZ;
    for (let r = 0; r <= rows; r += 1) {
      const y = -h * 0.5 + r * stepY;
      zoomGridVerts.push(x, y, -w * 0.5, x, y, w * 0.5);
    }
    for (let c = 0; c <= cols; c += 1) {
      const z = -w * 0.5 + c * stepZ;
      zoomGridVerts.push(x, -h * 0.5, z, x, h * 0.5, z);
    }
  };

  // Stage 0: Input Embeddings (8x12 volumetric matrix)
  {
    const x = stageX[0];
    const rows = 8;
    const cols = 12;
    const stepY = 10;
    const stepZ = 8;
    for (let r = 0; r < rows; r += 1) {
      for (let c = 0; c < cols; c += 1) {
        const y = (r - (rows - 1) * 0.5) * stepY;
        const z = (c - (cols - 1) * 0.5) * stepZ;
        const v = 0.7 + deterministicHash(r * 19 + c * 7) * 0.3;
        const meta: TransformerCellMeta = {
          stage: 0,
          subIndex: r / rows,
          basePos: new THREE.Vector3(x, y, z),
          dissectOffset: new THREE.Vector3((c - (cols - 1) * 0.5) * 1.1, 0, 0),
          baseScale: new THREE.Vector3(4.8, 5.8, 4.9 * v),
          baseColor: new THREE.Color(),
          colorT: c / cols,
        };
        meta.baseColor = transformerBaseColor(meta, palette);
        boxMetas.push(meta);
      }
    }
    pushBoxOutline(x, 0, 0, 12, rows * stepY + 6, cols * stepZ + 6);
    pushGridPlaneYZ(x + 4.5, rows, cols, stepY, stepZ);
  }

  // Stage 1: Multi-Head Attention (Q/K/V slabs + 4 causal mask score matrices)
  {
    const xSlabs = stageX[1] - 20;
    const slabConfigs: Array<{ z: number; role: "q" | "k" | "v"; dx: number }> = [
      { z: -40, role: "q", dx: -14 },
      { z: 0, role: "k", dx: -6 },
      { z: 40, role: "v", dx: 2 },
    ];
    slabConfigs.forEach((cfg, si) => {
      for (let r = 0; r < 8; r += 1) {
        for (let c = 0; c < 6; c += 1) {
          const meta: TransformerCellMeta = {
            stage: 1,
            subIndex: si * 0.16 + r / 16,
            basePos: new THREE.Vector3(xSlabs, (r - 3.5) * 9.5, cfg.z + (c - 2.5) * 5.2),
            dissectOffset: new THREE.Vector3(cfg.dx - 8, 0, (si - 1) * 7),
            baseScale: new THREE.Vector3(4.3, 5.6, 3.4),
            baseColor: new THREE.Color(),
            slabRole: cfg.role,
          };
          meta.baseColor = transformerBaseColor(meta, palette);
          boxMetas.push(meta);
        }
      }
      pushBoxOutline(xSlabs, 0, cfg.z, 10, 82, 36);
    });

    const xHeads = stageX[1] + 24;
    const headOffsets: Array<[number, number]> = [
      [-24, -24],
      [-24, 24],
      [24, -24],
      [24, 24],
    ];
    headOffsets.forEach(([hy, hz], hi) => {
      const dim = 6;
      const step = 6.2;
      for (let r = 0; r < dim; r += 1) {
        for (let c = 0; c < dim; c += 1) {
          const isMasked = c > r;
          const meta: TransformerCellMeta = {
            stage: 1,
            subIndex: 0.45 + (r + hi) / 14,
            basePos: new THREE.Vector3(
              xHeads,
              hy + ((dim - 1) * 0.5 - r) * step,
              hz + (c - (dim - 1) * 0.5) * step
            ),
            dissectOffset: new THREE.Vector3(14 + hi * 4.5, Math.sign(hy) * 5.5, Math.sign(hz) * 5.5),
            baseScale: new THREE.Vector3(isMasked ? 1.3 : 4.0, 4.3, 4.3),
            baseColor: new THREE.Color(),
            isCausalMask: isMasked,
            slabRole: "head",
            colorT: hi,
          };
          meta.baseColor = transformerBaseColor(meta, palette);
          boxMetas.push(meta);
        }
      }
      pushBoxOutline(xHeads, hy, hz, 8, dim * step + 4, dim * step + 4);
      pushGridPlaneYZ(xHeads + 3.2, dim, dim, step, step);
    });
  }

  // Stage 2: 2 stacked Up / SwiGLU / Down FFN blocks
  {
    const blockCenters = [-32, 32];
    blockCenters.forEach((bx, bi) => {
      const blockDir = bi === 0 ? -1 : 1;
      for (let r = 0; r < 8; r += 1) {
        for (let c = 0; c < 4; c += 1) {
          const meta: TransformerCellMeta = {
            stage: 2,
            subIndex: bi * 0.5 + 0.05,
            basePos: new THREE.Vector3(bx - 16, (r - 3.5) * 9.5, (c - 1.5) * 11),
            dissectOffset: new THREE.Vector3(blockDir * 12 - 10, 0, 0),
            baseScale: new THREE.Vector3(3.8, 5.8, 6.0),
            baseColor: new THREE.Color(),
            slabRole: "ffn-edge",
          };
          meta.baseColor = transformerBaseColor(meta, palette);
          boxMetas.push(meta);
        }
      }
      for (let r = 0; r < 14; r += 1) {
        for (let c = 0; c < 6; c += 1) {
          const meta: TransformerCellMeta = {
            stage: 2,
            subIndex: bi * 0.5 + 0.22 + (r / 14) * 0.14,
            basePos: new THREE.Vector3(bx, (r - 6.5) * 7.8, (c - 2.5) * 10.5),
            dissectOffset: new THREE.Vector3(blockDir * 12, 0, 0),
            // Slimmer voxels preserve crisp dark-space gaps between dense SwiGLU cells.
            baseScale: new THREE.Vector3(4.5, 4.4, 5.4),
            baseColor: new THREE.Color(),
            slabRole: "ffn-mid",
            colorT: c / 5,
          };
          meta.baseColor = transformerBaseColor(meta, palette);
          boxMetas.push(meta);
        }
      }
      for (let r = 0; r < 8; r += 1) {
        for (let c = 0; c < 4; c += 1) {
          const meta: TransformerCellMeta = {
            stage: 2,
            subIndex: bi * 0.5 + 0.4,
            basePos: new THREE.Vector3(bx + 16, (r - 3.5) * 9.5, (c - 1.5) * 11),
            dissectOffset: new THREE.Vector3(blockDir * 12 + 10, 0, 0),
            baseScale: new THREE.Vector3(3.8, 5.8, 6.0),
            baseColor: new THREE.Color(),
            slabRole: "ffn-edge",
          };
          meta.baseColor = transformerBaseColor(meta, palette);
          boxMetas.push(meta);
        }
      }
      pushBoxOutline(bx, 0, 0, 42, 118, 70);
      pushGridPlaneYZ(bx + 3.4, 14, 6, 7.8, 10.5);
    });
  }

  // Stage 3: Hexagonal PolicyGate honeycomb shield (19 prisms)
  const hexGeo = new THREE.CylinderGeometry(6.3, 6.3, 5.2, 6);
  hexGeo.rotateZ(Math.PI / 2);
  {
    const x = stageX[3];
    const hexSpacing = 13.8;
    const rings: Array<{ q: number; r: number; rad: number }> = [{ q: 0, r: 0, rad: 0 }];
    const dirs: Array<[number, number]> = [
      [1, 0],
      [1, -1],
      [0, -1],
      [-1, 0],
      [-1, 1],
      [0, 1],
    ];
    for (let rad = 1; rad <= 2; rad += 1) {
      let q = dirs[4][0] * rad;
      let r = dirs[4][1] * rad;
      for (let side = 0; side < 6; side += 1) {
        for (let step = 0; step < rad; step += 1) {
          rings.push({ q, r, rad });
          q += dirs[side][0];
          r += dirs[side][1];
        }
      }
    }
    rings.forEach(({ q, r, rad }, hi) => {
      const hy = hexSpacing * (Math.sqrt(3) * r + (Math.sqrt(3) / 2) * q) * 0.92;
      const hz = hexSpacing * (1.5 * q) * 0.92;
      const meta: TransformerCellMeta = {
        stage: 3,
        subIndex: hi / rings.length,
        basePos: new THREE.Vector3(x, hy, hz),
        // Telescope core -> inner ring -> outer ring along X when dissected.
        dissectOffset: new THREE.Vector3((rad - 1) * 14, hy * 0.08, hz * 0.08),
        baseScale: new THREE.Vector3(1, 1, 1),
        baseColor: new THREE.Color(),
        slabRole: rad === 0 ? "hex-core" : "hex-ring",
      };
      meta.baseColor = transformerBaseColor(meta, palette);
      hexMetas.push(meta);
    });
    pushBoxOutline(x, 0, 0, 14, 92, 92);
  }

  // Subtle architectural hexagonal shield ring around PolicyGate
  const hexRingGeo = new THREE.RingGeometry(43, 44.4, 6);
  hexRingGeo.rotateY(Math.PI / 2);
  hexRingGeo.rotateX(Math.PI / 6);
  const hexRingMat = new THREE.MeshBasicMaterial({
    color: palette.isDark ? palette.warning.clone() : LIGHT_JEWEL.gold.clone(),
    transparent: true,
    opacity: palette.isDark ? 0.34 : 0.42,
    side: THREE.DoubleSide,
    depthWrite: false,
  });
  const hexShieldRing = new THREE.Mesh(hexRingGeo, hexRingMat);
  hexShieldRing.position.set(stageX[3], 0, 0);

  // Stage 4: Output Logits (4x4 dynamic bars + 4 tool dispatch cubes)
  {
    const x = stageX[4];
    for (let r = 0; r < 4; r += 1) {
      for (let c = 0; c < 4; c += 1) {
        const seed = deterministicHash(r * 13 + c * 29 + 1.1);
        const barH = 10 + seed * 36;
        const meta: TransformerCellMeta = {
          stage: 4,
          subIndex: (r * 4 + c) / 16,
          basePos: new THREE.Vector3(x + (r - 1.5) * 12, -30 + barH * 0.5, (c - 1.5) * 14),
          dissectOffset: new THREE.Vector3((r - 1.5) * 5.2, 0, 0),
          baseScale: new THREE.Vector3(6.6, barH, 6.6),
          baseColor: new THREE.Color(),
          isLogitBar: true,
          logitSeed: seed,
        };
        meta.baseColor = transformerBaseColor(meta, palette);
        boxMetas.push(meta);
      }
    }
    for (let i = 0; i < 4; i += 1) {
      const meta: TransformerCellMeta = {
        stage: 4,
        subIndex: 0.75 + i * 0.06,
        basePos: new THREE.Vector3(x, 38, (i - 1.5) * 18),
        dissectOffset: new THREE.Vector3(0, 7.5, (i - 1.5) * 3.5),
        baseScale: new THREE.Vector3(8.5, 8.5, 8.5),
        baseColor: new THREE.Color(),
        slabRole: "tool",
      };
      meta.baseColor = transformerBaseColor(meta, palette);
      boxMetas.push(meta);
    }
    pushBoxOutline(x, -4, 0, 56, 62, 66);
  }

  const boxGeo = new THREE.BoxGeometry(1, 1, 1);
  const boxMat = new THREE.MeshPhysicalMaterial({
    color: 0xffffff,
    roughness: palette.isDark ? 0.28 : 0.26,
    metalness: palette.isDark ? 0.16 : 0.05,
    clearcoat: palette.isDark ? 0.5 : 0.48,
    clearcoatRoughness: palette.isDark ? 0.22 : 0.18,
    transparent: true,
    opacity: palette.isDark ? 0.9 : 0.98,
  });
  const boxFresnel = attachFresnelRim(boxMat, "azark-ml-tf-box-fresnel", palette, 0.26, 0.09, 2.8);
  const boxInstanced = new THREE.InstancedMesh(boxGeo, boxMat, boxMetas.length);

  const hexMat = new THREE.MeshPhysicalMaterial({
    color: 0xffffff,
    roughness: palette.isDark ? 0.22 : 0.26,
    metalness: palette.isDark ? 0.26 : 0.06,
    clearcoat: palette.isDark ? 0.68 : 0.48,
    clearcoatRoughness: palette.isDark ? 0.16 : 0.18,
    transparent: true,
    opacity: palette.isDark ? 0.92 : 0.98,
  });
  const hexFresnel = attachFresnelRim(hexMat, "azark-ml-tf-hex-fresnel", palette, 0.3, 0.1, 2.5);
  const hexInstanced = new THREE.InstancedMesh(hexGeo, hexMat, hexMetas.length);

  const dummy = new THREE.Object3D();
  for (let i = 0; i < boxMetas.length; i += 1) {
    const m = boxMetas[i];
    dummy.position.copy(m.basePos);
    dummy.scale.copy(m.baseScale);
    dummy.rotation.set(0, 0, 0);
    dummy.updateMatrix();
    boxInstanced.setMatrixAt(i, dummy.matrix);
    boxInstanced.setColorAt(i, m.baseColor);
  }
  boxInstanced.instanceMatrix.needsUpdate = true;
  if (boxInstanced.instanceColor) boxInstanced.instanceColor.needsUpdate = true;

  for (let i = 0; i < hexMetas.length; i += 1) {
    const m = hexMetas[i];
    dummy.position.copy(m.basePos);
    dummy.scale.copy(m.baseScale);
    dummy.rotation.set(0, 0, 0);
    dummy.updateMatrix();
    hexInstanced.setMatrixAt(i, dummy.matrix);
    hexInstanced.setColorAt(i, m.baseColor);
  }
  hexInstanced.instanceMatrix.needsUpdate = true;
  if (hexInstanced.instanceColor) hexInstanced.instanceColor.needsUpdate = true;

  // Residual Stream Data Bus + Inter-stage volumetric ribbons.
  const busPos: number[] = [];
  const busNext: number[] = [];
  const busSide: number[] = [];
  const busWidth: number[] = [];
  const busProg: number[] = [];
  const busPhase: number[] = [];
  const busWeight: number[] = [];
  const busIdx: number[] = [];
  const packetPaths: TransformerPacketPath[] = [];

  const busY = -66;
  const spinePts: THREE.Vector3[] = [];
  for (let k = 0; k <= 16; k += 1) {
    spinePts.push(new THREE.Vector3(-250 + (k / 16) * 500, busY, 0));
  }
  appendVolumetricRibbon(
    busPos, busNext, busSide, busWidth, busProg, busPhase, busWeight, busIdx,
    spinePts, 3.0, 0, 0.95, 0, 1
  );

  for (let s = 0; s < stageX.length; s += 1) {
    const sx = stageX[s];
    const fStage = s / (stageX.length - 1);
    appendVolumetricRibbon(
      busPos, busNext, busSide, busWidth, busProg, busPhase, busWeight, busIdx,
      [new THREE.Vector3(sx, busY, 0), new THREE.Vector3(sx, -28, 0)],
      1.5, s * 0.17, 0.72, fStage, fStage
    );
    if (s < stageX.length - 1) {
      const nextX = stageX[s + 1];
      const fNext = (s + 1) / (stageX.length - 1);
      for (let lane = -2; lane <= 2; lane += 1) {
        const yLane = lane * 14;
        const zLane = (lane % 2 === 0 ? -1 : 1) * 16;
        const p0 = new THREE.Vector3(sx + 16, yLane, zLane * 0.6);
        const p2 = new THREE.Vector3(nextX - 16, yLane * 0.85, -zLane * 0.6);
        const ctrl = p0.clone().add(p2).multiplyScalar(0.5);
        ctrl.y += Math.sin(lane + s) * 8;
        const pts: THREE.Vector3[] = [];
        for (let k = 0; k <= 6; k += 1) {
          pts.push(evalQuadBezier(p0, ctrl, p2, k / 6, new THREE.Vector3()));
        }
        appendVolumetricRibbon(
          busPos, busNext, busSide, busWidth, busProg, busPhase, busWeight, busIdx,
          pts, 1.15, deterministicHash(s * 17 + lane * 5), 0.78, fStage, fNext
        );
        packetPaths.push({
          segStart: fStage,
          segEnd: fNext,
          p0,
          ctrl,
          p2,
          phaseOffset: deterministicHash(s * 23 + lane * 11),
          baseColor: palette.isDark
            ? (s === 2 ? palette.warning : s === 3 ? palette.outgoing : palette.primary).clone()
            : (s === 2 ? LIGHT_JEWEL.gold : s === 3 ? LIGHT_JEWEL.emerald : s === 0 ? LIGHT_JEWEL.cerulean : LIGHT_JEWEL.teal).clone(),
        });
      }
    }
  }
  for (let i = 0; i < 12; i += 1) {
    const zOff = ((i % 3) - 1) * 3.5;
    packetPaths.push({
      segStart: 0,
      segEnd: 1,
      p0: new THREE.Vector3(-250, busY, zOff),
      ctrl: new THREE.Vector3(0, busY, zOff),
      p2: new THREE.Vector3(250, busY, zOff),
      phaseOffset: i / 12,
      baseColor: palette.isDark ? palette.primary.clone() : LIGHT_JEWEL.cerulean.clone(),
    });
  }

  const busGeo = new THREE.BufferGeometry();
  busGeo.setIndex(busIdx);
  busGeo.setAttribute("position", new THREE.Float32BufferAttribute(busPos, 3));
  busGeo.setAttribute("aNext", new THREE.Float32BufferAttribute(busNext, 3));
  busGeo.setAttribute("aSide", new THREE.Float32BufferAttribute(busSide, 1));
  busGeo.setAttribute("aWidth", new THREE.Float32BufferAttribute(busWidth, 1));
  busGeo.setAttribute("aLayerProgress", new THREE.Float32BufferAttribute(busProg, 1));
  busGeo.setAttribute("aPhase", new THREE.Float32BufferAttribute(busPhase, 1));
  busGeo.setAttribute("aWeight", new THREE.Float32BufferAttribute(busWeight, 1));
  const busMat = createRibbonMaterial(
    palette,
    ctx.viewportHeight,
    palette.isDark ? palette.borderStrong : LIGHT_JEWEL.slateFrame,
    palette.isDark ? palette.primary : LIGHT_JEWEL.teal,
    palette.isDark ? palette.warning : LIGHT_JEWEL.gold
  );
  const busRibbons = new THREE.Mesh(busGeo, busMat);

  // Curved causal attention arcs across Q/K/V slabs.
  const attnPos: number[] = [];
  const attnNext: number[] = [];
  const attnSide: number[] = [];
  const attnWidth: number[] = [];
  const attnProg: number[] = [];
  const attnPhase: number[] = [];
  const attnWeight: number[] = [];
  const attnIdx: number[] = [];
  const xAttn = stageX[1] - 20;
  for (let i = 0; i < 8; i += 1) {
    const y0 = (i - 3.5) * 9.5;
    for (let target = 0; target < 8; target += 1) {
      if (target > i || (i + target) % 2 !== 0) continue;
      const y1 = (target - 3.5) * 9.5;
      const p0 = new THREE.Vector3(xAttn + 4, y0, -34);
      const p2 = new THREE.Vector3(xAttn + 4, y1, 34);
      const ctrl = new THREE.Vector3(xAttn + 18 + Math.abs(i - target) * 4.5, (y0 + y1) * 0.5, 0);
      const pts: THREE.Vector3[] = [];
      for (let k = 0; k <= 8; k += 1) {
        pts.push(evalQuadBezier(p0, ctrl, p2, k / 8, new THREE.Vector3()));
      }
      appendVolumetricRibbon(
        attnPos, attnNext, attnSide, attnWidth, attnProg, attnPhase, attnWeight, attnIdx,
        pts, 0.95, deterministicHash(i * 11 + target * 7), 0.72, 0.16, 0.34
      );
    }
  }
  const attnGeo = new THREE.BufferGeometry();
  attnGeo.setIndex(attnIdx);
  attnGeo.setAttribute("position", new THREE.Float32BufferAttribute(attnPos, 3));
  attnGeo.setAttribute("aNext", new THREE.Float32BufferAttribute(attnNext, 3));
  attnGeo.setAttribute("aSide", new THREE.Float32BufferAttribute(attnSide, 1));
  attnGeo.setAttribute("aWidth", new THREE.Float32BufferAttribute(attnWidth, 1));
  attnGeo.setAttribute("aLayerProgress", new THREE.Float32BufferAttribute(attnProg, 1));
  attnGeo.setAttribute("aPhase", new THREE.Float32BufferAttribute(attnPhase, 1));
  attnGeo.setAttribute("aWeight", new THREE.Float32BufferAttribute(attnWeight, 1));
  const attnMat = createRibbonMaterial(
    palette,
    ctx.viewportHeight,
    palette.isDark ? palette.incoming : LIGHT_JEWEL.cobalt,
    palette.isDark ? palette.mutual : LIGHT_JEWEL.indigo,
    palette.isDark ? palette.primary : LIGHT_JEWEL.teal
  );
  const attentionArcs = new THREE.Mesh(attnGeo, attnMat);

  // Clean hairline architectural frames + zoom-revealed grid planes.
  const frameGeo = new THREE.BufferGeometry();
  frameGeo.setAttribute("position", new THREE.Float32BufferAttribute(frameVerts, 3));
  const frameMat = new THREE.LineBasicMaterial({
    color: palette.isDark ? palette.borderSubtle.clone() : LIGHT_JEWEL.slateWire.clone(),
    transparent: true,
    opacity: palette.isDark ? 0.52 : 0.48,
  });
  const stageFrames = new THREE.LineSegments(frameGeo, frameMat);

  const gridGeo = new THREE.BufferGeometry();
  gridGeo.setAttribute("position", new THREE.Float32BufferAttribute(zoomGridVerts, 3));
  const gridMat = new THREE.ShaderMaterial({
    vertexShader: ML_ZOOM_GRID_VERTEX_SHADER,
    fragmentShader: ML_ZOOM_GRID_FRAGMENT_SHADER,
    uniforms: {
      uColor: { value: palette.isDark ? palette.borderStrong.clone() : LIGHT_JEWEL.slateFrame.clone() },
      uIsDark: { value: palette.isDark ? 1 : 0 },
    },
    transparent: true,
    depthWrite: false,
  });
  const zoomGridLines = new THREE.LineSegments(gridGeo, gridMat);

  const floorGrid = createFloorGridLines(-82, 620, 260, 14, palette);

  // Signal packets pool riding the Residual Stream and inter-stage conduits.
  const packetGeo = new THREE.SphereGeometry(1.65, 14, 12);
  const packetMat = new THREE.MeshBasicMaterial({
    color: 0xffffff,
    transparent: true,
    opacity: palette.isDark ? 0.92 : 0.98,
    toneMapped: false,
    blending: palette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending,
    depthWrite: false,
  });
  const activePackets = packetPaths.slice(0, Math.min(SIGNAL_PACKET_COUNT, packetPaths.length));
  const signalPackets = new THREE.InstancedMesh(packetGeo, packetMat, activePackets.length);
  for (let i = 0; i < activePackets.length; i += 1) {
    signalPackets.setColorAt(i, activePackets[i].baseColor);
    dummy.position.copy(activePackets[i].p0);
    dummy.scale.setScalar(0.8);
    dummy.updateMatrix();
    signalPackets.setMatrixAt(i, dummy.matrix);
  }
  signalPackets.instanceMatrix.needsUpdate = true;
  if (signalPackets.instanceColor) signalPackets.instanceColor.needsUpdate = true;

  group.add(
    floorGrid,
    stageFrames,
    zoomGridLines,
    hexShieldRing,
    busRibbons,
    attentionArcs,
    boxInstanced,
    hexInstanced,
    signalPackets
  );

  let currentPalette = ctx.palette;
  let selectedStage = -1;
  let internalWaveStart = 0;
  let internalWaveTarget: number | null = null;
  let lastSeenWaveMs = -1;
  const dissect = [0, 0, 0, 0, 0];
  const tmpDummy = new THREE.Object3D();
  const tmpPos = new THREE.Vector3();
  const tmpColor = new THREE.Color();
  const tmpEmerald = new THREE.Color("#059669");

  const defaultCamera: SceneCameraPresetView = {
    position: new THREE.Vector3(32, 78, 415),
    target: new THREE.Vector3(0, -4, 0),
    minDistance: 64,
    maxDistance: 860,
  };

  return {
    group,
    boundingRadius: 270,
    defaultCamera,

    triggerPulse(targetedNorm: number | null, nowMs: number) {
      internalWaveStart = nowMs;
      internalWaveTarget = targetedNorm;
      lastSeenWaveMs = nowMs;
    },

    update(dt: number, elapsed: number, state: SceneRuntimeState) {
      const clampedDt = Math.min(Math.max(dt, 0.001), 0.1);
      const ease = 1 - Math.exp(-7.2 * clampedDt);
      const isDark = currentPalette.isDark;

      if (state.waveStartMs !== lastSeenWaveMs && state.waveStartMs > 0) {
        internalWaveStart = state.waveStartMs;
        internalWaveTarget = state.waveTargetedNorm;
        lastSeenWaveMs = state.waveStartMs;
      }

      const liveStageIdx =
        state.livePulseEnabled && state.liveStage ? STAGE_TO_ML_LAYER[state.liveStage] : null;

      // Smoothly dissect internal sub-slabs when a stage is selected or camera zooms close.
      const zoomDissect = state.camDist < 120 ? 0.85 : state.camDist < 175 ? 0.34 : 0.0;
      for (let s = 0; s < 5; s += 1) {
        const target = selectedStage === s ? 1.0 : zoomDissect;
        dissect[s] += (target - dissect[s]) * ease;
      }

      const waveStart = internalWaveStart > 0 ? internalWaveStart : state.waveStartMs;
      const waveElapsed = Math.max(0, (state.nowMs - waveStart) * 0.001);
      let waveProgress: number;
      if (internalWaveTarget !== null && waveElapsed < 1.8) {
        waveProgress = Math.max(-0.15, internalWaveTarget - 0.14) + (waveElapsed / 1.8) * 0.34;
      } else {
        const period = 4.6;
        waveProgress =
          waveElapsed < 1.85
            ? -0.15 + (waveElapsed / 1.85) * 1.35
            : -0.15 + ((waveElapsed % period) / 1.9) * 1.35;
      }

      busMat.uniforms.uTime.value = elapsed;
      busMat.uniforms.uWaveProgress.value = waveProgress;
      attnMat.uniforms.uTime.value = elapsed;
      attnMat.uniforms.uWaveProgress.value = waveProgress;

      // Subtle living breath on PolicyGate outer frame ring.
      hexShieldRing.rotation.x = Math.PI / 6 + Math.sin(elapsed * 0.35) * 0.08;

      for (let i = 0; i < activePackets.length; i += 1) {
        const p = activePackets[i];
        const localWave = (waveProgress - p.segStart) / Math.max(0.01, p.segEnd - p.segStart);
        const tAmbient = (elapsed * 0.25 + p.phaseOffset) % 1;
        const useWave = localWave >= -0.05 && localWave <= 1.05;
        const t = useWave ? Math.max(0, Math.min(1, localWave)) : tAmbient;
        evalQuadBezier(p.p0, p.ctrl, p.p2, t, tmpPos);
        tmpDummy.position.copy(tmpPos);
        tmpDummy.scale.setScalar(useWave ? 1.32 : 0.72);
        tmpDummy.rotation.set(0, 0, 0);
        tmpDummy.updateMatrix();
        signalPackets.setMatrixAt(i, tmpDummy.matrix);

        tmpColor.copy(p.baseColor).lerp(SHARED_WHITE, useWave ? (isDark ? 0.26 : 0.2) : 0.12);
        if (isDark) {
          if (useWave) tmpColor.multiplyScalar(1.14);
          clampColorHdr(tmpColor, DARK_HDR_CAP);
        }
        signalPackets.setColorAt(i, tmpColor);
      }
      signalPackets.instanceMatrix.needsUpdate = true;
      if (signalPackets.instanceColor) signalPackets.instanceColor.needsUpdate = true;

      for (let i = 0; i < boxMetas.length; i += 1) {
        const m = boxMetas[i];
        const dFactor = dissect[m.stage];
        const stageNorm = m.stage / (TRANSFORMER_LAYERS.length - 1);
        const cellNorm = stageNorm + (m.subIndex - 0.5) * 0.12;
        const waveHit = Math.exp(-Math.pow((cellNorm - waveProgress) * 10.5, 2));
        const isSelected = selectedStage === m.stage;
        const isLive = liveStageIdx === m.stage;
        const boost = m.isCausalMask
          ? 0
          : Math.min(1.0, waveHit * 0.92 + (isSelected ? 0.35 : 0) + (isLive ? 0.32 : 0));

        // Fix Dark Mode FFN glare: keep dense SwiGLU white lerp minimal and HDR <= 1.16.
        const isDenseFfn = m.stage === 2;
        const whiteMix = isDark ? boost * (isDenseFfn ? 0.12 : 0.2) : boost * 0.18;
        tmpColor.copy(m.baseColor).lerp(SHARED_WHITE, whiteMix);
        if (isDark) {
          const hdrGain = 1.0 + boost * (isDenseFfn ? 0.14 : 0.16);
          tmpColor.multiplyScalar(Math.min(DARK_HDR_CAP, hdrGain));
          clampColorHdr(tmpColor, DARK_HDR_CAP);
        }
        boxInstanced.setColorAt(i, tmpColor);

        if (m.isLogitBar) {
          const surge = 1 + waveHit * (0.45 + (m.logitSeed ?? 0.5) * 0.65);
          const nextH = m.baseScale.y * surge;
          tmpDummy.position.set(
            m.basePos.x + m.dissectOffset.x * dFactor,
            -30 + nextH * 0.5 + m.dissectOffset.y * dFactor,
            m.basePos.z + m.dissectOffset.z * dFactor
          );
          tmpDummy.scale.set(m.baseScale.x, nextH, m.baseScale.z);
        } else {
          tmpDummy.position.set(
            m.basePos.x + m.dissectOffset.x * dFactor,
            m.basePos.y + m.dissectOffset.y * dFactor,
            m.basePos.z + m.dissectOffset.z * dFactor
          );
          tmpDummy.scale.copy(m.baseScale);
        }
        tmpDummy.rotation.set(0, 0, 0);
        tmpDummy.updateMatrix();
        boxInstanced.setMatrixAt(i, tmpDummy.matrix);
      }
      if (boxInstanced.instanceColor) boxInstanced.instanceColor.needsUpdate = true;
      boxInstanced.instanceMatrix.needsUpdate = true;

      for (let i = 0; i < hexMetas.length; i += 1) {
        const m = hexMetas[i];
        const dFactor = dissect[3];
        const waveHit = Math.exp(-Math.pow((0.75 + (m.subIndex - 0.5) * 0.1 - waveProgress) * 10.0, 2));
        const isSelected = selectedStage === 3;
        const isLive = liveStageIdx === 3;
        const scan = Math.min(1, waveHit + (isSelected || isLive ? 0.42 : 0));
        tmpColor.copy(m.baseColor).lerp(
          isDark ? currentPalette.primary : tmpEmerald,
          scan * (isDark ? 0.66 : 0.62)
        );
        if (isDark) {
          tmpColor.multiplyScalar(Math.min(DARK_HDR_CAP, 1.0 + scan * 0.16));
          clampColorHdr(tmpColor, DARK_HDR_CAP);
        }
        hexInstanced.setColorAt(i, tmpColor);

        tmpDummy.position.set(
          m.basePos.x + m.dissectOffset.x * dFactor,
          m.basePos.y + m.dissectOffset.y * dFactor,
          m.basePos.z + m.dissectOffset.z * dFactor
        );
        tmpDummy.scale.copy(m.baseScale);
        tmpDummy.rotation.set(0, 0, 0);
        tmpDummy.updateMatrix();
        hexInstanced.setMatrixAt(i, tmpDummy.matrix);
      }
      if (hexInstanced.instanceColor) hexInstanced.instanceColor.needsUpdate = true;
      hexInstanced.instanceMatrix.needsUpdate = true;
    },

    applyTheme(nextPalette: ThemePalette) {
      currentPalette = nextPalette;
      applyLightRigTheme(lightRig, nextPalette);

      for (let i = 0; i < boxMetas.length; i += 1) {
        boxMetas[i].baseColor = transformerBaseColor(boxMetas[i], nextPalette);
      }
      for (let i = 0; i < hexMetas.length; i += 1) {
        hexMetas[i].baseColor = transformerBaseColor(hexMetas[i], nextPalette);
      }

      boxMat.roughness = nextPalette.isDark ? 0.28 : 0.26;
      boxMat.metalness = nextPalette.isDark ? 0.16 : 0.05;
      boxMat.clearcoat = nextPalette.isDark ? 0.5 : 0.48;
      boxMat.opacity = nextPalette.isDark ? 0.9 : 0.98;
      boxFresnel.uIsDark.value = nextPalette.isDark ? 1 : 0;
      boxFresnel.uRimColor.value.copy(nextPalette.isDark ? nextPalette.primary : LIGHT_JEWEL.slateFrame);
      boxFresnel.uRimStrength.value = nextPalette.isDark ? 0.26 : 0.09;

      hexMat.roughness = nextPalette.isDark ? 0.22 : 0.26;
      hexMat.metalness = nextPalette.isDark ? 0.26 : 0.06;
      hexMat.clearcoat = nextPalette.isDark ? 0.68 : 0.48;
      hexMat.opacity = nextPalette.isDark ? 0.92 : 0.98;
      hexFresnel.uIsDark.value = nextPalette.isDark ? 1 : 0;
      hexFresnel.uRimColor.value.copy(nextPalette.isDark ? nextPalette.warning : LIGHT_JEWEL.gold);
      hexFresnel.uRimStrength.value = nextPalette.isDark ? 0.3 : 0.1;

      hexRingMat.color.copy(nextPalette.isDark ? nextPalette.warning : LIGHT_JEWEL.gold);
      hexRingMat.opacity = nextPalette.isDark ? 0.34 : 0.42;

      busMat.uniforms.uIsDark.value = nextPalette.isDark ? 1 : 0;
      busMat.uniforms.uBaseColor.value.copy(nextPalette.isDark ? nextPalette.borderStrong : LIGHT_JEWEL.slateFrame);
      busMat.uniforms.uPulseColor.value.copy(nextPalette.isDark ? nextPalette.primary : LIGHT_JEWEL.teal);
      busMat.uniforms.uPolicyColor.value.copy(nextPalette.isDark ? nextPalette.warning : LIGHT_JEWEL.gold);
      busMat.blending = nextPalette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending;

      attnMat.uniforms.uIsDark.value = nextPalette.isDark ? 1 : 0;
      attnMat.uniforms.uBaseColor.value.copy(nextPalette.isDark ? nextPalette.incoming : LIGHT_JEWEL.cobalt);
      attnMat.uniforms.uPulseColor.value.copy(nextPalette.isDark ? nextPalette.mutual : LIGHT_JEWEL.indigo);
      attnMat.uniforms.uPolicyColor.value.copy(nextPalette.isDark ? nextPalette.primary : LIGHT_JEWEL.teal);
      attnMat.blending = nextPalette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending;

      frameMat.color.copy(nextPalette.isDark ? nextPalette.borderSubtle : LIGHT_JEWEL.slateWire);
      frameMat.opacity = nextPalette.isDark ? 0.52 : 0.48;
      gridMat.uniforms.uColor.value.copy(nextPalette.isDark ? nextPalette.borderStrong : LIGHT_JEWEL.slateFrame);
      gridMat.uniforms.uIsDark.value = nextPalette.isDark ? 1 : 0;
      floorGrid.material.color.copy(nextPalette.isDark ? nextPalette.borderSubtle : LIGHT_JEWEL.slateMask);
      floorGrid.material.opacity = nextPalette.isDark ? 0.16 : 0.34;

      packetMat.opacity = nextPalette.isDark ? 0.92 : 0.98;
      packetMat.blending = nextPalette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending;
      for (let i = 0; i < activePackets.length; i += 1) {
        const p = activePackets[i];
        if (nextPalette.isDark) {
          p.baseColor.copy(
            p.segStart === 0 && p.segEnd === 1
              ? nextPalette.primary
              : p.segStart > 0.45 && p.segEnd < 0.85
                ? nextPalette.warning
                : p.segEnd >= 0.95
                  ? nextPalette.outgoing
                  : nextPalette.primary
          );
        } else {
          p.baseColor.copy(
            p.segStart === 0 && p.segEnd === 1
              ? LIGHT_JEWEL.cerulean
              : p.segStart > 0.45 && p.segEnd < 0.85
                ? LIGHT_JEWEL.gold
                : p.segEnd >= 0.95
                  ? LIGHT_JEWEL.emerald
                  : LIGHT_JEWEL.teal
          );
        }
      }
    },

    onResize(_width: number, height: number) {
      const vh = Math.max(1, height);
      busMat.uniforms.uViewportHeight.value = vh;
      attnMat.uniforms.uViewportHeight.value = vh;
    },

    onPointerPick(
      _clientX: number,
      _clientY: number,
      _rect: DOMRect,
      _camera: THREE.PerspectiveCamera,
      raycaster: THREE.Raycaster
    ): SceneSelectResult {
      const hits = raycaster.intersectObjects([boxInstanced, hexInstanced], false);
      if (hits.length > 0 && hits[0].instanceId !== undefined) {
        const isHex = hits[0].object === hexInstanced;
        const meta = isHex ? hexMetas[hits[0].instanceId] : boxMetas[hits[0].instanceId];
        const stageIdx = meta?.stage ?? 0;
        const layer = TRANSFORMER_LAYERS[stageIdx];
        if (layer) {
          selectedStage = stageIdx;
          ctx.onMlLayerSelect?.(layer);
          const center = layerCenters[stageIdx];
          return {
            kind: "ml",
            mlLayer: layer,
            focusPosition: center.clone(),
            focusDistance: stageIdx === 2 ? 158 : 138,
          };
        }
      }
      selectedStage = -1;
      ctx.onMlLayerSelect?.(null);
      return { kind: "none", mlLayer: null };
    },

    getProjectedLabels(state: SceneRuntimeState): ProjectedLabelCandidate[] {
      if (state.zenMode || !state.showLabels) return [];
      const activePalette = currentPalette;
      const showSub = state.camDist < 235;
      const liveIdx =
        state.livePulseEnabled && state.liveStage ? STAGE_TO_ML_LAYER[state.liveStage] : null;
      const lightStageHex = ["#0284c7", "#4f46e5", "#6d28d9", "#d97706", "#059669"];
      const out: ProjectedLabelCandidate[] = [];

      for (let i = 0; i < TRANSFORMER_LAYERS.length; i += 1) {
        const layer = TRANSFORMER_LAYERS[i];
        const tint = activePalette.isDark
          ? i === 3
            ? `#${activePalette.warning.getHexString()}`
            : i === 0
              ? `#${activePalette.incoming.getHexString()}`
              : i === 2
                ? `#${activePalette.mutual.getHexString()}`
                : `#${activePalette.primary.getHexString()}`
          : lightStageHex[i];
        out.push({
          text: state.isFa ? layer.nameFa : layer.name,
          sub: showSub ? (state.isFa ? layer.subtitleFa : layer.subtitle) : undefined,
          pos: new THREE.Vector3(layerCenters[i].x, layerHeaderHeights[i], 0),
          isFocus: selectedStage === i || liveIdx === i,
          alwaysKeep: true,
          clampToViewport: true,
          tint,
        });
      }

      // Live token rail labels when zoomed comfortably onto the input pipeline.
      if (state.camDist < 340) {
        const railTint = activePalette.isDark
          ? `#${activePalette.incoming.getHexString()}`
          : "#0284c7";
        for (const rail of TRANSFORMER_TOKEN_RAILS) {
          out.push({
            text: rail.tag,
            pos: new THREE.Vector3(stageX[0] - 24, rail.rowY, 44),
            isFocus: false,
            alwaysKeep: false,
            clampToViewport: true,
            tint: railTint,
          });
        }
      }
      return out;
    },

    getCameraPreset(preset: CameraPreset): SceneCameraPresetView {
      if (preset === "wide") {
        return {
          position: new THREE.Vector3(20, 98, 505),
          target: new THREE.Vector3(0, -4, 0),
          minDistance: 64,
          maxDistance: 880,
        };
      }
      if (preset === "tunnel") {
        // Glide just above and offset from the Residual Stream corridor, clear of Stage 0 slabs.
        return {
          position: new THREE.Vector3(-278, 38, 66),
          target: new THREE.Vector3(195, -8, -4),
          minDistance: 52,
          maxDistance: 860,
        };
      }
      return {
        position: new THREE.Vector3(165, 118, 365),
        target: new THREE.Vector3(0, -2, 0),
        minDistance: 64,
        maxDistance: 860,
      };
    },

    dispose() {
      disposeObjectTree(group);
    },
  };
}

/* ============================================================================
 * 2. BIO-CORTICAL CONNECTOME (5 anatomical lobes, 1,800 micro-star neurons,
 *    dual-pass white-matter tracts, close-zoom pyramidal somas & World Cleave)
 * ============================================================================ */

function prefersReducedMotionLocal(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

const CORTICAL_LAYERS: readonly MlLayerInfo[] = [
  {
    id: "sensory",
    name: "Frontal Input Cortex",
    nameFa: "قشر ورودی حسی",
    subtitle: "Occipital · 360 neurons",
    subtitleFa: "ورودی · ۳۶۰ نورون",
    neuronCount: 360,
    role: "Bilateral input cortex transducing prompt tokens and multimodal signals into synchronized cortical spike trains.",
    roleFa: "قشر ورودی دوطرفه که توکن‌ها و سیگنال‌های چندوجهی را به قطار پالس عصبی هم‌گام تبدیل می‌کند.",
    stageIndex: 0,
  },
  {
    id: "prefrontal",
    name: "Prefrontal Attention",
    nameFa: "توجه پیش‌پیشانی",
    subtitle: "Executive · 380 neurons",
    subtitleFa: "اجرایی · ۳۸۰ نورون",
    neuronCount: 380,
    role: "Anterior executive lobe coordinating goal decomposition, context routing, and cross-hemispheric working focus.",
    roleFa: "لوب اجرایی قدامی مسئول تجزیه هدف، مسیریابی زمینه و تمرکز کاری میان دو نیم‌کره.",
    stageIndex: 1,
  },
  {
    id: "hippocampus",
    name: "Temporal Hippocampus",
    nameFa: "هیپوکامپ حافظه",
    subtitle: "Limbic · 370 neurons",
    subtitleFa: "لیمبیک · ۳۷۰ نورون",
    neuronCount: 370,
    role: "Deep bilateral temporal memory hub retrieving grounded episodes, semantic vectors, and long-horizon context.",
    roleFa: "هسته عمیق حافظه گیجگاهی برای بازیابی رخدادهای مستند، بردارهای معنایی و زمینه بلندمدت.",
    stageIndex: 2,
  },
  {
    id: "sentinel_core",
    name: "PolicyGate Thalamus",
    nameFa: "تالاموس PolicyGate",
    subtitle: "Sentinel Gate · 310 neurons",
    subtitleFa: "گیت امن · ۳۱۰ نورون",
    neuronCount: 310,
    role: "Amber central thalamic relay evaluating risk invariants and halting unsafe motor discharges before execution.",
    roleFa: "رله مرکزی کهربایی تالاموس برای ارزیابی ریسک و مهار فرمان‌های ناامن پیش از اجرا.",
    stageIndex: 3,
  },
  {
    id: "motor",
    name: "Motor / Tool Cortex",
    nameFa: "قشر حرکتی / ابزار",
    subtitle: "Superior · 380 neurons",
    subtitleFa: "فوقانی · ۳۸۰ نورون",
    neuronCount: 380,
    role: "Superior cortical motor strip converting verified intent into structured tool invocations and response tokens.",
    roleFa: "نوار حرکتی فوقانی برای تبدیل قصد تاییدشده به فراخوانی ساختاریافته ابزارها و پاسخ نهایی.",
    stageIndex: 4,
  },
];

const CORTICAL_LOBE_SPECS = [
  {
    center: new THREE.Vector3(-150, 14, 0),
    cleaveOffset: new THREE.Vector3(-92, 6, 0),
    radii: new THREE.Vector3(56, 54, 68),
    count: 360,
    somas: 46,
    labelOffY: 70,
  },
  {
    center: new THREE.Vector3(148, 24, 0),
    cleaveOffset: new THREE.Vector3(96, 12, 0),
    radii: new THREE.Vector3(58, 55, 68),
    count: 380,
    somas: 48,
    labelOffY: 72,
  },
  {
    center: new THREE.Vector3(-10, -38, 0),
    cleaveOffset: new THREE.Vector3(-12, -78, 0),
    radii: new THREE.Vector3(78, 34, 84),
    count: 370,
    somas: 48,
    labelOffY: -50,
  },
  {
    center: new THREE.Vector3(2, 14, 0),
    cleaveOffset: new THREE.Vector3(0, -18, -88),
    radii: new THREE.Vector3(38, 32, 40),
    count: 310,
    somas: 40,
    labelOffY: 48,
  },
  {
    center: new THREE.Vector3(16, 78, 0),
    cleaveOffset: new THREE.Vector3(14, 72, 0),
    radii: new THREE.Vector3(74, 30, 64),
    count: 380,
    somas: 48,
    labelOffY: 48,
  },
] as const;

function corticalLobeColor(lobeIdx: number, palette: ThemePalette): THREE.Color {
  if (palette.isDark) {
    if (lobeIdx === 0) return palette.incoming.clone();
    if (lobeIdx === 1) return palette.mutual.clone();
    if (lobeIdx === 2) return palette.primary.clone();
    if (lobeIdx === 3) return palette.warning.clone();
    return palette.outgoing.clone();
  }
  const lightPalette = [
    LIGHT_JEWEL.cerulean,
    LIGHT_JEWEL.indigo,
    LIGHT_JEWEL.amethyst,
    LIGHT_JEWEL.gold,
    LIGHT_JEWEL.emerald,
  ];
  return lightPalette[lobeIdx].clone();
}

function corticalLabelHex(lobeIdx: number, palette: ThemePalette): string {
  if (palette.isDark) return `#${corticalLobeColor(lobeIdx, palette).getHexString()}`;
  return ["#0369a1", "#4338ca", "#6d28d9", "#b45309", "#047857"][lobeIdx];
}

function buildCorticalScene(ctx: MlSceneContext): SceneController {
  const palette = ctx.palette;
  const group = new THREE.Group();
  const lightRig = createSceneLightRig(group, palette);

  // Subtle translucent dual-hemisphere outer brain contour framing.
  const brainShellGroup = new THREE.Group();
  const hemiSphereGeo = new THREE.IcosahedronGeometry(1, 3);
  const hemiWireGeo = new THREE.WireframeGeometry(hemiSphereGeo);
  hemiSphereGeo.dispose();
  const hemiWireMat = new THREE.LineBasicMaterial({
    color: palette.isDark ? palette.borderSubtle.clone() : LIGHT_JEWEL.slateMask.clone(),
    transparent: true,
    opacity: palette.isDark ? 0.1 : 0.2,
    depthWrite: false,
  });
  for (const hemi of [-1, 1]) {
    const hemiWire = new THREE.LineSegments(hemiWireGeo, hemiWireMat);
    hemiWire.scale.set(214, 108, 74);
    hemiWire.position.set(2, 10, hemi * 54);
    brainShellGroup.add(hemiWire);
  }
  group.add(brainShellGroup);

  // Per-lobe groups enabling crisp World Cleave dissection on click.
  interface LobeBundle {
    group: THREE.Group;
    pickMesh: THREE.Mesh;
    neuronGeo: THREE.BufferGeometry;
    neuronMat: THREE.ShaderMaterial;
    contourMat: THREE.LineBasicMaterial;
    somaMesh: THREE.InstancedMesh<THREE.ConeGeometry, THREE.MeshPhysicalMaterial>;
    somaMat: THREE.MeshPhysicalMaterial;
    somaFresnel: FresnelUniforms;
    heartbeatRing: THREE.Mesh<THREE.TorusGeometry, THREE.MeshBasicMaterial>;
    heartbeatMat: THREE.MeshBasicMaterial;
    worldPoints: THREE.Vector3[];
    curPos: THREE.Vector3;
    curScale: number;
    curOpacity: number;
    actSmooth: number;
    baseCount: number;
  }

  const pickMat = new THREE.MeshBasicMaterial({ visible: false });
  // Refined delicate pyramidal neuron somas (~45% smaller than previous cones).
  const somaGeo = new THREE.ConeGeometry(0.95, 2.25, 4);
  const lobeContourBase = new THREE.IcosahedronGeometry(1, 1);
  const lobeContourWireGeo = new THREE.WireframeGeometry(lobeContourBase);
  lobeContourBase.dispose();
  const lobeBundles: LobeBundle[] = [];
  const lobePickMeshes: THREE.Mesh[] = [];
  const upVec = new THREE.Vector3(0, 1, 0);
  const quatTmp = new THREE.Quaternion();
  const dummy = new THREE.Object3D();

  for (let lobeIdx = 0; lobeIdx < CORTICAL_LOBE_SPECS.length; lobeIdx += 1) {
    const spec = CORTICAL_LOBE_SPECS[lobeIdx];
    const lobeGroup = new THREE.Group();
    const baseCol = corticalLobeColor(lobeIdx, palette);

    const positions = new Float32Array(spec.count * 3);
    const colors = new Float32Array(spec.count * 3);
    const sizes = new Float32Array(spec.count);
    const seeds = new Float32Array(spec.count);
    const worldPoints: THREE.Vector3[] = [];
    const localPoints: THREE.Vector3[] = [];

    for (let i = 0; i < spec.count; i += 1) {
      const seed = lobeIdx * 1000 + i;
      const u = deterministicHash(seed * 1.13 + 0.7);
      const v = deterministicHash(seed * 2.71 + 1.9);
      const w = deterministicHash(seed * 4.37 + 3.1);

      const theta = u * Math.PI * 2;
      const phi = Math.acos(2 * v - 1);
      const shell = lobeIdx === 3 ? 0.34 + Math.pow(w, 0.45) * 0.66 : 0.44 + Math.pow(w, 0.32) * 0.56;

      const sinPhi = Math.sin(phi);
      let nx = sinPhi * Math.cos(theta) * spec.radii.x * shell;
      let ny = Math.cos(phi) * spec.radii.y * shell;
      let nz = sinPhi * Math.sin(theta) * spec.radii.z * shell;

      // Sculpted gyri/sulci cortical folds for authentic cerebral silhouette.
      const fold = 1.0 + 0.085 * Math.sin(nx * 0.13 + ny * 0.11) * Math.cos(nz * 0.12);
      nx *= fold;
      ny *= fold;

      // Crisp longitudinal fissure dividing left and right hemispheres.
      if (lobeIdx !== 3) {
        const hemiSign = nz >= 0 ? 1 : -1;
        nz = hemiSign * (Math.abs(nz) + 8.5);
      }

      positions[i * 3] = nx;
      positions[i * 3 + 1] = ny;
      positions[i * 3 + 2] = nz;

      const jitter = 0.88 + deterministicHash(seed * 5.9) * 0.24;
      colors[i * 3] = Math.min(1, baseCol.r * jitter);
      colors[i * 3 + 1] = Math.min(1, baseCol.g * jitter);
      colors[i * 3 + 2] = Math.min(1, baseCol.b * jitter);

      // Refined micro-star sizing (no oversized ring blobs).
      sizes[i] = 2.0 + deterministicHash(seed * 8.1) * 1.9;
      seeds[i] = deterministicHash(seed * 3.7);

      const lp = new THREE.Vector3(nx, ny, nz);
      localPoints.push(lp);
      worldPoints.push(lp.clone().add(spec.center));
    }

    const neuronGeo = new THREE.BufferGeometry();
    neuronGeo.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    neuronGeo.setAttribute("aColor", new THREE.BufferAttribute(colors, 3));
    neuronGeo.setAttribute("aSize", new THREE.BufferAttribute(sizes, 1));
    neuronGeo.setAttribute("aSeed", new THREE.BufferAttribute(seeds, 1));

    const neuronMat = new THREE.ShaderMaterial({
      vertexShader: CORTICAL_NODE_VERTEX_SHADER,
      fragmentShader: CORTICAL_NODE_FRAGMENT_SHADER,
      uniforms: {
        uTime: { value: 0 },
        uPixelRatio: { value: Math.min(ctx.pixelRatio || 1, 2) },
        uIsDark: { value: palette.isDark ? 1 : 0 },
        uActivation: { value: 0 },
        uOpacity: { value: 1 },
      },
      transparent: true,
      depthWrite: false,
      blending: palette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending,
    });
    const neuronPoints = new THREE.Points(neuronGeo, neuronMat);

    const contourMat = new THREE.LineBasicMaterial({
      color: palette.isDark ? baseCol.clone().lerp(palette.borderSubtle, 0.4) : LIGHT_JEWEL.slateWire.clone(),
      transparent: true,
      opacity: palette.isDark ? 0.16 : 0.2,
      depthWrite: false,
    });
    const contourWire = new THREE.LineSegments(lobeContourWireGeo, contourMat);
    contourWire.scale.copy(spec.radii).multiplyScalar(1.04);

    // Close-zoom pooled 3D pyramidal neuron somas inside each lobe.
    const somaMat = new THREE.MeshPhysicalMaterial({
      color: baseCol,
      roughness: 0.28,
      metalness: palette.isDark ? 0.18 : 0.06,
      clearcoat: 0.55,
      transparent: true,
      opacity: 0.0,
    });
    const somaFresnel = attachFresnelRim(somaMat, `azark-ml-cort-soma-${lobeIdx}`, palette, 0.28, 0.09, 2.5);
    const somaMesh = new THREE.InstancedMesh(somaGeo, somaMat, spec.somas);
    somaMesh.visible = false;
    for (let s = 0; s < spec.somas; s += 1) {
      const lp = localPoints[Math.floor((s / spec.somas) * localPoints.length)];
      const dir = lp.clone().normalize();
      quatTmp.setFromUnitVectors(upVec, dir);
      dummy.position.copy(lp);
      dummy.quaternion.copy(quatTmp);
      dummy.scale.setScalar(0.62 + deterministicHash(lobeIdx * 97 + s * 13) * 0.30);
      dummy.updateMatrix();
      somaMesh.setMatrixAt(s, dummy.matrix);
    }
    somaMesh.instanceMatrix.needsUpdate = true;

    // Calibrated heartbeat telemetry ring revealed on dissected lobe selection.
    const ringRadius = Math.max(spec.radii.x, spec.radii.y) * 1.16;
    const heartbeatGeo = new THREE.TorusGeometry(ringRadius, 0.65, 8, 64);
    const heartbeatMat = new THREE.MeshBasicMaterial({
      color: baseCol,
      transparent: true,
      opacity: 0.0,
      depthWrite: false,
    });
    const heartbeatRing = new THREE.Mesh(heartbeatGeo, heartbeatMat);
    heartbeatRing.visible = false;

    const pickGeo = new THREE.SphereGeometry(1, 14, 12);
    const pickMesh = new THREE.Mesh(pickGeo, pickMat);
    pickMesh.scale.copy(spec.radii).multiplyScalar(1.08);
    pickMesh.userData.lobeIdx = lobeIdx;
    lobePickMeshes.push(pickMesh);

    lobeGroup.position.copy(spec.center);
    lobeGroup.add(contourWire, neuronPoints, somaMesh, heartbeatRing, pickMesh);
    group.add(lobeGroup);

    lobeBundles.push({
      group: lobeGroup,
      pickMesh,
      neuronGeo,
      neuronMat,
      contourMat,
      somaMesh,
      somaMat,
      somaFresnel,
      heartbeatRing,
      heartbeatMat,
      worldPoints,
      curPos: spec.center.clone(),
      curScale: 1,
      curOpacity: 1,
      actSmooth: 0,
      baseCount: spec.count,
    });
  }

  // Amber PolicyGate Thalamus: subtle translucent hairline sphere + dense warm amber micro-neuron cluster.
  const thalamusSphereBase = new THREE.SphereGeometry(16, 14, 10);
  const thalamusWireGeo = new THREE.WireframeGeometry(thalamusSphereBase);
  thalamusSphereBase.dispose();
  const thalamusWireMat = new THREE.LineBasicMaterial({
    color: corticalLobeColor(3, palette),
    transparent: true,
    opacity: palette.isDark ? 0.24 : 0.34,
    depthWrite: false,
  });
  const thalamusCore = new THREE.LineSegments(thalamusWireGeo, thalamusWireMat);

  const thalClusterCount = 140;
  const thalPos = new Float32Array(thalClusterCount * 3);
  const thalCols = new Float32Array(thalClusterCount * 3);
  const thalSizes = new Float32Array(thalClusterCount);
  const thalSeeds = new Float32Array(thalClusterCount);
  const thalColBase = corticalLobeColor(3, palette);
  for (let i = 0; i < thalClusterCount; i += 1) {
    const a = deterministicHash(i * 1.9 + 11) * Math.PI * 2;
    const p = Math.acos(2 * deterministicHash(i * 3.7 + 5) - 1);
    const rr = 3.0 + Math.pow(deterministicHash(i * 5.1 + 3), 0.55) * 11.5;
    thalPos[i * 3] = Math.sin(p) * Math.cos(a) * rr;
    thalPos[i * 3 + 1] = Math.cos(p) * rr;
    thalPos[i * 3 + 2] = Math.sin(p) * Math.sin(a) * rr;
    const j = 0.88 + deterministicHash(i * 7.3) * 0.24;
    thalCols[i * 3] = Math.min(1, thalColBase.r * j);
    thalCols[i * 3 + 1] = Math.min(1, thalColBase.g * j);
    thalCols[i * 3 + 2] = Math.min(1, thalColBase.b * j);
    thalSizes[i] = 1.9 + deterministicHash(i * 4.3) * 1.4;
    thalSeeds[i] = deterministicHash(i * 6.1);
  }
  const thalClusterGeo = new THREE.BufferGeometry();
  thalClusterGeo.setAttribute("position", new THREE.BufferAttribute(thalPos, 3));
  thalClusterGeo.setAttribute("aColor", new THREE.BufferAttribute(thalCols, 3));
  thalClusterGeo.setAttribute("aSize", new THREE.BufferAttribute(thalSizes, 1));
  thalClusterGeo.setAttribute("aSeed", new THREE.BufferAttribute(thalSeeds, 1));
  const thalClusterMat = new THREE.ShaderMaterial({
    vertexShader: CORTICAL_NODE_VERTEX_SHADER,
    fragmentShader: CORTICAL_NODE_FRAGMENT_SHADER,
    uniforms: {
      uTime: { value: 0 },
      uPixelRatio: { value: Math.min(ctx.pixelRatio || 1, 2) },
      uIsDark: { value: palette.isDark ? 1 : 0 },
      uActivation: { value: 0.25 },
      uOpacity: { value: 1 },
    },
    transparent: true,
    depthWrite: false,
    blending: palette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending,
  });
  const thalamusCluster = new THREE.Points(thalClusterGeo, thalClusterMat);
  lobeBundles[3].group.add(thalamusCore, thalamusCluster);

  // Dual-pass curved cubic-Bezier white-matter tract bundles (~264 graceful tracts).
  const tractPairs: Array<{ from: number; to: number; count: number; prog0: number; prog1: number }> = [
    { from: 0, to: 1, count: 44, prog0: 0.0, prog1: 0.32 },
    { from: 0, to: 2, count: 38, prog0: 0.0, prog1: 0.48 },
    { from: 1, to: 2, count: 36, prog0: 0.26, prog1: 0.56 },
    { from: 2, to: 3, count: 38, prog0: 0.48, prog1: 0.74 },
    { from: 1, to: 3, count: 32, prog0: 0.3, prog1: 0.72 },
    { from: 3, to: 4, count: 40, prog0: 0.72, prog1: 1.0 },
    { from: 1, to: 4, count: 22, prog0: 0.34, prog1: 0.96 },
    { from: 0, to: 0, count: 7, prog0: 0.0, prog1: 0.16 },
    { from: 1, to: 1, count: 7, prog0: 0.24, prog1: 0.36 },
  ]; // Total = 264 white-matter tracts

  interface TractPairVisual {
    from: number;
    to: number;
    restMat: THREE.ShaderMaterial;
    pulseMat: THREE.ShaderMaterial;
  }

  interface CorticalBeadPath {
    from: number;
    to: number;
    p0: THREE.Vector3;
    c1: THREE.Vector3;
    c2: THREE.Vector3;
    p3: THREE.Vector3;
    segStart: number;
    segEnd: number;
    phase: number;
  }

  const tractPairVisuals: TractPairVisual[] = [];
  const beadPaths: CorticalBeadPath[] = [];
  let tractSeed = 1;

  for (const pair of tractPairs) {
    const srcPts = lobeBundles[pair.from].worldPoints;
    const dstPts = lobeBundles[pair.to].worldPoints;
    const tPos: number[] = [];
    const tNext: number[] = [];
    const tSide: number[] = [];
    const tWidth: number[] = [];
    const tProg: number[] = [];
    const tPhase: number[] = [];
    const tWeight: number[] = [];
    const tIdx: number[] = [];

    for (let k = 0; k < pair.count; k += 1) {
      const sIdx = Math.floor(deterministicHash(tractSeed * 3.17) * srcPts.length);
      let dIdx = Math.floor(deterministicHash(tractSeed * 7.43) * dstPts.length);
      if (pair.from === pair.to) {
        const targetSign = srcPts[sIdx].z >= 0 ? -1 : 1;
        for (let tries = 0; tries < 10; tries += 1) {
          const cand = Math.floor(deterministicHash(tractSeed * 11.1 + tries) * dstPts.length);
          if (Math.sign(dstPts[cand].z) === targetSign) {
            dIdx = cand;
            break;
          }
        }
      }
      const p0 = srcPts[sIdx];
      const p3 = dstPts[dIdx];
      const mid = p0.clone().add(p3).multiplyScalar(0.5);
      const lift = 14 + deterministicHash(tractSeed * 5.29) * 28;
      const sway = (deterministicHash(tractSeed * 9.73) - 0.5) * 28;
      const c1 = p0.clone().lerp(mid, 0.55);
      c1.y += lift * 0.72;
      c1.z += sway * 0.55;
      const c2 = p3.clone().lerp(mid, 0.55);
      c2.y += lift;
      c2.z -= sway * 0.4;

      const pts: THREE.Vector3[] = [];
      for (let s = 0; s <= 9; s += 1) {
        pts.push(evalCubicBezier(p0, c1, c2, p3, s / 9, new THREE.Vector3()));
      }
      const weight = 0.45 + deterministicHash(tractSeed * 4.1) * 0.55;
      appendVolumetricRibbon(
        tPos, tNext, tSide, tWidth, tProg, tPhase, tWeight, tIdx,
        pts, 0.72 + weight * 0.56, deterministicHash(tractSeed * 1.9), weight, pair.prog0, pair.prog1
      );

      if (beadPaths.length < 60 && k % 4 === 0) {
        beadPaths.push({
          from: pair.from,
          to: pair.to,
          p0: p0.clone(),
          c1,
          c2,
          p3: p3.clone(),
          segStart: pair.prog0,
          segEnd: pair.prog1,
          phase: deterministicHash(tractSeed * 6.3),
        });
      }
      tractSeed += 1;
    }

    const geo = new THREE.BufferGeometry();
    geo.setIndex(tIdx);
    geo.setAttribute("position", new THREE.Float32BufferAttribute(tPos, 3));
    geo.setAttribute("aNext", new THREE.Float32BufferAttribute(tNext, 3));
    geo.setAttribute("aSide", new THREE.Float32BufferAttribute(tSide, 1));
    geo.setAttribute("aWidth", new THREE.Float32BufferAttribute(tWidth, 1));
    geo.setAttribute("aLayerProgress", new THREE.Float32BufferAttribute(tProg, 1));
    geo.setAttribute("aPhase", new THREE.Float32BufferAttribute(tPhase, 1));
    geo.setAttribute("aWeight", new THREE.Float32BufferAttribute(tWeight, 1));

    const restMat = new THREE.ShaderMaterial({
      vertexShader: ML_RIBBON_VERTEX_SHADER,
      fragmentShader: CORTICAL_TRACT_FRAGMENT_SHADER,
      uniforms: {
        uTime: { value: 0 },
        uWaveProgress: { value: -0.2 },
        uIsDark: { value: palette.isDark ? 1 : 0 },
        uActivity: { value: 1.0 },
        uIsPulsePass: { value: 0.0 },
        uViewportHeight: { value: Math.max(1, ctx.viewportHeight) },
        uBaseColor: { value: palette.isDark ? palette.borderStrong.clone() : LIGHT_JEWEL.slateWire.clone() },
        uPulseColor: { value: corticalLobeColor(pair.from, palette) },
        uPolicyColor: { value: palette.isDark ? palette.warning.clone() : LIGHT_JEWEL.gold.clone() },
      },
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
      blending: THREE.NormalBlending,
    });

    const pulseMat = new THREE.ShaderMaterial({
      vertexShader: ML_RIBBON_VERTEX_SHADER,
      fragmentShader: CORTICAL_TRACT_FRAGMENT_SHADER,
      uniforms: {
        uTime: { value: 0 },
        uWaveProgress: { value: -0.2 },
        uIsDark: { value: palette.isDark ? 1 : 0 },
        uActivity: { value: 1.0 },
        uIsPulsePass: { value: 1.0 },
        uViewportHeight: { value: Math.max(1, ctx.viewportHeight) },
        uBaseColor: { value: palette.isDark ? palette.borderStrong.clone() : LIGHT_JEWEL.slateWire.clone() },
        uPulseColor: { value: corticalLobeColor(pair.from, palette) },
        uPolicyColor: { value: palette.isDark ? palette.warning.clone() : LIGHT_JEWEL.gold.clone() },
      },
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
      blending: palette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending,
    });

    group.add(new THREE.Mesh(geo, restMat), new THREE.Mesh(geo, pulseMat));
    tractPairVisuals.push({ from: pair.from, to: pair.to, restMat, pulseMat });
  }

  // Animated directional synaptic impulse beads (revealed vividly at close zoom).
  const beadGeo = new THREE.ConeGeometry(0.95, 4.2, 6);
  beadGeo.rotateX(Math.PI / 2);
  const beadMat = new THREE.MeshBasicMaterial({
    color: 0xffffff,
    transparent: true,
    opacity: palette.isDark ? 0.88 : 0.94,
    toneMapped: false,
    blending: palette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending,
    depthWrite: false,
  });
  const beadMesh = new THREE.InstancedMesh(beadGeo, beadMat, beadPaths.length);
  for (let i = 0; i < beadPaths.length; i += 1) {
    dummy.position.copy(beadPaths[i].p0);
    dummy.scale.setScalar(0.5);
    dummy.updateMatrix();
    beadMesh.setMatrixAt(i, dummy.matrix);
    beadMesh.setColorAt(i, corticalLobeColor(beadPaths[i].from, palette));
  }
  beadMesh.instanceMatrix.needsUpdate = true;
  if (beadMesh.instanceColor) beadMesh.instanceColor.needsUpdate = true;
  group.add(beadMesh);

  // Dissected World-Cleave directional connection arcs (rebuilt dynamically only on selection change).
  const cleaveArcsGroup = new THREE.Group();
  cleaveArcsGroup.visible = false;
  group.add(cleaveArcsGroup);

  const rebuildCleaveArcs = (lobeIdx: number, pal: ThemePalette) => {
    while (cleaveArcsGroup.children.length > 0) {
      const child = cleaveArcsGroup.children[0];
      cleaveArcsGroup.remove(child);
      disposeObjectTree(child);
    }
    if (lobeIdx < 0) {
      cleaveArcsGroup.visible = false;
      return;
    }
    const centerAnchor = new THREE.Vector3(0, 10, 0);
    const inCol = pal.isDark ? pal.incoming.clone() : LIGHT_JEWEL.cerulean.clone();
    const outCol = pal.isDark ? pal.primary.clone() : LIGHT_JEWEL.emerald.clone();
    for (let other = 0; other < CORTICAL_LOBE_SPECS.length; other += 1) {
      if (other === lobeIdx) continue;
      const specOther = CORTICAL_LOBE_SPECS[other];
      const targetPos = specOther.center.clone().add(specOther.cleaveOffset);
      const isIncoming = other < lobeIdx;
      const col = isIncoming ? inCol : outCol;
      for (let lane = -2; lane <= 2; lane += 1) {
        const p0 = centerAnchor.clone().add(new THREE.Vector3(0, lane * 6.5, lane * 5));
        const p2 = targetPos.clone();
        const ctrl = p0.clone().lerp(p2, 0.5);
        ctrl.y += 28 + Math.abs(lane) * 9;
        const curvePts: THREE.Vector3[] = [];
        for (let k = 0; k <= 16; k += 1) {
          curvePts.push(evalQuadBezier(p0, ctrl, p2, k / 16, new THREE.Vector3()));
        }
        const lg = new THREE.BufferGeometry().setFromPoints(curvePts);
        const lm = new THREE.LineBasicMaterial({
          color: col,
          transparent: true,
          opacity: pal.isDark ? 0.58 : 0.68,
          depthWrite: false,
        });
        cleaveArcsGroup.add(new THREE.Line(lg, lm));
      }
    }
    cleaveArcsGroup.visible = true;
  };

  const baseFloor = createFloorGridLines(-96, 560, 320, 14, palette);
  group.add(baseFloor);

  let currentPalette = ctx.palette;
  let selectedLobe = -1;
  let internalWaveStart = 0;
  let internalWaveTarget: number | null = null;
  let lastSeenWaveMs = -1;

  const targetVec = new THREE.Vector3();
  const tmpPos = new THREE.Vector3();
  const tmpNext = new THREE.Vector3();
  const tmpColor = new THREE.Color();
  const tmpDummy = new THREE.Object3D();
  const focusCenter = new THREE.Vector3(0, 10, 0);

  const defaultCamera: SceneCameraPresetView = {
    position: new THREE.Vector3(22, 82, 395),
    target: new THREE.Vector3(0, 10, 0),
    minDistance: 72,
    maxDistance: 840,
  };

  return {
    group,
    boundingRadius: 235,
    defaultCamera,

    triggerPulse(targetedNorm: number | null, nowMs: number) {
      internalWaveStart = nowMs;
      internalWaveTarget = targetedNorm;
      lastSeenWaveMs = nowMs;
    },

    update(dt: number, elapsed: number, state: SceneRuntimeState) {
      const clampedDt = Math.min(Math.max(dt, 0.001), 0.1);
      const instant = prefersReducedMotionLocal();
      const cleaveEase = instant ? 1.0 : 1 - Math.exp(-5.8 * clampedDt);
      const isDark = currentPalette.isDark;

      if (state.waveStartMs !== lastSeenWaveMs && state.waveStartMs > 0) {
        internalWaveStart = state.waveStartMs;
        internalWaveTarget = state.waveTargetedNorm;
        lastSeenWaveMs = state.waveStartMs;
      }

      const liveIdx =
        state.livePulseEnabled && state.liveStage ? STAGE_TO_ML_LAYER[state.liveStage] : null;
      const waveStart = internalWaveStart > 0 ? internalWaveStart : state.waveStartMs;
      const waveElapsed = Math.max(0, (state.nowMs - waveStart) * 0.001);

      let waveProgress: number;
      if (internalWaveTarget !== null && waveElapsed < 1.9) {
        waveProgress = Math.max(-0.15, internalWaveTarget - 0.14) + (waveElapsed / 1.9) * 0.36;
      } else {
        const period = 4.8;
        waveProgress =
          waveElapsed < 2.1
            ? -0.15 + (waveElapsed / 2.1) * 1.35
            : -0.15 + ((waveElapsed % period) / 2.2) * 1.35;
      }

      // Close zoom (< 185) smoothly reveals 3D pyramidal neuron somas & brighter impulse beads.
      const closeReveal = Math.max(0, Math.min(1, (195 - state.camDist) / 68));
      const lobeNorms = [0.06, 0.28, 0.52, 0.74, 0.96];

      hemiWireMat.opacity =
        (isDark ? 0.1 : 0.2) * (selectedLobe >= 0 ? 0.12 : 1.0);

      for (let l = 0; l < lobeBundles.length; l += 1) {
        const bundle = lobeBundles[l];
        const spec = CORTICAL_LOBE_SPECS[l];

        const waveHit = Math.exp(-Math.pow((lobeNorms[l] - waveProgress) * 6.8, 2));
        const targetAct = Math.min(
          1.0,
          waveHit * 0.94 + (selectedLobe === l ? 0.7 : 0) + (liveIdx === l ? 0.55 : 0)
        );
        bundle.actSmooth += (targetAct - bundle.actSmooth) * cleaveEase;

        if (selectedLobe < 0) {
          targetVec.copy(spec.center);
        } else if (selectedLobe === l) {
          targetVec.copy(focusCenter);
        } else {
          targetVec.copy(spec.center).add(spec.cleaveOffset);
        }
        const targetScale = selectedLobe === l ? 1.14 : selectedLobe >= 0 ? 0.9 : 1.0;
        const targetOpacity = selectedLobe < 0 ? 1.0 : selectedLobe === l ? 1.0 : 0.06;

        bundle.curPos.lerp(targetVec, cleaveEase);
        bundle.curScale += (targetScale - bundle.curScale) * cleaveEase;
        bundle.curOpacity += (targetOpacity - bundle.curOpacity) * cleaveEase;

        bundle.group.position.copy(bundle.curPos);
        bundle.group.scale.setScalar(bundle.curScale);

        bundle.neuronMat.uniforms.uTime.value = elapsed;
        bundle.neuronMat.uniforms.uActivation.value = bundle.actSmooth;
        bundle.neuronMat.uniforms.uOpacity.value = bundle.curOpacity;
        bundle.contourMat.opacity =
          (isDark ? 0.16 : 0.2) * bundle.curOpacity * (selectedLobe === l ? 1.7 : 1.0);

        const somaAlpha = closeReveal * bundle.curOpacity * (isDark ? 0.88 : 0.95);
        bundle.somaMesh.visible = somaAlpha > 0.02;
        bundle.somaMat.opacity = somaAlpha;

        const showHeartbeat = selectedLobe === l;
        bundle.heartbeatRing.visible = showHeartbeat;
        if (showHeartbeat) {
          const pulse = 1.0 + Math.sin(elapsed * 2.8) * 0.04;
          bundle.heartbeatRing.scale.setScalar(pulse);
          bundle.heartbeatRing.rotation.y = elapsed * 0.36;
          bundle.heartbeatRing.rotation.x = Math.sin(elapsed * 0.22) * 0.18;
          bundle.heartbeatMat.opacity = 0.42 + bundle.actSmooth * 0.34;
        }
      }

      thalamusCore.rotation.y = elapsed * 0.22;
      thalamusCore.rotation.x = Math.sin(elapsed * 0.16) * 0.14;
      thalamusCluster.rotation.y = elapsed * 0.18;
      tmpColor
        .copy(corticalLobeColor(3, currentPalette))
        .lerp(isDark ? currentPalette.primary : LIGHT_JEWEL.emerald, lobeBundles[3].actSmooth * 0.6);
      thalamusWireMat.color.copy(tmpColor);
      thalamusWireMat.opacity = (isDark ? 0.24 : 0.34) * lobeBundles[3].curOpacity;
      thalClusterMat.uniforms.uTime.value = elapsed;
      thalClusterMat.uniforms.uActivation.value = 0.2 + lobeBundles[3].actSmooth * 0.6;
      thalClusterMat.uniforms.uOpacity.value = lobeBundles[3].curOpacity;

      // Update dual-pass white-matter tract bundles.
      for (const tv of tractPairVisuals) {
        let act = 1.0;
        let pulseColorTarget = corticalLobeColor(tv.from, currentPalette);
        if (selectedLobe >= 0) {
          if (tv.to === selectedLobe && tv.from !== selectedLobe) {
            act = 1.25;
            pulseColorTarget = isDark ? currentPalette.incoming : LIGHT_JEWEL.cerulean;
          } else if (tv.from === selectedLobe && tv.to !== selectedLobe) {
            act = 1.25;
            pulseColorTarget = isDark ? currentPalette.primary : LIGHT_JEWEL.emerald;
          } else {
            act = 0.05;
          }
        }
        tv.restMat.uniforms.uTime.value = elapsed;
        tv.restMat.uniforms.uWaveProgress.value = waveProgress;
        tv.restMat.uniforms.uActivity.value = selectedLobe >= 0 ? act * 0.35 : 1.0;

        tv.pulseMat.uniforms.uTime.value = elapsed;
        tv.pulseMat.uniforms.uWaveProgress.value = waveProgress;
        tv.pulseMat.uniforms.uActivity.value = act;
        tv.pulseMat.uniforms.uPulseColor.value.copy(pulseColorTarget);
      }

      // Directional synaptic impulse beads flowing along curved cubic-Bezier tracts.
      const beadHide = selectedLobe >= 0 ? 0.15 : 1.0;
      for (let i = 0; i < beadPaths.length; i += 1) {
        const bp = beadPaths[i];
        const localW = (waveProgress - bp.segStart) / Math.max(0.05, bp.segEnd - bp.segStart);
        const ambientT = (elapsed * 0.24 + bp.phase) % 1;
        const useWave = localW >= -0.04 && localW <= 1.04;
        const t = useWave ? Math.max(0, Math.min(1, localW)) : ambientT;
        const tNext = Math.min(1, t + 0.03);

        evalCubicBezier(bp.p0, bp.c1, bp.c2, bp.p3, t, tmpPos);
        evalCubicBezier(bp.p0, bp.c1, bp.c2, bp.p3, tNext, tmpNext);

        const s = (useWave ? 0.95 : 0.56) * (0.68 + closeReveal * 0.52) * beadHide;
        tmpDummy.position.copy(tmpPos);
        tmpDummy.scale.setScalar(s);
        tmpDummy.lookAt(tmpNext);
        tmpDummy.updateMatrix();
        beadMesh.setMatrixAt(i, tmpDummy.matrix);

        tmpColor
          .copy(corticalLobeColor(bp.from, currentPalette))
          .lerp(SHARED_WHITE, useWave ? (isDark ? 0.2 : 0.14) : 0.06);
        if (isDark) {
          if (useWave) tmpColor.multiplyScalar(1.12);
          clampColorHdr(tmpColor, DARK_HDR_CAP);
        }
        beadMesh.setColorAt(i, tmpColor);
      }
      beadMesh.instanceMatrix.needsUpdate = true;
      if (beadMesh.instanceColor) beadMesh.instanceColor.needsUpdate = true;
    },

    applyTheme(nextPalette: ThemePalette) {
      currentPalette = nextPalette;
      applyLightRigTheme(lightRig, nextPalette);

      hemiWireMat.color.copy(nextPalette.isDark ? nextPalette.borderSubtle : LIGHT_JEWEL.slateMask);
      baseFloor.material.color.copy(nextPalette.isDark ? nextPalette.borderSubtle : LIGHT_JEWEL.slateMask);
      baseFloor.material.opacity = nextPalette.isDark ? 0.16 : 0.34;
      beadMat.opacity = nextPalette.isDark ? 0.88 : 0.94;
      beadMat.blending = nextPalette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending;

      lobeBundles.forEach((bundle, l) => {
        const baseCol = corticalLobeColor(l, nextPalette);
        const colAttr = bundle.neuronGeo.getAttribute("aColor") as THREE.BufferAttribute;
        for (let i = 0; i < bundle.baseCount; i += 1) {
          const jitter = 0.88 + deterministicHash((l * 1000 + i) * 5.9) * 0.24;
          colAttr.setXYZ(
            i,
            Math.min(1, baseCol.r * jitter),
            Math.min(1, baseCol.g * jitter),
            Math.min(1, baseCol.b * jitter)
          );
        }
        colAttr.needsUpdate = true;

        bundle.neuronMat.uniforms.uIsDark.value = nextPalette.isDark ? 1 : 0;
        bundle.neuronMat.blending = nextPalette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending;
        bundle.contourMat.color.copy(
          nextPalette.isDark ? baseCol.clone().lerp(nextPalette.borderSubtle, 0.4) : LIGHT_JEWEL.slateWire
        );
        bundle.somaMat.color.copy(baseCol);
        bundle.somaFresnel.uIsDark.value = nextPalette.isDark ? 1 : 0;
        bundle.somaFresnel.uRimColor.value.copy(nextPalette.isDark ? baseCol : LIGHT_JEWEL.slateFrame);
        bundle.somaFresnel.uRimStrength.value = nextPalette.isDark ? 0.28 : 0.09;
        bundle.heartbeatMat.color.copy(baseCol);
      });

      const nextThalCol = corticalLobeColor(3, nextPalette);
      thalamusWireMat.color.copy(nextThalCol);
      thalamusWireMat.opacity = nextPalette.isDark ? 0.24 : 0.34;
      const thalColAttr = thalClusterGeo.getAttribute("aColor") as THREE.BufferAttribute;
      for (let i = 0; i < thalClusterCount; i += 1) {
        const j = 0.88 + deterministicHash(i * 7.3) * 0.24;
        thalColAttr.setXYZ(
          i,
          Math.min(1, nextThalCol.r * j),
          Math.min(1, nextThalCol.g * j),
          Math.min(1, nextThalCol.b * j)
        );
      }
      thalColAttr.needsUpdate = true;
      thalClusterMat.uniforms.uIsDark.value = nextPalette.isDark ? 1 : 0;
      thalClusterMat.blending = nextPalette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending;

      for (const tv of tractPairVisuals) {
        tv.restMat.uniforms.uIsDark.value = nextPalette.isDark ? 1 : 0;
        tv.restMat.uniforms.uBaseColor.value.copy(
          nextPalette.isDark ? nextPalette.borderStrong : LIGHT_JEWEL.slateWire
        );
        tv.pulseMat.uniforms.uIsDark.value = nextPalette.isDark ? 1 : 0;
        tv.pulseMat.uniforms.uPulseColor.value.copy(corticalLobeColor(tv.from, nextPalette));
        tv.pulseMat.uniforms.uPolicyColor.value.copy(
          nextPalette.isDark ? nextPalette.warning : LIGHT_JEWEL.gold
        );
        tv.pulseMat.blending = nextPalette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending;
      }

      if (selectedLobe >= 0) rebuildCleaveArcs(selectedLobe, nextPalette);
    },

    onResize(_width: number, height: number, pixelRatio: number) {
      const vh = Math.max(1, height);
      const pr = Math.min(pixelRatio || 1, 2);
      for (const tv of tractPairVisuals) {
        tv.restMat.uniforms.uViewportHeight.value = vh;
        tv.pulseMat.uniforms.uViewportHeight.value = vh;
      }
      for (const bundle of lobeBundles) {
        bundle.neuronMat.uniforms.uPixelRatio.value = pr;
      }
      thalClusterMat.uniforms.uPixelRatio.value = pr;
    },

    onPointerPick(
      _clientX: number,
      _clientY: number,
      _rect: DOMRect,
      _camera: THREE.PerspectiveCamera,
      raycaster: THREE.Raycaster
    ): SceneSelectResult {
      const hits = raycaster.intersectObjects(lobePickMeshes, false);
      if (hits.length > 0) {
        const lobeIdx = hits[0].object.userData.lobeIdx as number;
        const layer = CORTICAL_LAYERS[lobeIdx];
        if (layer) {
          selectedLobe = lobeIdx;
          rebuildCleaveArcs(lobeIdx, currentPalette);
          ctx.onMlLayerSelect?.(layer);
          return {
            kind: "ml",
            mlLayer: layer,
            focusPosition: focusCenter.clone(),
            focusDistance: 174,
          };
        }
      }
      selectedLobe = -1;
      rebuildCleaveArcs(-1, currentPalette);
      ctx.onMlLayerSelect?.(null);
      return { kind: "none", mlLayer: null };
    },

    getProjectedLabels(state: SceneRuntimeState): ProjectedLabelCandidate[] {
      if (state.zenMode || !state.showLabels) return [];
      const activePalette = currentPalette;
      const showSub = state.camDist < 260 || selectedLobe >= 0;
      const liveIdx =
        state.livePulseEnabled && state.liveStage ? STAGE_TO_ML_LAYER[state.liveStage] : null;
      const out: ProjectedLabelCandidate[] = [];

      for (let i = 0; i < CORTICAL_LAYERS.length; i += 1) {
        if (selectedLobe >= 0 && selectedLobe !== i) continue;
        const layer = CORTICAL_LAYERS[i];
        const spec = CORTICAL_LOBE_SPECS[i];
        const bundle = lobeBundles[i];
        out.push({
          text: state.isFa ? layer.nameFa : layer.name,
          sub: showSub ? (state.isFa ? layer.subtitleFa : layer.subtitle) : undefined,
          pos: new THREE.Vector3(
            bundle.curPos.x,
            bundle.curPos.y + spec.labelOffY * bundle.curScale,
            bundle.curPos.z
          ),
          isFocus: selectedLobe === i || liveIdx === i,
          alwaysKeep: true,
          clampToViewport: true,
          tint: corticalLabelHex(i, activePalette),
        });
      }
      return out;
    },

    getCameraPreset(preset: CameraPreset): SceneCameraPresetView {
      if (preset === "wide") {
        return {
          position: new THREE.Vector3(18, 92, 435),
          target: new THREE.Vector3(0, 10, 0),
          minDistance: 72,
          maxDistance: 860,
        };
      }
      if (preset === "tunnel") {
        // Looking straight along the central corpus callosum white-matter corridor.
        return {
          position: new THREE.Vector3(-238, 26, 0),
          target: new THREE.Vector3(165, 22, 0),
          minDistance: 56,
          maxDistance: 820,
        };
      }
      return {
        position: new THREE.Vector3(285, 118, 285),
        target: new THREE.Vector3(0, 10, 0),
        minDistance: 72,
        maxDistance: 840,
      };
    },

    dispose() {
      hemiWireGeo.dispose();
      lobeContourWireGeo.dispose();
      somaGeo.dispose();
      disposeObjectTree(group);
    },
  };
}

/* ============================================================================
 * 3. MoE FUSION ROUTER (Flagship 4-stage Widescreen Sparse Architecture)
 *    Stage A: Token Ingress Gate  ->  Stage B: Fusion Router Reactor +
 *    360° Softmax Gating Ring  ->  Stage C: 5 High-Detail Expert Vaults  ->
 *    Stage D: Multi-Ring Synthesis Convergence Manifold
 * ============================================================================ */

const MOE_INGRESS_LAYER: MlLayerInfo = {
  id: "moe_ingress",
  name: "Token Ingress Gate",
  nameFa: "دروازه ورود توکن",
  subtitle: "Parallel Token Stream",
  subtitleFa: "جریان موازی توکن‌ها",
  neuronCount: 24,
  role: "Structured input token array streaming parallel prompt and context embeddings into the Fusion Router Reactor.",
  roleFa: "آرایه ساختاریافته توکن‌های ورودی که تعبیه‌های زمینه را به‌صورت موازی به راکتور روتر هدایت می‌کند.",
  stageIndex: 0,
};

const MOE_ROUTER_LAYER: MlLayerInfo = {
  id: "moe_router",
  name: "Optical Router Switch",
  nameFa: "سوئیچ روتر نوری",
  subtitle: "6×6 Routing Matrix",
  subtitleFa: "ماتریس مسیریابی ۶×۶",
  neuronCount: 36,
  role: "Precision flat optical manifold with concentric calibrated hairline rings and a 6×6 routing wafer dispatching 2–3 sparse experts per pass.",
  roleFa: "منیفولد نوری مسطح با حلقه‌های مدرج هم‌مرکز و ویفر مسیریابی ۶×۶ که در هر پالس ۲ تا ۳ متخصص را فعال می‌کند.",
  stageIndex: 1,
};

const MOE_SYNTHESIS_LAYER: MlLayerInfo = {
  id: "moe_synthesis",
  name: "Synthesis Collector",
  nameFa: "جمع‌آوری‌کننده تلفیق",
  subtitle: "Weighted Logit Slab",
  subtitleFa: "صفحه وزنی لاجیت‌ها",
  neuronCount: 24,
  role: "Slim vertical probability readout slab merging active sparse expert outputs into calibrated confidence bars.",
  roleFa: "صفحه باریک عمودی خوانش احتمال که خروجی متخصصان فعال را به ستون‌های اطمینان تبدیل می‌کند.",
  stageIndex: 4,
};

const MOE_EXPERT_LAYERS: readonly MlLayerInfo[] = [
  {
    id: "expert_code",
    name: "Code Expert",
    nameFa: "متخصص کد",
    subtitle: "Tensor Blade · 10×6",
    subtitleFa: "تیغه تنسور · ۱۰×۶",
    neuronCount: 60,
    role: "Unified vertical tensor blade tuned for type-safe synthesis and surgical code edits.",
    roleFa: "تیغه تنسور عمودی یکپارچه برای تولید کد تایپ‌امن و ویرایش‌های دقیق.",
    stageIndex: 2,
  },
  {
    id: "expert_memory",
    name: "Memory / RAG",
    nameFa: "حافظه / بازیابی",
    subtitle: "Tensor Blade · 10×5",
    subtitleFa: "تیغه تنسور · ۱۰×۵",
    neuronCount: 50,
    role: "Unified vertical tensor blade indexing semantic vector clusters and grounded cross-session facts.",
    roleFa: "تیغه تنسور عمودی یکپارچه برای نمایه‌سازی بردارهای معنایی و واقعیات مستند بین جلسات.",
    stageIndex: 2,
  },
  {
    id: "expert_reasoning",
    name: "Reasoning",
    nameFa: "استدلال",
    subtitle: "Tensor Blade · 10×6",
    subtitleFa: "تیغه تنسور · ۱۰×۶",
    neuronCount: 60,
    role: "Unified vertical tensor blade decomposing multi-step plans and verifying logical invariants.",
    roleFa: "تیغه تنسور عمودی یکپارچه برای تجزیه برنامه‌های چندمرحله‌ای و بررسی قیود منطقی.",
    stageIndex: 2,
  },
  {
    id: "expert_policy",
    name: "PolicyGate",
    nameFa: "PolicyGate",
    subtitle: "Tensor Blade · 10×4",
    subtitleFa: "تیغه تنسور · ۱۰×۴",
    neuronCount: 40,
    role: "Fail-closed guard blade auditing permissions, blast radius, and execution risk tiers.",
    roleFa: "تیغه محافظ قفل امن برای ممیزی مجوزها، دامنه اثر و سطح ریسک اجرا.",
    stageIndex: 3,
  },
  {
    id: "expert_tool",
    name: "Tools",
    nameFa: "ابزارها",
    subtitle: "Tensor Blade · 10×5",
    subtitleFa: "تیغه تنسور · ۱۰×۵",
    neuronCount: 50,
    role: "Unified vertical tensor blade orchestrating structured tool calls and sandboxed verification.",
    roleFa: "تیغه تنسور عمودی یکپارچه برای فراخوانی ساختاریافته ابزارها و راستی‌آزمایی در محیط ایزوله.",
    stageIndex: 4,
  },
];

const MOE_SPARSE_PATTERNS: readonly (readonly number[])[] = [
  [0, 1, 3],
  [1, 2, 4],
  [0, 2, 3],
  [0, 3, 4],
  [1, 2, 3],
  [0, 1, 4],
  [2, 4],
];

const MOE_VAULT_POSITIONS: readonly THREE.Vector3[] = [
  // Clean horizontal-curved semicircle matching minimalist server-blade language.
  new THREE.Vector3(62, 0, -138),  // 0: Code Expert
  new THREE.Vector3(76, 0, -69),   // 1: Memory / RAG
  new THREE.Vector3(82, 0, 0),     // 2: Deep Reasoning
  new THREE.Vector3(76, 0, 69),    // 3: PolicyGate Sentinel
  new THREE.Vector3(62, 0, 138),   // 4: Tool Executor
];

function moeVaultColor(podIdx: number, palette: ThemePalette): THREE.Color {
  if (palette.isDark) {
    if (podIdx === 0) return palette.primary.clone();
    if (podIdx === 1) return palette.incoming.clone();
    if (podIdx === 2) return palette.mutual.clone();
    if (podIdx === 3) return palette.warning.clone();
    return palette.outgoing.clone();
  }
  return [
    LIGHT_JEWEL.emerald,
    LIGHT_JEWEL.cerulean,
    LIGHT_JEWEL.amethyst,
    LIGHT_JEWEL.gold,
    LIGHT_JEWEL.teal,
  ][podIdx].clone();
}

function moeVaultLabelHex(podIdx: number, palette: ThemePalette): string {
  if (palette.isDark) return `#${moeVaultColor(podIdx, palette).getHexString()}`;
  return ["#047857", "#0369a1", "#6d28d9", "#b45309", "#0f766e"][podIdx];
}

function pushWireframeBox(out: number[], cx: number, cy: number, cz: number, sx: number, sy: number, sz: number): void {
  const x0 = cx - sx * 0.5;
  const x1 = cx + sx * 0.5;
  const y0 = cy - sy * 0.5;
  const y1 = cy + sy * 0.5;
  const z0 = cz - sz * 0.5;
  const z1 = cz + sz * 0.5;
  out.push(
    x0, y0, z0, x1, y0, z0, x1, y0, z0, x1, y0, z1, x1, y0, z1, x0, y0, z1, x0, y0, z1, x0, y0, z0,
    x0, y1, z0, x1, y1, z0, x1, y1, z0, x1, y1, z1, x1, y1, z1, x0, y1, z1, x0, y1, z1, x0, y1, z0,
    x0, y0, z0, x0, y1, z0, x1, y0, z0, x1, y1, z0, x1, y0, z1, x1, y1, z1, x0, y0, z1, x0, y1, z1
  );
}

function buildFiberBundle(
  p0: THREE.Vector3,
  p3: THREE.Vector3,
  spreadY: number,
  spreadZ: number,
  strands: number,
  progStart: number,
  progEnd: number,
  seedBase: number,
  outPaths: Array<{ p0: THREE.Vector3; c1: THREE.Vector3; c2: THREE.Vector3; p3: THREE.Vector3; prog0: number; prog1: number; phase: number }>
): THREE.BufferGeometry {
  const bPos: number[] = [];
  const bNext: number[] = [];
  const bSide: number[] = [];
  const bWidth: number[] = [];
  const bProg: number[] = [];
  const bPhase: number[] = [];
  const bWeight: number[] = [];
  const bIdx: number[] = [];

  for (let s = 0; s < strands; s += 1) {
    const f = strands > 1 ? s / (strands - 1) - 0.5 : 0;
    const oY = f * spreadY;
    const oZ = (s % 2 === 0 ? 1 : -1) * Math.abs(f) * spreadZ;
    const sp0 = new THREE.Vector3(p0.x, p0.y + oY * 0.65, p0.z + oZ * 0.65);
    const sp3 = new THREE.Vector3(p3.x, p3.y + oY * 0.65, p3.z + oZ * 0.65);
    const c1 = sp0.clone().lerp(sp3, 0.34);
    c1.y += oY * 0.5 + (p3.y - p0.y) * 0.08;
    c1.z += oZ * 0.5;
    const c2 = sp0.clone().lerp(sp3, 0.66);
    c2.y += oY * 0.35;
    c2.z -= oZ * 0.35;

    const pts: THREE.Vector3[] = [];
    for (let k = 0; k <= 12; k += 1) {
      pts.push(evalCubicBezier(sp0, c1, c2, sp3, k / 12, new THREE.Vector3()));
    }
    const phase = deterministicHash(seedBase + s * 7.3);
    appendVolumetricRibbon(
      bPos, bNext, bSide, bWidth, bProg, bPhase, bWeight, bIdx,
      pts, 1.35 - Math.abs(f) * 0.25, phase, 0.85, progStart, progEnd
    );
    outPaths.push({ p0: sp0, c1, c2, p3: sp3, prog0: progStart, prog1: progEnd, phase });
  }

  const geo = new THREE.BufferGeometry();
  geo.setIndex(bIdx);
  geo.setAttribute("position", new THREE.Float32BufferAttribute(bPos, 3));
  geo.setAttribute("aNext", new THREE.Float32BufferAttribute(bNext, 3));
  geo.setAttribute("aSide", new THREE.Float32BufferAttribute(bSide, 1));
  geo.setAttribute("aWidth", new THREE.Float32BufferAttribute(bWidth, 1));
  geo.setAttribute("aLayerProgress", new THREE.Float32BufferAttribute(bProg, 1));
  geo.setAttribute("aPhase", new THREE.Float32BufferAttribute(bPhase, 1));
  geo.setAttribute("aWeight", new THREE.Float32BufferAttribute(bWeight, 1));
  return geo;
}

function buildMoeScene(ctx: MlSceneContext): SceneController {
  const palette = ctx.palette;
  const group = new THREE.Group();
  const lightRig = createSceneLightRig(group, palette);

  const ingressPos = new THREE.Vector3(-235, 0, 0);
  const routerPos = new THREE.Vector3(-95, 0, 0);
  const synthPos = new THREE.Vector3(225, 0, 0);
  const pickables: THREE.Object3D[] = [];
  const pickMat = new THREE.MeshBasicMaterial({ visible: false });

  const frameVerts: number[] = [];
  pushWireframeBox(frameVerts, ingressPos.x, 0, 0, 12, 92, 42);
  pushWireframeBox(frameVerts, synthPos.x, 0, 0, 16, 92, 112);

  // ---- Stage A: Input Token Rail (x = -235) ----
  const ingressGeo = new THREE.BoxGeometry(4.4, 6.2, 5.2);
  const ingressMat = new THREE.MeshPhysicalMaterial({
    color: 0xffffff,
    roughness: 0.28,
    metalness: palette.isDark ? 0.14 : 0.05,
    clearcoat: 0.48,
    transparent: true,
    opacity: palette.isDark ? 0.9 : 0.98,
  });
  const ingressFresnel = attachFresnelRim(ingressMat, "azark-ml-moe-ingress", palette, 0.22, 0.08, 2.7);
  const ingressCount = 24; // 8 rows x 3 cols
  const ingressMesh = new THREE.InstancedMesh(ingressGeo, ingressMat, ingressCount);
  const dummy = new THREE.Object3D();
  const ingressBaseCols: THREE.Color[] = [];
  let ptr = 0;
  for (let r = 0; r < 8; r += 1) {
    for (let c = 0; c < 3; c += 1) {
      dummy.position.set(ingressPos.x, (r - 3.5) * 10.2, (c - 1) * 10.4);
      dummy.scale.set(1, 1, 0.78 + deterministicHash(r * 13 + c * 5) * 0.28);
      dummy.rotation.set(0, 0, 0);
      dummy.updateMatrix();
      ingressMesh.setMatrixAt(ptr, dummy.matrix);
      const col = palette.isDark
        ? palette.incoming.clone().lerp(palette.primary, c * 0.22)
        : LIGHT_JEWEL.cerulean.clone().lerp(LIGHT_JEWEL.azure, c * 0.3);
      ingressBaseCols.push(col);
      ingressMesh.setColorAt(ptr, col);
      ptr += 1;
    }
  }
  ingressMesh.instanceMatrix.needsUpdate = true;
  if (ingressMesh.instanceColor) ingressMesh.instanceColor.needsUpdate = true;
  const ingressPick = new THREE.Mesh(new THREE.BoxGeometry(18, 98, 48), pickMat);
  ingressPick.position.copy(ingressPos);
  ingressPick.userData.pickRole = "ingress";
  pickables.push(ingressPick);
  group.add(ingressMesh, ingressPick);

  // ---- Stage B: Minimalist Optical Router Switch (x = -95) ----
  const routerGroup = new THREE.Group();
  routerGroup.position.copy(routerPos);

  const routerRingMat = new THREE.LineBasicMaterial({
    color: palette.isDark ? palette.primary.clone() : LIGHT_JEWEL.slateWire.clone(),
    transparent: true,
    opacity: palette.isDark ? 0.56 : 0.62,
  });
  const makeHorizontalRing = (radius: number) => {
    const segs = 72;
    const verts: number[] = [];
    for (let i = 0; i < segs; i += 1) {
      const a0 = (i / segs) * Math.PI * 2;
      const a1 = ((i + 1) / segs) * Math.PI * 2;
      verts.push(Math.cos(a0) * radius, 0, Math.sin(a0) * radius, Math.cos(a1) * radius, 0, Math.sin(a1) * radius);
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(verts, 3));
    return new THREE.LineSegments(g, routerRingMat);
  };
  const routerRingA = makeHorizontalRing(36);
  const routerRingB = makeHorizontalRing(46);
  const routerRingC = makeHorizontalRing(56);

  // Calibrated hairline ticks around the outer manifold ring + subtle wafer border.
  const tickVerts: number[] = [];
  const tickCount = 36;
  for (let i = 0; i < tickCount; i += 1) {
    const a = (i / tickCount) * Math.PI * 2;
    const isMajor = i % 9 === 0;
    const r0 = isMajor ? 52.0 : 54.0;
    const r1 = 58.2;
    tickVerts.push(Math.cos(a) * r0, 0, Math.sin(a) * r0, Math.cos(a) * r1, 0, Math.sin(a) * r1);
  }
  pushWireframeBox(tickVerts, 0, 0, 0, 44.5, 2.4, 44.5);
  const routerTicksGeo = new THREE.BufferGeometry();
  routerTicksGeo.setAttribute("position", new THREE.Float32BufferAttribute(tickVerts, 3));
  const routerTicks = new THREE.LineSegments(routerTicksGeo, routerRingMat);

  // Crisp flat instanced 6x6 optical routing matrix wafer seated cleanly inside ring A (r=36).
  const waferPitch = 7.4;
  const waferGeo = new THREE.BoxGeometry(5.6, 1.8, 5.6);
  const waferMat = new THREE.MeshPhysicalMaterial({
    color: 0xffffff,
    roughness: 0.26,
    metalness: palette.isDark ? 0.16 : 0.05,
    clearcoat: 0.52,
    transparent: true,
    opacity: palette.isDark ? 0.92 : 0.98,
  });
  const waferFresnel = attachFresnelRim(waferMat, "azark-ml-moe-wafer", palette, 0.24, 0.09, 2.6);
  const waferCount = 36;
  const waferMesh = new THREE.InstancedMesh(waferGeo, waferMat, waferCount);
  const waferSectors: number[] = [];
  for (let r = 0; r < 6; r += 1) {
    for (let c = 0; c < 6; c += 1) {
      const idx = r * 6 + c;
      const sector = Math.min(4, Math.floor((c / 6) * 5));
      waferSectors.push(sector);
      dummy.position.set((r - 2.5) * waferPitch, 0, (c - 2.5) * waferPitch);
      dummy.rotation.set(0, 0, 0);
      dummy.scale.setScalar(1);
      dummy.updateMatrix();
      waferMesh.setMatrixAt(idx, dummy.matrix);
      waferMesh.setColorAt(idx, moeVaultColor(sector, palette));
    }
  }
  waferMesh.instanceMatrix.needsUpdate = true;
  if (waferMesh.instanceColor) waferMesh.instanceColor.needsUpdate = true;

  const routerPick = new THREE.Mesh(new THREE.CylinderGeometry(58, 58, 18, 24), pickMat);
  routerPick.userData.pickRole = "router";
  pickables.push(routerPick);

  routerGroup.add(routerRingA, routerRingB, routerRingC, routerTicks, waferMesh, routerPick);
  group.add(routerGroup);

  // ---- Stage C: 5 Unified Minimalist Tensor Server Blades (Semicircle) ----
  interface FiberPath {
    p0: THREE.Vector3;
    c1: THREE.Vector3;
    c2: THREE.Vector3;
    p3: THREE.Vector3;
    prog0: number;
    prog1: number;
    phase: number;
  }

  interface BladeVisual {
    group: THREE.Group;
    coreMesh: THREE.InstancedMesh;
    coreMat: THREE.MeshPhysicalMaterial;
    coreFresnel: FresnelUniforms;
    frameMat: THREE.LineBasicMaterial;
    inRibbonMat: THREE.ShaderMaterial;
    outRibbonMat: THREE.ShaderMaterial;
    inPaths: FiberPath[];
    outPaths: FiberPath[];
  }

  const blades: BladeVisual[] = [];
  const allStrandPaths: Array<{ path: FiberPath; vaultIdx: number }> = [];

  // Flat-ribbon parallel bus traces: Input Token Rail -> Outer Router Ring Edge.
  const ingressPaths: FiberPath[] = [];
  const ingressBundleGeo = buildFiberBundle(
    new THREE.Vector3(ingressPos.x + 8, 0, 0),
    new THREE.Vector3(routerPos.x - 56, 0, 0),
    42,
    18,
    5,
    0.0,
    0.24,
    11,
    ingressPaths
  );
  const ingressRibbonMat = createRibbonMaterial(
    palette,
    ctx.viewportHeight,
    palette.isDark ? new THREE.Color("#14b8a6") : new THREE.Color("#334155"),
    palette.isDark ? new THREE.Color("#38bdf8") : new THREE.Color("#0369a1"),
    palette.isDark ? new THREE.Color("#14b8a6") : new THREE.Color("#0f766e")
  );
  ingressRibbonMat.blending = THREE.NormalBlending;
  group.add(new THREE.Mesh(ingressBundleGeo, ingressRibbonMat));

  // Cohesive slim vertical tensor blade architecture shared by all 5 experts.
  const bladeDensityCols = [6, 5, 6, 4, 5];
  MOE_VAULT_POSITIONS.forEach((vPos, vIdx) => {
    const bladeGroup = new THREE.Group();
    bladeGroup.position.copy(vPos);
    const col = moeVaultColor(vIdx, palette);

    const vFrameVerts: number[] = [];
    pushWireframeBox(vFrameVerts, 0, 0, 0, 12, 92, 52);
    const vFrameGeo = new THREE.BufferGeometry();
    vFrameGeo.setAttribute("position", new THREE.Float32BufferAttribute(vFrameVerts, 3));
    const frameMat = new THREE.LineBasicMaterial({
      color: palette.isDark ? col.clone().lerp(palette.borderStrong, 0.4) : LIGHT_JEWEL.slateFrame.clone(),
      transparent: true,
      opacity: 0.52,
    });
    bladeGroup.add(new THREE.LineSegments(vFrameGeo, frameMat));

    const coreMat = new THREE.MeshPhysicalMaterial({
      color: 0xffffff,
      roughness: 0.26,
      metalness: palette.isDark ? 0.16 : 0.05,
      clearcoat: 0.48,
      transparent: true,
      opacity: palette.isDark ? 0.92 : 0.98,
    });
    const coreFresnel = attachFresnelRim(coreMat, `azark-ml-moe-blade-${vIdx}`, palette, 0.22, 0.08, 2.7);

    const rows = 10;
    const cols = bladeDensityCols[vIdx];
    const voxelGeo = new THREE.BoxGeometry(4.2, 5.8, 5.6);
    const coreMesh = new THREE.InstancedMesh(voxelGeo, coreMat, rows * cols);
    let k = 0;
    for (let r = 0; r < rows; r += 1) {
      for (let c = 0; c < cols; c += 1) {
        const y = (r - (rows - 1) * 0.5) * 8.2;
        const z = (c - (cols - 1) * 0.5) * (42 / Math.max(1, cols));
        const depthScale = 0.72 + deterministicHash(vIdx * 41 + r * 11 + c * 7) * 0.36;
        dummy.position.set(0, y, z);
        dummy.scale.set(depthScale, 1, 1);
        dummy.rotation.set(0, 0, 0);
        dummy.updateMatrix();
        coreMesh.setMatrixAt(k, dummy.matrix);
        coreMesh.setColorAt(k, col.clone().lerp(SHARED_WHITE, palette.isDark ? (c / cols) * 0.08 : 0));
        k += 1;
      }
    }
    coreMesh.instanceMatrix.needsUpdate = true;
    if (coreMesh.instanceColor) coreMesh.instanceColor.needsUpdate = true;

    const pickBox = new THREE.Mesh(new THREE.BoxGeometry(18, 96, 56), pickMat);
    pickBox.userData.pickRole = "pod";
    pickBox.userData.podIdx = vIdx;
    pickables.push(pickBox);

    bladeGroup.add(coreMesh, pickBox);
    group.add(bladeGroup);

    // Parallel flat-ribbon traces: Outer Router Ring Perimeter -> Expert Blade.
    const portAng = (vIdx - 2) * 0.34;
    const inStart = new THREE.Vector3(
      routerPos.x + Math.cos(portAng) * 55,
      0,
      Math.sin(portAng) * 55
    );
    const inEnd = new THREE.Vector3(vPos.x - 7, 0, vPos.z);
    const inPaths: FiberPath[] = [];
    const inGeo = buildFiberBundle(inStart, inEnd, 14, 10, 4, 0.24, 0.64, 100 + vIdx * 31, inPaths);
    const inRibbonMat = createRibbonMaterial(
      palette,
      ctx.viewportHeight,
      palette.isDark ? new THREE.Color("#14b8a6") : new THREE.Color("#334155"),
      col,
      palette.isDark ? new THREE.Color("#38bdf8") : new THREE.Color("#0f766e")
    );
    inRibbonMat.blending = THREE.NormalBlending;
    group.add(new THREE.Mesh(inGeo, inRibbonMat));

    // Parallel flat-ribbon traces: Expert Blade -> Synthesis Collector Slab.
    const outStart = new THREE.Vector3(vPos.x + 8, 0, vPos.z);
    const outEnd = new THREE.Vector3(synthPos.x - 10, 0, (vIdx - 2) * 20);
    const outPaths: FiberPath[] = [];
    const outGeo = buildFiberBundle(outStart, outEnd, 14, 10, 4, 0.64, 1.0, 400 + vIdx * 31, outPaths);
    const outRibbonMat = createRibbonMaterial(
      palette,
      ctx.viewportHeight,
      palette.isDark ? new THREE.Color("#14b8a6") : new THREE.Color("#334155"),
      palette.isDark ? palette.outgoing : LIGHT_JEWEL.emerald,
      palette.isDark ? new THREE.Color("#38bdf8") : new THREE.Color("#0f766e")
    );
    outRibbonMat.blending = THREE.NormalBlending;
    group.add(new THREE.Mesh(outGeo, outRibbonMat));

    inPaths.forEach((p) => allStrandPaths.push({ path: p, vaultIdx: vIdx }));
    outPaths.forEach((p) => allStrandPaths.push({ path: p, vaultIdx: vIdx }));

    blades.push({
      group: bladeGroup,
      coreMesh,
      coreMat,
      coreFresnel,
      frameMat,
      inRibbonMat,
      outRibbonMat,
      inPaths,
      outPaths,
    });
  });

  // ---- Stage D: Sleek Vertical Thin-Bar Synthesis Collector Slab (x = +225) ----
  const synthGroup = new THREE.Group();
  synthGroup.position.copy(synthPos);

  const outBarCount = 24;
  const outBarGeo = new THREE.BoxGeometry(5.6, 1, 2.8);
  const outBarMat = new THREE.MeshPhysicalMaterial({
    color: 0xffffff,
    roughness: 0.26,
    metalness: palette.isDark ? 0.14 : 0.05,
    clearcoat: 0.48,
    transparent: true,
    opacity: palette.isDark ? 0.92 : 0.98,
  });
  const synthFresnel = attachFresnelRim(outBarMat, "azark-ml-moe-synth", palette, 0.22, 0.08, 2.7);
  const outBarMesh = new THREE.InstancedMesh(outBarGeo, outBarMat, outBarCount);
  const outBarSeeds: number[] = [];
  for (let i = 0; i < outBarCount; i += 1) {
    const seed = deterministicHash(i * 19.7 + 2.3);
    outBarSeeds.push(seed);
    const h = 14 + seed * 58;
    const z = (i - (outBarCount - 1) * 0.5) * 4.2;
    dummy.position.set(0, -38 + h * 0.5, z);
    dummy.scale.set(1, h, 1);
    dummy.rotation.set(0, 0, 0);
    dummy.updateMatrix();
    outBarMesh.setMatrixAt(i, dummy.matrix);
    outBarMesh.setColorAt(
      i,
      palette.isDark
        ? palette.outgoing.clone().lerp(palette.primary, seed * 0.35)
        : LIGHT_JEWEL.emerald.clone().lerp(LIGHT_JEWEL.jadeBright, seed * 0.4)
    );
  }
  outBarMesh.instanceMatrix.needsUpdate = true;
  if (outBarMesh.instanceColor) outBarMesh.instanceColor.needsUpdate = true;

  const synthPick = new THREE.Mesh(new THREE.BoxGeometry(20, 96, 116), pickMat);
  synthPick.userData.pickRole = "synthesis";
  pickables.push(synthPick);

  synthGroup.add(outBarMesh, synthPick);
  group.add(synthGroup);

  // Structural hairline stage frames.
  const frameGeo = new THREE.BufferGeometry();
  frameGeo.setAttribute("position", new THREE.Float32BufferAttribute(frameVerts, 3));
  const stageFrameMat = new THREE.LineBasicMaterial({
    color: palette.isDark ? palette.borderSubtle.clone() : LIGHT_JEWEL.slateWire.clone(),
    transparent: true,
    opacity: palette.isDark ? 0.48 : 0.44,
  });
  group.add(new THREE.LineSegments(frameGeo, stageFrameMat));

  // Slim glowing signal darts gliding along active bus conduits.
  const dartCount = allStrandPaths.length + ingressPaths.length;
  const dartGeo = new THREE.ConeGeometry(0.68, 4.2, 6);
  dartGeo.rotateX(Math.PI / 2);
  const dartMat = new THREE.MeshBasicMaterial({
    color: 0xffffff,
    transparent: true,
    opacity: palette.isDark ? 0.9 : 0.96,
    toneMapped: false,
    blending: palette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending,
    depthWrite: false,
  });
  const dartMesh = new THREE.InstancedMesh(dartGeo, dartMat, dartCount);
  const initDummy = new THREE.Object3D();
  initDummy.scale.setScalar(0.01);
  initDummy.updateMatrix();
  for (let i = 0; i < dartCount; i += 1) {
    dartMesh.setMatrixAt(i, initDummy.matrix);
    dartMesh.setColorAt(i, SHARED_WHITE);
  }
  dartMesh.instanceMatrix.needsUpdate = true;
  if (dartMesh.instanceColor) dartMesh.instanceColor.needsUpdate = true;
  group.add(dartMesh);

  const floorGrid = createFloorGridLines(-72, 580, 360, 16, palette);
  group.add(floorGrid);

  // State & scratch registers.
  let currentPalette = ctx.palette;
  let patternCursor = 0;
  let activeSet = new Set<number>(MOE_SPARSE_PATTERNS[0]);
  let selectedRole: "none" | "ingress" | "router" | "synthesis" | "pod" = "none";
  let selectedPod = -1;
  let internalWaveStart = 0;
  let lastSeenWaveMs = -1;
  const bladeAct = [1, 1, 0.2, 1, 0.2];

  const tmpPos = new THREE.Vector3();
  const tmpNext = new THREE.Vector3();
  const tmpColor = new THREE.Color();
  const tmpDim = new THREE.Color();
  const tmpDummy = new THREE.Object3D();

  const advanceSparsePattern = () => {
    patternCursor = (patternCursor + 1) % MOE_SPARSE_PATTERNS.length;
    activeSet = new Set<number>(MOE_SPARSE_PATTERNS[patternCursor]);
  };

  const defaultCamera: SceneCameraPresetView = {
    position: new THREE.Vector3(4, 112, 470),
    target: new THREE.Vector3(0, 0, 0),
    minDistance: 72,
    maxDistance: 920,
  };

  return {
    group,
    boundingRadius: 270,
    defaultCamera,

    triggerPulse(_targetedNorm: number | null, nowMs: number) {
      internalWaveStart = nowMs;
      lastSeenWaveMs = nowMs;
      if (selectedRole !== "pod") advanceSparsePattern();
    },

    update(dt: number, elapsed: number, state: SceneRuntimeState) {
      const clampedDt = Math.min(Math.max(dt, 0.001), 0.1);
      const ease = 1 - Math.exp(-6.2 * clampedDt);
      const isDark = currentPalette.isDark;

      if (state.waveStartMs !== lastSeenWaveMs && state.waveStartMs > 0) {
        if (lastSeenWaveMs >= 0 && selectedRole !== "pod") advanceSparsePattern();
        internalWaveStart = state.waveStartMs;
        lastSeenWaveMs = state.waveStartMs;
      }

      const waveStart = internalWaveStart > 0 ? internalWaveStart : state.waveStartMs;
      const waveElapsed = Math.max(0, (state.nowMs - waveStart) * 0.001);
      const period = 4.2;
      const waveProgress =
        waveElapsed < 1.85
          ? -0.1 + (waveElapsed / 1.85) * 1.25
          : -0.1 + ((waveElapsed % period) / 1.95) * 1.25;

      // Token Ingress pulse.
      const ingressHit = Math.exp(-Math.pow((0.08 - waveProgress) * 7.5, 2));
      for (let i = 0; i < ingressCount; i += 1) {
        tmpColor.copy(ingressBaseCols[i]).lerp(SHARED_WHITE, ingressHit * (isDark ? 0.16 : 0.14));
        if (isDark) {
          tmpColor.multiplyScalar(Math.min(DARK_HDR_CAP, 1.0 + ingressHit * 0.12));
          clampColorHdr(tmpColor, DARK_HDR_CAP);
        }
        ingressMesh.setColorAt(i, tmpColor);
      }
      if (ingressMesh.instanceColor) ingressMesh.instanceColor.needsUpdate = true;

      ingressRibbonMat.uniforms.uTime.value = elapsed;
      ingressRibbonMat.uniforms.uWaveProgress.value = waveProgress;
      ingressRibbonMat.uniforms.uActivity.value = selectedRole === "pod" ? 0.92 : 1.0;

      // Subtle optical router wafer pulse toward active sparse experts.
      for (let i = 0; i < waferCount; i += 1) {
        const sector = waferSectors[i];
        const isActive = selectedRole === "pod" ? sector === selectedPod : activeSet.has(sector);
        const r = Math.floor(i / 6);
        const c = i % 6;
        const h = isActive ? 1.0 + Math.sin(elapsed * 4.5 + i * 0.5) * 0.25 + 0.55 : 0.55;
        tmpDummy.position.set((r - 2.5) * waferPitch, 0, (c - 2.5) * waferPitch);
        tmpDummy.rotation.set(0, 0, 0);
        tmpDummy.scale.set(1, h, 1);
        tmpDummy.updateMatrix();
        waferMesh.setMatrixAt(i, tmpDummy.matrix);

        const baseCol = moeVaultColor(sector, currentPalette);
        tmpDim.copy(isDark ? currentPalette.borderSubtle : LIGHT_JEWEL.slateMask);
        tmpColor.copy(tmpDim).lerp(baseCol, isActive ? 1.0 : 0.25);
        if (isDark && isActive) {
          tmpColor.multiplyScalar(1.1);
          clampColorHdr(tmpColor, DARK_HDR_CAP);
        }
        waferMesh.setColorAt(i, tmpColor);
      }
      waferMesh.instanceMatrix.needsUpdate = true;
      if (waferMesh.instanceColor) waferMesh.instanceColor.needsUpdate = true;

      // 5 unified tensor server blades & flat-ribbon conduits.
      for (let v = 0; v < blades.length; v += 1) {
        const blade = blades[v];
        const isActive = selectedRole === "pod" ? v === selectedPod : activeSet.has(v);
        const targetAct = isActive ? 1.0 : 0.08;
        bladeAct[v] += (targetAct - bladeAct[v]) * ease;
        const act = bladeAct[v];

        blade.coreMat.opacity = isDark ? 0.2 + act * 0.72 : 0.3 + act * 0.68;
        blade.frameMat.opacity = 0.16 + act * 0.48;

        blade.inRibbonMat.uniforms.uTime.value = elapsed;
        blade.inRibbonMat.uniforms.uWaveProgress.value = waveProgress;
        blade.inRibbonMat.uniforms.uActivity.value = act;

        blade.outRibbonMat.uniforms.uTime.value = elapsed;
        blade.outRibbonMat.uniforms.uWaveProgress.value = waveProgress;
        blade.outRibbonMat.uniforms.uActivity.value = act;
      }

      // Synthesis thin-bar output readout surge (clamped cleanly inside 92-height frame).
      const synthHit = Math.exp(-Math.pow((0.92 - waveProgress) * 6.5, 2));
      for (let i = 0; i < outBarCount; i += 1) {
        const seed = outBarSeeds[i];
        const baseH = 14 + seed * 52;
        const nextH = Math.min(80, Math.max(8, baseH * (1 + synthHit * (0.24 + seed * 0.26))));
        const z = (i - (outBarCount - 1) * 0.5) * 4.2;
        tmpDummy.position.set(0, -40 + nextH * 0.5, z);
        tmpDummy.scale.set(1, nextH, 1);
        tmpDummy.rotation.set(0, 0, 0);
        tmpDummy.updateMatrix();
        outBarMesh.setMatrixAt(i, tmpDummy.matrix);
      }
      outBarMesh.instanceMatrix.needsUpdate = true;

      // Slim signal darts along active strands.
      let dartIdx = 0;
      for (const ip of ingressPaths) {
        const t = (elapsed * 0.72 + ip.phase) % 1;
        const tN = Math.min(1, t + 0.035);
        evalCubicBezier(ip.p0, ip.c1, ip.c2, ip.p3, t, tmpPos);
        evalCubicBezier(ip.p0, ip.c1, ip.c2, ip.p3, tN, tmpNext);
        tmpDummy.position.copy(tmpPos);
        tmpDummy.scale.setScalar(1.0);
        tmpDummy.lookAt(tmpNext);
        tmpDummy.updateMatrix();
        dartMesh.setMatrixAt(dartIdx, tmpDummy.matrix);
        tmpColor.copy(isDark ? currentPalette.incoming : LIGHT_JEWEL.cerulean).lerp(SHARED_WHITE, isDark ? 0.16 : 0.12);
        if (isDark) clampColorHdr(tmpColor, DARK_HDR_CAP);
        dartMesh.setColorAt(dartIdx, tmpColor);
        dartIdx += 1;
      }

      for (const sp of allStrandPaths) {
        const isActive = selectedRole === "pod" ? sp.vaultIdx === selectedPod : activeSet.has(sp.vaultIdx);
        const speed = isActive ? 0.76 : 0.1;
        const t = (elapsed * speed + sp.path.phase) % 1;
        const tN = Math.min(1, t + 0.035);
        evalCubicBezier(sp.path.p0, sp.path.c1, sp.path.c2, sp.path.p3, t, tmpPos);
        evalCubicBezier(sp.path.p0, sp.path.c1, sp.path.c2, sp.path.p3, tN, tmpNext);
        tmpDummy.position.copy(tmpPos);
        tmpDummy.scale.setScalar(isActive ? 0.96 : 0.01);
        tmpDummy.lookAt(tmpNext);
        tmpDummy.updateMatrix();
        dartMesh.setMatrixAt(dartIdx, tmpDummy.matrix);
        tmpColor.copy(moeVaultColor(sp.vaultIdx, currentPalette)).lerp(SHARED_WHITE, isDark ? 0.16 : 0.12);
        if (isDark) {
          tmpColor.multiplyScalar(1.1);
          clampColorHdr(tmpColor, DARK_HDR_CAP);
        }
        dartMesh.setColorAt(dartIdx, tmpColor);
        dartIdx += 1;
      }
      dartMesh.instanceMatrix.needsUpdate = true;
      if (dartMesh.instanceColor) dartMesh.instanceColor.needsUpdate = true;
    },

    applyTheme(nextPalette: ThemePalette) {
      currentPalette = nextPalette;
      applyLightRigTheme(lightRig, nextPalette);

      ingressFresnel.uIsDark.value = nextPalette.isDark ? 1 : 0;
      ingressFresnel.uRimColor.value.copy(nextPalette.isDark ? nextPalette.incoming : LIGHT_JEWEL.slateFrame);
      ingressFresnel.uRimStrength.value = nextPalette.isDark ? 0.22 : 0.08;
      for (let i = 0; i < ingressCount; i += 1) {
        const colIdx = i % 3;
        ingressBaseCols[i].copy(
          nextPalette.isDark
            ? nextPalette.incoming.clone().lerp(nextPalette.primary, colIdx * 0.22)
            : LIGHT_JEWEL.cerulean.clone().lerp(LIGHT_JEWEL.azure, colIdx * 0.3)
        );
      }

      ingressRibbonMat.uniforms.uIsDark.value = nextPalette.isDark ? 1 : 0;
      ingressRibbonMat.uniforms.uBaseColor.value.set(nextPalette.isDark ? "#14b8a6" : "#334155");
      ingressRibbonMat.uniforms.uPulseColor.value.set(nextPalette.isDark ? "#38bdf8" : "#0369a1");
      ingressRibbonMat.uniforms.uPolicyColor.value.set(nextPalette.isDark ? "#14b8a6" : "#0f766e");
      ingressRibbonMat.blending = THREE.NormalBlending;

      routerRingMat.color.copy(nextPalette.isDark ? nextPalette.primary : LIGHT_JEWEL.slateWire);
      routerRingMat.opacity = nextPalette.isDark ? 0.56 : 0.62;
      waferFresnel.uIsDark.value = nextPalette.isDark ? 1 : 0;
      waferFresnel.uRimColor.value.copy(nextPalette.isDark ? nextPalette.primary : LIGHT_JEWEL.teal);
      waferFresnel.uRimStrength.value = nextPalette.isDark ? 0.24 : 0.09;

      synthFresnel.uIsDark.value = nextPalette.isDark ? 1 : 0;
      synthFresnel.uRimColor.value.copy(nextPalette.isDark ? nextPalette.outgoing : LIGHT_JEWEL.emerald);
      synthFresnel.uRimStrength.value = nextPalette.isDark ? 0.22 : 0.08;
      for (let i = 0; i < outBarCount; i += 1) {
        outBarMesh.setColorAt(
          i,
          nextPalette.isDark
            ? nextPalette.outgoing.clone().lerp(nextPalette.primary, outBarSeeds[i] * 0.35)
            : LIGHT_JEWEL.emerald.clone().lerp(LIGHT_JEWEL.jadeBright, outBarSeeds[i] * 0.4)
        );
      }
      if (outBarMesh.instanceColor) outBarMesh.instanceColor.needsUpdate = true;

      blades.forEach((blade, vIdx) => {
        const col = moeVaultColor(vIdx, nextPalette);
        blade.coreFresnel.uIsDark.value = nextPalette.isDark ? 1 : 0;
        blade.coreFresnel.uRimColor.value.copy(nextPalette.isDark ? col : LIGHT_JEWEL.slateFrame);
        blade.coreFresnel.uRimStrength.value = nextPalette.isDark ? 0.22 : 0.08;
        blade.frameMat.color.copy(
          nextPalette.isDark ? col.clone().lerp(nextPalette.borderStrong, 0.4) : LIGHT_JEWEL.slateFrame
        );
        const cols = bladeDensityCols[vIdx];
        const rows = 10;
        let k = 0;
        for (let r = 0; r < rows; r += 1) {
          for (let c = 0; c < cols; c += 1) {
            blade.coreMesh.setColorAt(
              k,
              col.clone().lerp(SHARED_WHITE, nextPalette.isDark ? (c / cols) * 0.08 : 0)
            );
            k += 1;
          }
        }
        if (blade.coreMesh.instanceColor) blade.coreMesh.instanceColor.needsUpdate = true;
        blade.inRibbonMat.uniforms.uIsDark.value = nextPalette.isDark ? 1 : 0;
        blade.inRibbonMat.uniforms.uBaseColor.value.set(nextPalette.isDark ? "#14b8a6" : "#334155");
        blade.inRibbonMat.uniforms.uPulseColor.value.copy(col);
        blade.inRibbonMat.uniforms.uPolicyColor.value.set(nextPalette.isDark ? "#38bdf8" : "#0f766e");
        blade.inRibbonMat.blending = THREE.NormalBlending;

        blade.outRibbonMat.uniforms.uIsDark.value = nextPalette.isDark ? 1 : 0;
        blade.outRibbonMat.uniforms.uBaseColor.value.set(nextPalette.isDark ? "#14b8a6" : "#334155");
        blade.outRibbonMat.uniforms.uPulseColor.value.copy(
          nextPalette.isDark ? nextPalette.outgoing : LIGHT_JEWEL.emerald
        );
        blade.outRibbonMat.uniforms.uPolicyColor.value.set(nextPalette.isDark ? "#38bdf8" : "#0f766e");
        blade.outRibbonMat.blending = THREE.NormalBlending;
      });

      stageFrameMat.color.copy(nextPalette.isDark ? nextPalette.borderSubtle : LIGHT_JEWEL.slateWire);
      dartMat.opacity = nextPalette.isDark ? 0.9 : 0.96;
      dartMat.blending = nextPalette.isDark ? THREE.AdditiveBlending : THREE.NormalBlending;
      floorGrid.material.color.copy(nextPalette.isDark ? nextPalette.borderSubtle : LIGHT_JEWEL.slateMask);
      floorGrid.material.opacity = nextPalette.isDark ? 0.16 : 0.34;
    },

    onResize(_width: number, height: number) {
      const vh = Math.max(1, height);
      ingressRibbonMat.uniforms.uViewportHeight.value = vh;
      for (const blade of blades) {
        blade.inRibbonMat.uniforms.uViewportHeight.value = vh;
        blade.outRibbonMat.uniforms.uViewportHeight.value = vh;
      }
    },

    onPointerPick(
      _clientX: number,
      _clientY: number,
      _rect: DOMRect,
      _camera: THREE.PerspectiveCamera,
      raycaster: THREE.Raycaster
    ): SceneSelectResult {
      const hits = raycaster.intersectObjects(pickables, false);
      if (hits.length > 0) {
        const role = hits[0].object.userData.pickRole as string | undefined;
        if (role === "ingress") {
          selectedRole = "ingress";
          selectedPod = -1;
          ctx.onMlLayerSelect?.(MOE_INGRESS_LAYER);
          return {
            kind: "ml",
            mlLayer: MOE_INGRESS_LAYER,
            focusPosition: ingressPos.clone(),
            focusDistance: 146,
          };
        }
        if (role === "router") {
          selectedRole = "router";
          selectedPod = -1;
          ctx.onMlLayerSelect?.(MOE_ROUTER_LAYER);
          return {
            kind: "ml",
            mlLayer: MOE_ROUTER_LAYER,
            focusPosition: routerPos.clone(),
            focusDistance: 162,
          };
        }
        if (role === "synthesis") {
          selectedRole = "synthesis";
          selectedPod = -1;
          ctx.onMlLayerSelect?.(MOE_SYNTHESIS_LAYER);
          return {
            kind: "ml",
            mlLayer: MOE_SYNTHESIS_LAYER,
            focusPosition: synthPos.clone(),
            focusDistance: 158,
          };
        }
        if (role === "pod") {
          const pIdx = hits[0].object.userData.podIdx as number;
          const layer = MOE_EXPERT_LAYERS[pIdx];
          if (layer) {
            selectedRole = "pod";
            selectedPod = pIdx;
            ctx.onMlLayerSelect?.(layer);
            return {
              kind: "ml",
              mlLayer: layer,
              focusPosition: MOE_VAULT_POSITIONS[pIdx].clone(),
              focusDistance: 128,
            };
          }
        }
      }
      selectedRole = "none";
      selectedPod = -1;
      ctx.onMlLayerSelect?.(null);
      return { kind: "none", mlLayer: null };
    },

    getProjectedLabels(state: SceneRuntimeState): ProjectedLabelCandidate[] {
      if (state.zenMode || !state.showLabels) return [];
      const activePalette = currentPalette;
      const activeCount = selectedRole === "pod" ? 1 : activeSet.size;
      const out: ProjectedLabelCandidate[] = [
        {
          text: state.isFa ? MOE_INGRESS_LAYER.nameFa : MOE_INGRESS_LAYER.name,
          sub: state.camDist < 280 ? (state.isFa ? MOE_INGRESS_LAYER.subtitleFa : MOE_INGRESS_LAYER.subtitle) : undefined,
          pos: new THREE.Vector3(ingressPos.x, 56, 0),
          isFocus: selectedRole === "ingress",
          alwaysKeep: true,
          clampToViewport: true,
          tint: activePalette.isDark ? `#${activePalette.incoming.getHexString()}` : "#0369a1",
        },
        {
          text: state.isFa ? MOE_ROUTER_LAYER.nameFa : MOE_ROUTER_LAYER.name,
          sub: state.isFa ? `فعال: ${activeCount}/5` : `k=${activeCount}/5 active`,
          pos: new THREE.Vector3(routerPos.x, 38, 0),
          isFocus: selectedRole === "router",
          alwaysKeep: true,
          clampToViewport: true,
          tint: activePalette.isDark ? `#${activePalette.primary.getHexString()}` : "#0f766e",
        },
        {
          text: state.isFa ? MOE_SYNTHESIS_LAYER.nameFa : MOE_SYNTHESIS_LAYER.name,
          sub: state.camDist < 280 ? (state.isFa ? MOE_SYNTHESIS_LAYER.subtitleFa : MOE_SYNTHESIS_LAYER.subtitle) : undefined,
          pos: new THREE.Vector3(synthPos.x, 56, 0),
          isFocus: selectedRole === "synthesis",
          alwaysKeep: true,
          clampToViewport: true,
          tint: activePalette.isDark ? `#${activePalette.outgoing.getHexString()}` : "#047857",
        },
      ];

      MOE_EXPERT_LAYERS.forEach((layer, i) => {
        const pos = MOE_VAULT_POSITIONS[i];
        const isActive = selectedRole === "pod" ? selectedPod === i : activeSet.has(i);
        out.push({
          text: state.isFa ? layer.nameFa : layer.name,
          sub: isActive ? (state.isFa ? "فعال" : "ACTIVE") : undefined,
          pos: new THREE.Vector3(pos.x, i % 2 === 0 ? 54 : -54, pos.z),
          isFocus: selectedPod === i || isActive,
          alwaysKeep: true,
          clampToViewport: true,
          tint: moeVaultLabelHex(i, activePalette),
        });
      });

      return out;
    },

    getCameraPreset(preset: CameraPreset): SceneCameraPresetView {
      if (preset === "wide") {
        return {
          position: new THREE.Vector3(4, 118, 495),
          target: new THREE.Vector3(0, 0, 0),
          minDistance: 72,
          maxDistance: 960,
        };
      }
      if (preset === "tunnel") {
        return {
          position: new THREE.Vector3(-175, 42, 32),
          target: new THREE.Vector3(225, 0, 0),
          minDistance: 54,
          maxDistance: 920,
        };
      }
      return {
        position: new THREE.Vector3(145, 138, 355),
        target: new THREE.Vector3(8, 0, 0),
        minDistance: 72,
        maxDistance: 920,
      };
    },

    dispose() {
      disposeObjectTree(group);
    },
  };
}

/**
 * Factory building one of three volumetric 3D ML studio architectures
 * with full Dark/Light parity, theme-aware lighting, and interactive dissection.
 */
export function buildMlConceptScene(
  concept: MlConceptId,
  ctx: MlSceneContext
): SceneController {
  if (concept === "cortical") return buildCorticalScene(ctx);
  if (concept === "moe") return buildMoeScene(ctx);
  return buildTransformerScene(ctx);
}
