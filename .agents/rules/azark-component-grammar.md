---
trigger: glob
globs: "frontend/azark_frontend/**/*.{tsx,ts}"
description: "Canonical 10-pattern UI grammar and anti-clutter rules mapping all AZARK OS APIs to unified primitives."
---

# AZARK OS Canonical 10-Pattern UI Grammar

All ~70 frontend API endpoints MUST map onto these 10 reusable interaction patterns. Never invent one-off bespoke tables, nested tab bars, duplicate floating triggers, or cluttered mid-page detail dumps.

## The 10 Canonical Patterns
1. **Workspace Header & Status Strip:** Single compact top row per workspace showing real status badges (max 3-4 key metrics; show honest unavailable states, zero decorative filler).
2. **Global Command Palette (`Ctrl+K`):** `components/command-nav.tsx` inside `GlobalSpotlight.tsx` is the single global shortcut entry point.
3. **Domain Search & Filter Bar:** `components/search-command.tsx` for `/api/memory/query`, `kiwix/search`, `nomad/search`, `skills/match`, and `codebase/snippet`.
4. **Mode & Sub-Tab Switcher:** `components/segmented-control.tsx` (max 4 options, never nested tab rows).
5. **Flat Operational Table:** `components/data-table.tsx` for structured lists (`atlas/*`, `distillation/traces`, `eval/history`, `operator/tasks`, `skills`, `mcp/servers`) — max 5 visible columns; push secondary details to progressive disclosure or `OperationalInspector`.
6. **Expandable Row Table:** `components/expandable-table.tsx` for records with bodies/diffs/metadata (`vault/*`, `memory`, `playbooks`, `autonomous/artifacts`, `audit`) — single-line summary collapsed by default.
7. **Multi-Step Execution Timeline:** `components/process-timeline.tsx` for staged runs (`autonomous/runs/*`, `redesign/runs/*`, `distillation/training/*`, `operator/scenarios`) — compact vertical timeline with completed steps de-emphasized.
8. **Standard & High-Risk Actions:** `components/split-button.tsx` for primary + secondary actions, and `components/hold-to-confirm.tsx` exclusively for destructive/high-risk mutations (`permissions/*`, `approve`, `promote`, `rollback`, `apply`, `network/override`, `kill-switch`).
9. **Contextual Right Inspector:** `components/inspector/OperationalInspector` for selected-item provenance and live EventBus stream (quiet/collapsed by default when nothing is selected).
10. **Dedicated Non-Tabular Canvases:** `Chat` (`components/chat/*`), `XYFlow` (`dag` / `codebase/graph`), and `Xterm` (`ShellWorkbench`) only.

## Anti-Clutter Invariants
- **Progressive Disclosure:** Keep raw JSON, long logs, and advanced controls hidden until a row is expanded or inspected.
- **Zero Duplication:** Every action has one home; never repeat the same button across Sidebar, Toolbar, BottomDock, and floating pills.
- **Strict Boundaries:** Preserve all real BFF contracts, AZARK Jade Light/Dark parity, RTL logical properties, zero-Persian Chat invariants, and English-only code comments.
