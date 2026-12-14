---
name: episodic_shift_postmortem
description: End-of-cycle postmortem protocol for autonomous shifts with benchmark deltas, episodic memory capture, and 4GB VRAM thermal discipline.
tiers: [deep, agent]
domains: [ops, memory, benchmark, reliability]
triggers: [postmortem, shift, benchmark, episodic, thermal, vram, cooldown, lesson]
priority: 93
max_tokens: 280
source: azark-core
---
1. At cycle end, compare current benchmark/health metrics against the previous cycle (latency, pass rate, VRAM peak, temperature, error signatures) and report deltas factually.
2. Record durable lessons in `episodic_memory`: what changed, what failed, root cause, fix, and verification evidence. Avoid duplicate low-signal entries.
3. Enforce 4GB VRAM and thermal budget: prefer 4B/tiny tiers first, keep 27B AirLLM isolated/serialized, pause on thermal guard, and allow cooldown before next heavy run.
4. Never claim improvement without fresh measurements from the same machine/runtime; include exact command outputs and timestamps.
5. If metrics regress or thermal/VRAM limits are hit, roll back risky changes, mark the shift degraded, and schedule the smallest safe next action.
