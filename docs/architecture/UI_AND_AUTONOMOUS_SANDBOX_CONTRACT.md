# AZARK OS — UI Design Constitution & AUTONOMOUS_SANDBOX Control Contract

**Status:** Frozen Baseline (v1.0)
**Scope:** Frontend Studio (`Next.js 16` / `React 19`), Backend Control Plane (`FastAPI`), and `azark-shell` CLI.

---

## 1. UI Design Constitution

Every page, panel, and component in the AZARK OS frontend must adhere to these six invariants:

1. **Maximum 4 Top-Level Workspaces:** New backend capabilities must never spawn new top-level navigation tabs; they belong inside one of the 4 core workspaces.
2. **Maximum 2 Header/Toolbar Rows:**
   - **Row 1 (Global):** Workspace switcher (4 items), compact hardware telemetry (`CPU / GPU Temp / VRAM / RAM`), `Ctrl+K` Global Spotlight, and locale toggle.
   - **Row 2 (Workspace Action Bar):** Primary contextual actions for the active workspace only. Secondary filters, toggles, and diagnostics live inside drawers or popovers.
3. **One Primary Job Per Workspace:** Auxiliary views (source inspector, terminal drawer, advanced filters) stay collapsed by default until invoked.
4. **No `Unavailable` Cards on Primary Views:** Offline or optional backends never render large empty cards on main workspaces; they appear strictly as status dots under `System & Policy -> Diagnostics`.
5. **Single Execution Event Spine:** Live execution telemetry renders in one canonical surface (`Autonomous Lab` + global live status pill) rather than duplicating across `Topology` and `Graph`.
6. **Strict Turn Reset in Voice (`AZARK Brain`):** Entering `listening`, `transcribing`, `thinking`, or `synthesizing` immediately clears stale captions from previous turns.

### Design Tokens (Quiet Luxury Dark)

| Token | Value | Exclusive Usage |
| :--- | :--- | :--- |
| Canvas Base | `#0A0A0C` | Main viewport and graph canvas background |
| Surface Elevated | `#121214` | Cards, sidebars, toolbars (`rounded-xl border border-white/10`) |
| Primary Accent | `#34D399` | Active state, verified path, nominal health, primary CTA |
| Compute / Stream | `#38BDF8` | LLM inference, network ingress, outgoing edges |
| Policy / Thermal | `#F59E0B` | `PolicyGate` pause, GPU thermal warning, deadline warning |
| Danger / Rollback | `#F87171` | Kill switch, failed verification, rollback actions |
| Typography | `Sans` + `Mono tabular-nums` | Prose in Sans; timers, temperatures, commit hashes, metrics in `tabular-nums` |

---

## 2. Information Architecture (9 Tabs -> 4 Workspaces)

| Workspace | Consolidates | Primary User Job |
| :--- | :--- | :--- |
| **1. `Command`** | `Command` + `AZARK Brain` + slide-over `Shell` | Daily chat, voice commands, and quick PTY execution without leaving the active session |
| **2. `Autonomous Lab`** | `Overview` + `Topology` + `AUTONOMOUS_SANDBOX` | Launch time-bounded autonomous missions on isolated branches, monitor cycles & GPU thermals, inspect diffs/commits, and trigger `Pause / Stop / Rollback` |
| **3. `Explorer`** | `Graph` + `Memory` + `ATLAS` | Explore codebase architecture (focused single-domain/file ELK view at 75-100% zoom), memory/RAG queries, and offline knowledge within a 2-row toolbar budget |
| **4. `System & Policy`** | `Models` + `Security` + `Diagnostics` | Local model management, `PolicyGate` rules, manual approval queue, and service diagnostics |

### Reference Wireframe — `Autonomous Lab` (3-Column Responsive Layout)

```text
+---------------------------------------------------------------------------------------------------+
| [ROW 1 - GLOBAL] AZARK OS | (Command) [Autonomous Lab] (Explorer) (System) | GPU 64C 2.1/4G | ^K  |
+---------------------------------------------------------------------------------------------------+
| [ROW 2 - RUN BAR]  Mission Prompt Input...       | [45m v] | Branch: sandbox/fix-ui | [> Launch]  |
+-----------------------------------+-----------------------------------+---------------------------+
| LEFT (26%): RUN & SAFETY GUARD    | CENTER (46%): LIVE CYCLE TIMELINE | RIGHT (28%): GIT & DIFF   |
|                                   |                                   |                           |
| [RUNNING]    00:18:42 / 00:45:00  | Cycle #4 - Implementing patch     | Branch: sandbox/fix-ui    |
| [Pause] [Stop] [Rollback]         |  |- [INGRESS] Scope locked        | Base:   main @ e98018e    |
|                                   |  |- [PLAN]    3 files targeted    |                           |
| GPU Thermal & VRAM Guard          |  |- [TOOL]    pytest -> PASS (14) | Commits (3)               |
|  Temp: 67C / 80C max  [======   ] |  `- [COMMIT]  a4f91c2 created     |  * a4f91c2 Fix stt guard  |
|  VRAM: 2.3 / 4.0 GB   [=====    ] |                                   |  * 8b210de Clean graph    |
|  Throttle: Auto-cool @ 78C        | Cycle #3 - Auto-Rollback (lint)   |  * 3c90e11 Init sandbox   |
|                                   |  `- Reverted to 8b210de (0.4s)    |                           |
| PolicyGate Queue (0 pending)      |                                   | Selected Commit Diff      |
|  * Fail-closed: ENABLED           | [Tabs: Timeline | Live PTY Log]   |  + 42  - 18 (3 files)     |
|  * Max rollbacks: 3               |                                   |  [Inspect] [Rollback to]  |
+-----------------------------------+-----------------------------------+---------------------------+
```

---

## 3. REST API Contract (`/api/v1/autonomous`)

Shared by both the Next.js Dashboard and `azark-shell` so runs launched from either interface stay synchronized in real time.

| Method & Path | Purpose | Key Parameters / Body |
| :--- | :--- | :--- |
| `POST /runs` | Start an isolated autonomous run | `prompt`, `duration_minutes`, `max_cycles`, `isolation`, `guardrails` |
| `GET /runs` | List active and historical runs | `?status=running,paused,completed&limit=20` |
| `GET /runs/{run_id}` | Fetch full state snapshot (hydration on refresh) | Returns cycle, branch, commits, thermal telemetry, pending gate |
| `POST /runs/{run_id}/pause` | Graceful pause at current step boundary | `{ "reason": "owner_inspect" }` |
| `POST /runs/{run_id}/resume` | Resume paused or thermally cooled run | `{ "extend_minutes"?: number }` |
| `POST /runs/{run_id}/stop` | Immediate kill switch & child process cleanup | `{ "cleanup_worktree": false }` |
| `POST /runs/{run_id}/rollback` | Reset isolated branch to a prior commit or base | `{ "target_commit": "<sha> | base", "reason": string }` |
| `GET /runs/{run_id}/commits` | List isolated branch commits and optional diff | `?include_diff=true&commit=<sha>` |
| `POST /runs/{run_id}/approve/{gate_id}` | Resolve a pending `PolicyGate` checkpoint | `{ "decision": "approve | deny", "note"?: string }` |

### Request Schema — `POST /api/v1/autonomous/runs`

```json
{
  "prompt": "Audit frontend Graph memory cleanup and add unit tests for waterfallHelpers",
  "duration_minutes": 45,
  "max_cycles": 12,
  "isolation": {
    "base_branch": "main",
    "branch_name": "sandbox/graph-audit-20261125",
    "use_git_worktree": true
  },
  "guardrails": {
    "gpu_temp_warn_c": 76,
    "gpu_temp_pause_c": 82,
    "vram_limit_mb": 3400,
    "auto_rollback_on_test_fail": true,
    "max_consecutive_rollbacks": 3,
    "policy_mode": "fail_closed"
  },
  "origin": "dashboard"
}
```

### Response Schema — `GET /api/v1/autonomous/runs/{run_id}`

```json
{
  "run_id": "run_01JDR9X7K2M4",
  "status": "RUNNING",
  "origin": "dashboard",
  "prompt": "Audit frontend Graph memory cleanup and add unit tests for waterfallHelpers",
  "branch": "sandbox/graph-audit-20261125",
  "base_commit": "e98018e",
  "head_commit": "a4f91c2",
  "started_at": "2026-11-25T23:00:00Z",
  "deadline_at": "2026-11-25T23:45:00Z",
  "elapsed_seconds": 1122,
  "remaining_seconds": 1578,
  "current_cycle": 4,
  "max_cycles": 12,
  "rollback_count": 1,
  "gpu": {
    "temp_c": 67,
    "vram_used_mb": 2310,
    "vram_total_mb": 4096,
    "thermal_state": "NOMINAL"
  },
  "pending_approval": null
}
```

---

## 4. WebSocket Event Spine (`WS /api/v1/autonomous/runs/{run_id}/stream`)

Every event carries a monotonically increasing `seq` per run to support lossless reconnect replay via `?after_seq=<n>`. Summary events also mirror onto the global `WS /api/v1/ws` bus for top-bar telemetry and `azark-shell` notifications.

```typescript
// Canonical TypeScript contract shared across dashboard UI and CLI adapters
export type AutonomousRunStatus =
  | "QUEUED"
  | "RUNNING"
  | "PAUSED_OWNER"
  | "PAUSED_THERMAL"
  | "PAUSED_POLICY"
  | "COMPLETED"
  | "FAILED"
  | "STOPPED";

export type AutonomousEventType =
  | "sandbox.run.started"
  | "sandbox.cycle.started"
  | "sandbox.cycle.step"
  | "sandbox.gpu.thermal"
  | "sandbox.policy.gate"
  | "sandbox.commit.created"
  | "sandbox.rollback.executed"
  | "sandbox.run.status_changed"
  | "sandbox.run.finished";

export interface AutonomousEventEnvelope<T = Record<string, unknown>> {
  seq: number;
  run_id: string;
  event_type: AutonomousEventType;
  ts: string;
  payload: T;
}

export interface CycleStartedPayload {
  cycle: number;
  max_cycles: number;
  goal: string;
  target_files: string[];
}

export interface GpuThermalPayload {
  temp_c: number;
  vram_used_mb: number;
  vram_total_mb: number;
  utilization_pct: number;
  thermal_state: "NOMINAL" | "WARM" | "THROTTLED" | "CRITICAL_PAUSE";
}

export interface CommitCreatedPayload {
  cycle: number;
  commit_hash: string;
  message: string;
  files_changed: number;
  insertions: number;
  deletions: number;
  verification_passed: boolean;
}

export interface RollbackExecutedPayload {
  cycle: number;
  from_commit: string;
  to_commit: string;
  trigger: "test_failure" | "lint_failure" | "policy_violation" | "owner_manual";
  reason: string;
  duration_ms: number;
}

export interface PolicyGatePayload {
  gate_id: string;
  cycle: number;
  action: string;
  risk_level: "MEDIUM" | "HIGH" | "CRITICAL";
  command_or_path: string;
  expires_at: string;
}
```

---

## 5. `azark-shell` CLI Parity Commands

```bash
azark autonomous start --duration 45m --branch sandbox/fix-ui "Audit graph teardown and add tests"
azark autonomous attach <run_id>
azark autonomous pause <run_id>
azark autonomous resume <run_id>
azark autonomous stop <run_id>
azark autonomous rollback <run_id> --to <commit_hash|base>
```
