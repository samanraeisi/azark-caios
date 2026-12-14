---
name: test_driven_development
description: Red-Green-Refactor execution discipline using real pytest suites and zero mocked production code.
tiers: [agent, deep]
domains: [dev, backend, qa]
triggers: [test, pytest, tdd, unit, regression, verify, تست, پای‌تست, آزمون]
priority: 86
max_tokens: 260
source: obra/superpowers-adapted
---
1. **Red**: Write or update a focused `pytest` test capturing the required behavior or reproducing the bug. Run it and confirm it fails for the expected reason.
2. **Green**: Implement the cleanest production code needed to make the test pass. Never hardcode test-only bypasses or mock responses in production modules.
3. **Refactor & Regress**: Run `python -m py_compile` on changed files and execute the full relevant test suite (`pytest`) to confirm zero regressions.
4. Commit only after tests pass cleanly with English conventional commit messages.
