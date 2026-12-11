# Slice S11 — World-Class Canvas UI/UX Overhaul (Artifact Studio, Clean HTML/LaTeX/CSV Viewers & Refine Loop)

**Last edited:** 2026-12-11
**Status:** ✅ **Shipped (2026-12-11)** — smart-width/fullscreen `PanelShell`, Artifact Studio toolbar + multi-artifact switcher + version/Diff, clean `HtmlViewer` (viewport/zoom/error banner), Beamer/CSV/Source/Markdown viewers and the selection-to-Refine pill. Tests: `html-viewer.test.tsx`, `panel-shell.test.tsx`, `run-file-panel.test.tsx`, `latex.test.ts`.

## 1. Goal & Measurable Success Criteria

Elevate Kell's right-hand Canvas (`PanelShell`, `RunFilePanel`, `ArtifactView`, `HtmlViewer`, `Latex`, `CsvTable`) from a narrow basic file previewer into a best-in-class dual-pane Artifact Studio on par with Claude Artifacts and ChatGPT Canvas — while staying 100% faithful to Kell's no-stroke tonal elevation design system (`docs/design.md`) and iOS-grade motion grammar (`docs/ios_animation.md`).

1. **Spatial comfort & Focus Mode:** Rich artifacts (`html`, `pdf`, `csv`, `latex`) open at a generous default width (`~52%` viewport, up to `760px`), support smooth drag-resize + double-click snap (`50%` / `65%`), and offer 1-click **Fullscreen Focus Mode** (`Esc` to exit) for presenting HTML slide decks or reviewing IC packs distraction-free.
2. **Zero fake browser chrome:** Replace the cramped macOS traffic-light / disabled Back-Forward chrome in `HtmlViewer.tsx` with clean edge-to-edge rendering, unified header controls (`Fit | Desktop | Tablet | Phone`, Zoom `- / 100% / +`, Reload, Print/PDF, Pop-out), and a non-blocking sandbox script error banner.
3. **Multi-artifact switching & export hand-off:** Users can switch across every output produced in a run (`presentation.html`, `presentation.tex`, `storyboard.md`, `pro_forma_waterfall.csv`, etc.) directly from a compact Canvas artifact switcher without leaving the Canvas, and export via 1-click **Copy**, **Download**, **Print / Save PDF**, or **Open in New Tab**.
4. **Upgrade every format viewer + Refine loop:** Syntax-highlighted `Source` view with line numbers + word-wrap, Beamer frame navigation in `Latex.tsx`, sortable/searchable `CsvTable`, TOC outline for long Markdown docs, `Diff` view across step retries, and text-selection **"Refine / Redo step with note"** hand-off back to the run.

## 2. Non-Goals

* Turning `RunFilePanel` into a full IDE or collaborative multiplayer code editor (`DocPanel` remains separate for editable room documents).
* Relaxing iframe sandbox isolation (`allow-same-origin` must **never** be combined with `allow-scripts`).
* Adding external heavy runtime dependencies (keep syntax highlighting, diffing, and CSV sorting lightweight and fast).

## 3. Component-by-Component Contracts

### 3.1 `PanelShell.tsx` — Smart Default Width, Snap Resizing & Fullscreen Focus Mode
* **Smart default width:** When `wide` is true (or for `html`, `pdf`, `csv`, `latex` artifacts), default to `Math.min(760, Math.round(window.innerWidth * 0.52))` when no user width is saved in `localStorage` (`kell:canvas-width`), keeping `MIN_W = 340` and `MIN_SIBLING = 340`.
* **Double-click divider snap:** Double-clicking `.dg-canvas-resizer` toggles cleanly between `50%` and `65%` viewport width (persisted to `localStorage`).
* **Fullscreen Focus Mode (`fullscreen` prop / internal toggle):**
  * Expand `.dg-canvas-wrap[data-fullscreen="true"]` to fill the viewport (`inset: 0; width: 100vw; z-index: 60`) with `--dg-apple` (`cubic-bezier(0.32, 0.72, 0, 1)`) transition, hiding chat chrome behind it.
  * Pressing `Esc` exits Fullscreen first (never closes the Canvas while in Fullscreen); pressing `Esc` again closes the Canvas.
* **No-stroke styling (`docs/design.md`):** Replace any `1px` outer border on `.dg-canvas` with tonal contrast (`--surface` / `--paper`) + layered `--shadow-card` elevation; keep `.dg-canvas-resizer` as an invisible 8px hit target with a subtle centered pill grab handle that fades in on hover/drag.

### 3.2 `RunFilePanel.tsx` — Unified Header Toolbar, Multi-Artifact Switcher & Version/Diff Tab
* **Compact Artifact Switcher Strip (when a run has ≥2 files/outputs):**
  * Accept optional `files?: ArtifactFile[]` and `onSelectFile?: (file: ArtifactFile) => void` props (wired from the room shell / `WayRunPanel`).
  * Render a sleek, horizontally scrollable zero-stroke pill strip (`presentation.html`, `presentation.tex`, `speaker_notes.md`) directly under the Canvas header so users flip between artifacts with 1 click or `[` / `]` keyboard shortcuts.
* **Header Action Bar (clean, zero-stroke pill controls):**
  * Left: File icon + filename (`presentation.html`) + tonal kind badge (`HTML` / `LaTeX` / `CSV` / `Markdown`) + optional `Made by @<author>` attribution.
  * Center/Right:
    1. Segmented switch: `Rendered | Source` (plus `Diff` when a previous version of the same step output exists from a retry).
    2. **Copy** button (copies raw text/HTML/LaTeX/CSV to clipboard with 1.5s `✓ Copied` feedback).
    3. **Print / PDF** button (for `html`, `markdown`, `latex` — triggers clean print dialog on the rendered artifact / iframe).
    4. **Pop-out** button (opens `html` / `pdf` / `image` in a new tab via Blob URL with `noopener,noreferrer`).
    5. **Download** button (supports both authenticated `/v1/goals/runs/...` artifacts and `inlineText` Blob downloads).
    6. **Fullscreen** toggle button + **Close** (`×`) button.
* **Version Stepper (when a step was retried):**
  * If multiple versions exist for the artifact (`versions?: ArtifactFile[]`), show a compact `< v2 / 2 >` stepper in the header and enable the `Diff` tab (unified green/red line diff via lightweight line-diff helper, reusing `diffLines` from `lib/chat/intake.ts`).

### 3.3 `HtmlViewer.tsx` — Clean Presentation & Page Mode, Viewport Switcher, Zoom & Script Error Banner
* **Remove fake browser chrome:** Delete the disabled Back/Forward arrows, decorative macOS window dots, and fake `kell://...` URL bar.
* **Default to clean edge-to-edge rendering (`mode="page"`):** Let HTML slide decks (`frontend-slides`), IC briefs, and dashboards fill the Canvas cleanly with zero wasted header pixels.
* **Slim Contextual Sub-bar (for HTML artifacts):**
  * **Viewport presets:** `Fit` (default edge-to-edge), `Desktop (1280)`, `Tablet (768)`, `Phone (390)` — smooth width transition (`0.25s var(--dg-apple)`), scaled via `transform: scale(...)` with `transform-origin: top center` when wider than the Canvas.
  * **Zoom controls:** `-` / `100%` / `+` / `Fit` (clamped `50%`–`150%`, throttled via `requestAnimationFrame`).
  * **Reload** button (re-mounts iframe cleanly).
* **Sandboxed Runtime Error Reporting (Security-Preserving):**
  * Keep strict `sandbox="allow-scripts allow-downloads allow-forms"` (NEVER `allow-same-origin`).
  * Inject a tiny `window.onerror` + `unhandledrejection` shim in `pageDoc.ts` that posts `{ type: "kell:canvas-error", message, line }` via `window.parent.postMessage(...)`.
  * When an error arrives, display a non-blocking tonal amber banner at the top of `HtmlViewer` (`Script error: <message> — Switch to Source`) without crashing or hiding the preview.

### 3.4 Format-Specific Viewers (`ArtifactView.tsx`, `Latex.tsx`, `CsvTable`, `Source`)
* **`Source` View:**
  * Render with line numbers (non-selectable gutter), lightweight token highlighting (HTML/XML tags, LaTeX commands, JSON keys, Markdown headings), a **Wrap lines** toggle, and an inline find input (`Filter lines…`).
* **`Latex.tsx` (Beamer & Academic Paper Polish):**
  * Parse `\begin{frame}{Title}` blocks into clean, distinct tonal slide cards (16:9 feel with slide number badge `1 / 12`, bold lead-ins, rendered `booktabs` tables, and KaTeX display/inline math) instead of flattening a Beamer deck into a wall of prose!
  * Add a compact **Outline / Slide Jump** strip when ≥3 frames or sections exist, plus a subtle collapsed disclosure for `\note{...}` speaker notes under each slide.
* **`CsvTable` (Financial & Audit Data Polish):**
  * Sticky table header, clickable column sort (`↑` / `↓`), right-aligned numeric/currency columns (`tabular-nums`), live row search/filter bar, row count pill (`42 rows`), and **"Copy TSV"** button (pastes cleanly into Excel / Google Sheets).
* **`Markdown` Viewer:**
  * Editorial reading width (`max-width: 68ch; margin-inline: auto`), crisp table/callout styling, and a collapsible **Contents** pill when the document has ≥4 `h2`/`h3` headings.

### 3.5 Selection-to-Refine Loop (Canvas → Run)
* When the user selects text inside `Markdown` or `Source` in `RunFilePanel`, show a subtle floating zero-stroke pill (`Refine in step →` / `Copy quote`) positioned above the selection (`transform`/`opacity` GPU transition).
* Clicking `Refine in step →` invokes an optional `onRefineSelection?: (quote: string, fileName: string) => void` callback wired to the room's active step redo/note input or chat composer, pre-filling the quoted excerpt so the user can immediately instruct Kell what to change.

### 3.6 Keyboard Shortcuts & Motion Contract (`docs/design.md` & `docs/ios_animation.md`)
* Shortcuts (ignored while typing inside an `<input>` / `<textarea>`):
  * `Esc`: exit Fullscreen (or close Canvas if not fullscreen).
  * `[` / `]`: previous / next artifact in the run's artifact switcher.
  * `1` / `2` / `3`: switch `Rendered` / `Source` / `Diff`.
  * `f`: toggle Fullscreen Focus Mode (except when focus is inside an HTML iframe capturing keys for slides).
* Zero `1px` borders on buttons, segmented pills, artifact chips, or cards; use `--paper` / `--surface` / `--soft` tonal layering + `--shadow-btn` / `--shadow-card`.
* All animations use `transform` / `opacity` only with `--dg-apple` / `--dg-micro`, disabled cleanly under `prefers-reduced-motion: reduce`.

## 4. Allowed Files

* `routing_kell_frontend/components/chat/PanelShell.tsx`
* `routing_kell_frontend/components/chat/RunFilePanel.tsx`
* `routing_kell_frontend/components/chat/ArtifactView.tsx`
* `routing_kell_frontend/components/chat/HtmlViewer.tsx`
* `routing_kell_frontend/components/chat/pageDoc.ts`
* `routing_kell_frontend/components/chat/Latex.tsx`
* `routing_kell_frontend/components/chat/WayRunPanel.tsx` *(wire `files`, `onSelectFile`, `onRefineSelection`)*
* `routing_kell_frontend/app/chat/chat.css` *(and any Canvas styles in `app/globals.css`)*
* `routing_kell_frontend/tests/run-file-panel.test.tsx`, `routing_kell_frontend/tests/html-viewer.test.tsx` *(new)*, `routing_kell_frontend/tests/latex.test.ts`

## 5. Exit Tests

1. **PanelShell & Fullscreen:** Opening an HTML/LaTeX artifact defaults to wide Canvas (`≥52%` up to `760px` when no width is stored); double-clicking the divider snaps width; Fullscreen expands to `100vw` and `Esc` exits Fullscreen without closing the panel.
2. **Clean HtmlViewer & Security:** Zero fake Back/Forward/traffic-light chrome; `Fit | Desktop | Tablet | Phone` + Zoom controls work smoothly; iframe keeps `sandbox="allow-scripts allow-downloads allow-forms"` (no `allow-same-origin`); a thrown JS error inside the iframe surfaces a non-blocking error banner with a link to `Source`.
3. **RunFilePanel Toolbar & Multi-Artifact Switcher:** Switching between multiple run outputs (`presentation.html`, `presentation.tex`, `speaker_notes.md`) works inside Canvas (`click` and `[` / `]`); **Copy** writes raw source to clipboard with feedback; **Print/PDF** and **Download** work for both server artifacts and `inlineText` outputs.
4. **Format Viewers:** `Latex.tsx` renders `\begin{frame}{...}` Beamer decks as clean slide cards with KaTeX math and collapsible `\note{...}`; `CsvTable` sorts columns, filters rows, and copies TSV; `Source` renders line numbers and word-wrap toggle.
5. **Refine Loop:** Selecting text in Canvas Markdown/Source shows the floating `Refine in step →` pill and forwards the quoted text to `onRefineSelection`.
6. **Build & Design Gate:** `npx tsc --noEmit`, `npx vitest run`, and `npm run build` all pass cleanly; zero `1px` outer strokes on Canvas buttons/cards, and `prefers-reduced-motion` disables transitions.
