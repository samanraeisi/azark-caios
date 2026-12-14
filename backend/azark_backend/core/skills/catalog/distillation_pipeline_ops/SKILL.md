---
name: distillation_pipeline_ops
description: Teacher-to-student distillation workflow for 4GB VRAM with redaction, rejection sampling, and fail-closed evaluation gates.
tiers: [deep, agent]
domains: [ops, dev, qa, memory]
triggers: [distillation, distill, teacher, student, harvest, traces, jsonl, chatml, dataset, تقطیر, داده]
priority: 93
max_tokens: 320
source: azark-core
---
Operate AZARK distillation as a local, fail-closed pipeline on 4GB VRAM:
1. **Teacher Harvesting**: Use the 27B AirLLM teacher only behind the GPU arbiter/serialized worker. Capture prompt, context, tool traces, and teacher response with domain tags (`persian_chat`, `tool_json`, `code_debug`).
2. **Secret Redaction (Mandatory)**: Redact API keys, tokens, passwords, cookies, private paths, and personal secrets before any trace is stored or exported. Never write raw secrets to JSONL artifacts.
3. **Deterministic Rejection Sampling**: Score each trace with deterministic checks (schema validity, tool-call JSON correctness, Persian quality/format rules, code/debug signal). Accept only traces that pass all domain gates; record rejection reason.
4. **Export**: Produce ChatML JSONL only from accepted, redacted traces. Include metadata (domain, timestamp, teacher/student identifiers, score, hash) for auditability.
5. **Thermal & Promotion Gates**: Pause harvesting on thermal guard (`>= 82C`) and respect VRAM budget. Require AZK-R15 fail-closed evaluation (no mocks, real verification) before any student model promotion; never auto-promote on incomplete evidence.
