/* eslint-disable @typescript-eslint/no-require-imports -- CommonJS test loader transpiles TS source contracts. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const Module = require("node:module");
const path = require("node:path");
const { afterEach, beforeEach, test } = require("node:test");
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
    },
    fileName: filename,
  });
  module._compile(compiled.outputText, filename);
};

const { GET } = require("../app/api/system/v2-defense-status/route.ts");
const {
  normalizeV2DefenseStatus,
  defenseBadgeLabel,
} = require("../lib/system/v2DefenseStatus.ts");
const { NextRequest } = require("next/server");

const authEnvironmentKeys = [
  "AZARK_OWNER_PRINCIPAL_ID",
  "AZARK_OWNER_PASSPHRASE",
  "AZARK_BFF_SESSION_SECRET",
  "AZARK_BFF_SESSION_REVOCATION_DIR",
  "AZARK_OWNER_AUTH_FILE",
  "AZARK_VIEWER_KEY",
  "AZARK_BACKEND_BASE_URL",
];
let originalEnvironment;
const originalFetch = global.fetch;

beforeEach(() => {
  originalEnvironment = Object.fromEntries(
    authEnvironmentKeys.map((key) => [key, process.env[key]])
  );
  for (const key of authEnvironmentKeys) delete process.env[key];
});

afterEach(() => {
  for (const [key, value] of Object.entries(originalEnvironment)) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
  global.fetch = originalFetch;
});

function completePayload() {
  return {
    version: "2.0.0-mit",
    defenses: {
      mcp_hash_pinning: { enabled: true, mode: "tofu", pinned_count: 4 },
      privacy_gate: {
        enabled: true,
        d3_egress_blocked: true,
        egress_mode: "LOCAL_ONLY",
      },
      ifc_policy_gate: { enabled: true, active_engine: "FlowEngine" },
      flowsh_sandbox: { enabled: true, bwrap_available: true },
      living_memory: {
        bitemporal_enabled: true,
        amemguard_enabled: true,
        retrieval_acl_enabled: true,
      },
      skill_router: {
        enabled: true,
        max_active_skills: 3,
        meta_skill_compiler: true,
      },
      nightly_evolution: {
        enabled: false,
        mode: "dry_run",
        sleep_gate_ready: true,
      },
    },
  };
}

test("v2 defense BFF route rejects a request without an owner session", async () => {
  let upstreamCalled = false;
  global.fetch = async () => {
    upstreamCalled = true;
    throw new Error("upstream must not be called");
  };

  for (const headers of [{}, { cookie: "azark_operator_session=invalid-token" }]) {
    const response = await GET(
      new NextRequest("http://localhost:3000/api/system/v2-defense-status", {
        headers,
      })
    );
    assert.equal(response.status, 401);
    assert.deepEqual(await response.json(), {
      error: "Owner authentication is required.",
    });
  }
  assert.equal(upstreamCalled, false);
});

test("normalization derives active and dry-run badges from the expected contract", () => {
  const normalized = normalizeV2DefenseStatus(completePayload());

  assert.equal(normalized.version, "2.0.0-mit");
  assert.equal(normalized.pillars.length, 7);
  assert.deepEqual(
    normalized.pillars.map((pillar) => pillar.status),
    ["active", "active", "active", "active", "active", "active", "dry-run"]
  );
  assert.equal(defenseBadgeLabel("active"), "Active");
  assert.equal(defenseBadgeLabel("dry-run"), "Dry-Run");
});

test("normalization marks degraded defenses and malformed backend errors unavailable", () => {
  const degradedPayload = completePayload();
  degradedPayload.defenses.privacy_gate.d3_egress_blocked = false;
  degradedPayload.defenses.flowsh_sandbox.bwrap_available = false;
  degradedPayload.defenses.skill_router.max_active_skills = 5;

  const degraded = normalizeV2DefenseStatus(degradedPayload);
  assert.equal(degraded.pillars[1].status, "degraded");
  assert.equal(degraded.pillars[3].status, "degraded");
  assert.equal(degraded.pillars[5].status, "degraded");

  const error = normalizeV2DefenseStatus({ error: "backend unavailable" });
  assert.equal(error.hasError, true);
  assert.ok(error.pillars.every((pillar) => pillar.status === "unavailable"));
  assert.equal(defenseBadgeLabel("degraded"), "Degraded");
  assert.equal(defenseBadgeLabel("unavailable"), "Unavailable");
});

test("defense card is mounted only in the System security workspace", () => {
  const systemHub = fs.readFileSync(
    path.join(projectRoot, "components/system/SystemPolicyHub.tsx"),
    "utf8"
  );
  assert.match(systemHub, /<V2DefenseStatusCard\s*\/>/);
  assert.match(systemHub, /subView === "security"/);
  assert.doesNotMatch(
    fs.readFileSync(path.join(projectRoot, "components/chat/ChatConsole.tsx"), "utf8"),
    /V2DefenseStatusCard/
  );
});

test("defense status card wires bilingual locale labels and pillar descriptions", () => {
  const card = fs.readFileSync(
    path.join(projectRoot, "components/system/V2DefenseStatusCard.tsx"),
    "utf8"
  );
  assert.match(card, /useAzarkLocale/);
  assert.match(card, /locale === "fa"/);
  assert.match(card, /فعال/);
  assert.match(card, /اجرای آزمایشی/);
  assert.match(card, /در دسترس نیست/);
  assert.match(card, /پایدار روی/);
  assert.match(card, /mcp_hash_pinning/);
  assert.match(card, /privacy_gate/);
  assert.match(card, /ifc_policy_gate/);
  assert.match(card, /flowsh_sandbox/);
  assert.match(card, /living_memory/);
  assert.match(card, /skill_router/);
  assert.match(card, /nightly_evolution/);
});
