# ROADMAP OS — SENTINEL-CONSOLE ENGINEERING REPORT
## Security Command Center & Network Governance UI

**Document ID:** `RMO-SEC-CONSOLE-AG07-01`
**Project:** RoadMap OS / AZARK OS
**Workstream:** Frontend Architecture / Security Operations
**Design Reference:** `RMO-DASHBOARD-DBP-001`
**Status:** PRODUCTION VERIFIED

---

### A. Repository State
- **Monorepo Structure:** Unified architecture across `backend/azark_backend`, `frontend/azark_frontend`, and `roadmap-heaven`.
- **Target Git Remote:** `git@github.com:RoadMaps-ir/roadmap-os.git`
- **Active Branch:** `main` (synchronized).
- **Working Tree:** Clean source architecture; native ML weights, `.so` files, and local runtimes strictly ignored.

---

### B. Backend Contract Inventory
The network security endpoints are mounted in FastAPI via `api/v1/security_router.py`:

| Capability | Route & Method | Request Payload | Response Schema | Authentication |
|---|---|---|---|---|
| **Network Status** | `GET /api/nexus/security/network/status` | Optional query: `profile`, `task_id`, `limit` | `current_default_profile`, `owner_override`, `available_profiles`, `presets_catalog`, `recent_audit_events` | Public (Read-Only) |
| **Set Override** | `POST /api/nexus/security/network/override` | `{"override_profile": "isolated"}` | `{"status": "success", "active_owner_override": "isolated", "audit_event_id": UUID}` | `Bearer <ADMIN_KEY>` |
| **Clear Override** | `POST /api/nexus/security/network/override` | `{"clear_override": true}` | `{"status": "success", "active_owner_override": null, "audit_event_id": UUID}` | `Bearer <ADMIN_KEY>` |

---

### C. Frontend Architecture
- **Framework & Runtime:** Next.js 16.2.10 (App Router), React 19.2.4, Tailwind CSS v4, Framer Motion, Lucide React.
- **Service Layer (`services/securityApi.ts`):** Typed fetch wrappers handling REST calls to `/api/nexus/security/network/*` with error boundary handling.
- **Contract Types (`types/security.ts`):** 1:1 schema mapping for `NetworkProfileType`, `NetworkAuditEvent`, and `NetworkStatusResponse`.
- **Component Entry (`components/security/SentinelConsole.tsx`):** Self-contained security command center mounted in `app/page.tsx` under the `SECURITY` tab.

---

### D. Product Implementation
1. **Security Overview:** Real-time system posture, default network profile indicator, and egress presets catalog.
2. **Profile Architecture Cards:** Distinct visualization for `OPEN_BRIDGE`, `SENTINEL_EGRESS`, and `ISOLATED`.
3. **Owner Policy Controls:** Modal-guarded override trigger and clear-override mechanics preventing unintentional profile switching.
4. **Sentinel Infrastructure:** Verification of active proxy enforcement and ledger health.
5. **Network Audit Explorer:** Queryable audit table with profile and task filtering capabilities.
6. **Audit Event Drawer:** Dedicated inspection sheet displaying metadata, masked environment keys, and decision reasoning.

---

### E. Security Assessment
- **Zero Exposed Hardcoded Secrets:** Client operations rely on server-side environment configurations (`NEXT_PUBLIC_AZARK_API_KEY`).
- **Server-Side Policy Gate:** UI buttons operate strictly as intent signals; authorization decisions and validations are evaluated solely by the FastAPI backend.
- **Truthful Interface:** Unfiltered environments (`OPEN_BRIDGE`) are explicitly communicated as non-isolated without fabricated security markers.

---

### F. Verification & Test Evidence
- **TypeScript Static Analysis:** `npx tsc --noEmit` executed with zero errors.
- **Live Contract Probes:**
  - `GET /status` verified (HTTP 200).
  - `POST /override` (`isolated`) verified with emitted UUID audit record.
  - `POST /override` (`clear_override: true`) verified returning policy to system default.
- **UI Integration:** Confirmed seamless tab switching in `AppShell9Studio`.

---

### G. Known Gaps
- **Audit Persistence:** `NetworkAuditLedger` currently operates in-memory; logs reset upon backend process restart.
- **Telemetry Protocol:** Security event refreshes rely on bounded 10-second polling rather than real-time WebSocket feeds.

---

### H. Next Engineering Phase: SENTINEL-ARCHIVE (PostgreSQL Schema)
Target DDL for persistent audit ledger immutability:

```sql
CREATE EXTENSION IF NOT EXISTS "pgcrypto";

CREATE TABLE IF NOT EXISTS sentinel_network_audit_events (
    event_id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    timestamp                   TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    session_id                  VARCHAR(128) NOT NULL,
    task_id                     VARCHAR(128),
    agent_id                    VARCHAR(128),
    requested_profile           VARCHAR(32) NOT NULL,
    authorized_profile          VARCHAR(32) NOT NULL,
    effective_network_mode      VARCHAR(32) NOT NULL,
    decision_source             VARCHAR(64) NOT NULL,
    is_unrestricted             BOOLEAN NOT NULL DEFAULT FALSE,
    reason                      TEXT,
    injected_destinations_count INTEGER NOT NULL DEFAULT 0,
    masked_env_keys             TEXT[] NOT NULL DEFAULT '{}',
    egress_metadata             JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at                  TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX IF NOT EXISTS idx_sentinel_audit_timestamp_desc 
    ON sentinel_network_audit_events (timestamp DESC);

CREATE INDEX IF NOT EXISTS idx_sentinel_audit_task_time 
    ON sentinel_network_audit_events (task_id, timestamp DESC) 
    WHERE task_id IS NOT NULL;


