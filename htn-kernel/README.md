# htn-kernel — the Open Polsia core

A pure-Rust kernel that parses a hypertext workflow, keeps its state in a document a person can
edit, and drives it with a synchronous state machine — plus a native host that runs the workflow's
`.wasm` sanitizers and verifiers in a sandbox with no imports at all.

The kernel compiles for `wasm32-unknown-unknown` and for a native host from the same source,
because it has no runtime, no filesystem and no clock. The native host is where those things live.

```
htn-kernel/
├── crates/
│   ├── htn-core/                 # the kernel: pure, no I/O, wasm32-clean
│   │   ├── src/
│   │   │   ├── parser.rs         # .procedure.md / .goal.md -> steps -> fork-join DAG
│   │   │   ├── blackboard.rs     # BlackboardDoc <-> workspace.html, revisions, pinning, lineage
│   │   │   ├── projection.rs     # the bounded expression evaluator, with its read set
│   │   │   ├── ifc.rs            # confidentiality lattice, taint, sanitizers, rule of two
│   │   │   ├── escrow.rs         # locked budget, sub-budgets, holds, settlement, refunds
│   │   │   ├── engine.rs         # Engine::step() -> KernelAction
│   │   │   └── hal.rs            # PlatformHal (the host's side effects) + MockHal
│   │   └── tests/conformance.rs
│   └── htn-runtime-native/       # the native host: wasmtime sandbox + NativeHal
│       ├── src/wasm_sandbox.rs   # capability-zero runner: digest, memory, fuel, epoch
│       ├── src/native_hal.rs     # PlatformHal for a desktop or server process
│       ├── build.rs              # compiles the verifiers to wasm32 and copies them to OUT_DIR
│       └── tests/wasm_integration.rs
└── verifiers/
    ├── pii-tokenizer/            # wasm sanitizer: PII -> numbered tokens
    └── tds-gst-math-lint/        # wasm verifier: Indian GST + TDS arithmetic
```

## Verify it

```powershell
cd htn-kernel
cargo test --workspace                                              # 45 tests (34 + 11)
cargo check -p htn-core --target wasm32-unknown-unknown             # no OS, no network
cargo tree -p htn-core -e normal --depth 1                          # the kernel's whole dependency set

# The two verifiers, as real wasm:
cargo build --manifest-path verifiers/pii-tokenizer/Cargo.toml      --target wasm32-unknown-unknown --release
cargo build --manifest-path verifiers/tds-gst-math-lint/Cargo.toml  --target wasm32-unknown-unknown --release
```

`htn-runtime-native`'s `build.rs` runs those two builds itself, so `cargo test --workspace` always
tests the bytes the verifiers currently compile to.

## The three shapes worth knowing

**Steps are coordinates, not a list.** `1.`, `1.1.`, `2a.`, `2a.1.`, `2b.` compile into a
fork-join DAG: a child waits for its ancestor, a later sibling waits for an earlier one, lettered
siblings run in parallel, and the next numbered step joins only the terminal leaves of the group
before it. `after: [2a.1, 2b]` is the author's explicit override.

**The blackboard is the file.** `BlackboardDoc::to_html()` writes `workspace.html`; `from_html()`
reads it back losslessly, including JSON number types. A person edits a value in the document,
`sync_from_edited_html` pins that field, bumps the revision, and marks exactly the steps
downstream of it stale — not the whole run. A child run also carries `htn-parent-run-id` and
`htn-parent-budget-frame`, so a settlement service can rebuild a multi-hop royalty tree from the
documents alone.

**The engine is pull-based.** `Engine::step(&mut doc, now_ms)` inspects the document and returns a
`KernelAction`: invoke this step, poll that one, spawn a sub-workflow, wait for a person, flush the
commits, or roll back. It never awaits. The host does the I/O through `PlatformHal`.

## The `.wasm` ABI

Every sanitizer and verifier is a module with **zero imports** and three exports:

```text
memory                            the guest's linear memory
alloc(len: u32) -> u32            a buffer of `len` bytes, or 0 on failure
run(ptr: u32, len: u32) -> u64    ((out_ptr << 32) | out_len)
```

Zero imports is the security model: there is no capability to grant, because the linker is empty.
The sandbox checks that on the compiled module before instantiation, and refuses a module that
imports anything. On top of that it pins the module by SHA-256, caps linear memory at 32 MiB,
bounds work with fuel, and bounds wall time with an epoch deadline and a watchdog thread.

The compiled module is cached by digest — it is immutable code identified by its hash. The store,
the memory and every bit of state are fresh on every call.

## What it refuses, on purpose

* A URL containing `{{`, `}}` or `$.` — a templated URL is a covert exfiltration channel.
* A step whose budget pushes the document over its `max_cost_inr`.
* A `Private` field reaching a non-sandbox step with no declared sanitizer.
* A sanitizer whose output does not match its `allowed_output_schema`, key by key and type by type.
* A step that reads private data, runs outside the sandbox, and commits an external write — the
  rule of two.
* Two parallel branches writing the same field: the batch fails before either write lands.
* A workflow nested more than 16 deep.
* A `.wasm` module that imports anything, whose digest does not match, that returns a pointer
  outside its memory, that exhausts its fuel, or that outlives its deadline.

## Honest scope

The kernel parses, validates, records and drives. It does not call a model, sign a payment or move
money. The IFC pass is static analysis over declarations plus a schema check on the way out — it
cannot prove a pinned domain honoured its contract. `settle_step` records a claim and refuses
anything above the hold.

A step's `actual_cost_inr` is the host's measurement — fuel burned in the sandbox, at one published
rate — never a number a worker returned. A worker that could name its own price could name zero.

The two verifiers are pattern matches and arithmetic, not an entity recogniser and not tax advice.
`pii-tokenizer` finds well-formed Indian identifiers and says nothing about names or addresses;
`tds-gst-math-lint` checks that an invoice's numbers agree with each other and with the section it
claims.

`fetch_url`, `invoke_local_mcp` and `invoke_webmcp` in `NativeHal` are scripted stand-ins. The real
protocol adapters are Milestone 3; returning a scripted value or a named error is honest about
that, and pretending to reach the network would not be.

`serde_yaml` is unmaintained upstream (`0.9.34+deprecated`). It is used in `htn-core` because it is
the pure-Rust YAML reader with the widest behaviour match; replacing it is a contained change
inside `parser.rs`.
