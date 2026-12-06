# htn-kernel — the Open Polsia core

A pure-Rust library that parses a hypertext workflow, keeps its state in a document a person can
edit, and drives it with a synchronous state machine. It compiles for `wasm32-unknown-unknown`
and for a native host from the same source, because it has no runtime, no filesystem and no clock.

```
htn-kernel/
└── crates/htn-core/
    ├── src/
    │   ├── parser.rs      # .procedure.md / .goal.md -> steps -> fork-join DAG
    │   ├── blackboard.rs  # BlackboardDoc <-> workspace.html, revisions, pinning
    │   ├── projection.rs  # the bounded expression evaluator, with its read set
    │   ├── ifc.rs         # confidentiality lattice, taint, sanitizers, rule of two
    │   ├── escrow.rs      # locked budget, sub-budgets, holds, settlement, refunds
    │   ├── engine.rs      # Engine::step() -> KernelAction
    │   └── hal.rs         # PlatformHal (the host's side effects) + MockHal
    └── tests/conformance.rs
```

## Verify it

```powershell
cd htn-kernel
cargo test --workspace                                              # 34 tests
cargo check -p htn-core --target wasm32-unknown-unknown             # no OS, no network
cargo tree -p htn-core -e normal --depth 1                          # the whole dependency set
```

The dependency set is the point of the second command: `serde`, `serde_json`, `serde_yaml`,
`indexmap`, `quick-xml`, `async-trait`, `thiserror`, `sha2`, `hex`. No `tokio`, no `reqwest`, no
OpenSSL, no C toolchain.

## The three shapes worth knowing

**Steps are coordinates, not a list.** `1.`, `1.1.`, `2a.`, `2a.1.`, `2b.` compile into a
fork-join DAG: a child waits for its ancestor, a later sibling waits for an earlier one, lettered
siblings run in parallel, and the next numbered step joins only the terminal leaves of the group
before it. `after: [2a.1, 2b]` is the author's explicit override.

**The blackboard is the file.** `BlackboardDoc::to_html()` writes `workspace.html`; `from_html()`
reads it back losslessly, including JSON number types. A person edits a value in the document,
`sync_from_edited_html` pins that field, bumps the revision, and marks exactly the steps
downstream of it stale — not the whole run.

**The engine is pull-based.** `Engine::step(&mut doc, now_ms)` inspects the document and returns a
`KernelAction`: invoke this step, poll that one, spawn a sub-workflow, wait for a person, flush the
commits, or roll back. It never awaits. The host does the I/O through `PlatformHal`.

## What it refuses, on purpose

* A URL containing `{{`, `}}` or `$.` — a templated URL is a covert exfiltration channel.
* A step whose budget pushes the document over its `max_cost_inr`.
* A `Private` field reaching a non-sandbox step with no declared sanitizer.
* A sanitizer whose output does not match its `allowed_output_schema`, key by key and type by type.
* A step that reads private data, runs outside the sandbox, and commits an external write — the
  rule of two.
* Two parallel branches writing the same field: the batch fails before either write lands.
* A workflow nested more than 16 deep.

## Honest scope

This is Milestone 1. The kernel parses, validates, records and drives; it does not call a model,
sign a payment or move money. The IFC pass is static analysis over declarations plus a schema check
on the way out — it cannot prove a pinned domain honoured its contract. `settle_step` records what
a step says it cost and refuses anything above its hold; it does not verify the claim. The
`PlatformHal` implementation is where all of that lives, and `MockHal` exists so the kernel's own
behaviour can be tested without it.

`serde_yaml` is unmaintained upstream (`0.9.34+deprecated`). It is used here because it is the
pure-Rust YAML reader with the widest behaviour match; replacing it is a contained change inside
`parser.rs`.
