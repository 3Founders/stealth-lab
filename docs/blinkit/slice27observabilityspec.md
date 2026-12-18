# Slice 27 — End-to-End Observability & Telemetry Across All Executors

> **Status:** Spec (Ready for implementation)  
> **Scope:** `htn-kernel` (`htn-core`, `htn-runtime-native`, `htn-server`), `backend` (gateway OTLP proxy & `/v1` trace bridge), `routing_kell_frontend` (`StepTraceInspector.tsx` waterfall & cost rollups).

---

## 1. Problem & Goals

Today, `htn-kernel` has no OpenTelemetry (`tracing-opentelemetry`) spine, and `StepTraceInspector.tsx` reconstructs sandbox activity heuristically by JSON-parsing `writtenFields` (`stdout`, `stderr`, `tool_calls`). As runs scale to 20–30 steps across 13 executor types, parallel `- sweep:` branches, coding-agent harnesses (`claude-code`, `pi`, `codex`, `opencode`), and 3-layer recursive sub-procedures (`L1 → L2 → L3`), debugging latency, token burn, silent MCP failures, and IFC/ZDR compliance becomes opaque.

### Goals
1. **One Unified Standard:** Emit **OpenTelemetry (OTel)** spans following **OTel GenAI Semantic Conventions (`gen_ai.*`)** + **W3C Trace Context (`traceparent`)** across all 13 `Executor` variants, coding harnesses, and `local_agent`.
2. **Native Waterfall UX (Zero Setup):** Persist structured `RunSpan` records per room so Kell's Workspace `StepTraceInspector` renders a **timeline waterfall, recursive cost/token rollup, parallel branch lanes, and inner sandbox tool calls** out of the box.
3. **Enterprise BYO-OTel:** Support OTLP export (`gRPC` / `http/protobuf`) so operators and enterprise buyers can stream traces directly into **Langfuse, Arize Phoenix, Grafana Tempo, Jaeger, or Datadog**.
4. **Strict ZDR & IFC Privacy Guarantees:** Never leak raw prompts, completions, private code, or credentials into telemetry under `Data-Class: strict_zdr`; scrub at the Rust edge before any span leaves memory.
5. **Zero-Key Sandbox Telemetry:** Let headless coding agents inside `deny-all` / `public_only` sandboxes stream inner spans through Kell's gateway using the step's short-lived `krt1.*` lease — zero external keys or direct internet egress required.

---

## 2. Core Data Model & Trace Propagation

### 2.1 W3C Trace Context per Room
Every top-level room gets a deterministic 128-bit `trace_id` (32 lowercase hex chars) stored on `rooms.trace_id`:
* **Root Span:** One root span per room (`name = "way.run"`, `span_id = root_span_id`).
* **Step Spans:** Each step execution (`coord`, `attempt`) is a child span of the room's root span (or of its parent branch/sweep span).
* **Child Rooms (`procedure` / `goal` / `db`):** Inherit the **same `trace_id`** and set `parent_span_id = caller_step_span_id`, so an entire `L1 → L2 → L3` recursive call tree stitches into a **single distributed trace**.
* **Durable Pauses (`human` / `local_agent` / `webmcp`):** Never hold an open span across hours of human wait time. Use **OTel Span Links** (the Temporal durable-workflow pattern):
  1. Emit `step.parked` span when pausing.
  2. Emit `step.resumed` span with `links: [{ trace_id, span_id: parked_span_id }]` and `wait_duration_ms` when answered.

### 2.2 `RunSpan` Schema (Rust + Postgres + Frontend)
```rust
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct RunSpan {
    pub trace_id: String,               // 32-hex W3C trace id (shared across L1->L2->L3)
    pub span_id: String,                // 16-hex W3C span id
    pub parent_span_id: Option<String>, // parent step or room span
    pub links: Vec<SpanLink>,           // durable HITL / async poll / fan-in links
    pub room_id: String,
    pub step_coord: Option<String>,     // e.g. "2a.1"
    pub attempt: u32,
    pub executor: String,               // "model" | "mcp" | "python" | "wasm" | "human" | ...
    pub harness: Option<String>,        // "pi" | "claude-code" | "codex" | "opencode" | ...
    pub operation: String,              // OTel GenAI op: "chat" | "invoke_agent" | "execute_tool" | "sandbox.exec" | ...
    pub name: String,                   // Human-readable span label
    pub start_ms: i64,
    pub end_ms: i64,
    pub status: SpanStatus,             // Ok | Error { code, message } | Parked
    pub usage: SpanUsage,               // input_tokens, output_tokens, fuel_consumed, cost_inr, cost_usd
    pub security: SpanSecurity,         // data_class, network_zone, taint_in, taint_out, redacted
    pub attrs: serde_json::Map<String, serde_json::Value>, // gen_ai.*, http.*, mcp.*, wasm.*, etc.
}
```

### 2.3 Postgres Storage & API
* **Table:** `room_spans (trace_id, span_id PRIMARY KEY, parent_span_id, room_id, step_coord, start_ms, end_ms, payload_json JSONB)` indexed on `(room_id, start_ms)` and `(trace_id, start_ms)`.
* **Endpoint:** `GET /api/rooms/:room_id/trace?include_children=true` (bridged via `/v1/rooms/:room_id/trace`) returns:
  * `trace_id`, `spans: RunSpan[]` (ordered by `start_ms`), and precomputed `rollup: { total_cost_inr, total_input_tokens, total_output_tokens, total_duration_ms, critical_path_ms, by_executor }`.

---

## 3. Executor-by-Executor Instrumentation Specification

Every one of the 13 `Executor` variants in `htn-core/src/parser.rs` (plus coding harnesses and proposed `local_agent`) maps to explicit OTel conventions:

### 3.1 `model` (Stateless LLMs — GLM, DeepSeek, Hinoki, HuggingFace, Custom OpenAI-Compat)
* **OTel Operation:** `gen_ai.operation.name = "chat"`
* **Attributes:**
  * `gen_ai.provider.name` (e.g. `hinoki`, `deepseek`, `huggingface`, `openai-compat`)
  * `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.response.finish_reasons`
  * `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cached_tokens`
  * `kell.ttft_ms` (time to first token), `kell.cost_inr`, `kell.cost_usd`, `kell.context_mode` (`auto|compact|full`)
* **Content Capture:** Under `standard`, optional truncated preview (`<= 4 KB`, PII-scrubbed); under `strict_zdr`, **hashes + byte lengths only** (`prompt_sha256`, `prompt_bytes`, `completion_bytes`).

### 3.2 `model + harness` (Sandboxed Coding Agents — `claude-code`, `codex`, `pi`, `opencode`, `kell-loop`)
* **Parent Span:** `gen_ai.operation.name = "invoke_agent"` (`gen_ai.agent.name = harness`, `kell.sandbox.provider = "agent37" | "modal"`, `kell.sandbox.network_zone`)
* **Inner Child Spans (2 Ingestion Paths):**
  1. **Native OTel (`claude-code` / Claude Agent SDK / `codex`):**
     Inject environment variables into the sandbox pointing at Kell's **Gateway OTLP Proxy**:
     ```bash
     CLAUDE_CODE_ENABLE_TELEMETRY=1
     CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1
     OTEL_TRACES_EXPORTER=otlp
     OTEL_METRICS_EXPORTER=otlp
     OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
     OTEL_EXPORTER_OTLP_ENDPOINT=https://mcp.kell.org.in/v1/otel
     OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer krt1.<lease>,X-Kell-Parent-Span=<span_id>,X-Kell-Trace-Id=<trace_id>"
     ```
     *Privacy default:* Claude Code redacts prompts and tool bodies by default; never set `OTEL_LOG_RAW_API_BODIES=1` when `strict_zdr` is active.
  2. **Structured JSONL Event Adapter (`pi`, `opencode`, `kell-loop`, fallback):**
     Parse structured JSONL events emitted by the harness (`turn_start`, `llm_usage`, `tool_call`, `tool_result`, `file_write`) into child `chat` and `execute_tool` `RunSpan`s with accurate timestamps and `/out/*` blob hashes (`bb:sha256/...`).

### 3.3 `mcp` (Streamable HTTP MCP), `stdio` (Local MCP), and `webmcp` (Browser MCP)
* **OTel Operation:** `gen_ai.operation.name = "execute_tool"`
* **Context Propagation (Protocol Layer):**
  Inject W3C Trace Context directly into **`params._meta`** on every `tools/call` JSON-RPC request (in addition to HTTP headers for Streamable HTTP), because `stdio` and multiplexed SSE streams cannot carry per-call HTTP headers:
  ```json
  {
    "jsonrpc": "2.0",
    "method": "tools/call",
    "params": {
      "name": "web_search_exa",
      "arguments": { "...": "..." },
      "_meta": {
        "traceparent": "00-<trace_id>-<span_id>-01"
      }
    }
  }
  ```
* **Mandatory Error Detection Rule:**
  MCP servers routinely return **HTTP `200 OK`** even when a tool fails internally (`"isError": true` in the JSON-RPC result body). The kernel span wrapper **must** inspect `result.isError` and mark `SpanStatus::Error` whenever `isError == true` or a JSON-RPC `error` object is present.
* **Attributes:** `gen_ai.tool.name`, `kell.mcp.registration_id`, `kell.mcp.manifest_sha256`, `kell.mcp.transport` (`http|stdio|webmcp`), `kell.ifc.taint = "UNTRUSTED"`, `kell.payload_bytes`.

### 3.4 `a2a` (Agent2Agent) & `langserve` (`/invoke`)
* **`a2a`:**
  * Parent span `invoke_agent` (`kell.a2a.agent_card_url`, `kell.a2a.task_id`).
  * Inject `traceparent` in both HTTP headers and JSON-RPC metadata.
  * Record async polling transitions (`tasks/get`: `submitted → working → input-required → completed|failed`) as span events (not spammy separate spans unless a state transition occurs) + total poll count.
* **`langserve`:**
  * Span `invoke_agent` with W3C `traceparent` HTTP header (auto-extracted by FastAPI/LangServe OTel instrumentation).
  * Capture returned `run_id` / remote trace URL in `attrs["langserve.run_id"]` if present.

### 3.5 `python` (Sandboxed Script Runner) & `wasm` (Capability-Zero Wasmtime)
* **`python`:**
  * Span `sandbox.exec` (`kell.sandbox.provider`, `kell.sandbox.network_zone`, `process.exit_code`, `process.cpu_ms`, `process.peak_rss_bytes`, `kell.out_files_count`).
  * Large `stdout`/`stderr` streams are **never** stuffed into span attributes; seal into `room_blobs` (`bb:sha256/...`) and attach `kell.stdout_blob_uri` / `kell.stderr_blob_uri` + tail preview (`<= 2 KB`, scrubbed).
* **`wasm`:**
  * Span `wasm.exec` (`wasm.module_sha256`, `wasm.fuel_consumed`, `wasm.fuel_limit`, `wasm.memory_pages_peak`, `wasm.trap_reason`).
  * Expose fuel consumption directly in `SpanUsage.fuel_consumed` for deterministic compute accounting and anomaly detection.

### 3.6 `http` (REST / JSON)
* Standard OTel HTTP client conventions: `http.request.method`, `url.scheme`, `server.address`, `url.path`, `http.response.status_code`, `kell.ssrf_guard = "passed|blocked"`, `kell.retry_count`, `traceparent` header.
* **Always strip** `Authorization`, `Cookie`, `Set-Cookie`, `X-Api-Key`, and query-string secrets before recording attributes.

### 3.7 `human` (HITL Checkpoints) & `local_agent` (Parked Local Coding Agent)
* **Pattern:** Durable Workflow **Span Links** (never hold an open span while waiting for a person or laptop).
  1. `step.parked`: `actor = "buyer" | "reviewer" | "local_agent"`, `kell.access_mode` (`read_only|patch_only|full`), `kell.fides_gate_triggered` (`bool`).
  2. `step.resumed` (linked to `step.parked`): `kell.wait_duration_ms`, `kell.human_override` (`bool` — feeds `Clearinghouse` `human_override_rate`), `kell.files_uploaded_count`, `kell.payload_bytes`.

### 3.8 `procedure` / `goal` / `db` (Recursive Child Rooms)
* **Parent Span:** `way.sub_procedure` (`kell.child_room_id`, `kell.recursion_depth`, `kell.target_uri`, `kell.escrow_slice_inr`, `kell.escrow_spent_inr`, `kell.escrow_refund_inr`).
* When `Executor::Goal` routes through `Clearinghouse`: also record `kell.clearinghouse.route_policy` (`pareto|best|cheapest|fastest|latest`), `kell.clearinghouse.selected_procedure_id`, `kell.clearinghouse.stage` (`micro_canary|cluster_ring|global`), and `kell.clearinghouse.pareto_candidates_count`.
* Child room's root span sets `trace_id = parent.trace_id` and `parent_span_id = sub_procedure_span_id`.

---

## 4. Privacy, IFC & Strict ZDR Edge Redaction

All spans pass through a single **Rust Edge Scrubber** (`htn_core::telemetry::scrub_span`) **before** writing to Postgres or exporting via OTLP:

| `Data-Class` | Prompts / Inputs / Tool Args | Outputs / Stdout | Metadata (tokens, latency, cost, `file:line` counts, hashes) | External OTLP Export |
| :--- | :--- | :--- | :--- | :--- |
| **`standard`** | PII & secret regex masked (`Bearer`, `sk-`, `krt1.`, emails, cards), truncated to 4 KB | Masked & truncated to 4 KB (full body stays in `room_blobs`) | Full | Allowed (if configured) |
| **`strict_zdr`** | **Dropped completely** (only `sha256` + `byte_len`) | **Dropped completely** (only `sha256` + `byte_len`) | Full | **Disabled by default** unless org explicitly configures a ZDR-certified BYO-OTel sink |

---

## 5. Sandbox OTLP Gateway Proxy (Zero-Key Telemetry)

Because `deny-all` sandboxes have no direct internet egress and zero raw API keys:
* Expose `POST /v1/otel/v1/traces` and `POST /v1/otel/v1/metrics` on the Kell gateway (`backend` / `htn-server`).
* Authenticate with the step's existing short-lived **`krt1.*` HMAC run token** (`room_id`, `step_coord`, `exp`).
* The gateway validates the lease, **forces** `trace_id` and `parent_span_id` to match the leased step (preventing span spoofing across tenants), runs the ZDR edge scrubber, stores child `RunSpan`s in `room_spans`, and optionally forwards to the OTLP collector.

---

## 6. Workspace Waterfall UI (`StepTraceInspector.tsx`)

Upgrade `routing_kell_frontend/components/chat/StepTraceInspector.tsx` from heuristic field parsing to consume `GET /v1/rooms/:room_id/trace?include_children=true`:
1. **Unified Timeline Waterfall:** Horizontal bars aligned to `room.start_ms`, showing parallel `- sweep:` / fork-join branches overlapping in real time, and collapsible `L1 → L2 → L3` child-room subtrees.
2. **Loop & Retry Grouping:** Collapse multi-turn agent tool loops (`claude-code` / `pi` / `kell-loop`) under the parent step with a summary pill (`7 turns · 4 tool calls · ₹1.42 · 18.4s`) that expands on click.
3. **Cost & Latency Rollup Header:** Total run cost (INR/USD), total tokens, critical-path wall time vs. parallel compute time saved, and top-3 most expensive steps highlighted.
4. **Durable Pause Rendering:** Show parked `human` / `local_agent` wait periods as hatched/dashed idle bars excluded from active compute time so a 2-hour human lunch break doesn't crush the 40-second compute waterfall.
5. **Redaction & IFC Badges:** Show `ZDR Redacted`, `deny-all`, and `UNTRUSTED` taint pills directly on each span row.

---

## 7. Phased Implementation Plan & Verification Checklist

| Phase | Scope | Files | Verification |
| :--- | :--- | :--- | :--- |
| **27A — Core Spine & Storage** | Add `tracing`, `tracing-opentelemetry`, `opentelemetry-otlp`; define `RunSpan`, `scrub_span`, `room_spans` Postgres table, and `GET /api/rooms/:id/trace` with recursive rollups. | `htn-kernel/Cargo.toml`, `htn-core/src/telemetry.rs`, `htn-server/src/db.rs`, `htn-server/src/routes.rs` | Unit tests for ZDR scrubbing, rollup math, and trace tree assembly across 3-level nested rooms. |
| **27B — All-Executor Instrumentation** | Instrument all 13 `Executor` paths in `native_hal.rs` & `room_worker.rs`: `gen_ai.*` on `model`, `params._meta.traceparent` + `isError` check on `mcp`/`stdio`, Wasmtime fuel on `wasm`, span links on `human`/`local_agent`, trace propagation on `a2a`/`langserve`/`http`/`procedure`/`goal`. | `htn-runtime-native/src/native_hal.rs`, `adapters/mcp.rs`, `adapters/wasm.rs`, `htn-server/src/room_worker.rs` | Conformance test verifying every executor emits a valid `RunSpan`; MCP `HTTP 200 + isError: true` test marks span `Error`; Wasmtime fuel recorded. |
| **27C — Sandbox OTLP Proxy & BYO-OTel** | Add `krt1.*`-authenticated `/v1/otel/v1/traces` ingest proxy; inject `CLAUDE_CODE_ENABLE_TELEMETRY=1` + `OTEL_*` into sandboxes; JSONL span parser for `pi`/`codex`/`opencode`; optional `OTEL_EXPORTER_OTLP_ENDPOINT` exporter. | `backend/app/api/otel_proxy.py`, `htn-runtime-native/src/sandbox.rs` | E2E sandbox run (`claude-code` + `pi`) produces child `chat` & `execute_tool` spans under the parent step; `strict_zdr` run verifies zero raw prompt bytes stored. |
| **27D — Waterfall UI** | Upgrade `StepTraceInspector.tsx` to render `RunSpan` timeline waterfall, parallel lanes, collapsible `L1→L2→L3` child trees, hatched HITL pause bars, and cost/latency rollup bar. | `routing_kell_frontend/components/chat/StepTraceInspector.tsx`, `lib/trials.ts`, `app/chat/chat.css` | `tsc --noEmit` + Vitest component test with multi-branch + parked HITL + nested child trace fixture. |

---

## 8. Component-by-Component Technical Deep Dive & Production Gotchas

Findings from deep-dive sweeps across each architectural layer to avoid known production footguns before writing code.

### 8.1 Rust OTel Spine (`tracing-opentelemetry` + `opentelemetry-sdk` 0.28–0.30)
* **Crate Alignment:** Pin matching versions of `opentelemetry`, `opentelemetry_sdk` (with `features = ["rt-tokio", "trace"]`), `opentelemetry-otlp` (`features = ["http-proto"]` or `["grpc-tonic"]`), and `tracing-opentelemetry`. Missing `rt-tokio` causes `BatchSpanProcessor` to silently drop spans.
* **Async Context Loss (`tokio::spawn`):** Every parallel branch (`2a.`, `2b.`, `- sweep:`) spawned via `tokio::spawn` in `room_worker.rs` **must** attach `.instrument(tracing::Span::current())`. Calling `span.enter()` across `.await` points corrupts parent-child hierarchies.
* **Redaction Gap (`SpanProcessor::on_end` vs Events):** A custom `SpanProcessor::on_end` only mutates **span attributes** — plain `tracing::info!(...)` events bypass it. Under `strict_zdr`, enforce redaction at **both** layers: a custom `tracing_subscriber::Layer` (drops/masks event fields) *and* `RedactingSpanProcessor::on_end` (fast `match` key lookup, zero heavy regexes on the hot path).
* **Graceful Shutdown:** Keep `SdkTracerProvider` alive in `AppState` and call `provider.shutdown()` on SIGTERM so final spans flush cleanly on Railway restarts.

### 8.2 Multi-Tenant Sandbox OTLP Proxy (`POST /v1/otel/v1/traces`)
* **Binary ID Layout:** In OTLP Protobuf (`ExportTraceServiceRequest`), `trace_id` is **16 raw bytes** and `span_id` / `parent_span_id` are **8 raw bytes** (never hex strings). Decode structurally with `prost` (`opentelemetry-proto` in Rust) or `opentelemetry.proto` (Python) — never regex/string-replace raw payloads.
* **Tenant & Parent-Span Pinning:** Validate the `krt1.*` Bearer lease *before* decoding. Cap request body size (`<= 2 MB`, `<= 500 spans/req`) to prevent sandbox OOM DoS. On every decoded span:
  1. Overwrite `span.trace_id` with the leased room's 16-byte `trace_id`.
  2. For sandbox root spans (empty `parent_span_id` or unknown parent), overwrite `span.parent_span_id` with the leased step's 8-byte `span_id` (preserving internal parent-child links *between* spans emitted inside the same sandbox).
* **Dual Wire Format:** Must accept both **`application/x-protobuf`** (used by Claude Code) and **`application/json`** (used by Codex CLI), with transparent `Content-Encoding: gzip` decompression.

### 8.3 Coding-Agent Harnesses (Claude Code vs. OpenAI Codex CLI vs. `pi`)
* **Claude Code / Claude Agent SDK:** Configured via env vars (`CLAUDE_CODE_ENABLE_TELEMETRY=1`, `CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1`, `OTEL_TRACES_EXPORTER=otlp`, `OTEL_METRICS_EXPORTER=otlp`, `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`). Emits structured metrics `claude_code.token.usage` (`type: input|output|cacheRead|cacheCreation`), `claude_code.cost.usage`, and `claude_code.lines_of_code.count` — normalize directly into `RunSpan.usage`.
* **OpenAI Codex CLI Gotcha:** Codex **deliberately ignores** `[otel]` blocks inside project-local `.codex/config.toml` (anti-hijacking rule). Kell's sandbox launcher **must** write the `[otel]` config to global **`~/.codex/config.toml`** inside the container `$HOME`:
  ```toml
  [otel]
  environment = "kell-sandbox"
  log_user_prompt = false
  [otel.trace_exporter.otlp-http]
  endpoint = "https://mcp.kell.org.in/v1/otel/v1/traces"
  protocol = "json"
  headers = { "Authorization" = "Bearer krt1.<lease>" }
  ```
* **`pi` / `opencode` / `kell-loop`:** Parse line-delimited JSONL stdout events (`turn`, `tool_call`, `tool_result`, `usage`) in the sandbox runner and batch-emit normalized `RunSpan`s via the same proxy.

### 8.4 Postgres `room_spans` Storage (Avoiding GIN & Recursive CTE Bottlenecks)
* **No GIN Index on `attrs` JSONB:** GIN indexes on OTel `JSONB` blobs suffer severe write amplification and `VACUUM` bloat. Instead, promote hot query/rollup fields to native scalar columns (`trace_id`, `span_id`, `parent_span_id`, `room_id`, `executor`, `start_ms`, `end_ms`, `cost_inr`, `input_tokens`, `output_tokens`, `status`) and maintain only **two narrow B-Tree indexes**: `(trace_id, start_ms)` and `(room_id, start_ms)`.
* **Avoid `WITH RECURSIVE` in Postgres:** Do **not** assemble span trees via recursive SQL CTEs. Fetch the flat span array with a single index scan (`SELECT ... FROM room_spans WHERE trace_id = $1 ORDER BY start_ms`, typically 20–500 rows, < 2 ms) and reconstruct the tree, recursive cost rollups, and critical path in **O(N) in Rust memory**.
* **Scale Escape Hatch:** Keep `SpanStore` behind a trait so high-volume deployments can swap `room_spans` to ClickHouse (`MergeTree ORDER BY (trace_id, start_ms)`) without changing kernel or UI code.

### 8.5 Wasmtime Observability (Fuel Metering vs. Epoch Interruption)
* **Trade-off:** **Fuel metering** (`config.consume_fuel(true)`) is deterministic and gives exact instruction accounting (`fuel_before - store.get_fuel()`), but incurs heavy CPU overhead in tight loops and **does not tick during synchronous host calls**. **Epoch interruption** has low overhead (~10%) and catches wall-clock stalls, including host calls.
* **Kell Strategy:** Enable **Epoch Interruption** on all WASM runs for wall-clock DoS protection, and enable **Fuel Metering** (`store.set_fuel` / `store.get_fuel`) for deterministic compute telemetry on capability-zero pure-compute steps. Catch `Trap::OutOfFuel` cleanly as `SpanStatus::Error { code: "WASM_OUT_OF_FUEL" }` and **never reuse** a trapped `Store`.

### 8.6 Frontend Multi-Agent DAG Waterfall (`StepTraceInspector.tsx`)
* **O(V + E) Critical Path Highlighting:** Run topological Forward (`ES`, `EF`) and Backward (`LS`, `LF`) passes on the fetched `RunSpan[]` DAG. On parallel fork-join / `- sweep:` branches, identify the **Last Finishing Child (LFC)** — spans with `Slack = LS - ES == 0` form the critical path and are highlighted in bold/ink while faster parallel siblings with positive slack are subtly dimmed.
* **Elastic Idle-Gap Splicing:** Real Kell runs include multi-minute or multi-hour `human` / `local_agent` pauses. Whenever **zero** spans are actively executing across all lanes for `> 5s`, splice out the dead horizontal range with a **zig-zag break marker** (`⏸ 14m 22s waiting for buyer`) on a non-linear time axis so active compute bars stay full-width and readable.
