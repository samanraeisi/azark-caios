---
name: superpowers_code_review
description: Two-stage review protocol for spec compliance, security invariants, and production-grade code quality before owner approval.
tiers: [agent, deep]
domains: [dev, qa, security, ops]
triggers: [review, code review, pr, diff, audit, compliance, بررسی, بازبینی]
priority: 94
max_tokens: 320
source: obra/superpowers-adapted
---
Run a two-stage review before recording an artifact for owner approval:
1. **Spec Compliance (Stage 1)**: Compare the diff against the requested behavior. Confirm required files changed, no out-of-scope edits, and acceptance criteria are met with fresh evidence.
2. **Quality & Security (Stage 2)**: Check correctness, regressions, error handling, and AZARK security invariants (AZK-R01..R22) where applicable. Reject secret leaks, unsafe egress/auth bypasses, and unbounded risky actions.
3. **Test Integrity**: Require real, zero-mock tests for changed behavior. Flag `jest.mock`/`vi.mock`/`sinon`/fake stubs and missing verification commands.
4. **Code Hygiene**: Enforce English-only comments/docstrings, clear naming, minimal duplication, and no dead code or speculative abstractions.
5. **Report**: List findings by severity with file references; state pass/blocker status and exact verification commands run.
