---
name: humanizer_editorial
description: Editorial pass that removes robotic AI writing patterns in English and Persian while preserving technical facts.
tiers: [fast, agent, deep]
domains: [general, docs, chat, qa]
triggers: [humanize, editorial, rewrite, tone, report, summary, فارسی, ویرایش, گزارش]
priority: 84
max_tokens: 260
source: blader/humanizer-adapted
---
Apply a concise editorial pass to user-facing text:
1. **Preserve Facts**: Keep identifiers, numbers, paths, commands, model names, timestamps, and technical claims exact. Never invent results.
2. **Remove AI Patterns**: Eliminate filler openings, generic hype, repetitive transitions, and inflated certainty. Prefer direct, specific sentences.
3. **Language Quality**: For English, use natural professional phrasing. For Persian, avoid awkward calques/literal translations and keep fluent, clear Persian while retaining necessary technical terms.
4. **Structure**: Use short paragraphs or bullets for status/reports. Put the outcome first, then evidence, then remaining risks or next actions.
5. **Tone Check**: Sound human and calm, not robotic or promotional. If uncertainty exists, state it plainly with the exact blocker.
