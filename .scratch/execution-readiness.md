# Execution readiness: findings, gate, and start

Generated 2026-12-09. This is the one summary. It consolidates
`.scratch/way-collab-component-prompts.md` (20 collaboration components),
`.scratch/kernel-sandbox-components.md` (7 execution components), and the
read-only architectural audit.

Assumption: "hydrogen would review them" is read as **a human reviewer signs the
gate**. If it names a specific person or system, say so and the gate names them.

---

## Part 1 — Can the blackboard absorb arbitrary I/O mismatches?

**Short answer: no. It absorbs name and shape mismatches by explicit mapping, and
it turns shape mismatches into silent nulls.**

### What it absorbs

| Mismatch | Mechanism | Example |
|---|---|---|
| Different names | `outputs:` / `inputs:` maps | `outputs: { total: $.gross_inr }` -> `inputs: { amount: $.total }` |
| Nested -> flat | path walk | `outputs: { total: $.invoice.total }` |
| Flat -> nested | whole-object handoff | `inputs: { payload: $.invoice }` |
| Array element | index | `$.line_items[0].rate` |
| Number <-> string | four casts | `float()`, `int()`, `string()`, `len()` |

### What it does not

| Gap | Evidence | Consequence |
|---|---|---|
| No output schema per step | `FieldEntry` has `value, label, section, sensitivity, author, pinned` — no type (`blackboard.rs:122-131`) | A producer can change its output shape and nothing notices until a consumer runs |
| No cross-step type check | `projection.rs` evaluates untyped `Value` | `"1200"` vs `1200` fails at comparison, not at parse |
| Missing nested key is silent | `walk()` returns `Value::Null` (`projection.rs:786-806`) | A shape mismatch becomes `null`, the most expensive failure |
| Missing top-level field is hard | `UnknownPath` (`projection.rs:712`) | Good, but only at the top level |
| Four casts, no constructors | `float`, `int`, `string`, `len` (`projection.rs:628-660`) | No `bool()`, no array/object build, no `map`/`filter`/`split` |
| Reshaping needs a real step | no adapter primitive | An `http`/`wasm`/`python` step between producers and consumers |

### The fix, stated as a component

**X1 — `outputs_schema` per step + a preflight type pass.**

- Add `outputs_schema` to a step, mirroring the sanitizer's
  `allowed_output_schema` (`ifc.rs` already checks that at runtime).
- `preflight` walks every `inputs` path to its producing step and reports a
  type mismatch before the run starts, the same way it derives `required`.
- A missing nested key becomes a preflight error when the schema says the key
  exists, and a run error when the schema does not.
- This is additive: a step with no `outputs_schema` behaves exactly as today.

Until X1 lands, "arbitrary" is not a property you have. What you have is explicit
mapping with silent nulls on the edges.

---

## Part 2 — What is verified

| Surface | Evidence |
|---|---|
| Kernel | `cargo test --workspace --quiet` -> 125 passed, 0 failed, 2 ignored (`pg_rooms.rs`, gated on `HTN_TEST_DATABASE_URL`) |
| Frontend (trials client) | `npx vitest run tests/trials-client.test.ts` -> 9 passed |
| Parser, DAG, IFC, escrow, blackboard, wasm sandbox, blobs, manifest | Read + audit Section A |
| Trial room UI (blackboard, `workspace.html`, 409, `HumanForm`) | `TrialRoomView.tsx`, `lib/trials.ts` |
| GitHub importer | `github_import.py`, `github_importer.py` |

Not verified by anyone: the backend pytest suite, the harness suite, the full
frontend suite (`way-slides.test.tsx` has a known encoding failure), and the live
Railway deployment.

---

## Part 3 — What blocks execution in the web assistant

Ordered by what actually stops a person from running a procedure in the browser.
The audit's D1-D5 are the spine; items marked **+** are additions it does not cover.

| # | Blocker | Why it stops the web assistant | Where |
|---|---|---|---|
| B1 | **No `lease_epoch` fencing** | A retried worker overwrites a new worker's document: double execution, double billing | `pg_rooms.rs:256, 284, 404`; `room_worker.rs:297-365` |
| B2 | **ACL bypassed by the proxy** **+** | `room_canvas.py` sends no `X-HTN-Subject`; the kernel treats a missing subject as owner, so `room_acl` never applies | `room_canvas.py:64-76`; `routes.rs:1367` |
| B3 | **No `editor` role** **+** | `room_field` requires Owner, so a second person cannot write the blackboard even once B2 is fixed | `routes.rs:1498` |
| B4 | **Way rooms do not use the kernel** | Only `/v1/trials/{id}/run` reaches `POST /api/rooms`; `way_runs.start` runs inline | `way_runs.py:1214`; `trials.py:233` |
| B5 | **No SSE in the product** | `TrialRoomView` polls every 1500 ms because `room_canvas` does not proxy `/rooms/{id}/events` | `TrialRoomView.tsx:34-96` |
| B6 | **Structured refutations discarded** | A failed verifier shows `ASSERT_FAILED`, so no proof panel is possible | `engine.rs:725-750` |
| B7 | **`InvokeParallelBatch` is serial** **+** | Branches queue; "agents collaborate" is a document feature with no runtime | `runner.rs:240` |
| B8 | **A branch step cannot suspend** **+** | A human or an async agent inside a branch is rejected outright | `runner.rs:249` |
| B9 | **No agent identity on a field** **+** | `author` is `step:2a` or `human:<sub>`, never `agent:<id>` | `blackboard.rs:128` |
| B10 | **Same-field parallel writes are a hard refusal** **+** | Two agents writing `summary` fail the run; no owner or merge rule | `engine.rs:823` |
| B11 | **No `outputs_schema` / type pass** **+** | Part 1: shape mismatches are silent nulls | `projection.rs:786` |
| B12 | **`kell-api` deployment FAILED** | Nothing is live to test against | Railway |
| B13 | **Migration 248 unverified** | Thumbnail suggestions unproven | `backend/db/248_*` |
| B14 | **`daytona` selectable, unimplemented** | A person chooses a sandbox that silently runs on `agent37` | `GithubImportDialog.tsx:142`; `github_import.py:30` |
| B15 | **SQLite single-replica for registry/knowledge/problem_bank** | Blocks horizontal scale, not first use | `db.rs:84-197` |
| B16 | **Escrow not bridged to payments** | Numbers compute; no settlement into `creator_earnings` / `upstream_licences` | `escrow.rs`; `settlement.rs` |

### What is *not* a blocker for first use

- X1 (`outputs_schema`) — a correctness upgrade, not a gate.
- The `sandbox` executor and LangChain/Claude SDK agents — a capability, not a gate.
- Redline/veto of pending 2PC commits — needs a kernel affordance that does not
  exist; defer.
- OPFS / `htn-wasm-worker` in the browser — defer.
- Spreadsheet import, `htn wrap`, Policy Lens — defer.

---

## Part 4 — The gate a human signs

Each line is a claim with evidence. A reviewer signs the row, not the section.

### Gate A — correctness

- [ ] **A1.** `lease_epoch` exists in `way_runs` and SQLite; every write predicates
      on `lease_owner` + `lease_epoch`; a stale worker gets 0 rows and stops.
      *Evidence: a test that pauses a worker past `lease_ms`, lets a second claim,
      and asserts the first writes nothing.*
- [ ] **A2.** `X-HTN-Subject` is forwarded by `room_canvas`; a viewer gets 403 on a
      field write and 200 on a read. *Evidence: two-subject integration test.*
- [ ] **A3.** An `editor` role exists; an editor writes a field, a reviewer answers a
      human step, a viewer does neither. *Evidence: one test per (role, action).*
- [ ] **A4.** A failed `assert` records the verifier's structured `errors`, and the
      room can render them. *Evidence: a run that fails `3` in the due-diligence
      example and shows `arithmetic_errors`.*

### Gate B — the run path

- [ ] **B1.** A Way room starts a kernel room and the browser sees the run without
      polling. *Evidence: SSE frame captured in a test; no 1500 ms interval.*
- [ ] **B2.** `2a`-`2d` in the example run concurrently. *Evidence: overlapping
      `started_at` in the journal for four branches.*
- [ ] **B3.** A branch step that suspends for a human resumes. *Evidence: a run
      parked and resumed inside a branch.*
- [ ] **B4.** Every field shows its author, including `agent:<id>`. *Evidence:
      `workspace.html` with four distinct authors in one run.*

### Gate C — money

- [ ] **C1.** A run's escrow settles to `provider_call_ledger` and
      `creator_earnings` with matching amounts. *Evidence: one run, two ledger rows,
      same total.*
- [ ] **C2.** A retry after a lost lease does not re-bill. *Evidence: A1's test plus
      a charge count.*

### Gate D — deployment

- [ ] **D1.** `kell-api` deployment is green; `/healthz` and the run endpoint answer.
- [ ] **D2.** Migrations through the new number applied; `migrate.py --status` clean.
- [ ] **D3.** `daytona` is either implemented or removed from the picker and the API
      literal. *Evidence: the option is gone, or a job runs on it.*
- [ ] **D4.** The paid Way `01a1f4b9-...` has `produces` on all five steps and a
      non-null `measured_cost_paise`.

### Gate E — the honest limits, acknowledged

- [ ] **E1.** The reviewer accepts that agents collaborate by field handoff, not
      conversation. No mid-branch messaging.
- [ ] **E2.** The reviewer accepts that `a2a` agents are stateless per step and
      poll-only.
- [ ] **E3.** The reviewer accepts that `python` steps get 120 s, no network, and
      no dependencies until the `sandbox` executor lands.

A gate with an unchecked box is a no-go, not a caveat.

---

## Part 5 — What "start" means

Not a launch. One run, observed end to end.

**The first run:** the due-diligence procedure from the previous answer, in a room
with two people.

1. Person A uploads a contract. `1` tokenises it; `contract_text` becomes
   `INTERNAL`.
2. `2a`-`2d` run at once. Four agents, four disjoint field sets.
3. Person B watches the branches fill in. Each field shows its author.
4. `3` fails on purpose (a wrong total). The room shows `arithmetic_errors`, not
   `ASSERT_FAILED`.
5. Person B fixes `amount_inr` and pins it. `3` and `4` go `STALE` and recompute.
6. `4` writes the memo. `5` runs sanctions. `6` asks Person A to sign off.
7. `7` commits. Escrow settles. The room shows who did what, in order.
8. Export `workspace.html`. Re-import it. The field set is identical.

That is the demo that proves the architecture. If step 4 cannot fail *visibly*, the
proof story is gone and the rest is a form.

**Sequence to get there:**

1. B12, B13 — make it deployable. (Days, not weeks.)
2. B1, B2, B3 — correctness and roles. (The fence first; it protects money.)
3. B6 — structured refutations. (Prerequisite for step 4 above.)
4. B4, B5 — route Way rooms to the kernel and stream them.
5. B7, B8 — real concurrency and branch suspension.
6. B9, B10 — attribution and a conflict policy.
7. B16 — settle.
8. X1 — schemas. After the first run, not before.

---

## Part 6 — What this does not give you

- **No mid-branch agent conversation.** Field handoff at a barrier only.
- **No schema safety** until X1. A shape mismatch is a null today.
- **No horizontal scale** until B15. One `htn-server` replica is the ceiling.
- **No arbitrary agents** until the `sandbox` executor. Today an agent is `a2a`,
  `model`, `mcp`, `langserve`, or a single `python` script.
- **No proof panel** until B6, and no redline/veto until the kernel can cancel a
  pending commit — which it cannot today.
