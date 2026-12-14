---
name: surgical_patch_discipline
description: Enforces minimal surgical diffs, English-only code artifacts, no-mock test integrity, and immediate post-edit verification.
tiers: [agent, deep, fast]
domains: [dev, ops, qa, general]
triggers: [patch, fix, refactor, edit, bug, lint, typecheck, test, تغییر, اصلاح, باگ]
priority: 96
max_tokens: 260
source: azark-core
---
1. Prefer minimal, reversible search/replace patches over rewrites; touch only files required by the task and preserve unrelated behavior.
2. Write all inline comments, block comments, and docstrings in professional English only. Do not add non-English code comments.
3. Never use mocks, fakes, stubs, or monkeypatch shortcuts in tests (`jest.mock`, `vi.mock`, `sinon`, fake doubles). Tests must exercise real code paths.
4. After each edit batch, run the narrowest relevant verification first, then required lint/typecheck/tests. Do not claim completion without fresh command output.
5. If verification fails, fix the root cause in the same scope and re-run until passing or report the exact blocking error with evidence.
