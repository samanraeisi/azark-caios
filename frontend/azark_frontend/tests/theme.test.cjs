/* eslint-disable @typescript-eslint/no-require-imports -- CommonJS supports the Node TypeScript test loader. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const Module = require("node:module");
const path = require("node:path");
const { test } = require("node:test");
const ts = require("typescript");

const projectRoot = path.resolve(__dirname, "..");
const originalResolveFilename = Module._resolveFilename;
Module._resolveFilename = function (request, parent, isMain, options) {
  const resolvedRequest = request.startsWith("@/") ? path.join(projectRoot, request.slice(2)) : request;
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

function makeWindow({ theme, systemDark } = {}) {
  const stored = theme === undefined ? null : theme;
  return {
    localStorage: {
      getItem: () => stored,
      setItem: () => {},
    },
    matchMedia: () => ({ matches: Boolean(systemDark) }),
  };
}

test("theme lib defaults to system when nothing is persisted", () => {
  global.window = makeWindow({ theme: null, systemDark: false });
  delete require.cache[require.resolve("@/lib/theme.ts")];
  const { readStoredTheme, resolveTheme, isSystemDark } = require("@/lib/theme.ts");
  assert.equal(readStoredTheme(), "system");
  assert.equal(isSystemDark(), false);
  assert.equal(resolveTheme("system"), "light");
  assert.equal(resolveTheme("light"), "light");
  assert.equal(resolveTheme("dark"), "dark");
});

test("theme lib honors persisted light/dark/system preference", () => {
  for (const [mode, expected] of [["light", "light"], ["dark", "dark"], ["system", "light"]]) {
    global.window = makeWindow({ theme: mode, systemDark: false });
    delete require.cache[require.resolve("@/lib/theme.ts")];
    const { readStoredTheme, resolveTheme } = require("@/lib/theme.ts");
    assert.equal(readStoredTheme(), mode);
    assert.equal(resolveTheme(mode), expected);
  }
});

test("theme bootstrap script applies resolved theme and records both modes", () => {
  global.window = makeWindow({ theme: "dark", systemDark: false });
  delete require.cache[require.resolve("@/lib/theme.ts")];
  const { themeBootstrapScript } = require("@/lib/theme.ts");
  const script = themeBootstrapScript();
  assert.ok(typeof script === "string" && script.length > 0);
  assert.match(script, /azark_ui_theme/);
  assert.match(script, /prefers-color-scheme: dark/);
  assert.match(script, /classList.toggle\("dark",/);
  assert.match(script, /colorScheme/);
  assert.match(script, /data-azark-theme/);
  assert.match(script, /data-azark-theme-resolved/);
});
