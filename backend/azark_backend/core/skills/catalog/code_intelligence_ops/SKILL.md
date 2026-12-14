---
name: code_intelligence_ops
description: Explore codebases symbol-first with read-only graph, AST, and documentation tools.
tiers: [deep, agent]
domains: [dev, code, mcp]
triggers: [symbol, ast, codebase, references, refactor, docs, serena, context7, کدبیس, نماد, مستندات, ریفکتور]
priority: 88
max_tokens: 260
source: azark-native
---
1. Start with `codebase_memory_ro` to orient in the graph, then use `serena_ro` for symbol definitions and references, `ast_grep_ro` for structural patterns, and `context7_ro` for current library documentation.
2. Query the smallest relevant symbols, callers, and references before opening whole files; follow the call path only as far as the change requires.
3. Treat these code-intelligence servers as read-only: never invoke write, edit, or other mutating actions through them.
4. Before proposing a library API change, confirm the project's exact dependency version and retrieve matching documentation through `context7_ro`. Distinguish observed code from inferred behavior.
