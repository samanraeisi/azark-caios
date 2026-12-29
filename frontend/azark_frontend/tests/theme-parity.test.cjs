/* eslint-disable @typescript-eslint/no-require-imports -- source-contract tests read files as text. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");

const projectRoot = path.resolve(__dirname, "..");
const read = (relative) => fs.readFileSync(path.join(projectRoot, relative), "utf8");

function extractBlock(css, selector) {
  const idx = css.indexOf(`${selector} {`);
  assert.ok(idx >= 0, `CSS block not found: ${selector}`);
  const start = css.indexOf("{", idx);
  let depth = 0;
  for (let i = start; i < css.length; i++) {
    if (css[i] === "{") depth++;
    else if (css[i] === "}") {
      depth--;
      if (depth === 0) return css.slice(start + 1, i);
    }
  }
  throw new Error(`Unclosed CSS block: ${selector}`);
}

function parseVars(block) {
  const vars = {};
  for (const match of block.matchAll(/(--[a-z0-9-]+)\s*:\s*([^;]+);/gi)) {
    vars[match[1]] = match[2].trim();
  }
  return vars;
}

function resolveVar(vars, name, fallbackVars = {}) {
  let value = vars[name] ?? fallbackVars[name];
  for (let depth = 0; depth < 6 && value && value.startsWith("var("); depth++) {
    const inner = value.slice(4, -1).split(",")[0].trim();
    value = vars[inner] ?? fallbackVars[inner];
  }
  return value;
}

function luminance(hex) {
  const clean = hex.replace("#", "");
  assert.match(clean, /^[0-9a-f]{6}$/i, `Expected 6-digit hex color, got ${hex}`);
  const n = parseInt(clean, 16);
  const channels = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map((c) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  });
  return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2];
}

function contrastRatio(hexA, hexB) {
  const l1 = Math.max(luminance(hexA), luminance(hexB));
  const l2 = Math.min(luminance(hexA), luminance(hexB));
  return (l1 + 0.05) / (l2 + 0.05);
}

test("globals.css defines full AZARK Jade light (:root) and dark (.dark) tokens with legacy aliases", () => {
  const css = read("app/globals.css");
  const rootVars = parseVars(extractBlock(css, ":root"));
  const darkVars = parseVars(extractBlock(css, ".dark"));

  assert.equal(rootVars["color-scheme"], undefined);
  assert.match(extractBlock(css, ":root"), /color-scheme:\s*light;/);
  assert.match(extractBlock(css, ".dark"), /color-scheme:\s*dark;/);

  const requiredTokens = [
    "--bg-canvas",
    "--bg-surface",
    "--bg-surface-elevated",
    "--bg-surface-subtle",
    "--surface",
    "--surface-elevated",
    "--surface-raised",
    "--border-subtle",
    "--border-strong",
    "--line",
    "--text-primary",
    "--text-secondary",
    "--text-muted",
    "--background",
    "--foreground",
    "--muted-foreground",
    "--border",
    "--primary",
    "--primary-foreground",
    "--accent-primary",
    "--accent-warning",
    "--accent-danger",
    "--accent-secondary",
    "--sidebar",
    "--sidebar-foreground",
    "--sidebar-primary",
    "--sidebar-border",
    "--az-sidebar-muted",
    "--az-sidebar-raised",
    "--az-sidebar-alert",
  ];

  for (const token of requiredTokens) {
    assert.ok(resolveVar(rootVars, token), `Missing :root token: ${token}`);
    assert.ok(resolveVar(darkVars, token, rootVars), `Missing .dark token: ${token}`);
  }

  // Legacy aliases must resolve cleanly in both themes
  for (const alias of ["--accent-cyan", "--accent-emerald", "--accent-lime", "--accent-amber", "--accent-rose"]) {
    assert.ok(resolveVar(rootVars, alias), `Missing light alias: ${alias}`);
    assert.ok(resolveVar(darkVars, alias, rootVars), `Missing dark alias: ${alias}`);
  }

  // Ensure conflicting legacy .dark .azark-shell palette override is gone
  assert.doesNotMatch(css, /\.dark\s+\.azark-shell\s*\{[\s\S]*--surface:\s*#0c0c10/);
});

test("AZARK Jade light and dark tokens meet WCAG 2.2 AA contrast minimums", () => {
  const css = read("app/globals.css");
  const rootVars = parseVars(extractBlock(css, ":root"));
  const darkVars = parseVars(extractBlock(css, ".dark"));

  const themes = [
    { name: "light", vars: rootVars, fallback: {} },
    { name: "dark", vars: darkVars, fallback: rootVars },
  ];

  for (const { name, vars, fallback } of themes) {
    const surfaces = ["--bg-canvas", "--bg-surface", "--bg-surface-elevated"];
    const inks = ["--text-primary", "--text-secondary", "--text-muted", "--accent-primary", "--accent-warning", "--accent-danger", "--accent-secondary"];

    for (const s of surfaces) {
      const sHex = resolveVar(vars, s, fallback);
      for (const i of inks) {
        const iHex = resolveVar(vars, i, fallback);
        const cr = contrastRatio(iHex, sHex);
        assert.ok(cr >= 4.5, `${name} contrast too low: ${i} (${iHex}) on ${s} (${sHex}) = ${cr.toFixed(2)}:1`);
      }
    }

    const primaryCr = contrastRatio(
      resolveVar(vars, "--primary-foreground", fallback),
      resolveVar(vars, "--primary", fallback)
    );
    assert.ok(primaryCr >= 4.5, `${name} primary button contrast = ${primaryCr.toFixed(2)}:1`);

    const uiBorderCr = contrastRatio(
      resolveVar(vars, "--border-strong", fallback),
      resolveVar(vars, "--bg-surface", fallback)
    );
    assert.ok(uiBorderCr >= 3.0, `${name} strong UI border contrast = ${uiBorderCr.toFixed(2)}:1`);
  }
});

test("shell chrome and mounted workspace surfaces do not regress to hardcoded dark-only colors", () => {
  const darkOnlyPattern = /(?:hover:|focus:|group-hover:)?(?:bg|text|border)-\[#(?:0|1|2)[0-9a-fA-F]{5}\](?:\/[\d.\[\]]+)?|\b(?:bg-black|bg-zinc-9\d\d|bg-slate-9\d\d|text-zinc-[12]00|border-white\/\S+|text-emerald-[12]00|text-amber-[12]00|text-cyan-[12]00|text-red-[12]00|text-rose-[12]00|text-black\b)/;

  const files = [
    "components/shell/BottomDock.tsx",
    "components/shell/TopNavBar.tsx",
    "components/shell/GlobalSpotlight.tsx",
    "components/ui/AzarkToaster.tsx",
    "components/system/SystemPolicyHub.tsx",
    "components/system/V2DefenseStatusCard.tsx",
    "components/system/AcieGovernanceCard.tsx",
    "components/security/ApprovalInterceptorModal.tsx",
    "components/security/DesktopPerceptionCard.tsx",
    "components/explorer/ExplorerHub.tsx",
    "components/explorer/KnowledgeSourcesConsole.tsx",
    "components/overview/OverviewDashboard.tsx",
    "components/redesign/FrontendRedesignStudio.tsx",
    "components/models/ModelsConsole.tsx",
    "components/security/SentinelConsole.tsx",
    "components/memory/MemoryConsole.tsx",
    "components/memory/NomadVault.tsx",
    "components/dag/SkillsMcpWorkbench.tsx",
    "components/atlas/AtlasConsole.tsx",
    "components/graph/CodebaseTree2D.tsx",
    "components/graph/CodebaseGraphView.tsx",
    "components/graph/CodeSynapseWorkspace.tsx",
    "components/graph/NeuralSynapse3DCanvas.tsx",
    "components/graph/CodeSynapseCanvas2D.tsx",
    "components/graph/SigmaGraphCanvas.tsx",
    "components/graph/codeSynapseHelpers.ts",
    "components/graph/codeSynapseLayout.worker.ts",
    "components/vault/VaultConsole.tsx",
    "components/operator/PlaybookToolboxPanel.tsx",
    "components/telemetry/SystemPulseMonitor.tsx",
    "app/page.tsx",
    "app/landing/page.tsx",
    "components/landing/LandingShowcase.tsx",
    "components/inspector/OperationalInspector.tsx",
    "components/floating-capsule-nav.tsx",
    "components/hero-ai-terminal.tsx",
    "components/bento-live-ui.tsx",
    "components/segmented-control.tsx",
    "components/hold-to-confirm.tsx",
    "components/expandable-table.tsx",
    "components/command-nav.tsx",
    "components/data-table.tsx",
    "components/search-command.tsx",
    "components/process-timeline.tsx",
    "components/split-button.tsx",
  ];

  for (const relative of files) {
    const source = read(relative);
    const match = source.match(darkOnlyPattern);
    assert.equal(match, null, `${relative} contains hardcoded dark-only token: ${match ? match[0] : ""}`);
  }
});

test("BottomDock implements responsive desktop capsule and mobile safe-area bar", () => {
  const dock = read("components/shell/BottomDock.tsx");
  assert.match(dock, /env\(safe-area-inset-bottom\)/);
  assert.match(dock, /sm:rounded-2xl/);
  assert.match(dock, /min-h-\[44px\]/);
  assert.match(dock, /min-w-0 flex-1/);
  assert.match(dock, /bg-surface/);
  assert.match(dock, /bg-popover/);
  assert.match(dock, /focus-visible:outline-2/);
  // Correct Persian spelling (U+06A9, not Arabic U+0643)
  assert.doesNotMatch(dock, /حاكمیت/);
  assert.match(dock, /سیستم و حاکمیت/);
});

test("Operational Inspector and mobile drawers satisfy modal, Escape, focus, and RTL/LTR contracts", () => {
  const page = read("app/page.tsx");
  const inspector = read("components/inspector/OperationalInspector.tsx");
  assert.match(inspector, /SYSTEM EVENT STREAM/);
  assert.match(inspector, /Operational Inspector/);
  assert.match(page, /role="dialog"/);
  assert.match(page, /aria-modal="true"/);
  assert.match(page, /e\.key === "Escape"|ev\.key === "Escape"/);
  assert.match(page, /border-s border-border-strong/);
  assert.match(inspector, /closeButtonRef\.current\?\.focus\(\)/);

  const sidebar = read("components/shell/PrimarySidebar.tsx");
  assert.match(sidebar, /Close navigation drawer/);

  const css = read("app/globals.css");
  assert.match(css, /@media \(prefers-reduced-motion: reduce\)/);
  assert.match(css, /:focus-visible\s*\{[\s\S]*outline:\s*2px solid var\(--accent-primary\)/);
});

test("enforced chat components strictly preserve zero Persian-script invariant", () => {
  const persianScript = /[\u0600-\u06FF]/;
  for (const relative of [
    "components/chat/QuickCommands.tsx",
    "components/chat/ChatMessageList.tsx",
    "components/chat/ChatInputBar.tsx",
    "components/chat/ApprovalActionCard.tsx",
  ]) {
    const source = read(relative);
    assert.equal(persianScript.test(source), false, `${relative} contains Persian script`);
  }
});
