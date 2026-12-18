---
design_system:
  name: AZARK Frontend
  version: 1
  color_format: oklch
  contrast:
    normal_text_minimum: "4.5:1"
    large_text_and_ui_minimum: "3:1"
  typography:
    families:
      latin: Inter
      persian: Vazirmatn
    numeric_features: tabular-nums
    sizes:
      caption: "0.75rem"
      body: "1rem"
      title: "1.5rem"
      display: "2rem"
  spacing:
    base: "4px"
    scale: ["4px", "8px", "12px", "16px", "24px", "32px", "48px", "64px"]
  radii:
    control: "8px"
    card: "12px"
    dialog: "16px"
  components:
    focus_ring: "2px"
    control_height: "40px"
    touch_target_minimum: "44px"
    content_max_width: "80rem"
  colors:
    canvas: "oklch(0.985 0.006 255)"
    surface: "oklch(1 0 0)"
    text: "oklch(0.22 0.025 255)"
    muted_text: "oklch(0.48 0.025 255)"
    border: "oklch(0.88 0.012 255)"
    primary: "oklch(0.55 0.19 255)"
    primary_text: "oklch(0.99 0.004 255)"
    success: "oklch(0.55 0.13 150)"
    warning: "oklch(0.68 0.15 75)"
    danger: "oklch(0.53 0.2 25)"
---

# AZARK Frontend Design Governance

## Overview

Use this file as the canonical visual contract for frontend changes. Prefer
existing domain components and tokens over one-off styling. Visual polish must
not alter authorization, data ownership, or fail-closed behavior.

## Colors

Use the OKLCH tokens above through semantic CSS variables. Verify text contrast
at WCAG 2.2 AA: at least 4.5:1 for normal text and 3:1 for large text and
meaningful non-text UI. Do not communicate status by color alone; pair color
with text, iconography, or shape. Check contrast in both light and dark themes.

## Typography

Use Vazirmatn for Persian and Inter for Latin text, with platform sans-serif
fallbacks. Enable tabular numbers for metrics, timers, and aligned values.
Preserve readable line lengths and do not shrink body copy to fit a layout.
Custom Tailwind v4 font-size utilities such as `text-display` must be registered
under `@theme` and included in `extendTailwindMerge` so valid utilities are not
incorrectly removed during class merging.

## Layout

Build responsive layouts from the 4px base and 8px rhythm. Use CSS logical
properties (`margin-inline`, `padding-inline`, `inset-inline`) rather than
left/right assumptions. RTL and LTR must preserve the same hierarchy, controls,
keyboard order, and information density; mirror directional icons only when
their meaning is directional. Keep interactive targets at least 44px where
practical and content within the maximum width token.

## Elevation & Depth

Prefer borders and restrained surface contrast before shadows. Reserve stronger
elevation for dialogs, menus, and overlays; avoid stacked glow, blur, and shadow
effects that reduce legibility or obscure focus indicators.

## Shapes

Use the radius tokens consistently: controls, cards, and dialogs each have a
defined role. Keep focus rings visible, high-contrast, and unclipped. Do not use
decorative shape changes to imply a different interaction state.

## Components

Prefer accessible shared components with explicit props and states. Keep API,
React Query, and domain state in hooks or services, not presentation components.
Every loading, empty, error, disabled, and success state must be intentional.
Use semantic elements, labels, keyboard interaction, reduced-motion support,
and axe-core checks against WCAG 2.2 AA.

Compile token changes through Tailwind v4 `@theme`; do not rely on arbitrary
class values as a substitute for governed tokens. Update `extendTailwindMerge`
when adding custom font-size groups so valid typography utilities survive
merging. Use component-level visual regression tests for changed states.

## Do's and Don'ts

- Do validate contrast, keyboard access, focus visibility, and both text
  directions before requesting review.
- Do preserve locked hook and props contracts during a visual redesign.
- Do use one motion system and one chart system per domain slice.
- Do not put business logic, fetches, or authorization decisions in JSX.
- Do not remove safe-area, reduced-motion, or responsive behavior for a
  screenshot-only improvement.
- Do not place Persian-script text in chat components; their zero-Persian
  invariant is enforced independently of this design system.
