---
name: persian_pipeline_qa
description: Verification playbook for local 4B Persian chat quality, language purity, and safe fast-path routing.
tiers: [fast, deep, agent]
domains: [chat, qa, routing, memory]
triggers: [persian, farsi, فارسی, chat, greeting, leakage, think, language, pipeline]
priority: 95
max_tokens: 280
source: azark-core
---
1. Validate Persian responses with real local runtime calls (no mocks). Require `fa_ratio >= 0.75` for Persian prompts and zero `<think>` / chain-of-thought leakage.
2. Confirm bilingual separation: Persian user turns stay Persian; English technical terms remain intact when needed, with no AST/symbol pollution or broken code tokens in natural-language replies.
3. Exercise fast-chat routing for greetings and short conversational turns; ensure operator/plan/tool prompts still route to operator workflows.
4. Verify telemetry and UI health surfaces reflect live backend fields (kernel readiness, Ollama online/model state, VRAM/RAM/CPU, Sentinel egress) with no fabricated fallback states.
5. Record pass/fail evidence with exact commands, observed ratios, and sample outputs; fix regressions before completion.
