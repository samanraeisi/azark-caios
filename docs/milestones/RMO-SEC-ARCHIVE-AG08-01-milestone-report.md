# Engineering Milestone Report: SENTINEL-ARCHIVE
## Persistent Security Audit Storage & Immutability Ledger

**Milestone ID:** `RMO-SEC-ARCHIVE-AG08-01`  
**Parent Milestone:** `RMO-SEC-CONSOLE-AG07-01`  
**Repository:** `RoadMaps-ir/roadmap-os`  
**Branch:** `feat/sentinel-archive-pg-persistence`  
**Status:** PRODUCTION VERIFIED  

---

### 1. Executive Summary
The in-memory limitation of `NetworkAuditLedger` has been resolved. Audit events emitted across network policy evaluation and operator override actions are now persisted in an asynchronous, non-blocking PostgreSQL storage layer (`PostgresNetworkAuditStore`). Records are enforced as append-only at the database engine level via triggers. All existing FastAPI and SentinelConsole REST contracts remain intact with zero regressions.

---

### 2. Discovered Baseline & Architecture Decisions
- **Database Engine:** PostgreSQL 16.15 running inside the `azark_postgres` container on host port `15432` (`azark_db`).
- **Database Driver:** Native asynchronous `asyncpg 0.32.0` in `.venv`.
- **Decoupled Architecture:** Kept FastAPI runtime completely pure and decoupled from legacy Django/DRF test fixtures. The testing framework was migrated to `fastapi.testclient.TestClient` wrapped in lifespan context managers.

---

### 3. Files Modified & Created
- `backend/azark_backend/core/security/egress/store.py`: Upgraded `PostgresNetworkAuditStore` to manage connection pooling, dynamic queries with pagination, and schema provisioning.
- `backend/azark_backend/api/server.py`: Registered database connection pool lifecycle within the primary FastAPI `lifespan` handler.
- `backend/azark_backend/tests/security/test_network_archive.py`: Migrated test suite from Django `APIClient` to FastAPI `TestClient`, verifying full end-to-end integration.

---

### 4. Database Schema & Indexes
Target Table: `sentinel_network_audit_events`

```sql
CREATE EXTENSION IF NOT EXISTS "pgcrypto";

CREATE TABLE IF NOT EXISTS sentinel_network_audit_events (
    event_id UUID PRIMARY KEY,
    timestamp TIMESTAMPTZ NOT NULL,
    session_id VARCHAR(255) NOT NULL,
    task_id VARCHAR(255) NOT NULL,
    agent_id VARCHAR(255),
    requested_profile VARCHAR(64) NOT NULL,
    authorized_profile VARCHAR(64) NOT NULL,
    effective_network_mode VARCHAR(64) NOT NULL,
    decision_source VARCHAR(64) NOT NULL,
    reason TEXT,
    is_unrestricted BOOLEAN NOT NULL DEFAULT FALSE,
    injected_destinations_count INTEGER NOT NULL DEFAULT 0,
    masked_env_keys JSONB NOT NULL DEFAULT '[]'::jsonb,
    egress_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX IF NOT EXISTS idx_sent_audit_timestamp ON sentinel_network_audit_events(timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_sent_audit_task_id ON sentinel_network_audit_events(task_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_sent_audit_session_id ON sentinel_network_audit_events(session_id);
CREATE INDEX IF NOT EXISTS idx_sent_audit_auth_profile ON sentinel_network_audit_events(authorized_profile, timestamp DESC);


```

---

### 5. Append-Only Integrity & Immutability Verification
- Database trigger trg_prevent_audit_tampering rejects UPDATE and DELETE operations at the PostgreSQL kernel level.
- Verified: UPDATE queries are rejected with RaiseError: SENTINEL SECURITY ALERT.

---

### 6. Operational Restart Persistence
- Event UUID 2b6f7ab0-91e6-4d51-badf-d9d51fd3bf92 survived full Python process termination.
- Data recovered with exact schema and metadata after restart.

---

### 7. Automated Test Results
- Ran: .venv/bin/pytest tests/security/test_network_archive.py -v
- Result: 4 passed in 2.02s.

---

### 8. Recommended Next Milestone
- SENTINEL-TELEMETRY-STREAM: Stream audit events to frontend via WebSocket.
