# AZARK AIOS — Shell Terminal & OpenAI-Compatible `/v1` Gateway Handover Report

- **Date:** 2026-11-20
- **Repository:** `azark-user/roadmap_os` (`main`)
- **Scope:** Local `/v1` OpenAI-compatible inference bridge, `tool_calls` tuning for `Qwen3-1.7B`, branded `AZARK AIOS` TUI image (`azark-shell-tui:v1`), and next-phase roadmap (unlimited long-running tasks, RAHC auto-routing for 27B, MCP bridge, Dashboard `SHELL` tab).

## 1. Completed Architecture & Deliverables
1. **OpenAI-Compatible Local Gateway (`backend/azark_backend/api/v1/openai_compat_router.py`):**
   - Mounted in `api/server.py` under `/v1` (`/v1/models`, `/v1/chat/completions`).
   - Enforces fail-closed `Authorization: Bearer <AZARK_API_KEY>` RBAC (`Role.READ` for models, `Role.OPERATOR` for completions).
   - Backed exclusively by the single serialized `AirLLMProvider` worker (`azark-fast` / `qwen3-1.7b`, `azark-tiny` / `qwen3-0.6b`, `azark-deep` / `qwen3.8-27b`).
   - Tuned for local small-model tool calling:
     - Clamps client `max_completion_tokens` (e.g. `32000`) safely to `2048`.
     - Budgets oversized client system prompts so `<tools>` definitions stay inside local context.
     - Robust `json.JSONDecoder.raw_decode` extractor for nested JSON and truncated `</tool_call>` tags, plus parameter alias coercion (e.g. `path` -> `filePath`) and low deterministic temperature (`<= 0.15`) on tool turns.
   - Covered by 9 automated tests in `backend/azark_backend/tests/api/test_openai_compat_router.py`.

2. **Branded `AZARK AIOS` Shell Terminal (`infrastructure/opencode-shell/` & `scripts/azark-opencode.sh`):**
   - Custom ASCII logo (`azark-logo.ts`) displaying **AZARK AIOS** compiled into `azark-shell-tui:v1` from `anomalyco/opencode` monorepo (`packages/tui/src/logo.ts` + `packages/cli/script/build.ts --single --skip-install`).
   - Custom App Shell 9 dark theme (`themes/azark.json`), TUI config (`tui.json`), primary agent (`agents/azark.md`), and slash commands (`commands/audit.md`, `commands/test.md`).
   - Launcher `scripts/azark-opencode.sh` (`alias azark-shell`):
     - Auto-starts local `uvicorn` backend (`/tmp/azark-backend.log`) if port `8000` is offline.
     - Mounts `/tmp` with `exec` (required for Bun OpenTUI `.so` loading) and creates a writable ephemeral `HOME` owned by `HOST_UID:HOST_GID` (fixes `EACCES` on `service.json`) with Fedora SELinux `,z` relabeling.
   - Live E2E verification passed: `azark-shell ~/AZARK azark-fast run ...` invoked the `read` tool and returned the exact real top-level directories of `/workspace`.

3. **Auth Key Hygiene:**
   - All 4 canonical keys (`AZARK_VIEWER_KEY`, `AZARK_API_KEY`, `AZARK_ADMIN_KEY`, `EDGE_AUTH_TOKEN`) verified valid and `MATCH`ed between `backend/azark_backend/.env` and `frontend/azark_frontend/.env.local`.

## 2. Known Gaps Observed in Live TUI Test (2026-11-20)
1. **Empty `git status -sb` inside container:** Likely caused by Git `safe.directory` ownership check on `/workspace` inside container or shell tool timeout.
2. **Premature turn completion on `Qwen3-1.7B`:** Model occasionally narrates *"I will use the read tool..."* without emitting `<tool_call>`.
3. **Long-running (5+ hour) autonomous execution:** Currently bounded by `opencode.json` HTTP timeout (`180000ms`), `max_turns = 12` history slicing in `/v1`, and lack of SSE keep-alive heartbeats.
4. **RAHC Model Routing not yet wired into `/v1`:** Currently `/v1` statically maps `azark-fast` / `azark-deep`. It does **not** yet invoke `nexus.model_router` (RAHC) or `nexus.boost_coordinator` to decide when to wake up the 27B model (~20-minute cold load).

## 3. Immediate Next Priorities (New Session Roadmap)
1. **Unlimited / Multi-Hour Execution Hardening:**
   - Inject `safe.directory /workspace` in container git config (`scripts/azark-opencode.sh`).
   - Remove/raise HTTP timeouts + add SSE keep-alive heartbeats in `/v1` for multi-hour jobs and 20-minute 27B cold boots.
   - Enable reliable compaction + checkpointing + auto-nudge/loop protection when small models narrate tool usage instead of calling tools.
2. **RAHC Dynamic Routing (`azark-auto`):**
   - Expose `azark-auto` in `openai_compat_router.py` wired to `nexus.model_router` + `nexus.boost_coordinator` + `ResourceGovernor`, with strict escalation rules/confirmation guard so 27B is only booted when genuinely required.
3. **AZARK Internal MCP Tool Bridge:**
   - Expose AZARK Memory (`Qdrant`/`Neo4j`/`ControlledMemoryPromoter`), Kiwix offline search, `RoadMapOperator`, host `.venv` `pytest`, and `PolicyGate` to AZARK AIOS Shell.
4. **Dashboard App Shell 9 Integration (`SHELL` Tab):**
   - Add 70/30 Split Workbench (`@xterm/xterm` over authenticated PTY WebSocket `api/v1/shell_router.py` + Session Inspector sidebar + `OverviewDashboard` status card).
