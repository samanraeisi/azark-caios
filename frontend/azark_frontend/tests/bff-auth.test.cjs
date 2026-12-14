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

const { SESSION_COOKIE_NAME, SESSION_TTL_SECONDS, createOwnerSessionToken, getOwnerAuthConfiguration } =
  require("../lib/bff/securityGuard.ts");
const ownerAuthStore = require("../lib/bff/ownerAuthStore.ts");
const loginRoute = require("../app/api/auth/login/route.ts");
const logoutRoute = require("../app/api/auth/logout/route.ts");
const sessionRoute = require("../app/api/auth/session/route.ts");
const setupRoute = require("../app/api/auth/setup/route.ts");
const protectedVaultRoute = require("../app/api/vault/route.ts");
const distillationStatusRoute = require("../app/api/distillation/status/route.ts");
const distillationTracesRoute = require("../app/api/distillation/traces/route.ts");
const distillationHarvestRoute = require("../app/api/distillation/harvest/route.ts");
const distillationExportRoute = require("../app/api/distillation/export/route.ts");
const distillationTrainingRunsRoute = require("../app/api/distillation/training/runs/route.ts");
const distillationTrainingStartRoute = require("../app/api/distillation/training/start/route.ts");
const distillationEvalRunRoute = require("../app/api/distillation/eval/run/route.ts");
const distillationEvalHistoryRoute = require("../app/api/distillation/eval/history/route.ts");
const distillationPromoteRoute = require("../app/api/distillation/promote/route.ts");
const distillationRollbackRoute = require("../app/api/distillation/rollback/route.ts");
const playbooksRoute = require("../app/api/playbooks/route.ts");
const playbookPatchesRoute = require("../app/api/playbooks/patches/route.ts");
const playbookPatchApproveRoute = require("../app/api/playbooks/patches/[proposalId]/approve/route.ts");
const kiwixSearchRoute = require("../app/api/knowledge/kiwix/search/route.ts");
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
  "AZARK_ALLOWED_ORIGINS",
  "HOME",
  "NODE_ENV",
];
let originalEnvironment;
let revocationDirectory;
let ownerHomeDirectory;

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

function cookieFrom(response) {
  const setCookie = response.headers.get("set-cookie") || "";
  const match = setCookie.match(new RegExp(`${SESSION_COOKIE_NAME}=([^;]*)`));
  assert.ok(match, "expected the response to set the owner session cookie");
  return { setCookie, token: match[1] };
}

beforeEach(() => {
  originalEnvironment = Object.fromEntries(authEnvironmentKeys.map((key) => [key, process.env[key]]));
  revocationDirectory = fs.mkdtempSync(path.join(os.tmpdir(), "azark-bff-session-test-"));
  ownerHomeDirectory = undefined;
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
  fs.rmSync(revocationDirectory, { recursive: true, force: true });
  if (ownerHomeDirectory) fs.rmSync(ownerHomeDirectory, { recursive: true, force: true });
});

test("first-run owner stores default to safely provisioned per-user paths", () => {
  delete process.env.AZARK_OWNER_PRINCIPAL_ID;
  delete process.env.AZARK_OWNER_PASSPHRASE;
  delete process.env.AZARK_BFF_SESSION_SECRET;
  delete process.env.AZARK_OWNER_AUTH_FILE;
  delete process.env.AZARK_BFF_SESSION_REVOCATION_DIR;
  ownerHomeDirectory = fs.mkdtempSync(path.join(os.tmpdir(), "azark-owner-home-test-"));
  process.env.HOME = ownerHomeDirectory;

  const authFile = path.join(ownerHomeDirectory, ".local", "share", "azark", "owner_auth.json");
  const revocations = path.join(ownerHomeDirectory, ".local", "share", "azark", "bff_sessions");
  assert.equal(ownerAuthStore.getOwnerAuthStorePath(), authFile);
  assert.equal(ownerAuthStore.resolveOwnerAuthState().status, "needs_setup");

  const configuration = ownerAuthStore.initializeLocalOwnerAccount({
    principalId: "local-founder",
    passphrase: "M0onlight!River#2026",
  });
  assert.equal(configuration.revocationDirectory, revocations);
  assert.equal(fs.statSync(path.dirname(authFile)).mode & 0o777, 0o700);
  assert.equal(fs.statSync(revocations).mode & 0o777, 0o700);
  assert.equal(fs.statSync(authFile).mode & 0o777, 0o600);
});

test("unauthenticated protected BFF requests fail with 401 without issuing a session", async () => {
  const response = await protectedVaultRoute.GET(makeRequest("/api/vault"));
  assert.equal(response.status, 401);
  assert.equal(response.headers.get("set-cookie"), null);

  const mutatingRequest = makeRequest("/api/vault", "POST", {
    body: {},
    csrf: false,
  });
  const mutatingResponse = await protectedVaultRoute.POST(mutatingRequest);
  assert.equal(mutatingResponse.status, 401);
  assert.equal(mutatingResponse.headers.get("set-cookie"), null);
});

test("owner login fails closed when credentials are missing or weak", async () => {
  process.env.AZARK_BFF_SESSION_REVOCATION_DIR = "";
  const missingRevocationStore = await loginRoute.POST(
    makeRequest("/api/auth/login", "POST", { body: { passphrase: "owner-passphrase-for-local-session-2026" } })
  );
  assert.equal(missingRevocationStore.status, 503);

  process.env.AZARK_BFF_SESSION_REVOCATION_DIR = revocationDirectory;
  process.env.AZARK_OWNER_PRINCIPAL_ID = "replace-with-owner-id";
  const missingPrincipal = await loginRoute.POST(
    makeRequest("/api/auth/login", "POST", { body: { passphrase: "owner-passphrase-for-local-session-2026" } })
  );
  assert.equal(missingPrincipal.status, 503);

  process.env.AZARK_OWNER_PRINCIPAL_ID = "founder-owner";
  process.env.AZARK_OWNER_PASSPHRASE = "";
  const missing = await loginRoute.POST(
    makeRequest("/api/auth/login", "POST", { body: { passphrase: "anything" } })
  );
  assert.equal(missing.status, 503);
  assert.equal(missing.headers.get("set-cookie"), null);

  process.env.AZARK_OWNER_PASSPHRASE = "replace-with-owner-passphrase-placeholder";
  const placeholder = await loginRoute.POST(
    makeRequest("/api/auth/login", "POST", { body: { passphrase: process.env.AZARK_OWNER_PASSPHRASE } })
  );
  assert.equal(placeholder.status, 503);

  process.env.AZARK_OWNER_PASSPHRASE = "short";
  const weakPassphrase = await loginRoute.POST(
    makeRequest("/api/auth/login", "POST", { body: { passphrase: "short" } })
  );
  assert.equal(weakPassphrase.status, 503);

  process.env.AZARK_OWNER_PASSPHRASE = "abcdefghijklmnop";
  const sequentialPassphrase = await loginRoute.POST(
    makeRequest("/api/auth/login", "POST", { body: { passphrase: "abcdefghijklmnop" } })
  );
  assert.equal(sequentialPassphrase.status, 503);

  process.env.AZARK_OWNER_PASSPHRASE = "owner-passphrase-for-local-session-2026";
  const signingSecret = process.env.AZARK_BFF_SESSION_SECRET;
  process.env.AZARK_BFF_SESSION_SECRET = "";
  const missingSigningSecret = await loginRoute.POST(
    makeRequest("/api/auth/login", "POST", {
      body: { passphrase: "owner-passphrase-for-local-session-2026" },
    })
  );
  assert.equal(missingSigningSecret.status, 503);

  process.env.AZARK_BFF_SESSION_SECRET = "weak";
  const weakSigningSecret = await loginRoute.POST(
    makeRequest("/api/auth/login", "POST", { body: { passphrase: "owner-passphrase-for-local-session-2026" } })
  );
  assert.equal(weakSigningSecret.status, 503);
  process.env.AZARK_BFF_SESSION_SECRET = signingSecret;
});

test("a wrong passphrase is rejected without creating a session", async () => {
  const response = await loginRoute.POST(
    makeRequest("/api/auth/login", "POST", { body: { passphrase: "not-the-configured-owner-passphrase" } })
  );
  assert.equal(response.status, 401);
  assert.equal(response.headers.get("set-cookie"), null);
});

test("valid owner login creates a signed session that unlocks protected routes", async () => {
  const response = await loginRoute.POST(
    makeRequest("/api/auth/login", "POST", {
      body: { passphrase: process.env.AZARK_OWNER_PASSPHRASE },
    })
  );
  assert.equal(response.status, 200);
  const { setCookie, token } = cookieFrom(response);
  assert.match(setCookie, /HttpOnly/i);
  assert.match(setCookie, /SameSite=strict/i);
  assert.ok(token);

  const cookie = `${SESSION_COOKIE_NAME}=${token}`;
  const sessionResponse = await sessionRoute.GET(makeRequest("/api/auth/session", "GET", { cookie }));
  assert.equal(sessionResponse.status, 200);
  assert.deepEqual(await sessionResponse.json(), {
    authenticated: true,
    principalId: "founder-owner",
  });

  const protectedResponse = await protectedVaultRoute.POST(
    makeRequest("/api/vault", "POST", { cookie, body: {} })
  );
  assert.equal(protectedResponse.status, 422);
  assert.equal(protectedResponse.headers.get("set-cookie"), null);
});

test("tampered and expired signed sessions are rejected", async () => {
  const config = getOwnerAuthConfiguration();
  assert.ok(config);
  const validToken = createOwnerSessionToken(config);
  const tamperedToken = `${validToken.slice(0, -1)}${validToken.endsWith("A") ? "B" : "A"}`;
  const tampered = await protectedVaultRoute.GET(
    makeRequest("/api/vault", "GET", { cookie: `${SESSION_COOKIE_NAME}=${tamperedToken}` })
  );
  assert.equal(tampered.status, 401);

  const otherPrincipalToken = createOwnerSessionToken({ ...config, principalId: "different-owner" });
  const wrongPrincipal = await protectedVaultRoute.GET(
    makeRequest("/api/vault", "GET", { cookie: `${SESSION_COOKIE_NAME}=${otherPrincipalToken}` })
  );
  assert.equal(wrongPrincipal.status, 401);

  const expiredToken = createOwnerSessionToken(
    config,
    Date.now() - SESSION_TTL_SECONDS * 3000
  );
  const expired = await protectedVaultRoute.GET(
    makeRequest("/api/vault", "GET", { cookie: `${SESSION_COOKIE_NAME}=${expiredToken}` })
  );
  assert.equal(expired.status, 401);
});

test("logout clears the browser cookie and revokes the signed token", async () => {
  const config = getOwnerAuthConfiguration();
  assert.ok(config);
  const token = createOwnerSessionToken(config);
  const cookie = `${SESSION_COOKIE_NAME}=${token}`;
  const response = await logoutRoute.POST(
    makeRequest("/api/auth/logout", "POST", { cookie })
  );
  assert.equal(response.status, 200);
  assert.match(response.headers.get("set-cookie") || "", /Max-Age=0/i);

  const statusAfterLogout = await sessionRoute.GET(
    makeRequest("/api/auth/session", "GET", { cookie })
  );
  assert.equal(statusAfterLogout.status, 401);
});

test("local-store first-run setup initializes scrypt credentials once and locks out repeat setup", async () => {
  delete process.env.AZARK_OWNER_PRINCIPAL_ID;
  delete process.env.AZARK_OWNER_PASSPHRASE;
  delete process.env.AZARK_BFF_SESSION_SECRET;
  const authFile = path.join(revocationDirectory, "owner_auth.json");
  process.env.AZARK_OWNER_AUTH_FILE = authFile;

  // Before setup: fail-closed with setupRequired=true
  const preSession = await sessionRoute.GET(makeRequest("/api/auth/session"));
  assert.equal(preSession.status, 503);
  const preBody = await preSession.json();
  assert.equal(preBody.setupRequired, true);

  const preVault = await protectedVaultRoute.GET(makeRequest("/api/vault"));
  assert.equal(preVault.status, 401);

  // Weak passphrase rejected
  const weakSetup = await setupRoute.POST(
    makeRequest("/api/auth/setup", "POST", {
      body: { principalId: "azark-owner", passphrase: "short", confirmPassphrase: "short" },
    })
  );
  assert.equal(weakSetup.status, 422);

  // Valid first-run setup creates sealed scrypt store and issues session cookie
  const strongPass = "Azrk-LocalVault-9842-MasterKey!";
  const setupRes = await setupRoute.POST(
    makeRequest("/api/auth/setup", "POST", {
      body: { principalId: "azark-owner", passphrase: strongPass, confirmPassphrase: strongPass },
    })
  );
  assert.equal(setupRes.status, 201);
  const { token } = cookieFrom(setupRes);
  assert.ok(fs.existsSync(authFile));
  const rawStored = fs.readFileSync(authFile, "utf8");
  assert.ok(!rawStored.includes(strongPass), "plaintext passphrase must never be stored on disk");
  assert.match(rawStored, /"scrypt\$/);

  // Session is active immediately
  const activeSession = await sessionRoute.GET(
    makeRequest("/api/auth/session", "GET", { cookie: `${SESSION_COOKIE_NAME}=${token}` })
  );
  assert.equal(activeSession.status, 200);

  // Second setup attempt is permanently blocked with 409
  const repeatSetup = await setupRoute.POST(
    makeRequest("/api/auth/setup", "POST", {
      body: { principalId: "attacker", passphrase: strongPass, confirmPassphrase: strongPass },
    })
  );
  assert.equal(repeatSetup.status, 409);

  // Login works against scrypt hash and rejects wrong passphrases
  const badLogin = await loginRoute.POST(
    makeRequest("/api/auth/login", "POST", { body: { passphrase: "Wrong-Passphrase-9842-MasterKey!" } })
  );
  assert.equal(badLogin.status, 401);

  const goodLogin = await loginRoute.POST(
    makeRequest("/api/auth/login", "POST", { body: { passphrase: strongPass } })
  );
  assert.equal(goodLogin.status, 200);
});

test("env-managed mode blocks UI first-run setup endpoint", async () => {
  const res = await setupRoute.POST(
    makeRequest("/api/auth/setup", "POST", {
      body: {
        principalId: "azark-owner",
        passphrase: "Azrk-LocalVault-9842-MasterKey!",
        confirmPassphrase: "Azrk-LocalVault-9842-MasterKey!",
      },
    })
  );
  assert.equal(res.status, 409);
});

test("unauthenticated distillation BFF routes fail closed with 401 and no session cookie", async () => {
  const getStatus = await distillationStatusRoute.GET(makeRequest("/api/distillation/status"));
  assert.equal(getStatus.status, 401);
  assert.equal(getStatus.headers.get("set-cookie"), null);

  const getTraces = await distillationTracesRoute.GET(makeRequest("/api/distillation/traces?limit=5&accepted_only=true"));
  assert.equal(getTraces.status, 401);
  assert.equal(getTraces.headers.get("set-cookie"), null);

  const postHarvest = await distillationHarvestRoute.POST(
    makeRequest("/api/distillation/harvest", "POST", { body: { domain: "persian_chat", count: 2 } })
  );
  assert.equal(postHarvest.status, 401);
  assert.equal(postHarvest.headers.get("set-cookie"), null);

  const postExport = await distillationExportRoute.POST(
    makeRequest("/api/distillation/export", "POST", { body: { accepted_only: true, format: "chatml_jsonl" } })
  );
  assert.equal(postExport.status, 401);
  assert.equal(postExport.headers.get("set-cookie"), null);
});

test("unauthenticated distillation training and eval BFF routes fail closed with 401 and no session cookie", async () => {
  const getTrainingRuns = await distillationTrainingRunsRoute.GET(
    makeRequest("/api/distillation/training/runs")
  );
  assert.equal(getTrainingRuns.status, 401);
  assert.equal(getTrainingRuns.headers.get("set-cookie"), null);

  const postTrainingStart = await distillationTrainingStartRoute.POST(
    makeRequest("/api/distillation/training/start", "POST", {
      body: {
        base_model_path: "~/AZARK/models/Qwen3-1.7B",
        ollama_base_model: "qwen3:1.7b",
        student_tag: "azark-student:v1",
        epochs: 1,
        lora_r: 16,
        max_seq_len: 1024,
        dry_run: true,
      },
    })
  );
  assert.equal(postTrainingStart.status, 401);
  assert.equal(postTrainingStart.headers.get("set-cookie"), null);

  const postEvalRun = await distillationEvalRunRoute.POST(
    makeRequest("/api/distillation/eval/run", "POST", {
      body: {
        candidate_model: "azark-student:v1",
        baseline_model: "azark-4b-artemis-textonly:latest",
        sample_limit: 12,
      },
    })
  );
  assert.equal(postEvalRun.status, 401);
  assert.equal(postEvalRun.headers.get("set-cookie"), null);

  const getEvalHistory = await distillationEvalHistoryRoute.GET(
    makeRequest("/api/distillation/eval/history?limit=8")
  );
  assert.equal(getEvalHistory.status, 401);
  assert.equal(getEvalHistory.headers.get("set-cookie"), null);

  const postPromote = await distillationPromoteRoute.POST(
    makeRequest("/api/distillation/promote", "POST", {
      body: { eval_id: "eval-1", owner_approved: true },
    })
  );
  assert.equal(postPromote.status, 401);
  assert.equal(postPromote.headers.get("set-cookie"), null);

  const postRollback = await distillationRollbackRoute.POST(
    makeRequest("/api/distillation/rollback", "POST", { body: {} })
  );
  assert.equal(postRollback.status, 401);
  assert.equal(postRollback.headers.get("set-cookie"), null);
});

test("unauthenticated playbook and kiwix BFF routes fail closed with 401 and no session cookie", async () => {
  const getPlaybooks = await playbooksRoute.GET(makeRequest("/api/playbooks"));
  assert.equal(getPlaybooks.status, 401);
  assert.equal(getPlaybooks.headers.get("set-cookie"), null);

  const getPatches = await playbookPatchesRoute.GET(makeRequest("/api/playbooks/patches"));
  assert.equal(getPatches.status, 401);
  assert.equal(getPatches.headers.get("set-cookie"), null);

  const postApprove = await playbookPatchApproveRoute.POST(
    makeRequest("/api/playbooks/patches/test-id/approve", "POST", {
      body: { owner_approved: true, approval_policy: "AZK-R15" },
    }),
    { params: Promise.resolve({ proposalId: "test-id" }) }
  );
  assert.equal(postApprove.status, 401);
  assert.equal(postApprove.headers.get("set-cookie"), null);

  const getKiwixSearch = await kiwixSearchRoute.GET(
    makeRequest(
      "/api/knowledge/kiwix/search?q=fastapi&book=python&limit=5&include_excerpt=true"
    )
  );
  assert.equal(getKiwixSearch.status, 401);
  assert.equal(getKiwixSearch.headers.get("set-cookie"), null);
});

test("skill registry loads all 32 skills with zero duplicate IDs", () => {
  const { spawnSync } = require("node:child_process");
  const repoRoot = path.resolve(__dirname, "../../..");
  // Resolve a Python interpreter with backend dependencies available:
  // explicit AZARK_TEST_PYTHON (CI) first, then a local repo .venv if one
  // exists, then the platform default on PATH. Never assume a local-only
  // .venv exists (it is untracked and absent on clean runners).
  const venvCandidates = [
    path.join(repoRoot, "backend/azark_backend/.venv/bin/python"),
    path.join(repoRoot, "backend/azark_backend/.venv/Scripts/python.exe"),
  ];
  const python =
    process.env.AZARK_TEST_PYTHON ||
    venvCandidates.find((candidate) => fs.existsSync(candidate)) ||
    (process.platform === "win32" ? "python" : "python3");
  const code = [
    "from pathlib import Path",
    "from core.skills.loader import SkillRegistry",
    "reg = SkillRegistry([Path('backend/azark_backend/core/skills/catalog')])",
    "skills = reg.list_skills()",
    "names = [s.name for s in skills]",
    "dups = sorted({n for n in names if names.count(n) > 1})",
    "print(len(names))",
    "print('|'.join(dups))",
  ].join("\n");
  const res = spawnSync(python, ["-c", code], {
    cwd: repoRoot,
    env: { ...process.env, PYTHONPATH: path.join(repoRoot, "backend/azark_backend") },
    encoding: "utf8",
  });
  assert.equal(
    res.status,
    0,
    `python (${python}) failed [${res.error ? res.error.code : "non-zero exit"}]: ${res.stderr || res.stdout || ""}`
  );
  const lines = res.stdout.trim().split(/\r?\n/);
  const count = Number(lines[0]);
  const duplicates = (lines[1] || "").trim();
  assert.equal(count, 32);
  assert.equal(duplicates, "");
});
