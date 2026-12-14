/* eslint-disable @typescript-eslint/no-require-imports -- CommonJS supports the Node TypeScript test loader. */
const assert = require("node:assert/strict");
const { test } = require("node:test");
const fs = require("node:fs");
const Module = require("node:module");
const path = require("node:path");
const ts = require("typescript");

const projectRoot = path.resolve(__dirname, "..");
const originalResolveFilename = Module._resolveFilename;
Module._resolveFilename = function (request, parent, isMain, options) {
  const resolvedRequest = request.startsWith("@/")
    ? path.join(projectRoot, request.slice(2))
    : request;
  return originalResolveFilename.call(this, resolvedRequest, parent, isMain, options);
};

require.extensions[".ts"] = (module, filename) => {
  const source = fs.readFileSync(filename, "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      esModuleInterop: true,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      strict: true,
    },
    fileName: filename,
  });
  module._compile(compiled.outputText, filename);
};

const {
  base64urlEncode,
  base64urlDecode,
  isWebAuthnSupported,
  classifyRiskTier,
  buildStepUpPayload,
  tierConfig,
} = require("../lib/webauthn.ts");

const encoder = new TextEncoder();
const decoder = new TextDecoder();

test("base64url encodes to URL-safe text without padding", () => {
  const text = "Azark PolicyGate Tier 3 step-up challenge";
  const bytes = encoder.encode(text);
  const encoded = base64urlEncode(bytes);

  assert.equal(typeof encoded, "string");
  assert.ok(/^[A-Za-z0-9_-]+$/.test(encoded), "encoded value must be URL-safe base64url");
  assert.ok(!encoded.includes("="), "base64url must strip padding");
});

test("base64url decode reverses base64url encode (round-trip)", () => {
  const cases = [
    "",
    "A",
    "Azark",
    "0123456789abcdef",
    "Tier 3 · High-Impact Step-Up Required · action_fingerprint",
    encoder.encode("binary \u0000\u00ff\u007f bytes"),
  ];

  for (const caze of cases) {
    const bytes = typeof caze === "string" ? encoder.encode(caze) : caze;
    const decoded = base64urlDecode(base64urlEncode(bytes));
    assert.deepEqual(Array.from(decoded), Array.from(bytes));
    assert.equal(decoder.decode(decoded), decoder.decode(bytes));
  }
});

test("base64url accepts alternate alphabets and re-encodes canonically", () => {
  const standard = base64urlEncode(encoder.encode("Azark"));
  const withPlusSlash = standard.replace(/-/g, "+").replace(/_/g, "/");
  const roundAgain = base64urlEncode(base64urlDecode(withPlusSlash));
  assert.equal(roundAgain, standard);
});

test("isWebAuthnSupported is SSR-safe in Node and returns a boolean", () => {
  const result = isWebAuthnSupported();
  assert.equal(typeof result, "boolean");
  assert.equal(result, false, "Node test environment has no navigator.credentials.get");
});

test("classifyRiskTier defaults to Tier 2 and honors the additive risk_tier field", () => {
  assert.equal(classifyRiskTier(undefined), 2);
  assert.equal(classifyRiskTier(null), 2);
  assert.equal(classifyRiskTier({}), 2);
  assert.equal(classifyRiskTier({ risk_level: "CRITICAL" }), 2);
  assert.equal(classifyRiskTier({ risk_tier: 2 }), 2);
  assert.equal(classifyRiskTier({ risk_tier: 3 }), 3);
  assert.equal(classifyRiskTier({ risk_tier: 4 }), 4);
});

test("buildStepUpPayload builds a WebAuthn step-up decision matching the frozen contract", () => {
  const payload = buildStepUpPayload("webauthn", {
    challengeId: "ch_abc123",
    actionFingerprint: "fp_deadbeef",
    credential_id: "cred_1",
    authenticator_data: "ad_1",
    client_data_json: "cd_1",
    signature: "sig_1",
  });

  assert.equal(payload.method, "webauthn");
  assert.deepEqual(payload, {
    method: "webauthn",
    challenge_id: "ch_abc123",
    action_fingerprint: "fp_deadbeef",
    credential_id: "cred_1",
    authenticator_data: "ad_1",
    client_data_json: "cd_1",
    signature: "sig_1",
  });
});

test("buildStepUpPayload builds a TOTP + typed confirmation step-up decision matching the frozen contract", () => {
  const payload = buildStepUpPayload("totp_typed", {
    challengeId: "ch_abc123",
    actionFingerprint: "fp_deadbeef",
    totpCode: "123456",
    typedConfirmation: "CONFIRM ABCD1234",
  });

  assert.equal(payload.method, "totp_typed");
  assert.deepEqual(payload, {
    method: "totp_typed",
    challenge_id: "ch_abc123",
    action_fingerprint: "fp_deadbeef",
    totp_code: "123456",
    typed_confirmation: "CONFIRM ABCD1234",
  });
});

test("Tier 4 metadata exposes no approval actions and is permanently locked", () => {
  const tier4 = tierConfig(4);
  assert.equal(tier4.label, "Tier 4 · Permanently Denied by PolicyGate");
  assert.equal(tier4.variant, "crimson");
  assert.equal(tier4.locked, true);
  assert.equal(tier4.directApproval, false);
  assert.equal(tier4.stepUp, false);

  const tier2 = tierConfig(2);
  assert.equal(tier2.label, "Tier 2 · PolicyGate Approval");
  assert.equal(tier2.locked, false);
  assert.equal(tier2.directApproval, true);
  assert.equal(tier2.stepUp, false);

  const tier3 = tierConfig(3);
  assert.equal(tier3.label, "Tier 3 · High-Impact Step-Up Required");
  assert.equal(tier3.variant, "rose");
  assert.equal(tier3.locked, false);
  assert.equal(tier3.directApproval, false);
  assert.equal(tier3.stepUp, true);

  // No tier configuration grants direct approval for Tier 4.
  assert.equal(tierConfig(4).directApproval, false);
  assert.equal(tierConfig(4).stepUp, false);
});
