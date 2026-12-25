# AZARK CAIOS — System Topology Evidence Matrix

Date: 2026-12-25 · Public baseline: `samanraeisi/azark-caios` `main` (synced commit `512ae0b`) · CI baseline: Run #39+ (`3db2535`, green on Ubuntu + Windows + Frontend)

This document is the evidence-backed topology record for Audit P2 items #10
(live deployment smoke) and #12 (one topology document). Every component
carries exactly one status, backed by a citable command, test file, or live
smoke stage. Nothing is marked `runtime-verified` unless it genuinely ran
and passed during the live smoke run on this host.

## Status definitions

| Status | Meaning |
|---|---|
| `runtime-verified` | Exercised live and passed in the deployment smoke run (`scripts/verify_linux_deployment_smoke.py --shutdown`, 2026-12-25, all 7 stages PASS) |
| `wired` | Integrated into a live request/execution path (router, BFF route, CLI, gateway composition, service unit) and covered by automated tests in CI Run #39, but not exercised live in the smoke run |
| `implemented` | Production code exists and is unit-tested offline, but is not (yet) on a live path or was not exercised end-to-end |
| `roadmap-only` | Design/documentation intent only; no complete implementation in the tree |

## Live smoke evidence (Audit P2 #10)

Command: `./backend/azark_backend/.venv/bin/python scripts/verify_linux_deployment_smoke.py --shutdown`
Result: **PASS (exit 0), 7/7 stages**, stack brought up on demand and shut
back down to zero background load. Per-stage evidence (non-sensitive):

| Stage | Status | Elapsed | Observed evidence |
|---|---|---:|---|
| `stack_startup` | PASS | 4759 ms | `azark up --no-wait` rc=0; `GET /api/v1/overview` (keyed) 200 via fallback probe (`/health` answered 404); frontend `:3000` 200; unauthenticated overview **401** |
| `bff_owner_auth` | PASS | 4870 ms | Isolated temp owner store on an ephemeral-port dev server: unauth session 503 (needs-setup, fail-closed) → setup 201 + cookie → session 200 authenticated → protected `/api/overview` **200** → logout 200 → revoked session **401**. Real owner store untouched |
| `model_route_contract` | PASS | 240 ms | Overview 200, `ai_core.state=RUNNING`; Ollama **stopped** on this host (reported gracefully, not required); inference mode observed from host config |
| `memory_persistence` | PASS | 216 ms | Prefixed record written to isolated SQLite file, read back after full re-instantiation (1 record) |
| `sandbox_isolation` | PASS | 280 ms | Live ephemeral host TCP listener (`127.0.0.1:37923`) verified reachable pre-sandbox (`host_listener_reachable=true`); inside real `bwrap --unshare-net`: `bwrap_executed=true`, `unshare_net_present=true`, live listener connection **blocked** (`network_probe_blocked=true`), secret canary env scrubbed (`secret_env_scrubbed=true`), `.env` blocked by `WorkspaceMountGuard` (`sensitive_path_blocked=true`), workspace file allowed, rc=0 |
| `mission_foundergate_dry_run` | PASS | 221 ms | Approval-gated dry-run on isolated temp git repo: `dry_run_passed`, seed restored bit-for-bit (rollback); unapproved mission **blocked** by FounderGate |
| `clean_shutdown` | PASS | 16002 ms | `azark down` rc=0; ports 8000/3000 closed; `docker ps` shows **0 running** AZARK containers |

Notes on honesty of the record:

- A first live attempt failed `stack_startup` only because the probe waited
  on a non-existent `/health` route (404) instead of falling back to the
  keyed overview contract. The probe was fixed, unit-tested, and the full
  run above is the re-run. The backend was healthy throughout (proven by
  the 401 + downstream PASS stages in attempt 1).
- Ollama was stopped during the run; the model stage therefore verifies the
  gateway/overview contract and reports Ollama state, but does **not** claim
  a live local-model inference.
- BFF lifecycle evidence comes from an isolated dev-server instance with a
  temporary owner store (the production `:3000` instance and the real owner
  credentials were never mutated).
- Memory evidence is SQLite re-instantiation persistence in a temp file,
  not a live-service restart of the production memory stack.

Offline backing for the runner itself:
`backend/azark_backend/tests/core/test_deployment_smoke_script.py`
(report schema, redaction, live-listener and `--unshare-net` fail-closed stages;
19 cross-platform tests, enforced in `.github/workflows/ci.yml` on both Ubuntu
and Windows).

## Topology

```
Operator ── azark CLI (v4 on-demand: up/down/status/mode/perception/acie/…)
   │                    │
   │                    ├─ systemd-user units / local processes (start/stop only)
   │                    └─ Docker Compose: postgres · redis · qdrant · neo4j
   │                                   (+ speaches / n8n in full profile)
   ▼
Next.js BFF (:3000) ── owner session (scrypt store, revocation files)
   │  server-side tier keys, CSRF/Origin integrity (lib/bff/securityGuard)
   ▼
FastAPI backend (:8000)
   ├─ NexusGateway (master): RAHC routing → fast/deep providers
   │     ├─ Ollama (local, :11434)        ├─ AirLLM deep worker (serialized)
   │     ├─ Colibri provider (:8088)      └─ external cloud (mode-gated)
   ├─ UnifiedGPUGovernor (single-flight GPU leases)
   ├─ Operator: MissionRunner + durable MissionWorker queue
   │     └─ PolicyGate / TrustedExecutionContext / FounderGate (Ed25519)
   ├─ Memory: SQLite LTM · bitemporal graph · Neo4j graph · Qdrant semantic
   ├─ Perception guard + sensors (kill-switch, audit chain)
   ├─ ACIE crystallizer/catalog (signed promote/revoke)
   ├─ Distillation collector/trainer/evaluator/registry
   ├─ Sandbox: bwrap ExecutionSandbox · hardened Docker nightly controller
   └─ Voice router · Kiwix router · MCP gateway · shell/WS · Atlas/DAG/…
```

## Evidence matrix

Commit provenance: public repository `samanraeisi/azark-caios` `main`
(synced commit `512ae0b`), CI baseline Run #39+ (`3db2535`, green across
Ubuntu/Windows/Frontend), plus the live host smoke run documented above.
Private-branch working SHAs are intentionally omitted so every reference in
this matrix resolves publicly or to an in-tree artifact.

| # | Component | Status | Evidence |
|---|---|---|---|
| 1 | On-demand CLI control plane (`azark up/down/status`, profiles, exit codes) | `runtime-verified` | Smoke stages 1+7 executed live `azark up --no-wait` / `azark down`; `tests/core/test_azark_cli_v4_unified.py` |
| 2 | Backend API (FastAPI app + `/api/v1/overview` contract) | `runtime-verified` | Smoke stages 1+3: keyed overview 200 (`RUNNING`), unauthenticated 401 |
| 3 | BFF owner auth lifecycle (setup/session/logout/revocation) | `runtime-verified` | Smoke stage 2 (isolated store): 503→201→200→protected 200→logout 200→revoked 401 |
| 4 | BFF security guard (Origin/CSRF integrity, session cookies, tier keys) | `runtime-verified` | Same stage-2 run exercised guard on every request; `lib/bff/securityGuard.ts` |
| 5 | FounderGate Ed25519 single-use approvals + chained commit grants | `runtime-verified` | Smoke stage 6 (dry-run consume + unapproved blocked); `tests/security/test_v12_founder_sandbox.py`, `tests/core/test_p1_audit_founder_promotion.py` |
| 6 | TrustedExecutionContext grant fingerprint/consume at write boundary | `runtime-verified` | Consumed live during smoke stage 6 mission (byte-exact write verification on isolated temp repo) |
| 7 | SQLite long-term memory (re-instantiation persistence) | `runtime-verified` | Smoke stage 4 (isolated prefixed record read back after reopen) |
| 8 | Bubblewrap `ExecutionSandbox` (net/pid isolation, env scrubbing, `.env` masking) | `runtime-verified` | Smoke stage 5 (real `bwrap --unshare-net` blocked live ephemeral host listener `127.0.0.1:37923`, verified reachable pre-sandbox, secret canary scrubbed); `tests/core/test_p4_hardened_sandbox.py` |
| 9 | WorkspaceMountGuard sensitive-path classification (cross-platform) | `runtime-verified` | Smoke stage 5 (.env blocked, workspace file allowed); Windows regression suites in `test_p4_hardened_sandbox.py` / `test_p4_sandbox_wiring.py` (P0 fix `c7fdcb0`) |
| 10 | NexusGateway composition (RAHC routing, provider selection) | `wired` | Instantiated by CLI/API paths; overview `ai_core` live in smoke stage 3; submission path not driven in smoke. CI #39 gateway/RAHC suites |
| 11 | Autonomous mission runner (test-gated, rollback, branch isolation) | `wired` | Dry-run slice runtime-verified (stage 6); full apply+commit cycle covered by `test_v12_founder_sandbox.py` protected-mission test on Linux/Windows CI |
| 12 | Durable mission queue / worker process | `wired` | `core/operator/mission_worker.py`; `tests/core/test_24x7_mission_worker.py` (CI #39). Worker process not started in smoke |
| 13 | UnifiedGPUGovernor (single-flight leases, VRAM guardrails) | `wired` | `tests/core/test_v22_unified_gpu_governor.py`; CLI `azark gpu` telemetry (`test_azark_cli_v4_unified.py`). No lease contention driven live |
| 14 | PolicyGate HITL approvals (pending → decide) | `wired` | `api/v1/permissions_router.py`, CLI `approvals/approve/reject`; `tests/api/test_permissions_e2e_flow.py` (CI #39). Not driven live in smoke |
| 15 | Frontend UI (Next.js pages/components, `:3000`) | `wired` | Production server answered 200 in smoke stage 1 (`npm run start` unit); visual/UX quality not evaluated by smoke. Frontend CI job green in Run #39 |
| 16 | Ollama local inference | `wired` | Provider + `:11434` contract coded; host Ollama was **stopped** during smoke (stage 3), so no live inference claim |
| 17 | AirLLM deep worker (serialized 27B path) | `wired` | Overview reported `ai_core.state=RUNNING`; no deep inference executed in smoke |
| 18 | External cloud provider (mode-gated) | `wired` | Gated by inference-mode keys; smoke only observed host mode values — no cloud call made |
| 19 | Colibri Tier-2 provider (`:8088` deep endpoint) | `wired` | Provider implemented and instantiated in gateway composition (`nexus/application/gateway.py`); **no live `:8088` endpoint exercised** — Tier-2 integration remains `wired`-only, not runtime-verified |
| 20 | Bitemporal memory graph | `wired` | `core/memory/bitemporal*.py`; `tests/core/test_p2_audit_lifespan_bitemporal.py`, `test_p3_bitemporal_memory.py` (CI #39). Not probed live (stage 4 used SQLite LTM) |
| 21 | Neo4j graph memory | `wired` | Container started by core profile (smoke stage 1); graph data plane not queried in smoke |
| 22 | Qdrant semantic memory | `wired` | Container started by core profile; vector data plane not queried in smoke |
| 23 | PostgreSQL / Redis (Compose data services) | `wired` | Started via `azark up` in smoke stage 1; no SQL/Redis probe performed |
| 24 | Nightly hardened Docker sandbox controller | `wired` | `AutonomousNightlyController` + hardened `docker create` args; `tests/core/test_p4_sandbox_wiring.py`. Docker-daemon container creation not executed in smoke (stage 5 used bwrap) |
| 25 | Perception guard (kill-switch, audit chain, sensors) | `wired` | `api/v1/perception_router.py` + BFF routes + CLI; `tests/core/test_p5_perception_*.py` (CI #39). Live sensor capture not probed in smoke |
| 26 | ACIE skill crystallizer/catalog + signed promotion | `wired` | `api/v1/acie_router.py` + BFF/CLI surfaces; `tests/core/test_p6_acie_*.py` (CI #39). Promotion crypto shares the FounderGate machinery runtime-verified in stage 6, but the ACIE endpoint itself was not driven live |
| 27 | Distillation pipeline (collector/store/evaluator/registry) | `wired` | Routers + CLI `distillation` status wired to `/training/runs`; `tests/core/test_distillation_*.py`, `test_v20_distillation_4b.py` (CI #39) |
| 28 | Full real model-weight distillation training run | `implemented` | Trainer code exists (`core/distillation/trainer.py`); **no full training run has been executed/evidenced** — remains implemented-only |
| 29 | Edge-4B factory/routing | `wired` | `core/distillation/edge_4b_factory.py`; `tests/core/test_v20_edge_4b_routing.py` (CI #39). No live 4B inference in smoke |
| 30 | Voice stack (Speaches container + voice daemon client) | `wired` | Compose `speaches` service + `clients/voice/`; not started in core profile and not probed in smoke (`azark voice` CLI reports container state) |
| 31 | Kiwix offline vault | `wired` | Service + router wired; kiwix unit is outside the core profile and was not exercised in smoke |
| 32 | n8n automation container + MCP wrappers | `wired` | `docker-compose.automation.yml` + MCP server wrappers; container existed (exited) and was not started by the core profile |
| 33 | MCP gateway + tool pinning (TOFU hash pins) | `wired` | `core/mcp/`; defense/pinning suites in CI #39 (`test_azark_cli_v2.py` defense surface) |
| 34 | WebSocket shell sessions | `wired` | `api/v1/websocket_router.py` + BFF handshake; `tests/api/test_websocket*.py`, `test_ws_*.py` (CI #39). Not driven live in smoke |
| 35 | Haven mobile prototype (`haven_mobile/`) | `implemented` (Prototype) | `haven_mobile/` contains 54 files (React Native + Android/iOS project scaffolds, `src/core/llm/`, manifest tests); **no approved model entries, bundled model weights, or end-to-end mobile runtime execution** are verified or present yet |
| 36 | Deployment smoke runner + redacted report | `runtime-verified` | This run: 7/7 PASS (live host-listener + `--unshare-net` proof), exit 0; offline schema/fail-closed tests enforced in CI (`tests/core/test_deployment_smoke_script.py`, 19 tests) |

## Explicitly not runtime-verified

- **Ollama local inference** — provider wired and `:11434` contract checked,
  but Ollama was stopped on this host during smoke (stage 3); AirLLM and
  cloud inference requests were likewise not executed (rows 16–18).
- **Live Neo4j / Qdrant (and Postgres / Redis) data planes** — containers
  start with the core profile; no live reads/writes were probed (rows 21–23).
- **Worker restart recovery** — durable mission queue/worker is wired and
  tested offline, but the worker process was not started or killed/recovered
  during the smoke run (row 12).
- **Hardened Docker Sandbox container execution** — bwrap isolation is
  runtime-verified against a live host listener; the hardened-Docker nightly
  path is wired and unit-tested (row 24).
- **Full Cognitive Learning Loop** — perception, ACIE crystallization,
  bitemporal promotion, and nightly evolution are wired/tested offline, but
  not executed end-to-end as a live closed loop (rows 20, 25–26).
- **Model-weight training / distillation run** — trainer implemented and
  unit-tested; no real weight-training run evidenced (row 28).
- **Haven mobile runtime & weights** — `haven_mobile/` is an implemented
  prototype scaffold (54 files) without approved model entries, bundled
  weights, or end-to-end mobile runtime verification (row 35).
- **Colibri Tier-2 integration** — provider wired into gateway composition,
  but the `:8088` deep endpoint was not running/exercised (row 19).
- **Production frontend visual/UX** — `:3000` liveness only (row 15).

## Reproduction

```bash
# Live smoke (brings the stack up on demand, shuts it down cleanly):
./backend/azark_backend/.venv/bin/python \
  scripts/verify_linux_deployment_smoke.py --shutdown --output /tmp/azark-smoke-report.json

# Offline runner tests (no stack required):
PYTHONPATH=backend/azark_backend ./backend/azark_backend/.venv/bin/pytest \
  backend/azark_backend/tests/core/test_deployment_smoke_script.py \
  backend/azark_backend/tests/core/test_no_production_mocks.py -q
```
