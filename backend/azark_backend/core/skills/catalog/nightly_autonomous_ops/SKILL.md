---
name: nightly_autonomous_ops
description: RHEL-grade autonomous overnight self-improvement protocol (00:00-08:00) using isolated git branches, offline verification gates, atomic rollback, and thermal safety.
tiers: [fast, deep]
domains: [operator, ops]
triggers: [nightly, overnight, autonomous, rollback, branch, thermal, شبانه, خودکار, رول‌بک, شاخه]
priority: 86
max_tokens: 320
source: azark-native
---

# AZARK Nightly Autonomous Operations Protocol

1. **Strict Branch Isolation (Fail-Closed)**:
   - NEVER modify or commit on `main` or `master`.
   - Every overnight session MUST run exclusively on an isolated branch prefixed with `azark/nightly-` or `azark/bench-`.
2. **Minimal Surgical Patches**:
   - Prefer small, reversible, backward-compatible edits over full rewrites.
   - Never touch `.env`, `.git/`, credentials, or system network configuration.
3. **Offline Verification Gate (Zero Cloud Dependency)**:
   - Before any commit, run `py_compile` on every modified Python file and run targeted `pytest` suites completely offline.
4. **Atomic Rollback & Episodic Learning**:
   - If any test or compile check fails, execute `AutonomousNightlyController.atomic_rollback()` immediately.
   - Record the failure signature into Tri-Hybrid Memory so the same mistake is not repeated in subsequent cycles.
5. **Hardware & Thermal Discipline**:
   - Respect GPU thermal guard (`>= 82°C` pauses execution for cooldown) and keep Ollama `keep_alive` bounded so VRAM stays reclaimable between D2 (`2B/3B`) and D2.5 (`9B`) tiers.
