# Universal Protocol, Safety & HTML-Like Recursive Execution (`docs/blinkit/recursion.md`)

> Design reference for how Kell generalizes across **Models, Remote MCP, OpenAPI/HTTPS APIs, Agent Skills (`SKILL.md`), A2A Agents, Scripts, and Recursive Sub-Ways** — using the Web's battle-tested **HTML / `<iframe>` / CSP / Same-Origin Policy / Subresource Integrity** security model.

---

## 1. What Kell Supports Today vs. What Is Missing

| Capability / Protocol | Supported Today? | Current Mechanism | What Is Missing to Generalize Cleanly |
| :--- | :--- | :--- | :--- |
| **Custom Models** (DeepInfra, HF, Hinoki, OpenAI-compatible) | **Yes** | `/account/models`, `user_models.py`, `auto` vs pinned model ID | `POST /v1/models/probe` (`GET /models` auto-detect), domain-matched `auth_url`, `destination_host` credential reuse (`S10 §3.6`). |
| **Remote MCP** (Streamable HTTP + RFC 9728 OAuth) | **Yes** | `/v1/tools/probe`, `tool_registry.py`, `tool_oauth.py`, `tool://<reg>/<tool>` | `destination_host` credential reuse + tool-description **prompt-injection / tool-poisoning scanner** on approve. |
| **REST / OpenAPI / HTTPS APIs** | **Yes** | `/v1/tools/probe` (OpenAPI JSON/YAML), `tool_bridge.py`, `202` async jobs + HMAC callbacks | Built-in GitHub Repo Fetch tool (`S10 §3.5`) + optional `auth_url` for API-key signup redirects (`S10 §3.6`). |
| **Agent Skills (`SKILL.md`)** | **Partial** | `skill_ingestion.py` + `studio-markdown.ts` parser | First-class **4th step locator** (`skill://bb:sha256/...` or pinned raw URL) + `runner: model \| sandbox_opencode \| sandbox_openhands` + frontmatter tool auto-wiring. |
| **A2A (Agent-to-Agent)** | **Partial** | Adapter in `htn-runtime-native` | JWS-signed **Agent Card** verification + async task polling parity with `WAITING_TOOL_JOB`. |
| **Scripts & Sandboxes** | **Partial** | In-kernel Wasm (`wasm_sandbox.rs`) + Agent37 + Modal (submissions) | Unified multi-provider layer (`agent37 \| modal \| e2b \| daytona`) + safe per-step egress (`deny-all \| github \| public_only`) (`S10 §3.5`). |
| **Recursive Sub-Ways** | **Yes** | Rust kernel `SpawnSubWorkflow` (`goal:<slug>` / `.procedure.md`), `PgRooms`, `WAITING_CHILD`, `depth <= 5`, cycle guard, `slice_sub_budget`, read-graph royalties | Dynamic HATEOAS-style goal dispatch (letting a parent step invoke a Goal and automatically route to the winning/canary Way). |

---

## 2. Why "Just Adding a Locator" Is Not Enough

A locator (`tool://...`, `skill://...`, `goal:...`, `a2a+https://...`, `https://.../script.py`) is only an **address** — just like a URL in HTML. Adding a new URL scheme without enforcing a uniform security and execution contract creates immediate vulnerabilities (**Tool Poisoning**, **Indirect Prompt Injection**, **SSRF**, **Data Exfiltration**, and **Unbounded Spend**).

Every capability in Kell — whether it is a Model, MCP server, REST API, `SKILL.md`, A2A agent, Script, or Child Way — MUST pass through the **same 4-layer Universal Capability Contract**:

1. **Pinning & Integrity (Subresource Integrity / SRI):**
   - Every external executable or schema is pinned at approval time by content digest (`manifest_sha256` for MCP/OpenAPI, `bb:sha256/<hex>` for `SKILL.md`/Wasm, commit SHA for GitHub repos, JWS signature for A2A Agent Cards).
   - If the remote definition changes later, execution pauses and requires explicit re-approval (preventing rug-pull **Tool Poisoning Attacks**).
2. **Semantic Firewall & Least-Privilege Auth:**
   - Tool descriptions, OpenAPI summaries, and `SKILL.md` bodies cross a trust boundary into an LLM's context window. Screen them on registration/approval for hidden directive overrides (`"IGNORE PREVIOUS INSTRUCTIONS"`, cross-tool shadowing).
   - Bind credentials strictly to `destination_host` (with same-registrable-domain checks on `auth_url`). Secrets are injected only at the outbound gateway — **never** visible to prompts, child rooms, or sandboxes.
3. **Capability-Based Isolation & IFC Taint:**
   - Pure verifiers run in capability-zero **Wasm** (zero imports, fuel + memory caps).
   - Arbitrary scripts and coding-agent harnesses (`OpenCode`, `OpenHands`) run in isolated **MicroVMs** (`gVisor` / `Firecracker`) with `network: deny-all` by default; `public_only` egress is forbidden whenever `Data-Class: strict_zdr` or `PRIVATE` tainted fields are in scope.
4. **Metering, Durable Async Park & 2PC Settlement:**
   - Pre-call budget reservation + publisher daily caps stop runaway spend before dialing any external host.
   - Long-running tools, A2A agents, and child rooms return immediately and park durably (`WAITING_TOOL_JOB` / `WAITING_CHILD`) without holding a worker thread.
   - Side effects use two-phase `PendingCommit` (`READY_FOR_COMMIT` → deliver with idempotency key → `release_after_commit`), so failed effects roll back and refund automatically.

---

## 3. Recursive Execution: The HTML / Browser Architecture Analogy

Kell's `workspace.html` blackboard and Rust HTN kernel mirror the **Web Browser's security and transclusion model** almost 1-to-1. Treating a running Way like a browser rendering untrusted nested documents makes recursive execution both simple and provably safe:

| Web / HTML Primitive | Kell Execution Kernel Equivalent | Safety Property Guaranteed |
| :--- | :--- | :--- |
| **HTML Document / DOM** | `workspace.html` blackboard (`snapshot_json()`) | Single source of truth for both Guided Deck and Workspace Inspector; survives crashes and restarts. |
| **`<iframe>` Transclusion** | `SpawnSubWorkflow` (`goal:<slug>` / `.procedure.md` child room) | A parent Way delegates a step to a child Way in its own isolated room (`WAITING_CHILD`). |
| **Same-Origin Policy (SOP)** | Tenant-scoped `way_run_blobs (room_key, digest)` + IFC `inherited_sensitivity` | A child room can only read explicitly projected inputs — never the parent's full blackboard, secrets, or sibling blobs. Any `PRIVATE` input raises the child's taint ceiling automatically. |
| **`<iframe sandbox>` & CSP** | `trust_ceiling` (`PinnedDomain` / `SessionSandbox`) + per-step `network` (`deny-all \| github \| public_only`) | Least-privilege execution: untrusted code/tools cannot escape their declared network, filesystem, or budget envelope. |
| **Subresource Integrity (`integrity="sha256-..."`)** | `manifest_sha256`, `bb:sha256/...`, pinned GitHub commits, JWS Agent Cards | Remote tools, skills, and sub-Ways cannot silently mutate behavior after approval. |
| **`window.postMessage()`** | Declared `- inputs:` / `- outputs:` projection + `tool-callback` / child finish wakeup | Explicit, typed, auditable message passing across trust boundaries — zero shared mutable memory. |
| **HATEOAS (Hypermedia Links)** | `goal:<slug>` resolution + `clearinghouse.rs` cascade routing | The parent names *what Goal it needs*, not a hardcoded version; Kell routes to the verified stable/canary Way for that Goal automatically. |

---

## 4. Invariants for Safe Recursive Execution (Already Enforced in `htn-kernel`)

When Step $k$ of Parent Room $P$ spawns Child Room $C$ (`goal:<slug>` or pinned `.procedure.md`):

1. **Bounded Recursion & Cycle Prevention:**
   - Max depth `5` (`RECURSION_DEPTH_EXCEEDED`); ancestor chain checked before spawn (`RECURSION_CYCLE`). Refusals release the step hold and roll back cleanly.
2. **Escrow Slicing (No Double Charging):**
   - Parent's step reservation is released before `slice_sub_budget` carves the child's budget out of the parent's escrow ceiling (`budget_pct`). Child spend is accounted on the parent's row (`escrow::spent_inr`).
3. **Zero-Polling Durable Park & Wakeup:**
   - Parent persists `WAITING_CHILD` *before* child creation (`uq_way_run_child` makes retries idempotent). When the child reaches a terminal state (`VERIFIED` or `ROLLED_BACK`), it wakes the parent directly (with a 5-minute safety-net sweep).
4. **IFC Taint Inheritance:**
   - `inherited_sensitivity` elevates every child input to the maximum sensitivity read by the spawning step — a `PRIVATE` field can never be laundered into `INTERNAL` by crossing a room boundary.
5. **Causal Royalty Attribution:**
   - `settlement::read_graph_weights` computes attribution from the spawning step's declared outputs $\cap$ the child's written fields, splitting the parent's creator margin proportionally to upstream sub-Way authors without ever exceeding the parent's margin.

---

## 5. Recommended Next Protocol Milestones (Post-S10)

1. **Finish S10 §3.4–§3.6** (`goal_id` + `SPECIALIZES` filtering, multi-provider sandboxes + built-in GitHub Fetch, and symmetric 2-URL `auth_url` + `destination_host` credential reuse for Tools & Models).
2. **Add `Skill` as the 4th Step Locator** (`skill://bb:sha256/...` + `runner: model | sandbox_opencode | sandbox_openhands`) with a lightweight **manifest & `SKILL.md` prompt-injection screener** at approval time.
3. **Harden A2A Agent Cards** (JWS signature verification + `WAITING_TOOL_JOB` async polling) so external autonomous agents plug into the exact same 4-layer contract.
