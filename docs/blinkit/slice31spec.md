# Slice 31 Spec — Web-Platform Runtime & 4-Layer Auto-Resume

> **Status: IMPLEMENTED & WIRED (Runtime Complete)** — Kernel Wire Normalizer (`engine.rs`), Layer 4 2-hop truncation continuation with UTF-8 overlap stitching & repeat-stall abort (`native_hal.rs`), `CircuitBreakerRegistry` + declarative `[model][A | B]` / `[tool][A | B]` fallback failover (`engine.rs` + `native_hal.rs`), and bounded content-addressed `StepActionCache` with `strict_zdr` / `Private` / `Untrusted` / `commit: true` `no-store` enforcement (`normalize.rs` + `engine.rs` + `htn-server/src/room_worker.rs`) are wired end-to-end and verified by Rust unit & integration tests.
>
> Companion memo: [`docs/kellmemo.md`](../kellmemo.md). All items below are scoped as small, independently shippable kernel/backend/UI units.

---

## 1. Living Standard & Forgiving Canonicalizer (`#8`)
- Auto-normalize benign `procedure.md` slips on ingest instead of rejecting:
  - `tool:a/b` or `tool://a/b` $\to$ `a/b`
  - `- needs:` $\to$ `- inputs:`
  - `- do:` $\leftrightarrow$ `- prompt:` by step kind
  - 2/4-space indents $\to$ 3-space; YAML frontmatter $\to$ header lines
  - `# kell-template: <tpl>` in prose $\to$ `- env: <tpl>`
- Keep hard refusals only for safety/contract breaks (`strict_zdr` + `public_only`, unreachable endpoint, `ifc` violation).
- Guarantee permanent parser backward compatibility (deprecated syntax still parses forever).
- Allow incomplete/stub drafts (`Level 0`) to compile & run privately (`[model][auto]` default, `[?]`/`TODO` $\to$ `[human]` fill-in).
- **Files:** `htn-core/src/parser.rs`, `urn.rs`; `backend/app/services/publication.py`, `backend/app/submissions/intake.py`; `routing_kell_frontend/app/syntax.md/route.ts`.

---

## 2. Kernel Wire Normalizer (`#5`)
- Run pre-commit output normalization keyed by target `media_type`:
  - Strip `<think>...</think>` into OTel trace metadata, never into deliverables.
  - Unwrap ` ```json ` / ` ```html ` fences and strip leading/trailing prose.
  - Repair trailing commas / unclosed brackets via deterministic JSON/HTML5 repair when needed.
  - Auto-escape unsafe characters inside LaTeX `\texttt{...}` before `pdflatex`.
- **Files:** `htn-core/src/normalize.rs` (new), `engine.rs`; `htn-runtime-native/src/`.

---

## 3. Declarative Fallback Chains (`#4`)
- Parse pipe-separated targets in brackets: `[model][A | B]` and `[tool][A | B]`.
- Validate every fallback target through `ifc::validate_workflow` at preflight (no weakening `trust_ceiling` or `strict_zdr`).
- Auto-failover on 5xx, 429, timeout, or unreachable host; record failover target & reason on Slice 27 `RunSpan`.
- **Files:** `htn-core/src/parser.rs`, `ifc.rs`; `htn-server/src/room_worker.rs`; `backend/app/submissions/intake.py`.

---

## 4. MIME Types & Content Negotiation on Revisioned Blackboard (`#1`)
- Add `media_type` + optional `schema_ref` to every `BlackboardDoc` field and `bb:sha256/<hex>` blob header.
- Infer `media_type` from `- produces:` extension or payload sniffing.
- Support optional `- accepts:` on downstream steps; auto-bridge mismatches (e.g., `application/pdf` $\to$ text or vision page images).
- Dispatch Guided View & Workspace viewers strictly by `media_type`.
- **Files:** `htn-core/src/blackboard.rs`, `engine.rs`; `routing_kell_frontend/components/chat/WayRunPanel.tsx`, `ArtifactView.tsx`.

---

## 5. Content-Addressed Step Caching (`#2`)
- Add `- cache: <ttl> | immutable | no-store`.
- Cache key: `SHA256(step_spec + input_commit_hashes + target_digest + env_digest)`.
- Hit returns committed snapshot in ~20ms at \$0 compute.
- Force `no-store` automatically whenever `Data-Class: strict_zdr`, `Sensitivity::Private`, `[human]`, or `commit: true`.
- **Files:** `htn-core/src/parser.rs`, `engine.rs`; `htn-server/src/room_worker.rs`, `pg_rooms.rs`.

---

## 6. Kernel Preload Scanner (`#3`)
- On room creation / Step 1 (`[human]`) open, scan stages $\le 2$ for sandbox templates (`agent37`, `kell-sec`, LaTeX) and static `- locator:` URLs.
- Pre-warm sandbox container and prefetch/verify static scripts asynchronously while the buyer fills Step 1.
- **Files:** `htn-server/src/room_worker.rs`; `htn-runtime-native/src/adapters/sandbox.rs`.

---

## 7. Step-Level DevTools — Edit & Replay from Step $N$ (`#6`)
- Add `POST /api/rooms/{room_id}/steps/{coord}/replay` accepting optional prompt/model/field override.
- Branch from Step $N-1$ revision snapshot, mark Step $N$ + transitive `reads` dependents `StepStatus::Stale`, re-run only invalidated subgraph.
- Expose **Edit & Replay from step** button in Workspace revision rail.
- **Files:** `htn-server/src/routes.rs`, `room_worker.rs`; `routing_kell_frontend/components/chat/WayRunPanel.tsx`.

---

## 8. Same-Origin Partitioning & SRI Lock-Pinning (`#7`)
- *(Already built in `ifc.rs`: confidentiality lattice, taint propagation, Rule of Two, FIDES/CaMeL `Untrusted` write gate, child rooms.)*
- Stamp structured `origin` (`kell:local`, `tool:<id>`, `model:<host>`, `procedure:<id>@v<N>`) on every blackboard field.
- Enforce explicit `postMessage`-style input projection: foreign-origin steps receive only explicitly wired keys, never ambient room keys/secrets.
- On publish, snapshot `sha256` of external `- locator:` scripts, MCP tool manifests, and nested `@vN` procedures.
- **Files:** `htn-core/src/blackboard.rs`, `ifc.rs`, `projection.rs`; `backend/app/services/publication.py`, `backend/app/submissions/review.py`.

---

## 9. 4-Layer Safe Auto-Resume (`#9`)
- **Layer 1 — Graph Durable Resume (DBOS/Restate model):**
  - Resume from next uncommitted step in Postgres `BlackboardDoc`; never re-run `Done` steps.
  - Auto-resume read-only/idempotent steps only; mutating `commit: true` steps require `idempotency_key = sha256(room_id, coord, attempt_epoch)` or pause for human reconciliation.
- **Layer 2 — Precondition `ETag` Gate (HTTP `If-Range`):**
  - Check `current_input_commit_hashes == checkpoint_input_commit_hashes` before resuming.
  - If upstream inputs mutated, mark `Stale` and re-run cleanly (never stitch stale partial output onto new inputs).
- **Layer 3 — Sandbox Workspace Resume (Disk CoW $\to$ Firecracker):**
  - On sandbox timeout/cancel/pause, snapshot `/work` + `/out` to `bb:sha256` blob store and mark artifacts `partial: true`.
  - Auto-resume hydrates `/work` in a fresh sandbox with prior transcript tail + diff; upgrade to Firecracker memory snapshots later for <30ms stateful resume.
- **Layer 4 — LLM Token-Stream Resume (`finish_reason == "length"`):**
  - Inspect `finish_reason` / `stop_reason` on every model span (log in OTel); never treat HTTP 200 as complete.
  - Auto-continue max **2 hops** (prefer assistant-prefill; else 200-char tail anchor + deterministic suffix-prefix overlap trim; abort on repeat/stall).
  - If still truncated at cap, run deterministic repair (`json_repair` / HTML5 auto-close), commit explicitly tagged `partial: true`, and evaluate `- check:` / fallback.
- **5 Hard Invariants:**
  1. Idempotency gate on `commit: true`.
  2. Input `ETag` match before resume.
  3. Bounded hop/retry/cost cap.
  4. Honest `partial: true` tagging (never silently commit truncated output as `complete`).
  5. Deterministic seam stitching + Wire Normalizer.
- **Files:** `htn-core/src/engine.rs`, `blackboard.rs`, `normalize.rs`; `htn-server/src/room_worker.rs`; `htn-runtime-native/src/adapters/`.

---

## Rollout Waves
1. **Wave 1 (Reliability & DX):** `#1 Canonicalizer` + `#2 Wire Normalizer` + `#3 Fallback Chains` + `#9 Layer 4 (Truncation Resume)`
2. **Wave 2 (Speed & Cost):** `#4 MIME Blackboard` + `#6 Preload Scanner` + `#5 Step Caching` + `#9 Layers 1–3`
3. **Wave 3 (Debugging & Security):** `#7 Step Replay DevTools` + `#8 Origin Partitioning & SRI Pinning`

---

## Technical Research Notes (Per Component)

1. **Forgiving Canonicalizer (`#1`):**
   - *Prior art:* HTML5 tree-construction recovery; `rowan` / `cstree` lossless Green/Red CSTs (`rust-analyzer`).
   - *Takeaway:* Hand-written recursive descent with synchronization tokens + `Vec<Diagnostic>` beats parser generators for mixed Markdown+DSL blocks — isolates errors to one step block without failing the file.
2. **Kernel Wire Normalizer (`#2`):**
   - *Prior art:* Rust `llm_json` / `anyrepair`, Python `json_repair`, native structured outputs (`json_schema` strict mode).
   - *Takeaway:* Always run `<think>` strip $\to$ fence unwrap $\to$ strict `serde_json` first $\to$ BNF repairer fallback (never custom regexes for nested JSON).
3. **Fallback Chains (`#3`):**
   - *Prior art:* Envoy / Rust atomic `CircuitBreaker` (`Closed` $\to$ `Open` after $N$ failures $\to$ `Half-Open` after cooldown).
   - *Takeaway:* Pair `A | B` syntax with a per-endpoint circuit breaker so a dead primary fails over in <1ms across Steps 3–25 instead of burning 30s timeouts per step.
4. **MIME & Content Negotiation (`#4`):**
   - *Prior art:* RFC 9110 (`Accept` q-values + `Content-Type`), Rust `mime` + `infer` (magic-byte sniffing) + `mime_infer` (extension fallback).
   - *Takeaway:* Cascade `explicit hint` $\to$ `infer` magic bytes $\to$ `application/octet-stream`; respect `nosniff` and normalize `charset=utf-8` parameters.
5. **Content-Addressed Step Caching (`#5`):**
   - *Prior art:* Bazel REv2 / Buck2 **Action Cache (AC) + CAS** separation; Nix hermetic derivations.
   - *Pitfalls to guard:* (a) **Cache poisoning** via prompt injection — only cache `- check:`-verified outputs with strict ACLs + `no-store` for `strict_zdr`/`Private`; (b) **Thrashing** from volatile timestamps/UUIDs — strip volatile fields from key hashes; (c) **Blob bloat** — keep heavy artifacts in `bb:sha256` object storage, store only manifest pointers in AC.
6. **Kernel Preload Scanner (`#6`):**
   - *Prior art:* E2B / Daytona warm pools (<90ms), Modal / Fly Sprites filesystem checkpoints, AWS Lambda SnapStart microVM memory snapshots (~28ms).
   - *Takeaway:* Speculative boot triggered on Step 1 (`[human]`) open + warm pools for top templates (`kell-sec`, `latex`, default Python/Node) removes perceived cold-start latency immediately.
7. **Step-Level Replay DevTools (`#7`):**
   - *Prior art:* **LangGraph Time-Travel** (append-only checkpoint forking for side-effectful LLM nodes) + **Salsa** (Rust incremental DAG recomputation with output-hash short-circuiting).
   - *Takeaway:* Fork from Step $N-1$ snapshot; if re-running Step $N$ yields an identical output hash, **short-circuit** and spare Steps $N+1\dots$ from re-running.
8. **Same-Origin Isolation & SRI Pinning (`#8`):**
   - *Prior art:* W3C Subresource Integrity (SRI); 2025–2026 MCP security defenses against **Tool Poisoning** (hidden prompts in `tools/list` descriptions) and **MCP Rug Pulls** (silent remote schema/description edits post-approval).
   - *Takeaway:* Hash-pin exact `tools/list` metadata (name + description + inputSchema) and external `- locator:` scripts on approval; any single-byte mismatch blocks dispatch until re-approved.
9. **4-Layer Safe Auto-Resume (`#9`):**
   - *Prior art:* **DBOS / Restate** (Postgres-native transactional durability + inner-loop journaling), **HTTP RFC 9110 `If-Range`** / `tus.io`, **Firecracker + `fsfreeze`**, and bounded `finish_reason == "length"` continuation.
   - *Takeaway:* Enforce all 5 invariants (idempotency gate on `commit: true`, input `ETag` match, max 2 LLM continuation hops, honest `partial: true` tagging, overlap-trimmed seam stitching).
