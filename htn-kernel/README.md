# htn-kernel — Open Polsia

A pure-Rust kernel that parses a hypertext workflow, keeps its state in a document a person can
edit, and drives it with a synchronous state machine — plus a native host that speaks every
protocol a step can name, a Cloud Canvas server that discovers and ranks implementations, a
publisher CLI, a desktop app, and a browser runtime built from the same kernel.

The kernel compiles for `wasm32-unknown-unknown` and for a native host from the same source,
because it has no runtime, no filesystem and no clock. The hosts are where those things live.

```
htn-kernel/
├── crates/
│   ├── htn-core/                 # the kernel: pure, no I/O, wasm32-clean
│   │   ├── src/parser.rs         # six filenames -> two kinds -> steps -> fork-join DAG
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
│   ├── htn-server/               # Cloud Canvas, clearinghouse, settlement
│   │   ├── src/db.rs             # SQLite: documents, registry, fee history
│   │   ├── src/runner.rs         # one actor per run; the only writer of its document
│   │   ├── src/routes.rs         # API, live canvas, SSE, edits, registry
│   │   ├── src/clearinghouse.rs  # discovery, liveness, canary cascade, TaskRank
│   │   └── src/settlement.rs     # dispute window + causal-DAG royalties
│   ├── htn-cli/                  # `htn`: validate | run | sign-manifest | export-repro
│   ├── htn-tauri/                # desktop: local-pinned canvas, keyring, hybrid companion
│   └── htn-wasm-worker/          # browser / mobile runtime (wasm-bindgen)
├── verifiers/
│   ├── pii-tokenizer/            # wasm sanitizer: PII -> numbered tokens
│   └── tds-gst-math-lint/        # wasm verifier: Indian GST + TDS arithmetic
└── examples/
    └── indian-sme-finance/       # the day-1 pack: one goal, two implementations, a fixture
```

## Verify it

```powershell
cd htn-kernel
cargo test --workspace                                              # 72 tests
cargo check -p htn-core        --target wasm32-unknown-unknown       # no OS, no network
cargo check -p htn-wasm-worker --target wasm32-unknown-unknown       # the browser runtime
cargo build --workspace --release                                   # htn-server + htn (CLI)
cargo build -p htn-tauri --features desktop                          # the desktop shell
cargo tree -p htn-core -e normal --depth 1                          # the kernel's whole dependency set
```

## Six filenames, two kinds

A procedure may be published as `audit.procedure.md`, as the bare `procedure.md`, or as
`audit.proce`. A goal as `audit.goal.md`, `goal.md`, or `audit.goal`. The grammar is identical —
YAML frontmatter, `## Inputs`, `## Sanitizers`, and a list of steps — and so is the parser. One
function, `parser::classify_path`, decides which spelling is which, and the parser, the recursive
step router, the manifest scanner and the CLI all call it, so they cannot disagree.

A filename that contradicts `htn_type:` is refused rather than silently preferred: a
`vendor-invoice.goal` holding a procedure is a publishing mistake, not an ambiguity.

## One URL, every protocol

A step's URL decides how it runs. There is no wrapper server in front of any of this: the host
speaks the protocol the URL names, and the kernel only sees an outcome.

| URL | what happens |
|---|---|
| `https://…/x.wasm` | fetch, pin by digest, run in the capability-zero sandbox |
| `*.procedure.md`, `procedure.md`, `*.proce`, `*.goal.md`, `goal.md`, `*.goal` | fetch, parse, run as a child run with a `ParentLink` |
| `https://…` | POST the projected inputs as JSON; `202` makes the step async |
| `langserve+https://…/invoke` | POST `{"input": …}`, unwrap `{"output": …}` |
| `mcp+https://…/mcp#tool` | stateless Streamable HTTP JSON-RPC `tools/call` |
| `mcp+stdio://server#tool` | JSON-RPC `tools/call` on a child process, by allowlisted id |
| `a2a+https://…` | agent card, `message/send`, then `tasks/get` while it works |
| `webmcp://origin/tool` | delegated to a browser tab (hybrid), or called directly in the page |
| `htn://human` | suspended, with an HMAC-signed callback and an SLA fallback |

A step that names a goal runs the goal's own verification steps: a goal has no `## Steps`, so that
is the only thing executing one can mean.

## The three shapes worth knowing

**Steps are coordinates, not a list.** `1.`, `1.1.`, `2a.`, `2a.1.`, `2b.` compile into a
fork-join DAG: a child waits for its ancestor, a later sibling waits for an earlier one, lettered
siblings run in parallel, and the next numbered step joins only the terminal leaves of the group
before it.

**The blackboard is the file, and the file is live.** `BlackboardDoc::to_html()` writes
`workspace.html`; `from_html()` reads it back losslessly. An edit is a revision-checked operation in
both directions: `apply_human_edit_checked` refuses an edit made against a revision the run has
left, and `sync_from_workspace_html` refuses a whole document from an earlier revision. The server's
canvas patches its DOM from `GET /api/runs/:id/document` (the same state as JSON) instead of
reloading, so a step finishing does not throw away a half-typed prompt. A child run carries
`htn-parent-run-id` and `htn-parent-budget-frame`, so the royalty tree is reconstructible from the
documents alone.

**The engine is pull-based.** `Engine::step(&mut doc, now_ms)` returns a `KernelAction`: invoke,
poll, spawn, suspend, flush, or roll back. It never awaits. `Engine::restore` binds an engine to an
existing document, which is what makes a server restart cost nothing: a step that was `Running` is
polled, not re-sent.

## The clearinghouse

`POST /api/runs` starts a run. When the request names a `goal_uri`, the clearinghouse decides which
implementation serves it, and an operator can force one with `"route": "challenger:<id>"`.

A publisher's `/.well-known/htn.json` is fetched and its Ed25519 JWS verified before anything is
indexed (`POST /api/registry/manifests`). Every pinned asset must be a procedure, a goal or a
`.wasm` module, in any of the six spellings.

A challenger does not get traffic because it registered. It climbs four stages:

| stage | traffic | what it takes to get there |
|---|---|---|
| 0 — shadow replay | 0 % | replay up to 20 verified `workspace.html` snapshots: recorded reads, real local `.wasm`, no commit ever fired; pass rate ≥ the incumbent's and cost ≤ the goal's ceiling |
| 1 — micro-canary | 5 % | the Stage 0 report |
| 2 — cluster ring | 20 % | 25+ Stage 1 runs, every one verified, breaker never tripped |
| 3 — global | 100 % | 25+ Stage 2 runs, every one verified |

The breaker demotes to quarantined when the failure/rollback rate passes 5 %, or when a person
overrides more than twice as often as on the incumbent — both judged over at least 10 runs. A
liveness prober HEADs, pings or reads an agent card every five minutes; three consecutive failures
quarantine an endpoint.

`GET /api/registry/goals/:goal_id/procedures` ranks promoted procedures by

```
TaskRank(p) = log1p(Σ capped buyer volume) × (1 − override rate) × (1 − rollback rate) × availability
```

where each buyer's contribution is capped at 20 % of the volume counted, so an author cannot
wash-trade a procedure to the top with their own money: with a single buyer the cap still binds,
and only a fifth of their volume counts.

## The desktop app

`crates/htn-tauri` is a Tauri v2 shell that renders `workspace.html` in a WebView and keeps the
document on disk — every revision is written to `<dir>/<run_id>/rev-NNNN.html`, so a `PRIVATE`
document never leaves the machine and a crash leaves a replayable history. The IPC surface is
`create_local_run`, `apply_human_edit`, `sync_workspace`, `submit_human_callback`,
`document_json`, `export_workspace_html` and `store_secret`.

The credential broker reads from the OS keychain (macOS Keychain, Windows Credential Manager, Linux
Secret Service) and attaches a secret only to a `PinnedDomain` step on the host it was registered
for — never into a document.

`HTN_COMPANION_SERVER` turns on the hybrid worker: it polls `GET /api/hybrid-tasks`, runs the local
`mcp+stdio://` step through `NativeHal`, and posts the result back. A device that cannot do the work
posts a failure, because a cloud run waiting on a device must learn that.

The shell needs a WebView toolchain, so it lives behind `--features desktop`. The companion, the
keyring broker and the local runner are compiled and tested by the default `cargo test --workspace`.

## The CLI

```powershell
htn validate  vendor-invoice-fast.proce                  # DAG, budget, verifiers, commits; non-zero on any violation
htn run       vendor-invoice-fast.proce --inputs invoice.json --out workspace.html
htn run       vendor-invoice-fast.proce --mode cloud --server http://127.0.0.1:8765
htn sign-manifest --dir examples/indian-sme-finance --base-url https://acme.github.io/finance
htn export-repro workspace.html --out repro.html          # strips every PRIVATE field
```

`validate` runs the same information-flow pass the engine runs, so a leak fails in CI rather than
at the first real purchase. `export-repro` also clears the pending-commit queue and the operator
notes: a half-redacted commit is not something a host should ever replay.

## The day-1 pack

`examples/indian-sme-finance/` is one contract (`vendor-invoice-payout.goal`), two implementations
(`.proce` and `.procedure.md`), a verified `workspace.html` fixture, and a GitHub Pages workflow
that builds the verifiers, validates every document, signs the manifest and deploys. It runs end to
end against the real `.wasm` verifiers in `crates/htn-server/tests/day1_seed_pack.rs`.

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
* An edit, or a whole `workspace.html`, made against a revision the run has left (HTTP 409).
* A manifest asset that is not a procedure, a goal or a `.wasm` module.
* A filename whose extension contradicts its `htn_type:`.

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

The canary cascade is a *safety* mechanism, not a proof of quality: a challenger that passes a
replay of twenty past runs and then a thousand canary runs is better evidenced, not correct.
`TaskRank` is a ranking, not a price. `export-repro` redacts fields marked `PRIVATE`, not every
occurrence of a string: a value that is also legitimately `INTERNAL` — a GSTIN on an invoice, say —
is still there, because the document's classification is what the export respects.

The desktop companion authenticates with a session token, not mutual TLS. The keyring is only as
strong as the logged-in session.

`serde_yaml` is unmaintained upstream (`0.9.34+deprecated`). It is contained to `parser.rs`.
