/* eslint-disable @typescript-eslint/no-require-imports -- source-contract tests read files as text. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");

const projectRoot = path.resolve(__dirname, "..");
const read = (relative) => fs.readFileSync(path.join(projectRoot, relative), "utf8");

test("Desktop Perception card exposes honest status, kill-switch governance, and audit disclosure", () => {
  const source = read("components/security/DesktopPerceptionCard.tsx");
  assert.match(source, /\/api\/perception\/status/);
  assert.match(source, /\/api\/perception\/audit\?limit=50/);
  assert.match(source, /\/api\/perception\/kill-switch/);
  assert.match(source, /X-AZARK-Requested-With/);
  assert.match(source, /confirmed:\s*true/);
  assert.match(source, /HoldToConfirm/);
  assert.match(source, /ExpandableTable/);
  assert.match(source, /Unavailable|دردسترس نیست/);
  assert.doesNotMatch(source, /(?:bg|text|border)-\[#(?:0|1|2)[0-9a-fA-F]{5}\]|bg-black|bg-zinc-9\d\d|bg-slate-9\d\d|text-zinc-[12]00|border-white\/\S+/);
});

test("ACIE governance card uses expandable proposals and fail-closed FounderGate payload fields", () => {
  const source = read("components/system/AcieGovernanceCard.tsx");
  assert.match(source, /\/api\/acie\/status/);
  assert.match(source, /\/api\/acie\/proposals/);
  assert.match(source, /\/api\/acie\/proposals\/\$\{encodeURIComponent\(id\)\}\/\$\{action\}/);
  assert.match(source, /X-AZARK-Requested-With/);
  assert.match(source, /confirmed:\s*true/);
  assert.match(source, /owner_approved:\s*false/);
  assert.match(source, /Founder Artifact JSON/);
  assert.match(source, /Boolean-only approval is rejected fail-closed/);
  assert.match(source, /validFounderArtifact/);
  assert.match(source, /HoldToConfirm/);
  assert.match(source, /ExpandableTable/);
  assert.doesNotMatch(source, /(?:bg|text|border)-\[#(?:0|1|2)[0-9a-fA-F]{5}\]|bg-black|bg-zinc-9\d\d|bg-slate-9\d\d|text-zinc-[12]00|border-white\/\S+/);
});

test("Governance cards are mounted in their native Security and System workspaces", () => {
  const sentinel = read("components/security/SentinelConsole.tsx");
  const system = read("components/system/SystemPolicyHub.tsx");
  assert.match(sentinel, /<DesktopPerceptionCard\s*\/>/);
  assert.match(system, /<AcieGovernanceCard\s*\/>/);
});
