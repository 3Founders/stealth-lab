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


---

## 4. Creator Tool, Script, MCP & Model Onboarding (Zero-Friction Authoring)

A creator authoring a Way in `procedure.md` or `/studio` must never have to leave the editor, paste raw API keys into Markdown, or memorize reverse-DNS UUIDs to wire scripts, MCP servers, HTTPS/REST endpoints, or models.

### 4.1 Two-Layer Tool Naming & Catalog Discovery
- **Human-friendly layer (`procedure.md` & `/studio`):** Single-colon aliases (`tool:exa/web_search_exa`, `tool:<slug>/<action>`). Never expose raw UUIDs (`tool://<uuid>/...`) in authored procedures when a clean slug or catalog name exists.
- **Canonical pinned layer (Kell Gateway & `htn-kernel`):** Every call resolves to a `tool_registrations` row (`manifest_sha256` + `tool_manifest_pins` + host-bound encrypted credentials) or an unambiguous `tool_cards` server (`ai.exa/exa`). Collisions return exact disambiguation choices rather than failing silently.
- **Public machine-readable discovery for external AI assistants (ChatGPT, Gemini, Claude, Cursor):**
  - `GET /v1/tools/catalog?q=<query>&limit=12` — searches Kell's 20,000+ live `tool_cards` catalog.
  - `GET /v1/models/catalog?q=<query>&limit=25` — serves Kell's built-in `SEED` models, platform defaults, and non-OpenRouter provider presets (no OpenRouter dependency).
  - `GET https://kell.org.in/llms.txt` — concise `llms.txt` index pointing external AI assistants to both catalog endpoints, `procedure.md` / `goal.md` syntax, script hosting rules, `(image)` multimodal input syntax, and optional `## Example` sample inputs.

### 4.2 Inline Probe & Register in `/studio` (`LocatorField.tsx`)
When a creator pastes any `https://...` URL into a step's `Tool / MCP` field in `/studio`:
1. **Probe (`POST /v1/tools/probe`):** Auto-detects Remote MCP (`tools/list`), OpenAPI/Swagger JSON/YAML, or Plain REST / Webhook, and returns the discovered tool names immediately.
2. **Inline Auth Mode Selector:**
   - `Public / No auth` (`visibility: "public"`, `pricing_model: "free"`)
   - `Buyer brings key / OAuth` (`visibility: "public"`, `pricing_model: "byo_only"`)
   - `Creator seals key` (`visibility: "public"`, `pricing_model: "free"` + masked API key sealed immediately via `POST /v1/tools/{id}/credentials` — never written into `procedure.md`)
3. **Inline Async 202 Toggle:** `Sync` vs `Async 202 (long-running poll)` (`execution_mode: "sync" | "async_poll"`) for slow render/media/deep jobs.
4. **Plain REST / Webhook Fallback:** When a pasted HTTPS URL has no MCP manifest or OpenAPI spec, the inline card exposes a compact `Action name + description` form that registers `kind: "https"` with `manual_tools` and pins it in `tool_manifest_pins` (with `auto_approve: true` for the owner's own registration).
5. **1-Click Attach:** Registers, pins, seals credentials (if supplied), and rewrites the step locator in place to `tool:<slug>/<action>`.

### 4.3 Scripts, Images, and `/account/tools` Presets
- **Scripts:** Hosted publicly on GitHub, GitHub Gist, GitLab, or Google Drive (`- locator:`), auto-normalized to raw code, executed in isolated sandboxes (`- network: deny-all | github | public_only`, `- sandbox: agent37 | modal | e2b | daytona`).
- **Multimodal Image Inputs:** Declared via `(image)` or `(file:.png,.jpg,.jpeg,.webp,.gif)` in `- needs:`, stored with real image MIME types, and forwarded by `htn-kernel` (`NativeHal::run_model`) as OpenAI-compatible `image_url` content parts.
- **1-Click Tool Presets (`/account/tools`):** Exa AI, Parallel, Monid, Composio MCP Gateway, Hugging Face MCP, GitHub MCP, Slack, Linear, Notion, Google Drive, and Explee API.

### 4.4 Acceptance Criteria
1. `GET /v1/models/catalog` returns `HTTP 200` with Kell's `SEED` models & provider presets (without OpenRouter).
2. `GET /llms.txt` returns `HTTP 200` (`text/plain`) referencing `/v1/tools/catalog`, `/v1/models/catalog`, and exact `procedure.md` syntax.
3. `POST /v1/tools/registrations` accepts `manual_tools` + `auto_approve` for plain HTTPS REST/webhook tools, enforces `url_guard`, pins `tool_manifest_pins`, and passes `verify_call`.
4. `/studio` `LocatorField` renders inline **Probe**, discovered tool chips, Auth Mode selector, Async 202 toggle, and Plain REST fallback with zero `1px` outer strokes (`docs/design.md`) and `--dg-apple` transitions (`docs/ios_animation.md`).

---

## 5. Tool Slice & Creator Studio Upgrades (Public Catalog, Keyless Web, LaTeX Sandbox, Declared Outputs)

### 5.1 Backend — Public Catalog Publishing & Keyless Web
1. **Built-in keyless `Kell Web` tool (`GET/POST /v1/tools/web`, `app/services/web_tools.py`):**
   - `web_fetch` (direct fetch + Jina Reader Markdown fallback, `url_guard`-checked) and `web_search` (DuckDuckGo Lite + Jina Search fallback), registered & approved as a `public`, `free` platform tool (`tool:web/web_fetch`, `tool:web/web_search`).
2. **Union creator-published public tools into `GET /v1/tools/catalog`:**
   - Query `tool_registrations` where `visibility = 'public' AND approved_at IS NOT NULL AND disabled_at IS NULL` alongside `tool_cards`, prioritizing Kell-verified / creator-published tools at the top of search results.
3. **Public creator models in `GET /v1/models/catalog`:**
   - Expose `visibility: "private" | "public"` on `POST /v1/account/models/listings` (`custom_model_listings.visibility`) and union active `public` custom model listings into `GET /v1/models/catalog`.
4. **Sandbox LaTeX runtime & `/out` artifact capture (`app/services/sandbox_providers.py`):**
   - Auto-detect LaTeX compilation scripts (`pdflatex` / `tectonic` / `xelatex` / `lualatex` in script source) and run them on Modal's LaTeX-capable image (`texlive-latex-base` + `texlive-latex-extra` + `texlive-fonts-recommended`) when Modal is configured.
   - Capture files written to `/out/*` (up to 4 files, max 4 MB each, base64-encoded in `artifacts`) so generated PDFs (`Exam_Guide.pdf`, `Material_Review.pdf`) are returned cleanly.
5. **Strict step-output naming (`goal_submission_steps.produces` → `room_runs.py`):**
   - Preserve each step's declared `- outputs:` identifier in `room_runs.py` alongside `step_N` so downstream `$.<name>` references resolve natively on the blackboard.

### 5.2 Creator Studio (`/studio`) Upgrades
1. **Public / Private catalog toggle in inline Probe & Register (`LocatorField.tsx`):**
   - Allow creators to publish probed MCP/OpenAPI/REST tools directly into the public catalog (`Private` | `Public (list in catalog)`) without leaving Studio.
2. **Pinned zero-key built-in quick chips:**
   - Pin `tool:web/web_search`, `tool:web/web_fetch`, and `tool:github/fetch_github_repo` at the top of the Tool picker.
3. **Google Drive & GitHub script support in the Script tab (`LocatorField.tsx`):**
   - Accept `https://drive.google.com/file/d/...` links cleanly in the Script tab (without false `locatorProblem` errors) and show a resolved sandbox badge (`Google Drive → Python sandbox` / `GitHub Raw → Python sandbox`).
4. **Chunked synthesis guidance in `KELL_WAY_AUTHOR_PROMPT` (`studio-markdown.ts`):**
   - Document `tool:web/web_search` and `tool:web/web_fetch` as zero-key defaults alongside Exa, and recommend splitting large multi-chapter LaTeX/HTML deliverables into parallel chunked steps (`8a`/`8b`, `9a`/`9b`).
