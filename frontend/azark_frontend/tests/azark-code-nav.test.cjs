/* eslint-disable @typescript-eslint/no-require-imports -- source-contract tests read files as text. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");

const projectRoot = path.resolve(__dirname, "..");
const read = (relative) => fs.readFileSync(path.join(projectRoot, relative), "utf8");

test("AZARK Code is a primary dock button with icon and Ctrl+` hint", () => {
  const dock = read("components/shell/BottomDock.tsx");
  assert.match(dock, /AZARK Code/);
  assert.match(dock, /onToggleAzarkCode/);
  assert.match(dock, /aria-pressed/);
  assert.match(dock, /Ctrl\+`/);
  assert.match(dock, /Terminal/);
  // The Row-2 top-nav dock was removed: AZARK Code no longer lives in TopNavBar.
  const topNav = read("components/shell/TopNavBar.tsx");
  assert.doesNotMatch(topNav, /AZARK Code/);
  assert.doesNotMatch(topNav, /onToggleAzarkCode/);
  assert.doesNotMatch(topNav, /azarkCodeOpen/);
  assert.doesNotMatch(topNav, /Workspace applications/);
});

test("page wires the AZARK Code drawer toggle and keeps Ctrl+`", () => {
  const page = read("app/page.tsx");
  assert.match(page, /onToggleAzarkCode=\{\(\) => setIsShellDrawerOpen/);
  assert.match(page, /ev\.key === "`"/, "Ctrl+` shortcut must be preserved");
  assert.match(page, /Loading AZARK Code\.\.\./);
  assert.match(page, /<span className="font-semibold">AZARK Code<\/span>/);
  // The toggle is rendered from BottomDock, not a top-nav prop.
  const dock = read("components/shell/BottomDock.tsx");
  assert.match(dock, /onToggleAzarkCode/);
  assert.match(page, /onToggleAzarkCode=\{\(\) => setIsShellDrawerOpen\(\(prev\) => !prev\)\}/);
});

test("visible Shell PTY / PTY Shell labels are renamed to AZARK Code", () => {
  const files = [
    "app/page.tsx",
    "components/shell/TopNavBar.tsx",
    "components/shell/ShellWorkbench.tsx",
    "components/shell/GlobalSpotlight.tsx",
    "components/overview/OverviewDashboard.tsx",
  ];
  for (const relative of files) {
    const source = read(relative);
    assert.doesNotMatch(source, /Shell PTY/, relative);
    assert.doesNotMatch(source, /PTY Shell/, relative);
    assert.doesNotMatch(source, /OpenCode/, relative);
  }

  const page = read("app/page.tsx");
  assert.doesNotMatch(page, /Toggle PTY Shell Drawer/);
  assert.doesNotMatch(page, /AZARK PTY Shell Drawer/);
  assert.doesNotMatch(page, /AZARK OS · PTY Shell Drawer/);
  assert.match(page, /Toggle AZARK Code terminal/);
  assert.match(page, /aria-label="AZARK Code"/);

  const shell = read("components/shell/ShellWorkbench.tsx");
  assert.match(shell, /AZARK Code \(Standby\)/);
  assert.match(shell, /Start AZARK Code/);
  assert.match(shell, /AZARK Code terminal WebSocket/);

  const overview = read("components/overview/OverviewDashboard.tsx");
  assert.match(overview, /<span>AZARK Code<\/span>/);

  const spotlight = read("components/shell/GlobalSpotlight.tsx");
  assert.match(spotlight, /Open AZARK Code/);
  assert.match(spotlight, /onToggleAzarkCode/);
});

test("AZARK Code keeps the existing shell API routes and drawer component", () => {
  const page = read("app/page.tsx");
  assert.match(page, /import\("@\/components\/shell\/ShellWorkbench"\)/);

  const shellApi = read("services/shellApi.ts");
  for (const route of [
    "/api/shell/status",
    "/api/shell/sessions",
    "/api/shell/handshake",
  ]) {
    assert.ok(shellApi.includes(route), `shell API route preserved: ${route}`);
  }
});

test("chat components keep zero Persian-script strings in the input bar", () => {
  const persianScript = /[\u0600-\u06FF]/;
  for (const relative of [
    "components/chat/QuickCommands.tsx",
    "components/chat/ChatMessageList.tsx",
    "components/chat/ChatInputBar.tsx",
  ]) {
    const source = read(relative);
    assert.equal(persianScript.test(source), false, `${relative} still contains Persian script`);
  }
  // The new session-expired copy in ChatConsole is English-only via the shared constant.
  const chatConsole = read("components/chat/ChatConsole.tsx");
  assert.match(chatConsole, /SESSION_EXPIRED_NOTICE_EN/);
  assert.doesNotMatch(chatConsole, /Your prompt was saved[^\n]*[\u0600-\u06FF]/);
});

test("no hardcoded local home paths in the touched UX files", () => {
  for (const relative of [
    "app/page.tsx",
    "components/shell/TopNavBar.tsx",
    "components/shell/ShellWorkbench.tsx",
    "components/shell/GlobalSpotlight.tsx",
    "components/chat/ChatConsole.tsx",
    "components/chat/ChatInputBar.tsx",
    "components/auth/OwnerLoginGate.tsx",
    "lib/bff/authExpired.ts",
    "lib/bff/clientFetch.ts",
  ]) {
    assert.doesNotMatch(read(relative), /\/home\/azarksama/, relative);
  }
});
