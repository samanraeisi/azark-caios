---
name: playbook_self_repair
description: Playbook plus Toolbox methodology for binding recurring workflows to versioned playbooks, running the built-in self-review checklist, and proposing owner-approved rule patches instead of ad-hoc fixes.
tiers: [agent, deep]
domains: [general, dev, ops, qa, memory]
triggers: [playbook, toolbox, workflow, self-review, checklist, handoff, recurring, rule, patch, repair, playbook, جعبهابزار, چک‌لیست, بازبینی, گردش‌کار, قاعده, تکرار]
priority: 91
max_tokens: 280
source: azark-native
---
Treat every recurring workflow as a maintained product, not a one-off chat fix:

1. **Bind to a Versioned Playbook**: Give each recurring workflow a stable playbook ID and version. Record the trigger conditions, required inputs, ordered steps, verification command, and rollback path in the playbook itself.
2. **Maintain the Toolbox**: Link reusable scripts, templates, and reference files in the toolbox instead of re-pasting code into chat. Keep asset paths stable so later runs can reuse them verbatim.
3. **Run the Self-Review Checklist**: Before handoff, run the built-in checklist: fresh verification output, exact file paths, no secret leakage, unchanged scope, clean lint/typecheck, and an explicit rollback path.
4. **Repair by Rule Patch**: When the same mistake recurs, do not patch the chat transcript. Propose a versioned playbook rule patch with the observed failure, the new rule, and evidence, then require explicit owner approval under AZK-R15 before the patch becomes active.
5. **Preserve Evidence**: Attach the failing trace, the verification result, and the applied rule version to the playbook so future agents can audit why the rule exists.
