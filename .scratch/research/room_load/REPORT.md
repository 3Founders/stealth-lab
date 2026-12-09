# Why opening a room is slow, and what to do about it

**Last edited:** 2026-12-10

Measured on 2026-12-10 against the live database and the live origin
(`https://mcp.kell.org.in`). Research: Exa (2 rounds, 12 queries), Parallel (4 sweeps,
20 queries), arXiv (2 rounds, 18 queries), OpenAlex (2 rounds, 18 queries). Raw results
sit beside this file.

---

## 0. The short answer

Opening a room is not slow because one query is slow. It is slow because the page
makes **one database round trip per room you own, then six more requests for the room
you opened, one of which crosses a second network hop to the Rust kernel.** Every one
of those round trips is serialized, and the whole sequence is re-run every 5–15 seconds
in the background, and again on every event the room stream delivers.

The measured numbers below put `list_rooms` at **7.7 s for 13 rooms**, against
**0.78 s** for the same answer as a single query. That is the single biggest item and
it is a textbook N+1.

---

## 1. What I measured

### 1.1 The database is transport-bound, not query-bound

```
EXPLAIN (ANALYZE) SELECT 1          wall 506.5 ms   plan 0.018 ms   exec 0.019 ms
EXPLAIN (ANALYZE) SELECT count(*)   wall 507.0 ms   plan 0.452 ms   exec 0.108 ms
```

The database spends **19 microseconds** on the work and **506 milliseconds** getting
there. `current_database()` answers `neondb` and `inet_server_addr()` answers
`169.254.254.254`, so the `DATABASE_URL` in `backend/.env` is reaching Neon through a
local proxy, not the hostname it names. **The absolute numbers in this section are
therefore inflated by this machine's path to the database.** What survives the proxy
is the thing that matters: the number of round trips. Production multiplies that count
by whatever its own RTT is.

### 1.2 The room-open path, measured

| Step | Wall clock | Round trips |
|---|---|---|
| `GET /v1/rooms` — `list_rooms`, 13 rooms | **7 735 ms / 7 222 ms** | **1 + 13** |
| the same answer as one query (LATERAL) | **775 ms** | **1** |
| `GET /v1/rooms/{id}/run` — `readiness`, cold | 2 285 ms | 3 |
| `readiness`, warm | 780 ms | 2–3 |
| the same facts as one query | 1 796 ms | 1 |
| `GET /v1/goals/runs/{id}` | 823 / 561 ms | 1–2 |
| `GET /v1/goals/submissions/{id}/steps/cost` | 780 / 514 ms | 1 |
| membership check (`_room_for_caller`) | 772 ms | 1 |
| one events page (200 rows) | 772 ms | 1 |

`readiness` is 2–3 round trips because it is
`asyncio.gather(inputs_needed, _live_run, _price_of)` followed by
`_standing(...)` — and for a **priced** Way `_standing` calls
`procedure_billing.purchase_status`, which is a third.

### 1.3 What the browser actually does on room open

From `components/chat/WayRunPanel.tsx::load()` — these are `await`ed one after another:

1. `GET /v1/rooms/{id}/run` → `readiness`
2. `GET /v1/goals/runs/{run_id}` → the run view
3. `GET /v1/rooms/{id}/canvas/document` → gateway → **kernel**
4. `GET /v1/goals/submissions/{id}/steps/cost` (fire-and-forget)

and in `components/chat/RoomView.tsx`:

5. `GET /v1/rooms` (the N+1 above)
6. `GET /v1/rooms/{id}/events?after=…`
7. `GET /v1/rooms/{id}/members` — which is itself 1 + 1 + 1 + **one per person**
   (`list_members` calls `owner_label(pool, sub)` inside a loop)

Request 3 costs **three** database round trips (one membership check in
`room_canvas.py`, then `PgRooms::load` and `role_for` in the kernel) plus an HTTP hop
from the backend to the kernel. `GET /v1/rooms/{id}/canvas` — the rendered
`workspace.html` — costs the same again, but only when the Workspace tab is opened, so
it is not part of the open path.

### 1.4 It never stops

`lib/chat/sync.ts`:

- `loop()` runs `pass()` every **5 s** (15 s when the stream is connected), and
  `pass()` starts with `await this.d.api.rooms()` — the 14-round-trip query.
- `pass()` calls `api.rooms()` **again** whenever the outbox flushed anything.
- `kick()` is called by the room's own live stream on every frame, and a kick runs a
  whole pass.
- `liveLoop()` reconnects the stream roughly every 50 s, and the `/stream` endpoint
  ends by design.

So the 7.7 s N+1 is not a one-time page-load cost; it is the steady state of the app.
And because `syncNow()` chains on `this.running`, a pass that takes longer than the
interval means the loop is permanently saturated — every room switch waits behind it.

Meanwhile `WayRunPanel` reloads **all four requests** on every stream event, throttled
to four times a second, *on top of* the 3 s poll it keeps as a fallback.

---

## 2. The causes, ranked

1. **`list_rooms` is an N+1.** `backend/app/services/rooms.py:179` fetches the rooms,
   then runs one "last message" query per room in a `for` loop
   (`rooms.py:191`). 13 rooms → 14 sequential round trips. This is the largest single
   cost and the easiest to fix.
2. **Room open is six serial requests instead of one.** Each has its own auth check,
   its own pool checkout and its own round trip. Nothing on the page needs the previous
   answer before it can be asked for.
3. **One of those requests goes through the kernel.**
   `GET /v1/rooms/{id}/canvas/document` is a pure read of `way_runs`, the same table the
   backend already has a pool to. It pays a gateway query + two kernel queries + an HTTP
   hop, and the gateway does not cache the result even though the document carries a
   `current_revision` that says whether it changed. `GET /v1/rooms/{id}/canvas` pays the
   same price when the Workspace tab is opened.
4. **`list_members` is an N+1 too.** `rooms.py:248` calls `owner_label` per member.
5. **`_kernel_call` builds a new `httpx.AsyncClient` per request**
   (`room_canvas.py:108`), so every kernel call is a fresh TCP + TLS handshake rather
   than a pooled connection.
6. **The client refetches everything on every event.** The stream already carries the
   event; the panel throws it away and re-requests four endpoints. `lib/sse.ts` and
   `WayRunPanel.tsx:549` are where that decision lives.
7. **Region distance.** If the API and the database are not in the same region, every
   round trip above is 100–250 ms instead of 1–5 ms. This multiplies all six items
   above and is worth confirming from the deployment, not from this machine.

---

## 3. The fix, ranked by measured win

### 3.1 One query for the room list (7.7 s → 0.78 s, measured)

Replace the loop in `rooms.py:191` with a `LEFT JOIN LATERAL`:

```sql
SELECT r.*, m.role AS my_role, COALESCE(rd.last_read_seq, 0) AS last_read_seq,
       (SELECT count(*) FROM room_events e
         WHERE e.room_id = r.id AND e.seq > COALESCE(rd.last_read_seq, 0)
           AND e.sender_sub <> $1 AND e.kind IN ('msg','system')) AS unread,
       (SELECT count(*) FROM room_members mm
         WHERE mm.room_id = r.id AND mm.removed_at IS NULL) AS members,
       last.sender_handle, last.sender_kind, last.preview, last.created_at AS last_at
  FROM rooms r
  JOIN room_members m ON m.room_id = r.id AND m.member_sub = $1 AND m.removed_at IS NULL
  LEFT JOIN room_reads rd ON rd.room_id = r.id AND rd.member_sub = $1
  LEFT JOIN LATERAL (
       SELECT sender_handle, sender_kind, left(body,140) AS preview, created_at
         FROM room_events e2
        WHERE e2.room_id = r.id AND e2.kind = 'msg'
        ORDER BY e2.seq DESC LIMIT 1) last ON TRUE
 WHERE r.deleted_at IS NULL
 ORDER BY r.created_at
```

`UNIQUE (room_id, seq)` on `room_events` already indexes the lateral, so this is
index-only work. `_room_json` keeps its shape; `last` is rebuilt from the four
`last_*` columns. **Verified against the live database: the loop and this query return
identical `last` tuples for all 13 rooms of the busiest member (0 mismatches), and the
query takes 775 ms where the loop takes 7.7 s.** The same pattern removes the
`owner_label` loop in `list_members` (one `ANY($1::text[])` query over the member subs).

**Landed 2026-12-10.** `rm.list_rooms` against the live database now measures
**507–761 ms** (was 7 222–7 735 ms), and `list_members` makes a constant three queries
regardless of member count. Pinned by `backend/tests/test_room_list_offline.py`
(7 tests: one query, the mapping, the no-message case, and a constant query count for
1 vs 6 members).

### 3.2 One bootstrap request for the room (six requests → one)

Add `GET /v1/rooms/{id}/open` returning readiness, the run view, the step costs, the
members and the document revision in one payload, computed from **one** `gather` of
parallel queries. `readiness` alone can drop from three waves to one:

```sql
SELECT
  (SELECT json_agg(json_build_object('step', s.step_order, 'title', s.title, 'inputs', s.inputs)
                   ORDER BY s.step_order)
     FROM goal_submission_steps s WHERE s.submission_id = $2::uuid) AS needed,
  (SELECT row_to_json(w) FROM (
      SELECT id::text AS id, status, next_step, owner_id, waiting, error, step_records,
             retries, continues, addition_seq, plan, outputs, step_inputs, current_revision
        FROM way_runs WHERE room_id = $1::uuid ORDER BY started_at DESC LIMIT 1) w) AS live,
  (SELECT row_to_json(p) FROM (
      SELECT g.parent_procedure_id::text AS parent, pr.price_paise AS price
        FROM goal_submissions g
        LEFT JOIN procedures pr ON pr.id = g.parent_procedure_id AND pr.t_invalid IS NULL
       WHERE g.id = $2::uuid) p) AS price
```

`purchase_status` becomes one more subquery (`EXISTS` over
`procedure_purchases`), not a second wave. This is the same argument the file already
makes in its own comments — `rooms.py` and `room_runs.py` both say "the database is in
another region, so every query pays the full latency" — applied to the rest of the
path.

### 3.3 Stop paying the kernel hop for a document that did not change

The document is not a stored blob: the kernel builds it with `board_for(&row)` from
`way_runs` (`procedure_text`, `inputs_json`, `outputs_json`, `current_revision`). The
gateway has a pool to that same table, so it can read `current_revision` in **one**
query — but it cannot rebuild the document without porting `board_for`. Three honest
options, cheapest first:

1. **Cache in the gateway, keyed by `(run_id, current_revision)`.** Read the revision
   (one cheap query), and only call the kernel when it changed. During a run the
   revision moves a few times a minute, not four times a second, so the 4/s reload storm
   collapses to one kernel call per real change.
2. **Have the kernel return the revision with the document** and answer `304` on a
   matching `If-None-Match`, so an unchanged poll costs no body.
3. **Move `board_for`'s serialization into a SQL view or function** over the same
   columns, and let the gateway read the document directly. Only worth it if the
   document shape stops changing.

The same applies to `workspace.html`: it is already fetched only when the Workspace tab
is opened, so the change there is to keep the pane mounted (so switching back does not
re-fetch) rather than to make it lazy.

### 3.4 Stop the client from re-fetching the world

- On a stream event, **apply the event** (`revision_updated`, step state) instead of
  calling `load()`. Refetch only on reconnect, which is what the source below calls
  the correct rule: "a real-time channel is an optimisation on top of a correct fetch:
  on reconnect you refetch, because events may have been missed."
- When the stream is connected, drop the 3 s poll to 15–30 s. The poll exists as the
  fallback for a stream that gave up; it does not need to run at the same time.
- Give `/v1/rooms` an `ETag` from the newest `last_seq` and answer `304`. A sync pass
  that changes nothing then costs zero rows, and `stale-while-revalidate` semantics
  become available at the CDN later.

### 3.5 Reuse the HTTP client

`room_canvas.py:108` should use one module-level `httpx.AsyncClient` (created in the
app lifespan, closed on shutdown) with `limits=httpx.Limits(max_keepalive_connections=20)`.
A per-request client pays a TCP + TLS handshake for every kernel call — and the
handshake is usually more expensive than the request.

### 3.6 Collapse duplicate work under load

The room list and readiness are read by the poll, the stream-triggered reload and every
open tab. Wrapping them in a single-flight (`asyncio` task keyed by `(subject,)` and
`(room_id,)`, 1–2 s TTL) means N concurrent readers cost one query, not N. This is the
Go `singleflight` pattern; the same idea is what stops a cache miss from stampeding the
database.

### 3.7 Put the database next to the app

Nothing in this list beats moving the two into the same region. One round trip at
250 ms × 14 for the room list is 3.5 s before any code changes. Confirm the Railway
region against the database region before optimising anything else; if they differ,
that is a configuration change worth more than every item above combined.

---

## 4. What the research says

### 4.1 Waterfalls are the known failure mode, and the fix is to start every request up front

- Vercel Academy, *Data Fetching Without Waterfalls*: "Identify sequential awaits.
  Refactor to `Promise.all()` or equivalent concurrency. Handle errors gracefully with
  `Promise.allSettled()`." — <https://vercel.com/academy/nextjs-foundations/data-fetching-without-waterfalls>
- A measured case study: "The first fix is the smallest one, and it is a single line
  change: start every promise up front, then await them together … This alone moved our
  TTFB from 1.6 s to 640 ms." It also warns: "Four parallel queries per request,
  multiplied by 30 concurrent users, is 120 connections. With a default pool of 10 you
  just moved the queue from your code into the driver." —
  <https://dpopstudio.co/blog/fix-nextjs-dashboard-request-waterfalls-suspense-streaming-promise-all>
- Sentry, *Fetch Waterfall in React*: moving fetching to the server does not fix it —
  "If you are `await`-ing each fetch request individually, you'll still cause a fetch
  waterfall, but this time on the server-side. This way the TTFB web vital also
  suffers." — <https://blog.sentry.io/fetch-waterfall-in-react/>
- TanStack Query, *Performance & Request Waterfalls* — the same rule for a
  client-rendered app: <https://tanstack.com/query/latest/docs/framework/react/guides/request-waterfalls>

This is exactly `WayRunPanel::load()`: four independent reads, `await`ed in sequence.

### 4.2 One request beats many, even when they are parallel

- Remix's *Single Fetch*: "Remix will make a single HTTP call to your server on
  client-side transitions, instead of multiple HTTP calls in parallel (one per loader)."
  — <https://v2.remix.run/docs/guides/single-fetch/>
- The BFF pattern, from AWS: one backend per user experience, so the page's data is
  assembled once, server-side — <https://aws.amazon.com/blogs/mobile/backends-for-frontends-pattern/>
- "Improving Performance by Reducing API Data Size": splitting and tailoring endpoints
  took a page from seconds to ~900 ms —
  <https://mwolson.org/blog/2025-11-28-performance-reducing-api-data-size>
- Evert Pot, measured HTTP/1.1 vs HTTP/2 vs push for REST: combining entities into one
  response is where the real saving is —
  <https://evertpot.com/h2-parallelism/>

### 4.3 N+1 is the named pattern, and the named fix

- Neon, *How to Minimise the Impact of Database Latency*: "chaining `select_related`
  onto `order_by` … will resolve the problem by issuing a single query (and therefore a
  single round-trip)." It also covers batching by hand when there is no ORM —
  <https://neon.com/blog/how-to-minimise-the-impact-of-database-latency>
- Alex Mayhew, *Database Query Optimization for Scale: From N+1 to Optimal* —
  <https://alexmayhew.dev/blog/database-query-optimization>
- DataLoader is the same idea with a request-scoped batch —
  <https://github.com/graphql/dataloader/> and
  <https://www.graphql-js.org/docs/n1-dataloader/>
- *The Screen That Made Forty Requests to Render Once* — the exact shape found here —
  <https://debugly.dev/forty-requests-one-screen/>
- *The Comb: N+1 as a Visible Shape* — reading the N+1 out of a trace —
  <https://www.engineer-atlas.dev/perf/learn/n-plus-one-traces>
- A controlled measurement of the same defect: *Quantifying the N+1 Query Problem in
  GraphQL: A Controlled Evaluation of Naive Resolvers and Join Monster SQL
  Compilation* (2026) — <https://doi.org/10.5281/zenodo.22540746>
- *Query Analyzer: Framework-Agnostic, Confidence-Based N+1 Detection for the JVM*
  (2026) — useful because it names the false-positive boundary: repeated queries from
  "legitimate patterns such as pagination and polling" are not N+1. The room list is a
  true positive: one query per room, keyed by room id, on every call.
  <https://doi.org/10.1145/3837729.3840484>

### 4.4 The stream should update the view, not trigger a refetch

- *Real-time updates end to end*: "An incoming event should update or invalidate the
  client's query cache, rather than going into a separate store, so the screen has one
  source of truth for server data … A real-time channel is an optimisation on top of a
  correct fetch: on reconnect you refetch, because events may have been missed while
  disconnected." — <https://upshard.com/roadmaps/full-stack/real-time-updates-end-to-end>
- *Using SSE with TanStack Query*: SSE delivers an invalidation, the query cache does
  the rest —
  <https://www.server-sent-events.com/frontend-consumption-client-patterns/react-eventsource-hooks/using-sse-with-tanstack-query/>
- *Reconciling Optimistic Updates with SSE Events* —
  <https://www.server-sent-events.com/frontend-consumption-client-patterns/state-management-integration/reconciling-optimistic-updates-with-sse-events/>
- *Design Judgment for a Real-Time UI: Choosing WebSocket / SSE / Optimistic Update +
  Invalidation Correctly* —
  <https://tomodahinata.com/en/blog/websocket-sse-realtime-architecture-decision-guide>
- A snapshot-plus-replay protocol note that matches `slice02spec.md` §3.2 exactly:
  "A naive client performs `GET /snapshot`, then opens a stream. An event committed
  between those operations is lost … Snapshot-at-position: the snapshot response
  includes position `p`; subscribe with `after=p`." —
  <https://github.com/babushkai/system-design-patterns/blob/main/07-real-time/01-polling.md>

### 4.5 Conditional requests and `stale-while-revalidate`

- Varnish, *Conditional requests*: "An HTTP 304 response doesn't require a body to be
  sent, as it implies that whatever the client has stored in cache is the most recent
  version." — <https://docs.varnish-software.com/book/http/conditional-requests>
- Vercel, *Use `stale-while-revalidate` and cache invalidation*: "Adding `s-maxage` and
  `stale-while-revalidate` lets the CDN serve fast cached copies while refreshing them
  in the background, and cache tags let you refresh specific responses on demand." —
  <https://vercel.com/kb/guide/swr-cdn-cache-invalidation>
- Cloudflare, *Revalidation* — <https://developers.cloudflare.com/cache/concepts/revalidation/>

### 4.6 Single flight, and pool sizing as queueing

- *Go Singleflight Melts in Your Code, Not in Your DB*: "when you've got multiple
  requests that are hitting the database at the same time asking for the same data, the
  default behavior is that each of those requests would go to the database individually
  to get the same information" — and singleflight collapses them into one call —
  <https://victoriametrics.com/blog/go-singleflight/>
- *Connection Pool Sizing with Little's Law*: pool size is `throughput × latency`, not
  a number copied from a blog; an oversized pool "consum[es] database resources for
  connections that sit idle" while an undersized one queues —
  <https://www.michal-drozd.com/en/blog/connection-pool-littles-law/>
- HikariCP's own wiki, *About Pool Sizing* —
  <https://github.com/brettwooldridge/HikariCP/wiki/About-Pool-Sizing>
- *Connection pool sizing is a queueing theory problem, not a tuning knob* —
  <https://ankit-rana.com/logs/41-connection-pool-sizing-queueing-theory/>

### 4.7 SSE over HTTP/2 removes the six-connection ceiling

- *Is there still a practical 6 connection limit when using Server Sent Events with
  HTTP2?* — with HTTP/2 the per-origin connection limit stops applying because streams
  are multiplexed over one connection —
  <https://stackoverflow.com/questions/59163596/is-there-still-a-practical-6-connection-limit-when-using-server-sent-events-with>
- A measured comparison of WebSocket / SSE / streaming fetch over HTTP/2 found the three
  indistinguishable on latency, and named the real cost of long polling as the round trip
  between a response and the next request —
  <https://codezup.com/websocket-vs-http2-real-time-applications>
- arXiv, *A study of HTTP/2's Server Push Performance Potential* (2022) —
  <https://arxiv.org/abs/2207.05885>

Practical consequence: the app opens one room stream plus a sync stream; on HTTP/1.1
that is two of the six browser connections per origin. Confirming HTTP/2 on
`mcp.kell.org.in` is cheap insurance before adding more streams.

### 4.8 Incremental maintenance, if the read model ever needs to be a table

arXiv has the canonical work if the aggregate queries ever get too slow to run live:

- **DBSP: Automatic Incremental View Maintenance for Rich Query Languages** (2022) —
  <https://arxiv.org/abs/2203.16684>
- **F-IVM: Analytics over Relational Databases under Updates** (2023) —
  <https://arxiv.org/abs/2303.08583>
- **LINVIEW: Incremental View Maintenance for Complex Analytical Queries** (2014) —
  <https://arxiv.org/abs/1403.6968>
- **Materialized View Selection and Maintenance Using Multi-Query Optimization** (2000) —
  <https://arxiv.org/cs/0003006>
- *Recent Increments in Incremental View Maintenance* (PODS 2024) — the survey, with
  the fine-grained-complexity view of what is cheap to maintain —
  <https://doi.org/10.1145/3635138.3654763>
- Azure Architecture Center, *Materialized View pattern* —
  <https://learn.microsoft.com/en-us/azure/architecture/patterns/materialized-view>
- CQRS read models for an operations dashboard —
  <https://www.iubaidrehman.com/writing/architecting-for-scale>
- Mert Özen, *A Separate Read Model: Materialized Views, Synchronization, and Living
  with Eventual Consistency* —
  <https://www.mertozen.com/en/blog/ayri-read-model-materialized-view-eventual-consistency>

None of this is needed for a 13-row room list. It is the right tool only if the room
list grows past what one indexed query can answer.

### 4.9 The same problem, one level up

If the run's steps are slow for a different reason — the kernel waiting on models —
the agent-workflow literature is the place to look, and it converges on the same
principle (do not serialize what can overlap):

- **Skim: Speculative Execution for Fast and Efficient Web Agents** (2026) —
  <https://arxiv.org/abs/2605.16565>
- **Speculative Actions: A Lossless Framework for Faster Agentic Systems** (2025) —
  <https://arxiv.org/abs/2510.04371>
- **Toward Reliable Design of LLM-Enabled Agentic Workflows: Optimizing
  Latency-Reliability-Cost Tradeoffs** (2026) — <https://arxiv.org/abs/2605.23929>
- **Sherlock: Reliable and Efficient Agentic Workflow Execution** (2025) —
  <https://arxiv.org/abs/2511.00330>
- **What Limits Agentic Systems Efficiency?** (2025) — <https://arxiv.org/abs/2510.16276>

---

## 5. Two non-performance bugs found while measuring

1. **`GET /v1/rooms/{room_id}/run` has no membership check.**
   `backend/app/mcp_server/room_routes.py:186` selects the room by id alone:

   ```sql
   SELECT way_submission_id::text AS way FROM rooms WHERE id = $1::uuid AND deleted_at IS NULL
   ```

   Every other room route resolves the caller through `_room_for_caller` (which joins
   `room_members`) or `rooms._member_room`. This one returns the run's plan, step
   records, inputs, outputs and price to any signed-in subject who knows or guesses a
   room id. `rm` is imported in the same file, so `rm._member_room(pool, subject, rid)`
   is a one-line fix.

2. **`WorkspaceInspector` re-fetches the whole `workspace.html` on every tab switch.**
   It is conditionally rendered (`WayRunPanel.tsx:954`), so `pane` going to `guided`
   and back unmounts it and its `useEffect` (`WayRunPanel.tsx:190`) requests the kernel
   again. Minor next to the N+1, but it is the same "re-fetch what did not change"
   habit.

---

## 6. Acceptance numbers for the slice

Measure with the same harness (`measure.py` beside this file), on production, before
and after:

| Metric | Today | Target |
|---|---|---|
| Round trips for `GET /v1/rooms`, 13 rooms | **1** (was 14) | **1** |
| Wall clock for `GET /v1/rooms`, 13 rooms | **0.51–0.76 s** (was 7.2–7.7 s) | **≤ 1 round trip** |
| Requests on room open | 7 | **1** |
| Database round trips on room open | ~12 | **≤ 3** |
| Kernel hops on room open | 1 | **0** (reads) |
| Requests per stream event | 4 | **0** (apply the event) |
| Background passes per minute | 12 (every 5 s) | **4** (every 15 s) |
| p95 room open, production | measure | **≤ 500 ms** |
