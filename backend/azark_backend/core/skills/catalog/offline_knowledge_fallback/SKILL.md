---
name: offline_knowledge_fallback
description: Offline-first documentation and code lookup strategy when internet or cloud MCPs are unavailable.
tiers: [tiny, fast, deep, agent]
domains: [general, dev, memory, docs]
triggers: [offline, docs, kiwix, devdocs, context7, github, reference, syntax, api, آفلاین, مستندات, اینترنت, قطع]
priority: 93
max_tokens: 240
source: azark-native
---
When internet access is down or remote MCPs (`context7_ro`, `github_ro`) time out:
1. Never retry remote lookups in a loop. Immediately fall back to local offline sources.
2. Query local Kiwix/DevDocs ZIM vault (`data/kiwix_zim`: Python, FastAPI, Next.js, React, TypeScript, Docker, PostgreSQL, Redis, Git, Bash, NumPy, PyTorch, and Persian/English Wikipedia) via AZARK memory/nomad tools.
3. Inspect local repository symbols and call chains using `codebase_memory_ro` and `ast_grep_ro`.
4. Use `qdrant_rw` and `filesystem_rw` to ground answers strictly in verified local artifacts.
