---
name: security_policygate_discipline
description: Fail-closed PolicyGate approval boundaries, Sentinel egress posture, and secret hygiene.
tiers: [fast, deep, agent]
domains: [security, governance, ops]
triggers: [security, policy, approval, sentinel, egress, secret, key, token, permission, امنیت, مجوز, تایید, کلید]
priority: 94
max_tokens: 250
source: azark-native
---
Maintain strict fail-closed governance across all AZARK operations:
1. Never bypass PolicyGate or auto-approve `MEDIUM`/`HIGH`/`CRITICAL` mutations; await an explicit owner grant (`action_fingerprint` SHA-256).
2. MCP servers: exact non-empty allowlists only, never wildcard/empty; unresolved `${...}` placeholders fail closed (server dropped until env is set).
3. `read_only: false` MCP tools require a single-use, fingerprint-bound `approval_grant_id` (replay blocked). Excluded tools (`git_reset`, `set_config_value`, delete/credential tools) stay blocked even with a valid grant.
4. Respect Sentinel profiles (`open_bridge`, `sentinel_egress`, `isolated`); under `isolated`, assume zero external sockets.
5. Never echo, log, or commit secrets (API keys, `.env` values, DB passwords, tokens).
6. Fail closed when auth, schema, or target path cannot be verified.
