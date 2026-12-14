/**
 * Deterministic parametric geometry and operator telemetry mapping for the
 * ProceduralCoreStage. This module is intentionally free of React and browser
 * dependencies so it can be verified with real Node tests.
 */

export type ProceduralShapePreset = "icosahedron" | "torus_lattice" | "orbital_prism";

export type FusionTier = "single" | "cascade" | "critique";
export type ModelTier = "student" | "teacher";
export type ReviewGate = "verified" | "pending";
export type ThermalState = "nominal" | "warm" | "critical" | "unknown";

export interface Vec3 {
  x: number;
  y: number;
  z: number;
}

export interface Vec2 {
  x: number;
  y: number;
}

export interface Edge {
  a: number;
  b: number;
}

export interface ProceduralMesh {
  preset: ProceduralShapePreset;
  vertices: Vec3[];
  edges: Edge[];
}

export interface ProjectionOptions {
  width: number;
  height: number;
  rotationX?: number;
  rotationY?: number;
  scale?: number;
  focalLength?: number;
  padding?: number;
}

export interface ProjectedVertex extends Vec2 {
  depth: number;
  perspective: number;
}

export interface ProjectionResult {
  vertices: ProjectedVertex[];
  edges: Edge[];
}

export interface OperatorTelemetry {
  fusion_tier?: FusionTier | string;
  fusionTier?: FusionTier | string;
  model_tier?: ModelTier | string;
  modelTier?: ModelTier | string;
  self_review_gate?: ReviewGate | string;
  selfReviewGate?: ReviewGate | string;
  thermal_celsius?: number | null;
  thermalCelsius?: number | null;
  active_jobs?: number;
  waiting_jobs?: number;
}

export interface OperatorPalette {
  primary: string;
  secondary: string;
  accent: string;
  glow: string;
}

export interface OperatorVisualMode {
  fusionTier: FusionTier;
  modelTier: ModelTier;
  reviewGate: ReviewGate;
  thermalState: ThermalState;
  shapePreset: ProceduralShapePreset;
  ringCount: number;
  coreScale: number;
  energy: number;
  palette: OperatorPalette;
}

const TAU = Math.PI * 2;

function normalizeToUnitSphere(vertex: Vec3, radius: number): Vec3 {
  const length = Math.hypot(vertex.x, vertex.y, vertex.z) || 1;
  return {
    x: (vertex.x / length) * radius,
    y: (vertex.y / length) * radius,
    z: (vertex.z / length) * radius,
  };
}

function buildIcosahedron(): ProceduralMesh {
  const t = (1 + Math.sqrt(5)) / 2;
  const raw: Vec3[] = [
    { x: -1, y: t, z: 0 },
    { x: 1, y: t, z: 0 },
    { x: -1, y: -t, z: 0 },
    { x: 1, y: -t, z: 0 },
    { x: 0, y: -1, z: t },
    { x: 0, y: 1, z: t },
    { x: 0, y: -1, z: -t },
    { x: 0, y: 1, z: -t },
    { x: t, y: 0, z: -1 },
    { x: t, y: 0, z: 1 },
    { x: -t, y: 0, z: -1 },
    { x: -t, y: 0, z: 1 },
  ];
  const vertices = raw.map((vertex) => normalizeToUnitSphere(vertex, 1));

  let shortest = Number.POSITIVE_INFINITY;
  for (let i = 0; i < vertices.length; i += 1) {
    for (let j = i + 1; j < vertices.length; j += 1) {
      const a = vertices[i];
      const b = vertices[j];
      const distance = Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z);
      if (distance < shortest) shortest = distance;
    }
  }

  const edges: Edge[] = [];
  const threshold = shortest * 1.05;
  for (let i = 0; i < vertices.length; i += 1) {
    for (let j = i + 1; j < vertices.length; j += 1) {
      const a = vertices[i];
      const b = vertices[j];
      const distance = Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z);
      if (distance <= threshold) edges.push({ a: i, b: j });
    }
  }

  return { preset: "icosahedron", vertices, edges };
}

function buildTorusLattice(majorSegments = 12, minorSegments = 8): ProceduralMesh {
  const majorRadius = 1;
  const tubeRadius = 0.34;
  const vertices: Vec3[] = [];
  const edges: Edge[] = [];

  for (let i = 0; i < majorSegments; i += 1) {
    const u = (i / majorSegments) * TAU;
    for (let j = 0; j < minorSegments; j += 1) {
      const v = (j / minorSegments) * TAU;
      const ring = majorRadius + tubeRadius * Math.cos(v);
      vertices.push({
        x: ring * Math.cos(u),
        y: tubeRadius * Math.sin(v),
        z: ring * Math.sin(u),
      });
    }
  }

  const index = (i: number, j: number) => (i % majorSegments) * minorSegments + (j % minorSegments);
  for (let i = 0; i < majorSegments; i += 1) {
    for (let j = 0; j < minorSegments; j += 1) {
      edges.push({ a: index(i, j), b: index(i + 1, j) });
      edges.push({ a: index(i, j), b: index(i, j + 1) });
    }
  }

  return { preset: "torus_lattice", vertices, edges };
}

function buildOrbitalPrism(rings = 3, sides = 6): ProceduralMesh {
  const vertices: Vec3[] = [];
  const edges: Edge[] = [];
  const radius = 1;
  const height = 0.9;

  for (let ring = 0; ring < rings; ring += 1) {
    const y = rings === 1 ? 0 : -height / 2 + (height * ring) / (rings - 1);
    const offset = (ring % 2) * (Math.PI / sides);
    for (let side = 0; side < sides; side += 1) {
      const angle = offset + (side / sides) * TAU;
      vertices.push({ x: Math.cos(angle) * radius, y, z: Math.sin(angle) * radius });
    }
  }

  const index = (ring: number, side: number) => ring * sides + (side % sides);
  for (let ring = 0; ring < rings; ring += 1) {
    for (let side = 0; side < sides; side += 1) {
      edges.push({ a: index(ring, side), b: index(ring, side + 1) });
      if (ring < rings - 1) {
        edges.push({ a: index(ring, side), b: index(ring + 1, side) });
        edges.push({ a: index(ring, side), b: index(ring + 1, side + 1) });
      }
    }
  }

  return { preset: "orbital_prism", vertices, edges };
}

export function buildProceduralMesh(preset: ProceduralShapePreset): ProceduralMesh {
  if (preset === "torus_lattice") return buildTorusLattice();
  if (preset === "orbital_prism") return buildOrbitalPrism();
  return buildIcosahedron();
}

export function rotateVec3(vertex: Vec3, rotationX: number, rotationY: number): Vec3 {
  const cosY = Math.cos(rotationY);
  const sinY = Math.sin(rotationY);
  const xY = vertex.x * cosY + vertex.z * sinY;
  const zY = -vertex.x * sinY + vertex.z * cosY;

  const cosX = Math.cos(rotationX);
  const sinX = Math.sin(rotationX);
  const yX = vertex.y * cosX - zY * sinX;
  const zX = vertex.y * sinX + zY * cosX;

  return { x: xY, y: yX, z: zX };
}

export function projectVertices(
  mesh: ProceduralMesh,
  options: ProjectionOptions
): ProjectionResult {
  const {
    width,
    height,
    rotationX = 0,
    rotationY = 0,
    scale = 1,
    focalLength = 3.4,
    padding = 20,
  } = options;

  const rotated = mesh.vertices.map((vertex) => rotateVec3(vertex, rotationX, rotationY));
  const perspectives = rotated.map((vertex) => focalLength / (focalLength + vertex.z));
  const maxRadius = rotated.reduce((acc, vertex, index) => {
    const projectedRadius = Math.hypot(vertex.x, vertex.y) * Math.abs(perspectives[index]);
    return Math.max(acc, projectedRadius);
  }, 1e-6);

  const available = Math.max(1, Math.min(width, height) / 2 - padding);
  const fit = (available * scale) / maxRadius;

  const vertices = rotated.map((vertex, index) => ({
    x: width / 2 + vertex.x * fit * perspectives[index],
    y: height / 2 + vertex.y * fit * perspectives[index],
    depth: vertex.z,
    perspective: perspectives[index],
  }));

  return { vertices, edges: mesh.edges };
}

export function normalizeFusionTier(value: unknown): FusionTier {
  const normalized = String(value ?? "").toLowerCase();
  if (normalized.includes("critique")) return "critique";
  if (normalized.includes("cascade")) return "cascade";
  return "single";
}

export function normalizeModelTier(value: unknown): ModelTier {
  const normalized = String(value ?? "").toLowerCase();
  if (normalized.includes("teacher") || normalized.includes("27")) return "teacher";
  return "student";
}

export function normalizeReviewGate(value: unknown): ReviewGate {
  const normalized = String(value ?? "").toLowerCase();
  if (normalized === "verified" || normalized === "pass" || normalized === "passed") {
    return "verified";
  }
  return "pending";
}

export function resolveThermalState(celsius: number | null | undefined): ThermalState {
  if (typeof celsius !== "number" || !Number.isFinite(celsius)) return "unknown";
  if (celsius >= 82) return "critical";
  if (celsius >= 76) return "warm";
  return "nominal";
}

function fusionPrimary(tier: FusionTier): string {
  if (tier === "critique") return "#FBBF24";
  if (tier === "cascade") return "#34D399";
  return "#38BDF8";
}

function thermalGlow(state: ThermalState): string {
  if (state === "critical") return "#F43F5E";
  if (state === "warm") return "#FB923C";
  if (state === "nominal") return "#34D399";
  return "#64748B";
}

export function resolveOperatorVisualMode(telemetry: OperatorTelemetry = {}): OperatorVisualMode {
  const fusionTier = normalizeFusionTier(telemetry.fusion_tier ?? telemetry.fusionTier);
  const modelTier = normalizeModelTier(telemetry.model_tier ?? telemetry.modelTier);
  const reviewGate = normalizeReviewGate(telemetry.self_review_gate ?? telemetry.selfReviewGate);
  const thermalState = resolveThermalState(
    telemetry.thermal_celsius ?? telemetry.thermalCelsius
  );

  const shapePreset: ProceduralShapePreset =
    fusionTier === "critique"
      ? "orbital_prism"
      : fusionTier === "cascade"
        ? "torus_lattice"
        : "icosahedron";

  const ringCount = fusionTier === "critique" ? 3 : fusionTier === "cascade" ? 2 : 1;
  const coreScale = modelTier === "teacher" ? 1.25 : 1;
  const fusionEnergy = fusionTier === "critique" ? 0.35 : fusionTier === "cascade" ? 0.2 : 0.1;
  const reviewEnergy = reviewGate === "verified" ? 0.1 : 0;
  const thermalEnergy = thermalState === "critical" ? 0.25 : thermalState === "warm" ? 0.1 : 0;
  const energy = Math.min(1, 0.35 + fusionEnergy + reviewEnergy + thermalEnergy);

  return {
    fusionTier,
    modelTier,
    reviewGate,
    thermalState,
    shapePreset,
    ringCount,
    coreScale,
    energy,
    palette: {
      primary: fusionPrimary(fusionTier),
      secondary: modelTier === "teacher" ? "#A78BFA" : "#22D3EE",
      accent: reviewGate === "verified" ? "#34D399" : "#F59E0B",
      glow: thermalGlow(thermalState),
    },
  };
}
