# Technical Report: RoadMap Operator Lite MVP

- **Phase ID:** `AZK-R8-OPERATOR-LITE-MVP-01`
- **Date:** 2026-11-14
- **Status:** `VERIFIED` (120 passed, 1 skipped, 0 failed)
- **Engine:** Operator Lite (`qwen2.5-coder:3b` via Ollama)

---

## 1. Core Implementation

- **Unified Orchestrator (`core/operator/orchestrator.py`):** Implemented `RoadMapOperator` enforcing the bounded `OBSERVE -> UNDERSTAND -> DIAGNOSE -> VERIFY` lifecycle. Separates untrusted LLM output (`ProposedTaskPlan`) from runtime-enforced plans (`ValidatedTaskPlan`), strips reserved authorization fields, and enforces `PolicyGate` approval pauses (`PAUSED_FOR_APPROVAL`) before executing `MEDIUM+` diagnostic tools (`bounded_pytest_run`).
- **Advisory Boost Escalation (`core/operator/models.py`):** Added `BoostRecommendation` (`requires_explicit_owner_activation=True`) so Operator Lite can recommend manual escalation to the 27B model without ever triggering it automatically.
- **Durable Task Journal (`core/operator/journal.py`):** Implemented `PostgresTaskJournalStore` (`operator_task_journal` table) and `OperatorTaskJournal` with startup `recover_after_restart()` sweep that marks stale inflight tasks as `INTERRUPTED` without replaying state-changing operations.

---

## 2. Dashboard API & Telemetry Contracts

| Endpoint / Event | Method / Type | Description |
|---|---|---|
| `/api/v1/operator/tasks` | `POST` | Submit a task to `RoadMapOperator` (Operator/Admin auth required) |
| `/api/v1/operator/tasks` | `GET` | List persisted Operator tasks with optional `state` filter |
| `/api/v1/operator/tasks/{task_id}` | `GET` | Retrieve full lifecycle stages, observations, plan, and verification report |
| `/api/v1/operator/tasks/{task_id}/resume` | `POST` | Resume a `PAUSED_FOR_APPROVAL` task using a single-use `ApprovalGrant` |
| `/api/v1/operator/tasks/{task_id}/cancel` | `POST` | Cancel an active or paused task and revoke any unused grant |
| `operator.task.state_changed` | `WebSocket (v1.0)` | Real-time lifecycle state updates broadcast via `WebSocketManager` |

---

## 3. Verification Evidence

- Executed `tests/core/test_operator_lite_mvp.py`, `tests/api/test_operator_router.py`, `tests/security/`, and `tests/api/`: **120 passed, 0 failed**.
- Verified PostgreSQL `INTERRUPTED` recovery on simulated backend restart and end-to-end `PolicyGate` approval resumption with immutable `OperatorToolAuditLedger` logging.
