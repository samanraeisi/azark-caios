/* eslint-disable @typescript-eslint/no-require-imports -- CommonJS supports the Node TypeScript test loader. */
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

if (typeof global.CustomEvent === "undefined") {
  global.CustomEvent = class CustomEvent extends Event {
    constructor(type, init) {
      super(type);
      this.detail = init?.detail;
    }
  };
}

const {
  SESSION_EXPIRED_EVENT,
  SESSION_EXPIRED_NOTICE_EN,
  OwnerAuthRequiredError,
  clearPendingPrompt,
  consumePendingPrompt,
  isAuthExpiredDetail,
  isAuthExpiredPayload,
  isAuthExpiredStatus,
  isOwnerAuthRequiredError,
  notifySessionExpired,
  ownerAuthErrorFromResponse,
  peekPendingPrompt,
  preservePendingPrompt,
  sessionExpiredNotice,
  subscribeSessionExpired,
} = require("../lib/bff/authExpired.ts");
const { bffFetch } = require("../lib/bff/clientFetch.ts");
const { dispatchChatCommand } = require("../services/chatDispatchService.ts");

function makeFakeStorage() {
  const map = new Map();
  return {
    getItem: (key) => (map.has(key) ? map.get(key) : null),
    setItem: (key, value) => void map.set(key, String(value)),
    removeItem: (key) => void map.delete(key),
    _map: map,
  };
}

function installWindow() {
  const listeners = new Map();
  const dispatched = [];
  const win = {
    sessionStorage: makeFakeStorage(),
    dispatched,
    dispatchEvent(event) {
      dispatched.push(event);
      for (const listener of [...(listeners.get(event.type) ?? [])]) listener(event);
      return true;
    },
    addEventListener(type, listener) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(listener);
    },
    removeEventListener(type, listener) {
      listeners.set(type, (listeners.get(type) ?? []).filter((fn) => fn !== listener));
    },
  };
  global.window = win;
  return win;
}

function responseMock(status, body) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  };
}

const originalFetch = global.fetch;
beforeEach(() => {
  clearPendingPrompt(null);
});
afterEach(() => {
  global.fetch = originalFetch;
  delete global.window;
  clearPendingPrompt(null);
});

test("session-expired notice copy is the calm re-authentication message", () => {
  assert.equal(
    SESSION_EXPIRED_NOTICE_EN,
    "Session expired — re-enter Owner Passphrase to continue"
  );
  assert.equal(sessionExpiredNotice("en"), SESSION_EXPIRED_NOTICE_EN);
  assert.equal(sessionExpiredNotice(undefined), SESSION_EXPIRED_NOTICE_EN);
  const fa = sessionExpiredNotice("fa");
  assert.notEqual(fa, SESSION_EXPIRED_NOTICE_EN);
  assert.match(fa, /نشست/);
});

test("401 status and owner-auth-required payloads are detected narrowly", () => {
  assert.equal(isAuthExpiredStatus(401), true);
  assert.equal(isAuthExpiredStatus(403), false);
  assert.equal(isAuthExpiredStatus(500), false);

  assert.equal(isAuthExpiredDetail("Owner authentication is required."), true);
  assert.equal(isAuthExpiredDetail("owner authentication is required"), true);
  assert.equal(isAuthExpiredDetail("Owner session expired. Please sign in again."), true);
  assert.equal(isAuthExpiredDetail("PolicyGate approval required"), false);
  assert.equal(isAuthExpiredDetail("Invalid instruction payload"), false);
  assert.equal(isAuthExpiredDetail(""), false);
  assert.equal(isAuthExpiredDetail(null), false);

  assert.equal(isAuthExpiredPayload({ error: "Owner authentication is required." }), true);
  assert.equal(isAuthExpiredPayload({ detail: "Session expired" }), true);
  assert.equal(isAuthExpiredPayload({ code: "OWNER_AUTH_REQUIRED" }), true);
  assert.equal(isAuthExpiredPayload({ status: 401 }), true);
  assert.equal(isAuthExpiredPayload({ error: "PolicyGate approval required" }), false);
  assert.equal(isAuthExpiredPayload(null), false);
  assert.equal(isAuthExpiredPayload("Owner authentication is required."), false);
});

test("ownerAuthErrorFromResponse types 401s and ignores other failures", () => {
  const from401 = ownerAuthErrorFromResponse(401, {
    error: "Owner authentication is required.",
  });
  assert.ok(from401 instanceof OwnerAuthRequiredError);
  assert.equal(from401.status, 401);
  assert.equal(from401.code, "OWNER_AUTH_REQUIRED");
  assert.equal(from401.message, "Owner authentication is required.");
  assert.equal(isOwnerAuthRequiredError(from401), true);

  const bare401 = ownerAuthErrorFromResponse(401, {});
  assert.equal(bare401.message, "Owner authentication is required.");

  assert.equal(ownerAuthErrorFromResponse(403, { error: "Forbidden by PolicyGate" }), null);
  assert.equal(ownerAuthErrorFromResponse(500, { error: "boom" }), null);
  assert.equal(ownerAuthErrorFromResponse(422, { error: "validation failed" }), null);

  assert.equal(isOwnerAuthRequiredError(new Error("Owner authentication is required.")), true);
  assert.equal(isOwnerAuthRequiredError(new Error("boom")), false);
  assert.equal(isOwnerAuthRequiredError(null), false);
});

test("pending prompt preservation survives via explicit storage and memory", () => {
  const storage = makeFakeStorage();
  assert.equal(peekPendingPrompt(storage), null);

  preservePendingPrompt("draft prompt to resend", storage);
  assert.equal(peekPendingPrompt(storage), "draft prompt to resend");
  assert.equal(peekPendingPrompt(null), "draft prompt to resend");

  assert.equal(consumePendingPrompt(storage), "draft prompt to resend");
  assert.equal(peekPendingPrompt(storage), null);
  assert.equal(peekPendingPrompt(null), null);

  preservePendingPrompt("   ", storage);
  assert.equal(peekPendingPrompt(storage), null);

  preservePendingPrompt("second draft", storage);
  clearPendingPrompt(storage);
  assert.equal(peekPendingPrompt(storage), null);
});

test("notifySessionExpired preserves the prompt before dispatching to subscribers", () => {
  const win = installWindow();
  const seen = [];
  const unsubscribe = subscribeSessionExpired((detail) => {
    seen.push({ detail, promptAtNotify: peekPendingPrompt() });
  });

  const dispatched = notifySessionExpired({
    prompt: "attempted instruction",
    message: "Owner authentication is required.",
  });
  assert.equal(dispatched, true);
  assert.equal(win.dispatched.length, 1);
  assert.equal(win.dispatched[0].type, SESSION_EXPIRED_EVENT);
  assert.equal(seen.length, 1);
  assert.equal(seen[0].promptAtNotify, "attempted instruction");

  unsubscribe();
  notifySessionExpired({ message: "Owner authentication is required." });
  assert.equal(seen.length, 1, "unsubscribed handler must not fire again");
});

test("notify/subscribe are safe without a DOM window (SSR / tests)", () => {
  assert.equal(typeof global.window, "undefined");
  assert.equal(notifySessionExpired({ prompt: "ssr draft" }), false);
  assert.equal(peekPendingPrompt(null), "ssr draft");
  const unsubscribe = subscribeSessionExpired(() => {
    throw new Error("must not fire without a window");
  });
  assert.equal(typeof unsubscribe, "function");
  unsubscribe();
});

test("bffFetch turns a protected 401 into OwnerAuthRequiredError and notifies the shell", async () => {
  const win = installWindow();
  global.fetch = async () => responseMock(401, { error: "Owner authentication is required." });

  await assert.rejects(bffFetch("/api/chat/fast", { method: "POST" }), (err) => {
    assert.ok(err instanceof OwnerAuthRequiredError);
    assert.equal(err.status, 401);
    assert.equal(err.message, "Owner authentication is required.");
    return true;
  });
  assert.equal(win.dispatched.length, 1);
  assert.equal(win.dispatched[0].type, SESSION_EXPIRED_EVENT);
});

test("bffFetch does not notify on /api/auth/* 401s (no login loop)", async () => {
  const win = installWindow();
  global.fetch = async () => responseMock(401, { error: "Owner login failed." });

  await assert.rejects(bffFetch("/api/auth/login", { method: "POST" }), (err) => {
    assert.equal(isOwnerAuthRequiredError(err), true);
    return true;
  });
  assert.equal(win.dispatched.length, 0);
});

test("bffFetch keeps non-auth failures generic and silent (403 PolicyGate, 500)", async () => {
  const win = installWindow();

  global.fetch = async () => responseMock(403, { error: "Forbidden by PolicyGate" });
  await assert.rejects(bffFetch("/api/operator/tasks", { method: "POST" }), (err) => {
    assert.equal(isOwnerAuthRequiredError(err), false);
    assert.equal(err.message, "Forbidden by PolicyGate");
    return true;
  });

  global.fetch = async () => responseMock(500, { error: "boom" });
  await assert.rejects(bffFetch("/api/overview"), (err) => {
    assert.equal(isOwnerAuthRequiredError(err), false);
    assert.equal(err.message, "boom");
    return true;
  });

  assert.equal(win.dispatched.length, 0);
});

test("bffFetch returns parsed JSON on success", async () => {
  installWindow();
  global.fetch = async () => responseMock(200, { reply: "ok" });
  assert.deepEqual(await bffFetch("/api/chat/fast", { method: "POST" }), { reply: "ok" });
});

test("chat dispatch surfaces a typed 401 the console can turn into re-auth UX", async () => {
  const win = installWindow();
  global.fetch = async () => responseMock(401, { error: "Owner authentication is required." });

  await assert.rejects(dispatchChatCommand("hello", { mode: "chat" }), (err) => {
    assert.ok(isOwnerAuthRequiredError(err));
    return true;
  });
  assert.equal(win.dispatched.length >= 1, true);
});

test("login gate and chat console wire the expired-session transition", () => {
  const gate = fs.readFileSync(
    path.join(projectRoot, "components/auth/OwnerLoginGate.tsx"),
    "utf8"
  );
  assert.match(gate, /subscribeSessionExpired/);
  assert.match(gate, /setGateState\("locked"\)/);
  assert.match(gate, /sessionExpiredNotice\(locale\)/);
  assert.match(gate, /role="status"/);
  assert.match(gate, /peekPendingPrompt\(\)/);

  const consoleSource = fs.readFileSync(
    path.join(projectRoot, "components/chat/ChatConsole.tsx"),
    "utf8"
  );
  assert.match(consoleSource, /isOwnerAuthRequiredError\(err\)/);
  assert.match(consoleSource, /preservePendingPrompt\(trimmed\)/);
  assert.match(consoleSource, /notifySessionExpired\(\{/);
  assert.match(consoleSource, /SESSION_EXPIRED_NOTICE_EN/);
  const preserveAt = consoleSource.indexOf("preservePendingPrompt(trimmed)");
  const diagnosticAt = consoleSource.indexOf("[RUNTIME DIAGNOSTIC]");
  assert.ok(preserveAt > 0 && diagnosticAt > preserveAt,
    "auth-expired branch must run before the generic runtime diagnostic");

  const inputBar = fs.readFileSync(
    path.join(projectRoot, "components/chat/ChatInputBar.tsx"),
    "utf8"
  );
  assert.match(inputBar, /peekPendingPrompt\(\)/);
  assert.match(inputBar, /preservePendingPrompt\(prompt\)/);
  assert.match(inputBar, /isDispatchingRef/);

  const clientFetch = fs.readFileSync(
    path.join(projectRoot, "lib/bff/clientFetch.ts"),
    "utf8"
  );
  assert.match(clientFetch, /ownerAuthErrorFromResponse/);
  assert.match(clientFetch, /notifySessionExpired/);
  assert.match(clientFetch, /\/api\/auth\//);
});
