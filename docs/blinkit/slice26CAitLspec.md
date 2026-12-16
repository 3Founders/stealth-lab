# Slice 26 — Coding-Agent-in-the-Loop (CAitL) for Project Q&A

> **Agents:** Read [`rules.md`](../../rules.md) before starting work and record spec status in [`progress.md`](../../progress.md).

## 1. Goal & Scope

When a Kell procedure runs against a user's project (e.g., a Directory-Sweep Security Audit, Architecture Review, or Technical Due Diligence), the procedure frequently needs **project-specific answers that only exist in the user's local workspace or active chat**—such as:
- Which directories/subdirectories contain the critical trust boundaries?
- What are the project's 3–5 core security or business-logic invariants?
- Is a specific config flag or middleware active in production?
- Does a candidate finding apply given local deployment/infra context?

Today, every `SUSPENDED` step assumes a **human** will manually read the prompt, go look up the answer in their repo, and type it into the browser.

**Slice 26** introduces **Coding-Agent-in-the-Loop (CAitL) for Project Q&A**: allowing the user's own coding agent (**Antigravity, Claude Code, Cursor, Codex CLI, OpenCode**) or connected web chat (**Claude.ai Web, ChatGPT Web**) to **attach to a Kell Room, receive suspended questions via zero-polling SSE/push, inspect the user's local workspace read-only, and submit the answer back to resume the run**.

### Explicit Scope Boundaries (What Slice 26 Is & Is NOT)
- **IN SCOPE (v1):**
  - External agent **answering questions** asked by a running Kell procedure (read-only project/workspace inspection; zero file edits or git pushes required on the user's machine).
  - **Zero-polling push** via blocking SSE/long-poll (`GET /v1/rooms/{id}/agent-wait`) backed by `kell-kernel`'s live event stream.
  - **Zero-setup 1-click handoff** from the Kell Room UI (`Hand off to Coding Agent`) for coding agents with shell/HTTP.
  - **Standard Remote MCP tools** (`mcp.kell.org.in/mcp`, Streamable HTTP + OAuth 2.1 + `SEP-1686` Tasks) for **Claude.ai Web**, **ChatGPT Web**, and MCP-enabled IDEs.
  - Strict **FIDES / policy separation** between `coding_agent`, `human_or_agent`, and `human`-only (`buyer` / `reviewer`) steps.
- **OUT OF SCOPE (Deferred to Future Slice 27+):**
  - External coding agents executing multi-file code refactors, applying patches, or pushing PRs on the user's machine.
  - A **small A2A v1.0 Agent Directory** (`.well-known/agent-card.json` + signed outbound webhooks for autonomous/framework agents like ADK, LangGraph, CrewAI, Cursor Background Agents). Slice 26's shared backend service is intentionally structured so Door 3 (A2A Directory) plugs in cleanly later without refactoring.

---

## 2. Architectural Mental Model: 1 Core, 3 Thin Doors

### Pull-In (Suspend) vs. Push-Out
In `htn-kernel/crates/htn-core/src/parser.rs`, executors fall into two shapes:
1. **Push-Out (kernel dials out):** `http`, `model`, `python`, `mcp`, `a2a` (`"AGENT"` already maps to `Executor::A2a` for reachable cloud agents).
2. **Pull-In / Durable Suspend (external actor dials into the Room):** `Executor::Human` (already has `pub assignee: Option<String>`).

A user's local coding agent lives behind their laptop firewall—`kell-kernel` cannot dial into it. Therefore, **at the kernel wire level, a CAitL Q&A step uses the exact same durable `SUSPENDED` boundary as `Executor::Human`**, differentiated by:
1. **`assignee` routing:** `buyer | reviewer` (human-only) vs. `coding_agent` (agent-targeted) vs. `human_or_agent` (first valid answer wins).
2. **FIDES & Policy Enforcement:** A `coding_agent` token is **refused (`403 HUMAN_APPROVAL_REQUIRED`)** on human-only sign-off steps, and its answers are tagged `actor_type = "coding_agent"` in the commit log/oplog.
3. **Zero-Polling Push:** `kell-mcp` listens to `kell-kernel`'s live SSE stream (`/rooms/{run_id}/events`) and wakes the waiting agent the millisecond the run suspends—**0 polling loops, 0 idle LLM tokens**.

### One Shared Backend Service, Three Client Doors

```
                        ┌─────────────────────────────────────────┐
                        │  room_agent_handoff.py (Shared Core)    │
                        │  - get_pending_question(room_id)        │
                        │  - wait_for_question(room_id, after_rev)│
                        │  - answer_question(room_id, payload)    │
                        │  - read_room_blob(room_id, sha)         │
                        └──────┬──────────────┬──────────────┬────┘
                               │              │              │
              ┌────────────────┘              │              └────────────────┐
              ▼                               ▼                               ▼
  ┌───────────────────────┐     ┌──────────────────────────┐    ┌──────────────────────────┐
  │ Door 1: Remote MCP    │     │ Door 2: 1-Click Room API │    │ Door 3 (Future): A2A     │
  │ (Standard)            │     │ (Zero-Setup UX Shortcut) │    │ Agent Directory          │
  │ Streamable HTTP +     │     │ Scoped krt1.* room token │    │ .well-known/agent-card   │
  │ OAuth 2.1 + SEP-1686  │     │ /agent-brief, /agent-wait│    │ + signed push webhooks   │
  │                       │     │ /agent-resume, /blobs    │    │                          │
  │ → Claude.ai Web       │     │ → Antigravity            │    │ → ADK / LangGraph /      │
  │ → ChatGPT Web         │     │ → Claude Code / Codex    │    │   CrewAI / Cloud Agents  │
  │ → Cursor / IDE MCP    │     │ → Cursor / OpenCode      │    │                          │
  └───────────────────────┘     └──────────────────────────┘    └──────────────────────────┘
```

### Model-Agnostic Q&A Principle (Opus 5.5 vs. Gemini 4 Neon)
Because the agent's job in Slice 26 is **1–3 turn read-only project Q&A** (not 25-turn multi-file refactoring), fast/cost-effective models like **Gemini 4 Neon** perform nearly identically to flagship models like **Claude Opus 5.5** at 3–5× lower cost and latency. Kell stays strictly **model-agnostic**: it validates the *answer contract* (`- check:` / non-empty structured output) rather than assuming which model the user attached, and logs optional `agent_client` / `model` telemetry on resume.

---

## 3. Procedure Syntax (`docs/blinkit/procedures/SYNTAX.md`)

Consistent with existing `[human]` steps in `SYNTAX.md`, Way authors configure CAitL Q&A steps via `- assignee:`:

```markdown
3. [Select target directories and security invariants][human][human:coding_agent]
   - assignee: coding_agent          # buyer | reviewer | coding_agent | human_or_agent
   - do: Inspect the local repository (read-only) and return the critical subdirectories to audit and 3-5 security invariants.
   - outputs: scope_and_invariants
   - check: $.scope_and_invariants != ''
```

### Assignee Semantics
| `- assignee:` value | Who Can Answer | UI Label | If Coding Agent Calls `/agent-resume` |
|---|---|---|---|
| `buyer` / `reviewer` *(default)* | Human only | `Needs your input` | **`403 HUMAN_APPROVAL_REQUIRED`** |
| `coding_agent` | Coding agent (human may override in UI) | `Waiting for coding agent` | **Allowed** (`actor_type="coding_agent"`) |
| `human_or_agent` | Either human in browser or coding agent (first valid resume wins) | `Needs input (you or coding agent)` | **Allowed** (`actor_type="coding_agent"`) |

*(Optional parser sugar in `htn-core/src/parser.rs`: accept `[human][human:coding_agent]` and `[coding_agent][room:agent]` as aliases that both compile to `Executor::Human` with `assignee = Some("coding_agent")`.)*

---

## 4. Component-by-Component Specification

### Component 1 — `/htn-kernel` (Rust: `htn-core` + `htn-server`)

#### Industry Benchmark & Pitfalls
- **Temporal Signals / Restate Awakeables / LangGraph `interrupt()`:** Production durable HITL engines treat every external resume as a **compare-and-swap (CAS)** state transition guarded by an **idempotency key**. Without CAS, a `human_or_agent` step suffers from race conditions (human + coding agent both submitting simultaneously) or duplicate side effects on HTTP retry.
- **CaMeL (DeepMind) & FIDES (Microsoft Research):** Untrusted external data must be separated from privileged control flow via explicit integrity labels and cryptographic nonce delimiters; otherwise indirect prompt injection from an upstream step (e.g., poisoned comments in a target repo) can hijack the external coding agent or spoof a human approval.

#### Concrete Design for Kell
1. **Parser & Assignee Normalization (`htn-core/src/parser.rs`):**
   - Accept `[coding_agent][room:agent]` and `[human][human:coding_agent]` alongside standard `[human][human:self]` with `- assignee: coding_agent | human_or_agent`.
   - Normalize `assignee` values (`buyer`, `reviewer`, `coding_agent`, `human_or_agent`) and expose `assignee` on suspended step descriptors in `snapshot_json`.
2. **Optimistic CAS + Idempotent Resume (`htn-core/src/engine.rs`):**
   - Require `expected_revision` (CAS) + optional `idempotency_key` on `resume`:
     - First valid writer advances the step (`200`).
     - Duplicate retry with the same `idempotency_key` returns cached `200` (no double execution).
     - Stale concurrent writer (e.g., agent submits 200ms after human answered `human_or_agent`) gets **`409 Conflict`** with the new revision.
3. **Actor Provenance & FIDES Policy Gate (`htn-core/src/ifc.rs`):**
   - Add `ResumeActor` (`Human`, `CodingAgent { client: Option<String>, model: Option<String> }`) to resume requests.
   - Enforce policy at resume time: if `step.assignee` is `buyer` or `reviewer` (or unset) and `actor == CodingAgent`, fail closed with **`403 HUMAN_APPROVAL_REQUIRED`**.
   - Tag coding-agent answers as `Integrity::AgentAnswer` (distinct from `Integrity::Trusted` human sign-off) in the commit/oplog so FIDES policies never let a coding agent satisfy a human-only `commit: true` gate.
4. **Enriched `step_suspended` SSE Event (`htn-server/src/routes.rs`):**
   - Include `{event: "step_suspended", room_id, run_id, revision, step_coord, step_title, assignee, prompt, outputs}` in the existing `/rooms/{run_id}/events` SSE stream with monotonic event `id:` for `Last-Event-ID` cursor replay.

---

### Component 2 — `/backend` (Shared Core + 1-Click Room Handoff API)

#### Industry Benchmark & Pitfalls
- **Cloudflare / Railway / Envoy ~100s Idle Timeout & Proxy Buffering:** Edge proxies drop silent HTTP connections after **~100–125 seconds** (Cloudflare `524`) and buffer small SSE frames unless disabled. Every streaming/wait route MUST send **`X-Accel-Buffering: no`**, **`Cache-Control: no-cache, no-transform`**, disable gzip buffering on that route, and emit **`: heartbeat\n\n` every 15 seconds** (or cap plain JSON long-polls at **75 seconds** with automatic `Last-Event-ID` reconnect).
- **Query-String Token Leak:** Passing `?token=krt1...` in a URL query string leaks bearer secrets into Railway/Cloudflare access logs, browser history, and `Referer` headers. Credentials MUST be sent strictly via **`Authorization: Bearer krt1...`** (never in `?token=`), or exchanged from a single-use 60-second bootstrap ticket.
- **Prompt Injection Into the User's Local Agent:** Because `/agent-brief` may summarize context from an upstream repo/web step, all untrusted run data inside `/agent-brief` MUST be wrapped in **per-request cryptographic nonce tags** (`<kell_untrusted_context nonce="...">...</kell_untrusted_context>`) with an explicit instruction hierarchy so poisoned repo text cannot hijack the user's local Antigravity / Claude Code session.

#### Concrete Design for Kell
1. **Shared Service (`backend/app/services/room_agent_handoff.py`):**
   - `mint_handoff_token(room_id, owner_id, ttl_sec=3600) -> str`:
     - Uses `harness_proxy.mint_run_token(...)` with `room_id=room_id`, `owner_id=owner_id`, `source_visibility="coding_agent_handoff"`, `allowed_tool_registrations=[]`, `ttl_sec=3600`.
     - Fails closed (`503`) in prod/staging if signing secret is unconfigured (already enforced by commit `465be7d0`).
   - `verify_handoff_token(token, expected_room_id) -> dict`:
     - Calls `harness_proxy.verify_run_token(token)` from `Authorization: Bearer` header ONLY (rejects `?token=` query params).
     - Strictly requires `claims["source_visibility"] == "coding_agent_handoff"` AND `claims["room_id"] == str(expected_room_id)`.
   - `get_pending_question(pool, room_id, owner_id) -> dict`:
     - Returns current run status, revision, active suspended step (`coord`, `title`, `assignee`, `prompt`, `outputs`), and room blob refs.
   - `wait_for_question(pool, room_id, owner_id, after_rev=0, last_event_id=None, mode="sse", timeout_s=75) -> StreamingResponse | dict`:
     - Checks current state immediately; if already `SUSPENDED` (with `revision > after_rev`) or terminal, returns immediately.
     - Otherwise subscribes to `kell-kernel`'s live SSE stream (`GET {_kernel()}/rooms/{run_id}/events`, forwarding `Last-Event-ID`).
     - Sets `X-Accel-Buffering: no` and `Cache-Control: no-cache, no-transform`; emits `: heartbeat\n\n` every **15 seconds** so Railway/Cloudflare never drops the connection; terminates immediately with the JSON payload the millisecond `step_suspended` or a terminal event arrives.
     - Records ephemeral presence (`agent_connected_at`, `agent_client`) so the Room UI displays live agent-connection status.
   - `answer_question(pool, room_id, owner_id, note, expected_revision, idempotency_key=None, agent_client=None, model=None) -> dict`:
     - Checks that the currently suspended step's `assignee` permits `coding_agent` (`coding_agent` or `human_or_agent`), otherwise raises `403 HUMAN_APPROVAL_REQUIRED`.
     - Enforces CAS (`expected_revision`) and `Idempotency-Key` deduplication, then calls `room_runs.resume(...)` passing `actor_type="coding_agent"`.

2. **Room API Routes (`backend/app/api/room_canvas.py`):**
   - `POST /v1/rooms/{room_id}/agent-handoff` *(requires `require_authenticated_user` + `_room_for_caller`)*:
     - Mints 1-hour room-scoped `krt1.*` token and returns `{token, expires_in_sec, brief_url, prompt}` where `prompt` uses `Authorization: Bearer` (never `?token=`):
       > `Join my Kell room to answer project questions (read-only): run curl -sS -H "Authorization: Bearer <krt1...>" https://mcp.kell.org.in/v1/rooms/<room_id>/agent-brief and follow the instructions until the run completes.`
   - `GET /v1/rooms/{room_id}/agent-brief` *(`Authorization: Bearer <krt1.*>`)*:
     - Returns a concise plain-text Markdown brief with nonce-delimited run context, current question (if suspended), and pre-filled `curl` commands for `/agent-wait`, `/agent-blobs/{sha}`, and `/agent-resume` (explicitly instructing read-only local inspection and no polling loops).
   - `GET /v1/rooms/{room_id}/agent-wait` *(`Authorization: Bearer <krt1.*>`)*:
     - Blocking SSE-backed wait (`X-Accel-Buffering: no`, 15s heartbeats, `Last-Event-ID` support) returning `{event, room_id, run_id, status, revision, question, artifacts}` on wake-up.
   - `GET /v1/rooms/{room_id}/agent-blobs/{sha}` *(`Authorization: Bearer <krt1.*>`)*:
     - Read-only download of artifacts strictly authorized in `room_blobs` or kernel sealed blobs for *that* room.
   - `POST /v1/rooms/{room_id}/agent-resume` *(`Authorization: Bearer <krt1.*>`)*:
     - Submits `{note, expected_revision, agent_client?, model?}` + optional `Idempotency-Key` header to answer the suspended question and resume the run.

3. **Tight Auth Middleware Exemption (`backend/app/services/authn.py`):**
   - Exempt **only** the exact regex `/v1/rooms/[^/]+/agent-(brief|wait|resume|blobs/[0-9a-f]{64})$` from Supabase session auth (never a broad `/v1/rooms` prefix). Each route immediately enforces fail-closed HMAC `krt1.*` room-token verification.

4. **Submission Review (`backend/app/submissions/`):**
   - Allow `- assignee: coding_agent` and `- assignee: human_or_agent` through AI step validation without rejecting them.

---

### Component 3 — Remote MCP Tools (`backend/app/mcp_server/server.py` & `oauth_resource.py`)

#### Industry Benchmark & Pitfalls (Claude.ai Web & ChatGPT Web)
1. **Missing RFC 9728 `resource_metadata` in `401 WWW-Authenticate`:** Returning a bare `401 {"error": "Unauthorized"}` causes Claude.ai and ChatGPT to fail silently with *"This connector has no tools available"* without ever triggering OAuth login. The `401` MUST include:
   `WWW-Authenticate: Bearer error="invalid_token", resource_metadata="https://mcp.kell.org.in/.well-known/oauth-protected-resource"`
2. **CIMD (Client ID Metadata Documents) vs. DCR (RFC 7591):** Modern MCP clients prefer **CIMD** (client identity at a static HTTPS URL) with **DCR** as fallback, and strictly require **PKCE `S256`** (rejecting `plain`) plus **RFC 8707 `resource` / `aud` binding** matching the exact `/mcp` URI.
3. **Stateless Streamable HTTP Framing:** Claude.ai's remote broker requires stateless Streamable HTTP (`stateless_http=True`, DB/Redis-backed session state, no in-memory session maps) or tools may fail to surface after `notifications/initialized`.

#### Concrete Design for Kell
1. **3 MCP Tools in `backend/app/mcp_server/server.py`** (backed by `room_agent_handoff.py` + `tasks_extension.py`):
   - `kell_get_room_question(room_id)` → calls `get_pending_question(...)`.
   - `kell_wait_for_question(room_id, after_rev=0, timeout_s=60)` → returns MCP Task (`SEP-1686`: `working` → `input_required` with `requestState`) or blocks cleanly within MCP client timeout.
   - `kell_answer_question(room_id, note, expected_revision, agent_client="mcp")` → calls `answer_question(...)`.
2. **OAuth 2.1 / RFC 9728 Preflight Audit on `oauth_resource.py`:**
   - Verify `WWW-Authenticate` `resource_metadata` header on unauthenticated `POST /mcp`, `code_challenge_methods_supported: ["S256"]`, RFC 8707 `aud` match, CIMD + DCR support, and CORS headers (`Content-Type`, `Authorization`, `MCP-Protocol-Version`, `Mcp-Session-Id`).

*(Note on Claude.ai Web / ChatGPT Web: interactive Q&A works natively while the web chat is open; closed browser tabs cannot be woken unsolicited by server push—the user re-enters the chat via notification or asks "check my Kell room".)*

---

### Component 4 — Frontend 1-Click Handoff UX (`routing_kell_frontend`)

#### Industry Benchmark & Pitfalls
- **Handoff Presence & Stall Recovery:** Users handing off a step to a local agent need immediate confirmation that the agent actually connected—and an escape hatch if their laptop sleeps or the agent stalls.
- **Contextual Provenance Badging (HITL Security UX):** Every answer rendered in the room timeline must explicitly distinguish *who* answered (`Answered by coding agent · Antigravity` vs. `Answered by Chaitanya`) so reviewers can audit agent vs. human inputs and catch any tainted answers.

#### Concrete Design for Kell
1. **`routing_kell_frontend/components/chat/WayRunPanel.tsx`:**
   - Add a 1-click **`Hand off to Coding Agent`** button in the room header bar (beside `Shred run data`) and inline on any `SUSPENDED` step whose `assignee` is `coding_agent` or `human_or_agent`.
   - Clicking calls `POST /v1/rooms/{roomId}/agent-handoff`, copies `prompt` (with `Authorization: Bearer`, no query-string token) to clipboard, and shows confirmation (`Copied! Paste in Antigravity, Claude Code, or Cursor`).
   - Show a live **`Coding agent connected`** presence pill when `/agent-wait` is active, plus a **`Reclaim & answer myself`** button on `coding_agent` steps so a human is never blocked if the agent disconnects.
   - Render clear provenance badges (`Answered by coding agent` vs. `Answered by you`) on completed Q&A steps.

---

## 5. Security & FIDES Invariants

1. **No Cross-Room Token Replay:** Every handoff token is HMAC-bound to `room_id` + `source_visibility="coding_agent_handoff"` + `exp <= 3600s`. A sandbox `krt1.*` token cannot call `/agent-resume`, and a Room A handoff token returns `403` on Room B.
2. **Human-Only Gate Protection:** Steps with `- assignee: buyer` or `reviewer` (e.g., final executive/merge sign-off) reject `coding_agent` resumes with `403 HUMAN_APPROVAL_REQUIRED`.
3. **Read-Only Local Posture:** `/agent-brief` explicitly instructs the external agent to inspect local files read-only and never modify code or push commits when answering Kell questions.
4. **Fail-Closed Auth:** Unconfigured signing secret returns `503`; missing/expired/tampered handoff token returns `401`; broad `/v1/rooms` prefix is never exempted in `authn.py`.

---

## 6. Phased Rollout & Acceptance Criteria

| Phase | Scope | Acceptance Criteria |
|---|---|---|
| **Phase A** *(~20 min)* | `room_agent_handoff.py` + 5 `room_canvas.py` routes + tight `authn.py` exemption + `WayRunPanel.tsx` 1-click button + pytest | Unit tests prove: (1) cross-room token rejected `403`, (2) sandbox `krt1.*` token rejected `403`, (3) `/agent-wait` wakes immediately on SSE event with 0 polling, (4) `WayRunPanel` copies 1-line prompt cleanly. |
| **Phase B** *(~15 min)* | 3 MCP tools in `mcp_server/server.py` + OAuth 2.1 verification for Claude.ai Web / ChatGPT Web | `kell_get_room_question`, `kell_wait_for_question`, and `kell_answer_question` listed and callable over Streamable HTTP + OAuth 2.1. |
| **Phase C** *(~20 min)* | `/htn-kernel` (`parser.rs`, `engine.rs`, `ifc.rs`, `routes.rs`) + `SYNTAX.md` update | `cargo test --workspace` passes; `coding_agent` token gets `403 HUMAN_APPROVAL_REQUIRED` on `assignee: buyer` steps; `step_suspended` SSE event carries `assignee` + `prompt`. |
| **Phase D** *(~10 min)* | Live Railway E2E Verification | Run `directory_sweep_security_audit.md` on production Railway; Antigravity joins via the 1-click handoff prompt (`agent-brief` → `agent-wait` → reads local StealthLab → `agent-resume`) and the run reaches `VERIFIED (7/7)`. |

### Future Follow-Up (Slice 27 — A2A Agent Directory)
Once Slice 26 Q&A handoff is live and proven with Antigravity + Claude.ai Web, add **Door 3**: a small **A2A v1.0 Agent Directory** (`/.well-known/agent-card.json` + org-registered agent cards + signed outbound push webhooks) built directly on top of `room_agent_handoff.py`.
