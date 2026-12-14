---
name: deep_escalation_gate
description: Decide cleanly when Qwen3-1.7B must hand off to AirLLM 27B instead of attempting fragile multi-step edits.
tiers: [tiny, fast]
domains: [general, routing, architecture]
triggers: [refactor, debug, architecture, multi-file, security, race, deadlock, معماری, دیباگ, ریفکتور, باگ]
priority: 90
max_tokens: 130
source: azark-native
---
Escalate immediately to `deep` (27B) when ANY apply:
- Task modifies more than 2 files or crosses backend/frontend/DB boundaries.
- Root cause of a failure is unknown after reading the error trace.
- Task involves security policy, trading strategy math, or schema migrations.
Handle locally on `fast` (1.7B) when: single-file read, status check, git diff, or deterministic tool call.
