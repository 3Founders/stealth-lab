# Spec & Slice Progress Log

> Agents: read [`rules.md`](./rules.md) first. Update this table whenever you start, advance, block, or finish a spec.

## Active & Recent Specs

| Slice / Spec | Doc | Status | Commits | Deployed | Notes / Remaining |
|---|---|---|---|---|---|
| **Slice 22** — Content-Addressed Revision DAG, Sub-Step Commits, CQRS, Claim-Check, & 3-Way Merge | [`docs/blinkit/slice22spec.md`](./docs/blinkit/slice22spec.md) | `DEPLOYED` | `7480c586` | `kell-mcp` (`65d0c5a6`), `kell-run-worker` (`e95f8df5`), `kell-kernel` (`66f6b59a`) | Implemented all 3 phases: CQRS (`room_state` fillfactor=80 + `lease_epoch` fencing, `room_revisions`, `room_kernel_events`, `room_step_journal`, `277_slice22_cqrs_revisions_journal.sql` applied to prod Postgres), `schema_version=2` + `upcast_blackboard()`, >16 KiB Claim-Check auto-spill + compress-then-encrypt + GC, O(1) Merkle `tree_hash` CAS checkout, Level 0/1/2 KV-cache-stable Progressive Disclosure, unprivileged `--reflink=auto` CoW branches, and pure-Rust recursive JSON + Histogram 3-way merge. Verified: 71 Rust + 4 Python tests passing. |
| **Slice 21** — Warm `pi` Sandboxes, `bb:` Workspace Tree, Locators, IFC 2-Zone, Per-Step Hygiene | [`docs/blinkit/slice21spec.md`](./docs/blinkit/slice21spec.md) | `DEPLOYED` | `50073ce4` | `kell-mcp` (`72947ba6`), `kell-run-worker` (`131eaf2b`), `kell-kernel` (`55017bfc`) | Warm `(run_id, zone, template)` Agent37 pool, per-step `/out/<coord>` + `TMPDIR` hygiene, `POST /agent/sweep`, `/workspace/checkout` & `/commit`, `DELETE /run/{run_id}` teardown, `BlackboardDoc.workspace_tree` (`bb:sha256/`), `SandboxZone` 2-zone IFC, first-class `- locator:`. Verified: 87 Python + 65 Rust tests passing. |
| **Slice 20** — HTML5 Codec, Bounded Revisions, SQLite WAL, Bulkheads, Canvas CSP | [`docs/blinkit/slice20spec.md`](./docs/blinkit/slice20spec.md) | `DEPLOYED` | `a446cb9d` | `kell-kernel`, `kell-mcp`, Vercel | HTML5 RAWTEXT ledger, bounded revisions, SQLite WAL, Axum body limits, tiered HTTP bulkheads, Canvas CSP, symlink-safe `/out` artifacts. |
| **Slice 19** — Kernel & Compiler Correctness Hardening | [`docs/blinkit/slice19spec.md`](./docs/blinkit/slice19spec.md) | `VERIFIED` | — | `kell-kernel` | Acceptance tests in `htn-kernel/crates/htn-core/tests/slice19_acceptance.rs`. |
| **Slice 18** — Plain-Language Docs & Meta Copy Sweep | [`docs/blinkit/slice18spec.md`](./docs/blinkit/slice18spec.md) | `DONE` | — | `origin/main` | Docs & website meta updated. |
| **Slice 17** — Tool & Model Routing / Creator Verification | [`docs/blinkit/toolmodelroutingslice17spec.md`](./docs/blinkit/toolmodelroutingslice17spec.md) | `IN_PROGRESS` | — | — | Gateway-only model dispatch active in `native_hal.rs`. |
| **Slice 16** — Context Management & Budgets | [`docs/blinkit/ContextManagement_slice16_spec.md`](./docs/blinkit/ContextManagement_slice16_spec.md) | `DEPLOYED` | — | `kell-kernel`, `kell-mcp` | Wired in `native_hal.rs` (`model_context_budget_bytes`). |
| **Slice 14** — Creator Earnings & Settlements | [`docs/blinkit/CreatorEarnings_slice14spec.md`](./docs/blinkit/CreatorEarnings_slice14spec.md) | `DEPLOYED` | — | `kell-mcp` | Payouts & attribution active. |

---

## Recent Non-Slice Fixes (Log)

- **2026-12-13** (`ef6717fb`, pushed `origin/main`): Renamed `Needs:` / `- needs:` to `Inputs:` / `- inputs:` across `studio-markdown.ts`, `syntax.md`, `publication.py`, and `docs/blinkit/procedures/SYNTAX.md` (keeping legacy `Needs:` / `- needs:` accepted).
- **2026-12-13** (`0ac6f9e5`, deployed `kell-mcp` `e3a19b18`, `kell-run-worker` `2bed3dd3`, `kell-kernel` `eb7e7218`): Scrubbed double slashes from all emitted internal URN origins (`bb:sha256/`, `tool:`, `db:procedures/`, `db:goals/`, `goal:`) across backend, `htn-kernel`, frontend, and docs while keeping legacy `scheme://` parsing backwards compatible (25 Rust + 135 Python tests passing).
- **2026-12-12** (`22fcf880`, `f7784140`, deployed `kell-mcp` `8994a4a4`, `kell-run-worker` `6ada803d`): Wired **Hinoki Offensive One** (`hinoki-offensive` at `https://inference.hinoki.security/v1`) as a platform connection (`deploy/provider_connections.json`, `accounts.py`, migration `276_hinoki_provider_policies.sql`, `HINOKI_API_KEY` on Railway) + canonical alias support for `hinoki/hinoki-offensive` and platform catalog matching in `review.py`.
- **2026-12-12** (`64eac734`, `b614419b`, deployed `kell-mcp` `79fdb634`): Fixed `sample_runs.py` & `auto_price.py` — pure author-example materialization (no synthetic poisoning/fake CSV), `_drive()` polling through `"queued"`, CLI tool gateway wiring, step-scaled timeout up to 35m, and startup backfill for deploy-interrupted `auto:estimate` Ways.
- **2026-12-12** (`da9c3710`): Eliminated stuck `"Measuring…"` state via instant provisional estimates + measurement upgrades + `sweep_unpriced()`.
- **2026-12-12** (`a6b1f0a9`): Multi-output steps (`- outputs: k1, k2`), `$KELL_OUTPUT_DIR=/out` artifact harvesting, `htn-kernel` `seal_step_artifacts()`, and `\texttt{}` LaTeX sanitizer.
