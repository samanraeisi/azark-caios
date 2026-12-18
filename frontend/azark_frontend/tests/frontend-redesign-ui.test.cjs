/* eslint-disable @typescript-eslint/no-require-imports -- CommonJS test loader transpiles TS sources. */
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const Module = require("node:module");
const os = require("node:os");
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
      jsx: ts.JsxEmit.ReactJSX,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
    fileName: filename,
  });
  module._compile(compiled.outputText, filename);
};

const {
  SESSION_COOKIE_NAME,
  createOwnerSessionToken,
  getOwnerAuthConfiguration,
} = require("../lib/bff/securityGuard.ts");
const catalogRoute = require("../app/api/redesign/catalog/route.ts");
const runsRoute = require("../app/api/redesign/runs/route.ts");
const runActionRoute = require("../app/api/redesign/runs/[runId]/[action]/route.ts");
const {
  buildRedesignTimeline,
  fetchRedesignCatalog,
  applyRedesignRun,
  isPendingOwnerApproval,
  isTerminalRedesignStatus,
  normalizeRedesignCatalog,
  normalizeRedesignEvent,
  normalizeRedesignRun,
  startRedesignPreview,
  startRedesignRun,
  stopRedesignPreview,
  approveRedesignRun,
  rollbackRedesignRun,
} = require("../lib/redesign/client.ts");
const { NextRequest } = require("next/server");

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
  "NODE_ENV",
];
let originalEnvironment;
let revocationDirectory;
const originalFetch = global.fetch;

function makeRequest(pathname, method = "GET", options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.cookie) headers.set("cookie", options.cookie);
  headers.set("origin", "http://localhost:3000");
  headers.set("x-azark-requested-with", "AzarkStudioBFF");
  if (options.body !== undefined) headers.set("content-type", "application/json");
  return new NextRequest(new URL(pathname, "http://localhost:3000"), {
    method,
    headers,
    ...(options.body !== undefined ? { body: JSON.stringify(options.body) } : {}),
  });
}

function ownerCookie() {
  const config = getOwnerAuthConfiguration();
  assert.ok(config, "expected owner auth configuration in test env");
  return `${SESSION_COOKIE_NAME}=${createOwnerSessionToken(config)}`;
}

beforeEach(() => {
  originalEnvironment = Object.fromEntries(
    authEnvironmentKeys.map((key) => [key, process.env[key]])
  );
  revocationDirectory = fs.mkdtempSync(path.join(os.tmpdir(), "azark-redesign-bff-test-"));
  process.env.AZARK_OWNER_PRINCIPAL_ID = "founder-owner";
  process.env.AZARK_OWNER_PASSPHRASE = "owner-passphrase-for-local-session-2026";
  process.env.AZARK_BFF_SESSION_SECRET = crypto.randomBytes(32).toString("hex");
  process.env.AZARK_BFF_SESSION_REVOCATION_DIR = revocationDirectory;
  process.env.AZARK_VIEWER_KEY = "viewer-key-for-local-test-only";
  process.env.AZARK_API_KEY = "operator-key-for-local-test-only";
  process.env.AZARK_ADMIN_KEY = "admin-key-for-local-test-only";
  process.env.AZARK_BACKEND_BASE_URL = "http://127.0.0.1:8000";
  process.env.NODE_ENV = "test";
});

afterEach(() => {
  for (const [key, value] of Object.entries(originalEnvironment)) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
  global.fetch = originalFetch;
  fs.rmSync(revocationDirectory, { recursive: true, force: true });
});

function catalogPayload() {
  return {
    readiness: {
      design_md: true,
      agents_md: true,
      mcp: { ready: true, tools: ["serena", "context7"] },
    },
    skills: [
      { name: "redesign-skill-a", phase: "implementation", conflict_group: "layout" },
      { name: "redesign-skill-b", phase: "verification", conflict_group: "review" },
    ],
    max_active_skills: 3,
  };
}

test("redesign catalog BFF rejects missing/invalid owner session fail-closed", async () => {
  let upstreamCalled = false;
  global.fetch = async () => {
    upstreamCalled = true;
    throw new Error("upstream must not be called");
  };
  for (const headers of [{}, { cookie: "azark_operator_session=invalid-token" }]) {
    const response = await catalogRoute.GET(
      new NextRequest("http://localhost:3000/api/redesign/catalog", { headers })
    );
    assert.equal(response.status, 401);
    assert.deepEqual(await response.json(), { error: "Owner authentication is required." });
  }
  assert.equal(upstreamCalled, false);
});

test("redesign catalog BFF proxies authenticated read with server API key", async () => {
  const seen = [];
  global.fetch = async (url, init) => {
    seen.push({ url: String(url), init });
    return { ok: true, status: 200, json: async () => catalogPayload() };
  };
  const response = await catalogRoute.GET(
    makeRequest("/api/redesign/catalog", "GET", { cookie: ownerCookie() })
  );
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), catalogPayload());
  assert.equal(seen.length, 1);
  assert.match(seen[0].url, /\/api\/v1\/redesign\/catalog$/);
  assert.equal(seen[0].init.headers["X-AZARK-API-KEY"], "viewer-key-for-local-test-only");
});

test("redesign runs BFF rejects unauthenticated GET and POST", async () => {
  global.fetch = async () => {
    throw new Error("upstream must not be called");
  };
  const getResp = await runsRoute.GET(makeRequest("/api/redesign/runs", "GET", {}));
  assert.equal(getResp.status, 401);
  const postResp = await runsRoute.POST(
    makeRequest("/api/redesign/runs", "POST", { body: { target_slice: "components/overview" } })
  );
  assert.equal(postResp.status, 401);
});

test("redesign runs BFF creates runs with operator key and preserves backend status", async () => {
  const seen = [];
  global.fetch = async (url, init) => {
    seen.push({ url: String(url), init });
    return {
      ok: true,
      status: 201,
      json: async () => ({ run_id: "run-1", status: "RUNNING" }),
    };
  };
  const response = await runsRoute.POST(
    makeRequest("/api/redesign/runs", "POST", {
      cookie: ownerCookie(),
      body: { target_slice: "components/overview", goal: "Polish header" },
    })
  );
  assert.equal(response.status, 201);
  assert.deepEqual(await response.json(), { run_id: "run-1", status: "RUNNING" });
  assert.match(seen[0].url, /\/api\/v1\/redesign\/runs$/);
  assert.equal(seen[0].init.headers["X-AZARK-API-KEY"], "operator-key-for-local-test-only");
  assert.deepEqual(JSON.parse(seen[0].init.body), {
    target_slice: "components/overview",
    goal: "Polish header",
  });
});

test("redesign action BFF allowlists approve/rollback and rejects others with 400", async () => {
  const seen = [];
  global.fetch = async (url, init) => {
    seen.push({ url: String(url), init });
    return { ok: true, status: 200, json: async () => ({ run_id: "run-1", status: "APPROVED" }) };
  };
  const cookie = ownerCookie();

  const invalid = await runActionRoute.POST(
    makeRequest("/api/redesign/runs/run-1/explode", "POST", { cookie, body: { confirm: true } }),
    { params: Promise.resolve({ runId: "run-1", action: "explode" }) }
  );
  assert.equal(invalid.status, 400);
  assert.equal(seen.length, 0);

  const valid = await runActionRoute.POST(
    makeRequest("/api/redesign/runs/run-1/approve", "POST", { cookie, body: { confirm: true } }),
    { params: Promise.resolve({ runId: "run-1", action: "approve" }) }
  );
  assert.equal(valid.status, 200);
  assert.match(seen[0].url, /\/api\/v1\/redesign\/runs\/run-1\/approve$/);
  assert.equal(seen[0].init.headers["X-AZARK-API-KEY"], "admin-key-for-local-test-only");
  assert.deepEqual(JSON.parse(seen[0].init.body), { confirm: true });

  const unauthenticated = await runActionRoute.POST(
    makeRequest("/api/redesign/runs/run-1/approve", "POST", { body: { confirm: true } }),
    { params: Promise.resolve({ runId: "run-1", action: "approve" }) }
  );
  assert.equal(unauthenticated.status, 401);
});

test("redesign action BFF allowlists preview-start/preview-stop/apply with ADMIN and 401 without session", async () => {
  const seen = [];
  global.fetch = async (url, init) => {
    seen.push({ url: String(url), init });
    return {
      ok: true,
      status: 200,
      json: async () => ({ run_id: "run-1", status: "APPROVED_READY_FOR_MERGE" }),
    };
  };
  const cookie = ownerCookie();

  for (const action of ["preview-start", "preview-stop", "apply"]) {
    const response = await runActionRoute.POST(
      makeRequest(`/api/redesign/runs/run-1/${action}`, "POST", {
        cookie,
        body: { confirm: true, reason: "test" },
      }),
      { params: Promise.resolve({ runId: "run-1", action }) }
    );
    assert.equal(response.status, 200, action);
    assert.match(
      seen[seen.length - 1].url,
      new RegExp(`/api/v1/redesign/runs/run-1/${action}$`)
    );
    assert.equal(
      seen[seen.length - 1].init.headers["X-AZARK-API-KEY"],
      "admin-key-for-local-test-only"
    );
    assert.deepEqual(JSON.parse(seen[seen.length - 1].init.body), {
      confirm: true,
      reason: "test",
    });
  }

  for (const action of ["preview-start", "preview-stop", "apply"]) {
    const before = seen.length;
    const response = await runActionRoute.POST(
      makeRequest(`/api/redesign/runs/run-1/${action}`, "POST", { body: { confirm: true } }),
      { params: Promise.resolve({ runId: "run-1", action }) }
    );
    assert.equal(response.status, 401, action);
    assert.equal(seen.length, before, `no upstream call for unauthenticated ${action}`);
  }

  const invalid = await runActionRoute.POST(
    makeRequest("/api/redesign/runs/run-1/explode", "POST", { cookie, body: { confirm: true } }),
    { params: Promise.resolve({ runId: "run-1", action: "explode" }) }
  );
  assert.equal(invalid.status, 400);
  assert.equal(seen.length, 3); // invalid action never reaches upstream
});

test("catalog normalizer handles snake_case, degraded, and error payloads", () => {
  const normalized = normalizeRedesignCatalog(catalogPayload());
  assert.equal(normalized.designMdPresent, true);
  assert.equal(normalized.agentsMdPresent, true);
  assert.equal(normalized.ready, true);
  assert.equal(normalized.maxActiveSkills, 3);
  assert.equal(normalized.mcpReady, true);
  assert.deepEqual(normalized.mcpTools, ["serena", "context7"]);
  assert.deepEqual(normalized.skills[0], {
    name: "redesign-skill-a",
    phase: "implementation",
    conflictGroup: "layout",
  });

  const degraded = normalizeRedesignCatalog({
    readiness: { design_md: false, agents_md: true, mcp: { ready: false, tools: [] } },
    skills: [],
  });
  assert.equal(degraded.ready, false);
  assert.equal(degraded.hasError, false);

  const errored = normalizeRedesignCatalog({ error: "backend unavailable" });
  assert.equal(errored.hasError, true);
  assert.equal(errored.ready, false);
  assert.deepEqual(errored.skills, []);
});

test("event normalization and 8-stage timeline are deterministic", () => {
  const events = [
    { type: "RUN_STARTED", message: "queued" },
    { type: "STEP_STARTED" },
    { type: "TOOL_CALL_START" },
    { type: "STATE_DELTA", payload: { message: "progress" } },
    { type: "COMPLETED" },
    { type: "CUSTOM_NOTE", message: "extra" },
  ].map(normalizeRedesignEvent);

  assert.equal(events[4].type, "RUN_COMPLETED");
  assert.equal(events[4].stageIndex, 7);
  assert.equal(events[3].message, "progress");
  assert.equal(events[5].stageIndex, -1);

  const timeline = buildRedesignTimeline(events);
  assert.equal(timeline.length, 9); // 8 canonical stages + 1 unknown event row
  assert.equal(timeline[0].status, "complete");
  assert.equal(timeline[7].status, "active");
  assert.equal(timeline[8].status, "event");
});

test("run normalizer extracts the Level-2 HITL packet losslessly", () => {
  const run = normalizeRedesignRun({
    run_id: "run-9",
    status: "PENDING_OWNER_APPROVAL",
    target_slice: "components/overview",
    dry_run: true,
    isolated_worktree: true,
    hitl_review: {
      branch: "azark/redesign-overview-123",
      diff_hash: "abc123def456",
      wcag_violations: { count: 2 },
      props_contract_locked: "locked",
      iterations_used: 2,
      iterations_max: 3,
      preview: { before: "old layout", after: "new layout", summary: "header polish" },
      tool_params: { exact: true, steps: ["inspect", "patch"] },
    },
    events: [{ type: "HITL_REVIEW_READY" }],
  });

  assert.equal(isPendingOwnerApproval(run), true);
  assert.equal(run.runId, "run-9");
  assert.equal(run.branch, "azark/redesign-overview-123");
  assert.equal(run.diffHash, "abc123def456");
  assert.equal(run.wcagViolations, 2);
  assert.equal(run.propsContractLocked, true);
  assert.equal(run.mode, "dry_run");
  assert.equal(run.iterationsUsed, 2);
  assert.equal(run.iterationsMax, 3);
  assert.deepEqual(run.preview, {
    before: "old layout",
    after: "new layout",
    summary: "header polish",
    beforeArtifactId: "old layout",
    afterArtifactId: "new layout",
    beforeImageUrl: null,
    afterImageUrl: null,
    captureMode: null,
  });
  assert.deepEqual(run.toolParams, { exact: true, steps: ["inspect", "patch"] });
  assert.equal(run.events[0].type, "HITL_REVIEW_READY");
});

test("run normalizer maps v2.4 live-edit HITL fields and preserved props contract", () => {
  const run = normalizeRedesignRun({
    run_id: "run-live",
    status: "PENDING_OWNER_APPROVAL",
    dry_run: false,
    hitl_review: {
      props_contracts_preserved: true,
      props_contract_locked: false,
      mode: "live_edit",
      model_used: "azark-4b-artemis-textonly:latest",
      changed_files: ["components/overview/Card.tsx", "components/overview/Card.test.tsx"],
      diff_preview: "--- a/Card.tsx\n+++ b/Card.tsx\n-old\n+new\n",
      diff_stats: { files: 2, insertions: 7, deletions: 3 },
      before_after_preview: {
        before: "before-artifact",
        after: "after-artifact",
        before_image_url: "data:image/png;base64,AAAA",
        after_image_url: "/api/redesign/previews/after.png",
        capture_mode: "live_playwright",
      },
    },
  });

  assert.equal(run.propsContractLocked, true);
  assert.equal(run.mode, "live_edit");
  assert.equal(run.dryRun, false);
  assert.equal(run.modelUsed, "azark-4b-artemis-textonly:latest");
  assert.deepEqual(run.changedFiles, [
    "components/overview/Card.tsx",
    "components/overview/Card.test.tsx",
  ]);
  assert.equal(run.diffPreview, "--- a/Card.tsx\n+++ b/Card.tsx\n-old\n+new\n");
  assert.deepEqual(run.diffStats, { files: 2, insertions: 7, deletions: 3 });
  assert.deepEqual(run.preview, {
    before: "before-artifact",
    after: "after-artifact",
    summary: null,
    beforeArtifactId: "before-artifact",
    afterArtifactId: "after-artifact",
    beforeImageUrl: "data:image/png;base64,AAAA",
    afterImageUrl: "/api/redesign/previews/after.png",
    captureMode: "live_playwright",
  });

  const liveFlagOnly = normalizeRedesignRun({ dry_run: false });
  assert.equal(liveFlagOnly.mode, "live_edit");
  assert.equal(liveFlagOnly.dryRun, false);
});

test("startRedesignRun sends live-edit mode and omits an empty optional goal", async () => {
  const calls = [];
  global.fetch = async (url, init) => {
    calls.push({ url: String(url), init });
    return {
      ok: true,
      status: 201,
      json: async () => ({ run_id: "run-live", status: "PENDING_OWNER_APPROVAL" }),
    };
  };

  const run = await startRedesignRun({
    targetSlice: "components/overview",
    goal: "   ",
    dryRun: false,
  });
  assert.equal(run.runId, "run-live");
  assert.deepEqual(JSON.parse(calls[0].init.body), {
    target_slice: "components/overview",
    dry_run: false,
    model_profile: "auto",
  });

  await startRedesignRun({ targetSlice: "components/overview" });
  assert.deepEqual(JSON.parse(calls[1].init.body), {
    target_slice: "components/overview",
    dry_run: true,
    model_profile: "auto",
  });
});

test("startRedesignRun forwards model_profile and defaults to auto", async () => {
  const calls = [];
  global.fetch = async (url, init) => {
    calls.push({ url: String(url), init });
    return {
      ok: true,
      status: 201,
      json: async () => ({ run_id: "run-mp", status: "PENDING_OWNER_APPROVAL" }),
    };
  };

  await startRedesignRun({ targetSlice: "components/overview", modelProfile: "fast" });
  assert.equal(JSON.parse(calls[0].init.body).model_profile, "fast");
  await startRedesignRun({ targetSlice: "components/overview", modelProfile: "deep" });
  assert.equal(JSON.parse(calls[1].init.body).model_profile, "deep");
  await startRedesignRun({ targetSlice: "components/overview", modelProfile: "auto" });
  assert.equal(JSON.parse(calls[2].init.body).model_profile, "auto");
  await startRedesignRun({ targetSlice: "components/overview" });
  assert.equal(JSON.parse(calls[3].init.body).model_profile, "auto");
});

test("approve/rollback helpers post confirm:true through bffFetch", async () => {
  const calls = [];
  global.fetch = async (url, init) => {
    calls.push({ url: String(url), init });
    return {
      ok: true,
      status: 200,
      json: async () => ({ run_id: "run-1", status: "APPROVED" }),
    };
  };

  const approved = await approveRedesignRun("run 1");
  assert.equal(approved.runId, "run-1");
  assert.equal(approved.status, "APPROVED");
  assert.match(calls[0].url, /\/api\/redesign\/runs\/run%201\/approve$/);
  assert.equal(calls[0].init.method, "POST");
  assert.deepEqual(JSON.parse(calls[0].init.body), { confirm: true, reason: "Owner approved redesign package from AZARK console" });

  const rolledBack = await rollbackRedesignRun("run-1");
  assert.equal(rolledBack.status, "APPROVED");
  assert.match(calls[1].url, /\/api\/redesign\/runs\/run-1\/rollback$/);
  assert.deepEqual(JSON.parse(calls[1].init.body), { confirm: true, reason: "Owner requested atomic rollback from AZARK console" });
});

test("client helpers surface degraded and backend error states cleanly", async () => {
  global.fetch = async () => ({
    ok: false,
    status: 500,
    json: async () => ({ error: "backend boom" }),
  });
  await assert.rejects(() => approveRedesignRun("run-1"), /backend boom/);

  const empty = normalizeRedesignRun(null);
  assert.equal(empty.status, "UNKNOWN");
  assert.ok(empty.error);

  const failed = normalizeRedesignRun({ error: "catalog exploded" });
  assert.equal(failed.status, "ERROR");
  assert.equal(failed.error, "catalog exploded");

  global.fetch = async () => ({
    ok: true,
    status: 200,
    json: async () => catalogPayload(),
  });
  const catalog = await fetchRedesignCatalog();
  assert.equal(catalog.ready, true);
});

test("studio is mounted from Overview only and wires bilingual HITL copy", () => {
  const overview = fs.readFileSync(path.join(projectRoot, "components/overview/OverviewDashboard.tsx"), "utf8");
  assert.match(overview, /<FrontendRedesignStudio\s*\/>/);

  const chat = fs.readFileSync(path.join(projectRoot, "components/chat/ChatConsole.tsx"), "utf8");
  assert.doesNotMatch(chat, /FrontendRedesignStudio|lib\/redesign\/client/);

  const studio = fs.readFileSync(
    path.join(projectRoot, "components/redesign/FrontendRedesignStudio.tsx"),
    "utf8"
  );
  assert.match(studio, /Redesign Frontend \(1-Click\)/);
  assert.match(studio, /Approve Package/);
  assert.match(studio, /Atomic Rollback/);
  assert.match(studio, /WCAG 2\.2 AA/);
  assert.match(studio, /diff_hash/);
  assert.match(studio, /Dry-Run \(Blueprint\)/);
  assert.match(studio, /Live Edit \(Artemis-4B\)/);
  assert.match(studio, /isolated Git worktree; main is never modified/);
  assert.match(studio, /Unified Diff/);
  assert.match(studio, /dir="ltr"/);
  assert.match(studio, /Static diff only/);
  assert.match(studio, /safePreviewImageUrl/);
  assert.match(studio, /Raw tool parameters/);
  assert.match(studio, /useAzarkLocale/);
  assert.match(studio, /locale === "fa"/);
  assert.match(studio, /استودیوی بازطراحی فرانت‌اند/);
  assert.match(studio, /بازبینی انسانی سطح ۲ — نیازمند تأیید مالک/);
  assert.match(studio, /dir=\{isFa \? "rtl" : "ltr"\}/);
});

test("redesign runs BFF uses admin key for non-dry-run live edits", async () => {
  const seen = [];
  global.fetch = async (url, init) => {
    seen.push({ url: String(url), init });
    return {
      ok: true,
      status: 201,
      json: async () => ({ run_id: "run-live-1", status: "PENDING_OWNER_APPROVAL" }),
    };
  };
  const response = await runsRoute.POST(
    makeRequest("/api/redesign/runs", "POST", {
      cookie: ownerCookie(),
      body: { target_slice: "components/overview", goal: "Polish badges", dry_run: false },
    })
  );
  assert.equal(response.status, 201);
  assert.equal(seen.length, 1);
  assert.ok(process.env.AZARK_ADMIN_KEY);
  assert.equal(seen[0].init.headers["X-AZARK-API-KEY"], process.env.AZARK_ADMIN_KEY);
});

test("isTerminalRedesignStatus stops polling once a run finishes or blocks", () => {
  for (const status of [
    "BLOCKED",
    "ROLLED_BACK",
    "ABORTED",
    "APPROVED",
    "APPROVED_READY_FOR_MERGE",
    "APPLIED",
    "ERROR",
    "FAILED",
  ]) {
    assert.equal(isTerminalRedesignStatus(status), true, status);
  }
  for (const status of [
    "RUNNING",
    "PENDING_OWNER_APPROVAL",
    "QUEUED",
    "CONTRACT_LOCK",
    "SLICE_REDESIGN",
    "VERIFICATION",
    "HITL_GATE",
    "",
  ]) {
    assert.equal(isTerminalRedesignStatus(status), false, status);
  }
});

test("normalizeRedesignRun maps v2.5 failure/model/preview/apply fields and rejects unsafe URLs", () => {
  const run = normalizeRedesignRun({
    run_id: "run-2",
    status: "BLOCKED",
    failure_reason: "Locked Props/Hook contract changed after edits.",
    model_profile: "deep",
    preview_server: {
      active: true,
      url: "http://localhost:3001/preview",
      port: 3001,
      status: "running",
    },
    apply_result: {
      applied: true,
      merge_commit: "abcdef1234567890",
      rebuilt: true,
      restarted: false,
      detail: "dashboard rebuilt",
    },
  });
  assert.equal(run.failureReason, "Locked Props/Hook contract changed after edits.");
  assert.equal(run.modelProfile, "deep");
  assert.equal(run.previewServer.active, true);
  assert.equal(run.previewServer.url, "http://localhost:3001/preview");
  assert.equal(run.previewServer.port, 3001);
  assert.equal(run.previewServer.status, "running");
  assert.equal(run.applyResult?.applied, true);
  assert.equal(run.applyResult?.mergeCommit, "abcdef1234567890");
  assert.equal(run.applyResult?.rebuilt, true);
  assert.equal(run.applyResult?.restarted, false);
  assert.equal(run.applyResult?.detail, "dashboard rebuilt");

  const unsafe = normalizeRedesignRun({
    run_id: "run-3",
    status: "APPLIED",
    preview_server: { active: true, url: "javascript:alert(1)", port: 3001 },
    apply_result: { applied: false },
  });
  assert.equal(unsafe.previewServer.active, true);
  assert.equal(unsafe.previewServer.url, null);
  assert.equal(unsafe.applyResult?.applied, false);

  const camel = normalizeRedesignRun({
    runId: "run-4",
    status: "APPROVED_READY_FOR_MERGE",
    modelProfile: "fast",
    previewServer: {
      active: false,
      url: "https://evil.example.com",
      port: 443,
      status: "inactive",
    },
    applyResult: null,
  });
  assert.equal(camel.modelProfile, "fast");
  assert.equal(camel.previewServer.url, null);
  assert.equal(camel.previewServer.active, false);
  assert.equal(camel.applyResult, null);

  const defaults = normalizeRedesignRun({ run_id: "run-5", status: "RUNNING" });
  assert.equal(defaults.failureReason, null);
  assert.equal(defaults.modelProfile, "auto");
  assert.equal(defaults.previewServer.active, false);
  assert.equal(defaults.previewServer.url, null);
  assert.equal(defaults.applyResult, null);
});

test("preview/apply helpers post confirm:true through bffFetch", async () => {
  const calls = [];
  global.fetch = async (url, init) => {
    calls.push({ url: String(url), init });
    return {
      ok: true,
      status: 200,
      json: async () => ({ run_id: "run-1", status: "APPROVED_READY_FOR_MERGE" }),
    };
  };

  await startRedesignPreview("run 1", "start it");
  assert.equal(calls[0].init.method, "POST");
  assert.match(calls[0].url, /\/api\/redesign\/runs\/run%201\/preview-start$/);
  assert.deepEqual(JSON.parse(calls[0].init.body), { confirm: true, reason: "start it" });

  await stopRedesignPreview("run-1");
  assert.match(calls[1].url, /\/api\/redesign\/runs\/run-1\/preview-stop$/);
  assert.deepEqual(JSON.parse(calls[1].init.body), {
    confirm: true,
    reason: "Owner stopped the live preview",
  });

  await applyRedesignRun("run-1", "ship it");
  assert.match(calls[2].url, /\/api\/redesign\/runs\/run-1\/apply$/);
  assert.deepEqual(JSON.parse(calls[2].init.body), { confirm: true, reason: "ship it" });
});
