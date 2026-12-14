---
name: writing_plans
description: Superpowers-style atomic implementation planning before writing or modifying code.
tiers: [deep, agent]
domains: [general, dev, architecture]
triggers: [plan, design, implement, feature, build, roadmap, برنامه, طراحی, پیاده‌سازی, ساخت]
priority: 88
max_tokens: 280
source: obra/superpowers-adapted
---
Before modifying any file, produce a concise atomic plan:
1. **Scope & Ground Truth**: Inspect existing symbols/files first; state exact file paths and functions to touch.
2. **Atomic Steps**: Break work into 3-6 verifiable steps. Each step names: target file(s), exact behavioral change, and verification command.
3. **Failure Modes & Rollback**: Identify what existing tests or API contracts could regress and keep changes backward-compatible.
4. **No Speculative Abstraction**: Solve the concrete requirement cleanly without inventing unused wrappers or mock layers.
