# Overview — the Way Room Execution Stack

> Plain-English guide to how the execution stack works, how the 9 slices (`S01`–`S09`) fit together, and what is built right now.
> Build order & agent rules: [`docs/agents.md`](../agents.md) · Live audit & upgrade plan: [`revision.md`](./revision.md) · Investor & ops metrics: [`metrics.md`](./metrics.md) · Historical pricing notes: [`README.md`](./README.md) · Contracts: [`slice01spec.md`](./slice01spec.md)–[`slice09spec.md`](./slice09spec.md).

---

## 1. The Big Picture (How a Run Actually Works)

A user searches for a **Goal**, picks (or writes) a **Way** — an executable `.procedure.md` workflow — pays once if paid, and runs it inside a unified **Way Room** (`RoomView` + `WayRunPanel` in `routing_kell_frontend/`).

Think of the stack as **three clean layers with one job each**:

```text
Browser (routing_kell_frontend/ — Vercel)
  └─ Opens /chat?room=<id>, shows Guided Deck (or Workspace Inspector), renders outputs in RunFilePanel
       │ HTTPS (Supabase JWT) + SSE (Last-Event-ID)
       ▼
Product Gateway (backend/ — FastAPI + Postgres + Object Storage)
  └─ Checks room membership & tier/price rules, holds files in raw_objects + room_blobs ACL,
     owns /account/models, /account/tools, Razorpay checkout, and /review inbox.
     Never runs workflow steps itself; forwards authenticated identity via X-HTN-Subject + HTN_INTERNAL_TOKEN.
       │ Internal HTTP + SSE relay
       ▼
Execution Kernel (htn-kernel/ — Rust htn-server)
  └─ Claims rooms from Postgres (way_runs via FOR UPDATE SKIP LOCKED + lease_epoch fencing),
     runs steps deterministically on workspace.html, enforces IFC privacy + ## Verify gates,
     pauses safely for humans/tools/child rooms, and pushes live revisions over SSE.
```

**Why split FastAPI and Rust?** FastAPI handles users, billing, memberships, and object storage; the Rust kernel owns crash-safe step execution, replayable `workspace.html` state, verification gates, and privacy rules. Neither guesses what the other already committed.

### Two Authoring Doors, One Compiler ([`creators.md` §3](./creators.md))

Anyone less technical than ChatPRD should be able to create Goals and compose complex multi-step Ways without learning YAML boilerplate:
- **1-Line Goal & Simple Markdown Shorthand:** A Goal starts as a single sentence (`# Make me a presentation`); a Procedure reads like a checklist (`Needs:`, numbered steps, optional `- check:` and `- group:`). One pre-parse compiler turns shorthand or Guided Builder cards into canonical `.goal.md` / `.procedure.md` before running — never two separate runtimes.
- **Step Isolation + Optional `context_group`:** Every step defaults to 1 isolated prompt (with static-prefix KV caching for concurrent steps and clean pin/re-runs); sequential steps on one model can opt into `- group: <name>` when tight turn continuity helps (`S03 §3.7`).
- **Simple Builder & Prompt Improver UI:** Guided cards + 1-click **"Improve step"** directly inside `WayRunPanel` let builders tune prompts/checks against saved room inputs without editing raw markdown.
- **Safe `0 -> 1` & `1 -> N` Creator Studio ([`creators.md`](./creators.md)):** New Ways get `IFC` privacy maps and tier/price simulators; existing Ways improve safely via a `step_refutations` failure inbox, Stage 0 `shadow_replay` diffs (`clearinghouse.rs`), 5% `MicroCanary` rollouts, and 1-click fork-to-specialize.

---

## 2. The Stack, Layer by Layer

| Layer | What it is | Where it lives | Slices |
|---|---|---|---|
| **UI** | Chat + Way rooms together in `RoomView.tsx` (`components/chat/WayRunPanel.tsx`, Guided Deck + Workspace Inspector + [`RoomRail.tsx`](../../routing_kell_frontend/components/chat/RoomRail.tsx) `"Up Next"` rail), `RunFilePanel`/`ArtifactView`, checkout (`/way/[id]/paid`), `/task`, `/account/*`, `/review` + `/moderation/margins` (`app/globals.css` tokens + [`docs/ios_animation.md`](../ios_animation.md)) | `routing_kell_frontend/` (Vercel) | S02–S09 |
| **Product plane** | FastAPI + Postgres + `object_storage`: rooms, `room_blobs`, single-run purchases, tier caps, model/tool gateways, `human_jobs`, canonical Goal search, recommendations & ads | `backend/` (`Migration 250–260`) | S01–S09 |
| **Kernel** | Durable, resumable engine: `workspace.html` blackboard, `snapshot_json()`, `IFC` taint rules, lease-fenced workers, child rooms (`PgRooms`; SQLite only for standalone `--no-postgres` CLI/tests) | `htn-kernel/` (`htn-core`, `htn-runtime-native`, `htn-server`) | S01–S07 |

---

## 3. Slice Roadmap & Live Status

| Slice | Name | What it gives you | Status (2026-12-10) | Spec |
|---|---|---|---|---|
| **S01** | Kernel safety, identity & byte store | Two workers never overwrite each other (`lease_epoch`), human pauses survive server restarts, caller identity (`X-HTN-Subject-Token` + `X-HTN-Subject`) is verified, and uploaded/produced files live in one store (`raw_objects` + `room_blobs` ACL) | ✅ **Done & deployed (`7feab210`, `5b88978f`, `453b9428`, `85a51f50`)** | [slice01spec.md](./slice01spec.md) |
| **S02** | Live Way Room & artifact canvas | One unified Way Room (`/trial` retired to `308`), resumable SSE (`Last-Event-ID`), chat `LISTEN/NOTIFY` push sync, video/audio/HTML/PDF canvas with HTTP `Range: 206`, explicit 8-state step lifecycle, pin/unpin, typed intake controls, run naming, `"Built by"` card, and `[ Guided \| Workspace ]` toggle | ✅ **Code shipped (`617b76a7`, `a5d15844`, `1f362949`, `2389ddeb`, `ee02fa88`)** *(only live 10-client SSE storm test left)* | [slice02spec.md](./slice02spec.md) |
| **S03** | Multi-model gateway | Normal buyers run specialized/HF/custom models (e.g. Hinoki) with zero buyer keys alongside DeepInfra defaults; steps declare `auto` vs non-replaceable `pinned`; `PRIVATE` data respects ZDR checks, optional sequential `context_group`, + `/account/models` | ✅ **Done & verified live (`ddb5b970`, `3b351472`, `685d1b78` `db/252`, `f5767590`)** | [slice03spec.md](./slice03spec.md) |
| **S04** | Self-serve tools | Creators/users add MCP & HTTPS tools (`/account/tools`) with SSRF parity (`ssrf_vectors.json`), pinned schemas, OAuth/BYOK vault + re-consent, wholesale `public` tool discovery (`§3.8.1`), and inline room consent pauses (`needs_credential`) | ✅ **Done & deployed (`5abf63d9`, `a353e4a6` live tool bridge, `362cc86f`)** | [slice04spec.md](./slice04spec.md) |
| **S05** | Money, input caps & canonical Goals | One upfront Razorpay price capped by pre-run tier `size_limit` (`422 InputExceedsTier`), DB idempotent room-per-purchase (`CreateRoom.purchase_id`), 7-way payouts (`255`/`256`), dual colon+legacy URNs (`urn.rs`), **1-line canonical Goals** (`goal:<id>`) & `/task` Goal + Way search | ✅ **Done (`c87848f2`, `7de949e2`, `c53592e3`, `e54a625e`, `cee8d983`, `e143c5d0`, `0b5e5316`)** | [slice05spec.md](./slice05spec.md) |
| **S06** | Experts & consultations | Postgres `human_jobs` (`db/257`) review queue, Rust `open_human_job` producer + claim enforcement (`32179bb5`), SSE/lease/`human:` hardening (`f8cafc60`, `4a90a697`), backend closure (`0bef2b37`, `db/261`), scoped `way_run_acl`, schema-driven `HumanForm`, `/review` + `/review/[id]` UI (`ce1dc16b`), and `human:`/`cred:` TTL reroute (`bf640a0c`) | ✅ **Code complete (`b00af080`–`bf640a0c`; `kell-mcp` deployed, `kell-kernel` ready to deploy)** | [slice06spec.md](./slice06spec.md) |
| **S07** | Hypertasks & Proof Inspector | Nested `[procedure]` steps (`depth <= 5`, concrete URL or canonical `goal:<id>` blocks) spawn child rooms (`PgRooms`, `db/258`), split causal royalties (`settlement.rs`), surface typed `Refutation` (`failed` vs `unknown`) proofs, Wasm/SSRF/SIGTERM/poison-pill hardening (`e079df7f`, `bf640a0c`), and Studio rollout inspector (`/studio`) | 🟡 **Backend (`9597ef6a`) + Kernel escrow/Wasm/SSRF/SIGTERM/TTL (`e079df7f`, `bf640a0c`) + `/studio` landed** *(Remaining: kernel child rooms + `step_refutations` + royalties + Postgres clearinghouse + Proof UI)* | [slice07spec.md](./slice07spec.md) |
| **S08** | Investor metrics & OTel observability | Postgres `v_way_unit_economics` (`db/259`) + extended `/moderation/margins` KPI scorecard (`GMV`, take rate, inference gross margin, first-pass rate, NRR, margin alarms) + `GET /v1/admin/metrics` + cross-engine locks (`0bef2b37`) + `traceparent` (`803c9697`) | ✅ **Backend, UI & `traceparent` gateway shipped (`9597ef6a`, `0bef2b37`, `803c9697`)** *(Remaining: Rust OTLP export + CI workflow expansion)* | [slice08spec.md](./slice08spec.md) |
| **S09** | Room recommendations, per-file credits, search & UI cleanup | Upgraded [`RoomRail.tsx`](../../routing_kell_frontend/components/chat/RoomRail.tsx), per-file `file_authors`, `SponsoredPlacements`, `db/260`/`263`/`265`/`266` multi-replica state + wallet/IVT settlement, `/studio` StackEdit editor, `§3.6` study steps (`human:self`) & `[model]` `prompt:`/`locator:`, + `§3.7` hybrid search/zero-empty-state, YouTube cards, 1-click `/account/tools` + `/v1/tools/probe` | ✅ **LIVE** (`ee500954`, `cd8c7469`, `dc4fc3fe`) | [slice09spec.md](./slice09spec.md) |
| **S10** | Paid & async commercial tools (Explee) + no-stroke elevation UI + kernel cutover | Self-serve `per_call`/`metered` tools (`db/267`), `202 Accepted` async jobs + HMAC callbacks + poller, kernel `WAITING_TOOL_JOB` + `POST /api/rooms/{id}/tool-callback` + `initial_fields`/`auto_complete_intake`, pre-call budget cap, `ROOM_RUNS_USE_KERNEL` cutover adapter, + site-wide zero-stroke UI sweep ([`docs/design.md`](../design.md)) | ✅ **LIVE** (`34cd8f1d`, `7adf879a`, `ca3b8f4e`, `db/267`) *(ready to flip `ROOM_RUNS_USE_KERNEL=true`)* | [slice10spec.md](./slice10spec.md) |

### What Unlocks What

```text
S01 (Safety & Blobs) ──▶ S02 (Unified Way Room + SSE) ──┬──▶ S04 (Tools / Consent)
                                                        ├──▶ S06 (Human Experts)
                                                        ├──▶ S07 (Child Rooms & Proofs) ◀── S05 (Settlements & Goals)
                                                        └──▶ S09 (Side Recommendations & Free-Run Ads)
                                                                       │
S03 (Multi-Model Gateway) ── standalone until billed in S05            ▼
                                                              S08 (KPIs, Margin Dashboard & OTel)
```

---

## 4. The Two Engineering Rules Behind Everything

1. **Evidence over opinion.** Nothing trusts a bare LLM claim or brand name. Costs are measured per run (`model_attempts`, `tool_calls`), correctness is checked by `## Verify` / `.wasm` gates / refutations and human reviewers, and every step exposes its exact state (`inputs_recorded | queued | running | retrying | produced | empty | failed | interrupted` paired with Rust `htn-core::StepStatus`).
2. **At-least-once delivery, exactly-once effect.** Networks drop, browsers close, workers crash, and webhooks retry. Every write is guarded by a stable idempotency key so retries never duplicate work or money:
   - Worker writes: `(lease_owner, lease_epoch)` fencing (`S01`)
   - Human pause resume: `callback_id` + `consumed_at IS NULL` (`S01`)
   - UI edits & mid-run adds: `base_revision` (`409` on mismatch), `edit_key`, `addition_seq` (`S02`)
   - Files: `bb:sha256/<hex>` (legacy `bb://sha256/<hex>` accepted) content address + `room_blobs` permission row (`S01`)
   - Billing & payouts: `uq_way_run_purchase`, `room_settlements` PK `room_id`, `refund_state` (`S05`)

---

## 5. What Changes for Users Once `S01`–`S07` Land

1. **Rooms never lose state or lie.** Close your laptop mid-run and reopen elsewhere: SSE `Last-Event-ID` catches up, your inputs stay attached to the right step, and pauses name exactly what they wait on (worker lease, tool auth, child room, or expert).
2. **Two views, one truth.** Buyers get a calm step-by-step **Guided Deck** + right-hand **Canvas**; builders/experts toggle `[ Guided | Workspace ]` to inspect the DAG, `workspace.html` fields, pins (`data-pinned`), and exact refutations.
3. **Zero-key specialist power + predictable cost.** Normal users run specialist models (DeepInfra, Hinoki, Hugging Face, small-model hosts) with zero setup keys; pre-run tier caps block oversized uploads before billing.
4. **Rich deliverables play in-page.** Decks, PDFs, images, and `.mp4` videos seek and render inside `RunFilePanel` (`Range: 206`, `Rendered | Source`).
5. **Real creator economy ([`creators.md`](./creators.md)).** One checkout splits earnings deterministically across procedure authors, upstream repos, custom models, tools, and human reviewers.

The measure of "done" is green exit tests in each slice (`S01`–`S07`) against real Postgres, Rust `htn-server`, and `routing_kell_frontend/` builds (separate from the research benchmarks in `experiments/harness/`).
