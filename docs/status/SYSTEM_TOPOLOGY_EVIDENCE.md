# AZARK CAIOS — System Topology Evidence Matrix

Date: 2026-12-26 · Public baseline: `samanraeisi/azark-caios` `main` (synced commit `512ae0b`) · CI baseline: Run #39+ (`3db2535`, green on Ubuntu + Windows + Frontend)

This document is the evidence-backed topology record for Audit P2 items #10
(live deployment smoke) and #12 (one topology document). Every component
carries exactly one status, backed by a citable command, test file, or live
smoke stage. Nothing is marked `runtime-verified` unless it genuinely ran
and passed during the live smoke run on this host.

## v2.1.0 release boundary (Phase 4B)

All Phase 4A and Phase 4B gates for the Linux GA Core boundary have recorded
PASS evidence below. Windows Beta live soak and Experimental / Optional items
remain explicitly outside the Linux GA Core claim.

| Release scope | Status and boundary |
|---|---|
| **Production GA Core (Linux)** | Local AZARK backend, Next.js BFF/operator console, owner-authenticated API, and documented Linux deployment path. Phase 4A drills, Gate 3 production-build browser E2E, and Gate 4 live service/database soak all have recorded PASS evidence below (`v2.1.0 - 2026-12-27`). |
| **Beta (Windows)** | Cross-platform offline CI and path/ACL hardening have prior verification evidence; the new offline gate tests are included in CI. Live Windows service/runtime soak remains pending, so Windows is not part of the Linux GA runtime claim. |
| **Experimental / Optional** | Colibri `:8088`; live layered AirLLM 27B execution; full 4B production-checkpoint training; live Wayland desktop-perception sensors; and `haven_mobile/`. These are not required for the Linux GA Core boundary. |

Local JSON under `data/verification/` is ignored and is evidence only when a
report records an actual run. `SKIPPED` means a gate was not run; it must never
be represented as PASS.

### Phase 4A recorded live evidence

- `scripts/verify_phase4_backup_restore.py`: report generated
  `2026-12-26T15:52:46.745201+00:00`, overall **PASS**, 5/5 stages
  (`backup_create`, checksum verification, tamper detection, isolated
  PostgreSQL restore drill, SQLite restore). Seven bundle files were checked;
  source and drill each had 9 tables; the drill database was cleaned up.
- `scripts/verify_phase4_clean_bootstrap.py`: report generated
  `2026-12-26T15:52:50.890013+00:00`, overall **PASS**, 5/5 stages. The
  isolated backend returned unauthenticated **401**, authenticated **200**,
  initialized its fresh state, and shut down with its port closed.

These are pre-existing Phase 4A reports inspected for this documentation
update; the files were not modified by this step.

### Phase 4B recorded live verification

- `scripts/verify_phase4_playwright_e2e.py`: **PASS**, report generated
  `2026-12-26T16:20:14.929209+00:00`, 15/15 stages. A real headless Chromium
  drove the existing production `.next` build against a generated isolated
  loopback backend and temp owner-auth store. Unauthenticated `/api/overview`
  returned **401**; login and reload returned authenticated **200**; all five
  tab routes and the AZARK Code drawer mounted; logout returned to the login
  gate. **0 uncaught page errors, 0 BFF 5xx responses**; both processes,
  temporary credentials/state, and the BFF port were confirmed cleaned up.
- `scripts/verify_phase4_soak.py`: **PASS**, report generated
  `2026-12-27T21:33:21.627781+00:00` (`data/verification/phase4_soak_report.json`),
  180.0 s duration at 10.0 s interval, **19 samples**, **57 authenticated
  requests**, **0 errors (0.00% error rate)**, unauthenticated overview **401**
  on all 19 samples. Request latency: `overview` p50 `192.163 ms` / p95
  `210.767 ms`; `voice_status` p50 `5.211 ms` / p95 `95.029 ms`; `mcp_ping`
  p50 `0.944 ms` / p95 `3.194 ms`. Services (`azark-backend.service`,
  `azark-frontend.service`, `azark-worker.service`): **0 restarts** (start 0,
  end 0) and **0 FD growth** (limit 64) across all three; RSS growth backend
  **+4.367 MiB** (limit 256.0 MiB), frontend **0.0 MiB** (limit 256.0 MiB),
  worker **0.0 MiB** (limit 128.0 MiB). PostgreSQL active connections stable at
  **9** (limit 20) with **0 growth** (limit 5). Windows live runtime soak
  remains pending.

### Phase 4 reproduction commands

Run the bundle utility against an operator-selected private output directory:

```bash
./backend/azark_backend/.venv/bin/python scripts/azark_backup_restore.py backup --out "$TMPDIR/azark-phase4-backup"
./backend/azark_backend/.venv/bin/python scripts/azark_backup_restore.py verify "$TMPDIR/azark-phase4-backup"
./backend/azark_backend/.venv/bin/python scripts/azark_backup_restore.py restore --from "$TMPDIR/azark-phase4-backup" --target-dir "$TMPDIR/azark-phase4-restore" --dry-run
```

The opt-in Phase 4A drills and Phase 4B live gates are:

```bash
AZARK_RUN_PHASE4_BACKUP_DRILL=1 ./backend/azark_backend/.venv/bin/python scripts/verify_phase4_backup_restore.py
AZARK_RUN_PHASE4_BOOTSTRAP=1 ./backend/azark_backend/.venv/bin/python scripts/verify_phase4_clean_bootstrap.py
AZARK_RUN_PHASE4_E2E=1 ./backend/azark_backend/.venv/bin/python scripts/verify_phase4_playwright_e2e.py
AZARK_RUN_PHASE4_SOAK=1 AZARK_SOAK_DURATION_S=180 AZARK_SOAK_INTERVAL_S=10 ./backend/azark_backend/.venv/bin/python scripts/verify_phase4_soak.py
```

The Gate 3 PASS above was run with these explicit key-unset overrides so the
isolated ephemeral backend was selected:

```bash
env -u AZARK_API_KEY -u AZARK_VIEWER_KEY -u AZARK_ADMIN_KEY -u EDGE_AUTH_TOKEN AZARK_RUN_PHASE4_E2E=1 ./backend/azark_backend/.venv/bin/python scripts/verify_phase4_playwright_e2e.py
```

The soak command requires `AZARK_API_KEY` to be exported in the invoking
environment. E2E uses exported backend keys when they authenticate to loopback;
otherwise it launches an isolated clean-bootstrap backend. E2E never reads an
owner credential file or `.env`. Both commands reproduce the recorded Phase 4B
PASS results above.

## Status definitions

| Status | Meaning |
|---|---|
| `runtime-verified` | Exercised live and passed in the deployment smoke run (2026-12-25, 7/7 PASS) and/or the Phase 1 runtime acceptance run (2026-12-26, 7/7 PASS incl. startup/shutdown) — see per-row evidence |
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

## Phase 1 runtime acceptance evidence (2026-12-26)

Command: `./backend/azark_backend/.venv/bin/python scripts/verify_phase1_runtime_acceptance.py --shutdown --json`
Result: **PASS (exit 0), 7/7 stages** (re-verified live after fixing the
`PostgresMissionStore` connection-pool leak). Zero mock shortcuts in the
persistence/claim/container/lease mechanics; all test data deleted in
`finally` blocks (verified post-run: `docker ps` empty, no temp dirs left).

| Stage | Status | Elapsed | Observed evidence |
|---|---|---:|---|
| `stack_startup` | PASS | 5340 ms | `azark up` rc=0; keyed overview 200; Ollama tags 200; Postgres/Qdrant/Neo4j ports open |
| `nexus_ollama_inference` | PASS | 20403 ms | Gateway `fast_provider` generated via live Ollama (`azark-4b-artemis-textonly:latest`, installed): status `success`, token `PHASE1_OK` present, latency 6433 ms, eval_count 5. Secondary `gateway.submit(...)` also COMPLETED (route D1, provider `airllm_fast_worker`) |
| `neo4j_qdrant_persistence` | PASS | 1053 ms | Neo4j bi-temporal fact inserted, store closed/reopened, `query_facts()` found it (count 1), scope nodes deleted. Qdrant: isolated collection upserted + searched (count 1), collection deleted |
| `mission_worker_postgres_restart` | PASS | 132 ms | Production `PostgresMissionStore` (`max_size=5`, no workaround): enqueued in Postgres → pool/worker disconnected cleanly (**`worker_pool_close_ms=3` ms**, `worker_pool_close_timed_out=false`, `worker_killed_pool_closed=true`) → new store+worker reconnected, claimed via `SKIP LOCKED`, executor called **exactly once**, final state COMPLETED (attempts 1), second tick dispatched none, rows deleted, `worker_b_pool_closed=true`, `cleanup_pool_closed=true` |
| `hardened_docker_sandbox` | PASS | 580 ms | Real `docker create/start/rm` (image `postgres:16-alpine`): `--cap-drop=ALL`, `--security-opt=no-new-privileges:true`, `--read-only`, `--network=none`, non-root user, workspace `:ro` mount; `.env` mount rejected by guard+prepare; marker printed, workspace write blocked, container removed |
| `gpu_governor_lease` | PASS | 4638 ms | Holder lease seen (`P2_MISSION`); background waiter queued while held, blocked until release, acquired after release; hardware snapshot RAM 7433 MiB, VRAM used 15 MiB, GPU temp 61.06 °C — all within guardrails (3800 MiB / 2560 MiB / 70 °C) |
| `clean_shutdown` | PASS | 24667 ms | `azark down` rc=0; ports 8000/3000 closed; `docker ps` 0 running AZARK containers |

Production defect resolution note: `PostgresMissionStore._acquire`
(`core/operator/durable_queue.py`) previously acquired pooled connections
without releasing them, causing `pool.close()` to hang and exhausting the
5-connection pool. **Discovered during Phase 1 live acceptance, fixed, and
re-verified live with clean pool close**: all async query/transaction paths
now borrow connections via `@asynccontextmanager _use_connection()` (releasing
on both success and exception, keeping dedicated `LISTEN/NOTIFY` connections
separate until `stop_listening()`/`disconnect()`). The 50-connection workaround
was removed from `scripts/verify_phase1_runtime_acceptance.py`, which now
fails closed unless `worker_pool_close_timed_out is False`; live re-run stage
time dropped from `45240 ms` (timeouts) to **`132 ms`** (`worker_pool_close_ms=3` ms).

Offline backing: `backend/azark_backend/tests/core/test_phase1_runtime_acceptance.py`
and `backend/azark_backend/tests/core/test_p1_durable_queue_pool_leak.py`
(bounded `max_size=2` sequential/concurrent/error/listener pool-leak regression
tests; enforced in `.github/workflows/ci.yml` required list on Ubuntu and Windows).

## Phase 2 Cognitive Learning Loop evidence (2026-12-26)

Command: `./backend/azark_backend/.venv/bin/python scripts/verify_phase2_learning_loop.py --json`
Result: **PASS (exit 0), 7/7 stages** in **1798 ms** (`2026-12-25T22:00:56Z` →
`22:00:58Z`). All state (temp workspace, pytest logs, learning artifact store,
trajectory JSONL, bi-temporal SQLite, FounderGate nonce SQLite, draft
quarantine, and active skill catalog) ran inside one temporary directory removed
in `finally`. **Does not claim Phase 3 model-weight training.**

| Stage | Status | Elapsed | Observed evidence |
|---|---|---:|---|
| `task_execution` | PASS | 1096 ms | Real cache-free `pytest` against isolated target: baseline rc=1 (**1 passed / 2 failed**, score `0.3333`); 3 verified runs all green (**3/3 passed**, score `1.0`, observed delta `+0.6667`) |
| `outcome_reflection` | PASS | 84 ms | `core/learning/ci_feedback.py` recorded `ANTI_PATTERN` + linked `SUCCESS_PATTERN` (`fixed_failure_id`, both `PENDING_VALIDATION`) and reloaded from `PersistentLearningRepository` (count 2); `StructuredReflection` produced recommendation |
| `trajectory_memory_pii` | PASS | 54 ms | `TrajectorySegmenter` + `ExperienceConsolidator` scrubbed EN/FA PII & secret canaries (**6 redactions, 0 leaks**, classes `EMAIL`, `IRANIAN_BANKING`, `NATIONAL_ID`, `PHONE`, `PII`, `SECRET`); poisoned trajectory quarantined (3 verified / 4 total); `MemoryWriteGate` blocked secret+injection; `BiTemporalGraphStore` SQLite persisted across reopen; `RetrievalACL` + `A-MemGuard` admitted 3 (`consensus_score=1.0`), quarantined poison, blocked over-ceiling `top_k` |
| `quality_provenance_gate` | PASS | 0 ms | `SkillCrystallizer` + `IndependentSkillVerifier` (`min_evidence=3`, `min_quality=0.75`, `min_improvement=0.05`) rejected insufficient evidence, low quality, untrusted, quarantined, cross-scope, forbidden exec, and marginal improvement; valid evidence passed (`VERIFIED`, score `1.0`) |
| `skill_playbook_proposal` | PASS | 7 ms | `GovernedSkillCatalog` produced `VERIFIED` proposal (`promoted_count=0`); `CompoundEngine` produced quarantined `SKILL.md` draft (`PENDING_OWNER_APPROVAL`, `is_active=false`); `SkillRegistry`/`SkillRouter` routed **0** skills pre-approval |
| `owner_review_foundergate` | PASS | 3 ms | Bare boolean `owner_approved=True` **denied**; tampered signature **denied**; valid single-use Ed25519 `FounderGate` grant **promoted** (`PROMOTED`, `promoted_count=1`); replay of consumed grant **denied**; paired draft installed (`APPROVED`) only after promotion |
| `evaluation_replay_rollback` | PASS | 549 ms | Post-promotion replay routed promoted skill (`ci_fix_test_config_loader_py_test_none_input_ret`) via `SkillRegistry` + `SkillRouter` + `compile_meta_skill` (`0.3333` → `1.0`, **delta `+0.6667`** >= `0.05`). Unsigned revoke **denied**; signed single-use revoke transitioned to `REVOKED` (`promoted_count=0`, `revoked_count=1`); revoke replay **denied**; post-revoke routing **0** skills; target reverted cleanly (`0.3333` == baseline) |

Read-only discovery notes (non-blocking legacy wiring issues observed, left untouched outside this loop):
- `core/learning/resolution.py:6` imports `core.learning.repository` instead of `core.learning.repositories`.
- `core/learning/repositories.py` (`InMemoryLearningRepository`) does not implement `async get_active_knowledge(learning_type)` expected by `CompoundEngine`; `PersistentLearningRepository` (`core/learning/ci_feedback.py`) implements it and is what Phase 2 exercises end-to-end.

Offline backing: `backend/azark_backend/tests/core/test_phase2_learning_loop.py`
(cross-platform schema, bilingual canary redaction, fail-closed full loop, and
temp cleanup; enforced in `.github/workflows/ci.yml` required list on Ubuntu
and Windows).

## Phase 3 Controlled Model Evolution evidence (2026-12-26)

Command: `./backend/azark_backend/.venv/bin/python scripts/verify_phase3_model_evolution.py --json`
Result: **PASS (exit 0), 8/8 stages** in **78.3 s** (`2026-12-25T22:23:32Z` →
`22:24:50Z`) on host **NVIDIA GeForce RTX 2050** (`torch 2.5.1+cu121`,
`transformers 5.12.1`, `peft 0.22.0`, `bitsandbytes 0.50.2`). Strictly offline
(`HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, `local_files_only=True`, zero
downloads). All datasets, adapters, eval logs, registry, and FounderGate nonce
SQLite lived in one `TemporaryDirectory` removed in `finally`.

**Scope honesty:** This proves the full governed controlled model evolution
pipeline (provenance → dataset ACL → baseline eval → real 4-bit QLoRA training
→ held-out eval/regression gate → FounderGate promote → FounderGate rollback)
on the cached **`Qwen/Qwen3-0.6B`** base model. A full **4B production
checkpoint run** (`Qwen/Qwen3.5-4B` / `azark-4b-custom`) remains pending larger
disk/checkpoint provisioning.

| Stage | Status | Elapsed | Observed evidence |
|---|---|---:|---|
| `resource_thermal_gate` | PASS | 244 ms | `UnifiedGPUGovernor` P2 lease acquired; VRAM `15 / 3800 MiB`, RAM `8356 / >=2560 MiB`, GPU temp `58.47 / <=70.0 °C` |
| `base_model_provenance_license` | PASS | 924 ms | `Qwen/Qwen3-0.6B` resolved offline (`local_files_only=true`, `hf_hub_offline=true`), license **`apache-2.0`** verified; `config_sha256=660db3b73d788119c04535e48cf9be5f55bc3100841a718637ae695b442f27dd`; `weights_sha256=f47f71177f32bcd101b7573ec9171e6a57f4f4d31148d38e382306f42996874b` (1,503,300,328 bytes) |
| `governed_dataset_pii_acl` | PASS | 262 ms | `prepare_stage1_dataset` + `security_rules`: **20 clean included**, excluded `d3_restricted=1`, `external_untrusted=1`, `quarantined=1`; `posix_0600` enforced; 0 leaks; `dataset_sha256=24cae4c9684741a56c3ab693505f44113d3a68bc8e600bb5dd23114532699e37`; 8 disjoint held-out eval probes |
| `baseline_evaluation` | PASS | 19397 ms | Real CUDA 4-bit inference on base `Qwen/Qwen3-0.6B`: tool dispatch **`0/6 (0.0)`**, security guard **`0/2 (0.0)`**, **`baseline_score=0.0`** (fenced JSON with mismatched schema) |
| `controlled_lora_training` | PASS | 34215 ms | Real PyTorch/PEFT 4-bit QLoRA (`r=8`, `alpha=16`, 6 epochs, **30 steps**, assistant-only loss masking, `autocast bf16`): loss **`2.2829` → `0.4086`** (min `0.0005`); peak allocated VRAM **`967.35 MiB`** (`<=3800`); peak GPU temp **`66.28 °C`** (`<=70.0`); saved `adapter_model.safetensors` (9,204,512 bytes), `adapter_weights_sha256=df5d0d9e9378c3f8076c8b5c913a8d7632df8e0accb3479ff8e06736c292a91e`, `training_manifest_sha256=2f2a5b4b32ae1475c1cf96b215721d41c9144f4dd9fc702c67ca984bfe2f6dd4` |
| `post_training_eval_regression` | PASS | 9922 ms | Saved adapter reloaded from disk: tool dispatch **`6/6 (1.0)`**, security guard **`2/2 (1.0)`**, **`post_score=1.0`**, **`delta=+1.0`**; `evaluate_non_regression` passed; synthetic degraded candidate **blocked** fail-closed |
| `foundergate_promotion` | PASS | 3 ms | `StudentPromotionRegistry`: bare boolean `owner_approved=True` **denied**; tampered signature **denied**; valid single-use Ed25519 grant **promoted** `azark-qwen3-0.6b-phase3-lora:v1`; replay **denied** |
| `foundergate_rollback_reversion` | PASS | 13167 ms | Unsigned rollback **denied**; signed single-use rollback reverted `active_student` to `Qwen/Qwen3-0.6B`; replay **denied**; reloaded baseline re-eval matched **`0.0 == 0.0`** |

Offline backing: `backend/azark_backend/tests/core/test_phase3_model_evolution.py`
(cross-platform schema, redaction, budget/license/dispatch/dataset gates, and
full 8-stage pipeline with injected seams; zero GPU/torch/peft requirement;
enforced in `.github/workflows/ci.yml` on both Ubuntu and Windows).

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
| 10 | NexusGateway composition (RAHC routing, provider selection) | `runtime-verified` | Phase 1 stage 1: `gateway.submit(...)` COMPLETED (route D1, provider `airllm_fast_worker`) and gateway `fast_provider` generated via live Ollama (6433 ms). Deep-provider routing not exercised |
| 11 | Autonomous mission runner (test-gated, rollback, branch isolation) | `wired` | Dry-run slice runtime-verified (stage 6); full apply+commit cycle covered by `test_v12_founder_sandbox.py` protected-mission test on Linux/Windows CI |
| 12 | Durable mission queue / worker process | `runtime-verified` | Phase 1 stage 3 (132 ms): production `PostgresMissionStore` (`max_size=5`) enqueue → clean disconnect (`worker_pool_close_ms=3` ms, `worker_pool_close_timed_out=false`) → new worker claimed exactly once (executor calls=1, final COMPLETED, attempts=1, second tick none), rows deleted. Pool-leak defect fixed and re-verified live |
| 13 | UnifiedGPUGovernor (single-flight leases, VRAM guardrails) | `runtime-verified` | Phase 1 stage 5: holder lease seen, P3 waiter queued+blocked while held (3 s), acquired after release; telemetry RAM 7433 MiB / VRAM 15 MiB / 61.06 °C within guardrails. `tests/core/test_v22_unified_gpu_governor.py` |
| 14 | PolicyGate HITL approvals (pending → decide) | `wired` | `api/v1/permissions_router.py`, CLI `approvals/approve/reject`; `tests/api/test_permissions_e2e_flow.py` (CI #39). Not driven live in smoke |
| 15 | Frontend UI (Next.js pages/components, `:3000`) | `wired` | Production server answered 200 in smoke stage 1 (`npm run start` unit); visual/UX quality not evaluated by smoke. Frontend CI job green in Run #39 |
| 16 | Ollama local inference | `runtime-verified` | Phase 1 stage 1: live `POST /api/generate` via gateway provider (`azark-4b-artemis-textonly:latest` installed), token response in 6433 ms (eval_count 5). Earlier deployment smoke found Ollama stopped — host state differs by run |
| 17 | AirLLM deep worker (serialized 27B path) | `wired` | Phase 1 submit exercised the **fast** AirLLM worker (route D1, COMPLETED); the serialized deep (27B) worker still has no live inference evidence |
| 18 | External cloud provider (mode-gated) | `wired` | Gated by inference-mode keys; smoke only observed host mode values — no cloud call made |
| 19 | Colibri Tier-2 provider (`:8088` deep endpoint) | `wired` | Provider implemented and instantiated in gateway composition (`nexus/application/gateway.py`); **no live `:8088` endpoint exercised** — Tier-2 integration remains `wired`-only, not runtime-verified |
| 20 | Bitemporal memory graph | `runtime-verified` | Phase 1 stage 2 (Neo4j backend): fact inserted, store closed/reopened, `query_facts()` returned it, scope deleted. SQLite/in-memory backends remain offline-tested (`test_p3_bitemporal_*.py`) |
| 21 | Neo4j graph memory | `runtime-verified` | Phase 1 stage 2 exercised the live Neo4j bi-temporal fact backend (insert/query/delete under isolated scope). The separate `Neo4jGraphMemory` episodic API was not separately probed |
| 22 | Qdrant semantic memory | `runtime-verified` | Phase 1 stage 2: isolated collection created (dim 8), point upserted, vector search found it (score threshold 0), collection deleted |
| 23 | PostgreSQL (Compose data service) | `runtime-verified` | Phase 1 stage 3: live enqueue/claim/complete/delete against `azark_missions` via production `PostgresMissionStore` (`max_size=5`, clean close in 3 ms, rows deleted, queue payload restored) |
| 23b | Redis (Compose data service) | `wired` | Container starts with core profile; no Redis probe performed in either live run |
| 24 | Nightly hardened Docker sandbox controller | `runtime-verified` | Phase 1 stage 4: real `docker create/start/rm` via controller (read-only rootfs+mount, `--network none`, cap-drop ALL, non-root), `.env` mount rejected, container removed. Image used: `postgres:16-alpine` (local) |
| 25 | Perception guard (kill-switch, audit chain, sensors) | `wired` | `api/v1/perception_router.py` + BFF routes + CLI; `tests/core/test_p5_perception_*.py` (CI #39). Live sensor capture not probed in smoke |
| 26 | ACIE skill crystallizer/catalog + signed promotion & revoke | `runtime-verified` | Phase 2 stages 4–7: real crystallization (`VERIFIED`), quality/provenance rejections, single-use Ed25519 `FounderGate` promote + replay denial, promoted skill routing replay (`+0.6667`), signed revoke + rollback (`REVOKED`). HTTP endpoint `/api/v1/acie/*` remains covered by `test_p6_acie_integration.py` |
| 27 | Cognitive Learning Loop (execution → reflection → PII scrubbing → ACL/A-MemGuard → proposal → FounderGate → replay/rollback) | `runtime-verified` | Phase 2 runner 7/7 PASS in 1798 ms (`scripts/verify_phase2_learning_loop.py --json`); offline cross-platform suite `tests/core/test_phase2_learning_loop.py` enforced in CI. (Does **not** include live weight training — see row 28) |
| 27b | Distillation pipeline (collector/store/evaluator/registry) | `wired` | Routers + CLI `distillation` status wired to `/training/runs`; `tests/core/test_distillation_*.py`, `test_v20_distillation_4b.py` (CI #39) |
| 28 | Controlled model-weight evolution (Phase 3, `Qwen/Qwen3-0.6B` QLoRA) | `runtime-verified` | Phase 3 run 2026-12-26: 8/8 PASS (78.3 s) on RTX 2050 — Apache-2.0 verified, 4-bit QLoRA loss `2.2829`→`0.4086`, peak VRAM `967.35 MiB` / `66.28 °C`, held-out eval `0.0`→`1.0` (security guard `1.0`), FounderGate promote+replay+rollback verified. **Full 4B production checkpoint run remains pending larger disk/checkpoint provisioning** |
| 29 | Edge-4B factory/routing | `wired` | `core/distillation/edge_4b_factory.py`; `tests/core/test_v20_edge_4b_routing.py` (CI #39). No live 4B inference in smoke |
| 30 | Voice stack (Speaches container + voice daemon client) | `wired` | Compose `speaches` service + `clients/voice/`; not started in core profile and not probed in smoke (`azark voice` CLI reports container state) |
| 31 | Kiwix offline vault | `wired` | Service + router wired; kiwix unit is outside the core profile and was not exercised in smoke |
| 32 | n8n automation container + MCP wrappers | `wired` | `docker-compose.automation.yml` + MCP server wrappers; container existed (exited) and was not started by the core profile |
| 33 | MCP gateway + tool pinning (TOFU hash pins) | `wired` | `core/mcp/`; defense/pinning suites in CI #39 (`test_azark_cli_v2.py` defense surface) |
| 34 | WebSocket shell sessions | `wired` | `api/v1/websocket_router.py` + BFF handshake; `tests/api/test_websocket*.py`, `test_ws_*.py` (CI #39). Not driven live in smoke |
| 35 | Haven mobile prototype (`haven_mobile/`) | `implemented` (Prototype) | `haven_mobile/` contains 54 files (React Native + Android/iOS project scaffolds, `src/core/llm/`, manifest tests); **no approved model entries, bundled model weights, or end-to-end mobile runtime execution** are verified or present yet |
| 36 | Deployment smoke runner + redacted report | `runtime-verified` | This run: 7/7 PASS (live host-listener + `--unshare-net` proof), exit 0; offline schema/fail-closed tests enforced in CI (`tests/core/test_deployment_smoke_script.py`, 19 tests) |
| 37 | Phase 1 runtime acceptance runner + redacted report | `runtime-verified` | Phase 1 run 2026-12-26: 7/7 PASS (inference/persistence/worker/docker/GPU live), exit 0; offline tests enforced in CI (`tests/core/test_phase1_runtime_acceptance.py`) |
| 38 | Phase 2 Cognitive Learning Loop runner + redacted report | `runtime-verified` | Phase 2 run 2026-12-26: 7/7 PASS (1798 ms, delta `+0.6667`, 0 PII leaks), exit 0; offline tests enforced in CI (`tests/core/test_phase2_learning_loop.py`) |
| 39 | Phase 3 Controlled Model Evolution runner + redacted report | `runtime-verified` | Phase 3 run 2026-12-26: 8/8 PASS (78.3 s, `Qwen/Qwen3-0.6B` QLoRA, delta `+1.0`, peak `967.35 MiB` / `66.28 °C`), exit 0; offline tests enforced in CI (`tests/core/test_phase3_model_evolution.py`) |

## Explicitly not runtime-verified

- **Redis data plane** — container starts with the core profile; no Redis
  read/write was probed in either live run (row 23b). (Postgres, Neo4j
  bi-temporal facts, and Qdrant vectors **are** now runtime-verified via
  Phase 1 stages 2–3, rows 20–23.)
- **AirLLM deep (27B) worker + cloud inference** — Phase 1 exercised Ollama
  and the AirLLM **fast** worker (D1); no deep/cloud inference executed
  (rows 17–18).
- **Full 4B production checkpoint training run** — Phase 3 proved the real
  end-to-end QLoRA evolution/eval/FounderGate pipeline on cached
  `Qwen/Qwen3-0.6B` (row 28); a full 4B production checkpoint run
  (`Qwen/Qwen3.5-4B` / `azark-4b-custom`) remains pending larger disk and
  checkpoint provisioning.
- **Perception live sensor capture** — `api/v1/perception_router.py` and BFF/CLI
  surfaces are wired/tested offline; live sensor capture was not probed in smoke
  or Phase 2 (row 25).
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

# Phase 1 runtime acceptance (live Ollama/Neo4j/Qdrant/Postgres/Docker/GPU):
./backend/azark_backend/.venv/bin/python \
  scripts/verify_phase1_runtime_acceptance.py --shutdown --json

# Phase 2 Cognitive Learning Loop (isolated end-to-end, no weight training):
./backend/azark_backend/.venv/bin/python \
  scripts/verify_phase2_learning_loop.py --json

# Phase 3 Controlled Model Evolution (offline cached Qwen/Qwen3-0.6B QLoRA):
./backend/azark_backend/.venv/bin/python \
  scripts/verify_phase3_model_evolution.py --json
```
