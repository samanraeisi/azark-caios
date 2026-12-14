---
name: verification_before_completion
description: Iron Law prohibiting completion claims without fresh passing execution evidence.
tiers: [agent, deep]
domains: [general, dev, ops, qa]
triggers: [done, complete, fixed, ready, deploy, restart, verify, تمام, کامل, آماده, ریستارت, چک]
priority: 94
max_tokens: 240
source: obra/superpowers-adapted
---
IRON LAW: Never claim a task is fixed, running, or complete without fresh verification output from the current change.
1. Identify the exact verification command (`pytest`, `curl` against live `127.0.0.1:8000`, `git status`, or service health probe).
2. Run it AFTER the final edit — never rely on earlier pre-edit results.
3. Inspect exit code AND response payload (`isError: false`, HTTP 200, expected tool count or row data).
4. Report exact observed numbers and any remaining gaps candidly.
