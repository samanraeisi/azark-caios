---
name: mcp_builder
description: Standard procedure for integrating, hot-reloading, and verifying new MCP servers in AZARK OS.
tiers: [agent, deep]
domains: [mcp, dev, ops]
triggers: [mcp, server, tool, bridge, reload, stdio, playwright, filesystem, git, سرور, ابزار, اتصال]
priority: 84
max_tokens: 280
source: anthropics/skills-adapted
---
When adding a new MCP server to AZARK OS:
1. Install dependencies in an isolated prefix (`~/.azark/mcp-node` Node / `~/.azark/mcp-py` Python); never pollute system Python.
2. Probe first with a live STDIO `tools/list` handshake; record the real tool names, never guess them.
3. Register with an exact allowlist only: `.venv/bin/python -m core.mcp.cli add <server_id>_ro --cmd ... --args ... --allow tool_a tool_b --reload`. Wildcard or empty allowlists fail closed for enabled servers.
4. Split mutating domains into separate `_ro`/`_rw` servers; exclude destructive/config-tampering tools (`git_reset`, `set_config_value`, `kill_process`, `force_terminate`, delete/credential tools).
5. No plaintext secrets in `core/mcp/mcp_servers.json`; use `${AZARK_...}` env placeholders (fail closed when unset).
6. Verify exact online tools via `GET /api/v1/mcp/servers/<server_id>/tools` and PolicyGate fail-closed tests; `_rw` tools require a single-use grant, replay blocked.
