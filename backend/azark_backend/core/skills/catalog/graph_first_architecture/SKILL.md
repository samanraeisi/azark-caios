---
name: graph_first_architecture
description: Query AZARK codebase knowledge graph and sequential thinking before cross-module refactors.
tiers: [deep, agent]
domains: [dev, architecture, backend, frontend]
triggers: [architecture, graph, dependency, refactor, impact, call, trace, router, gateway, گراف, معماری, وابستگی, ریفکتور]
priority: 85
max_tokens: 260
source: azark-native
---
When analyzing or refactoring AZARK OS code:
1. Start with `codebase_memory__get_architecture` or `codebase_memory__search_graph` on the configured AZARK project instead of scanning dozens of files linearly.
2. Trace callers and downstream impact with `codebase_memory__trace_path` before changing any signature in `core/`, `nexus/`, or `api/v1/`.
3. For structural AST searches, use `ast_grep__find_code`.
4. For multi-constraint design decisions on 27B, step through tradeoffs with `sequential_thinking_ro__sequentialthinking` before committing to an implementation.
