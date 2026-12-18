---
name: frontend-visual-wcag-audit
description: Verify a frontend redesign deterministically with type checks, axe-core, layout boxes, and bounded visual critique.
tiers: [agent, deep]
domains: [frontend, redesign, accessibility]
triggers: [frontend accessibility audit, visual wcag audit, axe playwright]
priority: 77
max_tokens: 850
source: azark-redesign
phase: audit
conflict_group: ""
---

# Frontend Visual and WCAG Audit

Run a deterministic loop capped at three iterations:

1. Run `tsc`/`npm run typecheck` and the focused unit/contract tests.
2. Run Playwright with `@axe-core/playwright` against WCAG 2.2 AA. Fail on
   violations; inspect keyboard order, focus, RTL/LTR parity, and responsive
   layouts at the target viewport.
3. Capture Playwright accessibility boxes and before/after screenshots with
   viewport and browser metadata.
4. Request one bounded VLM critique, classify findings P0/P1/P2, and apply a
   focused fix. Never let a critique trigger unbounded autonomous edits.

Stop and fail closed on a type/contract regression, any unresolved axe
violation, repeated critique signature, or the third unsuccessful iteration.
P0/P1 findings always block HITL readiness. Report P2 findings explicitly;
never claim an audit passed if tools failed or could not run.
