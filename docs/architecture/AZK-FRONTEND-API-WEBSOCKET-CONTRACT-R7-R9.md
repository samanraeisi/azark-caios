# AZARK OS — Frontend Integration Contract (Phases R7–R9)

- **Version:** 1.0.0 (`AZK-R7`, `AZK-R8`, `AZK-R9`)
- **HTTP Base URL:** `http://localhost:8000`
- **WebSocket Stream:** `ws://localhost:8000/ws/stream`
- **Target Consumer:** Next.js Dashboard (`frontend/azark_frontend`)

---

## 1. Authentication & RBAC

Pass credentials via `X-AZARK-API-KEY` or `Authorization: Bearer <token>`.

| Role | Default Dev Credential | Access Scope |
|---|---|---|
| **Operator / Admin** | `azark-dev-admin-key-2026` (or `AZARK_ADMIN_KEY`) | Full read/write: submit tasks, approve/reject PolicyGate requests, resume/cancel tasks, trigger manual Operator Boost (27B). |
| **Viewer** | `azark-dev-viewer-key-2026` | Read-only: inspect task lists/details, tool contracts, tool audit logs, and Boost hardware status (`403 Forbidden` on mutating `POST` routes). |

---

## 2. REST API Endpoints

### 2.1 Tool Capability Catalog (R7)
- **Method & Path:** `GET /api/v1/tools/contracts`
- **Query Params:** `risk_level` (`LOW` | `MEDIUM` | `HIGH` | `CRITICAL`), `requires_approval` (`true` | `false`)
- **Response (`200 OK`):**

    {
      "total": 3,
      "contracts": [
        {
          "name": "bounded_pytest_run",
          "description": "Runs pytest in isolated mode on a validated relative target path inside tests/.",
          "input_schema": {
            "type": "object",
            "properties": { "target_path": { "type": "string" } },
            "required": ["target_path"]
          },
          "output_schema": { "type": "object" },
          "risk_level": "MEDIUM",
          "requires_human_approval": true
        }
      ]
    }

### 2.2 Immutable Tool Audit Ledger (R7)
- **Method & Path:** `GET /api/v1/security/tool-audit`
- **Query Params:** `limit` (`1..200`, default `50`), `offset` (default `0`), `task_id`, `tool_name`, `outcome` (`ALLOWED` | `BLOCKED_POLICY` | `BLOCKED_INJECTION` | `FAILED_EXECUTION`), `risk_level`
- **Response (`200 OK`):**

    {
      "storage_backend": "postgresql",
      "count": 1,
      "limit": 50,
      "offset": 0,
      "events": [
        {
          "event_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
          "timestamp": "2026-11-14T16:15:00.123456+00:00",
          "task_id": "op-task-9f8e7d6c5b4a",
          "action_id": "op-req-1a2b3c4d5e6f",
          "tool_name": "bounded_pytest_run",
          "risk_level": "MEDIUM",
          "outcome": "ALLOWED",
          "requires_human_approval": true,
          "approval_grant_id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
          "action_fingerprint": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
          "latency_ms": 412.8,
          "sanitized_args": { "target_path": "tests/security/test_ambient_trust_hardening.py" },
          "evidence_summary": "pytest target=tests/security/test_ambient_trust_hardening.py exit_code=0",
          "error_message": null
        }
      ]
    }

### 2.3 Submit Operator Task — Lite 3B Default (R8)
- **Method & Path:** `POST /api/v1/operator/tasks` (Admin/Operator auth required)
- **Request Body:**

    {
      "instruction": "Inspect repository status and verify security hardening tests",
      "session_id": "dashboard-session-01",
      "require_verification": true
    }

- **Behavior:** Executes `OBSERVE -> UNDERSTAND -> DIAGNOSE`. If a `MEDIUM+` tool (`bounded_pytest_run`) is proposed, `task.state` pauses at `"PAUSED_FOR_APPROVAL"` with `task.pending_approval_id` populated.

### 2.4 List & Inspect Operator Tasks (R8)
- **List Tasks:** `GET /api/v1/operator/tasks?limit=25&offset=0&state=PAUSED_FOR_APPROVAL` (Viewer/Admin auth)
  - Valid `state` values: `RECEIVED`, `OBSERVING`, `UNDERSTANDING`, `DIAGNOSING`, `PAUSED_FOR_APPROVAL`, `VERIFYING`, `COMPLETED`, `FAILED`, `CANCELLED`, `INTERRUPTED`.
- **Get Task Detail:** `GET /api/v1/operator/tasks/{task_id}` (Viewer/Admin auth)

### 2.5 Human-in-the-Loop Approval, Resume & Cancel (R8)
When `task.state === "PAUSED_FOR_APPROVAL"`:
1. **Approve / Reject in PolicyGate:**
   - `POST /api/v1/security/permissions/decision` (Admin auth)
   - Body: `{"request_id": "<pending_approval_id>", "decision": "approve", "reason": "Approved via Dashboard"}` (`decision`: `"approve"` | `"reject"`).
2. **Resume Task Execution:**
   - `POST /api/v1/operator/tasks/{task_id}/resume` (Admin auth)
   - Consumes the single-use grant, runs the approved tool, executes verification, and transitions to `COMPLETED` (or `FAILED` if denied/expired).
3. **Cancel Task:**
   - `POST /api/v1/operator/tasks/{task_id}/cancel` (Admin auth)
   - Body: `{"reason": "Cancelled by operator"}`

### 2.6 Operator Boost (Qwen3.8-27B) Status & Manual Escalation (R9)
Boost **never** runs automatically; even when `boost_recommendation.recommended === true`, the owner must trigger it explicitly.
- **Check Hardware & GPU Lease Status:** `GET /api/v1/operator/boost/status` (Viewer/Admin auth)

    {
      "status": "ok",
      "boost": {
        "engine": "operator_boost_27b",
        "activation_policy": "manual_owner_only",
        "provider_health": {
          "provider": "airllm",
          "status": "healthy",
          "runtime_python_exists": true,
          "model_path_exists": true
        },
        "resource_state": "AVAILABLE",
        "hardware": {
          "vram_used_mib": 420,
          "vram_free_mib": 7772,
          "ram_available_mib": 18432,
          "swap_used_mib": 0,
          "gpu_lease_locked": false
        }
      }
    }

- **Trigger Manual Boost Escalation:** `POST /api/v1/operator/tasks/{task_id}/boost` (Admin auth)
  - Returns `409 Conflict` if task is `CANCELLED` or `PAUSED_FOR_APPROVAL`.
  - Acquires an exclusive GPU `flock` lease, runs `Qwen3.8-27B` in an isolated worker, attaches `task.boost_report`, and routes any proposed `MEDIUM+` step through `PolicyGate`.

---

## 3. WebSocket Telemetry Events (`/ws/stream`)

All events use the v1.0 envelope (`eventId`, `eventType`, `schemaVersion: "1.0"`, `occurredAt`, `source`, `payload`).

| `eventType` | Trigger Moment | Key `payload` Fields |
|---|---|---|
| `operator.task.state_changed` | Every lifecycle state transition | `task_id`, `state`, `engine`, `pending_approval_id`, `boost_recommended`, `has_boost_report`, `updated_at`, `error_message` |
| `security.approval_required` | Task paused at `PolicyGate` for `MEDIUM+` step | `request_id`, `task_id`, `tool_name`, `risk_level` |
| `operator.task.boost_completed` | Immediately after `Qwen3.8-27B` finishes synthesis | `task_id`, `boost_run_id`, `provider_used`, `confidence_estimate`, `latency_ms` |
| `security.tool.audit_event` | Every `BaseTool.execute()` boundary crossing | `event_id`, `task_id`, `tool_name`, `risk_level`, `outcome`, `approval_grant_id`, `latency_ms`, `sanitized_args` |

---

## 4. TypeScript Interfaces for Next.js

    export type OperatorTaskState =
      | "RECEIVED"
      | "OBSERVING"
      | "UNDERSTANDING"
      | "DIAGNOSING"
      | "PAUSED_FOR_APPROVAL"
      | "VERIFYING"
      | "COMPLETED"
      | "FAILED"
      | "CANCELLED"
      | "INTERRUPTED";

    export interface BoostRecommendation {
      recommended: boolean;
      target_engine: string;
      reason: string | null;
      requires_explicit_owner_activation: boolean;
    }

    export interface BoostExecutionReport {
      boost_run_id: string;
      engine: "operator_boost_27b";
      provider_used: string;
      analysis_summary: string;
      findings: string[];
      supporting_evidence: string[];
      uncertainties: string[];
      recommendations: string[];
      confidence_estimate: number;
      latency_ms: number;
      executed_at: string;
    }

    export interface OperatorTaskRecord {
      task_id: string;
      session_id: string;
      instruction: string;
      engine: "operator_lite_3b" | "operator_boost_27b";
      state: OperatorTaskState;
      require_verification: boolean;
      created_at: string;
      updated_at: string;
      observation: Record<string, unknown> | null;
      understanding: {
        retrieval_status: string;
        model_used: string;
        synthesis: string;
        sources: Array<{ source: string; score: number }>;
      } | null;
      validated_plan: {
        summary: string;
        root_cause_hypotheses: string[];
        approved_steps: Array<{
          step_id: string;
          tool_name: string;
          arguments: Record<string, unknown>;
          rationale: string;
          risk_level: string;
          requires_human_approval: boolean;
        }>;
        rejected_proposals: Array<{ tool_name: string; reason: string }>;
        verification_notes: string;
      } | null;
      boost_recommendation: BoostRecommendation;
      boost_report: BoostExecutionReport | null;
      pending_approval_id: string | null;
      step_execution_output: Record<string, unknown> | null;
      verification: {
        verified: boolean;
        checks_run: string[];
        evidence: string[];
        summary: string;
      } | null;
      final_response: string | null;
      error_message: string | null;
    }
