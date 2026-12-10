# Design System & Surface Language (`docs/design.md`)

> Single source of truth for visual styling, elevation, buttons, and motion across `routing_kell_frontend/`.
> Motion physics & scroll rules live in [`docs/ios_animation.md`](./ios_animation.md).

---

## 1. Core Palette (`app/globals.css`)

* **Light (Warm Parchment):** `--paper: #F8F6EF`, `--surface: #FFFFFF`, `--ink: #171717`, `--text-2: #55554F`, `--grey: #777773`, `--yellow: #FFD21F` (reserved for primary actions, active focus, and "needs you" accents), `--soft: #FFF1A8`, `--cobalt: #193A70`.
* **Dark (Warm Obsidian):** `--paper: #15140F`, `--surface: #1E1D17`, `--ink: #F1EEE5`, `--text-2: #CFCBC0`, `--grey: #A9A69D`, `--yellow: #FFD21F`, `--soft: #3A3512`, `--cobalt: #9DBEF5`.
* **Typography:** `Bahnschrift` / `Barlow` / `DIN Alternate` (`--font`) for UI and headlines; `Cascadia Mono` / `ui-monospace` (`.mono`) for URNs (`human:`, `goal:`, `tool:`), hashes, and metadata.

---

## 2. No-Stroke / Soft-Elevation Surface Rule (Mandatory)

**Stop boxing UI in `1px` strokes.** Buttons, cards, tabs, and Creator Studio containers must separate from `--paper` through **tonal contrast (`--surface` on `--paper`) and layered soft drop shadows**, never hard borders/strokes.

### Elevation Tokens
```css
:root {
  --shadow-btn: 0 1px 2px rgba(23, 23, 23, 0.08), 0 4px 12px rgba(23, 23, 23, 0.06);
  --shadow-btn-hover: 0 2px 5px rgba(23, 23, 23, 0.11), 0 8px 20px rgba(23, 23, 23, 0.09);
  --shadow-btn-active: 0 1px 2px rgba(23, 23, 23, 0.10);
  --shadow-card: 0 1px 2px rgba(23, 23, 23, 0.04), 0 8px 24px rgba(23, 23, 23, 0.05);
  --shadow-card-hover: 0 3px 8px rgba(23, 23, 23, 0.07), 0 14px 32px rgba(23, 23, 23, 0.08);
}

:root[data-theme="dark"] {
  --shadow-btn: 0 1px 2px rgba(0, 0, 0, 0.45), 0 6px 16px rgba(0, 0, 0, 0.35), inset 0 1px 0 rgba(255, 255, 255, 0.07);
  --shadow-btn-hover: 0 2px 6px rgba(0, 0, 0, 0.55), 0 10px 24px rgba(0, 0, 0, 0.45), inset 0 1px 0 rgba(255, 255, 255, 0.10);
  --shadow-btn-active: 0 1px 2px rgba(0, 0, 0, 0.50);
  --shadow-card: 0 1px 2px rgba(0, 0, 0, 0.35), 0 10px 28px rgba(0, 0, 0, 0.32), inset 0 1px 0 rgba(255, 255, 255, 0.05);
  --shadow-card-hover: 0 4px 10px rgba(0, 0, 0, 0.45), 0 16px 36px rgba(0, 0, 0, 0.42), inset 0 1px 0 rgba(255, 255, 255, 0.08);
}
```

### Rules by Component
1. **Buttons (everywhere — primary, secondary, pill, icon, toolbar):**
   * Remove `border: 1px solid ...` strokes (`border: 0`).
   * Use `background: var(--surface)` (or `--yellow` / `--ink` for primary) + `box-shadow: var(--shadow-btn)`.
   * Hover: `transform: translateY(-1px)` + `box-shadow: var(--shadow-btn-hover)` on `--dg-micro`.
   * Active: `transform: scale(.97)` + `box-shadow: var(--shadow-btn-active)`.
2. **Creator Studio (`/studio`) & Content Cards:**
   * Remove nested box strokes (`border: 1px solid var(--rule)`) on `.st-nav`, `.st-rail-links`, `.st-canvas`, `.st-card`, `.st-way-row`, `.st-insp-box`, `.sw-step`.
   * Use calm surface layering (`--surface` over `--paper`) + `box-shadow: var(--shadow-card)` + generous whitespace (`20–28px` padding) instead of outlines.
3. **Where Hairlines Remain Allowed:**
   * Structural page dividers (`border-bottom: 1px solid var(--rule)` on headers/tables).
   * Accessible keyboard focus rings (`:focus-visible { outline: 2px solid var(--cobalt); outline-offset: 3px; }`).
   * Text inputs/textareas while focused or in error state (resting inputs may use soft inset/tonal fills with zero hard stroke).

---

## 3. Motion, Scroll & Accessibility (`docs/ios_animation.md`)

Every new or updated surface must:
1. Inject `springVars()` (`lib/chat/spring.ts`) so `--dg-micro`, `--dg-smooth`, `--dg-bouncy`, and `--dg-apple` (`cubic-bezier(.32, .72, 0, 1)`) drive transitions with `@supports not (transition-timing-function: linear(0, 1))` fallbacks.
2. Use `useSmoothScroll` for scrollable rails/panes and `useSlideHighlight` (`.dg-slide::before`) for tabs/lists — keeping row entrances opacity-only so transformed rows never misplace the measured highlight.
3. Animate **only `transform` and `opacity`** (never `filter: blur(...)` or layout geometry).
4. Include local `@media (prefers-reduced-motion: reduce)` and (for glass) `@media (prefers-reduced-transparency: reduce)` fallbacks.
