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

test("System, registry, approval, and telemetry views retain their real safeguards and data handlers", () => {
  const systemHub = read("components/system/SystemPolicyHub.tsx");
  const registry = read("components/dag/SkillsMcpWorkbench.tsx");
  const sentinel = read("components/security/SentinelConsole.tsx");
  const defense = read("components/system/V2DefenseStatusCard.tsx");
  const approvalModal = read("components/security/ApprovalInterceptorModal.tsx");
  const pulse = read("components/telemetry/SystemPulseMonitor.tsx");

  assert.match(systemHub, /<SegmentedControl/);
  assert.match(systemHub, /role="tabpanel"/);
  assert.match(systemHub, /securitySlot/);
  assert.match(systemHub, /modelsSlot/);
  assert.match(defense, /statusCounts/);
  assert.match(defense, /View all seven defense pillars/);

  assert.match(registry, /DataTable<RegisteredMcpServer>/);
  assert.match(registry, /DataTable<McpServerToolsResponse\["tools"\]\[number\]>/);
  assert.match(registry, /DataTable<SkillSummary>/);
  assert.match(registry, /<SearchCommand/);
  assert.match(registry, /matchSkillsPrompt\(/);
  assert.match(registry, /reloadMcpServers\(/);
  assert.match(registry, /reloadSkillsCatalog\(/);
  assert.match(registry, /<SplitButton/);

  assert.match(sentinel, /ExpandableTable<PendingApprovalRequest>/);
  assert.match(sentinel, /ExpandableTable<NetworkAuditEvent>/);
  assert.match(sentinel, /<HoldToConfirm/);
  assert.match(sentinel, /submitApprovalDecision\(\{/);
  assert.match(sentinel, /updateNetworkOverride\(\{ clear_override: true \}\)/);

  assert.match(approvalModal, /request\.risk_level === "HIGH"/);
  assert.match(approvalModal, /expiryInfo\.isExpired/);
  assert.match(approvalModal, /criticalConfirmed/);
  assert.match(approvalModal, /await onDecision\(request\.request_id, decision, reason\)/);
  assert.match(read("components/chat/ApprovalActionCard.tsx"), /buildStepUpPayload/);
  assert.match(read("lib/webauthn.ts"), /Tier 4 · Permanently Denied by PolicyGate/);

  assert.match(pulse, /const cpu = latest\?\.cpu_percent;/);
  assert.match(pulse, /const servicesUp = latest \?/);
  assert.match(pulse, /servicesUp === null/);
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
    "components/command-nav.tsx",
    "components/data-table.tsx",
    "components/search-command.tsx",
  ]) {
    const source = read(relative);
    assert.doesNotMatch(source, /#[0-9a-fA-F]{3,8}/, `${relative} has a hardcoded color`);
    assert.doesNotMatch(source, /\b(?:bg|text|border)-(?:black|zinc-9\d\d|slate-9\d\d)\b/, `${relative} has a hardcoded dark surface`);
    assert.doesNotMatch(source, /\bDemo\b|DEFAULT_(?:CARD|RATES|APPROVALS|SPEND|CATS)|SHIPMENTS|TXNS|Cobalt Treasury/, `${relative} includes demo data`);
  }
});

test("GlobalSpotlight runs real command callbacks through the semantic command navigation list", () => {
  const component = read("components/shell/GlobalSpotlight.tsx");
  const commandNav = read("components/command-nav.tsx");
  assert.match(component, /import \{ CommandNav/);
  assert.match(component, /groups=\{commandGroups\}/);
  assert.match(component, /onRun=\{\(item\) => results\.find\(\(result\) => result\.id === item\.id\)\?\.onSelect\(\)\}/);
  assert.match(component, /onToggleInspector\(\)/);
  assert.match(component, /onReconnectWs\(\)/);
  assert.match(commandNav, /role="listbox"/);
  assert.match(commandNav, /aria-selected=\{isActive\}/);
});

test("DataTable uses real ATLAS experiment summaries without changing the backend contract", () => {
  const atlas = read("components/atlas/AtlasConsole.tsx");
  const table = read("components/data-table.tsx");
  assert.match(atlas, /DataTable<AtlasExperimentSummary>/);
  assert.match(atlas, /data=\{experiments\}/);
  assert.match(atlas, /fetchAtlasExperiments/);
  assert.match(atlas, /setSelectedExpId\(experiment\.experiment_id\)/);
  assert.match(table, /sortValue/);
  assert.match(table, /role="region"/);
  assert.doesNotMatch(atlas, /\/api\/.*(?:new|table|experiment-list)/);
});

test("Offline Sources keeps one source search entry point and real source handlers", () => {
  const explorer = read("components/explorer/ExplorerHub.tsx");
  const sources = read("components/explorer/KnowledgeSourcesConsole.tsx");
  const search = read("components/search-command.tsx");
  assert.doesNotMatch(explorer, /SegmentedControl|role="tablist"/);
  assert.match(sources, /SearchCommand/);
  assert.match(sources, /hotkey=\{false\}/);
  assert.match(sources, /searchNomadVault/);
  assert.match(sources, /\/api\/knowledge\/kiwix\/search/);
  assert.match(sources, /fetchCodebaseGraph/);
  assert.match(sources, /fetchCodebaseSnippet/);
  assert.match(search, /aria-modal="true"/);
  assert.match(search, /prefers-reduced-motion/);
});

test("Intelligence and Memory navigation is flat, localized, and keeps BottomDock to five shortcuts", () => {
  const app = read("app/page.tsx");
  const dock = read("components/shell/BottomDock.tsx");
  const sidebar = read("components/shell/PrimarySidebar.tsx");

  for (const id of ["CODE_SYNAPSE", "MEMORY", "VAULT", "ATLAS", "OFFLINE_SOURCES"]) {
    assert.match(app, new RegExp(`id: "${id}"`));
  }
  for (const phrase of ["Code Synapse", "Memory & Context", "Knowledge Vault", "Atlas Data", "Offline Sources"]) {
    assert.ok(app.includes(phrase), `Missing English workspace label: ${phrase}`);
  }
  assert.match(sidebar, /"INTELLIGENCE"/);
  assert.match(sidebar, /هوش و حافظه/);

  const dockIds = [...dock.matchAll(/^\s+id: "([^"]+)"/gm)].map((match) => match[1]);
  assert.deepEqual(dockIds, ["CHAT", "OVERVIEW", "CODE_SYNAPSE", "TERMINAL", "SECURITY"]);
  assert.doesNotMatch(dock, /id: "(?:MEMORY|VAULT|ATLAS|OFFLINE_SOURCES|DAG|GRAPH)"/);
});

test("Code Synapse auto-loads the 3D neural engine, is not kept alive, and releases GPU/VRAM resources", () => {
  const app = read("app/page.tsx");
  const workspace = read("components/graph/CodeSynapseWorkspace.tsx");
  const neural3d = read("components/graph/NeuralSynapse3DCanvas.tsx");
  const spotlight = read("components/shell/GlobalSpotlight.tsx");

  const synapseBranch = app.indexOf('activeWorkspace === "CODE_SYNAPSE" ? (');
  const transitionBranch = app.indexOf("<DirectionalTabPane activeTab={activeWorkspace}", synapseBranch);
  assert.ok(synapseBranch >= 0);
  assert.ok(transitionBranch > synapseBranch);
  assert.match(app.slice(synapseBranch, transitionBranch), /<CodeSynapseWorkspace\s*\/>/);
  assert.doesNotMatch(app.slice(synapseBranch, transitionBranch), /KeepAliveTabPane/);

  assert.match(workspace, /useState<WorkspaceMode>\("code3d"\)/);
  assert.match(workspace, /useState<EngineState>\("loading"\)/);
  assert.match(workspace, /requestGraph\(\{ mode: "full" \}\)/);
  assert.match(workspace, /new AbortController\(\)/);
  assert.match(workspace, /controller\.abort\(\)/);
  assert.match(workspace, /dynamic\(\s*\(\) => import\("@\/components\/graph\/NeuralSynapse3DCanvas"\),\s*\{\s*ssr: false/);
  assert.match(workspace, /Release GPU/);
  assert.match(workspace, /Fire Forward Pass/);
  assert.match(workspace, /removeEventListener\("azark:ws:live-event"/);
  assert.doesNotMatch(spotlight, /\/api\/codebase\/graph/);

  assert.match(neural3d, /cancelAnimationFrame/);
  assert.match(neural3d, /disposeObjectTree/);
  assert.match(neural3d, /EffectComposer/);
  assert.match(neural3d, /UnrealBloomPass/);
  assert.match(neural3d, /OrbitControls/);
  assert.match(neural3d, /renderer\.dispose\(\)/);
  assert.match(neural3d, /renderer\.forceContextLoss\(\)/);
  assert.match(neural3d, /WEBGL_lose_context/);
});

test("Memory recency and validity filters use returned timestamps and promotion records", () => {
  const memory = read("components/memory/MemoryConsole.tsx");
  assert.match(memory, /updatedAt = Date\.parse\(memory\.updatedAt\)/);
  assert.match(memory, /promotion\.status === "ACTIVE"/);
  assert.match(memory, /promotedPointIds\.has\(memory\.id\)/);
  assert.match(memory, /No supersession metadata returned/);
});

test("toasts use semantic theme tokens and gateway errors are localized without weakening auth", () => {
  const toaster = read("components/ui/AzarkToaster.tsx");
  const dictionary = read("lib/ui/localeDictionary.ts");
  const overview = read("components/overview/OverviewDashboard.tsx");
  const sentinel = read("components/security/SentinelConsole.tsx");
  const defense = read("components/system/V2DefenseStatusCard.tsx");
  assert.match(toaster, /background: "var\(--popover\)"/);
  assert.match(toaster, /color: "var\(--popover-foreground\)"/);
  assert.match(toaster, /border: "1px solid var\(--border-strong\)"/);
  assert.match(toaster, /var\(--az-shadow-menu\)/);
  assert.match(dictionary, /translateGatewayError/);
  assert.match(dictionary, /DRY-RUN/);
  assert.match(overview, /translateGatewayError/);
  assert.match(sentinel, /translateGatewayError/);
  assert.match(sentinel, /translateUiMessage\(label/);
  assert.match(defense, /translateUiMessage\(defenseBadgeLabel/);
  assert.match(read("lib/bff/clientFetch.ts"), /ownerAuthErrorFromResponse/);
});

test("Inspector and THREADS rails do not compete below 1440px", () => {
  const page = read("app/page.tsx");
  const chat = read("components/chat/ChatConsole.tsx");
  assert.match(page, /max-width: 1439px/);
  assert.match(page, /inspectorOpenInCompactLayout/);
  assert.match(chat, /open: inspectorOpenInCompactLayout \? false : current\.open/);
  assert.match(chat, /onCloseOperationalInspector\?\.\(\)/);
});
