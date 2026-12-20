---
name: azark-blueprint-integrator
description: "Integrates visual and interaction blueprints from _design_reference/ (e.g., Google AI Studio exports) into frontend/azark_frontend while preserving AZARK OS Next.js 16 architecture, real BFF/state wiring, theme parity, and security invariants. Do NOT use for backend Python changes, BFF security modifications, or direct git merges to main."
---

# AZARK Blueprint Integrator

## Purpose
Guides controlled, phased integration of visual prototypes placed in `_design_reference/` into `frontend/azark_frontend` without copying raw SPA code, mock data, or breaking existing domain hooks.

## Non-Negotiable Constraints
- Treat `_design_reference/` strictly as a **read-only visual blueprint**. Never copy mock SPA files, fabricated KPI numbers, invented model names, or placeholder routes into `frontend/azark_frontend/`.
- Never edit `main` directly; verify execution is on a dedicated feature branch or isolated worktree.
- Never touch backend code, `lib/bff/`, `app/api/`, PolicyGate, or `.env*` files.
- Keep all comments and docstrings in English.

## Workflow

### Step 1: Preflight & Caller Audit
1. Confirm active Git branch is NOT `main` (`git status -sb`, `git log -n 2 --oneline`).
2. Inspect target blueprint files under `_design_reference/` to extract layout geometry, spacing scale, typography hierarchy, token mappings, and micro-interactions.
3. Inspect existing target components, props contracts, callers, state hooks, and tests in `frontend/azark_frontend/`.
4. Check `frontend/azark_frontend/AGENTS.md` and relevant Next.js 16.2.10 docs in `frontend/azark_frontend/node_modules/next/dist/docs/`.
5. Run baseline checks from `frontend/azark_frontend`: `npm run typecheck` and `npm test`.

### Step 2: Token & Architecture Integration
1. Reconcile any new semantic tokens in `frontend/azark_frontend/app/globals.css` and root `DESIGN.md` for BOTH `:root` (Light) and `.dark` (Dark).
2. Migrate or refine the target React components in place—preserving all real data fetchers (`bffFetch`), WebSocket listeners, KeepAlive behavior, keyboard shortcuts, and approval flows.
3. Ensure every interactive element uses logical CSS properties for RTL/LTR, accessible labels (`aria-label`/`aria-pressed`), visible `:focus-visible` outlines, and `prefers-reduced-motion` support.
4. Keep Chat components free of Persian script.

### Step 3: Verification & Review Packet
1. Add or update focused unit/contract tests in `frontend/azark_frontend/tests/*.test.cjs`.
2. Run full frontend verification from `frontend/azark_frontend`: `npm test`, `npm run typecheck`, `npm run lint` (report pre-existing vs new issues separately), and `npm run build`.
3. Check `git status --porcelain` to verify zero unintended edits outside `DESIGN.md` and `frontend/azark_frontend/`.
4. Stop and present a concise review packet (branch, SHA, changed files, raw verification outputs, known limitations). Do NOT commit or merge to `main` unless explicitly requested.
