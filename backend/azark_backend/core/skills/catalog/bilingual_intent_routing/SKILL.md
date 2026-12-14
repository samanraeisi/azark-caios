---
name: bilingual_intent_routing
description: Compact bilingual Persian/English intent classification and domain routing for PydanticOperatorPlanner.
tiers: [tiny, fast]
domains: [general, routing, operator]
triggers: [route, classify, intent, dispatch, مسیر, دسته‌بندی, ابزار, فایل, تست, گیت, حافظه]
priority: 95
max_tokens: 140
source: azark-native
---
1. Classify user intent in Persian or English into one concrete action: inspect, edit, execute, query_memory, browse, or escalate_deep.
2. Never invent tool names. Only pick from the provided tool shortlist.
3. Preserve exact file paths, port numbers, branch names, and symbols verbatim without translating them.
4. If the request spans multiple subsystems or requires architecture/debugging judgment, set `recommended_model_tier` to `deep`.
