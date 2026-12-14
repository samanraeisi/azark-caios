---
name: guarded_system_browser_ops
description: Perform read-only browser diagnostics and PolicyGate-approved system operations.
tiers: [deep, agent]
domains: [browser, system, mcp, ops]
triggers: [browser, playwright, screenshot, headless, desktop, terminal, process, مرورگر, اسکرین‌شات, ترمینال, فرآیند]
priority: 88
max_tokens: 260
source: azark-native
---
1. Use `playwright_ro` only for headless, read-only observation: navigation, snapshots, screenshots, console and network diagnostics, and tab inspection. Do not submit forms or enter credentials.
2. Use `desktop_commander_rw` only for an explicitly authorized system operation; every call requires its own single-use `approval_grant_id`. Never reuse a grant.
3. Stay within its 20 allowlisted tools and the approved scope. Never call `set_config_value` or kill processes outside that scope; do not infer approval from a prior action.
4. Prefer browser observation before system changes. Report findings without exposing credentials, tokens, or sensitive page contents.
