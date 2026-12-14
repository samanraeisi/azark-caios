---
name: flow_automation_ops
description: Design, validate, and operate workflows using guarded automation MCP servers.
tiers: [deep, agent]
domains: [automation, mcp, ops]
triggers: [workflow, automation, trigger, webhook, execution, flow, اتوماسیون, ورک‌فلو, جریان, وب‌هوک]
priority: 91
max_tokens: 280
source: azark-native
---
1. Route workflow graph design, debugging, and validation planning to `azark-flow-architect`; route runtime dispatch and execution to `azark-flow-operator`.
2. Use `automation_ro` for its 14 read-only and validation tools. Validate the complete graph, connections, and required inputs with read-only validation tools before any mutation through `automation_rw` (8 mutating tools, PolicyGate-guarded).
3. Keep credentials and tokens out of workflow JSON, logs, and examples; use configured secret references instead. Never invoke delete or credential-management tools: they are permanently out of bounds.
4. Make the smallest authorized change, then revalidate the workflow read-only and report the execution or validation result without exposing secret values.
