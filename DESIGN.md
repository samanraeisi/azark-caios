---
design_system:
  name: AZARK Frontend (AZARK Jade)
  version: 2
  color_format: hex-with-semantic-css-vars
  colors:
    canvas: "oklch(97.63% 0.0041 157.2)"  # #f5f8f6
    surface: "oklch(100.00% 0 0)"  # #ffffff
    surface_elevated: "oklch(94.95% 0.0083 157.1)"  # #eaf0ec
    surface_subtle: "oklch(96.25% 0.0066 160.1)"  # #eff4f1
    border_subtle: "oklch(84.43% 0.0196 157.8)"  # #c2d0c7
    border_strong: "oklch(58.87% 0.0268 158.7)"  # #708277
    text_primary: "oklch(23.65% 0.0237 162.2)"  # #14221b
    text_secondary: "oklch(42.00% 0.0279 160.6)"  # #405248
    text_muted: "oklch(47.68% 0.0290 159.7)"  # #4f6257
    accent_primary: "oklch(48.34% 0.0855 180.7)"  # #076e61
    accent_warning: "oklch(49.60% 0.1180 58.6)"  # #924e00
    accent_danger: "oklch(50.54% 0.1905 27.5)"  # #b91c1c
    accent_secondary: "oklch(49.07% 0.2412 292.6)"  # #6d28d9
    dark_canvas: "oklch(18.96% 0.0087 169.2)"  # #101513
    dark_surface: "oklch(23.66% 0.0162 168.5)"  # #17211d
    dark_surface_elevated: "oklch(28.30% 0.0209 165.0)"  # #202d27
    dark_accent_primary: "oklch(72.37% 0.1258 180.2)"  # #20bfa9
  contrast:
    normal_text_minimum: "4.5:1"
    large_text_and_ui_minimum: "3:1"
  typography:
    families:
      latin: Inter
      persian: Vazirmatn
      mono: JetBrains Mono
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
    base_token: "0.625rem"
  components:
    focus_ring: "2px"
    control_height: "40px"
    touch_target_minimum: "44px"
    content_max_width: "80rem"
    topbar_height: "56px"
    dock_mobile_height: "44px + env(safe-area-inset-bottom)"
  themes:
    light:
      color_scheme: light
      bg_canvas: "#f5f8f6"
      bg_surface: "#ffffff"
      bg_surface_elevated: "#eaf0ec"
      bg_surface_subtle: "#eff4f1"
      border_subtle: "#c2d0c7"
      border_strong: "#708277"
      text_primary: "#14221b"
      text_secondary: "#405248"
      text_muted: "#4f6257"
      accent_primary: "#076e61"
      accent_primary_foreground: "#ffffff"
      accent_warning: "#924e00"
      accent_danger: "#b91c1c"
      accent_secondary: "#6d28d9"
      sidebar: "#ffffff"
      sidebar_foreground: "#14221b"
      sidebar_primary: "#076e61"
      sidebar_primary_foreground: "#ffffff"
      sidebar_accent: "#eaf0ec"
      sidebar_border: "#c2d0c7"
    dark:
      color_scheme: dark
      bg_canvas: "#101513"
      bg_surface: "#17211d"
      bg_surface_elevated: "#202d27"
      bg_surface_subtle: "#121916"
      border_subtle: "#2a3931"
      border_strong: "#5c7567"
      text_primary: "#edf5f0"
      text_secondary: "#b7c8be"
      text_muted: "#94aa9e"
      accent_primary: "#20bfa9"
      accent_primary_foreground: "#061e1a"
      accent_warning: "#f59e0b"
      accent_danger: "#f87171"
      accent_secondary: "#a78bfa"
      sidebar: "#121916"
      sidebar_foreground: "#edf5f0"
      sidebar_primary: "#20bfa9"
      sidebar_primary_foreground: "#061e1a"
      sidebar_accent: "#17211d"
      sidebar_border: "#2a3931"
---

# AZARK Frontend Design Governance

## Overview

Use this file as the canonical visual and token contract for frontend changes.
Its palette and token definitions match `frontend/azark_frontend/app/globals.css`
for both Light (`:root`) and Dark (`.dark`) AZARK Jade themes. Visual polish
must never alter authorization, data ownership, or fail-closed behavior.

## Colors & Theme Parity

Both Light and Dark themes are first-class citizens driven by semantic CSS
variables (with `.dark` toggled on `<html>` via the pre-hydration bootstrap
script and `ThemeProvider`):

- **Primary Jade Accent**: `#076e61` (Light, `6.15:1` with `#ffffff`) and
  `#20bfa9` (Dark, `7.52:1` with `#061e1a`).
- **Surfaces**: Use `--bg-canvas`, `--bg-surface` (`--surface`),
  `--bg-surface-elevated` (`--surface-elevated`, `--surface-raised`), and
  `--bg-surface-subtle` via Tailwind semantic classes (`bg-canvas`, `bg-surface`,
  `bg-surface-elevated`, `bg-popover`, `bg-card`).
- **Typography & Borders**: Use `--text-primary` (`--foreground`),
  `--text-secondary`, `--text-muted` (`--muted-foreground`), `--border-subtle`
  (`--border`, `--line`), and `--border-strong` (`--input`).
- **Legacy Aliases**: `--accent-cyan`, `--accent-emerald`, `--accent-lime`,
  `--accent-teal`, `--accent-amber`, `--accent-rose`, `--accent-magenta`,
  `--accent-violet`, `--accent-info`, and `--accent-brass` are accurately mapped
  for both `:root` and `.dark` so unmigrated sub-components remain cohesive.
- **No Dark-Only Shell Leakage**: Never hardcode dark-only utility classes
  (`bg-[#0...]`, `bg-[#1...]`, `bg-black`, `text-[#EDEDEF]`, `border-white/*`)
  in shell chrome or workspace cards. The sole intentional dark surface in Light
  mode is the **AZARK Code** PTY terminal emulator viewport (`#0A0A0C`), framed
  by theme-aware drawer chrome.

Verify text contrast at WCAG 2.2 AA: at least `4.5:1` for normal text and
`3:1` for large text and meaningful non-text UI controls. Verified minimums
across all three surfaces in both themes:

- Light theme text tokens: `>= 5.33:1` (primary/secondary/muted/accents).
- Dark theme text tokens: `>= 5.18:1` (primary/secondary/muted/accents).
- Strong UI control borders: `>= 3.81:1` (Light), `>= 3.30:1` (Dark).

Do not communicate status by color alone; pair color with text, iconography, or
shape.

## Typography

Use Vazirmatn for Persian and Inter for Latin text, with platform sans-serif
fallbacks, and JetBrains Mono for code, timestamps, and telemetry. Enable
`tabular-nums` for metrics, timers, and aligned values. Preserve readable line
lengths and never shrink body copy to fit a layout.

## Layout & Responsive Shell

Build responsive layouts from the 4px base and 8px rhythm. Use CSS logical
properties (`margin-inline`, `padding-inline`, `inset-inline`, `border-s`,
`start-*`, `end-*`) rather than left/right assumptions. RTL and LTR must
preserve the same hierarchy, controls, keyboard order, and information density.

- **Top Navigation Bar**: Fixed `56px` height using semantic surface tokens.
  Secondary labels collapse gracefully on narrow viewports to avoid horizontal
  overflow down to `360px` CSS width.
- **Bottom Dock**:
  - Desktop (`>= 640px`): Centered floating capsule inside a layout-reserving
    footer (`bg-surface/95 border-border-strong`), with theme-aware hover/focus
    tooltips and keyboard shortcut hints (`Ctrl+\`` for AZARK Code).
  - Mobile (`< 640px`): Compact full-width bottom navigation bar with
    `env(safe-area-inset-bottom)` safe-area padding and `min-h-[44px]` touch
    targets, zero horizontal overflow, and zero obstruction of the Chat composer
    or terminal controls.
- **Operational Inspector (EventBus)**: Optional, resizable desktop side panel
  clearly labeled as the **System Event Stream / Operational Inspector**,
  honoring Light/Dark tokens and RTL/LTR placement (`border-s`). On viewports
  below `xl`, it opens as a modal drawer (`role="dialog"`, `aria-modal="true"`)
  with Escape handling, focus management, visible focus rings, and an accessible
  close control.

## Elevation & Depth

Prefer borders and restrained surface contrast before shadows. Reserve stronger
elevation (`--az-shadow-menu`, `--az-shadow-dialog`) for dialogs, menus,
floating dock capsule, and overlays. Overlays use `--az-overlay-bg` so Light
mode stays soft and legible without harsh blackouts.

## Focus, Motion & Accessibility

- `:focus-visible` outlines use `2px solid var(--accent-primary)` with
  `outline-offset: 2px` and must stay unclipped in both themes.
- Respect `prefers-reduced-motion: reduce` globally across animations,
  transitions, shimmer, and smooth scrolling.
- Keep interactive targets at least `44px` on mobile/touch layouts.
- Every loading, empty, error, disabled, and success state must be intentional
  with semantic elements, labels, keyboard interaction, and `axe-core` WCAG 2.2
  AA verification.

## Shapes

Use consistent radii across both themes and directions matching `radii:` above:

- Controls, inputs, and buttons: `8px`.
- Cards and workspace panels: `12px`.
- Dialogs and modal drawers: `16px`.
- Base radius token: `0.625rem`, with pill capsules reserved for the floating
  desktop dock and compact status badges.

## Components & Governance

Prefer accessible shared components with explicit props and states. Keep API,
React Query, and domain state in hooks or services, not presentation components.
Compile token changes through Tailwind v4 `@theme inline`, and register custom
font-size, radius, border, and shadow utilities with `extendTailwindMerge` so
class merging never drops semantic styling.

## Do's and Don'ts

- Do validate contrast, keyboard access, focus visibility, and both text
  directions (`fa`/RTL and `en`/LTR) in both Light and Dark themes before
  requesting review.
- Do preserve locked hook and props contracts during a visual redesign.
- Do use one motion system and one chart system per domain slice.
- Do not put business logic, fetches, or authorization decisions in JSX.
- Do not remove safe-area, reduced-motion, or responsive behavior for a
  screenshot-only improvement.
- Do not place Persian-script text in chat components; their zero-Persian
  invariant is enforced independently of this design system.
