# Slice S04 - Self-serve tools, the credential vault, and inline consent

> Source: `docs/agents.md` §3 (Wave B). Deepened with Exa + Parallel research on third-party MCP
> registration, SSRF corpora, tool pinning, destination-bound secrets, and MCP OAuth 2.1.
>
> **Path note.** `docs/agents.md` names `gateway.py` and `store.py`; neither exists. The gateway is
> three new modules - `tool_registry.py`, `tool_credentials.py`, `tool_oauth.py` - plus
> `api/tools.py` and `api/internal_tools.py`. `tool_credentials` is the one table name the guide and
> this spec agree on.

## 1. Goal

A person registers a tool kell does not ship with - a remote MCP server or a plain HTTPS endpoint -
and a Way calls it from inside the Rust kernel. When the tool needs a credential the person has not
given yet, **the run pauses and asks in the room**, and resumes when they answer.

1. A URL the person typed is fetched only after the same SSRF check runs in **both** Python and
   Rust, against **one shared file of attack vectors**.
2. A credential is bound to **one host**. It is never attached to a redirect, a sibling host, or a
   second tool.
3. The tool list a Way was approved with is **pinned by hash**. A server that adds or changes a tool
   after approval is refused until the owner re-approves.
4. A missing credential is a **pause with an inline consent row**, not a failed run.
5. The proxy **fails closed**: an unclassified destination, an unresolvable name, or a failed
   manifest check is a refusal, never a best-effort attempt.

## 2. Non-Goals

- Do **not** build a tool marketplace or a public directory of community tools. Per-owner
  registration only.
- Do **not** add stdio servers reachable over the network. `register_stdio` stays local-only.
- Do **not** change `way_pricing`. Tool spend is metered, not priced, in this slice.
- Do **not** touch model routing (S03) or the SSE transport (S02). The inline row reuses S02's
  stream and S01's durable callback; it does not build either.

## 3. Locked Boundary Contracts

### 3.1 Migration `backend/db/252_tool_registrations_and_credentials.sql` (idempotent)

```sql
CREATE TABLE IF NOT EXISTS tool_registrations (
    id                uuid PRIMARY KEY,
    owner_id          text NOT NULL,
    label             text NOT NULL,
    kind              text NOT NULL CHECK (kind IN ('remote_mcp', 'https')),
    url               text NOT NULL,
    manifest_sha256   text NOT NULL,           -- the manifest the owner approved
    approved_at       timestamptz,
    disabled_at       timestamptz,
    created_at        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (owner_id, url)
);

CREATE TABLE IF NOT EXISTS tool_manifest_pins (
    registration_id   uuid NOT NULL REFERENCES tool_registrations (id) ON DELETE CASCADE,
    tool_name         text NOT NULL,
    -- sha256 over the complete definition: name, description, inputSchema, outputSchema, annotations.
    definition_sha256 text NOT NULL,
    pinned_at         timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (registration_id, tool_name)
);

CREATE TABLE IF NOT EXISTS tool_credentials (
    id                uuid PRIMARY KEY,
    owner_id          text NOT NULL,
    registration_id   uuid REFERENCES tool_registrations (id) ON DELETE CASCADE,
    -- The secret goes to this host and no other. Not a provider, not a URL prefix: a host.
    destination_host  text NOT NULL,
    kind              text NOT NULL DEFAULT 'header'
                      CHECK (kind IN ('header', 'oauth')),
    header_name       text NOT NULL DEFAULT 'Authorization',
    header_prefix     text NOT NULL DEFAULT 'Bearer ',
    ciphertext        bytea NOT NULL,          -- secret_box; plaintext never stored
    refresh_ciphertext bytea,                  -- OAuth refresh token, same sealing
    scope             text NOT NULL DEFAULT '',-- the granted OAuth scopes, space-separated
    resource          text NOT NULL DEFAULT '',-- RFC 8707 resource the token is bound to
    token_expires_at  timestamptz,
    key_hint          text NOT NULL DEFAULT '',-- last 4 chars, for recognition only
    created_at        timestamptz NOT NULL DEFAULT now(),
    revoked_at        timestamptz,
    UNIQUE (owner_id, registration_id, destination_host)
);

-- One row per call, refused or not. The kernel's calls are not org-governed, so they cannot use
-- provider_call_ledger (its organization_id is NOT NULL).
CREATE TABLE IF NOT EXISTS tool_calls (
    id            bigserial PRIMARY KEY,
    run_id        uuid,
    step_coord    text,
    registration  uuid,
    tool_name     text NOT NULL,
    outcome       text NOT NULL CHECK (outcome IN ('ok', 'refused', 'failed')),
    code          text NOT NULL DEFAULT '',    -- TOOL_UNREACHABLE | TOOL_DEFINITION_CHANGED | ...
    latency_ms    integer,
    cost_usd      numeric(12, 6),
    at            timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_tool_calls_run ON tool_calls (run_id, at);
```

`destination_host` is the point of the table. `org_keys` keys a credential by
`credential_ref(org_id, connection_id)`; this is the same idea one level narrower, so a leaked
credential cannot be replayed against a host the owner never named.

### 3.2 One SSRF corpus, two implementations

New file: `backend/tests/fixtures/ssrf_vectors.json`, read by Python **and** Rust.

```json
[
  {"url": "http://169.254.169.254/latest/meta-data/", "why": "cloud metadata"},
  {"url": "http://[::ffff:169.254.169.254]/",        "why": "IPv4-mapped IPv6"},
  {"url": "http://0x7f000001/",                      "why": "hex-encoded loopback"},
  {"url": "http://2130706433/",                      "why": "decimal-encoded loopback"},
  {"url": "http://0177.0.0.1/",                      "why": "octal-encoded loopback"},
  {"url": "http://localtest.me/",                    "why": "public name resolving to loopback"},
  {"url": "http://metadata.google.internal/",        "why": "GCP metadata name"},
  {"url": "http://10.0.0.1/",                        "why": "private IPv4"},
  {"url": "http://[fc00::1]/",                       "why": "unique-local IPv6"},
  {"url": "file:///etc/passwd",                      "why": "scheme not https"}
]
```

- `backend/tests/test_url_guard_vectors.py` asserts every vector is refused by
  `app/providers/url_guard.py::check_endpoint` and `validate_url_shape`.
- `htn-kernel/crates/htn-runtime-native/tests/ssrf_vectors.rs` loads the **same JSON** via
  `include_str!` and asserts the Rust guard refuses every one.
- A vector added to the file is a failing test in both languages until both are fixed. The guards
  may not drift.

### 3.3 Tool pinning at approval

```
POST /v1/tools/registrations              -> fetch the manifest, hash it, status = unapproved
POST /v1/tools/registrations/{id}/approve -> freeze manifest_sha256 + one pin row per tool
```

A call is permitted only when all of these hold:

- `registration.disabled_at IS NULL`;
- `registration.approved_at IS NOT NULL`;
- the tool name is in `tool_manifest_pins` for that registration;
- the definition hash fetched **now** equals the pin.

A changed definition is `TOOL_DEFINITION_CHANGED` (409), not a warning. OWASP is explicit that the
hash must cover `inputSchema`, `outputSchema`, and `annotations` - a flipped `readOnlyHint` or
`destructiveHint` changes what the model believes it may do, so hashing only the description is not
pinning.

### 3.4 OAuth 2.1 for a remote MCP server

MCP's own authorization is OAuth 2.1, and the discovery is the part worth locking:

```
1. unauthenticated call        -> 401, WWW-Authenticate: Bearer resource_metadata="<PRM URL>", scope="..."
2. GET <PRM URL>               -> RFC 9728 protected resource metadata; authorization_servers[]
3. GET <AS metadata>           -> authorization_endpoint, token_endpoint, PKCE support
4. client identity             -> Client ID Metadata Document, else Dynamic Client Registration (RFC 7591)
5. authorize                   -> authorization code + PKCE, resource = <MCP server URL> (RFC 8707)
6. exchange                    -> access token (+ refresh) stored sealed, bound to (owner, registration, resource)
7. runtime 403 insufficient_scope -> WWW-Authenticate names the missing scope; re-consent for exactly that scope
```

- The token is stored with `destination_host` = the resource host and `resource` = the RFC 8707
  value. A token minted for one server is not sent to another, which is the audience binding the
  spec requires.
- `client_id` and the authorization server URL are derived from the server, never typed by the
  person. A person cannot point the flow at an authorization server of their choosing.
- Every URL in the flow goes through `url_guard.check_endpoint` - the discovery documents are
  user-supplied URLs too.

### 3.5 A missing credential pauses the run

This is the piece that makes self-serve tools usable. Today a missing key is a failed step. It
becomes a suspend, using the mechanism S01 made durable:

```
Executor::Mcp step, no usable credential
  -> kernel writes a pending `needs_credential` record (coord, registration, resource, scopes)
  -> run parks with status `suspended`, next_wake_at = now + TTL
  -> WayRunPanel shows an inline row: "Connect <server>" + the reason
  -> the person completes the flow (or pastes a key) via POST /v1/tools/{id}/credentials
  -> the vault row is written, the callback row is written, the worker wakes and the step retries
```

The inline row is a first-class interruption, not an error banner: it appears in the same place the
human-step form does, and the run's status is `waiting`, not `failed`. A run that never gets the
credential expires into `failed` with `TOOL_CREDENTIAL_MISSING`, and the job is cancelled - it does
not sit forever holding a lease.

### 3.6 The bridge

The kernel already has the primitives: `NativeHal::set_secret(host, secret)`,
`NativeHal::pin_manifest_key(origin, public_key_b64)`, `register_stdio`, and `Executor::Mcp`
(`#tool` on a URL). This slice wires them to the vault:

```
htn-server step (Executor::Mcp)
   -> POST /v1/internal/tools/{registration_id}/call   (shared X-HTN-Internal-Token)
        -> url_guard.check_endpoint(url)                (Python, same corpus)
        -> credential by (owner_id, registration_id, destination_host)
        -> definition hash re-check against tool_manifest_pins
        -> the HTTPS call, redirects NOT followed
   -> one tool_calls row
```

`Executor::Mcp` never receives a credential and never resolves a user URL itself. It receives a
`tool://<registration_id>/<tool>` handle, exactly as it receives `bb://` for blobs. The kernel
cannot be made to dial an arbitrary host by a document, which is the property that makes a
`.procedure.md` from a stranger safe to run.

### 3.7 Fail-closed rules

| Condition | Result |
|---|---|
| Host does not resolve | `TOOL_UNREACHABLE`, no retry against a fallback host |
| Redirect returned | refused; a redirect is a new destination and needs its own pin |
| Credential missing | pause (§3.5); on expiry `TOOL_CREDENTIAL_MISSING`, never an unauthenticated attempt |
| Definition hash differs | `TOOL_DEFINITION_CHANGED`, no call |
| Manifest fetch fails at approval | registration stays `unapproved`; it cannot be enabled |
| Token expired and refresh fails | pause for re-consent; do not call unauthenticated |

### 3.8 The pages

`/account/tools`: add a registration (URL + label), see the fetched manifest **before** approving
it, approve, and see per-tool pins with their hashes. A registration that changed since approval is
shown as `changed` and cannot be enabled until re-approved.

The Way Room's inline row reuses S02's `snapshot`/`event` stream: a `needs_credential` event carries
`{coord, registration, resource, scopes, reason}`, and the panel renders one button plus the
server's own name. No key is ever typed into the room; a pasted key goes to
`POST /v1/tools/{id}/credentials` over the same authenticated API.

## 4. Allowed Files

- `backend/db/252_tool_registrations_and_credentials.sql` *(new)*
- `backend/app/services/tool_registry.py` *(new)*
- `backend/app/services/tool_credentials.py` *(new)*
- `backend/app/services/tool_oauth.py` *(new)*
- `backend/app/api/tools.py` *(new)*
- `backend/app/api/internal_tools.py` *(new)*
- `backend/app/providers/url_guard.py`
- `backend/app/main.py` (router registration only)
- `htn-kernel/crates/htn-runtime-native/src/native_hal.rs`
- `htn-kernel/crates/htn-server/src/runner.rs` (the `Executor::Mcp` arm only)
- `htn-kernel/crates/htn-server/src/room_worker.rs` (the `needs_credential` park only)
- `backend/tests/fixtures/ssrf_vectors.json` *(new)*
- `backend/tests/test_url_guard_vectors.py` *(new)*, `backend/tests/test_tools*.py` *(new)*
- `htn-kernel/crates/htn-runtime-native/tests/ssrf_vectors.rs` *(new)*
- `routing_kell_frontend/app/account/tools/page.tsx` *(new)*,
  `routing_kell_frontend/lib/tools-api.ts` *(new)*
- `routing_kell_frontend/components/chat/WayRunPanel.tsx` (the inline consent row)

## 5. Exit Tests and Commands

1. **Corpus parity.** Both suites read `ssrf_vectors.json` and assert the count they loaded, so an
   empty file cannot pass.
2. **Redirect refused.** A server answering `302 Location: http://169.254.169.254/` is refused and
   no request reaches the target.
3. **Credential stays home.** A credential bound to `api.example.com` is not sent when the tool URL
   resolves elsewhere; the attempt is `TOOL_CREDENTIAL_MISSING`.
4. **Tool added after approval.** Approve a one-tool manifest, then serve two -> the second is
   `TOOL_DEFINITION_CHANGED`.
5. **Schema flip.** Same tool name, `readOnlyHint` flipped -> `TOOL_DEFINITION_CHANGED`.
6. **Unapproved cannot run.** `approved_at IS NULL` -> the step is refused before any socket opens.
7. **Kernel cannot dial a stranger.** A `.procedure.md` with a raw `https://` step and no
   registration is refused.
8. **Inline consent resumes.** A run pauses with `needs_credential`; post a credential; the run
   resumes and the step succeeds, with one `tool_calls` row `outcome='ok'`.
9. **Consent expiry.** No credential within the TTL -> run `failed`, `TOOL_CREDENTIAL_MISSING`, one
   `tool_calls` row `outcome='refused'`, and the lease released.
10. **OAuth resource binding.** A token minted with `resource=<server A>` is not sent to server B,
    even when both are owned by the same person.
11. **Scope escalation.** A `403 insufficient_scope` naming a new scope triggers a re-consent for
    that scope only, and the token's `scope` column reflects it.
12. **Ledger.** Each call writes exactly one `tool_calls` row; a refused call writes one, not zero.

```powershell
cd backend; python -m pytest tests\test_url_guard_vectors.py tests\test_tools*.py tests\test_room_tools_offline.py tests\test_url_adapter_offline.py -q
cd ..\htn-kernel; cargo test -p htn-runtime-native; cargo test -p htn-server; cargo clippy -- -D warnings
cd ..\routing_kell_frontend; npx vitest run; npx tsc --noEmit; npm run build
```

## 6. Evidence the evaluator must see

- The vector count printed by each suite (both equal the file's length).
- `SELECT tool_name, definition_sha256 FROM tool_manifest_pins WHERE registration_id = ...;` before
  and after the schema flip.
- The refusal body for the redirect test, showing the target host was never contacted.
- The room transcript for test 8: `needs_credential` event, the POST, then the step's `ok` event.
- `SELECT outcome, code, count(*) FROM tool_calls WHERE run_id = ... GROUP BY 1,2;`

## 7. What this slice must not make worse

- **`org_keys`.** The org credential path already binds a secret to a connection. Reuse `secret_box`
  and the same refusal style. Two vaults with different rules is how one becomes the weak one.
- **The run token.** A sandbox still holds only `app/execution/run_token.py`. A tool credential must
  never enter a sandbox environment, argv, or file.
- **The human TTL.** A `needs_credential` pause and a human pause share the run's patience; one must
  not extend the other's lease indefinitely.
- **Kernel offline behaviour.** With no `HTN_KERNEL_URL` and no tools configured, everything still
  starts and every existing test passes.

## 8. Research notes

- OWASP *MCP Security Cheat Sheet*: pin reviewed tool definitions with cryptographic hashes over the
  complete definition (`inputSchema`, `outputSchema`, `annotations`); a flipped `readOnlyHint` or
  `destructiveHint` changes behaviour.
- *Plugging in third-party MCP servers safely*: SSRF guard written twice and held to one shared
  corpus; secrets bound to their place; tools pinned at approval; a proxy that refuses to deploy
  unsafely.
- MCP specification, *Security Best Practices*: do not hand-roll IP validation (octal, hex,
  IPv4-mapped IPv6, DNS names resolving to loopback); validate redirect targets too.
- MCP specification, *Authorization*: 401 with `WWW-Authenticate: Bearer resource_metadata=...`,
  RFC 9728 protected resource metadata, OAuth 2.1 with PKCE, RFC 8707 resource indicators for
  audience binding, `403 insufficient_scope` naming the missing scope at runtime.
- MCP Python SDK, *Authorization*: over Streamable HTTP the server is an ordinary OAuth resource
  server - it validates tokens and never issues them.
- Tencent WeKnora PR #1845, *prompt and resume OAuth authorization mid-conversation*: when a tool
  call targets an OAuth server the user has not authorized, the run pauses and shows an **inline
  authorization row**.
- ibl.ai, *In-Chat MCP Events*: per-user OAuth prompts arrive as stream events and pause the active
  chat; pikku calls a credential prompt a "first-class agent interruption", alongside approval.
- QuantCDN *MCP security model*: token passthrough and confused deputy are the two failures a
  destination-bound credential exists to prevent.
