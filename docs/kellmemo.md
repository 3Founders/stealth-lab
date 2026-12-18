# Kell Architecture Memo — `procedure.md` as the HTML of Services as Code

> **Purpose:** Consolidate the architectural lessons from early HTML / Web standards (1991–2026) and frontline AI systems bottlenecks (2025–2026) into concrete, code-grounded design upgrades for `procedure.md`, the HTN kernel (`htn-kernel/`), the backend (`backend/`), and the frontend (`routing_kell_frontend/`).

---

## 1. Core Thesis

HTML did not beat C, HyperCard, Gopher, or Xanadu because it was more expressive. It won because it obeyed three pragmatic laws:
1. **Rule of Least Power (Tim Berners-Lee):** Keep the outer document declarative and non-Turing-complete so browsers, search engines, validators, and sandboxes can inspect, price, index, and secure it *without executing it*, while quarantining Turing-complete code inside isolated leaves (`<script>` $\leftrightarrow$ sandboxed `[model][...][pi]` / `- locator: *.py`).
2. **Priority of Constituencies (W3C):** `End Users (Buyers) > Authors (Creators) > Implementers (Kernel/Backend) > Spec Writers > Theoretical Purity`.
3. **Pave the Cowpaths (WHATWG / Ian Hickson):** Promote patterns authors already hack into prose/comments (`# kell-template: kell-sec`, `Return ONLY <!DOCTYPE html>...`, rubric judges) into first-class declarative fields.

Meanwhile, frontline AI systems builders in 2025–2026 converge on the exact same structural bottlenecks:
* **Dylan Patel / SemiAnalysis (`AgentX`):** Agentic KV-cache thrashing in monolithic 200-turn loops and variable-compute inference economics (*cost per completed useful task*).
* **Jeff Dean (*Discovery Loop*):** The "thousands-inference tax" (exponentially compounding latency/error), context engineering over raw model choice, and dynamic model routing.
* **Andrej Karpathy (*Software 3.0*, *LLM OS*):** The Verification Bottleneck — generation is abundant, verification is scarce; the answer is deterministic **Harness Engineering** and **Autonomy Sliders**.
* **Simon Willison:** The **Lethal Trifecta** (Private Data + Untrusted Content + External Communication) — only solvable architecturally by breaking at least one leg.
* **Richard Sutton & David Silver (*Era of Experience*):** Grounded environment trajectories and verifiable reward signals outscaling static human data.
* **WebMCP & NLWeb (W3C / Microsoft / Google):** Websites are becoming atomic leaf tools; what is still missing is the **composition, sandboxing, verification, and pricing layer** above them.

`procedure.md` + Kell's HTN kernel sits at the exact intersection of all of these.

---

## 2. The 8 Web-Platform Mechanisms for Kell

### Mechanism 1 — First-Class MIME Types & Content Negotiation on the Revisioned Blackboard
**Can we implement this directly on our content-addressed revisioned blackboard?** **Yes — natively and with minimal friction.**

Our kernel's `BlackboardDoc` (`htn-kernel/crates/htn-core/src/blackboard.rs`) already stores versioned, copy-on-write revision snapshots with per-field lineage (`reads`/`writes`) and content-addressed blob URNs (`bb:sha256/<hex>`). Currently, `engine.rs` only inspects `media_type` opportunistically on harvested artifacts, while step-to-step blackboard values are mostly untyped JSON/strings.

**Upgrade design:**
1. **Typed Blackboard Entries:** Add `media_type: String` (e.g., `text/markdown`, `application/json`, `text/html`, `application/pdf`, `application/vnd.kell.diff+json`, `application/sarif+json`, `text/csv`, `image/webp`) and optional `schema_ref` to every committed blackboard field and `bb:sha256/<hex>` blob header.
2. **Content Negotiation (`- accepts:` / `- produces:`):**
   * Steps infer `media_type` automatically from `- produces:` extensions (`.pdf` $\to$ `application/pdf`, `.html` $\to$ `text/html`, `.json` $\to$ `application/json`, `.md` $\to$ `text/markdown`) or sniffed payload headers.
   * Downstream steps can optionally declare `- accepts: application/json | text/markdown`. If an upstream artifact is `application/pdf` and a downstream model step accepts `text/markdown` or `image/*`, the kernel automatically runs the deterministic media bridge (PDF text extraction / page rasterization for vision models) instead of failing.
3. **Browser-Style UI Dispatch:** The Guided View and Workspace artifact viewer select the renderer (PDF viewer, interactive HTML Canvas, Diff viewer, CSV table, Markdown, raw JSON) purely from the committed artifact's `media_type` — never from ad-hoc filename guessing.

---

### Mechanism 2 — Content-Addressed Step Caching (`ETag` / `Cache-Control`)
**HTML parallel:** HTTP `ETag`, `Cache-Control: max-age=...`, and CDNs prevented the Web from melting under redundant bandwidth.

**Kell design:**
* Compute a deterministic step cache key before dispatch:
  $$\text{step\_etag} = \text{SHA256}(\text{canonical\_step\_spec} \;\|\; \text{input\_commit\_hashes} \;\|\; \text{tool\_or\_model\_digest} \;\|\; \text{env\_image\_digest})$$
* Support an optional step property `- cache: 24h | immutable | no-store` (default: `no-store` for `[human]` and mutating `commit: true` tools; opt-in TTL for public research / deterministic scripts / read-only MCP queries).
* **Safety invariant:** `Data-Class: strict_zdr` or `Sensitivity::Private` inputs **force `Cache-Control: no-store`** in the kernel — private buyer data is never cached cross-run.
* **Payoff:** Identical public-research or deterministic analysis steps return their immutable blackboard commit in ~20ms at \$0 compute cost, and re-running after a downstream failure skips already-committed upstream steps automatically.

---

### Mechanism 3 — Kernel Preload Scanner (Sandbox & Asset Pre-Warming)
**HTML parallel:** Browser preload scanners read ahead while the user is still parsing the top of the page, warming DNS/TLS and fetching critical scripts before execution reaches them.

**Kell design:**
* Almost every `procedure.md` opens with Step 1 (`[human]` intake form, where the buyer spends 30–90 seconds entering inputs/files) followed by Step 2 (`sandbox: agent37`, `kell-sec`, LaTeX, or static `- locator:` script fetch taking 15–25 seconds cold-start).
* **Preload hook:** The moment a buyer starts a room (or submits Step 1), `room_worker.rs` scans the upcoming stage graph (`stage <= 2`) for sandbox templates and static `- locator:` URLs and **pre-warms the sandbox container and fetches/verifies static script blobs asynchronously** while the buyer is still typing.
* **Payoff:** Eliminates perceived cold-start latency on sandboxed procedures with zero change to `procedure.md` syntax.

---

### Mechanism 4 — Declarative Fallback Chains (`A | B` Graceful Degradation)
**HTML parallel:** `<picture>` (`AVIF` $\to$ `WebP` $\to$ `JPEG`), `<video><source>`, and `<noscript>` let pages degrade gracefully instead of crashing when one resource or codec fails.

**Kell design:**
* Allow pipe-separated fallback targets in `[model]` and `[tool]` brackets (and optional `- fallback:`):
  * `[model][hinoki-offensive | deepseek-v4.1-flash]`
  * `[tool][exa/web_search_exa | web/web_search]`
* **Kernel behavior:** On transient transport failure (5xx, 429 rate-limit, timeout, unreachable host), the executor automatically fails over to the next target in the chain, records the failover reason and latency in the Slice 27 OTel `RunSpan` attributes, and continues without aborting the run.
* **IFC invariant:** Fallback targets are validated by `ifc::validate_workflow` at preflight so a fallback can never weaken `trust_ceiling`, `Data-Class: strict_zdr`, or `Sensitivity` rules.

---

### Mechanism 5 — Kernel Wire Normalizer ("UTF-8 for Agent Outputs")
**HTML parallel:** Early HTML suffered from character-encoding corruption ("mojibake") until HTML5 standardized UTF-8 across the wire.

**Kell design:**
In agentic runs, "mojibake" is LLM output corruption: ` ```json ... ``` ` markdown fences wrapped around JSON, leaked `<think>...</think>` reasoning blocks inside HTML deliverables, broken LaTeX escapes (`\texttt{a_b}`), or trailing prose around a `<!DOCTYPE html>` document.

* Add a deterministic **Wire Normalizer** pass in `htn-core` / `htn-runtime-native` right before committing a step's output to the blackboard (keyed by the step's target `media_type` / `- produces:`):
  1. Strip leaked model reasoning wrappers (`<think>...</think>`) into trace metadata, never into the deliverable artifact.
  2. For `application/json`: unwrap outer markdown fences, repair trailing commas, validate JSON syntax.
  3. For `text/html`: extract the clean `<!DOCTYPE html>...</html>` payload when models prepend/append conversational filler.
  4. For `application/x-tex`: validate/escape unsafe characters inside `\texttt{...}` before invoking `pdflatex`.
* **Payoff:** Downstream scripts, `- check:` evaluators, and Guided UI renderers receive clean, canonical payloads without every creator writing defensive prompt disclaimers.

---

### Mechanism 6 — Execution DOM & Step-Level DevTools ("Edit & Replay from Step $N$")
**HTML parallel:** The browser turns static HTML into a live inspectable tree (the DOM) and gives developers DevTools to inspect one node, edit it live, and see the result without rebuilding the whole page.

**Kell design:**
Our `BlackboardDoc` already tracks `reads`/`writes` lineage and `StepStatus::Stale { invalidated_by_revision }`, and Slice 27 already persists per-step OTel waterfall spans (`room_spans`).

* **Step-Level Replay API (`POST /api/rooms/{room_id}/steps/{coord}/replay`):**
  1. Takes a completed or failed room at revision $R$ and an optional inline override (edited prompt, swapped model/target, or edited blackboard field value).
  2. Rewinds/branches from the committed blackboard snapshot at Step $N-1$, marks Step $N$ and its transitive `reads` dependents `Stale`, and re-executes **only** the invalidated subgraph.
* **Studio / Workspace DevTools UI:** In the Workspace tab's revision rail, let creators inspect any step's exact input envelope, `media_type`, OTel waterfall, and click **Edit & Replay from this step** — eliminating full 25-step re-runs during debugging.

---

### Mechanism 7 — Same-Origin Isolation & IFC Audit (What Is Built vs. What Remains)
**HTML parallel:** The Web's strongest security boundary is the **Origin** (`scheme + host + port`) + `postMessage` — code from `origin-b.com` cannot read `origin-a.com`'s memory or cookies, only explicit structured messages.

#### Honest Audit of What Kell Has **Already Implemented**
In `htn-kernel/crates/htn-core/src/ifc.rs` and `engine.rs`, Kell **already enforces**:
1. **Confidentiality Lattice:** `Public < Internal < Private` + workflow `trust_ceiling` (`validate_workflow` runs before a single step dispatches).
2. **Automatic Taint Propagation:** Computed statically and dynamically from actual `projection` read keys (not hand-written annotations).
3. **Rule of Two:** A single step cannot simultaneously read `Private` data, run outside the sandbox, and write to the outside world.
4. **FIDES / CaMeL Integrity Check (`ifc.rs:108-120`):** `Integrity::Untrusted` data from external tools cannot drive a mutating side-effect (`commit: true`) without a declared `sanitizer` or `[human]` endorsement.
5. **Sandbox Zone Escalation:** Automatically switches sandbox network policy (`DenyAll` vs `PublicOnly`) based on read sensitivity.
6. **Child-Room Isolation:** Nested `[procedure]` steps run in separate child rooms rather than mutating the parent room's step table directly.

#### What Is **Not Yet Implemented** (True Browser-Style Origin Partitioning)
1. **First-Class Step Origin Identity:** Blackboard fields do not yet stamp a structured `origin` (`kell:local` vs `tool:<registration_id>` vs `model:<host>` vs `procedure:<id>@v<N>`).
2. **Default-Deny Cross-Origin Projection (`postMessage` boundary):** Today, `stdin` JSON for scripts and context assembly for models can still expose broad upstream blackboard keys within the same room unless restricted by sensitivity. We should enforce **strict origin-scoped input projection**: a foreign-origin step (external MCP server, custom model host, or nested `[procedure]`) receives *only* the explicit keys declared in its prompt/inputs (`- with:` / referenced `outputs`), never ambient keys or unrelated credentials from other origins.
3. **Content-Addressed Dependency Pinning (SRI / Lockfile):** On publish, snapshot the exact `sha256` of every external `- locator:` script, MCP tool manifest, and nested `@vN` procedure so a remote origin cannot silently rug-pull an already-approved Way.

---

### Mechanism 8 — "Don't Break the Web" Living Standard & Forgiving Canonicalizer
**HTML parallel:** A page written in 1995 still renders in Chrome in 2026 because WHATWG treats HTML as a **Living Standard** with deterministic error recovery (HTML5) instead of brittle rejection (XHTML).

**Kell design:**
We already started this in `htn-kernel/crates/htn-core/src/urn.rs` (dual-spelling `scheme:` / `scheme://` normalization, including `webmcp:`). Extend it into a full **Living Standard contract** for `procedure.md`:
1. **Deterministic Forgiving Canonicalizer (Auto-Repair on Ingest):**
   * Normalize benign author/LLM slips automatically instead of failing submission:
     * `tool:server/name` or `tool://server/name` $\to$ `server/name`
     * `- needs:` $\to$ `- inputs:`
     * `- do:` on model steps $\leftrightarrow$ `- prompt:` on human steps (canonicalized by step kind)
     * 2-space or 4-space step property indentation $\to$ canonical 3-space
     * YAML frontmatter keys (`title:`, `visibility:`, `inputs:`) $\to$ canonical header lines
     * Inline prompt comment `# kell-template: <tpl>` $\to$ first-class `- env: <tpl>`
   * Reserve hard rejections strictly for safety/contract failures (`strict_zdr` + `public_only` conflict, unreachable endpoint, missing required example, `ifc` violation).
2. **Permanent Backward Compatibility Policy:**
   * Old syntax forms may be deprecated in `syntax.md` for new authors, but **never removed from the parser/canonicalizer**. Every previously published `procedure.md` continues to parse and run cleanly across kernel upgrades.
3. **Progressive Complexity Tiers (Level 0 $\to$ Level 2):**
   * **Level 0 (Minimal):** `# Title` + numbered steps (`1. ... 2. ...`) — kernel infers `Visibility: public`, `Pricing: auto_paid`, `[model][auto]`, and default inputs.
   * **Level 1 (Standard):** `[human]`, `[tool]`, parallel branches (`2a.`/`2b.`), `- outputs:`, `- produces:`, `- check:`.
   * **Level 2 (Systems):** `- sweep:`, `- network:`, `Data-Class: strict_zdr`, `- cache:`, fallback chains `A | B`, custom endpoints, harnesses, nested `[procedure]`.

---

### Mechanism 9 — Working with Incomplete & Streaming Files (HTML Progressive Tolerance)
**HTML parallel:** A browser never refuses to render an incomplete `.html` file. Even if tags are unclosed, attributes are omitted, or the HTTP stream drops at 80%, the browser renders what arrived, auto-closes broken tags deterministically, and resumes via HTTP `Range` requests.

#### What Kell Has Today vs. What Is Missing
* **Already built:**
  * `studio-markdown.ts` live-parses incomplete `procedure.md` drafts in Studio's split view while typing.
  * `BlackboardDoc` commits each finished step independently, so a failure at Step 19 preserves Steps 1–18 in Workspace.
  * `- on_error: continue` allows partial branch failure without aborting the entire run.
* **Not yet built (true HTML incomplete-file tolerance):**
  1. **Runnable Incomplete `procedure.md` ("Stub-to-Run" Compilation):** Today `publication.py` and `intake.py` reject drafts missing headers, `[kind][target]`, or `## Example`. With HTML5-style progressive completion, an incomplete `procedure.md` still compiles into a runnable draft: missing headers take safe defaults (`Visibility: private`, `Pricing: auto_paid`), a bare step like `3. Summarize findings` defaults to `[model][auto]`, an explicit stub (`[?]`, `TODO`) pauses as a `[human]` fill-in or resolves via `[goal]`, and missing `## Example` entries are auto-drafted.
  2. **Truncated Output Continuation (`HTTP Range` for LLM Outputs):** When a model hits its token limit (`finish_reason == "length"`) mid-JSON, mid-HTML, or mid-LaTeX, the kernel automatically issues a bounded continuation pass from the exact byte/token boundary (or deterministically closes partial JSON/HTML) instead of failing or committing corrupted output.
  3. **Partial-Deliverable Harvesting & Resume:** If a long-running sandbox or chunked step times out or is cancelled at 80%, harvest any `/out/` files already written, commit them marked `status: partial`, render them in Guided/Workspace with a `Partial` badge, and allow **Resume from step** without discarding completed work.

---

## 3. Master List of All Proposed Changes

| # | Mechanism | Core Changes | Primary Code Locations |
| :-: | :--- | :--- | :--- |
| **1** | **MIME Types & Content Negotiation** | Add `media_type` + optional `schema_ref` to revisioned blackboard entries & `bb:sha256` blobs; infer from `- produces:` / sniffing; auto-bridge PDF/image/text mismatches; dispatch Guided/Workspace viewers by `media_type`. | `htn-kernel/crates/htn-core/src/blackboard.rs`, `engine.rs`; `routing_kell_frontend/components/chat/WayRunPanel.tsx`, `ArtifactView.tsx` |
| **2** | **Content-Addressed Step Caching** | Add `- cache: <ttl> \| immutable \| no-store`; compute `SHA256(step_spec + input_commits + target_digest)`; serve cached commit in ~20ms; force `no-store` for `strict_zdr` / `Private`. | `htn-kernel/crates/htn-core/src/parser.rs`, `engine.rs`; `htn-kernel/crates/htn-server/src/room_worker.rs`, `pg_rooms.rs` |
| **3** | **Kernel Preload Scanner** | On room creation / Step 1 render, scan upcoming stages for sandbox templates (`agent37`, `kell-sec`, LaTeX) and static `- locator:` URLs; pre-warm container and prefetch static scripts in background. | `htn-kernel/crates/htn-server/src/room_worker.rs`; `htn-kernel/crates/htn-runtime-native/src/adapters/sandbox.rs` |
| **4** | **Declarative Fallback Chains (`A \| B`)** | Parse `A \| B` in `[model]`/`[tool]` target brackets; validate all fallback targets in `ifc::validate_workflow`; auto-failover on 5xx/429/timeout and record failover attributes on `RunSpan`. | `htn-kernel/crates/htn-core/src/parser.rs`, `ifc.rs`; `htn-kernel/crates/htn-server/src/room_worker.rs`; `backend/app/submissions/intake.py` |
| **5** | **Kernel Wire Normalizer** | Pre-commit output normalizer keyed by `media_type`: strip `<think>` tags to trace metadata, unwrap fenced JSON/HTML, auto-repair trailing commas, escape unsafe LaTeX inside `\texttt{...}`. | `htn-kernel/crates/htn-core/src/engine.rs` (new `normalize.rs`); `htn-kernel/crates/htn-runtime-native/src/` |
| **6** | **Step-Level DevTools (Replay from Step $N$)** | Add `POST /api/rooms/{id}/steps/{coord}/replay` using existing `BlackboardDoc` revision snapshots + `StepStatus::Stale` invalidation; add "Edit & Replay from step" action in Workspace revision rail. | `htn-kernel/crates/htn-server/src/routes.rs`, `room_worker.rs`; `routing_kell_frontend/components/chat/WayRunPanel.tsx` |
| **7** | **Same-Origin Partitioning & SRI Pinning** | Stamp structured `origin` on blackboard entries; enforce explicit `postMessage`-style input projection for foreign-origin tools/models/nested Ways; snapshot `sha256` of external scripts, MCP manifests, and `@vN` procedures on publish. | `htn-kernel/crates/htn-core/src/blackboard.rs`, `ifc.rs`, `projection.rs`; `backend/app/services/publication.py`, `backend/app/submissions/review.py` |
| **8** | **Living Standard & Forgiving Canonicalizer** | Auto-canonicalize benign syntax slips (`tool:` prefix, `- needs:`, `- do:`/`- prompt:` swap, 2/4-space indents, YAML frontmatter, `# kell-template:` $\to$ `- env:`); guarantee permanent parser backward compatibility; formalize Level 0/1/2 tiers in `syntax.md`. | `htn-kernel/crates/htn-core/src/parser.rs`, `urn.rs`; `backend/app/services/publication.py`, `backend/app/submissions/intake.py`; `routing_kell_frontend/app/syntax.md/route.ts`, `lib/studio-markdown.ts` |
| **9** | **Incomplete & Streaming File Tolerance** | Allow incomplete/stub `procedure.md` drafts to compile & run with safe defaults (`[model][auto]` / `[human]` stub); auto-continue truncated `finish_reason == "length"` LLM outputs (`Range`-style resume); harvest and render partial `/out/` artifacts on timeout/cancel with one-click Resume. | `htn-kernel/crates/htn-core/src/parser.rs`, `engine.rs`; `htn-kernel/crates/htn-runtime-native/src/`; `backend/app/submissions/intake.py`; `routing_kell_frontend/components/chat/WayRunPanel.tsx` |

### Recommended Implementation Order (Highest Immediate Leverage)
1. **Wave 1 (Immediate Reliability & DX):** `#8 Forgiving Canonicalizer` + `#5 Kernel Wire Normalizer` + `#4 Fallback Chains (A | B)`
2. **Wave 2 (Speed & Unit Economics):** `#1 MIME Types on Revisioned Blackboard` + `#3 Sandbox Preload Scanner` + `#2 Content-Addressed Step Caching`
3. **Wave 3 (Debugging & Enterprise Trust):** `#6 Step-Level Replay DevTools` + `#7 Origin Partitioning & SRI Lock-Pinning`
