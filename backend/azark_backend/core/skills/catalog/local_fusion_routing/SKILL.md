---
name: local_fusion_routing
description: Operational discipline for AZARK Local Fusion on 4GB VRAM, choosing single, cascade, or serialized critique effort before escalating to the 27B teacher.
tiers: [tiny, fast, deep, agent]
domains: [general, routing, operator, ops]
triggers: [fusion, cascade, critique, route, routing, escalate, teacher, student, vram, thermal, local, ادغام, مسیر, ارجاع, دانش‌آموز, استاد, حرارتی]
priority: 92
max_tokens: 260
source: azark-native
---
Operate AZARK Local Fusion as a tiered effort budget on 4GB VRAM:

1. **Single**: Use one local model call with the standard KV-cache for fast, low-latency work. Choose this for single-file reads, status probes, deterministic tool calls, and straightforward edits.
2. **Cascade**: Run a deterministic local pass first, then a cross-family judge before waking the 27B teacher. Wake the teacher only when the judge marks the local draft as insufficient, ambiguous, or high-risk. Never start a cold 27B worker for tasks a warmed 1.7B/4B pass can close.
3. **Serialized Critique**: For high-risk patches, security policy, schema migrations, or unknown root causes, run a serialized draft-critique-revise loop and verify each stage before the next begins.
4. **Escalation Harvest**: When an escalation occurs, record the decision reason and the verified outcome; auto-harvest successful escalations into Distillation traces for later student training.
5. **Hardware Discipline**: Respect the single-GPU serialized worker, the 5-job inference queue, and the 82C thermal guard. Pause rather than silently degrade when thermal or VRAM limits are reached.
