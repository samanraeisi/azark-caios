---
name: azark-visual-qa
description: "Performs live browser visual, responsive, theme-parity (Light/Dark/System), RTL/LTR, console/hydration, and WCAG 2.2 AA Axe accessibility audits against a local AZARK OS frontend preview server. Do NOT use for unit-only backend tests or modifying BFF security policies."
---

# AZARK Visual & Accessibility QA

## Purpose
Executes live browser verification across desktop, tablet, and mobile viewports using Antigravity's browser capabilities and `@axe-core/playwright` to catch visual regressions, Zebra Theme leaks, horizontal overflow, hydration errors, and accessibility failures before merge.

## Local Preview Launch (Safe Isolated Port)
When no preview server is running, start an isolated webpack dev server on port `3002` (avoiding `:3000` production and `:3001` redesign preview collisions) without editing `.env.local` or BFF code:

    cd frontend/azark_frontend
    AZARK_ALLOWED_ORIGINS="http://localhost:3002,http://127.0.0.1:3002" \
    AZARK_OWNER_AUTH_FILE="$HOME/.local/share/azark/owner_auth.json" \
    AZARK_BFF_SESSION_REVOCATION_DIR="$HOME/.local/share/azark/bff_sessions" \
      npx next dev --webpack -H 127.0.0.1 -p 3002

Wait until `http://127.0.0.1:3002` responds, and stop the server cleanly when the audit finishes.

## Audit Matrix
Inspect every combination systematically:

1. **Themes:** `Light`, `Dark`, and `System` — verify reload persistence, zero theme flash, zero hydration warnings in browser console, and zero hardcoded dark cards floating on light backgrounds ("Zebra Theme").
2. **Locales & Direction:** English (`EN` / `dir="ltr"`) and Persian (`FA` / `dir="rtl"`) — verify Sidebar, Topbar, Inspector, and directional icons mirror properly while Chat remains zero-Persian.
3. **Viewports (Zero Horizontal Overflow):**
   - `1440x900` (Wide desktop: Sidebar + Workspace + optional resizable Inspector + floating BottomDock)
   - `1024x768` (Compact desktop)
   - `768x1024` (Tablet: Drawer fallback)
   - `390x844` and `360x800` (Mobile: compact full-width BottomDock with safe-area padding, no overlap with Chat composer or terminal controls)
4. **Interactive Controls & Keyboard Flow:**
   - Sidebar collapse/expand and mobile Drawer Escape + close button
   - `GlobalSpotlight` (`Ctrl+K`)
   - `AZARK Code` Terminal Drawer (`Ctrl+` backtick and BottomDock toggle)
   - Inspector toggle and resize handle
   - Tab key traversal and visible unclipped `:focus-visible` rings
5. **Automated Accessibility Scan (`@axe-core/playwright`):**
   - Run an Axe WCAG 2.2 AA check (color-contrast, landmarks, labels, dialog semantics) against the live preview URL in both Light and Dark themes.
   - Classify all findings by severity: **P0** (broken layout/auth/contrast fail/unusable control), **P1** (major visual mismatch/overflow/missing focus), **P2** (minor spacing/polish).

## Output Format
Report strictly evidence-backed results:
- Audited URL, branch, and HEAD SHA
- Console errors & hydration warning count
- Viewport overflow check table (`1440`, `1024`, `768`, `390`, `360`)
- Axe violation summary (grouped by impact and rule ID)
- Prioritized P0/P1/P2 findings with exact component file paths and remediation steps
