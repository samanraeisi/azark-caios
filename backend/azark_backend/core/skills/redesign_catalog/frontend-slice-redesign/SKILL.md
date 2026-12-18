---
name: frontend-slice-redesign
description: Redesign one frontend domain slice using governed OKLCH tokens, RTL parity, and locked contracts.
tiers: [agent, deep]
domains: [frontend, redesign]
triggers: [redesign frontend slice, apply design tokens, implement visual redesign]
priority: 78
max_tokens: 900
source: azark-redesign
phase: implementation
conflict_group: ui-styling-primary
---

# Frontend Slice Redesign

Implement one domain slice at a time after logic and props contracts are locked.
Use repository-root `DESIGN.md`, semantic OKLCH tokens, Tailwind v4 `@theme`,
and update `extendTailwindMerge` when custom font-size utilities are added.
Use logical CSS properties and verify equivalent hierarchy in RTL and LTR.

Preserve public props, hook contracts, authorization, loading/error states,
keyboard behavior, visible focus, reduced motion, and the zero-Persian chat
invariant. Keep a single-writer trace: no parallel edits to the same slice.
Use focused component tests and do not add a competing styling framework.

Select one library per need from `references/ui-component-catalog.md`. Never
mix competing motion or chart stacks in one slice. Prefer existing project
components and native accessible patterns; add a library only when the slice
has a concrete need that the current stack cannot meet.
