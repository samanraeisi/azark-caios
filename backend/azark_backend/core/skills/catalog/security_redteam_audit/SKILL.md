---
name: security_redteam_audit
description: Adversarially audit MCP policy boundaries, grants, secret handling, and fail-closed configuration.
tiers: [deep, agent]
domains: [security, mcp, audit]
triggers: [audit, redteam, vulnerability, injection, bypass, replay, hardening, ممیزی, آسیب‌پذیری, تزریق, امنیت]
priority: 95
max_tokens: 300
source: azark-native
---
1. Trace each MCP tool from declared allowlist through dispatch and `PolicyGate`; verify read-only and mutating boundaries, prompt-injection isolation, and secret redaction.
2. Test negative cases explicitly: missing grant, invalid grant, replayed single-use grant, excluded tool even with a valid grant, and unresolved environment placeholder. Each must fail closed without side effects.
3. Check environment expansion and error paths for fail-closed behavior; never log, print, or echo credentials from `.env` or tool arguments.
4. Treat any wildcard (`*`) allowlist as a P0 blocker. Report the affected boundary, evidence, and smallest safe remediation; do not bypass `PolicyGate` to demonstrate impact.
