# Kernel execution surface: what runs today, and what "anything" needs

Generated 2026-12-09. Companion to `.scratch/way-collab-component-prompts.md`.
This file covers the Rust kernel (`htn-kernel/`) and the sandbox path, and answers
one question: what must change before a LangChain agent or a Claude Agent SDK agent
can run as a step.

## What the kernel can execute today (verified in code)

`Executor` is defined at `crates/htn-core/src/parser.rs:316`, with the accepted
names at line 349.

| Executor | What the kernel does | Where |
|---|---|---|
| `http` | POSTs JSON to a URL | `native_hal.rs:466` |
| `wasm` | Runs a capability-zero module | `wasm_sandbox.rs` |
| `model` | Calls a model endpoint | `native_hal.rs:511` |
| `python` | Fetches a script, POSTs it to `HTN_SCRIPT_RUNNER_URL` | `native_hal.rs:569` |
| `mcp` | Calls an MCP server over HTTP | `native_hal.rs:637` |
| `stdio` | Calls an allowlisted stdio MCP server id | `native_hal.rs:660` |
| `a2a` | Calls an A2A agent | `adapters/a2a.rs` |
| `langserve` | Calls a LangServe endpoint | `native_hal.rs:607` |
| `webmcp` | Calls a browser tool | `adapters/webmcp.rs` |
| `human` | Suspends for a callback | `adapters/human.rs` |

The HAL trait is small (`crates/htn-core/src/hal.rs:23`):

```rust
fetch_url, run_wasm_sandbox, invoke_local_mcp, invoke_webmcp,
save_workspace_html, load_workspace_html, inject_pinned_secret, now_epoch_ms
```

**There is no `run_script` and no `run_container` in the HAL.** Python is not a HAL
method; it is a `NativeHal` shortcut that posts to a service.

### The WASM sandbox is genuinely strong

`wasm_sandbox.rs`: zero imports (no socket, no file, no clock, no host call), a
32 MiB memory cap, deterministic fuel, an epoch watchdog for wall time, and a
SHA-256 digest pin checked before compilation. Fresh store per call; only the
compiled module is cached, keyed by digest.

That is the right sandbox for *pure functions*. It is the wrong sandbox for an
agent, because an agent's whole job is I/O.

### The Python path is one script, and deliberately small

`backend/app/submissions/sandbox.py` (the product side, which is what the kernel's
script runner calls):

| Limit | Value |
|---|---|
| Wall clock | `SCRIPT_TIMEOUT_S = 120` |
| Script size | `MAX_SCRIPT = 100_000` |
| Output | `MAX_OUTPUT = 12_000` |
| Resources | Modal: 1 CPU, 1 GB. Agent37: 2 CPU, 4 GB, 4 GB disk |
| Network | deny-all by default (`AGENT37_NETWORK=open` to allow) |
| Runtimes | `.py`, `.sh`, `.bash`, `.js`, `.mjs` only |
| Isolation | fresh instance per script; Modal is gVisor |

And the kernel's `run_python` posts exactly:

```json
{ "language": "python", "script": "<text>", "stdin": <inputs> }
```

with an `X-HTN-Internal-Token` header, and expects `{exit_code, stdout, stderr}`.

## Why a LangChain or Claude SDK agent cannot run in that path

Five hard mismatches, in order of severity:

1. **It is a process, not a script.** The Claude Agent SDK spawns and supervises a
   `claude` CLI subprocess that owns a shell, a working directory, and JSONL
   transcripts on disk. LangChain's sandbox backends expose an `execute()` tool,
   not a single-shot script.
2. **It needs dependencies.** `pip install langchain`, `deepagents`, `e2b`,
   `langchain-anthropic`, or the bundled Claude Code binary. The current contract
   sends text with no environment.
3. **It needs network.** The agent must reach `api.anthropic.com` or a provider
   endpoint, plus any MCP servers. The current default is deny-all, and it has to
   stay deny-all for untrusted code.
4. **It runs for minutes and many turns.** 120 seconds and 12 KB of output is a
   single script's budget. An agent session is 20+ turns with streaming events.
5. **It needs state that outlives the call.** Transcripts, a working directory, and
   installed packages. A fresh instance per call is the correct default for a
   script and the wrong default for a session.

## What the research says

### Two integration patterns, and they are not equivalent

LangChain's sandbox docs name them explicitly:

| Pattern | Where the agent loop runs | Keys | Trade |
|---|---|---|---|
| **Agent in sandbox** | Inside the sandbox; you talk to it over HTTP/WS | Must be **inside** the sandbox | Mirrors local dev; image rebuilds to update; needs a comms layer |
| **Sandbox as tool** | Outside; calls `execute()`/`read_file` on the sandbox | Stay **outside** | Instant updates, keys never in the box; network latency per call |

The LangChain docs list "API keys must live inside the sandbox (security risk)" as
a red flag for agent-in-sandbox.

### Anthropic's hosting guide has the answer to that red flag

From `code.claude.com/docs/en/agent-sdk/hosting`:

> Keep tool credentials out of the agent environment. Route outbound calls through
> a proxy that injects API keys after the request leaves the container. The agent
> makes the call; the proxy adds the credential.

and

> Supply it from your secret manager, or set `ANTHROPIC_BASE_URL` to route model
> calls through a proxy that injects the key outside the container.

So **agent-in-sandbox with no key inside** is the supported shape: the agent runs
in the box, `ANTHROPIC_BASE_URL` points at kell's egress proxy, and the proxy adds
the credential. That resolves the trade-off rather than picking a side.

### Isolation is a tier, not a choice

| Tier | Isolates | Cost | Use when |
|---|---|---|---|
| Process sandbox (Seatbelt / bubblewrap) | FS + network of a process | lowest | you trust the toolchain |
| Container (runc) | namespaces + cgroups | low | trusted-ish images |
| gVisor | syscalls via a userspace kernel | mid | fixed package set, want container tooling |
| microVM (Firecracker) | its own guest kernel | high | changing toolchains, hostile code |

The Vercel comparison states the decision rule well: gVisor when the tested
toolchain fits its application kernel; microVM when you need a separate Linux
guest kernel, "especially for changing toolchains". An agent that installs
packages at runtime is a changing toolchain.

### Egress must be enforced outside the workload

The safeguard.sh egress piece is blunt: *"A proxy the workload can decline to use
is a log, not a control."* An env-var proxy and a host firewall rule both fail
against untrusted code. The shape that works is a network namespace with no route
except a gateway container that enforces the allowlist. CreateOS does the same
with eBPF outside the VM: *"Code inside the sandbox cannot rewrite or route around
the policy, because the policy does not live where the code runs."*

### Long agent runs need resumable streams, not a response body

Mastra's durable agents and resumable streams: publish every chunk to a PubSub
topic, keep a replay cache, let a client reconnect and catch up. Farm.js does the
same and adds pause-for-approval. This is the same conclusion as B1 in the
collaboration file: an append-only journal, not a snapshot.

## The gap, stated as one sentence

The kernel has a **script runner**; "execute anything" needs a **job runner** —
an isolated process with an image, dependencies, an egress policy, a secret proxy,
a time and cost budget, streamed events, and artifact capture.

## Design

### Keep the kernel's discipline

The kernel refuses to be an RCE primitive on purpose: `mcp+stdio` names an
allowlisted server id, not a command line; `python` fetches a script by URL. A
container executor must follow the same rule — **a procedure names an allowlisted
image id and an entrypoint from that image, never an arbitrary command line.**

### New executor: `sandbox`

```markdown
3. [Extract the invoice][sandbox][kell/agent-runner:claude-sdk]
```

Resolves to:

```json
{
  "image": "kell/agent-runner:claude-sdk",
  "entrypoint": "agent",
  "files": ["inputs/invoice.pdf"],
  "env": { "TASK_PROMPT": "...", "ANTHROPIC_BASE_URL": "http://egress.kell.internal" },
  "limits": { "cpu": 2, "memory_mb": 4096, "disk_mb": 8192, "timeout_s": 900, "max_turns": 30 },
  "egress": { "mode": "strict", "allow": ["api.anthropic.com", "mcp.exa.ai"] },
  "cost_cap_inr": 40
}
```

### Runner contract v2

```
POST /jobs
  { image, entrypoint, files[], env{}, limits{}, egress{}, stdin }
-> 202 { job_id }
GET /jobs/{job_id}/events      (SSE or NDJSON)
  step_started, tool_call, tool_result, output, artifact, usage, error, done
GET /jobs/{job_id}/artifacts/{path}
POST /jobs/{job_id}/cancel
```

The old `{language, script, stdin}` contract stays for `python` steps; it is a
strict subset. Do not replace it in one move.

### Three things that must be true before it is safe

1. **No model key in the sandbox.** `ANTHROPIC_BASE_URL` / `OPENAI_BASE_URL` point
   at the egress proxy, which injects the credential after the request leaves the
   container. The sandbox holds a per-job opaque token, not a key.
2. **Egress is enforced outside.** A network namespace with a single route to the
   gateway; the gateway checks domain and, for raw IPs, the destination. A policy
   the workload can bypass is not a policy.
3. **The agent is one opaque step, with its insides journaled.** The kernel's
   blackboard cannot model a 30-turn loop. Treat the agent as one step that
   declares `reads`/`writes`, and stream its tool calls into `events.ndjson` so
   the room can still show what happened. Bound it with `max_turns`, a wall clock,
   and `cost_cap_inr`.

### Which pattern for kell

**Agent in sandbox, keys outside.** It gives the user what they asked for — their
LangChain or Claude SDK agent runs as-is — while keeping kell's credential
boundary. The "sandbox as tool" pattern remains available for simple script
steps and is what `python` already is.

### Isolation tier

Start with the providers kell already has: Agent37 (gVisor optional) and Modal
(gVisor). Add a microVM tier only when a customer's agent installs packages at
runtime. Do not build a self-hosted Firecracker fleet before the demand is real.

---

## Component prompts

### E1 · Kernel execution audit (documentation, no code)

**Prompt:**

> Write `htn-kernel/docs/execution-surface.md` that states, for each executor, what
> it runs, where, with what limits, and what it cannot do. Use the verified table
> above as the skeleton. Include the HAL trait as it is, and say plainly that there
> is no `run_script` or `run_container` in it.
>
> Add a "what would break this" section: the kernel's refusal to be an RCE
> primitive, and what a new executor must preserve to keep that property.
>
> Exit criteria: every executor row has a file and line reference; a reader can
> tell from the doc whether their workload can run today.

### E2 · `sandbox` executor kind

**Prompt:**

> Add `Executor::Sandbox` to `crates/htn-core/src/parser.rs` (enum at line 316,
> names at line 349, `as_str` at line 374). The locator is an **allowlisted image
> id**, not a URL and not a command line. Resolve it against a host-configured
> image allowlist; an unknown id is a hard refusal, same as an unknown stdio server.
>
> Add `run_sandbox` to `PlatformHal` (`crates/htn-core/src/hal.rs:23`) and implement
> it in `NativeHal` (`crates/htn-runtime-native/src/native_hal.rs`). The kernel
> never spawns a container itself; it calls the job runner, exactly as `run_python`
> calls the script runner.
>
> Keep `MockHal` (`hal.rs:51`) working: add a scripted response for the new method
> so the existing engine tests still compile and pass.
>
> Exit criteria: parser test for the new kind, a refusal test for an unknown image,
> a native test that the request shape is what E3 expects, and `cargo test -p
> htn-core -p htn-runtime-native` green.

### E3 · Job runner contract v2

**Prompt:**

> Extend `backend/app/submissions/sandbox.py` (or a new `sandbox_jobs.py`) with a
> job API alongside `run_script`:
>
> - `POST /jobs` with `{image, entrypoint, files[], env{}, limits{}, egress{}, stdin}`
>   returns a `job_id`.
> - `GET /jobs/{id}/events` streams NDJSON: `step_started`, `tool_call`,
>   `tool_result`, `output`, `artifact`, `usage`, `error`, `done`.
> - `GET /jobs/{id}/artifacts/{path}` and `POST /jobs/{id}/cancel`.
> - `run_script` stays and becomes a thin wrapper that submits a `python` job.
>
> Requirements:
> - One sandbox per job; never reuse an instance across jobs.
> - Enforce `limits` in the provider call, not after the fact.
> - A cancelled job is terminated, not merely stopped from being read.
> - `usage` reports tokens, wall time, and estimated rupees; the kernel's escrow
>   needs a number it can settle.
> - The `X-HTN-Internal-Token` check stays. A private network is not authentication.
>
> Exit criteria: tests for the happy path, cancel, timeout, a limit breach, and
> artifact retrieval; plus a test that `run_script` still passes its existing
> suite unchanged.

### E4 · Egress proxy with credential injection

**Prompt:**

> Build the gateway that a sandboxed agent's outbound traffic must pass through.
>
> - The sandbox gets no default route except the gateway. Policy lives outside the
>   workload; an env-var proxy alone is a log, not a control.
> - `strict` mode: allow the hosts in `egress.allow` plus the platform's own model
>   endpoint. `open` and `block` modes as named exceptions, never defaults.
> - The gateway injects `Authorization` / `x-api-key` for allowlisted model hosts.
>   The sandbox holds a per-job opaque token, never the key.
> - Log every request with job id, host, status, and bytes. A denial is a 403 the
>   agent can read, not a hang.
> - Refuse raw-IP connections that do not match an allowlisted domain's resolution.
>
> Exit criteria: a test that a non-allowlisted host is refused from inside the
> sandbox; a test that the key never appears in the sandbox's environment or
> filesystem; a test that an allowlisted call succeeds and is logged with the job id.

**Search:** [An enforced egress allowlist](https://safeguard.sh/resources/blog/egress-allowlist-you-can-actually-enforce)
- why env-var proxies and host firewall rules fail for untrusted code.
[CreateOS egress governance](https://createos.sh/egress-governance) - eBPF outside
the VM; the policy does not live where the code runs.
[Tangle egress](https://docs.tangle.tools/sandbox/egress) - per-sandbox proxy beside
the sandbox, host firewall behind it, `strict`/`open`/`block` modes.

### E5 · Agent adapter step

**Prompt:**

> Ship two allowlisted runner images and one document shape:
>
> - `kell/agent-runner:claude-sdk` — Python 3.11+, the Claude Agent SDK, a one-shot
>   entrypoint that reads `TASK_PROMPT`, calls `query()` with `max_turns` from the
>   job limits, and prints each message as NDJSON.
> - `kell/agent-runner:langchain` — the same for `create_deep_agent` with a sandbox
>   backend that is *this* job's sandbox.
>
> Multi-tenant rules from the hosting guide, applied in the image:
> `settingSources: []`, `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, a per-job
> `CLAUDE_CONFIG_DIR`, and an explicit `cwd`. Without these, one tenant's `CLAUDE.md`
> leaks into another's session.
>
> The step declares `reads`/`writes` like any other step; the agent's internals are
> not modeled on the blackboard. Bound it with `max_turns`, the job timeout, and
> `cost_cap_inr`.
>
> Exit criteria: a fixture that runs a real 3-turn agent against a stub model
> endpoint, asserts the event stream, and asserts the run's cost is recorded.

**Search:** [Hosting the Agent SDK](https://code.claude.com/docs/en/agent-sdk/hosting)
- subprocess model, ephemeral/long-running/hybrid/multi-agent session patterns,
  1 GiB per agent starting point, and the multi-tenant isolation checklist.
[Securely deploying AI agents](https://code.claude.com/docs/en/agent-sdk/secure-deployment)
- credential management and the proxy pattern.
[LangChain sandboxes](https://docs.langchain.com/oss/python/deepagents/sandboxes)
- the two integration patterns and the `execute()`-only backend contract.

### E6 · Stream agent events into the run journal

**Prompt:**

> Wire E3's event stream into B1's `events.ndjson` and the room timeline.
>
> - Each `tool_call` / `tool_result` / `artifact` becomes one journal line with the
>   step coordinate and the job id.
> - The room shows the agent as one step with an expandable list of what it did.
>   Do not put 30 tool calls on the step rail.
> - A dropped client reconnects from the last `seq`; the stream is resumable.
> - Redaction applies: a tool result carrying a `PRIVATE` field is redacted for
>   viewers, same as the blackboard.
>
> Exit criteria: resume-after-disconnect test, a redaction test, and a test that the
> journal reconstructs the same tool-call list after a crash.

**Search:** [Mastra resumable streams](https://mastra.ai/docs/agents/resumable-streams)
- publish every chunk, keep a replay cache, reconnect from the last event.
[Farm.js durable agents](https://farmjs.dev/docs/integrations/agent) - a run that
pauses for approval, survives a restart, and resumes without repeating a side
effect.

### E7 · Isolation tier selection

**Prompt:**

> Decide and document the isolation tier per runner image, and enforce it in the
> job runner.
>
> - Default: the provider kell already has (Agent37, gVisor optional; Modal is
>   gVisor).
> - A `toolchain: fixed | changing` field on the image manifest selects gVisor or
>   microVM. An agent that installs packages at runtime is `changing`.
> - Record the tier in the run journal so an audit can answer "what isolated this
>   run".
> - Do not build a self-hosted Firecracker fleet until a customer needs one.
>
> Exit criteria: a test that a `changing` image is refused on a gVisor-only provider,
> and a journal assertion that the tier is recorded.

**Search:** [gVisor vs Firecracker (Fly.io)](https://fly.io/learn/firecracker-vs-gvisor/)
- separate guest kernel versus syscall interception, and which failures each defends
  against. [Vercel: gVisor vs microVMs](https://vercel.com/i/gvisor-vs-microvms) - the
  decision rule: fixed toolchain versus changing toolchain.
[Safeguard: gVisor vs Firecracker 2026](https://safeguard.sh/resources/blog/gvisor-vs-firecracker-2026)
- operational complexity, which is what actually decides this.

---

## Honest limits

- **An agent step is opaque to the blackboard.** The kernel can see one step's
  reads/writes; it cannot see the 30 tool calls inside. That is a real loss of
  auditability, and the journal is the mitigation, not a fix.
- **Cost metering is approximate.** `usage` comes from the provider, not from the
  model's own accounting. A cap enforced after the fact is a bill, not a limit;
  the proxy should refuse once the cap is crossed.
- **The kernel's no-RCE property is load-bearing.** Every new executor widens it.
  The allowlisted-image rule is what keeps the widening bounded; a locator that can
  name a command line would undo the whole design.
- **`run_python` is not deprecated by any of this.** It is the correct path for a
  single script and stays.
