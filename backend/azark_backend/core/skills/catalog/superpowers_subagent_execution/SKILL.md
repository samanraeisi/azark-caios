---
name: superpowers_subagent_execution
description: Breaks shift goals into atomic sub-tasks with isolated checkpoints, fresh context, and strict test gates.
tiers: [agent, deep]
domains: [general, dev, ops, qa]
triggers: [subagent, delegate, split task, execute plan, checkpoint, زیروظیفه, اجرا, گام]
priority: 91
max_tokens: 300
source: obra/superpowers-adapted
---
Execute complex work as controlled atomic sub-tasks:
1. **Decompose**: Split the shift goal into 2-6 independent, verifiable sub-tasks. Each sub-task has one owner scope, target files, and a done condition.
2. **Fresh Context**: Give each sub-task only the minimum context and artifacts it needs; do not carry stale assumptions across tasks.
3. **Checkpoint & Gate**: After each sub-task, run the required tests/lint/typecheck for the touched scope. Do not start the next sub-task until the gate passes.
4. **Isolation**: Keep patches non-overlapping when possible; avoid concurrent edits to the same file/contract. Record handoff notes (files changed, commands, results).
5. **Escalation**: On failure, stop, capture evidence, and route a focused fix sub-task instead of expanding scope.
