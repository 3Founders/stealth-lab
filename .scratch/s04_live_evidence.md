# S04 — live evidence (2026-12-10)

What was run against something real, as opposed to the offline suites. Commands are reproducible; outputs are
trimmed to the lines that prove the point.

## Deployment

- `kell-mcp` (the API that mounts `/v1/tools`) was built from a clean worktree of `origin/main`
  (`railway up -p cb8bd85d-... -s kell-mcp -c`), deployment `d5019dfd` — SUCCESS.
- `kell-kernel` runs `HTN_TOOL_GATEWAY=http://kell-mcp.railway.internal:8080` (private network; the credential
  never leaves it) with the same `HTN_INTERNAL_TOKEN` as `kell-mcp`:
  `eebe4096…9d037` on both sides (compared via `railway variables`).
- Deployment `89fa1133` (the volume-upgrade fix) is healthy: `htn-server listening on http://0.0.0.0:8080`.
- Deployment `a353e4a6` prints the bridge's state at startup, which is the check the earlier builds could not make:

  ```
  htn-server listening on http://0.0.0.0:8080
    tool bridge       configured (HTN_TOOL_GATEWAY) — a tool:// step is run by the product's bridge
  ```
- Before the mount fix, `/v1/tools/discover` answered **404** on `https://mcp.kell.org.in` — the routes were in the
  image but not on the mounted REST surface. After: **401 authentication required**, which is the route existing and
  refusing an anonymous caller.

### The outage this deployment exposed

The first kernel deploy of the slice crash-looped:

```
the server starts: Database(SqliteError { code: 1, message: "no such column: room_id" })
```

S05 had put `CREATE UNIQUE INDEX … ON registry_settlements (room_id)` in the schema script, which runs before the
`ALTER TABLE` that adds the column. On the production volume the index statement failed, `Db::open` returned the
error, and `Server::start` panicked on every restart. `362cc86f` moves every index after its column migration and
adds `tests/sqlite_upgrade.rs`, which builds a pre-upgrade volume and opens it — the test reproduces the production
error on the old code.


## The bridge, live

```
POST https://mcp.kell.org.in/v1/internal/tools/00000000-0000-0000-0000-0000000000ff/call
  x-htn-internal-token: <HTN_INTERNAL_TOKEN>
-> 404 {"detail":{"code":"TOOL_NOT_FOUND","message":"no such tool"}}

same request, no token
-> 401 {"detail":{"code":"TOOL_BRIDGE_UNAUTHORIZED","message":"a valid internal token is required"}}
```

## Exit tests 8 and 9 (real Postgres, real kernel)

`HTN_TEST_DATABASE_URL=postgresql://…/s04_scratch cargo test -p htn-server --test pg_rooms -- --ignored`

```
test a_credential_pause_that_expires_fails_the_run_and_releases_its_lease ... ok
test a_human_pause_is_not_swept_by_the_credential_ttl ... ok
test a_room_lives_in_way_runs ... ok
test a_stale_worker_writes_nothing ... ok
test a_step_suspended_a_second_time_gets_the_new_token_and_can_be_answered_again ... ok
test an_answer_survives_a_restart ... ok
test two_workers_never_claim_the_same_room ... ok
test result: ok. 7 passed; 0 failed
```

Exit 9 asserts: a `cred:reg-1:send_email` callback past its TTL makes the next `claim_due` fail the run with
`last_error = TOOL_CREDENTIAL_MISSING`, `lease_owner = NULL`, and the room is not claimable.

Exit 8 is `crates/htn-server/tests/tool_bridge_e2e.rs` (SQLite + a real HTTP stub bridge, runs in the normal
suite):

```
test a_refused_tool_call_parks_the_room_and_the_credential_answer_resumes_it ... ok
```

It asserts: the first bridge call returns `403 TOOL_CREDENTIAL_MISSING`; the room is `SUSPENDED` with
`callback_id = cred:reg-1:send_email`; posting that callback (exactly what `_wake_paused_runs` posts) returns 200;
the room reaches `VERIFIED` with `outputs_json = {"sent": true}`; the bridge was called twice, both with the shared
token and a `tool://` handle.

Three defects this found, each fixed in `f4350722`:

1. `Executor::infer` had no `tool://` arm, so the step fell through to `Http` and the kernel POSTed to
   `tool://reg-1/send_email`.
2. `room_worker` applied the credential answer with `resume_human`, writing the empty payload as the step's output —
   the run verified with `null` and the tool was never called again. `Engine::resume_tool` re-queues the step.
3. The expiry sweep compared `status = 'SUSPENDED'` (stored lowercase) and wrote `error` where `load` reads
   `last_error`, so it matched nothing.

## Exit test 7 (S02, ten SSE clients)

`cargo test -p htn-server --test sse_clients_e2e` — 1 passed. Ten clients take the snapshot and disconnect, ten
resume with `Last-Event-ID` while the room is parked, the run finishes, and every resumed client sees the terminal
revision once, strictly after its cursor, with all ten sequences identical.

It found an S02 bug: a reconnect between two events was answered with a snapshot at the revision the client already
had, because `room_events` judged the cursor from the ring alone. Fixed in `8ff5694d` (the document is the
authority on "nothing has happened since").

## Public wholesale tool (zero buyer keys)

`pytest tests/test_tools_bridge_offline.py` — 9 passed, including `a_public_tool_runs_on_the_publishers_credential_with_zero_buyer_keys`:
caller `buyer-1`, no vault row of their own, the bridge reads `publisher-1`'s sealed credential.

## Not run here

- A real OAuth round trip against a live authorization server (no test MCP server with RFC 9728 metadata is
  deployed). The discovery/PKCE/exchange path is covered offline, and `403 insufficient_scope` is asserted at the
  bridge and at the room (`TOOL_INSUFFICIENT_SCOPE` → `oauth: true`).
- A production Way that calls a real third-party tool end to end (needs a publisher account and a tool that
  cooperates).
