export type ThemeMode = "light" | "dark" | "system";
export type ResolvedTheme = "dark" | "light";

export const THEME_STORAGE_KEY = "azark_ui_theme";

/** Reads the persisted theme preference from localStorage (client only). */
export function readStoredTheme(): ThemeMode {
  if (typeof window === "undefined") return "system";
  try {
    const value = window.localStorage.getItem(THEME_STORAGE_KEY);
    if (value === "light" || value === "dark" || value === "system") return value;
  } catch {
    // Ignore storage restrictions (private mode, etc.)
  }
  return "system";
}

/** Resolves the current OS color-scheme preference. */
export function isSystemDark(): boolean {
  if (typeof window === "undefined") return false;
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}

/** Resolves a stored theme mode to a concrete dark/light theme. */
export function resolveTheme(mode: ThemeMode): ResolvedTheme {
  if (mode === "system") return isSystemDark() ? "dark" : "light";
  return mode;
}

/** Applies a resolved theme to the document element (.dark class + color-scheme). */
export function applyResolvedTheme(resolved: ResolvedTheme): void {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  root.classList.toggle("dark", resolved === "dark");
  root.style.colorScheme = resolved;
}

/**
 * Self-executing bootstrap script that runs before React hydration.
 * Reads the persisted theme (independent of azark_ui_locale) and applies the
 * resolved theme to <html> immediately so there is no theme flash and no
 * hydration mismatch with the ThemeProvider's initial render.
 */
export function themeBootstrapScript(): string {
  return `
    (() => {
      const STORAGE_KEY = "azark_ui_theme";
      let mode = "system";
      try {
        const value = localStorage.getItem(STORAGE_KEY);
        if (value === "light" || value === "dark" || value === "system") mode = value;
      } catch {
        // Ignore storage restrictions
      }
      const resolved =
        mode === "system"
          ? window.matchMedia("(prefers-color-scheme: dark)").matches
            ? "dark"
            : "light"
          : mode;
      const root = document.documentElement;
      root.classList.toggle("dark", resolved === "dark");
      root.style.colorScheme = resolved;
      root.setAttribute("data-azark-theme", mode);
      root.setAttribute("data-azark-theme-resolved", resolved);
    })();
  `;
}
