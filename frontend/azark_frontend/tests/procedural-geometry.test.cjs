/* eslint-disable @typescript-eslint/no-require-imports -- CommonJS supports the Node TypeScript test loader. */
const assert = require("node:assert/strict");
const { test } = require("node:test");
const fs = require("node:fs");
const ts = require("typescript");

require.extensions[".ts"] = (module, filename) => {
  const source = fs.readFileSync(filename, "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      esModuleInterop: true,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
    fileName: filename,
  });
  module._compile(compiled.outputText, filename);
};

const {
  buildProceduralMesh,
  projectVertices,
  resolveOperatorVisualMode,
  normalizeFusionTier,
  normalizeModelTier,
  normalizeReviewGate,
  resolveThermalState,
} = require("../lib/operator/proceduralGeometry.ts");

const PRESETS = ["icosahedron", "torus_lattice", "orbital_prism"];

test("procedural mesh generation is deterministic for every preset", () => {
  for (const preset of PRESETS) {
    const first = buildProceduralMesh(preset);
    const second = buildProceduralMesh(preset);

    assert.equal(first.preset, preset);
    assert.deepEqual(first, second, `${preset} mesh must be deterministic`);
    assert.ok(first.vertices.length > 0, `${preset} must contain vertices`);
    assert.ok(first.edges.length > 0, `${preset} must contain edges`);

    for (const vertex of first.vertices) {
      assert.ok(Number.isFinite(vertex.x));
      assert.ok(Number.isFinite(vertex.y));
      assert.ok(Number.isFinite(vertex.z));
    }

    for (const edge of first.edges) {
      assert.ok(edge.a >= 0 && edge.a < first.vertices.length, `${preset} edge.a out of range`);
      assert.ok(edge.b >= 0 && edge.b < first.vertices.length, `${preset} edge.b out of range`);
      assert.notEqual(edge.a, edge.b, `${preset} edge must connect distinct vertices`);
    }
  }

  assert.equal(buildProceduralMesh("icosahedron").vertices.length, 12);
  assert.equal(buildProceduralMesh("torus_lattice").vertices.length, 96);
  assert.equal(buildProceduralMesh("orbital_prism").vertices.length, 18);
});

test("3D-to-2D projection is deterministic, finite, and fitted inside the viewport", () => {
  const mesh = buildProceduralMesh("torus_lattice");
  const options = {
    width: 480,
    height: 340,
    rotationX: 0.42,
    rotationY: 0.83,
    scale: 0.82,
    focalLength: 3.6,
    padding: 30,
  };

  const first = projectVertices(mesh, options);
  const second = projectVertices(mesh, options);
  assert.deepEqual(first, second, "projection must be deterministic for identical inputs");
  assert.equal(first.vertices.length, mesh.vertices.length);
  assert.equal(first.edges.length, mesh.edges.length);

  for (const vertex of first.vertices) {
    assert.ok(Number.isFinite(vertex.x));
    assert.ok(Number.isFinite(vertex.y));
    assert.ok(Number.isFinite(vertex.depth));
    assert.ok(vertex.x >= 0 && vertex.x <= options.width, "x must remain inside the viewport");
    assert.ok(vertex.y >= 0 && vertex.y <= options.height, "y must remain inside the viewport");
  }
});

test("changing rotation produces different projected coordinates", () => {
  const mesh = buildProceduralMesh("orbital_prism");
  const base = { width: 480, height: 340, rotationX: 0.3, scale: 0.8, padding: 30 };
  const atZero = projectVertices(mesh, { ...base, rotationY: 0 });
  const rotated = projectVertices(mesh, { ...base, rotationY: 1.1 });

  assert.notDeepEqual(atZero.vertices, rotated.vertices);
  assert.notEqual(atZero.vertices[0].x, rotated.vertices[0].x);
});

test("telemetry resolves to distinct fusion, model, review, and thermal visual modes", () => {
  const single = resolveOperatorVisualMode({
    fusion_tier: "single",
    model_tier: "student",
    self_review_gate: "pending",
  });
  assert.equal(single.fusionTier, "single");
  assert.equal(single.modelTier, "student");
  assert.equal(single.reviewGate, "pending");
  assert.equal(single.thermalState, "unknown");
  assert.equal(single.shapePreset, "icosahedron");
  assert.equal(single.ringCount, 1);

  const cascade = resolveOperatorVisualMode({
    fusion_tier: "cascade",
    model_tier: "teacher",
    self_review_gate: "verified",
    thermal_celsius: 70,
  });
  assert.equal(cascade.fusionTier, "cascade");
  assert.equal(cascade.modelTier, "teacher");
  assert.equal(cascade.reviewGate, "verified");
  assert.equal(cascade.thermalState, "nominal");
  assert.equal(cascade.shapePreset, "torus_lattice");
  assert.equal(cascade.ringCount, 2);
  assert.ok(cascade.coreScale > single.coreScale);

  const critique = resolveOperatorVisualMode({
    fusionTier: "critique",
    modelTier: "27B",
    selfReviewGate: "verified",
    thermalCelsius: 84,
  });
  assert.equal(critique.fusionTier, "critique");
  assert.equal(critique.modelTier, "teacher");
  assert.equal(critique.thermalState, "critical");
  assert.equal(critique.shapePreset, "orbital_prism");
  assert.equal(critique.ringCount, 3);
  assert.ok(critique.energy > cascade.energy);
  assert.equal(critique.palette.glow, "#F43F5E");
});

test("thermal thresholds and telemetry normalizers stay deterministic", () => {
  assert.equal(resolveThermalState(70), "nominal");
  assert.equal(resolveThermalState(75.9), "nominal");
  assert.equal(resolveThermalState(76), "warm");
  assert.equal(resolveThermalState(81.9), "warm");
  assert.equal(resolveThermalState(82), "critical");
  assert.equal(resolveThermalState(Number.NaN), "unknown");
  assert.equal(resolveThermalState(null), "unknown");
  assert.equal(resolveThermalState(undefined), "unknown");

  assert.equal(normalizeFusionTier("Serialized Critique"), "critique");
  assert.equal(normalizeFusionTier("cascade mode"), "cascade");
  assert.equal(normalizeFusionTier("unexpected"), "single");
  assert.equal(normalizeModelTier("27B Teacher"), "teacher");
  assert.equal(normalizeModelTier("student-4b"), "student");
  assert.equal(normalizeReviewGate("verified"), "verified");
  assert.equal(normalizeReviewGate("pending"), "pending");
});
