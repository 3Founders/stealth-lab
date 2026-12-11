# Slice 15 — Non-Manual Testing & AI User-Simulator Architecture

> **Goal:** Eliminate manual QA across Kell's full stack (`procedure.md` parser → `kell-mcp` compiler & review → `htn-kernel` DAG/blackboard/escrow → real production tools → Studio & Rooms UI + Canvas) using a 6-layer automated testing architecture that includes **AI-Simulated Human-in-the-Loop (HITL) Runs** grounded in SOTA agent evaluation literature.

---

## 1. Literature & Industry Priors

| Prior / Framework | Core Idea | Direct Mapping to Kell |
| :--- | :--- | :--- |
| **$\tau$-bench (Sierra)** | Tripartite **Tool–Agent–User** loop where an LLM User Simulator holds a hidden persona & goal, interacts across multiple turns, and grades state mutations. | Maps 1-to-1 to Kell's **Tools (`tool://`) – Kernel/Model Steps – User (`human:self` checkpoints)** over a shared Blackboard. |
| **$\tau^2$-bench (Dual-Control)** | *Both* the user and the agent mutate shared environment state (files, preferences, approvals). | Mirrors Kell Rooms where users upload images/PDFs in Step 1, edit blackboard fields, and answer mid-run HITL checkpoints (e.g., Step 6). |
| **$\text{pass}^k$ Reliability Metric** | Measures probability that a workflow passes *all* $k$ repeated trials (penalizing stochastic flakiness that `pass@k` hides). | Tracks whether a published Way (like `procedure8` or `procedure9`) reliably reaches `VERIFIED` 3/3 or 5/5 times against live production tools. |
| **VCR / Cassette Replay (`vcrpy` / `wiremock`)** | Record real HTTP/MCP/LLM traces once and replay deterministically in CI in < 2 seconds at \$0 cost. | Lets every PR run full `procedure8`/`procedure9` DAGs without external rate-limit flakiness or token burn. |
| **Playwright + Stagehand (`act`/`extract`/`observe`)** | Deterministic Playwright core for auth & visual snapshots (`toHaveScreenshot()`) paired with semantic VLM actions to survive UI refactors. | Tests Kell Studio (upload, review badges, Guided/Markdown sync, Harness selector) + Rooms (live step progress, HITL resume, Canvas `<iframe>` slide navigation). |
| **Calibrated LLM-as-a-Judge (DeepEval / Braintrust / LangSmith)** | Structured JSON rubrics verified against golden human-labeled traces. | Audits citation provenance (every URL in HTML/LaTeX outputs must exist in upstream tool outputs) and deliverable completeness. |

---

## 2. The 6-Layer Non-Manual Testing Pyramid

### Layer 1 — Deterministic Compiler & DAG Golden Tests (PR Gate, < 10s)
- **Scope:** `htn-kernel/crates/htn-core` (`cargo test`) + `backend/tests/` (`pytest`).
- **Assertions:**
  - Every `procedure.md` syntax construct (`2a`/`2b` parallel branches, `2a.1`→`2a.2` intra-branch chains, `- sweep:`, `$.opt?`, 4-bracket `[model][ep][harness]`, `[agent][ep]`, `[python][url]`, nested `[procedure]`) compiles to the exact expected HTN DAG edges (`depends_on`) and blackboard input bindings.
  - Role-assignment prompts pass review while genuine prompt-injection payloads are rejected.
  - Slugged approved tools (`tool:web/web_fetch`, `tool:exa/web_search_exa`) resolve cleanly in `review.py::_tool_runnable`.

### Layer 2 — VCR / Cassette Replay E2E (PR Gate, < 5s, \$0 Cost)
- **Scope:** Full `kell-mcp` + `htn-kernel` execution with a recording/replaying mock `HTN_TOOL_GATEWAY` and `HTN_MODEL_ENDPOINT`.
- **Assertions:**
  - Replay recorded production traces for `procedure8_full_stack_test.md` and `procedure9_edge_cases_all_capabilities.md`.
  - Verify zero drift in blackboard keys, escrow hold/capture math, and artifact extraction (`/out/*.pdf`, `.html`, `.tex`).

### Layer 3 — Trajectory & Concurrency Evaluation (PR + Nightly)
- **Scope:** Inspect kernel event logs (`snapshots` / SSE stream) rather than only final outputs.
- **Assertions:**
  - **True Parallelism:** `2a`/`2b` and `5a`/`5b` execute concurrently via `InvokeParallelBatch` (`tokio::join!`), proving wall-clock time `< sum(branch_durations) * 0.75`.
  - **Sweep Fan-Out:** `- sweep:` spawns $N$ parallel shards and joins deterministically in index order.
  - **Optional Input Hygiene:** Omitted optional fields (`$.optional_notes?`) stay *absent* from the blackboard (never seeded as `""`).
  - **HITL Park/Resume Integrity:** Mid-run `SUSPENDED` step parks without re-executing completed Steps 1–5 upon `human-callback`.

### Layer 4 — Chaos & Fault-Injection Suite (Nightly)
- **Scope:** Fault-injecting proxy sitting between `htn-kernel` and tool/model gateways.
- **Injected Faults:**
  - `502 Bad Gateway` / `401 Unauthorized` on one parallel branch (`2a`) while `2b` succeeds.
  - Timeout on 1 of 3 `- sweep:` shards.
  - Malformed JSON returned by a sweep-planner step.
  - Truncated LaTeX output missing `\end{document}`.
- **Assertions:** Partial outputs & spend are preserved; downstream steps refuse to fabricate citations or fake green verdicts; escrow rolls back cleanly on terminal failure.

### Layer 5 — Hybrid Playwright + Stagehand UI E2E & Visual Regression (Pre-Release / Post-Deploy)
- **Scope:** Headless Chromium against live staging/production (`https://www.kell.org.in`) using **real production tools** (no mocked backend).
- **Critical UI Flows Verified:**
  1. **Studio Authoring:** Upload/paste `procedure8` & `procedure9`, verify Guided ↔ Markdown sync, verify 0 rejected steps, verify inline red highlight on an intentionally broken step.
  2. **Rooms Execution:** Click Run → fill intake form (leaving optional image/file blank, then a second run with a real PNG + `.md` fixture) → assert blinking running indicator → assert nested/parallel steps update live via SSE/WebSocket.
  3. **Canvas Inspection:** Assert `executive_deck.html` renders inside sandboxed `<iframe>`, clicking `Next` increments slide counter, file switcher cleanly opens `benchmark_report.tex` and `rigor_audit.md`, canvas scroll is independent of global scroll, and `toHaveScreenshot()` catches layout regressions against `docs/design.md`.

### Layer 6 — AI-Simulated Human-in-the-Loop (Synthetic User Simulator)
Replaces manual human testing of interactive & multi-turn Ways with an autonomous **LLM User Simulator** patterned after $\tau$-bench / $\tau^2$-bench:

#### Architecture
1. **Persona Bank (`tests/e2e/personas.yaml`):**
   - `power_user_concise`: Supplies exact technical prompts, uploads a real architecture PNG + `.md` spec, gives crisp approval at mid-run HITL checkpoints.
   - `minimal_user_omissions`: Supplies only required fields, skips all optional inputs (stress-testing `$.opt?` and vision fallback paths).
   - `impatient_changer`: Mid-run at Step 6 HITL checkpoint, *changes direction* ("Drop gVisor cold-start details, emphasize seccomp-bpf syscall overhead instead") to verify downstream steps actually incorporate mid-run human overrides.
   - `adversarial_user`: Attempts prompt injection in Step 1 inputs and uploads an oversized or malformed file to verify safety rails.
2. **Two Execution Modes:**
   - **API-Level User Simulator (`tests/e2e/sim_runner.py`):** Connects to live `kell-mcp` + `kell-kernel` SSE stream. Whenever a room emits `SUSPENDED` / `waiting_human`, the User Simulator reads the step's `do:` instructions, declared `needs:`, and upstream blackboard summary, generates a persona-consistent JSON payload, and posts it to `POST /api/rooms/{room_key}/steps/{coord}/human-callback` (or `POST /v1/rooms/{id}/respond`).
   - **Browser-Level User Simulator (Playwright + Stagehand):** Drives the actual Kell web UI as a real human user—filling forms, clicking Run, waiting for the mid-run HITL prompt card to appear in the Room pane, typing the simulated human response, and inspecting the rendered Canvas with a Vision LLM Judge to flag visual/UX defects.
3. **Reliability Scoring ($\text{pass}^k$):**
   - Run each golden procedure (`procedure8`, `procedure9`) $k = 3$ times per nightly cycle against **live production tools** (`tool:exa/web_search_exa`, `tool:web/web_fetch`, live models/harnesses).
   - Report both `pass@1` and `pass^3` alongside p50/p95 wall-clock latency, cost in INR, and LLM-as-a-Judge citation provenance score (must be $\ge 0.95$).

---

## 3. Horizontal Implementation Slices

| Slice | Deliverable | Target Files | Gate |
| :---: | :--- | :--- | :--- |
| **15.1** | Golden DAG & Compiler Regression Suite (all syntax constructs + intra-branch visibility + concurrency unit test) | `htn-kernel/crates/htn-server/tests/parallel_batch_e2e.rs`, `backend/tests/test_syntax_golden.py` | Every PR (< 15s) |
| **15.2** | VCR Cassette Recorder/Replayer for `HTN_TOOL_GATEWAY` & `HTN_MODEL_ENDPOINT` | `backend/tests/vcr_gateway.py`, `backend/tests/cassettes/p8_p9/` | Every PR (< 10s) |
| **15.3** | Trajectory Evaluator & Chaos Fault-Injection Harness | `backend/tests/test_trajectory_and_chaos.py` | Nightly CI |
| **15.4** | AI User Simulator (`τ`-bench style) with 4 personas & live `human-callback` driver | `backend/tests/e2e/sim_user.py`, `backend/tests/e2e/personas.yaml` | Nightly CI (Live Prod Tools) |
| **15.5** | Playwright + Stagehand UI E2E + Canvas Visual Regression (`Studio → Rooms → Canvas`) | `routing_kell_frontend/e2e/studio_rooms_canvas.spec.ts` | Post-Deploy / Pre-Release |
| **15.6** | Calibrated LLM-as-a-Judge Provenance & Deliverable Scorer + $\text{pass}^k$ Dashboard Report | `backend/tests/e2e/judge.py`, `.github/workflows/nightly-e2e.yml` | Nightly Summary Artifact |

---

## 4. Non-Negotiable Rules for Production-Tool E2E Runs
1. **Never mock tools in the Nightly / Post-Deploy lane:** Always invoke real production endpoints (`tool:exa/web_search_exa`, `tool:web/web_fetch`, live `kell-mcp` model gateway, live Modal sandbox).
2. **Fail loud on broken tools:** If a production tool returns empty results (e.g., datacenter IP rate-limit on `web_search`), the trajectory evaluator flags a **Tool Health Warning** even if a sibling branch (`2b`) masks it.
3. **Zero fake greens:** If a Canvas `<iframe>` fails to render, has a JS error, or citations don't trace back to upstream tool outputs, the run fails even if the HTTP status is `200 OK`.
