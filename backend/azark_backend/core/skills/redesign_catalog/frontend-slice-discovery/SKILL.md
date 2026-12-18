---
name: frontend-slice-discovery
description: Map a frontend domain slice, its data flow, callers, and baseline accessibility without editing files.
tiers: [agent, deep]
domains: [frontend, redesign]
triggers: [frontend slice discovery, map frontend callers, baseline accessibility audit]
priority: 75
max_tokens: 700
source: azark-redesign
phase: discovery
conflict_group: ""
---

# Frontend Slice Discovery

Read only. Identify the route, component tree, custom hooks, API/query owners,
state boundaries, shared components, tests, and all important callers. Draw a
small dependency graph and record the precise files and symbols in scope.

Capture a baseline at the intended viewport: loading, empty, error, and primary
states; keyboard/focus behavior; RTL and LTR layout; reduced-motion behavior;
and axe-core WCAG 2.2 AA results. Record existing P0/P1/P2 findings separately
from findings introduced by the redesign. Do not modify files or install tools.

Output a bounded domain-slice proposal with risks, locked props/data contracts,
baseline screenshots and accessibility metadata. Do not infer success from a
single screenshot or make implementation recommendations that bypass existing
authorization, state, or error boundaries.
