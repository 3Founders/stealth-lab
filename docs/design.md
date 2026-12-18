# Design System & Surface Language (`docs/design.md`)

> Single source of truth for visual styling, elevation, **Buttons**, **File Upload Regions**, **Text Inputs & Form Fields**, and motion across `routing_kell_frontend/`.
> Motion physics & scroll rules live in [`docs/ios_animation.md`](./ios_animation.md).
> Canonical implementation reference: [`routing_kell_frontend/components/chat/WayRunPanel.tsx`](../routing_kell_frontend/components/chat/WayRunPanel.tsx), [`routing_kell_frontend/components/chat/FilePick.tsx`](../routing_kell_frontend/components/chat/FilePick.tsx), and [`routing_kell_frontend/app/chat/chat.css`](../routing_kell_frontend/app/chat/chat.css).
>
> **Mandatory Usage-Registry Rule:** Whenever you add, reuse, or modify any UI component or design-system style (Buttons, File Upload Regions, Text Inputs / Fields, Cards), you **MUST** list every file and surface where that component or style is used in its corresponding section of this document. Never introduce a new styled control without registering its call sites here so site-wide visual updates stay a single deterministic pass.

---

## 1. Core Palette & No-Stroke Soft-Elevation Rule (`app/globals.css`)

* **Light (Warm Parchment):** `--paper: #F8F6EF`, `--surface: #FFFFFF`, `--ink: #171717`, `--text-2: #55554F`, `--grey: #777773`, `--yellow: #FFD21F` (primary highlight / active / "needs you"), `--soft: #FFF1A8`, `--cobalt: #193A70`.
* **Dark (Warm Obsidian):** `--paper: #15140F`, `--surface: #1E1D17`, `--ink: #F1EEE5`, `--text-2: #CFCBC0`, `--grey: #A9A69D`, `--yellow: #FFD21F`, `--soft: #3A3512`, `--cobalt: #9DBEF5`.
* **No-Stroke Rule:** Remove `1px` borders/strokes from buttons, cards, and Creator Studio containers (`border: 0`). Separate surfaces with tonal layering (`--surface` on `--paper`) and soft drop shadows:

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

---

## 2. Official Button Format (Modelled on `WayRunPanel.tsx`)

All buttons across the application must converge onto the **four canonical roles** established in [`WayRunPanel.tsx`](../routing_kell_frontend/components/chat/WayRunPanel.tsx) (`chat.css:212-228, 261-272, 2485-2492`), upgraded with **no strokes (`border: 0`) + soft drop shadows (`--shadow-btn`)** and `docs/ios_animation.md` micro-spring feedback:

### 2.1 Canonical Button Roles

| Role | Reference Class (`WayRunPanel.tsx` / `chat.css`) | Visual & Layout Contract | Motion Contract (`docs/ios_animation.md`) |
| :--- | :--- | :--- | :--- |
| **Primary CTA** | `.dg-way-start` (`WayRunPanel.tsx:1252,1423,1774,1830`) | Pill (`border-radius: 999px`), `padding: 11px 20px`, `font-size: 15px; font-weight: 500`, **`min-width: 190px; flex-shrink: 0`** (fixed footprint so `"Start"` $\to$ `"Starting…"` never shifts neighbors), `background: var(--ink); color: var(--paper)` (or `--yellow` / `--on-yellow`), **`border: 0; box-shadow: var(--shadow-btn)`**, `:disabled { opacity: .45 }`. | `--dg-micro` transition on `transform` & `box-shadow`; hover `translateY(-1px)` + `--shadow-btn-hover`; active `scale(.97)` + `--shadow-btn-active`. |
| **Secondary / Action Pill (Liquid Glass)** | `.dg-way-swap`, `.st-btn`, `.btn-line`, `.kc-pill`, `.earn-btn-secondary`, `.account-trigger`, `.task-chips button` | Pill (`border-radius: 999px`), `padding: 5px 13px`, `font-size: 13px`, `background: var(--liquid-glass-btn-bg); -webkit-backdrop-filter: var(--liquid-glass-btn-blur); backdrop-filter: var(--liquid-glass-btn-blur); color: var(--text-2)`, **`border: 0; box-shadow: var(--liquid-glass-btn-shadow)`**, hover `color: var(--ink); background: var(--liquid-glass-btn-bg-hover); box-shadow: var(--liquid-glass-btn-shadow-hover)`. | `--dg-micro` transition; hover `translateY(-1px)`; active `scale(.96)`. Falls back to solid `var(--surface)` under `prefers-reduced-transparency: reduce` and `@supports not (backdrop-filter)`. |
| **Segmented / Triad Control** | `.dg-way-triad` + `.dg-way-triad-btn` (`WayRunPanel.tsx` — pause triad & sticky `New run` / `Previous run` `.dg-run-switch`) | Rounded pill track (`padding: 3px; border-radius: 999px; background: var(--surface); border: 0; box-shadow: var(--shadow-btn)`). Active indicator slides via `useSlideHighlight` (`.dg-slide::before`, `background: var(--soft)`). | Sliding pill `240ms var(--dg-apple)`; button hover `translateY(-1px)`, active `scale(.97)`. |
| **Icon / Dismiss Chip Button** | `.dg-way-attached button` (`WayRunPanel.tsx:188`) | Circular (`22px–30px`, `border-radius: 999px`), `border: 0; background: none; color: var(--grey)`, hover `background: var(--soft); color: var(--ink)`. | `--dg-micro` `transform: scale(.94)` on `:active`. |

### 2.2 Complete Inventory of Every Button Surface in `routing_kell_frontend/`

Every file below renders `<button>` controls and must adopt the 4 canonical no-stroke shadow roles above (migrated in `S10`):

* **Chat & Way Room (`components/chat/`):**
  `WayRunPanel.tsx` *(canonical reference — Guided + Workspace `wr-rail.dg-slide`, `.dg-ws-internal-toggle`)*, `StepTraceInspector.tsx` (`chat.css`, `.dg-trace-item`, `.dg-trace-toggle`, `.dg-trace-drawer`, `.dg-wf`, `.dg-wf-rows.dg-slide`, `.dg-wf-row`, `.dg-wf-detail`), `RoomView.tsx`, `RoomRail.tsx`, `RunFilePanel.tsx`, `ArtifactView.tsx`, `PdfViewer.tsx`, `artifact-canvas.css`, `RunName.tsx`, `Composer.tsx`, `DocPanel.tsx`, `CanvasPanel.tsx`, `DesktopPanel.tsx`, `MemoryPanel.tsx`, `SubmitPanel.tsx`, `SettingsDialog.tsx`, `AddAgentDialog.tsx`, `ManageRooms.tsx`, `HamburgerMenu.tsx`, `SearchPalette.tsx`, `NotificationBell.tsx`, `MessageActions.tsx`, `MessageText.tsx`, `FileCard.tsx`, `FilePick.tsx`, `HtmlViewer.tsx`, `Markdown.tsx`, `ModesIntro.tsx`, `OnboardButton.tsx`, `ProfileWidget.tsx`.
* **Ways, Goals, Solutions, Feed Views, Discovery & Trial (`components/way/`, `components/feed/`, `components/solution/`, `components/goal/`, `components/trial/`, `app/task/`, `app/goal/`, `app/goals/`, `app/solution/`, `app/way/`, `app/trial/`):**
  `WayPage.tsx`, `SampleOutputCanvas.tsx`, `WayChat.tsx`, `WayThumbTools.tsx`, `ObjectionDialog.tsx`, `TierLimitBanner.tsx`, `GithubImportDialog.tsx`, `MinimalRunView.tsx` (`minimal-run.css`, `.tr-icon-btn`, `.tr-btn`, `.tr-chip-btn`, `.tr-step`, `.tr-drawer`, `.tr-preview-sheet`), `GoalFeed.tsx` (`feed.css`, `FeedIcons.tsx`, `.kf-ic-btn`, `.kf-nav-pill`, `.kf-more-menu`), `SolutionPage.tsx` (`.kf-rel-arrow`, `.kf-btn-primary`, `.kf-reddit-thread`), `GoalPage.tsx` (`.kf-ranked-row`, `.kf-ranked-actions`, `.kf-hover-preview`, `.kf-thread-drawer`), `DiscriminatedThreadPanel.tsx` (`feed.css`, `.kf-thread-panel`, `.kf-thread-card`, `.kf-thread-input`, `.kn-tabs.kell-slide`), `app/goals/page.tsx` (`.kf-dir-row`, `.kf-dir-rels`, `.kf-ranked-list.kell-slide`), `app/task/page.tsx`, `app/goal/[id]/page.tsx`, `app/solution/[id]/page.tsx`, `app/way/[id]/paid/page.tsx`, `app/trial/page.tsx`, `app/trial/new/page.tsx`.
* **Creator Studio & Submit (`components/studio/`, `components/submit/`):**
  `CreatorStudio.tsx` (`studio.css`, `.st-btn`, `.st-tpl-btn`, `.st-guide-close`), `StudioAssistantDrawer.tsx` (`studio.css`, `@assistant-ui/react`, `.st-btn`, `.st-btn-primary`, `.st-ai-suggestion`, `.st-ai-close`, `.st-ai-copy-btn`, `.st-ai-scroll-btn`, `.st-ai-send`), `CatalogExplorer.tsx` (`studio.css`, `.st-catalog-scrim`, `.st-catalog-sheet`, `.st-seg`, `.sw-tool-chip`), `CatalogInspectDrawer.tsx` (`studio.css`, `.st-inspect-drawer`, `.st-trust-badge`), `EndpointVerificationModal.tsx` (`studio.css`, `.st-verify-sheet`, `.st-btn-primary`), `SubmitWay.tsx` (`submit.css`, `.sw-btn`, `.sw-seg`, `.sw-step-tools button`, `.sw-input-kind`, `.sw-input-add`, `.sw-input-drop`), `LocatorField.tsx` (`.sw-tool-chip`), `ThumbnailSuggestion.tsx`.
* **Docs (`app/docs/`, `components/DocsSidebar.tsx`):**
  `DocsSidebar.tsx` (`app/docs/docs.css`, `.dk-docs-btn`, `.dk-code-copy`).
* **Review & Moderation (`app/review/`, `components/review/`, `components/moderation/`):**
  `app/review/page.tsx`, `app/review/[id]/page.tsx`, `HumanForm.tsx`, `ModerationQueue.tsx`, `MarginsBoard.tsx`.
* **Account, Billing, Models & Tools (`app/account/`, `components/billing/`, `components/models/`):**
  `app/account/page.tsx`, `app/account/profile/page.tsx`, `app/account/earnings/page.tsx` (`earnings.css`, `.earn-card`, `.earn-tabs`, `.earn-tab`, `.earn-btn-primary`, `.earn-btn-secondary`, `.earn-meter-fill`), `app/account/models/page.tsx`, `app/account/tools/page.tsx`, `app/account/connections/page.tsx`, `app/account/projects/[projectId]/page.tsx`, `CreditPacks.tsx`, `FreeCodeRedeem.tsx`, `PlanBuy.tsx`, `PlanSummary.tsx`, `ReferralCode.tsx`, `ReferralsPanel.tsx`, `SponsoredPlacements.tsx`, `ModelKeys.tsx`.
* **Org, Auth, Console & Global Shell (`app/org/`, `app/`, `components/`):**
  `app/org/page.tsx`, `app/org/activity/page.tsx`, `app/org/agents/page.tsx`, `app/org/approvals/page.tsx`, `app/org/keys/page.tsx`, `app/org/members/page.tsx`, `app/org/policy/page.tsx`, `OrgShell.tsx`, `SetupChecklist.tsx`, `useLoad.tsx`, `app/sign-in/page.tsx`, `app/onboarding/page.tsx`, `app/join/page.tsx`, `app/room/join/page.tsx`, `app/oauth/consent/page.tsx`, `app/contact/page.tsx`, `app/error.tsx`, `app/global-error.tsx`, `Header.tsx`, `AccountMenu.tsx`, `ThemeToggle.tsx`, `LoadMore.tsx`, `CopyField.tsx`, `DesktopInstall.tsx`, `FilmPlayer.tsx`, `ActionWalkthrough.tsx`, `MonthInRepo.tsx`, `PhotoCropper.tsx`, `PhotoPrompt.tsx`, `ActivityPanel.tsx`, `ConnectPanel.tsx`, `Console.tsx`, `CopyCommand.tsx`, `KeyField.tsx`, `ModelsPanel.tsx`, `PlaygroundPanel.tsx`.

---

## 3. Official File Upload Format (Modelled on `WayRunPanel.tsx` + `FilePick.tsx`)

Never render raw browser `<input type="file" />` controls or ad-hoc hidden inputs. Every file upload surface across the app must use [`components/chat/FilePick.tsx`](../routing_kell_frontend/components/chat/FilePick.tsx) (and the `Attach` wrapper pattern in [`WayRunPanel.tsx:167-195, 1056`](../routing_kell_frontend/components/chat/WayRunPanel.tsx#L167-L195)):

### 3.1 Canonical File Upload Contract
1. **Hidden native input + styled click/drop surface (`.dg-filepick`):** Native `<input type="file">` is visually hidden (`position: absolute; width: 1px; height: 1px; opacity: 0; pointer-events: none`); the whole surface accepts both click and drag-and-drop (`onDragOver` / `onDrop` with clear drag-over elevation tint).
2. **Two size variants:**
   * **Full dropzone (default):** Primary file inputs (`label` bold line + `hint` quiet line + filename with clear/replace controls).
   * **Compact pill (`compact` prop):** Inline attachments beside forms/composers (`Attach` in `WayRunPanel.tsx:172-182`).
3. **No-stroke soft-shadow surface:** Replace `1px dashed var(--rule-strong)` with tonal `--surface` fill + `box-shadow: var(--shadow-card)` (elevating to `--shadow-card-hover` + subtle `--soft` tint on drag-over/hover).
4. **Zero memory bloat (`read={false}` by default for uploads):** Pass `read={false}` when uploading raw `File` bytes to `/v1/rooms/{id}/files` or object storage (never base64-read a 25 MB file into memory just to upload it); use `read={true}` (`as="url" | "text"`) only for client-side preview/crop/import.
5. **Removable chip list (`.dg-way-attached`):** Multi-file selections render removable pill chips (`dg-pop` bouncy spring entrance, `text-overflow: ellipsis`, circular `×` button) right beside the trigger.

### 3.2 Complete Inventory of Every File Upload Region in `routing_kell_frontend/`

| File & Line | Current Implementation | Migration Action (`S10`) |
| :--- | :--- | :--- |
| [`components/chat/FilePick.tsx:72,137`](../routing_kell_frontend/components/chat/FilePick.tsx#L72) | **Canonical component** (`.dg-filepick`) | Upgrade surface to no-stroke `--shadow-card` + `--soft` drag tint |
| [`components/chat/WayRunPanel.tsx:172,1056`](../routing_kell_frontend/components/chat/WayRunPanel.tsx#L172) | **Canonical consumer** (`Attach` + step `FilePick`) | Inherits updated `FilePick` + `.dg-way-attached` soft shadows |
| [`app/account/profile/page.tsx:138,246`](../routing_kell_frontend/app/account/profile/page.tsx#L138) | Raw hidden `<input type="file">` (avatar picker) | Wrap with `FilePick` (`compact`, `accept={AVATAR_TYPES}`) |
| [`app/onboarding/page.tsx:146`](../routing_kell_frontend/app/onboarding/page.tsx#L146) | Raw `<input type="file" style={{ display: "none" }}>` | Replace with `FilePick` (`compact`, image accept) |
| [`components/PhotoPrompt.tsx:90`](../routing_kell_frontend/components/PhotoPrompt.tsx#L90) | Raw hidden `<input type="file">` | Replace with `FilePick` (`compact`, `accept={AVATAR_TYPES}`) |
| [`components/chat/Composer.tsx:232`](../routing_kell_frontend/components/chat/Composer.tsx#L232) | Raw hidden `<input type="file" multiple>` | Align with `FilePick` / `Attach` chip & drop behavior |
| [`components/way/ObjectionDialog.tsx:219`](../routing_kell_frontend/components/way/ObjectionDialog.tsx#L219) | Raw visible browser `<input type="file">` | Replace with `FilePick` (`read={false}`, `accept={SHOT_TYPES}`) |
| [`components/submit/ThumbnailSuggestion.tsx`](../routing_kell_frontend/components/submit/ThumbnailSuggestion.tsx) | Migrated to `FilePick` (`read={false}`, image accept) inside collapsible disclosure | Complete |
| [`components/studio/CreatorStudio.tsx`](../routing_kell_frontend/components/studio/CreatorStudio.tsx) | `FilePick` (`compact`, `as="text"`, `.md/.markdown/.txt`) for uploading `procedure.md` / `goal.md` / `SKILL.md` | Complete |
| [`components/way/WayThumbTools.tsx:144`](../routing_kell_frontend/components/way/WayThumbTools.tsx#L144) | Raw hidden `<input type="file">` (`thumb.css:38`) | Replace with `FilePick` (`compact`, image accept) |
| [`components/chat/MemoryPanel.tsx:131`](../routing_kell_frontend/components/chat/MemoryPanel.tsx#L131) | Raw hidden `<input type="file" multiple>` | Replace with `FilePick` (`compact`, `multiple`, `read={false}`) |
| [`components/goal/GoalPage.tsx`](../routing_kell_frontend/components/goal/GoalPage.tsx) | `FilePick` (`compact`, `as="url"`, image/PDF/text) for Goal composer output/media attachment | Complete |
| [`components/chat/RoomView.tsx:2097-2098`](../routing_kell_frontend/components/chat/RoomView.tsx#L2097) | Two raw hidden `<input type="file">` (import/restore) | Keep programmatic trigger or wrap with `FilePick` in import dialog |

---

## 4. Official Text Input & Form Field Format

Never leave raw unstyled browser `<input>`, `<textarea>`, or `<select>` elements (or hard `1px solid` black outlines). All text fields across the app follow one tonal, no-stroke contract:

### 4.1 Canonical Field Contract
* **Surface & border:** `border: 0; border-radius: 10px; background: var(--paper); color: var(--ink);` when placed inside a `--surface` card (or `background: var(--surface); box-shadow: var(--shadow-btn);` when placed directly on `--paper`).
* **Subtle rest definition & focus:** `box-shadow: inset 0 0 0 1px var(--rule);` at rest, transitioning on `--dg-micro` (`160ms`) to `outline: 0; box-shadow: inset 0 0 0 2px var(--ink);` on `:focus`.
* **Sizing & typography:** `font: inherit; font-size: 14px–15px; min-height: 44px` for standalone single-line inputs (touch-safe), `padding: 10px 14px`, placeholder in `var(--grey)`.
* **Dark-mode safe:** Always use `var(--paper)` / `var(--surface)` / `var(--ink)` / `var(--rule)` tokens — never hardcoded `#fff` or `#000`.
* **Reduced motion:** Disable `transition` under `@media (prefers-reduced-motion: reduce)`.

### 4.2 Complete Inventory of Text Input & Form Field Surfaces in `routing_kell_frontend/`

* **Billing & Codes (`components/billing/`):**
  [`FreeCodeRedeem.tsx`](../routing_kell_frontend/components/billing/FreeCodeRedeem.tsx) (`free-code.css`, `.fcr-input` — trial code, phone, OTP), [`SponsoredPlacements.tsx`](../routing_kell_frontend/components/billing/SponsoredPlacements.tsx) (`sponsored.css`, `.sponsored input/select`), [`ReferralCode.tsx`](../routing_kell_frontend/components/billing/ReferralCode.tsx).
* **Chat & Way Room (`components/chat/`):**
  [`WayRunPanel.tsx`](../routing_kell_frontend/components/chat/WayRunPanel.tsx) (`chat.css`, `.dg-way-inputs input/textarea/select`, `.dg-way-task`, `.wr-model-pick`, `.wr-agent-input`, `.dg-way-ws-edit input`), [`RunName.tsx`](../routing_kell_frontend/components/chat/RunName.tsx), [`Composer.tsx`](../routing_kell_frontend/components/chat/Composer.tsx), [`AddAgentDialog.tsx`](../routing_kell_frontend/components/chat/AddAgentDialog.tsx), [`SearchPalette.tsx`](../routing_kell_frontend/components/chat/SearchPalette.tsx).
* **Creator Studio & Submit (`components/studio/`, `components/submit/`, `components/trial/`):**
  [`CreatorStudio.tsx`](../routing_kell_frontend/components/studio/CreatorStudio.tsx) (`studio.css`), [`StudioAssistantDrawer.tsx`](../routing_kell_frontend/components/studio/StudioAssistantDrawer.tsx) (`studio.css`, `.st-ai-input`), [`CatalogExplorer.tsx`](../routing_kell_frontend/components/studio/CatalogExplorer.tsx) (`studio.css`, `.st-catalog-search`), [`EndpointVerificationModal.tsx`](../routing_kell_frontend/components/studio/EndpointVerificationModal.tsx) (`studio.css`, `.st-catalog-search`), [`SubmitWay.tsx`](../routing_kell_frontend/components/submit/SubmitWay.tsx) (`submit.css`), [`LocatorField.tsx`](../routing_kell_frontend/components/submit/LocatorField.tsx), [`ThumbnailSuggestion.tsx`](../routing_kell_frontend/components/submit/ThumbnailSuggestion.tsx), [`GithubImportDialog.tsx`](../routing_kell_frontend/components/trial/GithubImportDialog.tsx) (`app/trial/trial.css`).
* **Account, Tools, Earnings & Models (`app/account/`, `components/models/`):**
  [`app/account/earnings/page.tsx`](../routing_kell_frontend/app/account/earnings/page.tsx) (`earnings.css`, `.earn-input`), [`app/account/tools/page.tsx`](../routing_kell_frontend/app/account/tools/page.tsx) (`tools.css`), [`app/account/models/page.tsx`](../routing_kell_frontend/app/account/models/page.tsx) (`models.css`), [`app/account/profile/page.tsx`](../routing_kell_frontend/app/account/profile/page.tsx), [`components/models/ModelKeys.tsx`](../routing_kell_frontend/components/models/ModelKeys.tsx).
* **Review, Discovery, Goals, Feed Views, Docs, Way Page, Org & Auth:**
  [`components/review/HumanForm.tsx`](../routing_kell_frontend/components/review/HumanForm.tsx), [`components/feed/RedditFeed.tsx`](../routing_kell_frontend/components/feed/RedditFeed.tsx) (`feed.css`, `.kf-textarea`), [`components/feed/TwitterFeed.tsx`](../routing_kell_frontend/components/feed/TwitterFeed.tsx) (`feed.css`, `.kf-textarea`), [`components/goal/GoalPage.tsx`](../routing_kell_frontend/components/goal/GoalPage.tsx) (`feed.css`, `.kf-textarea`), [`components/feed/DiscriminatedThreadPanel.tsx`](../routing_kell_frontend/components/feed/DiscriminatedThreadPanel.tsx) (`feed.css`, `.kf-thread-input`), [`components/way/WayPage.tsx`](../routing_kell_frontend/components/way/WayPage.tsx) (`app/way/way.css`, `.wp-runs-input`), [`components/DocsSidebar.tsx`](../routing_kell_frontend/components/DocsSidebar.tsx) (`app/docs/docs.css`, `.dk-docs-search`), [`app/task/page.tsx`](../routing_kell_frontend/app/task/page.tsx), [`app/org/`](../routing_kell_frontend/app/org/org.css) (`.org-picker input/select`), [`app/join/page.tsx`](../routing_kell_frontend/app/join/page.tsx), [`app/sign-in/page.tsx`](../routing_kell_frontend/app/sign-in/page.tsx), [`app/onboarding/page.tsx`](../routing_kell_frontend/app/onboarding/page.tsx), [`app/contact/page.tsx`](../routing_kell_frontend/app/contact/page.tsx).

---

## 5. Official Liquid Glass Menu & Popover Format

Floating menus, navigation panels, command palettes, notification panels, and sheets use the shared **Liquid Glass** surface tokens defined in [`app/globals.css`](../routing_kell_frontend/app/globals.css) (`--liquid-glass-sheen`, `--liquid-glass-bg`, `--liquid-glass-bg-strong`, `--liquid-glass-blur`, `--liquid-glass-shadow`, `--liquid-glass-hl`).

### 5.1 Canonical Tokens & Implementation Recipe (`app/globals.css`)

```css
/* Light (Warm Parchment) */
:root {
  --liquid-glass-sheen: radial-gradient(125% 85% at 12% 0%, rgba(255, 255, 255, .62) 0%, rgba(255, 255, 255, 0) 62%);
  --liquid-glass-bg: linear-gradient(155deg, rgba(255, 255, 255, .82) 0%, rgba(248, 246, 239, .66) 54%, rgba(255, 241, 168, .26) 100%);
  --liquid-glass-bg-strong: linear-gradient(155deg, rgba(255, 255, 255, .88) 0%, rgba(248, 246, 239, .76) 56%, rgba(255, 241, 168, .30) 100%);
  --liquid-glass-blur: blur(24px) saturate(1.75) brightness(1.03);
  --liquid-glass-shadow: inset 0 1px 0.5px rgba(255, 255, 255, .92), inset 0 -1px 0.5px rgba(23, 23, 23, .05), inset 1px 0 0 rgba(255, 255, 255, .55), 0 18px 46px rgba(23, 23, 23, .14), 0 4px 12px rgba(23, 23, 23, .07);
  --liquid-glass-hl: linear-gradient(135deg, rgba(255, 210, 31, .94) 0%, rgba(255, 226, 112, .86) 100%);
  /* Liquid Glass button / pill tokens */
  --liquid-glass-btn-bg: linear-gradient(160deg, rgba(255, 255, 255, .86) 0%, rgba(248, 246, 239, .68) 100%);
  --liquid-glass-btn-bg-hover: linear-gradient(160deg, rgba(255, 255, 255, .95) 0%, rgba(255, 241, 168, .42) 100%);
  --liquid-glass-btn-blur: blur(14px) saturate(1.55);
  --liquid-glass-btn-shadow: inset 0 1px 0.5px rgba(255, 255, 255, .92), inset 0 -1px 0.5px rgba(23, 23, 23, .05), 0 1px 2px rgba(23, 23, 23, .08), 0 4px 12px rgba(23, 23, 23, .06);
  --liquid-glass-btn-shadow-hover: inset 0 1px 0.5px rgba(255, 255, 255, .96), inset 0 -1px 0.5px rgba(23, 23, 23, .06), 0 2px 5px rgba(23, 23, 23, .11), 0 8px 20px rgba(23, 23, 23, .09);
}

/* Dark (Warm Obsidian) — also mirrored in @media (prefers-color-scheme: dark) :root:not([data-theme="light"]) */
:root[data-theme="dark"] {
  --liquid-glass-sheen: radial-gradient(125% 85% at 12% 0%, rgba(255, 255, 255, .11) 0%, rgba(255, 255, 255, 0) 62%);
  --liquid-glass-bg: linear-gradient(155deg, rgba(46, 44, 36, .78) 0%, rgba(28, 27, 22, .70) 56%, rgba(58, 53, 18, .34) 100%);
  --liquid-glass-bg-strong: linear-gradient(155deg, rgba(50, 48, 39, .86) 0%, rgba(30, 29, 23, .78) 58%, rgba(58, 53, 18, .38) 100%);
  --liquid-glass-blur: blur(24px) saturate(1.65) brightness(1.05);
  --liquid-glass-shadow: inset 0 1px 0.5px rgba(255, 255, 255, .18), inset 0 -1px 0.5px rgba(0, 0, 0, .40), inset 1px 0 0 rgba(255, 255, 255, .08), 0 22px 54px rgba(0, 0, 0, .52), 0 4px 14px rgba(0, 0, 0, .34);
  --liquid-glass-hl: linear-gradient(135deg, rgba(255, 210, 31, .95) 0%, rgba(255, 220, 82, .88) 100%);
  --liquid-glass-btn-bg: linear-gradient(160deg, rgba(48, 46, 38, .82) 0%, rgba(30, 29, 23, .72) 100%);
  --liquid-glass-btn-bg-hover: linear-gradient(160deg, rgba(58, 55, 44, .88) 0%, rgba(58, 53, 18, .44) 100%);
  --liquid-glass-btn-blur: blur(14px) saturate(1.5);
  --liquid-glass-btn-shadow: inset 0 1px 0.5px rgba(255, 255, 255, .16), inset 0 -1px 0.5px rgba(0, 0, 0, .38), 0 1px 2px rgba(0, 0, 0, .45), 0 6px 16px rgba(0, 0, 0, .35);
  --liquid-glass-btn-shadow-hover: inset 0 1px 0.5px rgba(255, 255, 255, .22), inset 0 -1px 0.5px rgba(0, 0, 0, .42), 0 2px 6px rgba(0, 0, 0, .55), 0 10px 24px rgba(0, 0, 0, .45);
}
```

### 5.2 How to Apply Liquid Glass to Any New Menu or Sheet

1. **Surface styling (zero hairline border, concentric radii `16px` outer / `10px` inner):**
   ```css
   .my-menu {
     position: absolute; /* never let .kell-slide override this — :where(.kell-slide) keeps 0 specificity */
     border: 0;
     border-radius: 16px;
     padding: 6px;
     background: var(--liquid-glass-sheen), var(--liquid-glass-bg-strong);
     -webkit-backdrop-filter: var(--liquid-glass-blur);
     backdrop-filter: var(--liquid-glass-blur);
     box-shadow: var(--liquid-glass-shadow);
     transform-origin: top right;
     animation: acct-in 260ms var(--dg-apple, cubic-bezier(.32, .72, 0, 1)) both;
   }
   ```
2. **Sliding highlight (`useSlideHighlight`):** Pass `ref={slide('a, button')}` and add class `.kell-slide` (site-wide) or `.dg-slide` (inside `.dg-page`). Keep row entrances **opacity-only** (`@keyframes acct-item { from { opacity: 0; } to { opacity: 1; } }`) so transformed rows never misplace `--hl-x` / `--hl-y`.
3. **Trigger buttons:** `.dg-burger` and `.account-trigger` use zero-stroke pill elevation (`border: 0; box-shadow: var(--shadow-btn)`).
4. **Mandatory Accessibility & Fallback Guards (`docs/ios_animation.md` §§5–6):**
   ```css
   @supports not ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px))) {
     .my-menu { background: var(--surface); }
   }
   @media (prefers-reduced-transparency: reduce) {
     .my-menu { background: var(--surface) !important; -webkit-backdrop-filter: none !important; backdrop-filter: none !important; }
   }
   @media (prefers-reduced-motion: reduce) {
     .my-menu, .my-menu > * { animation: none !important; transition: none !important; }
   }
   ```
   *(Always use `background: var(--surface) !important` — not `background-color` — so layered gradient backgrounds are fully cleared.)*

### 5.3 Complete Registry of Every Liquid Glass Menu & Surface in `routing_kell_frontend/`

* **Global Header, Footer & Account Menus (`components/`, `app/globals.css`):**
  [`Header.tsx`](../routing_kell_frontend/components/Header.tsx) (`.nav`, mobile `.nav-panel.kell-slide` with `useSlideHighlight`), [`Footer.tsx`](../routing_kell_frontend/components/Footer.tsx) (`.footer`), [`AccountMenu.tsx`](../routing_kell_frontend/components/AccountMenu.tsx) (`.account-trigger`, `.account-menu.kell-slide` with `useSlideHighlight`).
* **Chat Room Menus, Palettes & Notifications (`components/chat/`, `app/chat/chat.css`):**
  [`HamburgerMenu.tsx`](../routing_kell_frontend/components/chat/HamburgerMenu.tsx) (`.dg-burger`, `.dg-menu-pop`), [`RoomView.tsx`](../routing_kell_frontend/components/chat/RoomView.tsx) (`.dg-room-pop`), [`NotificationBell.tsx`](../routing_kell_frontend/components/chat/NotificationBell.tsx) (`.dg-bell-pop`), [`NotificationSettings.tsx`](../routing_kell_frontend/components/chat/NotificationSettings.tsx), [`Popover.tsx`](../routing_kell_frontend/components/chat/Popover.tsx), [`OnboardButton.tsx`](../routing_kell_frontend/components/chat/OnboardButton.tsx) (`.dg-onboard-menu`), [`Composer.tsx`](../routing_kell_frontend/components/chat/Composer.tsx) (`.dg-mentions`), [`SearchPalette.tsx`](../routing_kell_frontend/components/chat/SearchPalette.tsx) (`.dg-search`), [`DocPanel.tsx`](../routing_kell_frontend/components/chat/DocPanel.tsx) (`.dg-picker-list`).
* **Creator Studio Sidebar, Sheets & Buttons (`components/studio/`, `components/submit/`):**
  [`CreatorStudio.tsx`](../routing_kell_frontend/components/studio/CreatorStudio.tsx) (`.st-nav` left sidebar + `.st-btn`), [`StudioAssistantDrawer.tsx`](../routing_kell_frontend/components/studio/StudioAssistantDrawer.tsx) (`.st-ai-sheet` right-side / mobile bottom Liquid Glass drawer + `.st-ai-suggestions.dg-slide`), [`CatalogExplorer.tsx`](../routing_kell_frontend/components/studio/CatalogExplorer.tsx) (`.st-catalog-sheet`), [`CatalogInspectDrawer.tsx`](../routing_kell_frontend/components/studio/CatalogInspectDrawer.tsx) (`.st-inspect-drawer`), [`EndpointVerificationModal.tsx`](../routing_kell_frontend/components/studio/EndpointVerificationModal.tsx) (`.st-verify-sheet`), [`SubmitWay.tsx`](../routing_kell_frontend/components/submit/SubmitWay.tsx) (`.sw .btn-line.sw-btn`, `.sw-reuse-card`).
* **Ways Discovery, Goal Feeds, Way Page, Docs, Earnings & Site-Wide Pill Buttons:**
  [`app/task/page.tsx`](../routing_kell_frontend/app/task/page.tsx) (`.task-chips button`, `.task-goal` in [`app/task/route.css`](../routing_kell_frontend/app/task/route.css); `.kf-seg.dg-slide` 3-view toggle in [`components/feed/feed.css`](../routing_kell_frontend/components/feed/feed.css)), [`components/feed/RedditFeed.tsx`](../routing_kell_frontend/components/feed/RedditFeed.tsx) (`.kf-vote-btn`, `.kf-btn-glass`), [`components/feed/TwitterFeed.tsx`](../routing_kell_frontend/components/feed/TwitterFeed.tsx) (`.kf-btn-glass`), [`components/goal/GoalPage.tsx`](../routing_kell_frontend/components/goal/GoalPage.tsx) (`.kf-btn-glass`), [`components/way/WayPage.tsx`](../routing_kell_frontend/components/way/WayPage.tsx) (`.wp-step-btn`, `.wp-preset-chip`, `.wp-topup-toggle`, `.wp-menu-list` in [`app/way/way.css`](../routing_kell_frontend/app/way/way.css)), [`components/DocsSidebar.tsx`](../routing_kell_frontend/components/DocsSidebar.tsx) (`.dk-docs-nav`, `.dk-search-trigger`, `.dk-cmd-sheet`, `.dk-docs-btn`, `.dk-code-copy` in [`app/docs/docs.css`](../routing_kell_frontend/app/docs/docs.css)), [`app/globals.css`](../routing_kell_frontend/app/globals.css) (`.btn-line`, `.back-btn`, `.copy`, `.oauth-btn`), [`app/chat/chat.css`](../routing_kell_frontend/app/chat/chat.css) (`.dg-way-swap`, `.dg-burger`, `.dg-add`, `.dg-mini`, `.dg-rooms-btn`), [`components/chat/artifact-canvas.css`](../routing_kell_frontend/components/chat/artifact-canvas.css) (`.kc-pill`), [`app/account/earnings/earnings.css`](../routing_kell_frontend/app/account/earnings/earnings.css) (`.earn-btn-secondary`).

---

## 6. Motion, Scroll & Accessibility (`docs/ios_animation.md`)

Every surface implementing Sections 2–5 must also satisfy:
1. Inject `springVars()` (`lib/chat/spring.ts`) with `@supports not (transition-timing-function: linear(0, 1))` fallbacks.
2. Use `useSmoothScroll` for scrollable panes and `useSlideHighlight` (`.dg-slide::before`) for tabs/lists (keeping row entrances opacity-only so transformed rows never misplace the highlight).
3. Animate **only `transform` and `opacity`** (never `filter: blur(...)` or layout geometry).
4. Include local `@media (prefers-reduced-motion: reduce)` and (for glass) `@media (prefers-reduced-transparency: reduce)` fallbacks.
