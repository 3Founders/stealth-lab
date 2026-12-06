# htn-kernel — Open Polsia

A pure-Rust kernel that parses a hypertext workflow, keeps its state in a document a person can
edit, and drives it with a synchronous state machine — plus a native host that speaks every
protocol a step can name, a Cloud Canvas server, and a browser runtime built from the same kernel.

The kernel compiles for `wasm32-unknown-unknown` and for a native host from the same source,
because it has no runtime, no filesystem and no clock. The hosts are where those things live.

```
htn-kernel/
├── crates/
│   ├── htn-core/                 # the kernel: pure, no I/O, wasm32-clean
│   │   ├── src/parser.rs         # .procedure.md / .goal.md -> steps -> fork-join DAG
│   │   ├── src/blackboard.rs     # BlackboardDoc <-> workspace.html, revisions, pinning, lineage
│   │   ├── src/projection.rs     # the bounded expression evaluator, with its read set
│   │   ├── src/ifc.rs            # confidentiality lattice, taint, sanitizers, rule of two
│   │   ├── src/escrow.rs         # locked budget, sub-budgets, holds, settlement, refunds
│   │   ├── src/engine.rs         # Engine::step() -> KernelAction
│   │   └── src/hal.rs            # PlatformHal + MockHal
│   ├── htn-runtime-native/       # the native host
│   │   ├── src/wasm_sandbox.rs   # capability-zero runner: digest, memory, fuel, epoch
│   │   ├── src/manifest.rs       # Ed25519 JWS /.well-known/htn.json + asset digests
│   │   ├── src/adapters/         # http, langserve, mcp_http, mcp_stdio, a2a, webmcp, human
│   │   └── src/native_hal.rs     # dispatch(url) -> AdapterOutcome; hybrid queue; metering
│   ├── htn-server/               # Cloud Canvas, hybrid coordinator, clearinghouse
│   │   ├── src/db.rs             # SQLite: the workflow text and the latest workspace.html
│   │   ├── src/runner.rs         # one actor per run; the only writer of its document
│   │   ├── src/routes.rs         # API, live canvas, SSE, edits, callbacks, hybrid results
│   │   └── src/settlement.rs     # dispute window + causal-DAG royalties
│   └── htn-wasm-worker/          # browser / mobile runtime (wasm-bindgen)
│       ├── src/browser_hal.rs    # PlatformHal over fetch, WebMCP and a worker bridge
│       ├── src/lib.rs            # the JS API: create_run, tick, complete, render_workspace_html
│       └── src/worker_shim.js    # untrusted .wasm in a sub-Worker, {} imports, 500 ms watchdog
└── verifiers/
    ├── pii-tokenizer/            # wasm sanitizer: PII -> numbered tokens
    └── tds-gst-math-lint/        # wasm verifier: Indian GST + TDS arithmetic
```

## Verify it

```powershell
cd htn-kernel
cargo test --workspace                                              # 54 tests (34 + 11 + 9)
cargo check -p htn-core        --target wasm32-unknown-unknown       # no OS, no network
cargo check -p htn-wasm-worker --target wasm32-unknown-unknown       # the browser runtime
cargo tree -p htn-core -e normal --depth 1                          # the kernel's whole dependency set
```

## One URL, every protocol

A step's URL decides how it runs. There is no wrapper server in front of any of this: the host
speaks the protocol the URL names, and the kernel only sees an outcome.

| URL | what happens |
|---|---|
| `https://…/x.wasm` | fetch, pin by digest, run in the capability-zero sandbox |
| `https://…/x.procedure.md`, `x.goal.md` | fetch, parse, run as a child run with a `ParentLink` |
| `https://…` | POST the projected inputs as JSON; `202` makes the step async |
| `langserve+https://…/invoke` | POST `{"input": …}`, unwrap `{"output": …}` |
| `mcp+https://…/mcp#tool` | stateless Streamable HTTP JSON-RPC `tools/call` |
| `mcp+stdio://server#tool` | JSON-RPC `tools/call` on a child process, by allowlisted id |
| `a2a+https://…` | agent card, `message/send`, then `tasks/get` while it works |
| `webmcp://origin/tool` | delegated to a browser tab (hybrid), or called directly in the page |
| `htn://human` | suspended, with an HMAC-signed callback and an SLA fallback |

`## Steps` and `## Verify` accept any of these, alongside inline `assert:` and `.wasm` modules.

## The three shapes worth knowing

**Steps are coordinates, not a list.** `1.`, `1.1.`, `2a.`, `2a.1.`, `2b.` compile into a
fork-join DAG: a child waits for its ancestor, a later sibling waits for an earlier one, lettered
siblings run in parallel, and the next numbered step joins only the terminal leaves of the group
before it.

**The blackboard is the file.** `BlackboardDoc::to_html()` writes `workspace.html`; `from_html()`
reads it back losslessly. A person edits a value, `apply_human_edit` pins it, bumps the revision,
and marks exactly the downstream steps stale. A child run carries `htn-parent-run-id` and
`htn-parent-budget-frame`, so the royalty tree is reconstructible from the documents alone.

**The engine is pull-based.** `Engine::step(&mut doc, now_ms)` returns a `KernelAction`: invoke,
poll, spawn, suspend, flush, or roll back. It never awaits. `Engine::restore` binds an engine to an
existing document, which is what makes a server restart cost nothing: a step that was `Running` is
polled, not re-sent.

## The server

`POST /api/runs` starts a run and returns a canvas URL. `GET /runs/:id` is the live document with a
small client script; `GET /runs/:id/events` is the SSE stream behind it. `PATCH …/fields` edits a
field, `POST …/human-callback` answers a person, `GET …/hybrid-tasks` and `POST …/hybrid-result`
move a local step to a connected device, and `GET …/escrow` reports the ledger, the dispute window
and the causal tree.

Each run is an actor: HTTP handlers send it commands and wait for the reply, so a document has one
writer and an edit cannot land between a step completing and its persist.

The dispute window is a function of *how* the run was verified — 24 hours when `## Verify` is a
`.wasm` module and inline asserts, 72 when it is a model, an agent or a person, or when the run is
above ₹25,000.

## What it refuses, on purpose

* A URL containing `{{`, `}}` or `$.` — a templated URL is a covert exfiltration channel.
* A step over the document's `max_cost_inr`; a `Private` field reaching a non-sandbox step without
  a sanitizer; a sanitizer output outside its `allowed_output_schema`; private + external + external
  write (the rule of two); two parallel branches writing one field; a workflow nested past 16.
* A `.wasm` module that imports anything, whose digest does not match, that returns a pointer
  outside its memory, that exhausts its fuel, or that outlives its deadline.
* A pinned secret attached to anything but a `PinnedDomain` step on the host it was registered for.
* A local `stdio` command named directly: a step names a server id, and the id resolves against a
  table the operator configured.

## Honest scope

The kernel parses, validates, records and drives. It does not call a model, sign a payment or move
money. `settle_step` records a claim and refuses anything above the hold; `settlement` computes
shares and does not transfer them.

A step's `actual_cost_inr` is the host's measurement — fuel burned in the sandbox, or a gateway's
`X-HTN-Metered-Cost-INR` clamped to the bid — never a number a worker returned.

The two verifiers are pattern matches and arithmetic, not an entity recogniser and not tax advice.
The manifest authenticates *what* runs, not *that it is safe*. `mcp+stdio` is the single-shot shape
of the protocol: one request, one response line, no `initialize` handshake. The browser runtime
cannot enforce fuel or memory the way the native sandbox can; it enforces the deadline by
terminating a Worker, and a run that must be auditable is verified on the server.

`serde_yaml` is unmaintained upstream (`0.9.34+deprecated`). It is contained to `parser.rs`.
