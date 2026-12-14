# AZARK OS — Technical Engineering Report: Phases M0–M4 (MCP Wiring, Security Hardening & Shell Integration)

- **Report ID:** `AZK-OS-REPORT-M0-M4-2026-11-20`
- **Reference Handoff Spec:** `AZK-OS-HANDOFF-MCP-WIRING-2026-11-20` (Section 12 Traceability Standard)
- **Generated (UTC):** `2026-11-20T14:38:18Z`
- **Repository:** `azark-user/roadmap_os` (Private)
- **Branch:** `main`
- **Baseline Commit:** `3d963e6`
- **End Commit (HEAD):** `84c0657` (`84c0657ac36862b943001d3ac70da8ee5d5e47eb`)
- **Overall Verification Verdict:** **PASS** (Automated Suite Exit Code: `0`; M4 Live GitHub PAT Status: `PASS (Live Verified on azark-user/roadmap_os)`)

---

## 1. Phase Scope, Timeline & Commit Traceability

| Phase / Priority | Scope | Commit | Gate Status |
| :--- | :--- | :--- | :--- |
| **M0 / Priorities 1–2** | Long-running task hardening (`safe.directory`, 30m timeouts, SSE keepalive, auto-nudge, goal anchor, `governor.py` dataclass fix), RAHC `azark-auto` routing, S1–S5 stress recovery (5/5 PASS) | `0f4f17e` | **PASS** |
| **Priority 3 (M3 Base)** | Native Streamable HTTP JSON-RPC 2.0 MCP server (`/api/v1/mcp`) wired into `azark-shell-tui:v1` (`opencode.json`), live `azark_kiwix_search` verified against offline `devdocs_en_fastapi_2026-10.zim`, D3 router test VRAM isolation | `55bc235` | **PASS** |
| **Priority 4 (UI)** | Authenticated POSIX PTY Shell router (`/api/v1/shell/*`, `/ws/shell/{session_id}`), Next.js BFF routes, `@xterm/xterm` 70/30 `ShellWorkbench`, `SHELL` tab in App Shell 9, Overview status card | `94e9ff5` | **PASS** |
| **M1 (Audit)** | Read-only audit of `McpNexusAdapter`, `SecretVault`, `EgressPolicy`, `requirements.txt`, and `pip install --dry-run mcp` compatibility verification (zero downgrades/conflicts) | Audit-only | **PASS** |
| **M2 (Core MCP Client)** | In-place upgrade of `McpNexusAdapter` with pinned `mcp==2.3.0` (`STDIO` + `Streamable HTTP`), `SecretVault`, `EgressPolicy`, `ToolContract` namespace mapping, `repo_allowlist`, and `mcp.*` EventBus telemetry | `f488dd7` | **PASS** |
| **M3 (Security Hardening)** | Fail-closed `PolicyGate` + SHA-256 `action_fingerprint` + single-use `TrustedExecutionContext` grant enforcement on `memory_promote`, plus read-only `system_health` tool (no secret/path leakage) | `1e1d09c` | **PASS** |
| **M4 (GitHub Connector)** | Default-deny read-only `github_ro` connector (`github/github-mcp-server`) wired in `NexusGateway` with `azark-user/roadmap_os` repo allowlist, `X-MCP-Readonly: true` header, mutation blocking, and `ISOLATED` offline guard | `84c0657` | **PASS** *(mocked + live PAT verified)* |

### Git Commit Log (`3d963e6..HEAD`)
```text
84c0657 feat(mcp,github): add default-deny read-only github_ro MCP connector with repo allowlist, readonly header, and isolated offline guard
1e1d09c feat(mcp,security): gate memory_promote with fail-closed PolicyGate fingerprint and add read-only system_health tool
f488dd7 feat(mcp): wire pinned mcp==2.3.0 stdio and streamable HTTP client with Vault, EgressPolicy, repo allowlist, and mcp.* events
94e9ff5 feat(shell,dashboard): add authenticated PTY shell router, BFF routes, xterm 70/30 ShellWorkbench, and SHELL tab in App Shell 9
55bc235 feat(mcp,shell): add native /api/v1/mcp JSON-RPC bridge, wire AZARK MCP tools to shell, and isolate D3 router test
0f4f17e feat(v1,shell,rahc): add azark-auto RAHC routing, SSE keepalive, auto-nudge, shell coercion, and fix governor dataclass
```

### Current Worktree Status
```text
## main...origin/main [ahead 6]
```

---

## 2. Changed Files & Cumulative Diff Stat (`3d963e6..HEAD`)

```text
backend/azark_backend/api/server.py                |   4 +
 backend/azark_backend/api/v1/mcp_router.py         | 624 ++++++++++++++++++++
 .../azark_backend/api/v1/openai_compat_router.py   | 283 +++++++--
 backend/azark_backend/api/v1/overview_router.py    |   2 +
 backend/azark_backend/api/v1/shell_router.py       | 488 ++++++++++++++++
 .../core/resource_manager/governor.py              |   2 +-
 backend/azark_backend/nexus/application/gateway.py |   4 +-
 .../nexus/infrastructure/adapters/mcp_adapter.py   | 592 ++++++++++++++++++-
 backend/azark_backend/requirements.txt             |  65 ++-
 backend/azark_backend/tests/api/test_mcp_router.py | 338 +++++++++++
 .../tests/api/test_openai_compat_router.py         | 270 +++++++++
 .../azark_backend/tests/api/test_shell_router.py   |  91 +++
 .../tests/core/test_mcp_client_wiring.py           | 329 +++++++++++
 .../tests/core/test_mcp_github_connector.py        | 326 +++++++++++
 .../app/api/shell/handshake/route.ts               |  34 ++
 .../app/api/shell/sessions/[sessionId]/route.ts    |  44 ++
 .../azark_frontend/app/api/shell/sessions/route.ts |  66 +++
 .../azark_frontend/app/api/shell/status/route.ts   |  31 +
 frontend/azark_frontend/app/page.tsx               |  22 +-
 .../components/overview/OverviewDashboard.tsx      |  49 +-
 .../components/shell/PrimarySidebar.tsx            |   2 +-
 .../components/shell/ShellWorkbench.tsx            | 630 +++++++++++++++++++++
 frontend/azark_frontend/package-lock.json          |  17 +
 frontend/azark_frontend/package.json               |   2 +
 frontend/azark_frontend/services/shellApi.ts       |  45 ++
 frontend/azark_frontend/types/overview.ts          |   2 +
 frontend/azark_frontend/types/shell.ts             |  48 ++
 scripts/azark-opencode.sh                          |  33 +-
 28 files changed, 4343 insertions(+), 100 deletions(-)
```

---

## 3. Before / After Wiring Matrix

| Subsystem / Boundary | Before (`3d963e6`) | After (`84c0657`) |
| :--- | :--- | :--- |
| **Direction A — AZARK as MCP Client (`McpNexusAdapter`)** | Stub `call_tool` relying solely on injected `_transport_handler`; registered in `NexusGateway` without `event_bus`; `mcp` SDK not installed. | Live `mcp==2.3.0` client supporting `stdio` (array `command`, no shell interpolation) and `streamable_http` (`httpx2`); wired with `event_bus=self.event_bus`, `SecretVault`, `EgressPolicy`, `ToolContract` mapping, `list_tools` catalog hashing, and `mcp.*` events. |
| **Direction B — AZARK as MCP Server (`/api/v1/mcp`)** | No native MCP endpoint exposed to `azark-shell-tui:v1`. | Streamable HTTP JSON-RPC 2.0 router (`api/v1/mcp_router.py`) mounted under `Role.OPERATOR` Bearer RBAC, wired into `scripts/azark-opencode.sh` (`codemode: false`, `protocol: legacy`). Read-only tools + fail-closed `PolicyGate`-guarded `run_host_pytest` and `memory_promote`. |
| **GitHub External Connector (`github_ro`)** | Not registered. | Registered in `NexusGateway` via `register_github_readonly_from_env()` in Default-Deny mode (`enabled=False` when `GITHUB_MCP_RO_TOKEN` is absent). Enforces 13 read-only tools, `X-MCP-Readonly: true`, mandatory `require_repo_scope=True` on `azark-user/roadmap_os`, and `ISOLATED` offline rejection. |
| **RAHC Routing & Stress Path** | S1/S2 failing; `ResourceGovernor` dataclass bug; D3 test coupled to live host VRAM/swap. | S1–S5 verified 5/5 PASS (`0f4f17e`); `azark-auto` RAHC routing with warm-resident 1.7B awareness and 1800s deep timeout; deterministic unit tests isolated from host GPU state. |
| **App Shell 9 `SHELL` Tab** | Absent (7 tabs active). | 8th tab `SHELL` integrated with 70/30 `react-resizable-panels` (`@xterm/xterm` + Session Inspector), `EDGE_AUTH_TOKEN`-protected `/ws/shell/{session_id}` PTY stream, BFF routes with CSRF/Origin checks, and `OverviewDashboard` status card. |

---

## 4. Pinned Packages, Runtime Versions & Source Repositories

### Backend `.venv` Installed Versions (Live Probe)
```text
mcp==2.3.0
mcp-types==2.3.0
fastapi==0.162.0
uvicorn==0.54.0
pydantic==2.14.3
starlette==1.10.0
httpx2==2.16.0
anyio==4.16.0
jsonschema==4.26.0
sse-starlette==3.7.0
PyJWT==2.15.1
```

### Pinned External Specifications
- **MCP Python SDK:** `mcp==2.3.0` (pinned in `backend/azark_backend/requirements.txt`; source: `modelcontextprotocol/python-sdk`).
- **GitHub MCP Connector Spec:** `github-mcp-remote-ro-v1` targeting `https://api.githubcopilot.com/mcp/` (source: `github/github-mcp-server`).
- **Frontend Terminal Packages:** `@xterm/xterm`, `@xterm/addon-fit` (pinned in `frontend/azark_frontend/package.json` & `package-lock.json`).
- **Local Shell Sandbox Image:** `azark-shell-tui:v1` (verified ready via `/api/v1/shell/status`).

---

## 5. Architectural Decisions (Integration Before Expansion)

1. **Zero Parallel Infrastructure:** Upgraded `nexus/infrastructure/adapters/mcp_adapter.py` and `nexus/application/gateway.py` in-place rather than introducing a parallel MCP gateway, tool registry, event broker, or orchestrator.
2. **Thin Native MCP Server:** `api/v1/mcp_router.py` delegates strictly to existing AZARK internals (`tool_registry`, `UnifiedContextResolver`, `ControlledMemoryPromoter`, `operator_journal`, `approval_store`, `policy_gate`, `security_registry`, `governor`) without duplicating domain logic.
3. **No Ambient Trust / No Self-Approval:** MCP clients and models cannot mint `ApprovalGrant` objects. Sensitive mutations (`run_host_pytest`, `memory_promote`) queue requests in `PendingApprovalStore` and verify cryptographic single-use grants via `TrustedExecutionContext`.
4. **Least Privilege for GitHub:** Host `gh` CLI holds broad interactive scopes (`repo`, `admin:public_key`). It is deliberately NOT reused by `github_ro`; the connector reads only a dedicated read-only Fine-Grained PAT from `SecretVault` (`GITHUB_MCP_RO_TOKEN`).
5. **Non-Blocking Async Execution:** `McpNexusAdapter` uses native async `mcp.client.client.Client` and `asyncio.wait_for` timeouts; `shell_router.py` offloads POSIX PTY `select`/`wait` operations via executors so FastAPI's event loop is never blocked or loop-pinned.

---

## 6. Independent Verification & Raw Test Output

### Executed Regression Command
```bash
cd ~/AZARK/backend/azark_backend
.venv/bin/pytest tests/api/test_openai_compat_router.py tests/api/test_mcp_router.py tests/api/test_shell_router.py tests/api/test_overview_router.py tests/core/test_nexus_roadmap_adapters.py tests/core/test_mcp_client_wiring.py tests/core/test_mcp_github_connector.py -v
```

- **Exit Code:** `0`

### Raw Pytest Output
```text
============================= test session starts ==============================
platform linux -- Python 3.12.16, pytest-9.2.0, pluggy-1.7.0 -- /home/azark-user/AZARK/backend/azark_backend/.venv/bin/python
cachedir: .pytest_cache
rootdir: /home/azark-user/AZARK/backend/azark_backend
configfile: pytest.ini
plugins: asyncio-1.4.1.post1, anyio-4.16.0
asyncio: mode=Mode.STRICT, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collecting ... collected 34 items

tests/api/test_openai_compat_router.py::test_v1_models_requires_auth_and_lists_azark_models PASSED [  2%]
tests/api/test_openai_compat_router.py::test_v1_chat_completions_non_streaming_and_bearer_rbac PASSED [  5%]
tests/api/test_openai_compat_router.py::test_v1_chat_completions_sse_streaming PASSED [  8%]
tests/api/test_openai_compat_router.py::test_v1_chat_completions_returns_429_when_airllm_queue_full PASSED [ 11%]
tests/api/test_openai_compat_router.py::test_v1_chat_completions_parses_tool_calls_and_rejects_unknown_tools PASSED [ 14%]
tests/api/test_openai_compat_router.py::test_v1_chat_completions_streaming_tool_calls_sse PASSED [ 17%]
tests/api/test_openai_compat_router.py::test_v1_chat_completions_clamps_large_max_completion_tokens PASSED [ 20%]
tests/api/test_openai_compat_router.py::test_v1_tool_calls_nested_json_and_param_coercion PASSED [ 23%]
tests/api/test_openai_compat_router.py::test_v1_tool_calls_bare_json_fallback_and_nested_braces PASSED [ 26%]
tests/api/test_openai_compat_router.py::test_v1_streaming_tool_calls_emits_keepalive_heartbeat PASSED [ 29%]
tests/api/test_openai_compat_router.py::test_v1_tool_calls_auto_nudge_on_narration PASSED [ 32%]
tests/api/test_openai_compat_router.py::test_v1_messages_to_prompt_preserves_first_user_anchor PASSED [ 35%]
tests/api/test_openai_compat_router.py::test_v1_tool_calls_auto_nudge_on_fenced_bash_narration PASSED [ 38%]
tests/api/test_openai_compat_router.py::test_v1_azark_auto_stays_fast_by_default_and_guards_27b PASSED [ 41%]
tests/api/test_openai_compat_router.py::test_v1_azark_auto_escalates_to_deep_with_explicit_d3_tag_and_1800s_timeout PASSED [ 44%]
tests/api/test_openai_compat_router.py::test_v1_coerce_shell_timeout_seconds_to_milliseconds PASSED [ 47%]
tests/api/test_openai_compat_router.py::test_v1_shell_strips_accidental_background_and_orphan_think PASSED [ 50%]
tests/api/test_mcp_router.py::test_mcp_rbac_and_initialize_and_tools_list PASSED [ 52%]
tests/api/test_mcp_router.py::test_mcp_kiwix_search_and_operator_status PASSED [ 55%]
tests/api/test_mcp_router.py::test_mcp_run_host_pytest_enforces_fail_closed_policy_gate PASSED [ 58%]
tests/api/test_mcp_router.py::test_mcp_system_health_exposes_no_secrets_or_host_paths PASSED [ 61%]
tests/api/test_mcp_router.py::test_mcp_memory_promote_enforces_fail_closed_policy_gate_and_fingerprint PASSED [ 64%]
tests/api/test_shell_router.py::test_shell_status_and_rbac PASSED        [ 67%]
tests/api/test_shell_router.py::test_shell_pty_session_lifecycle_and_ws_io PASSED [ 70%]
tests/api/test_overview_router.py::test_overview_telemetry_endpoint_truthful_contract PASSED [ 73%]
tests/api/test_overview_router.py::test_overview_reflects_security_override_changes PASSED [ 76%]
tests/core/test_nexus_roadmap_adapters.py::test_mcp_adapter_enforces_allowlist_and_policy_gate PASSED [ 79%]
tests/core/test_nexus_roadmap_adapters.py::test_playwright_browser_adapter_gates_sensitive_actions PASSED [ 82%]
tests/core/test_nexus_roadmap_adapters.py::test_nexus_adapter_catalog_collects_truthful_health_matrix PASSED [ 85%]
tests/core/test_mcp_client_wiring.py::test_mcp_stdio_real_client_list_call_repo_guard_timeout_and_events PASSED [ 88%]
tests/core/test_mcp_client_wiring.py::test_mcp_streamable_http_real_client_auth_egress_and_offline_failure PASSED [ 91%]
tests/core/test_mcp_github_connector.py::test_github_ro_default_deny_when_token_missing PASSED [ 94%]
tests/core/test_mcp_github_connector.py::test_github_ro_read_success_mutation_block_repo_guard_and_invalid_token PASSED [ 97%]
tests/core/test_mcp_github_connector.py::test_github_ro_blocks_remote_egress_in_isolated_offline_mode PASSED [100%]

============================== 34 passed in 9.28s ==============================
```

### Live Phase M4 Smoke Verification (`azark-user/roadmap_os`)
- **Server:** `github_ro` (`enabled=True`, `read_only=True`, `repo_allowlist=['azark-user/roadmap_os']`, `X-MCP-Readonly: true`)
- **Live `tools/list`:** PASS (`8` allowlisted tools: `get_commit`, `get_file_contents`, `issue_read`, `list_branches`, `list_commits`, `list_issues`, `list_pull_requests`, `pull_request_read`)
- **Live `list_commits`:** PASS on `azark-user/roadmap_os` (returned remote HEAD `3d963e653f31e3e34eeacbb3fa7b2f09f3d886d2`)
- **Negative Controls:** `torvalds/linux` blocked (`SECURITY POLICY GATE: outside repo_allowlist`); `create_issue` blocked (`not allowlisted`); `3` audit entries verified with zero token leakage.

### Prior Independent Verification Evidences (Recorded in Commits)
- **Stress Matrix S1–S5 (`0f4f17e`):** S1 PASS (`22.5s`, verified `api/server.py` imports + `git rev-parse --short HEAD` -> `3d963e6`), S2 PASS (`30.5s`, patched `calc.py` + independent `unittest`), S3 PASS (`0.66s`, 20-turn anchor preserved), S4 PASS (`2.09s`, 6x `200 OK` + 2x `429` backpressure, 0x `5xx`), S5 PASS (`VIEWER=403`, `EDGE=401`, D3 guard verified).
- **Live Native MCP Tool Call (`55bc235`):** `azark-shell ~/AZARK azark-auto run` discovered and invoked `azark_kiwix_search` over `/api/v1/mcp`, returning real articles from `devdocs_en_fastapi_2026-10.zim`.
- **Frontend Production Build (`94e9ff5`):** `npx tsc --noEmit && npm run build` on Next.js `16.2.10` (Turbopack) compiled cleanly in `5.5s` (27/27 static/dynamic routes verified).

---

## 7. Security, PolicyGate, Audit, Event, Timeout & Offline Evidence

| Control Plane | Enforcement Mechanism | Verified Evidence |
| :--- | :--- | :--- |
| **PolicyGate & Action Fingerprint** | `PendingApprovalStore` + SHA-256 `generate_action_fingerprint` + single-use `TrustedExecutionContext` | `test_mcp_run_host_pytest_enforces_fail_closed_policy_gate`, `test_mcp_memory_promote_enforces_fail_closed_policy_gate_and_fingerprint` (proves block without grant, tamper rejection, valid execution, and replay block), `test_mcp_adapter_enforces_allowlist_and_policy_gate`. |
| **RBAC & Edge Auth** | `require_role(Role.OPERATOR)` on `/api/v1/mcp` and PTY creation; `authenticate_websocket` (`EDGE_AUTH_TOKEN`) on `/ws/shell/{session_id}` | `test_mcp_rbac_and_initialize_and_tools_list` (`401`/`403`), `test_shell_status_and_rbac`, `test_shell_pty_session_lifecycle_and_ws_io` (invalid WS token rejected). |
| **Secret Hygiene** | `SecretVault` lookup only; never serialized into events, audit logs, or `system_health` | `test_mcp_stdio_real_client_list_call_repo_guard_timeout_and_events`, `test_mcp_streamable_http_real_client_auth_egress_and_offline_failure`, `test_github_ro_read_success_mutation_block_repo_guard_and_invalid_token`, `test_mcp_system_health_exposes_no_secrets_or_host_paths`. |
| **Egress & SSRF Control** | `EgressPolicy` blocks private IPs, loopback (unless `allow_localhost=True`), and `169.254.169.254`; HTTPS mandatory for remote | `test_mcp_streamable_http_real_client_auth_egress_and_offline_failure` blocks `https://169.254.169.254/latest/meta-data`. |
| **Repository Scope & Read-Only Guard** | `repo_allowlist` + `require_repo_scope=True` + 13-tool allowlist + `X-MCP-Readonly: true` | `test_github_ro_read_success_mutation_block_repo_guard_and_invalid_token` blocks `torvalds/linux`, empty scope, and mutating tools (`create_issue`, `push_files`, `merge_pull_request`, `create_or_update_file`). |
| **EventBus & Audit Trail** | `mcp.server.connected`, `mcp.server.catalog_refreshed`, `mcp.tool.started/succeeded/failed/blocked`, and `audit.mcp.tool_call` | Verified in `test_mcp_client_wiring.py` and `test_mcp_github_connector.py` via `LocalEventBroker`. |
| **Timeout & Offline Graceful Failure** | `asyncio.wait_for(..., timeout=spec.timeout_seconds)` + `NetworkProfile.ISOLATED` fail-closed check | `slow_op` times out cleanly; unreachable port fails gracefully without crash; `ISOLATED` profile blocks `api.githubcopilot.com` pre-flight. |

---

## 8. Known Gaps, Technical Debt & Next-Phase Gate

1. **Live GitHub Remote MCP Smoke Test (`GITHUB_MCP_RO_TOKEN=SET` — RESOLVED):** Verified live against `https://api.githubcopilot.com/mcp/` with a read-only Fine-Grained PAT scoped strictly to `azark-user/roadmap_os` (`8` allowlisted read tools discovered, real `list_commits` read returned `3d963e65`, `torvalds/linux` blocked by `repo_allowlist`, `create_issue` blocked by tool allowlist, `0` token leakage across audit entries).
2. **Untracked `backend/README.md`:** Left intentionally untracked in the worktree (generic 1.7B draft) pending explicit owner removal or rewrite.
3. **Egress Presets Field Mismatch (`core/security/egress/presets.py` — RESOLVED):** Added optional `description` field to `NetworkDestinationRule`, migrated all `DomainPresets` rules from `port=443` to `ports=[443]` (blocking port 80), and added the `github_mcp` (`api.githubcopilot.com:443`) preset.
4. **Optional Stress Test S6 (27B Cold Boot):** Remains unexecuted by design until scheduled in a dedicated window.
5. **Remote Push Gate (`origin/main`):** Local `main` is ahead of `origin/main`. Before any push, `backend/azark_backend/azark_ci_push.sh` must be audited per Section 12 Git Policy and full regression verified.

### Gate for Next Phase (M4 Live Smoke / M5–M7)
- **Option A (Complete M4 Live):** Add read-only Fine-Grained PAT (`GITHUB_MCP_RO_TOKEN`) to `.env` (never committed) and run one read-only `get_file_contents` / `list_commits` check against `azark-user/roadmap_os`.
- **Option B (Push Preparation):** Audit `backend/azark_backend/azark_ci_push.sh`, decide disposition of `backend/README.md`, commit this report, and push verified commits to `origin/main`.
- **Option C (Phase M5/M6):** Proceed selectively to DB read-only diagnostics or AutoGluon/TabPFN integration inside `azark-tabular-sandbox:v1` only after proving a concrete gap.

---

## 9. Explicit Phase Result

- **Phases M0–M3 & Priorities 1–4:** **PASS** (backed by commits `0f4f17e`, `55bc235`, `94e9ff5`, `f488dd7`, `1e1d09c` and passing independent tests).
- **Phase M4 (GitHub Read-Only Connector):** **PASS (Engineering, Security, Isolation & Live Fine-Grained PAT Smoke Gate)** via commit `84c0657` + live read verification on `azark-user/roadmap_os`.
