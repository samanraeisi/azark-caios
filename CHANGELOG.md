# Changelog

Notable project changes are recorded here. Entries describe released or in-progress work and do not imply that experimental features are production-ready.

## Unreleased

- Pending: Tier 2 Colibri live endpoint verification (`:8088`), full 4B production checkpoint distillation run, and Haven mobile runtime artifacts.

## v2.1.0 - 2026-12-27

### Added
- Production-build Playwright E2E and live soak runners as opt-in Phase 4B gates, with isolated test auth/backend state, offline evaluator tests, and ignored local verification reports.
- Explicit Linux GA Core, Windows Beta, and Experimental / Optional release boundaries in the README and topology evidence matrix.

### Verification status
- Phase 4A backup/restore drill and clean-bootstrap report: PASS (see the reports and exact timestamps in `docs/status/SYSTEM_TOPOLOGY_EVIDENCE.md`).
- Phase 4B Playwright E2E: PASS on the existing production frontend build with a generated isolated loopback backend (15 stages, 0 page errors, 0 BFF 5xx; temporary services and auth state cleaned up).
- Phase 4B live service/database soak: **PASS** (`2026-12-27T21:33:21.627781+00:00`, 180s, 19 samples, 57 authenticated requests, 0.00% error rate, unauthenticated overview 401 on all samples; overview p50=192.2ms / p95=210.8ms, voice_status p50=5.2ms / p95=95.0ms, mcp_ping p50=0.94ms / p95=3.2ms; 0 restarts across `azark-backend.service`, `azark-frontend.service`, and `azark-worker.service`; 0 FD growth across all three services; RSS growth: backend +4.37 MiB / frontend 0.0 MiB / worker 0.0 MiB; Postgres active connections stable at 9 with 0 growth).
- Release boundaries unchanged: **Windows Beta** live runtime soak remains pending; **Experimental / Optional** scope (Colibri `:8088`, live layered AirLLM 27B execution, full 4B production-checkpoint training run, live Wayland desktop-perception sensors, and `haven_mobile/`) remains outside the Linux GA Core boundary.

## v2.1.0-alpha.1 - 2026-12-26

Evidence-backed engineering governance, cross-platform CI remediation, and opt-in runtime acceptance milestones (Phases 0–3). See `docs/status/SYSTEM_TOPOLOGY_EVIDENCE.md` for exact component boundaries.

### Added
- Unified on-demand `azark` CLI v4.0 control plane with cross-platform systemd guards and Phase 5/6 status commands.
- Opt-in fail-closed Linux deployment smoke runner (`scripts/verify_linux_deployment_smoke.py`) verifying API startup, isolated BFF owner auth lifecycle, real `bwrap --unshare-net` live-listener isolation, SQLite memory persistence, `FounderGate` dry-run mission execution, and zero-container clean shutdown.
- Opt-in Phase 1 runtime acceptance suite (`scripts/verify_phase1_runtime_acceptance.py`) verifying live Ollama inference via `NexusGateway`, Neo4j + Qdrant persistence, Postgres `MissionWorker` restart durability, hardened Docker sandbox execution, and `UnifiedGPUGovernor` contention leases.
- Opt-in Phase 2 Cognitive Learning Loop verifier (`scripts/verify_phase2_learning_loop.py`) proving end-to-end execution, reflection, PII-scrubbed trajectory & bi-temporal memory, quality gates, single-use Ed25519 `FounderGate` promotion, measurable replay improvement (`0.3333 -> 1.0`), and signed rollback.
- Opt-in Phase 3 Controlled Model Evolution verifier (`scripts/verify_phase3_model_evolution.py`) proving offline 4-bit QLoRA evolution on cached `Qwen/Qwen3-0.6B` (Apache-2.0) under VRAM/thermal guardrails with dataset provenance, baseline/post-training evaluation, non-regression checks, and `FounderGate` promotion/rollback.
- Evidence-backed component classification matrix (`docs/status/SYSTEM_TOPOLOGY_EVIDENCE.md`) separating `runtime-verified`, `wired`, `implemented`, and `roadmap-only` subsystems.

### Fixed
- **Security (P0/P1 Windows & Cross-Platform):** Unified `WorkspaceMountGuard._is_sensitive()` across `/` and `\` separators, hardened `StagedWorkspaceGate` against Windows path traversal and symlink escapes, canonicalized `FounderGate` target scopes to POSIX paths, enforced fail-closed Windows owner-only dataset ACLs, and switched mission candidate writes to byte-exact UTF-8 (`write_bytes`) to prevent LF/CRLF manifest hash mismatches.
- **Durability (P1):** Fixed `PostgresMissionStore` connection pool leak in `core/operator/durable_queue.py` (`_use_connection` context manager) with bounded-pool regression tests enforced in CI.
- **CLI & Learning Polish:** Fixed float GPU temperature parsing in `azark gpu`, aligned `azark up` backend readiness probes with `/api/v1/overview` (`200`/`401` vs `404`), fixed `core/learning/resolution.py` import path, implemented `InMemoryLearningRepository.get_active_knowledge()`, and removed decommissioned legacy model tags (`qwen2.5:3b`, `qwen3.5:2b`) from active Ollama fallback lists.

### Governance & CI
- Enforced GitHub branch protection ruleset on `main` requiring PRs and green checks across `Backend offline tests (ubuntu-latest)`, `Backend offline tests (windows-latest)`, and `Frontend checks` (1,008+ offline backend tests and 110 frontend tests).
