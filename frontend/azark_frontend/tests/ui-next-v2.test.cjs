/* eslint-disable @typescript-eslint/no-require-imports -- source-contract tests read files as text. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");

const projectRoot = path.resolve(__dirname, "..");
const read = (relative) => fs.readFileSync(path.join(projectRoot, relative), "utf8");

test("/landing route exists and uses AZARK semantic theme and locale contracts", () => {
  assert.ok(fs.existsSync(path.join(projectRoot, "app/landing/page.tsx")));
  assert.ok(fs.existsSync(path.join(projectRoot, "components/landing/LandingShowcase.tsx")));

  const page = read("app/landing/page.tsx");
  const showcase = read("components/landing/LandingShowcase.tsx");
  assert.match(page, /LandingShowcase/);
  assert.match(showcase, /azark_ui_locale/);
  assert.match(showcase, /locale/);
  assert.match(showcase, /dir=/);
  assert.doesNotMatch(showcase, /\bbg-(?:black|zinc-9\d\d|slate-9\d\d)\b/);
});

test("OperationalInspector preserves bilingual title contract and Context plus Stream tabs", () => {
  const source = read("components/inspector/OperationalInspector.tsx");
  assert.match(source, /SYSTEM EVENT STREAM/);
  assert.match(source, /Operational Inspector/);
  assert.match(source, /بازرس عملیاتی/);
  assert.match(source, /role="tabpanel"/);
  assert.match(source, /context/);
  assert.match(source, /stream/);
  assert.match(source, /selectionRole="tab"/);
  assert.match(read("components/segmented-control.tsx"), /selectionRole === "tab" \? "tablist"/);
});

test("enforced Chat components maintain zero Persian-script characters", () => {
  const persianScript = /[\u0600-\u06FF]/;
  for (const relative of [
    "components/chat/QuickCommands.tsx",
    "components/chat/ChatMessageList.tsx",
    "components/chat/ChatInputBar.tsx",
    "components/chat/ApprovalActionCard.tsx",
  ]) {
    assert.equal(persianScript.test(read(relative)), false, `${relative} contains Persian script`);
  }
});

test("AZARK showcase and operational controls use the installed semantic components", () => {
  const landing = read("components/landing/LandingShowcase.tsx");
  assert.match(landing, /FloatingCapsuleNav/);
  assert.match(landing, /HeroAiTerminal/);
  assert.match(landing, /BentoLiveUi/);
  assert.match(landing, /href: "\/"/);

  const inspector = read("components/inspector/OperationalInspector.tsx");
  assert.match(inspector, /SegmentedControl/);
  assert.match(inspector, /selectionRole="tab"/);

  const input = read("components/chat/ChatInputBar.tsx");
  assert.match(input, /SegmentedControl/);
  assert.match(input, /onExecutionModeChange/);
  const approval = read("components/chat/ApprovalActionCard.tsx");
  assert.match(approval, /HoldToConfirm/);
  assert.match(approval, /onConfirm=\{\(\) => void completeTotp\(\)\}/);

  const vault = read("components/vault/VaultConsole.tsx");
  assert.match(vault, /ExpandableTable<VaultNoteRecord>/);
  assert.match(vault, /fetchVaultIndex/);
  assert.match(vault, /updateVaultNote/);
});

test("installed components avoid fixed dark palettes and demo data", () => {
  for (const relative of [
    "components/floating-capsule-nav.tsx",
    "components/hero-ai-terminal.tsx",
    "components/bento-live-ui.tsx",
    "components/segmented-control.tsx",
    "components/hold-to-confirm.tsx",
    "components/expandable-table.tsx",
  ]) {
    const source = read(relative);
    assert.doesNotMatch(source, /#[0-9a-fA-F]{3,8}/, `${relative} has a hardcoded color`);
    assert.doesNotMatch(source, /\b(?:bg|text|border)-(?:black|zinc-9\d\d|slate-9\d\d)\b/, `${relative} has a hardcoded dark surface`);
    assert.doesNotMatch(source, /\bDemo\b|DEFAULT_(?:CARD|RATES|APPROVALS|SPEND|CATS)|SHIPMENTS/, `${relative} includes demo data`);
  }
});
