/* eslint-disable @typescript-eslint/no-require-imports -- CommonJS supports the Node TypeScript test loader. */
const assert = require("node:assert/strict");
const { afterEach, beforeEach, test } = require("node:test");
const crypto = require("node:crypto");
const fs = require("node:fs");
const Module = require("node:module");
const os = require("node:os");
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
      jsx: ts.JsxEmit.ReactJSX,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
    fileName: filename,
  });
  module._compile(compiled.outputText, filename);
};

const { NextRequest } = require("next/server");
const {
  SESSION_COOKIE_NAME,
  createOwnerSessionToken,
  getOwnerAuthConfiguration,
} = require("../lib/bff/securityGuard.ts");
const statusRoute = require("../app/api/cognitive/status/route.ts");
const consolidateRoute = require("../app/api/cognitive/consolidate/route.ts");
const {
  normalizeCognitiveStatus,
  normalizeConsolidationReport,
  sanitizeCognitiveEndpoint,
} = require("../lib/cognitive/normalize.ts");

const authEnvironmentKeys = [
  "AZARK_OWNER_PRINCIPAL_ID",
  "AZARK_OWNER_PASSPHRASE",
  "AZARK_BFF_SESSION_SECRET",
  "AZARK_BFF_SESSION_REVOCATION_DIR",
  "AZARK_OWNER_AUTH_FILE",
  "AZARK_VIEWER_KEY",
  "AZARK_API_KEY",
  "AZARK_ADMIN_KEY",
  "AZARK_BACKEND_BASE_URL",
  "AZARK_ALLOWED_ORIGINS",
  "NODE_ENV",
];

let originalEnvironment;
let originalFetch;
let revocationDirectory;

function makeRequest(pathname, method = "GET", options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.cookie) headers.set("cookie", options.cookie);
  if (options.origin !== false) headers.set("origin", "http://localhost:3000");
  if (options.csrf !== false) headers.set("x-azark-requested-with", "AzarkStudioBFF");
  if (options.body !== undefined) headers.set("content-type", "application/json");
  return new NextRequest(new URL(pathname, "http://localhost:3000"), {
    method,
    headers,
    ...(options.body !== undefined ? { body: JSON.stringify(options.body) } : {}),
  });
}

function makeOwnerCookie() {
  const config = getOwnerAuthConfiguration();
  assert.ok(config, "expected owner auth config");
  return `${SESSION_COOKIE_NAME}=${createOwnerSessionToken(config)}`;
}

beforeEach(() => {
  originalEnvironment = Object.fromEntries(authEnvironmentKeys.map((key) => [key, process.env[key]]));
  originalFetch = global.fetch;
  revocationDirectory = fs.mkdtempSync(path.join(os.tmpdir(), "azark-cognitive-bff-test-"));
  process.env.AZARK_OWNER_PRINCIPAL_ID = "founder-owner";
  process.env.AZARK_OWNER_PASSPHRASE = "owner-passphrase-for-local-session-2026";
  process.env.AZARK_BFF_SESSION_SECRET = crypto.randomBytes(32).toString("hex");
  process.env.AZARK_BFF_SESSION_REVOCATION_DIR = revocationDirectory;
  process.env.AZARK_VIEWER_KEY = "viewer-key-for-cognitive-test";
  process.env.AZARK_API_KEY = "operator-key-for-cognitive-test";
  process.env.AZARK_ADMIN_KEY = "admin-key-for-cognitive-test";
  process.env.AZARK_BACKEND_BASE_URL = "http://127.0.0.1:8000";
  process.env.NODE_ENV = "test";
});

afterEach(() => {
  global.fetch = originalFetch;
  for (const [key, value] of Object.entries(originalEnvironment)) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
  fs.rmSync(revocationDirectory, { recursive: true, force: true });
});

test("cognitive BFF routes fail closed with 401 without owner session", async () => {
  let fetchCalled = false;
  global.fetch = async () => {
    fetchCalled = true;
    throw new Error("should not call backend");
  };

  const statusRes = await statusRoute.GET(makeRequest("/api/cognitive/status"));
  assert.equal(statusRes.status, 401);
  assert.equal(statusRes.headers.get("set-cookie"), null);

  const consolidateRes = await consolidateRoute.POST(
    makeRequest("/api/cognitive/consolidate", "POST", { body: { dry_run: true } })
  );
  assert.equal(consolidateRes.status, 401);
  assert.equal(consolidateRes.headers.get("set-cookie"), null);
  assert.equal(fetchCalled, false);
});

test("GET /api/cognitive/status uses READ key, no-store, sanitizes endpoint, and returns honest offline payload", async () => {
  const cookie = makeOwnerCookie();
  let capturedAuth = "";
  let capturedUrl = "";

  global.fetch = async (url, init) => {
    capturedUrl = String(url);
    capturedAuth = String(init.headers.Authorization || "");
    assert.equal(init.cache, "no-store");
    return new Response(
      JSON.stringify({
        available: true,
        transport: "uds",
        endpoint: "unix:///home/alice/.local/share/azark/azark-cogd.sock",
        graph_version: 7,
        graph_digest: "ab".repeat(32),
        active_sessions: 2,
        read_only_advisory: true,
        baseline_vram_mb: 0,
        engine_version: "0.5.0",
        protocol_version: "1.0",
        reason: "ok",
        advisory: {
          mode: "shadow",
          circuit_open: false,
          consultations_total: 20,
          shadow_agreements: 15,
          advisory_reranks: 0,
          fallbacks_total: 1,
          outcomes_committed: 3,
          outcomes_rejected_fail_closed: 2,
          avg_consult_ms: 4.25,
        },
        last_consolidation: null,
      }),
      { status: 200, headers: { "content-type": "application/json" } }
    );
  };

  const okRes = await statusRoute.GET(makeRequest("/api/cognitive/status", "GET", { cookie }));
  assert.equal(okRes.status, 200);
  assert.equal(capturedUrl, "http://127.0.0.1:8000/api/v1/cognitive/status");
  assert.equal(capturedAuth, "Bearer viewer-key-for-cognitive-test");
  assert.match(okRes.headers.get("cache-control") || "", /no-store/);
  const okBody = await okRes.json();
  assert.equal(okBody.available, true);
  assert.equal(okBody.endpoint, "unix://…/azark-cogd.sock");
  assert.ok(!okBody.endpoint.includes("alice"), "must not leak personal home path");
  assert.equal(okBody.advisory.shadow_agreement_pct, 75);

  global.fetch = async () => {
    throw new TypeError("fetch failed");
  };
  const offlineRes = await statusRoute.GET(makeRequest("/api/cognitive/status", "GET", { cookie }));
  assert.equal(offlineRes.status, 503);
  assert.match(offlineRes.headers.get("cache-control") || "", /no-store/);
  const offlineBody = await offlineRes.json();
  assert.equal(offlineBody.available, false);
  assert.equal(offlineBody.advisory, null);
  assert.equal(offlineBody.graph_version, null);
  assert.equal(offlineBody.reason, "backend_unreachable");
});

test("POST /api/cognitive/consolidate enforces ADMIN tier, CSRF, dry_run default, and fail-closed apply guards", async () => {
  const cookie = makeOwnerCookie();
  let backendCalls = 0;
  let lastPayload = null;
  let lastAuth = "";

  global.fetch = async (_url, init) => {
    backendCalls += 1;
    lastAuth = String(init.headers.Authorization || "");
    lastPayload = JSON.parse(String(init.body || "{}"));
    return new Response(
      JSON.stringify({
        status: "DRY_RUN_PASS",
        dry_run: lastPayload.dry_run,
        confirm: lastPayload.confirm,
        applied: false,
        available: true,
        version_before: 7,
        version_after: 7,
        receipts_analyzed: 5,
        pruned_edges: 1,
        stabilized_edges: 2,
        baseline_score: 0.72,
        candidate_score: 0.76,
        regression_delta: 0,
        structural_invariants_ok: true,
        rollback_verified: true,
        rejection_reason: "",
        pre_state_digest_hex: "11".repeat(32),
        post_state_digest_hex: "22".repeat(32),
        receipt: null,
        policy_clearance_id: lastPayload.policy_clearance_id,
        reason: lastPayload.reason,
        recorded_at: "2026-12-29T12:00:00Z",
        latency_ms: 12.3,
        source: "manual_api",
      }),
      { status: 200, headers: { "content-type": "application/json" } }
    );
  };

  // Missing CSRF header -> 403 before backend
  const noCsrf = await consolidateRoute.POST(
    makeRequest("/api/cognitive/consolidate", "POST", { cookie, csrf: false, body: {} })
  );
  assert.equal(noCsrf.status, 403);
  assert.equal(backendCalls, 0);

  // Missing AZARK_ADMIN_KEY -> 503 fail-closed
  const savedAdminKey = process.env.AZARK_ADMIN_KEY;
  delete process.env.AZARK_ADMIN_KEY;
  const noAdminKey = await consolidateRoute.POST(
    makeRequest("/api/cognitive/consolidate", "POST", { cookie, body: {} })
  );
  assert.equal(noAdminKey.status, 503);
  assert.equal(backendCalls, 0);
  process.env.AZARK_ADMIN_KEY = savedAdminKey;

  // dry_run: false without confirm: true -> 403 before backend
  const missingConfirm = await consolidateRoute.POST(
    makeRequest("/api/cognitive/consolidate", "POST", {
      cookie,
      body: { dry_run: false, confirm: false, policy_clearance_id: "clr-123" },
    })
  );
  assert.equal(missingConfirm.status, 403);
  assert.equal(backendCalls, 0);

  // dry_run: false with confirm: true but empty/whitespace policy_clearance_id -> 403 before backend
  const missingClearance = await consolidateRoute.POST(
    makeRequest("/api/cognitive/consolidate", "POST", {
      cookie,
      body: { dry_run: false, confirm: true, policy_clearance_id: "   " },
    })
  );
  assert.equal(missingClearance.status, 403);
  assert.equal(backendCalls, 0);

  // Empty body defaults strictly to dry_run: true, confirm: false and uses ADMIN key
  const defaultDryRun = await consolidateRoute.POST(
    makeRequest("/api/cognitive/consolidate", "POST", { cookie, body: {} })
  );
  assert.equal(defaultDryRun.status, 200);
  assert.equal(backendCalls, 1);
  assert.equal(lastAuth, "Bearer admin-key-for-cognitive-test");
  assert.equal(lastPayload.dry_run, true);
  assert.equal(lastPayload.confirm, false);
  assert.match(defaultDryRun.headers.get("cache-control") || "", /no-store/);

  // Explicit dry_run: false with confirm: true AND non-empty policy_clearance_id reaches backend
  const validApply = await consolidateRoute.POST(
    makeRequest("/api/cognitive/consolidate", "POST", {
      cookie,
      body: { dry_run: false, confirm: true, policy_clearance_id: "  clr-ops-42  ", reason: "audit" },
    })
  );
  assert.equal(validApply.status, 200);
  assert.equal(backendCalls, 2);
  assert.equal(lastPayload.dry_run, false);
  assert.equal(lastPayload.confirm, true);
  assert.equal(lastPayload.policy_clearance_id, "clr-ops-42");

  // Preserve backend 503 when azark-cogd is offline
  global.fetch = async () =>
    new Response(
      JSON.stringify({
        status: "OFFLINE",
        dry_run: true,
        confirm: false,
        applied: false,
        available: false,
        version_before: null,
        version_after: null,
        receipts_analyzed: 0,
        pruned_edges: 0,
        stabilized_edges: 0,
        baseline_score: null,
        candidate_score: null,
        regression_delta: null,
        structural_invariants_ok: null,
        rollback_verified: null,
        rejection_reason: "azark-cogd unreachable",
        pre_state_digest_hex: "",
        post_state_digest_hex: "",
        receipt: null,
        policy_clearance_id: "",
        reason: "",
        recorded_at: "2026-12-29T12:05:00Z",
        latency_ms: 2.1,
        source: "manual_api",
      }),
      { status: 503, headers: { "content-type": "application/json" } }
    );
  const cogdOffline = await consolidateRoute.POST(
    makeRequest("/api/cognitive/consolidate", "POST", { cookie, body: { dry_run: true } })
  );
  assert.equal(cogdOffline.status, 503);
  const offlineReport = await cogdOffline.json();
  assert.equal(offlineReport.status, "OFFLINE");
  assert.equal(offlineReport.available, false);
});

test("cognitive normalizer handles live, SKIPPED_INSUFFICIENT_DATA, DRY_RUN_PASS, ROLLED_BACK, and offline payloads", () => {
  assert.equal(
    sanitizeCognitiveEndpoint("unix:///home/example-user/.local/share/azark/cogd.sock"),
    "unix://…/cogd.sock"
  );
  assert.equal(
    sanitizeCognitiveEndpoint("tcp://127.0.0.1:50051"),
    "tcp://127.0.0.1:50051"
  );

  const live = normalizeCognitiveStatus({
    available: true,
    transport: "uds",
    endpoint: "/Users/someone/azark/cogd.sock",
    graph_version: 12,
    graph_digest: "deadbeef",
    active_sessions: 3,
    read_only_advisory: true,
    baseline_vram_mb: 0,
    engine_version: "0.5.0",
    protocol_version: "1.0",
    reason: "ok",
    advisory: {
      mode: "shadow",
      circuit_open: false,
      consultations_total: 10,
      shadow_agreements: 8,
      advisory_reranks: 0,
      fallbacks_total: 0,
      outcomes_committed: 4,
      outcomes_rejected_fail_closed: 1,
      avg_consult_ms: 3.1234,
    },
    last_consolidation: {
      status: "SKIPPED_INSUFFICIENT_DATA",
      dry_run: true,
      confirm: false,
      applied: false,
      available: true,
      version_before: 12,
      version_after: 12,
      receipts_analyzed: 1,
      pruned_edges: 0,
      stabilized_edges: 0,
      baseline_score: null,
      candidate_score: null,
      regression_delta: null,
      structural_invariants_ok: null,
      rollback_verified: null,
      rejection_reason: "insufficient verified receipts",
      pre_state_digest_hex: "",
      post_state_digest_hex: "",
      receipt: null,
      policy_clearance_id: "",
      reason: "",
      recorded_at: "2026-12-29T12:00:00Z",
      latency_ms: 1.5,
      source: "manual_api",
    },
  });
  assert.equal(live.available, true);
  assert.equal(live.endpoint, "…/cogd.sock");
  assert.equal(live.advisory.shadow_agreement_pct, 80);
  assert.equal(live.last_consolidation.status, "SKIPPED_INSUFFICIENT_DATA");

  const dryPass = normalizeConsolidationReport({
    status: "DRY_RUN_PASS",
    dry_run: true,
    confirm: false,
    applied: false,
    available: true,
    version_before: 3,
    version_after: 3,
    receipts_analyzed: 6,
    pruned_edges: 2,
    stabilized_edges: 4,
    baseline_score: 0.7,
    candidate_score: 0.78,
    regression_delta: 0,
    structural_invariants_ok: true,
    rollback_verified: true,
  });
  assert.equal(dryPass.status, "DRY_RUN_PASS");
  assert.equal(dryPass.applied, false);
  assert.equal(dryPass.structural_invariants_ok, true);

  const rolledBack = normalizeConsolidationReport({
    status: "ROLLED_BACK",
    dry_run: false,
    confirm: true,
    applied: false,
    available: true,
    version_before: 4,
    version_after: 4,
    receipts_analyzed: 5,
    pruned_edges: 1,
    stabilized_edges: 0,
    baseline_score: 0.85,
    candidate_score: 0.71,
    regression_delta: 0.14,
    structural_invariants_ok: true,
    rollback_verified: true,
    rejection_reason: "regression exceeded threshold",
  });
  assert.equal(rolledBack.status, "ROLLED_BACK");
  assert.equal(rolledBack.rollback_verified, true);
  assert.equal(rolledBack.regression_delta, 0.14);

  const offline = normalizeCognitiveStatus(null);
  assert.equal(offline.available, false);
  assert.equal(offline.advisory, null);
  assert.equal(offline.last_consolidation, null);
  assert.equal(offline.graph_version, null);
});

test("Cognitive Engine mounts under Intelligence & Memory without adding a 6th BottomDock shortcut", () => {
  const app = fs.readFileSync(path.join(projectRoot, "app/page.tsx"), "utf8");
  const sidebar = fs.readFileSync(path.join(projectRoot, "components/shell/PrimarySidebar.tsx"), "utf8");
  const dock = fs.readFileSync(path.join(projectRoot, "components/shell/BottomDock.tsx"), "utf8");
  const viewTransition = fs.readFileSync(
    path.join(projectRoot, "components/shell/ViewTransitionStage.tsx"),
    "utf8"
  );
  const consoleSrc = fs.readFileSync(
    path.join(projectRoot, "components/cognitive/CognitiveEngineConsole.tsx"),
    "utf8"
  );

  assert.match(sidebar, /"COGNITIVE_ENGINE"/);
  assert.match(viewTransition, /"COGNITIVE_ENGINE"/);
  assert.match(app, /id: "COGNITIVE_ENGINE"[\s\S]*section: "INTELLIGENCE"/);
  assert.ok(app.includes("Cognitive Engine"), "missing English Cognitive Engine label");
  assert.ok(app.includes("موتور شناختی"), "missing Persian موتور شناختی label");
  assert.match(app, /activeWorkspace === "COGNITIVE_ENGINE" && <CognitiveEngineConsole \/>/);

  const dockIds = [...dock.matchAll(/^\s+id: "([^"]+)"/gm)].map((m) => m[1]);
  assert.deepEqual(dockIds, ["CHAT", "OVERVIEW", "CODE_SYNAPSE", "TERMINAL", "SECURITY"]);
  assert.equal(dockIds.length, 5);

  const darkOnlyPattern = /(?:hover:|focus:|group-hover:)?(?:bg|text|border)-\[#(?:0|1|2)[0-9a-fA-F]{5}\](?:\/[\d.\[\]]+)?|\b(?:bg-black|bg-zinc-9\d\d|bg-slate-9\d\d|text-zinc-[12]00|border-white\/\S+|text-emerald-[12]00|text-amber-[12]00|text-cyan-[12]00|text-red-[12]00|text-rose-[12]00|text-black\b)/;
  assert.equal(consoleSrc.match(darkOnlyPattern), null, "CognitiveEngineConsole contains dark-only token");
  assert.doesNotMatch(consoleSrc, /\/home\/|\/Users\/|C:\\Users\\/i);
});
