---
name: frontend-logic-separation
description: Extract frontend business logic and state behind typed hooks before presentation changes.
tiers: [agent, deep]
domains: [frontend, redesign]
triggers: [extract custom hooks, separate frontend logic, lock props contract]
priority: 76
max_tokens: 800
source: azark-redesign
phase: logic_isolation
conflict_group: ""
---

# Frontend Logic Separation

Before changing JSX or CSS, trace data ownership and move API calls, React
Query, domain state, transformations, and side effects into focused custom
hooks or services. Keep rendering components declarative and preserve the
existing loading, empty, error, retry, and authorization behavior.

Write down public component props and hook return contracts before extraction.
Add or update unit/contract tests that lock those interfaces and exercise state
transitions. Run those tests before presentation work. Reject any JSX rewrite
that changes a locked contract without an explicit scope change and replacement
tests.

Do not duplicate queries, leak server credentials to the client, turn failures
into success-shaped defaults, or move business rules into event handlers.
Preserve the chat zero-Persian invariant and RTL/LTR data semantics.
