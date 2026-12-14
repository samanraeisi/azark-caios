# AZARK OS — Phase M5 Verification Report (Read-Only Data Diagnostics)

- **Phase:** M5 — Selective Data Diagnostics Connectors
- **Date (UTC):** 2026-11-20
- **Branch / Baseline Commit:** `main` @ `a5f8a00`
- **Verdict:** **PASS**

## 1. Scope & Architectural Decision
- Exposed two bounded, read-only diagnostic tools (`pg_diagnostics`, `redis_diagnostics`) on the existing native `/api/v1/mcp` Streamable HTTP endpoint (`backend/azark_backend/api/v1/mcp_router.py`).
- **No parallel infrastructure:** Reused Nexus's existing `postgres_db` pool (`asyncpg==0.32.0`), `redis==8.1.0` async client, Bearer `Role.OPERATOR` RBAC, and `nexus.event_bus` (`AzarkEvent`) instead of deploying standalone DBHub/Redis MCP daemons.

## 2. Files Changed
- `backend/azark_backend/api/v1/mcp_router.py` — Added `pg_diagnostics`, `redis_diagnostics`, fail-closed DSN resolution (zero hardcoded credentials), URL/env secret error redaction (`_sanitize_diagnostic_error`), bounded `limit` validation (`1..25`), and `_run_audited_diagnostic` event wrapper.
- `backend/azark_backend/tests/api/test_mcp_router.py` — Added M5 unit/API tests covering healthy/unavailable states, fail-closed missing DSN, URL credential redaction, invalid `limit` rejection, and `mcp.tool.*` / `audit.mcp.tool_call` event assertions.
- `docs/AZARK_OS_MCP_WIRING_REPORT_M5_2026-11-20.md` — This report.

## 3. Security, Timeout & Audit Evidence
- **Read-Only & Bounds (PostgreSQL):** Enforced `conn.transaction(readonly=True)`, `SET LOCAL statement_timeout = '3000ms'`, `asyncio.wait_for(..., timeout=4.0)`, catalog-only queries (`pg_stat_user_tables`, `pg_stat_user_indexes`), and clamped `limit` (`1..25`).
- **Fail-Closed & Secret Hygiene:** Removed fallback password; missing pool/`POSTGRES_URL` returns `data_state="unavailable"`. All diagnostic errors strip embedded URL credentials and env secrets (`POSTGRES_PASSWORD`, `POSTGRES_URL`, `REDIS_URL`, `AZARK_API_KEY`).
- **Audit Trail:** Both tools emit `mcp.tool.started`, `audit.mcp.tool_call` (with `task_id`, `call_id`, `server_id`, `decision`, `duration_ms`), and `mcp.tool.succeeded` / `mcp.tool.failed`.

## 4. Verification Evidence
- **Pytest (`exit=0`):** `15 passed in 5.50s` across `test_mcp_router.py`, `test_shell_router.py`, `test_overview_router.py`, and `test_mcp_github_connector.py`.
- **Live Probe (`azark_postgres` / `postgres:16-alpine` on `127.0.0.1:15432`):**
  - `pg_diagnostics`: `isError=False`, `database="azark_db"`, `total_user_tables=4`, `decision="EXECUTED"`, `duration_ms=15.51`, `call_id="mcp-8304303d1e"`, zero secrets leaked.
  - `redis_diagnostics` (Redis offline on `127.0.0.1:6379`): `isError=True`, `data_state="unavailable"`, `decision="UNAVAILABLE"`, `duration_ms=1.78`, `call_id="mcp-87d18657ed"`, graceful failure verified.

## 5. Known Gaps & Next Gate (M6)
- Redis is currently offline in the local Docker stack (gracefully handled; `LocalEventBroker` remains active).
- Qdrant/Neo4j MCP connectors are intentionally deferred to avoid duplicating `MemoryManager`.
- **Next Phase (M6):** End-to-end live verification of ATLAS Tabular Workflow (`azark-tabular-sandbox:v1` with `autogluon.tabular==1.6.3`, `lightgbm==4.7.0`, `catboost==1.2.10`) under PolicyGate and ResourceGovernor.
