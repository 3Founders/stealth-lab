# Slice 23 — "Mathlib for Ways": Upload-Time Step Reuse, Type-Signature Retrieval (`exact?` / `Loogle` / `LeanSearch`), & One-Click Composition

> **Agents:** Read [`rules.md`](../../rules.md) before starting work and record spec status in [`progress.md`](../../progress.md).

**Status:** Specification (v2 — incorporating SOTA upgrades: Hoogle/Loogle subtyping lattice, Postgres `tsvector` GIN + `pgvector` HNSW with Reciprocal Rank Fusion $k=60$, Wilson lower-bound reliability rerank, immutable version pinning, bipartite field matching, inline diff preview, and yank-not-delete governance)
**Date:** 2026-12-13
**Builds on:** `matching.py` (goal deduplication), `review.py::find_ways`, `htn-kernel` nested `[procedure]` execution with `parent_run_id` / `parent_budget_frame` multi-hop royalties, and Slice 22 (`slice22spec.md`)
**Scope:**
- `backend/app/submissions/step_library.py` (new)
- `backend/app/submissions/api.py`, `store.py`, `review.py`
- `backend/app/mcp_server/submission_routes.py`
- `backend/db/279_procedure_signatures.sql` (new)
- `routing_kell_frontend/components/submit/SubmitWay.tsx`, `submit.css`
- `routing_kell_frontend/lib/studio-markdown.ts`, `lib/submissions-api.ts`

---

## 1. Problem Statement & The Lean 4 / Mathlib Analogy

Today, when an author uploads or drafts `procedure.md` in Creator Studio, Kell validates syntax and probes tools — **but never checks whether individual steps already exist as battle-tested, verified Ways in the platform library.** As a result:
1. Authors repeatedly rewrite the same fragile sub-steps from scratch (PDF extraction, LaTeX-to-PDF compilation, YouTube transcript verification, GitHub repo crawling, SEC filing parsing).
2. `review.py::find_ways` only runs *after* a human/AI reviewer rejects a step — too late to help the author compose cleanly during authoring.
3. The marketplace accumulates duplicate sub-procedures instead of compounding a canonical standard library where great foundational steps earn automatic multi-hop royalties whenever other Ways compose them.

**The Lean 4 / Mathlib Pattern (3 complementary search layers):**
In Lean 4 + Mathlib, authors do not re-prove known lemmas from scratch:
- **`exact?`** finds an exact library match that closes a subgoal immediately.
- **`Loogle`** searches by **type signature and structure** (`inputs → outputs`, constants/tools used).
- **`LeanSearch`** bridges **natural-language intent** to formal library declarations via semantic retrieval + reranking.

Kell already has the runtime half of this: `[Title][procedure][https://kell.org.in/way/<id>]` executes a nested Way with its own sliced escrow frame and multi-hop creator royalty attribution. **Slice 23 adds the authoring-time library check so every upload automatically discovers reusable verified steps and offers 1-click composition.**

---

## 2. Architecture Overview

```mermaid
flowchart LR
    U["Author pastes / uploads procedure.md\nin SubmitWay.tsx"]
    API["POST /v1/goals/submissions/match-steps\n(non-blocking, debounced)"]
    T1["Tier 1: exact?\nExact script digest/URL,\ntool handle, or normalized goal (<10ms)"]
    T2["Tier 2: Loogle\nI/O type signature filter\n(input_types -> output_types,\nverified + pass_rate >= 0.80)"]
    T3["Tier 3: LeanSearch\nHybrid pgvector + lexical\nsemantic retrieval + rerank (~150ms)"]
    UI["Inline Liquid Glass Reuse Pill per step\n[Reuse this Way] [Preview] [Keep mine]"]
    RW["1-Click Rewrite in studio-markdown.ts\nN. [Title][procedure][https://kell.org.in/way/<id>]\n+ auto-mapped inputs / outputs"]

    U --> API
    API --> T1
    T1 -->|"miss"| T2 --> T3
    T1 -->|"hit"| UI
    T3 --> UI
    UI -->|"Reuse"| RW
```

---

## 3. Component-by-Component Specification

### Component A — Normalized Step Signature Index (`Loogle` Layer, `279_procedure_signatures.sql`, `step_library.py`)

Every active, public, verified Way (`approval_status IN ('approved', 'ai_approved')`, `availability = 'active'`, `t_invalid IS NULL`) is indexed with a compact, queryable **type signature**:

```sql
CREATE TABLE IF NOT EXISTS procedure_signatures (
    procedure_row_id UUID PRIMARY KEY REFERENCES procedures(id) ON DELETE CASCADE,
    submission_id    UUID,
    title            TEXT NOT NULL,
    normalized_title TEXT NOT NULL,
    input_types      TEXT[] NOT NULL DEFAULT '{}',   -- e.g. {'pdf','url','text'}
    output_types     TEXT[] NOT NULL DEFAULT '{}',   -- e.g. {'json','pdf','markdown'}
    input_keys       TEXT[] NOT NULL DEFAULT '{}',   -- declared input slugs
    output_keys      TEXT[] NOT NULL DEFAULT '{}',   -- declared output slugs
    tool_handles     TEXT[] NOT NULL DEFAULT '{}',   -- e.g. {'exa/web_search_exa'}
    locator_digests  TEXT[] NOT NULL DEFAULT '{}',   -- SHA-256 of hosted scripts / canonical URLs
    pass_rate        DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    verified_runs    INTEGER NOT NULL DEFAULT 0,
    p50_latency_ms   INTEGER,
    price_paise      INTEGER,
    summary_text     TEXT NOT NULL DEFAULT '',
    search_tsv       TSVECTOR GENERATED ALWAYS AS (
        to_tsvector('english', coalesce(title, '') || ' ' || coalesce(summary_text, ''))
    ) STORED,
    embedding        vector(1536),                   -- optional pgvector column when enabled
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_proc_sig_norm_title ON procedure_signatures (normalized_title);
CREATE INDEX IF NOT EXISTS idx_proc_sig_io ON procedure_signatures USING GIN (input_types, output_types);
CREATE INDEX IF NOT EXISTS idx_proc_sig_tools ON procedure_signatures USING GIN (tool_handles);
CREATE INDEX IF NOT EXISTS idx_proc_sig_tsv ON procedure_signatures USING GIN (search_tsv);
```

- **Structural Subtyping Lattice (`Loogle` / `Hoogle`):**
  - `pdf <: document <: file`, `latex <: text`, `markdown <: text`, `html <: text`, `csv <: table <: file`, `json_array <: json`, `github_url <: url <: text`.
  - Contravariant inputs (a library Way accepting `document` satisfies a step supplying `pdf`) and covariant outputs (a library Way producing `pdf` satisfies a step expecting `file`).

- **Type inference rules (`extract_signature`):**
  - `input_types`: derived from Step 1 `inputs[*].kind` + file `accept` extensions (`.pdf` → `pdf`, `.csv` → `csv`, `.tex` → `latex`, `url`/`github` → `url`, else `text`).
  - `output_types`: derived from final step `- outputs:` suffixes (`*_json` → `json`, `*_csv` → `csv`, `*_md` → `markdown`, `*_html` → `html`, `*_pdf` → `pdf`, `*_tex` → `latex`) and `- produces:` extensions.
- **Auto-refresh:** Updated on Way approval (`review.py`) and periodically on verified run completion (`way_runs.record_outcome`), plus a one-time backfill script for all existing public Ways.

---

### Component B — 3-Tier Step & Whole-Procedure Matcher (`POST /v1/goals/submissions/match-steps`)

**Request:**
```json
{
  "title": "Any Subject College Exam Prep",
  "description": "...",
  "steps": [
    {
      "coord": "6",
      "title": "Deep-crawl course links, GitHub repos, and exam PDFs",
      "kind": "automated",
      "prompt": "...",
      "locator": "https://...",
      "inputs": [{ "key": "urls", "kind": "url" }],
      "outputs": ["academic_corpus_json"]
    }
  ]
}
```

**Matching pipeline per step (parallelized across steps, bounded to `< 400 ms` total):**
1. **Tier 1 — `exact?` (Deterministic Exact Match, score `1.0`):**
   - Matches by canonical `locator_digests` (same hosted script URL/SHA-256), identical `tool_handles` + single-step Way, or exact `normalized_title`.
2. **Tier 2 — `Loogle` (I/O Type-Signature Filter):**
   - Narrows candidate pool to active verified Ways where:
     - `output_types` overlaps the step's inferred output types (or candidate is a general text/JSON transformer), AND
     - `verified_runs >= 1` with `pass_rate >= 0.80` (or `approval_status = 'approved'` for newly verified canonical library Ways), AND
     - excludes the author's own draft/withdrawn versions of the same submission.
3. **Tier 3 — `LeanSearch` (Two-Stage RRF $k=60$ + Wilson Score Rerank):**
   - **Stage 1:** Fuse `tsvector` lexical rank + semantic/embedding rank via **Reciprocal Rank Fusion** (`1/(60 + r_lex) + 1/(60 + r_sem)`) — scale-free with zero score calibration.
   - **Stage 2 (Top 15 rerank):** Re-score candidates by I/O subtyping compatibility + **Wilson lower-bound** reliability (so `48/50` outranks `1/1`) + cost.
   - Returns top **2** matches per step where `score >= 0.72` (tagged `confidence: "exact" | "strong" | "possible"`).
4. **Whole-Procedure Duplicate Check:**
   - Also scores the full `(title, description, step_titles)` against existing public Ways; if `score >= 0.85`, returns `whole_way_match` so Studio can suggest **Fork & improve** instead of publishing a duplicate.

**Response:**
```json
{
  "whole_way_match": null,
  "step_matches": {
    "6": [
      {
        "submission_id": "...",
        "procedure_row_id": "...",
        "title": "Academic Course & PDF Crawler",
        "confidence": "strong",
        "score": 0.86,
        "match_reason": "Matches I/O contract (url -> json) and crawler intent",
        "pass_rate": 0.96,
        "verified_runs": 42,
        "price_paise": 100,
        "input_keys": ["seed_urls"],
        "output_keys": ["corpus_json"],
        "way_url": "https://kell.org.in/way/..."
      }
    ]
  }
}
```

---

### Component C — One-Click Composition & I/O Wiring (`apply?` Layer, `studio-markdown.ts`)

When the author clicks **Reuse this Way** on step `N`:
1. Rewrites step `N`'s header to the canonical nested Way form:
   `N. [<Original Title>][procedure][https://kell.org.in/way/<submission_id>]`
2. **Auto-maps `- inputs:` and `- outputs:`:**
   - Matches the parent step's available upstream fields against the reused Way's `input_keys` (by exact key, normalized slug, or matching type); any unmatched required input is highlighted inline using the canonical Studio pill/token system from [`docs/design.md`](../design.md) so the author fills the `$.var` binding in 1 click.
   - Preserves the parent step's downstream `- outputs:` aliases so Steps `N+1…` keep working without broken references.
3. **Undo / Keep custom:** Clicking **Keep mine** dismisses the suggestion for that step (stored in local draft state) and never blocks submission.

---

### Component D — Studio Upload UI (`SubmitWay.tsx`, `submit.css`)

**Mandatory Design & Motion Contract:** Every card, badge, pill button, popover, and transition in Component C & D **must** strictly follow [`docs/design.md`](../design.md) (Sections 2 & 5 — zero-border shadow roles, Liquid Glass surfaces `var(--liquid-glass-bg)` / `var(--liquid-glass-blur)` / `var(--liquid-glass-shadow)`, `@media (prefers-reduced-transparency: reduce)` fallback, and registry entry in `docs/design.md` §5.3) and [`docs/ios_animation.md`](../ios_animation.md) (`--dg-micro`, `--dg-apple`, `dg-pop` / opacity+transform GPU-only entrances, `useSlideHighlight` where applicable, and `@media (prefers-reduced-motion: reduce)` fallbacks).

1. **Automatic non-blocking scan:** Runs debounced (`600 ms`) whenever steps are parsed from uploaded/pasted `procedure.md` (with a subtle `"Checking Kell library…"` indicator; never blocks the **Publish** button).
2. **Per-step Reuse Card:** Appears neatly below any step with a `strong` or `exact` match using `docs/design.md` §5 Liquid Glass surface tokens and `dg-pop` entrance (`docs/ios_animation.md` §4.6):
   - Shows matched Way title, **Verified** pill, pass rate (`96% pass · 42 runs`), price (`₹1/run` or `Free`), and a 1-line `match_reason`.
   - Actions (using `docs/design.md` §2.1 no-stroke shadow pill roles + `--dg-micro` press feedback): **`Reuse this Way`** (primary pill), **`Inspect ↗`** (Liquid Glass secondary pill opening `/way/<id>`), **`Keep mine`** (dismiss chip).
3. **Whole-Way Duplicate Banner:** If `whole_way_match` is returned, displays a calm `docs/design.md` shadow card at the top of the preview: *"A similar verified Way already exists: **\<Title\>**. You can fork it or continue publishing your own."*

---

### Component E — Creator Royalty & Trust Flywheel

- Because **Reuse this Way** compiles to a native `[procedure][https://kell.org.in/way/<id>]` step, `htn-kernel` automatically:
  1. Slices a sub-budget frame from the parent run (`EscrowEvent::SubBudgetSliced`).
  2. Records `parent_run_id` / `parent_budget_frame` on the child `BlackboardDoc`.
  3. Routes the child Way's creator share through Slice 14's Clearinghouse royalty tree — so publishing high-reliability foundational steps becomes directly profitable.
- **Anti-abuse / cycle guard:** `htn-kernel`'s `validate_acyclic` + `MAX_DEPTH` prevents recursive Way loops, and quarantined/unverified Ways are excluded from library suggestions.

---

## 4. Rollout Phases & Acceptance Tests

### Phase 1 — Signature Index & Matcher API
- Add migration `backend/db/279_procedure_signatures.sql` + `backend/app/submissions/step_library.py` (`extract_signature`, `sync_signature`, `match_steps`, backfill CLI).
- Expose `POST /v1/goals/submissions/match-steps` in `submission_routes.py`.
- Hook `sync_signature()` into Way approval (`review.py`) and run completion (`way_runs.py`).

### Phase 2 — Studio UI & 1-Click Rewrite
- Wire debounced `matchSteps()` call in `SubmitWay.tsx` + inline Liquid Glass reuse cards + whole-Way duplicate banner.
- Implement `applyWayReuseToStep()` in `studio-markdown.ts` with automatic input/output key binding and undo.

### Acceptance Tests
1. **Exact Match (`exact?`):** Uploading a step referencing the same hosted script URL or normalized title as an approved public Way returns `confidence: "exact"`, `score: 1.0` in `< 20 ms`.
2. **Type-Signature + Semantic Match (`Loogle` + `LeanSearch`):** Uploading a step `"Compile LaTeX booklet to PDF"` with `tex -> pdf` matches an approved `"LaTeX Compiler & PDF Bundler"` Way (`score >= 0.72`) and rejects an incompatible `csv -> json` Way.
3. **Quality Gate:** Quarantined, withdrawn, or low-pass-rate (`< 0.80`) Ways are never suggested.
4. **1-Click Rewrite Round-Trip:** Clicking **Reuse this Way** rewrites step `N` to `[Title][procedure][https://kell.org.in/way/<id>]`, preserves downstream `$.output` keys, and passes `validate_document` + `htn-core` parser cleanly.
5. **Non-Blocking UX:** If `/match-steps` times out or fails, Studio degrades silently and never blocks publishing.
