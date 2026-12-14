# AZARK OS — Frontend Engineering Handoff & Daily Interactive MVP Specification

| Field | Value |
|---|---|
| Document | `FRONTEND_HANDOFF_AZARK_OS.md` |
| Version | `2.0.0` (Aligned with `AZK-OS-AGENT-CONTROL-ROADMAP-001` v1.0.0) |
| Target Branch | `feat/fedora-45-migration` |
| Target Release | Daily Interactive MVP (Phase 1) |
| Runtime Baseline | Fedora 45 / RTX 2050 4GB VRAM / 16GB RAM (Local-First, Offline-Capable) |
| Inference Policy | Strict Option A — Single Serialized `AirLLMProvider` (Zero Ollama / Zero Cloud Fallback) |

---

## 1. Product North Star (Daily Interactive MVP)

The immediate milestone is a dependable, local-first daily interactive shell—not an autonomous multi-agent swarm.

- **10-Second Clarity Rule:** Within 10 seconds of opening the dashboard, the operator must see system health, active tasks, pending approvals, recent errors, and model/runtime readiness.
- **Single Conversational Entry Point:** All user requests flow through one canonical `API / WebSocket -> Kernel -> Nexus -> Hermes Core` path.
- **Zero Silent Mocks:** Production screens must explicitly distinguish `real`, `unavailable`, `degraded`, and `simulated` states. Never display placeholder metrics or fake success responses when the backend or worker is offline.

---

## 2. Frontend Architecture & Design System

### 2.1 Stack & Directory Conventions
- **Framework:** Next.js 16 (App Router + Turbopack), React 19, TypeScript 5, Tailwind CSS v4.
- **Component Boundary:** Strict Server Component (SSR) vs. Client Component (`"use client"`) separation. Keep data fetching and shell layout in Server Components; isolate interactive streams, modals, and live polling/WebSockets in leaf Client Components.
- **Routing & Feature Layout:**
  - `app/(public)` / `app/(auth)` / `app/(protected)`
  - `features/` (domain-scoped modules: `overview`, `tasks`, `approvals`, `operator`, `telemetry`)
  - `components/` (shared UI primitives and status badges)
  - `lib/` (typed API clients, WebSocket event bus hooks, schema validators)

### 2.2 Editorial Dark Design Tokens
- **Surfaces:** Primary canvas `#0A0A0C`, elevated cards/panels `#121214`, subtle hairline borders.
- **Typography:** Soft white `#EDEDEF` for primary copy; mandatory `tabular-nums` (`font-variant-numeric: tabular-nums`) on all latency timers, queue counters, VRAM figures, and timestamps.
- **Accent:** Muted emerald `#34D399` for healthy/active states; crisp semantic states for degraded, approval-pending, and failed conditions.
- **Motion:** Fast, disciplined transitions (`150ms–200ms`). **No heavy glassmorphism (`backdrop-blur`) and no bouncy/spring animations.**

---

## 3. Backend Runtime Contract (Option A — AirLLM-Only)

The frontend must reflect the physical constraints of the single-GPU Fedora workstation:

1. **Single Serialized GPU Worker:** Only one active inference runs at a time (`AirLLMProvider`).
   - Fast tier (`qwen3-1.7b` / `qwen3-0.6b`): `vram_4bit` (~20–25 tok/s warm, ~1.37 GB VRAM).
   - Deep tier (`qwen3.8-27b`): `airllm_layered` (explicit manual Operator Boost / D3 escalation).
2. **Bounded Inference Queue:** Maximum **5 waiting jobs** (`max_queue_size = 5`). If the queue is full, the backend fails closed (`queue_rejected: true`). The UI must surface this honestly rather than spinning indefinitely.
3. **Separated Inference Metrics:** Display the following timing fields distinctly when available in task/response metadata:
   - `queue_wait_ms` — time spent waiting for the GPU lock
   - `prepare_ms` — cold model load or model switch time (`~0.1ms` when `warm_reused: true`)
   - `first_token_ms` — time to first generated token
   - `generate_ms` — total generation duration
   - `peak_vram_mb` — peak CUDA allocation
4. **Honest Offline & Failure States:** No silent fallback to Ollama or external APIs exists. If the AirLLM worker is unavailable or errors out, display the exact error state and recovery action.

---

## 4. Priority B3 / B4 UI Implementation Backlog

### Priority B3 — Core Daily Interactive Shell & Telemetry

| Task ID | Component / Surface | Requirements & Acceptance Criteria |
|---|---|---|
| **B3-1** | `OverviewDashboard` | Render system health, active task, pending approval count, recent errors, and `AirLLMProvider` readiness (`warm_worker_active`, `active_jobs`, `waiting_jobs / max_queue_size`) within 10 seconds. |
| **B3-2** | `TaskLifecyclePanel` | Display all 7 canonical task states: `queued`, `planning`, `running`, `waiting_for_approval`, `completed`, `failed`, `cancelled`. Include streaming/incremental progress updates, task detail drawer, **Cancel** button, and **Safe Retry** action. |
| **B3-3** | `InferenceQueueBadge` | Show live queue depth (`waiting_jobs / 5`), active profile (`fast: qwen3-1.7b` vs `deep: qwen3.8-27b`), warm/cold status, and separated latency breakdown (`queue_wait_ms`, `prepare_ms`, `first_token_ms`, `generate_ms`) in `tabular-nums`. |
| **B3-4** | `DataStateBadge` | Standardize unified badges for `real`, `unavailable`, `degraded`, and `simulated`. Enforce zero silent fallback to mock fixtures in production builds. |

### Priority B4 — Zero-Trust Approval Gate & Local Tool Evidence

| Task ID | Component / Surface | Requirements & Acceptance Criteria |
|---|---|---|
| **B4-1** | `ApprovalInterceptorModal` | Intercept write operations and elevated actions before execution. Display: target `tool_id`, **exact JSON arguments**, risk level, requesting agent/task ID, and a live **expiration countdown**. Provide explicit **Approve** / **Reject** controls. |
| **B4-2** | `ToolEvidenceViewer` | Render structured observations and evidence returned by native local tools (`sandbox_read_file`, `workspace_list_files`, `git_status_inspect`, `kiwix_search`, `bounded_pytest_run`) with provenance and timestamps. |
| **B4-3** | `OperatorBoostControl` | Expose manual owner-only escalation to the 27B deep worker (`GET /api/v1/operator/boost/status`, `POST /api/v1/operator/tasks/{task_id}/boost`) with clear hardware readiness and VRAM/queue warnings before triggering. |
| **B4-4** | `OfflineResilienceBanner` | Verify full conversational, local tool, and Nomad/Kiwix workflows operate cleanly with internet disconnected, clearly marking only external-classified features as unavailable. |

---

## 5. Security & Auth Boundary Rules

- Authenticate API requests using the configured `X-AZARK-API-KEY` header (never hardcode production keys in client bundles; proxy or inject via secure server boundaries).
- A model proposal is **untrusted** until validated by `PolicyGate` and approved by the human operator when required. Never auto-approve actions in the UI.
- Never render raw unescaped HTML from tool outputs, Nomad/Kiwix results, or model responses.

---

## 6. Definition of Done (Frontend Daily Release Gate)

- [ ] `OverviewDashboard` communicates health, active tasks, pending approvals, errors, and AirLLM queue state within 10 seconds.
- [ ] All 7 task lifecycle states render accurately with working Cancel and Safe Retry actions.
- [ ] `ApprovalInterceptorModal` displays exact action arguments and expiration timer; write operations remain blocked until explicitly approved.
- [ ] Queue telemetry displays `waiting_jobs / max_queue_size` and separated latency metrics using `tabular-nums`.
- [ ] Production build passes `next build` / TypeScript typecheck with zero silent mocks and clean SSR/CSR boundaries.
- [ ] Core workflows remain functional when the Fedora host is offline.
