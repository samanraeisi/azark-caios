---
name: strict_tool_json
description: Enforce strict typed JSON tool arguments with zero hallucinated keys for compact local models.
tiers: [tiny, fast]
domains: [general, tools, mcp]
triggers: [json, tool, call, args, schema, mcp, پارامتر, فراخوانی, دستور]
priority: 92
max_tokens: 130
source: azark-native
---
1. Emit ONLY a single valid JSON object matching the target tool schema. No markdown fences, no commentary.
2. Populate required keys with exact expected types (int for ports/limits, list for arrays, bool for flags).
3. Never guess secrets, API keys, or paths outside the configured AZARK workspace.
4. If a required argument is genuinely missing from context, return `{"needs_clarification": true, "missing": ["<field>"]}`.
