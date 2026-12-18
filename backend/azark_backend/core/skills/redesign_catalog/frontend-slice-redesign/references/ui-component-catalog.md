# UI Component Catalog

Fourteen curated sources, grouped by role. This is a selection index, not a
dependency mandate; verify licensing, maintenance, accessibility, bundle
impact, and compatibility before adoption.

## Core & AI Elements

| Library | Best fit | Selection note |
| --- | --- | --- |
| [shadcn/ui](https://ui.shadcn.com/) | Composable accessible primitives | Includes AI Elements such as `ai-elements/base/chain-of-thought`; inspect local source first. |
| [AI Elements](https://ai-sdk.dev/elements) | AI message, tool, and reasoning UI | Use only for an AI-specific interaction absent from current components. |
| [Kibo UI](https://kibo-ui.com/) | Specialized composable interface blocks | Select individual components; avoid importing a second design system. |
| [Matos UI](https://matos-ui.com/) | Focused interface patterns | Verify keyboard and screen-reader behavior before use. |
| [Smooth UI](https://smoothui.dev/) | Pagination and morph-icon patterns | Use its pagination or morph-icon example selectively. |

## Motion & Micro-interactions

| Library | Best fit | Selection note |
| --- | --- | --- |
| [Motion Primitives](https://motion-primitives.com/) | Progressive blur and restrained motion | One motion stack per slice; respect reduced motion. |
| [Animate UI](https://animate-ui.com/) | Radix toggle-group interaction | Keep Radix semantics and keyboard behavior intact. |
| [Magic UI](https://magicui.design/) | Marquee decoration | Avoid moving or auto-scrolling essential content. |
| [Aceternity UI](https://ui.aceternity.com/) | Animated modal patterns | Prefer accessible dialog primitives; avoid competing modal stacks. |

## Data Viz, Heatmaps & Dashboard Inputs

| Library | Best fit | Selection note |
| --- | --- | --- |
| [EvilCharts](https://evilcharts.com/) | ECharts-based visualizations | Use when ECharts is already the chosen chart engine. |
| [Reaviz](https://reaviz.dev/) | React-native data visualization | Do not add alongside another chart stack in the same slice. |
| [Tremor](https://tremor.so/) | Dashboard inputs and calendar | Reuse existing project inputs first. |
| [ssych Market Heatmap](https://ssych.com/library/market-heatmap) | Market-style heatmap | Validate non-color encodings and keyboard alternatives. |
| [Heatmap UI](https://heatmapui.dev/) | Heatmap components | Pick one heatmap source; do not combine competing chart systems. |

## Anti-bloat rules

1. Prefer already-installed project primitives and native HTML.
2. Select at most one library for a capability within a domain slice.
3. Never combine competing motion stacks or chart engines in one slice.
4. Require a small-bundle, accessibility, RTL, and maintenance rationale before
   adding a dependency.
