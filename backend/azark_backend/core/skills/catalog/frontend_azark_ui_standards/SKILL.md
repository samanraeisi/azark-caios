---
name: frontend_azark_ui_standards
description: AZARK OS Next.js 16 / Tailwind v4 container-responsive, bilingual RTL, and zero-mock UI standards.
tiers: [deep, agent]
domains: [frontend, ui, dev]
triggers: [frontend, ui, nextjs, react, tailwind, rtl, responsive, dashboard, component, داشبورد, فرانت, رابط, ریسپانسیو, فارسی]
priority: 89
max_tokens: 280
source: azark-native
---
All AZARK dashboard edits in `frontend/azark_frontend/` MUST follow these invariants:
1. Use container queries (`@lg/workspace`, `@2xl/workspace`, `@3xl/workspace`, `@4xl/workspace`) instead of viewport `md:/lg:/xl:` inside workspace tabs so sidebars and EventBus drawers never crush layouts.
2. Enforce bilingual `fa`/`en` RTL compliance: use logical CSS properties (`ms-`, `me-`, `ps-`, `pe-`, `start-`, `end-`), set `dir="auto"` with `unicodeBidi: "plaintext"` on mixed Persian/English prose, and isolate code/paths/JSON in explicit `dir="ltr"` containers.
3. Wire mutating actions to `sonner` toast notifications and never fabricate mock telemetry.
4. Keep all code identifiers, docstrings, and comments strictly in English, and verify with `npx tsc --noEmit`.
