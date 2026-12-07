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
cargo test --workspace                                              # 105 tests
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

A step is `[label][executor][url]`. The executor says *what runs*; the URL says *where it lives*.
Nothing is sniffed, so `[Extract][http][https://cdn/x]` is an HTTP call and
`[Extract][wasm][https://cdn/x]` is a sandboxed module at the same address — a document can say
"this is a model call" at all, which an extension never could.

```markdown
1. [Extract][http][https://api.example/extract]
2. [Check][wasm][https://cdn.example/tds-gst-math-lint.wasm]
3. [Ask][model][https://api.example/v1/chat/completions]
4. [Report][python][https://cdn.example/report.py]
5. [Approve][human][approve]
```

| executor | what happens |
|---|---|
| `http` | POST the projected inputs as JSON; `202` makes the step async |
| `wasm` | fetch, pin by digest, run in the capability-zero sandbox |
| `model` | POST the inputs as an OpenAI-compatible chat body; `choices[0].message.content` arrives as `$.text`. With `prompt`, the `messages` are composed from the document — see below |
| `python` | fetch the script and run it in the host's script runner (`HTN_SCRIPT_RUNNER_URL`); unset means the step refuses, because the kernel never executes a script in its own process |
| `mcp` | stateless Streamable HTTP JSON-RPC `tools/call` |
| `stdio` | JSON-RPC `tools/call` on a child process, by allowlisted id |
| `a2a` | agent card, `message/send`, then `tasks/get` while it works |
| `langserve` | POST `{"input": …}`, unwrap `{"output": …}` |
| `webmcp` | delegated to a browser tab (hybrid), or called directly in the page |
| `human` | suspended, with an HMAC-signed callback and an SLA fallback; the URL is a prompt id |
| `procedure`, `goal` | fetch, parse, run as a child run with a `ParentLink` |
| `db` | read the row from the product's own tables (`db://procedures/<id>`), then run it as a child |

A declared executor and a contradicting URL are refused — `[x][procedure][https://cdn/x.wasm]` is a
parse error, not a guess. The older `[label](url)` form still parses and is read through
`Executor::infer`, so a Way published before the executor existed keeps running; a fallback URL is
re-inferred when a step is rerouted, because it is a different address.

A step that names a goal runs the goal's own verification steps: a goal has no `## Steps`, so that
is the only thing executing one can mean.

### A prompt is a document, not a service

A `model` step may carry the prompt itself. `prompt` and `system` are the two messages, `model_name`
is the body's `model`, and every other declared input passes into the body untouched, so
`temperature` and `max_tokens` stay the document's business:

```markdown
3. [Summarise the invoice][model][https://api.example/v1/chat/completions]
   - trust: PinnedDomain
   - max_cost_inr: 8
   - model_name: gpt-4o-mini
   - system: "You are a bookkeeper. Answer only from the text."
   - prompt: "Summarise this invoice in two lines.\n\n{{invoice_text}}"
   - inputs: { invoice_text: $.invoice_text, temperature: 0 }
   - outputs: { summary: $.text }
```

`{{name}}` may only name one of the step's own `inputs`. That is not a convenience — it is what
keeps the static taint pass complete, because `inputs` is already scanned and the prompt therefore
cannot reach a field the step did not declare. A `PRIVATE` field carried into a prompt is refused
at a trust level without a sanitizer, exactly as it is for any other step. `prompt` on an executor
other than `model` is a parse error, and so is a placeholder that names nothing: a prompt that
silently sent `{{invoice}}` to a provider would only show up in the bill.

Three keys and no more. A template with conditionals or loops is a chain, and a chain belongs
behind a URL (`[http]`, `[mcp]`, `[a2a]`), not inside the document.

`examples/prompt-summary/summarise-invoice.procedure.md` is the shipped, parsed version of this.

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

## Execution rooms

`POST /api/rooms` is the durable path. It parses the document, runs the information-flow pass, and
returns `202` with `{ room_id, status: "QUEUED", room_url }` — nothing executes in the request.
`POST /api/runs` keeps the older inline actor, and the two never claim each other's rows:
`room_id IS NOT NULL` is what marks a room as pool-managed.

| Endpoint | What it does |
|---|---|
| `POST /api/rooms` | validate, insert `QUEUED`, wake a worker |
| `GET /rooms/:room_id` | the live canvas (`workspace.html` + SSE client) |
| `GET /rooms/:room_id/events` | the event stream |
| `GET /api/rooms/:room_id` | the room's state, status and `outputs_json` |
| `GET /api/rooms/:room_id/document` | the blackboard as JSON |
| `PATCH /api/rooms/:room_id/fields` | edit a field (`base_revision` → `409`), then wake |
| `POST …/steps/:coord/human-callback` | answer a person's step, then wake |
| `POST …/steps/:coord/hybrid-result` | a device's result, then wake |
| `POST/GET /api/rooms/:room_id/blobs[/:digest]` | `bb://sha256/<hex>` blobs, sealed at rest |

**The lease is the queue.** A worker claims a room by writing `lease_owner` and
`lease_expires_at_ms`, renews it while it works, and clears it when it stops. A worker that dies
leaves a lease that expires; the next worker claims the room and resumes from the last persisted
`workspace.html`. A step that reached `Done` is in that document, so nothing is re-billed.

**A parked room holds no worker.** Waiting on a `202` poll sets `next_wake_at_ms` and releases the
lease; waiting on a person sets `SUSPENDED` and releases it. The pool runs everything else meanwhile,
which is why one worker can serve a room that is waiting and a room that is working.

**Answers are rows.** A callback, a hybrid result or an edit is written to the store and then wakes
the room, so an answer that arrives while nothing is running is applied by whichever worker claims
it next — not lost, and consumed exactly once.

**Blobs are sealed.** `bb://sha256/<hex>` names the plaintext digest; the row holds
XChaCha20-Poly1305 ciphertext under a key the server keeps outside the database. It protects a
backup or a replica, not the server itself: the process that decrypts can be asked to.

**ACLs map to the product's ids.** `X-HTN-Subject` / `X-HTN-Tenant` name the caller; the room's
`owner_id` is the owner, `room_acl` adds reviewers and viewers, and a tenant mismatch is `403`.
With no subject header the caller is treated as the owner — the gateway authenticates, this server
enforces what it is told.

### Deploying it

`htn-kernel/Dockerfile` builds one image and one binary. `railway.kernel.json` is the service
config; `railway up --service polsia-kernel` from the repo root deploys it.

| Variable | What it must be in a deployment |
|---|---|
| `HTN_DATABASE` | `/data/htn.sqlite` — on an attached volume, or every room is lost on redeploy |
| `HTN_CALLBACK_SECRET` | 32+ random bytes. The dev default signs callbacks anyone can forge |
| `HTN_BLOB_KEY` | 64 hex characters. Derived from the callback secret when unset, which is worse |
| `HTN_WORKERS` | 4 is a sane pool for one container |
| `HTN_LEASE_MS` | 60000. Shorter means more re-claims after a slow step, longer means slower recovery |
| `HTN_BIND` / `PORT` | `PORT` is enough; the server binds `0.0.0.0:$PORT` when it is set |
| `HTN_DATABASE_URL` | the product's Postgres, for `db://` steps. Unset: a `db://` step refuses |

**It has no authentication of its own, so it gets no public domain.** The ACL trusts
`X-HTN-Subject`, and a request without one is treated as the room's owner. That is correct behind
a gateway and a remote code execution surface in front of one. Reach it over Railway's private
network from the product's backend, or put a real authenticating proxy in front of it — not a
generated domain.

**One replica.** Two processes on one SQLite file is a locking problem, and the worker pool is
in-process: a second replica adds contention, not capacity.

`GET /healthz` is liveness only. It is deliberately not a readiness probe: the store is opened
before the router exists, so a listening server is a server whose store is open.

## Knowledge and the problem bank

A sealed `bb://sha256/<hex>` blob becomes embedded, tenant-scoped chunks; a chunk becomes a `.goal`
problem that a person and an agent can both attempt, and the engine grades both the same way.

| Endpoint | What it does |
|---|---|
| `POST /api/knowledge/ingest` | chunk and embed a blob (`403` for a raw `PRIVATE` one) |
| `GET /api/knowledge/sources` | what this tenant has indexed |
| `POST /api/knowledge/search` | hybrid retrieval, filtered by tenant and sensitivity |
| `POST /api/mcp/knowledge` | the same retrieval over native Streamable HTTP MCP |
| `POST /api/problems/mint-from-knowledge` | validate a `.goal` and publish a problem |
| `GET /api/problems`, `GET /api/problems/:id` | the bank, with its pass rates |
| `POST /api/problems/:id/attempt` | run a challenger, or open a form for a specialist |

**A problem is a goal, not a new format.** `problem_bank` points at a `goals` row; grading is the
engine running that goal's `## Verify` steps — the same `.wasm` linters, `assert:` expressions and
`htn://human` reviews any other run uses. There is no problem-shaped schema to drift.

**`PRIVATE` is refused before the blob is read.** Indexing the plaintext would put the very thing
the classification protects into a table a query can read, so the ingest answers
`403 PRIVACY_VIOLATION` and the caller sanitises first (`pii-tokenizer.wasm`, `export-repro`) and
ingests the output. Search filters by sensitivity on every call as well, so a chunk ingested as
`INTERNAL` is not returned to a caller who may only read `PUBLIC`.

**The embedder is pluggable, and the default is offline.** `HTN_EMBEDDING_URL` selects an
OpenAI-compatible `/v1/embeddings`; unset, a deterministic feature-hash embedder is used. It is a
lexical retriever in a vector's clothes and the README will not pretend otherwise — it exists so a
keyless install and `cargo test` work. The model name is stored on every source, so a corpus
embedded two ways is never silently mixed. Ranking is `0.75 · cosine + 0.25 · normalised lexical`,
with function words dropped so a chunk that shares the query's subject beats one that shares its
prepositions.

**An attempt is a room.** `POST …/attempt` enqueues an Execution Room against the problem's goal;
the worker that sees it finish records the attempt and the pass in one statement, so a pass rate can
never be `1/0`. `mode: specialist` generates a form procedure whose outputs are exactly the fields
the goal reads.

**A correction becomes a regression case.** A room that verified and carries a pinned field is
mined: the document is redacted through `redacted_for_repro`, sealed as a fixture blob, and a
`REGRESSION` problem is written whose gate is the `field-equality` verifier comparing the pinned
values against what an attempt claims it produced. One problem per room, not per field — a room
where a person fixed five values is one edge case.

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
* A step whose filename is *nearly* a workflow spelling — `child.proc.md`, `child.proc`,
  `child.gol` — with the spelling that was meant named in the message. An ordinary endpoint is
  untouched.

## Honest scope

The kernel parses, validates, records and drives. It does not call a model, sign a payment or move
money. `settle_step` records a claim and refuses anything above the hold; `settlement` computes
shares and does not transfer them.

A step's `actual_cost_inr` is the host's measurement — fuel burned in the sandbox, or a gateway's
`X-HTN-Metered-Cost-INR` clamped to the bid — never a number a worker returned.

The verifiers are pattern matches and arithmetic, not an entity recogniser and not tax advice.
The manifest authenticates *what* runs, not *that it is safe*. `mcp+stdio` is the single-shot shape
of the protocol: one request, one response line, no `initialize` handshake. The browser runtime
cannot enforce fuel or memory the way the native sandbox can; it enforces the deadline by
terminating a Worker, and a run that must be auditable is verified on the server.

A child run is driven inline by its host, so it nests — the engine's 16-level cap and the budget
slice apply at every hop, and a document that calls itself stops at 17 rather than running forever.
What a child cannot do is suspend for a person, fan out, or poll: those need the queue a room has,
and a child that asks for one fails with that sentence instead of pretending.

A step's URL decides whether it is a child run or an API call, and it decides by filename. A near
miss — `child.proc.md`, `child.proc`, `child.gol` — is a parse error that names the spelling that
was meant, because the alternative is silent: it would not classify, so it would be `POST`ed and
its response body used as the step's output, and the room would still report `VERIFIED`. An
ordinary endpoint that merely ends in `.md` is untouched; the check is a spell-check on six
spellings, not a ban on file extensions.

The canary cascade is a *safety* mechanism, not a proof of quality: a challenger that passes a
replay of twenty past runs and then a thousand canary runs is better evidenced, not correct.
`TaskRank` is a ranking, not a price. `export-repro` redacts fields marked `PRIVATE`, not every
occurrence of a string: a value that is also legitimately `INTERNAL` — a GSTIN on an invoice, say —
is still there, because the document's classification is what the export respects.

**The product's launch endpoint is not switched to rooms yet.** `backend/db/238_execution_rooms.sql`
adds `body_md` to `procedures`/`goals` (which `repo.rs` reads) and the room columns to the existing
`way_runs` table, but the worker's room store is this server's SQLite, not Postgres. A `queued`
`way_runs` row would be drained by nothing, so `room_runs.start()` keeps running inline. The
migration is staged so the switch is a code change — a `PgRooms` implementing the same claim /
renew / park / wake queries — and not another schema change.

The desktop companion authenticates with a session token, not mutual TLS. The keyring is only as
strong as the logged-in session.

`serde_yaml` is unmaintained upstream (`0.9.34+deprecated`). It is contained to `parser.rs`.
