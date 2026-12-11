# Slice 16 — Context Management, Observation Masking & Lossless Artifact Pass-Through

**Status:** Specification & Implementation (Slice 16)
**Date:** 2026-12-12
**Scope:** `htn-kernel` (`htn-core`, `htn-runtime-native`), `backend` (`chat_routes.py`, `pdf_index.py`, `room_file_routes.py`), `procedure.md` step grammar.

---

## 1. Problem Statement

Multi-step Ways in keळ combine large buyer uploads (multi-page PDFs, images, spreadsheets), rich intermediate step deliverables (LaTeX papers, HTML slide decks, literature reviews, structured JSON), and deterministic verification/compilation scripts.

Prior to Slice 16, three compounding failure modes caused late-stage failures and unnecessary run rollbacks/refunds:

1. **Tight gateway HTTP body cap (`413 request_too_large`):** `POST /v1/chat/completions` (`chat_routes.py`) enforced a flat 256 KB body cap for both browser callers and `htn-kernel` `SERVICE` callers, whereas the sandbox agent route (`run_chat_routes.py`) already allowed 6 MB.
2. **2× wire duplication in model calls:** `htn-core`'s `compose_chat_body` retains all declared `inputs` on `StepInvocation.inputs` (so the blackboard record stays lossless) *and* interpolates those same values into `messages[].content`. Sending `StepInvocation.inputs` verbatim over HTTP duplicated every large PDF and prior step output twice.
3. **Unbounded LLM prompt growth ("context rot"):** Even with a 6 MB HTTP cap, stuffing raw 100-page PDFs and every prior step's full prose into every downstream `[model]` prompt degrades reasoning quality, inflates prefill cost quadratically, and triggers provider `400 context_length_exceeded` / `413` errors on the final aggregation step.

---

## 2. Core Architectural Principle: Model-Budgeted vs. Script-Lossless

Not all executors share the same constraints. Slice 16 draws a hard architectural boundary between **LLM executors** and **deterministic executors**:

| Executor Class | Executors | Context / Size Policy | Rationale |
| :--- | :--- | :--- | :--- |
| **LLM (Probabilistic)** | `[model]` | **Context-budgeted:** wire pruning, deterministic observation masking, PageIndex tree views, and automatic `413` / context-overflow compaction retry. | Hard token windows, quadratic prefill cost, attention degradation ("context rot"). |
| **Deterministic** | `[python]`, `[script]`, `[tool]`, `[http]`, `[a2a]` | **Strictly lossless:** NEVER masked, NEVER truncated. Always receives exact full blackboard values (or mounted file paths). | Scripts, compilers (`pdflatex`), and verifiers have no context rot; truncating `.tex`, `.json`, or `.csv` inputs corrupts them. |

### The Ideal Division of Labor in `procedure.md`
1. **Heavy ingestion & deterministic math** (`[python]` / `[tool]`): receives full raw uploads (PDFs, CSVs, LaTeX), runs lossless extraction/compilation/verification, and emits *both* full artifacts (for Canvas and downstream scripts) *and* compact typed JSON digests (for downstream `[model]` steps).
2. **Reasoning & synthesis** (`[model]`): receives compact structured digests, PageIndex document trees, and budget-guarded context, calling targeted tools or `sweep` fan-outs when deep reading is required.

---

## 3. Research Basis (2025–2026 Industry Consensus)

Slice 16 incorporates four validated production patterns:

1. **Observation Masking over LLM Summarization** (*JetBrains Research, "The Complexity Trap: Simple Observation Masking Is as Efficient as LLM Summarization for Agent Context Management", NeurIPS/DL4Code*):
   - Deterministic observation masking (replacing oversized raw blobs with a compact head+tail preview + explicit pointer stub) **halves inference cost** while matching or beating LLM summarization on task solve rate.
   - Secondary LLM summarization adds latency, cost, and frequently strips **stopping signals** (exact error traces, missing-input notices, exact numeric figures/citations), causing downstream hallucination or loops.
   - Therefore, keळ's default compaction engine is **100% deterministic, zero-cost, and zero-latency**.
2. **Pass-by-Reference Artifact Offloading** (*Manus / DeepAgents*):
   - Heavy payloads live in the room artifact / blackboard store; `[model]` prompts hold compact references + metadata + previews rather than raw megabytes.
3. **Vectorless Tree-Based PDF Indexing** (*PageIndex*):
   - Instead of fixed 512-token vector chunks that sever tables and citations, large PDFs are deterministically indexed into a compact hierarchical JSON `toc_tree` + `page_map` (headings, page ranges, char counts, 1-line previews). Models navigate the tree like a human using a Table of Contents and request exact page ranges via `GET /v1/rooms/{room_id}/files/{file_id}/pages?start=A&end=B`.
4. **KV-Cache Prefix Stability** (*Anthropic Context Editing & Tool-Result Clearing*):
   - `htn-kernel` already supports `context_group`. Within a context group, the system prompt and static prefix remain byte-identical; compaction only fires when crossing the step's byte budget (high-water mark) and clears enough bytes at once to amortize any KV-cache break.

---

## 4. `procedure.md` Step-Level Context Hints

Two optional, backward-compatible step fields are added to `htn-core`'s `procedure.md` parser (valid **only** on `[model]` steps; refused at parse time on deterministic executors so authors cannot accidentally truncate a script):

```markdown
1. [Synthesize executive brief][model][auto]
   - context: compact
   - max_input_kb: 80
   - prompt: "Synthesize {{report_draft}} and {{metrics_json}}."
```

| Field | Values | Default | Behavior |
| :--- | :--- | :--- | :--- |
| `context` | `auto` \| `compact` \| `full` | `auto` | `auto`: apply pre-flight observation masking when wire body exceeds budget (default `160 KB` / `HTN_MODEL_CONTEXT_BUDGET_BYTES`). `compact`: aggressively budget to `64 KB` (or `max_input_kb`). `full`: skip pre-flight masking (still allows emergency compaction retry on `413` / `context_length_exceeded`). |
| `max_input_kb` | Positive integer (`1..=4096`) | `None` (uses env default `160` KB, or `64` KB for `compact`) | Explicit per-step wire byte ceiling (`max_input_kb * 1024`) for `[model]` calls. |

Both fields are propagated onto `Step` and `StepInvocation` (`context_mode: ContextMode`, `max_input_bytes: Option<usize>`).

---

## 5. Kernel Execution Pipeline (`htn-runtime-native`)

Inside `NativeHal::run_model`:

### 5.1 Wire Pruning (`prune_chat_wire_body`)
After `attach_image_inputs` resolves any multimodal image inputs into `messages[].content`, strip all non-OpenAI/non-gateway top-level keys from the HTTP POST body (`CHAT_WIRE_KEYS` allowlist). `htn-core`'s blackboard retains the full lossless `StepInvocation.inputs`.

### 5.2 Pre-Flight Deterministic Observation Masking (`budget_chat_wire_body`)
Triggered **only** for `[model]` steps when `context_mode != Full` and serialized `body` bytes exceed `target_budget_bytes`:
- **Protected content (never trimmed first):**
  - `system` messages (always preserved verbatim unless `system` alone exceeds budget).
  - Image parts (`type: "image_url"`) inside multimodal arrays.
  - Short messages (`<= 4 KB`).
- **Trimming algorithm (head + tail preservation):**
  - For oversized text content in `user` / `assistant` / `tool` messages, proportionally allocate the remaining byte budget across oversized messages.
  - Keep **65% head** (preserves instructions, schemas, JSON keys, opening context) + **35% tail** (preserves latest error traces, stopping signals, final instructions, and concluding totals).
  - Insert an explicit, machine-readable compaction banner at the splice point:
    ```text
    ...
    [KELL CONTEXT MASKED: omitted 142,810 bytes to fit 160 KB model context budget. Full lossless artifact remains preserved on the room blackboard/workspace.]
    ...
    ```
  - Respect UTF-8 char boundaries (`floor_char_boundary` / `ceil_char_boundary`) so multibyte scripts (Devanagari, math symbols, emojis) are never split mid-codepoint.

### 5.3 Automatic `413` / Context-Overflow Compaction Retry
If the model gateway or upstream provider still responds with:
- HTTP `413` (`request_too_large`), or
- HTTP `400` / `422` whose body matches context-overflow signatures (`context_length_exceeded`, `maximum context length`, `too many tokens`, `prompt is too long`, `exceeds the context window`, `request_too_large`),

`run_model` performs **one automatic emergency compaction retry**:
1. Computes a stricter retry budget: if `413` includes `error.max_bytes`, uses `min(current_bytes / 2, max_bytes * 85 / 100)`; otherwise `current_bytes / 2` (floored at `16 KB`).
2. Compacts the chat messages deterministically using `budget_chat_wire_body(..., retry_budget, force=true)` (even if the step specified `context: full`).
3. Re-sends the request once. Only if the retry also fails does `run_model` return `HalError::Protocol(...)`.

### 5.4 Deterministic Script Guarantee (`run_python` / `run_tool` / `run_http`)
`prune_chat_wire_body` and `budget_chat_wire_body` are **never** invoked outside `run_model`. Deterministic steps always receive 100% lossless inputs.

---

## 6. Gateway & Backend Services (`backend/`)

### 6.1 Structured `413` Response in `chat_routes.py`
- `MAX_SERVICE_BODY_BYTES = 6 MB` (`KELL_SERVICE_CHAT_MAX_BODY`) for authenticated `SERVICE` (kernel) callers; `MAX_BODY_BYTES = 512 KB` (`KELL_CHAT_MAX_BODY`) for direct browser callers.
- On `413`, return:
  ```json
  {
    "error": {
      "code": "request_too_large",
      "type": "invalid_request_error",
      "message": "the request body is too large",
      "max_bytes": 6291456,
      "received_bytes": 7120400
    }
  }
  ```
  so `htn-kernel` knows the exact wire ceiling for its automatic compaction retry.

### 6.2 Vectorless PageIndex PDF Indexer (`backend/app/services/pdf_index.py`)
Pure-Python deterministic indexer built on `pypdf` (already installed in production):
- `build_pdf_index(pdf_bytes: bytes, *, filename: str = "document.pdf") -> dict`:
  - Extracts native PDF outline/bookmarks (`reader.outline`) when present, or synthesizes structural section headings from layout/font/line heuristics (`Chapter`, `Section`, numbered headings `1.`, `1.1`, ALL-CAPS headings).
  - Builds:
    - `total_pages`: int
    - `total_chars`: int
    - `toc_tree`: list of `{title, start_page, end_page, level, char_count, preview}` (1-indexed inclusive page ranges)
    - `page_map`: list of `{page, chars, preview}` (first ~180 clean chars per page, compact enough that a 100-page PDF index is only ~15–20 KB)
- `read_pdf_pages(pdf_bytes: bytes, *, start_page: int, end_page: int, max_chars: int = 80_000) -> dict`:
  - Extracts clean text for the requested 1-indexed inclusive page range (`[start_page, end_page]`) with per-page `[{page, text, chars}]`, `truncated: bool`, and `total_pages`.

### 6.3 Room File Index & Page-Slice Endpoints (`backend/app/mcp_server/room_file_routes.py`)
Two new room-authenticated (and kernel-service-accessible) read endpoints on existing room files:
- `GET /v1/rooms/{room_id}/files/{file_id}/index` — returns the compact PageIndex `toc_tree` + `page_map` for PDF files (or line/chunk index for large text/markdown/CSV files).
- `GET /v1/rooms/{room_id}/files/{file_id}/pages?start=1&end=5` — returns exact extracted text for the requested page range (or line range for text files).

---

## 7. Verification Matrix

| Component | Test Suite | Invariants Verified |
| :--- | :--- | :--- |
| `htn-core` parser | `prompt_steps.rs` | Parses `context: compact \| full \| auto` and `max_input_kb: N`; rejects both on non-`model` steps; propagates onto `StepInvocation`. |
| `htn-runtime-native` | `native_hal.rs` unit tests | (1) Wire pruning strips duplicated inputs; (2) Pre-flight observation masking enforces budget with UTF-8 safety and head+tail preservation; (3) `context: full` bypasses pre-flight masking; (4) `413` and `400 context_length_exceeded` trigger 1 automatic compaction retry and succeed; (5) Deterministic steps are never masked. |
| `backend` PDF indexer & routes | `test_slice16_context_management.py` | (1) Multi-page PDF produces accurate `toc_tree` + `page_map`; (2) `read_pdf_pages` returns exact 1-indexed page ranges with bounds clamping; (3) Text/markdown file index & line slicing work; (4) `chat_routes.py` returns structured `max_bytes` / `received_bytes` on `413` and allows >512 KB for `SERVICE` calls. |
