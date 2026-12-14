/* eslint-disable @typescript-eslint/no-require-imports -- CommonJS supports the Node TypeScript test loader. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const Module = require("node:module");
const path = require("node:path");
const { test } = require("node:test");
const ts = require("typescript");

const projectRoot = path.resolve(__dirname, "..");

// Stub the BFF fetch helper: the parser under test is pure data logic and
// must not depend on the network layer.
const originalLoad = Module._load;
Module._load = function (request, parent, isMain) {
  if (request === "@/lib/bff/clientFetch") {
    return {
      bffFetch: async () => {
        throw new Error("stubbed bffFetch");
      },
    };
  }
  return originalLoad.call(this, request, parent, isMain);
};

function transpileAsCommonJs(module, filename) {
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
}
require.extensions[".ts"] = transpileAsCommonJs;
require.extensions[".tsx"] = transpileAsCommonJs;

const { parseQuickCommands, DEFAULT_QUICK_COMMANDS } = require("../components/chat/QuickCommands.tsx");

// Exact live shape returned by GET /api/v1/operator/quick-commands
// (backend operator_router.py): envelope {status, language, categories,
// commands, total}; items carry server_id/mode/requires_approval.
const LIVE_PAYLOAD = {
  status: "ok",
  language: "en",
  categories: [
    { category: "Code Intelligence", mode: "read_only", server_ids: ["serena_ro", "codebase_memory_ro", "context7_ro"] },
    { category: "Git & Repo Ops", mode: "policy_gate", server_ids: ["git_rw"] },
    { category: "Tri-Hybrid Memory", mode: "policy_gate", server_ids: ["postgres_rw", "qdrant_rw", "neo4j_rw"] },
    { category: "Workflow Automation", mode: "read_only / policy_gate", server_ids: ["automation_ro", "automation_rw"] },
    { category: "Headless Browser & Guarded System", mode: "read_only / policy_gate", server_ids: ["playwright_ro", "desktop_commander_rw"] },
  ],
  commands: [
    {
      id: "ci-symbol-references",
      category: "Code Intelligence",
      title: "Find symbol references",
      prompt: "Find the definition and all references of the symbol 'RoadMapOperator' in this repository; report file paths and line numbers only.",
      server_id: "serena_ro",
      mode: "read_only",
      requires_approval: false,
    },
    {
      id: "git-status",
      category: "Git & Repo Ops",
      title: "Inspect repository status",
      prompt: "Run git status, git diff, and git log -5 in this repository and summarize the changed files.",
      server_id: "git_rw",
      mode: "policy_gate",
      requires_approval: true,
    },
    {
      id: "memory-qdrant-search",
      category: "Tri-Hybrid Memory",
      title: "Search vector memory",
      prompt: "Search the azark_mcp_memory collection for 'PolicyGate approval' and list the closest matching memories.",
      server_id: "qdrant_rw",
      mode: "policy_gate",
      requires_approval: true,
    },
    {
      id: "automation-create-workflow",
      category: "Workflow Automation",
      title: "Create a workflow",
      prompt: "Create a new automation workflow named 'nightly-report' with one schedule trigger node; stop for PolicyGate approval before saving.",
      server_id: "automation_rw",
      mode: "policy_gate",
      requires_approval: true,
    },
    {
      id: "browser-snapshot",
      category: "Headless Browser & Guarded System",
      title: "Snapshot a page headlessly",
      prompt: "Open https://example.com headlessly, take a browser snapshot, and list console messages and network requests.",
      server_id: "playwright_ro",
      mode: "read_only",
      requires_approval: false,
    },
  ],
  total: 5,
};

test("parseQuickCommands accepts the exact live backend payload shape", () => {
  const parsed = parseQuickCommands(LIVE_PAYLOAD);
  assert.equal(parsed.length, LIVE_PAYLOAD.commands.length);
  assert.deepEqual(parsed, LIVE_PAYLOAD.commands);
  // Category grouping + approval/server fields survive intact.
  assert.equal(parsed[0].server_id, "serena_ro");
  assert.equal(parsed[0].requires_approval, false);
  assert.equal(parsed[1].mode, "policy_gate");
  assert.equal(parsed[1].requires_approval, true);
});

test("parseQuickCommands rejects malformed payloads safely", () => {
  assert.deepEqual(parseQuickCommands(null), []);
  assert.deepEqual(parseQuickCommands(undefined), []);
  assert.deepEqual(parseQuickCommands({}), []);
  assert.deepEqual(parseQuickCommands({ commands: "nope" }), []);
  assert.deepEqual(parseQuickCommands({ status: "ok", commands: [] }), []);

  const valid = LIVE_PAYLOAD.commands[0];
  const malformed = [
    { ...valid, id: "bad-category", category: "Code Intel" },
    { ...valid, id: "bad-mode", mode: "writable" },
    { ...valid, id: "bad-approval-type", requires_approval: "yes" },
    { ...valid, id: "bad-approval-mismatch", mode: "policy_gate", requires_approval: false },
    { ...valid, id: "   " },
    { ...valid, id: "bad-prompt", prompt: "" },
    { ...valid, id: "bad-server", server_id: "" },
    { id: "missing-fields" },
    "not-an-object",
    42,
  ];
  const parsed = parseQuickCommands({ status: "ok", commands: [valid, ...malformed] });
  assert.deepEqual(parsed, [valid]);
});

test("parseQuickCommands deduplicates ids (first wins)", () => {
  const first = LIVE_PAYLOAD.commands[0];
  const duplicate = { ...first, title: "Duplicate should be dropped" };
  const parsed = parseQuickCommands({ commands: [first, duplicate] });
  assert.equal(parsed.length, 1);
  assert.equal(parsed[0].title, first.title);
});

test("bundled fallback presets match the live schema contract", () => {
  assert.ok(DEFAULT_QUICK_COMMANDS.length > 0);
  const reparsed = parseQuickCommands({ commands: DEFAULT_QUICK_COMMANDS });
  assert.deepEqual(reparsed, DEFAULT_QUICK_COMMANDS);
  const asciiOnly = /^[\x00-\x7F]*$/;
  for (const command of DEFAULT_QUICK_COMMANDS) {
    assert.ok(asciiOnly.test(command.prompt), command.id);
    assert.ok(asciiOnly.test(command.title), command.id);
    assert.equal(command.requires_approval, command.mode === "policy_gate", command.id);
    for (const excluded of ["git_reset", "set_config_value", "delete_workflow", "kill_process", "force_terminate"]) {
      assert.ok(!command.prompt.includes(excluded), `${command.id} references ${excluded}`);
    }
  }
});

test("chat components contain zero Persian-script strings", () => {
  const persianScript = /[\u0600-\u06FF]/;
  for (const relative of [
    "components/chat/QuickCommands.tsx",
    "components/chat/ChatMessageList.tsx",
  ]) {
    const source = fs.readFileSync(path.join(projectRoot, relative), "utf8");
    assert.equal(persianScript.test(source), false, `${relative} still contains Persian script`);
  }
});
