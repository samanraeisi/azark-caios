---
trigger: glob
globs: "frontend/azark_frontend/**/*.{tsx,ts,css}"
description: "Mandatory AZARK OS visual, theme, RTL/LTR, accessibility, and frontend architecture invariants."
---

# AZARK OS Frontend UI Invariants

All edits under `frontend/azark_frontend/` MUST obey these non-negotiable constraints:

## 1. Design System & Theme Parity (AZARK Jade)
- Root `DESIGN.md` and `frontend/azark_frontend/app/globals.css` are the canonical visual contract.
- Never introduce hardcoded dark-only hex colors (`bg-[#0...]`, `bg-[#1...]`, `bg-black`, `bg-zinc-9*`, `bg-slate-9*`, `border-white/...`, `text-zinc-100`) on general surfaces, cards, pills, inputs, or drawers.
- Exception: the inner Xterm PTY terminal viewport inside `ShellWorkbench.tsx` may stay dark while its drawer chrome and controls remain theme-aware.
- Always use semantic CSS variables and Tailwind theme tokens (`bg-background`, `bg-surface`, `bg-card`, `bg-popover`, `text-foreground`, `text-muted-foreground`, `border-border`, `bg-primary`, `text-primary`) validated for WCAG 2.2 AA (>= 4.5:1 normal text, >= 3:1 UI controls) in BOTH Light (`#F5F8F6` / `#FFFFFF` / `#087F70`) and Dark (`#101513` / `#17211D` / `#20BFA9`) themes.
- Preserve legacy CSS variable aliases in `:root` and `.dark` unless an explicit usage audit proves safe removal.
- Avoid heavy neon glows, stacked blur, noisy gradients, or decorative motion that harms legibility.

## 2. Layout, RTL/LTR & Responsive Discipline
- Preserve the 5-region Hybrid Workspace contract: `PrimarySidebar` (navigation), single-row `TopNavBar` (global controls), central workspace, optional resizable `Inspector` (EventBus/operational details), and `BottomDock` (quick access/actions).
- Use CSS logical properties (`ms-*`, `me-*`, `ps-*`, `pe-*`, `start-*`, `end-*`, `border-s`, `border-e`, `text-start`, `text-end`) so English LTR and Persian RTL mirror cleanly without visual drift.
- Maintain zero horizontal overflow across `1440px`, `1024px`, `768px`, `390px`, and `360px` viewports.
- Ensure `BottomDock` reserves layout space, uses `env(safe-area-inset-bottom)` on mobile (`< 640px`), and never obscures the Chat composer, terminal controls, dialogs, or scrollbars.
- Keep `:focus-visible` outlines visible and unclipped and respect `prefers-reduced-motion`.

## 3. Component & Runtime Boundaries
- Use existing dependencies only (Next.js 16.2.10, React 19.2.4, Tailwind CSS v4, shadcn/Base UI, Lucide React, Framer Motion, `react-resizable-panels`, XYFlow, Xterm). Do not introduce competing UI or animation libraries.
- Read installed Next.js docs in `frontend/azark_frontend/node_modules/next/dist/docs/` before modifying root layouts, client boundaries, hydration behavior, or scripts.
- Preserve KeepAlive workspace state, URL/tab routing contracts (`handleSelectTab`, `VALID_TABS`), and existing domain hooks.
- Never invent fake operational telemetry, mock model names, or placeholder navigation destinations for unimplemented modules.
- Preserve the zero-Persian-script invariant inside enforced Chat components (`QuickCommands.tsx`, `ChatMessageList.tsx`, `ChatInputBar.tsx`, `ApprovalActionCard.tsx`, and any new Chat input/message primitives).
- Write all inline comments, block comments, and docstrings strictly in professional English.
