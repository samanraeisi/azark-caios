const assert = require("node:assert/strict");
const { afterEach, beforeEach, test } = require("node:test");
const { createHash } = require("node:crypto");
const fs = require("node:fs");
const Module = require("node:module");
const os = require("node:os");
const path = require("node:path");
const ts = require("typescript");

require.extensions[".ts"] = (module, filename) => {
  const source = fs.readFileSync(filename, "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
    fileName: filename,
  });
  module._compile(compiled.outputText, filename);
};

const {
  getModelProvisioningStatus,
  verifyModelArtifact,
} = require("../src/core/llm/modelManifest.ts");

const modelId = "local-test-model";
const fileName = "local-test-model.gguf";
let directory;
let artifactPath;
let bytes;

beforeEach(() => {
  directory = fs.mkdtempSync(path.join(os.tmpdir(), "azark-model-integrity-"));
  artifactPath = path.join(directory, fileName);
  bytes = Buffer.from("real temporary GGUF test artifact");
  fs.writeFileSync(artifactPath, bytes);
});

afterEach(() => {
  fs.rmSync(directory, { recursive: true, force: true });
});

function manifestFor(sha256) {
  return {
    version: 1,
    models: [{ id: modelId, fileName, sha256, source: "app_document" }],
  };
}

async function hashFile(filePath) {
  return createHash("sha256").update(fs.readFileSync(filePath)).digest("hex");
}

test("missing and malformed pinned hashes fail closed", async () => {
  const manifest = manifestFor("");
  assert.equal(getModelProvisioningStatus(modelId, manifest).configured, false);
  await assert.rejects(
    verifyModelArtifact(modelId, artifactPath, directory, manifest, hashFile),
    /invalid pinned manifest entry/i
  );
});

test("the checked-in manifest reports models as unconfigured until a pin is reviewed", () => {
  const status = getModelProvisioningStatus("qwen2.5-0.5b-instruct-q4_k_m.gguf");
  assert.equal(status.configured, false);
  assert.match(status.message, /no model weights are bundled/i);
});

test("a mismatched computed SHA-256 digest rejects the artifact", async () => {
  await assert.rejects(
    verifyModelArtifact(modelId, artifactPath, directory, manifestFor("a".repeat(64)), hashFile),
    /failed its pinned sha-256 integrity check/i
  );
});

test("a real temporary artifact with the matching SHA-256 digest is accepted", async () => {
  const expectedHash = createHash("sha256").update(bytes).digest("hex");
  await assert.doesNotReject(
    verifyModelArtifact(modelId, artifactPath, directory, manifestFor(expectedHash), hashFile)
  );
});

test("paths outside the configured application directory are rejected", async () => {
  const expectedHash = createHash("sha256").update(bytes).digest("hex");
  await assert.rejects(
    verifyModelArtifact(
      modelId,
      `${directory}/../${fileName}`,
      directory,
      manifestFor(expectedHash),
      hashFile
    ),
    /outside its configured application storage path/i
  );
});
