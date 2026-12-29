/* eslint-disable @typescript-eslint/no-require-imports -- CommonJS supports the Node TypeScript test loader. */
const assert = require("node:assert/strict");
const { afterEach, beforeEach, test } = require("node:test");
const crypto = require("node:crypto");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const http = require("node:http");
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

const {
  SESSION_COOKIE_NAME,
  createOwnerSessionToken,
  getOwnerAuthConfiguration,
  isUpstreamTimeoutError,
  sanitizeErrorMessage,
} = require("../lib/bff/securityGuard.ts");
const operatorActionRoute = require("../app/api/operator/tasks/[taskId]/[action]/route.ts");
const { NextRequest } = require("next/server");

const authEnvironmentKeys = [
  "AZARK_OWNER_PRINCIPAL_ID",
  "AZARK_OWNER_PASSPHRASE",
  "AZARK_BFF_SESSION_SECRET",
  "AZARK_BFF_SESSION_REVOCATION_DIR",
  "AZARK_VIEWER_KEY",
  "AZARK_API_KEY",
  "AZARK_ADMIN_KEY",
  "AZARK_BACKEND_BASE_URL",
  "NODE_ENV",
];

let originalEnvironment;
let revocationDirectory;
let originalHttpRequest;
let originalFetch;

function makeOperatorRequest(taskId, action, options = {}) {
  const config = getOwnerAuthConfiguration();
  assert.ok(config);
  const token = createOwnerSessionToken(config);
  const headers = new Headers(options.headers || {});
  headers.set("cookie", `${SESSION_COOKIE_NAME}=${token}`);
  headers.set("origin", "http://localhost:3000");
  headers.set("x-azark-requested-with", "AzarkStudioBFF");
  headers.set("content-type", "application/json");
  return new NextRequest(
    new URL(`/api/operator/tasks/${taskId}/${action}`, "http://localhost:3000"),
    {
      method: "POST",
      headers,
      body: JSON.stringify(options.body ?? {}),
    }
  );
}

beforeEach(() => {
  originalEnvironment = Object.fromEntries(authEnvironmentKeys.map((key) => [key, process.env[key]]));
  originalHttpRequest = http.request;
  originalFetch = globalThis.fetch;
  revocationDirectory = fs.mkdtempSync(path.join(os.tmpdir(), "azark-boost-timeout-test-"));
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
  http.request = originalHttpRequest;
  globalThis.fetch = originalFetch;
  for (const [key, value] of Object.entries(originalEnvironment)) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
  fs.rmSync(revocationDirectory, { recursive: true, force: true });
});

test("isUpstreamTimeoutError and sanitizeErrorMessage classify timeout variants and preserve fallback", () => {
  const fallback = "Operator action gateway unavailable.";

  const abortErr = new Error("aborted");
  abortErr.name = "AbortError";

  const timeoutErr = new Error("timed out");
  timeoutErr.name = "TimeoutError";

  const headersTimeoutCause = new Error("headers timeout");
  headersTimeoutCause.name = "HeadersTimeoutError";
  const fetchHeadersTimeout = new TypeError("fetch failed", { cause: headersTimeoutCause });

  const bodyTimeoutCause = new Error("body timeout");
  bodyTimeoutCause.name = "BodyTimeoutError";
  const fetchBodyTimeout = new TypeError("fetch failed", { cause: bodyTimeoutCause });

  const headersCodeErr = new TypeError("fetch failed", {
    cause: { code: "UND_ERR_HEADERS_TIMEOUT" },
  });
  const bodyCodeErr = new TypeError("fetch failed", {
    cause: { code: "UND_ERR_BODY_TIMEOUT" },
  });

  for (const err of [
    abortErr,
    timeoutErr,
    fetchHeadersTimeout,
    fetchBodyTimeout,
    headersCodeErr,
    bodyCodeErr,
  ]) {
    assert.equal(isUpstreamTimeoutError(err), true);
    assert.equal(sanitizeErrorMessage(err, fallback), "Upstream request timed out.");
  }

  const genericErr = new Error("connect ECONNREFUSED 127.0.0.1:8000");
  const genericFetchErr = new TypeError("fetch failed", { cause: { code: "ECONNREFUSED" } });
  for (const err of [genericErr, genericFetchErr, null, undefined, "timeout string"]) {
    assert.equal(isUpstreamTimeoutError(err), false);
    assert.equal(sanitizeErrorMessage(err, fallback), fallback);
  }
});

test("boost route configures 660_000ms node:http timeout and returns 504 on timeout", async () => {
  const routeSource = fs.readFileSync(
    path.join(projectRoot, "app/api/operator/tasks/[taskId]/[action]/route.ts"),
    "utf8"
  );
  assert.match(routeSource, /660_000/);

  let capturedOptions;
  let capturedTimeoutArg;
  let capturedBody = "";
  let destroyedWith;
  let fetchCalled = false;

  globalThis.fetch = async () => {
    fetchCalled = true;
    throw new Error("fetch should not be called for boost action");
  };

  http.request = (url, options) => {
    assert.equal(url.pathname, "/api/v1/operator/tasks/task-boost-1/boost");
    capturedOptions = options;
    const req = new EventEmitter();
    req.setTimeout = (ms, cb) => {
      capturedTimeoutArg = ms;
      setImmediate(cb);
      return req;
    };
    req.write = (chunk) => {
      capturedBody += chunk.toString("utf8");
    };
    req.end = () => {};
    req.destroy = (err) => {
      destroyedWith = err;
    };
    return req;
  };

  const response = await operatorActionRoute.POST(
    makeOperatorRequest("task-boost-1", "boost", { body: { reason: "deep_audit" } }),
    { params: Promise.resolve({ taskId: "task-boost-1", action: "boost" }) }
  );

  assert.equal(fetchCalled, false);
  assert.equal(capturedOptions.timeout, 660_000);
  assert.equal(capturedTimeoutArg, 660_000);
  assert.equal(capturedOptions.headers["X-AZARK-API-KEY"], "operator-key-for-local-test-only");
  assert.equal(capturedOptions.headers["Content-Type"], "application/json");
  assert.equal(capturedOptions.headers.Accept, "application/json");
  assert.equal(capturedOptions.headers["Cache-Control"], "no-store");
  assert.deepEqual(JSON.parse(capturedBody), { reason: "deep_audit" });
  assert.equal(destroyedWith?.name, "TimeoutError");

  assert.equal(response.status, 504);
  assert.equal(response.headers.get("cache-control"), "no-store");
  assert.deepEqual(await response.json(), { error: "Upstream request timed out." });
});

test("boost route returns 503 with fallback message on generic connection failure", async () => {
  http.request = () => {
    const req = new EventEmitter();
    req.setTimeout = () => req;
    req.write = () => {};
    req.end = () => {
      setImmediate(() => {
        const err = new Error("connect ECONNREFUSED 127.0.0.1:8000");
        err.code = "ECONNREFUSED";
        req.emit("error", err);
      });
    };
    req.destroy = () => {};
    return req;
  };

  const response = await operatorActionRoute.POST(
    makeOperatorRequest("task-boost-2", "boost", { body: {} }),
    { params: Promise.resolve({ taskId: "task-boost-2", action: "boost" }) }
  );

  assert.equal(response.status, 503);
  assert.equal(response.headers.get("cache-control"), "no-store");
  assert.deepEqual(await response.json(), { error: "Operator action gateway unavailable." });
});

test("boost route preserves upstream 409 conflict and no-store header", async () => {
  const server = http.createServer((req, res) => {
    req.resume();
    req.on("end", () => {
      res.writeHead(409, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ detail: "Identical Boost task is already in flight." }));
    });
  });

  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  try {
    const address = server.address();
    process.env.AZARK_BACKEND_BASE_URL = `http://127.0.0.1:${address.port}`;

    const response = await operatorActionRoute.POST(
      makeOperatorRequest("task-boost-409", "boost", { body: {} }),
      { params: Promise.resolve({ taskId: "task-boost-409", action: "boost" }) }
    );

    assert.equal(response.status, 409);
    assert.equal(response.headers.get("cache-control"), "no-store");
    assert.deepEqual(await response.json(), {
      error: "Identical Boost task is already in flight.",
    });
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});

test("boost route preserves 200 success payload, session cookie, and no-store header", async () => {
  const server = http.createServer((req, res) => {
    req.resume();
    req.on("end", () => {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: true, task_id: "task-boost-ok", boosted: true }));
    });
  });

  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  try {
    const address = server.address();
    process.env.AZARK_BACKEND_BASE_URL = `http://127.0.0.1:${address.port}`;

    const response = await operatorActionRoute.POST(
      makeOperatorRequest("task-boost-ok", "boost", { body: {} }),
      { params: Promise.resolve({ taskId: "task-boost-ok", action: "boost" }) }
    );

    assert.equal(response.status, 200);
    assert.equal(response.headers.get("cache-control"), "no-store");
    assert.match(response.headers.get("set-cookie") || "", new RegExp(`${SESSION_COOKIE_NAME}=`));
    assert.deepEqual(await response.json(), {
      ok: true,
      task_id: "task-boost-ok",
      boosted: true,
    });
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});
