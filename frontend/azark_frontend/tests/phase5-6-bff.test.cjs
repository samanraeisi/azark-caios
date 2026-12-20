/* eslint-disable @typescript-eslint/no-require-imports */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const ROOT = path.resolve(__dirname, "..");

const BFF_ROUTES = [
  "app/api/perception/status/route.ts",
  "app/api/perception/audit/route.ts",
  "app/api/perception/kill-switch/route.ts",
  "app/api/acie/status/route.ts",
  "app/api/acie/proposals/route.ts",
  "app/api/acie/proposals/[proposalId]/[action]/route.ts",
];

test("Phase 5 & 6 BFF routes enforce guardBffRequest, session cookie, sanitization, and no-store", () => {
  for (const rel of BFF_ROUTES) {
    const src = fs.readFileSync(path.join(ROOT, rel), "utf8");
    assert.match(src, /guardBffRequest\(/, `${rel} must call guardBffRequest`);
    assert.match(src, /attachSessionCookie\(/, `${rel} must re-attach session cookie`);
    assert.match(src, /sanitizeErrorMessage\(/, `${rel} must sanitize gateway errors`);
    assert.match(src, /cache:\s*"no-store"/, `${rel} must disable fetch caching`);
  }
});

test("Mutating Phase 5 & 6 BFF routes enforce ADMIN tier, CSRF header, confirmation, and FounderGate artifact", () => {
  const killSwitch = fs.readFileSync(path.join(ROOT, "app/api/perception/kill-switch/route.ts"), "utf8");
  assert.match(killSwitch, /tier:\s*"ADMIN"/);
  assert.match(killSwitch, /requireCsrfHeader:\s*true/);
  assert.match(killSwitch, /confirmed !== true/);

  const acieAction = fs.readFileSync(
    path.join(ROOT, "app/api/acie/proposals/[proposalId]/[action]/route.ts"),
    "utf8"
  );
  assert.match(acieAction, /tier:\s*"ADMIN"/);
  assert.match(acieAction, /requireCsrfHeader:\s*true/);
  assert.match(acieAction, /new Set\(\["promote", "revoke"\]\)/);
  assert.match(acieAction, /confirmed !== true/);
  assert.match(acieAction, /owner_approved:\s*false/);
  assert.match(acieAction, /FounderGate signed approval artifact/);
});
