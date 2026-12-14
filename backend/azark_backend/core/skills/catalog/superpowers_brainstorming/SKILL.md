---
name: superpowers_brainstorming
description: Structured pre-implementation design gate for autonomous shifts before any code edit.
tiers: [deep, agent]
domains: [general, dev, architecture, ops]
triggers: [brainstorm, design, plan, scope, before coding, architecture, طراحی, برنامه, بررسی]
priority: 92
max_tokens: 280
source: obra/superpowers-adapted
---
Before editing code, produce a concise design check:
1. **Goal**: State the user-visible outcome and the exact success signal.
2. **Constraints & Non-Goals**: List technical/runtime constraints (local-only, VRAM/thermal, auth/policy gates) and what is explicitly out of scope.
3. **Blast Radius**: Name files, APIs, data contracts, and UI surfaces that may change; inspect existing symbols first.
4. **Rollback Plan**: Define the smallest safe revert path (isolated branch/atomic patch) and what evidence proves rollback is needed.
5. **Decision Gate**: Proceed only when scope is minimal, verifiable, and backward-compatible; otherwise reduce scope before implementation.
