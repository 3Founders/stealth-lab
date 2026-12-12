# Slice 18 Spec: Plain-English Docs Overhaul & Metadata Alignment

> **Status:** Spec (Site-wide metadata updated immediately; Docs UI & copy overhaul ready for implementation)
> **Scope:** `routing_kell_frontend/app/docs/`, `routing_kell_frontend/components/DocsSidebar.tsx`, `routing_kell_frontend/components/studio/CreatorStudio.tsx` (Guide & Docs dialog), `routing_kell_frontend/app/layout.tsx`, `routing_kell_frontend/app/llms.txt/route.ts`
> **Design & Motion:** Strictly follows [`docs/design.md`](../design.md) (Liquid Glass nav/buttons, zero hairline borders) and [`docs/ios_animation.md`](../ios_animation.md) (`useSlideHighlight`, Apple-ease transitions, reduced-motion & reduced-transparency fallbacks).

---

## 1. Audit Findings (Why Docs Need a Full Plain-English Rewrite)

A line-by-line sweep of `routing_kell_frontend/app/docs/page.tsx`, `routing_kell_frontend/components/DocsSidebar.tsx`, `CreatorStudio.tsx` (Studio Guide modal), and `app/layout.tsx` surfaced four classes of issues:

### 1.1 Outdated Site Positioning & Metadata *(Fixed in this commit)*
- `app/layout.tsx` still shipped the old title **`"keळ: Cut LLM API bills by 50% with cache retention and tool search."`** and a coding-agent-proxy meta description with no OpenGraph or Twitter card metadata.
- Updated `app/layout.tsx`, `app/page.tsx`, `app/docs/page.tsx`, `app/about/page.tsx`, `app/studio/page.tsx`, and `app/submit/page.tsx` to **`keळ — Services as Code`** with consistent OpenGraph & Twitter preview tags.

### 1.2 Removed / Contradictory Features Still Claimed in `/docs`
| Location (`DocsSidebar.tsx`) | Stale Claim | Actual Product Truth |
| :--- | :--- | :--- |
| L411, L423 | *"Prepaid balance & sponsorships… Billing & Sponsorships"* | Sponsorships, Credits, and Billing links were removed from Billing and Creator Studio. |
| L218, L409 | *"start a free Way" / "publish free Ways"* | Free public procedures were removed; paid runs are measured from real usage. |
| L247, L254–255 | *"author both `procedure.md` and `goal.md`"* | Creators only write `procedure.md` (or fill the visual form); Studio generates `goal.md` automatically. |
| L116, L286, L355 | `tool://<registration_id>/web_search_exa` | Human-readable `tool:exa/web_search_exa` or `tool:web/web_search` handles (raw UUIDs are internal). |
| L123–128, L290–311 | `locator: skill://bb:sha256/...`, `runner: sandbox_opencode` | Superseded by `[model][auto][pi]`, hosted script `- locator: https://...`, parallel `2a.`/`2b.`, `- sweep:`, and `https://www.kell.org.in/syntax.md`. |
| L296 | `[Title][goal][goal:<slug>]` | Superseded by `[Title][procedure][https://www.kell.org.in/way/<id>]`. |
| L211, L254 | Calls a Way a *"workflow"* | Positioning is **Services as Code / Ways** — never *"workflow"*. |

### 1.3 Jargon Audit & Plain-English Replacement Table

Every user-facing doc sentence should be readable by a smart founder, researcher, analyst, or domain expert who has **never heard of MCP, JSON-RPC, or HTN**. Technical syntax belongs inside collapsible **"For developers"** details blocks or linked to `/syntax.md`.

| Internal / Technical Jargon (Ban in Main Prose) | Plain-English Replacement |
| :--- | :--- |
| *workflow* | **Way** or **repeatable service** |
| *executable multi-step Procedure (`procedure.md`) + Goal (`goal.md`)* | **step-by-step Way** *(with one-line note: Studio writes the underlying file for you)* |
| *hydrate both panes* | **fills in the editor automatically** |
| *pin their manifests / canonical URI / uploaded digest* | **locks in the tool's exact list of actions so it can't change unexpectedly** |
| *kernel parks the room without holding a worker / HTTP 202 Accepted / webhook callback* | **long jobs run in the background — you can close the tab and keळ resumes automatically when they finish** |
| *BYO / BYOK credentials* | **your own API key** |
| *cycle & depth guards* | **built-in safety limits so nested Ways never loop forever** |
| *escrow* | **payment hold — you are only charged once the run finishes and passes its checks** |
| *reconciled statements / invalid-traffic reconciliation* | **monthly earnings summary** |
| *deterministically* | **the same way every time** |
| *artifact / artifacts* | **output files** *(reports, slides, PDFs, spreadsheets)* |
| *strict_zdr / Zero Data Retention* | **Private mode (your files are never saved or used for AI training)** |
| *locator* | **link to a script, file, or tool** |
| *MCP / OpenAPI transport* | **connected app or tool** *(mention "MCP or API" once in parentheses for developers)* |

### 1.4 Missing User-Facing Topics in Current `/docs`
1. **Inspecting & Downloading Outputs (Canvas):** How to open interactive HTML slide decks, rendered Markdown/LaTeX reports, CSV tables, JSON trees, and PDFs in the side Canvas, switch between step outputs, and download files.
2. **Turning a Chat into a Way (Zero-Code Creation):** Copying the end-of-chat prompt into ChatGPT, Gemini, or Claude, hosting any created scripts if prompted, and pasting the result into Studio.
3. **Verification Badges & Trust (Slice 17):** Plain-English explanation of `Platform`, `Verified`, `Creator-Attested`, and `Unreviewed` badges on tools and custom models.
4. **How Multi-Actor Earnings Work (Slice 14):** Plain-English breakdown showing that Way authors, tool creators, and custom model hosts all earn automatically when verified runs complete.

---

## 2. New Information Architecture for `/docs` (`DocsSidebar.tsx`)

Replace the developer-heavy sidebar with **6 plain-English sections** in 3 clear groups (preserving all `LEGACY_ALIASES` hash redirects so no existing link breaks):

| Group | Section ID | Plain-English Label | Audience & Goal |
| :--- | :--- | :--- | :--- |
| **Using keळ** | `start` | **Getting Started** | Find a Way, attach your files/inputs, watch it run in a Room, and recover if a step pauses. |
| **Using keळ** | `canvas` *(new)* | **Reading & Saving Outputs** | Inspect reports, slides, PDFs, and tables in Canvas, switch between step outputs, copy, print, or download. |
| **Building on keळ** | `authoring` | **Creating a Way** | 3 ways to create (turn a chat into a Way, build visually, or upload a file) + collapsible *"For developers: `procedure.md` syntax"* linking to `/syntax.md`. |
| **Building on keळ** | `tools` | **Connecting Tools & Models** | Unified plain-English guide to adding external apps (Exa, GitHub, etc.) or custom AI models, Verification Badges, and Private (no-training) mode. *(Legacy `#models` anchor routes here or scrolls to the Models subsection.)* |
| **Pricing & Trust** | `billing` | **Pricing, Refunds & Payouts** | Transparent run pricing, automatic refund if a run fails, and monthly bank/UPI payouts for Way, Tool, and Model creators. Zero mention of removed Sponsorships or Credits. |
| **Pricing & Trust** | `legal` | **Legal & Policies** | Terms, Privacy Policy, Refund Rules, and Acceptable Use. |

---

## 3. Section-by-Section Plain-English Copy Blueprint

### 3.1 Getting Started (`#start`)
- **Lead:** *"A **Way** is a repeatable service built by someone who has already solved a hard problem — like writing a cited market brief, turning notes into a slide deck, or auditing a research paper."*
- **3 numbered steps:**
  1. **Pick a Way:** Search on the home page, preview a real sample output, and check the exact price before you start.
  2. **Add your inputs:** Open a fresh Room, drop in your files (PDFs, docs, images, spreadsheets) or type your topic, and click **Start**.
  3. **Review the result:** Follow each step live in the sidebar. If a step needs your approval or a quick answer, the room pauses and waits for you.
- **Note on failures:** *"If a step fails or an AI model is busy, you can retry with another model right on that step — and if a paid run doesn't complete cleanly, you are automatically refunded."*

### 3.2 Reading & Saving Outputs (`#canvas`)
- **Lead:** *"Every report, slide deck, spreadsheet, or PDF a Way produces opens in the **Canvas** on the right side of your room."*
- Covers: switching between files from earlier steps (`‹` / `›` or pills), toggling **Rendered** vs **Source**, **Copy**, **Print / PDF**, **Pop-out**, **Download**, and **Fullscreen**.

### 3.3 Creating a Way (`#authoring`)
- **Lead:** *"If you solved something once in ChatGPT, Gemini, Claude, or Cursor, you can turn it into a reusable Way in under two minutes — no coding required."*
- **Three paths:**
  1. **From an existing AI chat (Fastest):** Click **Copy prompt** in Creator Studio and paste it at the end of your chat. If your chat created any helper scripts or templates, your AI will ask you to share a link to them first, then give you a clean `procedure.md` to paste into Studio.
  2. **Visual builder:** Add steps one by one in the Guided editor — choose what inputs buyers provide, what the AI does, and what final files it should produce.
  3. **Upload a file:** Drop an existing `.md` file into Studio to edit and test it immediately.
- **Collapsible `<details>` block ("For developers: `procedure.md` quick reference"):**
  - Crisp 5-row table (Human step, Model step, Sandboxed coding/research step `[pi]`, Connected tool `tool:web/web_search` / `tool:exa/web_search_exa`, Hosted script `- locator:`).
  - Direct link to machine-readable [`https://www.kell.org.in/syntax.md`](https://www.kell.org.in/syntax.md) and a note that `goal.md` is generated automatically.

### 3.4 Connecting Tools & Models (`#tools`, alias `#models`)
- **Lead:** *"Ways work out of the box with keळ's built-in web search and AI models — buyers never need API keys unless a Way specifically asks for one."*
- **Adding your own tool or model (3 simple steps):**
  1. Open **Models, tools, & MCP** in Creator Studio (or paste an `https://` link right inside a step).
  2. Test the connection live so buyers know it works and how fast it responds.
  3. Choose whether it's free, pay-per-use, or requires the buyer's own key, and verify your domain for a green **Verified** badge.
- **What the badges mean:** `Platform` (run by keळ), `Verified` (tested + domain-verified), `Creator-Attested` (tested with creator disclosures), `Unreviewed` (not yet verified; blocked in Private/no-training rooms).

### 3.5 Pricing, Refunds & Payouts (`#billing`, aliases `#earn`, `#pay`)
- **Lead:** *"Pay only for completed, checked results. Creators earn automatically every time their Way, tool, or model powers a run."*
- **For buyers:** Exact run price shown upfront (measured from actual AI and tool cost, not guessed); automatic refund if a run fails or gets rolled back.
- **For creators:** Every verified run credits your share automatically — whether you authored the Way, built a connected tool, or hosted a custom model. Track balances and bank/UPI payouts on **Account → Earnings**. *(No mentions of Sponsorships, Credits, or Ads.)*

---

## 4. UI & Motion Polish (`docs/design.md` + `docs/ios_animation.md`)

| Element | Upgrade |
| :--- | :--- |
| **Left Docs Nav (`.dk-docs-nav`)** | Upgrade container to **Liquid Glass** (`--liquid-glass-sheen`, `--liquid-glass-bg-strong`, `--liquid-glass-blur`, `--liquid-glass-shadow`, `border: 0`, `border-radius: 16px`) and wire **`useSlideHighlight`** (`.dk-docs-nav.dg-slide::before` with `--liquid-glass-hl`, `240ms var(--dg-apple)`). |
| **Section Switch (`<article key={active}>`)** | GPU-only `transform` + `opacity` entrance (`260ms var(--dg-apple)`) on section switch, guarded by `@media (prefers-reduced-motion: reduce)`. |
| **Docs Buttons & Code Copy (`.dk-docs-btn`, `.dk-code-copy`)** | Adopt Liquid Glass pill tokens (`--liquid-glass-btn-bg`, `--liquid-glass-btn-blur`, `--liquid-glass-btn-shadow`, `border: 0`) for secondary buttons and `--ink` / `--yellow` primary pill for primary CTAs. |
| **Right "Jump into keळ" Aside (`.dk-aside-card`)** | Replace `Tools & MCP` + `Models & Keys` duplicate links with a single **Models, tools, & MCP** (`/studio?tab=catalog`) link matching Studio's merged sidebar; remove any Billing/Sponsorship links. |
| **Studio Guide & Docs Dialog (`CreatorStudio.tsx`)** | Sync its 4 bullet points with the same jargon-free copy (no *"workflows"*, no *"hydrate"*, no *"Billing & Sponsorships"*). |

---

## 5. Acceptance Criteria

1. **Zero stale positioning:** Searching `routing_kell_frontend/` for `"50%"`, `"Cut LLM"`, `"cache retention"`, `"Billing & Sponsorships"`, `"skill://bb:sha256"`, and `"hydrate both panes"` returns **0 matches** in user-facing UI/metadata.
2. **Jargon check:** Main prose of every `/docs` section passes a plain-English read (zero unexplained acronyms; technical syntax neatly tucked into collapsible *"For developers"* details + `/syntax.md`).
3. **Design & Motion parity:** `DocsSidebar.tsx` uses `useSlideHighlight`, Liquid Glass tokens, zero hairline borders on buttons/nav, and `@supports not` + `prefers-reduced-transparency` + `prefers-reduced-motion` fallbacks, registered in `docs/design.md`.
4. **Legacy deep-links preserved:** `#run`, `#publish`, `#models`, `#earn`, `#pay`, `#agents`, `#coding` all resolve cleanly to the right section.
5. **Verification:** `npx tsc --noEmit` (0 errors) and Vitest suite pass.
