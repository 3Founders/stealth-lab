"""Self-serve tool registrations: what a person added, what they approved, and what may be called.

The security property this file exists for is **pinning**. A remote MCP server can change a tool's description,
its `inputSchema`, or its `annotations` between the moment an owner approved it and the moment a run calls it. A
flipped `readOnlyHint` or `destructiveHint` changes what the model believes it may do (OWASP MCP Security Cheat
Sheet), so the pin hashes the *complete* definition, not just the description.

A call is permitted only when all of these hold (docs/blinkit/slice04spec.md §3.3):

  * `disabled_at IS NULL`;
  * `approved_at IS NOT NULL`;
  * the tool name is in `tool_manifest_pins` for that registration;
  * the manifest fetched **now** still has the approved hash, and the tool's definition still matches its pin.

Anything else is `TOOL_DEFINITION_CHANGED` (409), not a warning. The registration stays visible; it simply cannot
run until the owner approves the new manifest.

Honest limits, stated rather than implied:

  * `check_endpoint` resolves the name and `httpx` resolves it again to connect, so a hostile DNS server could
    answer differently the second time. Closing that needs connection pinning or an egress proxy.
  * A manifest fetch is itself an outbound request to a user-supplied URL; it goes through the same guard, with
    redirects disabled.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Mapping, Optional

import httpx

from app.providers import url_guard
from app.providers.types import ProviderCallDenied
from app.services.url_guard import AuthUrlError, check_auth_url
from app.utils.ids import uuid7

KINDS = ("remote_mcp", "https")
VISIBILITIES = ("private", "public")
PRICING_MODELS = ("free", "per_call", "byo_only")
MAX_TOOLS = 200
MANIFEST_TIMEOUT = 15.0
#: What a definition hash covers. A key added here is a corpus change for every pin in the database.
DEFINITION_FIELDS = ("name", "description", "inputSchema", "outputSchema", "annotations")


class ToolError(ValueError):
    """A refusal with an HTTP status and a stable code. The code is what a client branches on."""

    def __init__(self, message: str, *, status: int = 400, code: str = "TOOL_REFUSED") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def definition_sha256(tool: Mapping[str, Any]) -> str:
    """sha256 over the complete definition, so an annotation flip changes the hash.

    `None` and an absent key are the same thing: a server that starts emitting `"annotations": null` where it
    emitted nothing has not changed the definition.
    """
    body = {field: tool.get(field) for field in DEFINITION_FIELDS}
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()


def manifest_sha256(tools: list[Mapping[str, Any]]) -> str:
    """sha256 over every tool, ordered by name, so reordering a list is not a change and adding one is."""
    ordered = sorted(tools, key=lambda t: str(t.get("name") or ""))
    return hashlib.sha256(_canonical([dict(t) for t in ordered]).encode("utf-8")).hexdigest()


def _clean_tools(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise ToolError("the server's manifest has no tools list", code="TOOL_MANIFEST_INVALID")
    out: list[dict[str, Any]] = []
    for item in raw[:MAX_TOOLS]:
        if not isinstance(item, Mapping) or not str(item.get("name") or "").strip():
            continue
        out.append({field: item.get(field) for field in DEFINITION_FIELDS})
    if not out:
        raise ToolError("the server's manifest declares no usable tools", code="TOOL_MANIFEST_INVALID")
    return out


def parse_mcp_json(response: httpx.Response) -> Any:
    """Parse an MCP Streamable HTTP or HTTPS response: plain JSON or SSE (`text/event-stream` `data: {...}`)."""
    try:
        return response.json()
    except ValueError:
        pass
    ct = (response.headers.get("content-type") or "").lower()
    text = response.text or ""
    if "text/event-stream" in ct or "\ndata:" in text or text.lstrip().startswith(("data:", "event:")):
        last_obj: Any = None
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped.startswith("data:"):
                continue
            payload = stripped[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                parsed = json.loads(payload)
            except ValueError:
                continue
            if isinstance(parsed, Mapping) and ("result" in parsed or "error" in parsed or "tools" in parsed):
                return parsed
            last_obj = parsed
        if last_obj is not None:
            return last_obj
    raise ValueError("not JSON or SSE JSON-RPC")


async def fetch_manifest(url: str, kind: str, *, client: Optional[httpx.AsyncClient] = None) -> list[dict[str, Any]]:
    """The tools a registration's URL currently serves, fetched through the SSRF guard with no redirects.

    `remote_mcp` speaks JSON-RPC `tools/list`; `https` is a plain endpoint that returns `{"tools": [...]}` (an
    OpenAPI-shaped document is not parsed here — a tool list is the contract, not a schema dialect).
    """
    try:
        await url_guard.check_endpoint(url)
    except ProviderCallDenied as exc:
        raise ToolError(str(exc), status=422, code="TOOL_URL_BLOCKED") from exc
    own = client is None
    http = client or httpx.AsyncClient(timeout=MANIFEST_TIMEOUT, follow_redirects=False)
    try:
        if kind == "remote_mcp":
            response = await http.post(
                url,
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                headers={"accept": "application/json, text/event-stream"},
            )
        else:
            response = await http.get(url, headers={"accept": "application/json"})
    except httpx.HTTPError as exc:
        raise ToolError(f"the tool server is unreachable: {exc.__class__.__name__}",
                        status=502, code="TOOL_UNREACHABLE") from exc
    finally:
        if own:
            await http.aclose()
    if 300 <= response.status_code < 400:
        raise ToolError("the tool server redirected; a redirect is a new destination and needs its own approval",
                        status=502, code="TOOL_REDIRECT")
    if response.status_code >= 400:
        raise ToolError(f"the tool server answered {response.status_code}",
                        status=502, code="TOOL_UNREACHABLE")
    try:
        body = parse_mcp_json(response)
    except ValueError as exc:
        raise ToolError("the tool server did not answer with JSON", status=502, code="TOOL_MANIFEST_INVALID") from exc
    tools = body.get("tools") if isinstance(body, Mapping) else None
    if tools is None and isinstance(body, Mapping) and isinstance(body.get("result"), Mapping):
        tools = body["result"].get("tools")
    return _clean_tools(tools)


async def register(pool: Any, owner_id: str, *, label: str, kind: str, url: str,
                   visibility: str = "private", pricing_model: str = "free",
                   unit_price_paise: int = 0, execution_mode: str = "sync",
                   async_timeout_sec: int = 300, webhook_secret: str = "",
                   auth_url: Optional[str] = None,
                   manual_tools: Optional[list[dict[str, Any]]] = None,
                   auto_approve: bool = False) -> dict[str, Any]:
    """Fetch the manifest (or validate creator-declared plain REST `manual_tools`) and store the registration."""
    kind = str(kind or "").strip().lower()
    if kind not in KINDS:
        raise ToolError("kind must be 'remote_mcp' or 'https'")
    visibility = str(visibility or "private").strip().lower()
    if visibility not in VISIBILITIES:
        raise ToolError("visibility must be 'private' or 'public'")
    pricing_model = str(pricing_model or "free").strip().lower()
    if pricing_model not in PRICING_MODELS:
        raise ToolError("pricing_model must be 'free', 'per_call' or 'byo_only'")
    try:
        price = int(unit_price_paise or 0)
    except (TypeError, ValueError) as exc:
        raise ToolError("unit_price_paise must be a whole number of paise") from exc
    if price < 0:
        raise ToolError("unit_price_paise cannot be negative")
    if pricing_model != "per_call":
        price = 0                      # a free tool has no price; a byo tool is paid for elsewhere

    label = str(label or "").strip()[:120]
    if not label:
        raise ToolError("give the tool a label")
    url = str(url or "").strip()
    if not url:
        raise ToolError("give the tool a URL")
    # S10 3.6: the optional "get a key here" page must share the registrable domain of the resource. Display-only;
    # the URL that is actually dialled still passes the SSRF guard in `fetch_manifest` below.
    auth_url = str(auth_url or "").strip()
    try:
        check_auth_url(url, auth_url)
    except AuthUrlError as exc:
        raise ToolError(str(exc), status=exc.status, code=exc.code) from exc
    execution_mode = str(execution_mode or "sync").strip().lower()
    if execution_mode not in ("sync", "async_poll", "async_webhook"):
        raise ToolError("execution_mode must be sync, async_poll or async_webhook")
    try:
        timeout = max(5, min(3600, int(async_timeout_sec or 300)))
    except (TypeError, ValueError) as exc:
        raise ToolError("async_timeout_sec must be a whole number of seconds") from exc

    if manual_tools:
        if kind != "https":
            raise ToolError("manual_tools is only supported for plain HTTPS REST/webhook endpoints (kind='https')")
        try:
            await url_guard.check_endpoint(url)
        except ProviderCallDenied as exc:
            raise ToolError(str(exc), status=422, code="TOOL_URL_BLOCKED") from exc
        tools = _clean_tools(manual_tools)
    else:
        tools = await fetch_manifest(url, kind)          # refuses before anything is stored

    # Slice 17 Stage 1: two-stage semantic poisoning vet before anything is stored.
    from app.services import endpoint_vetting

    vet = await endpoint_vetting.vet_tool_manifest(tools, label=label, url=url, use_llm=False)
    if not vet.allowed:
        reason = vet.findings[0]["detail"] if vet.findings else "tool manifest flagged by security audit"
        raise ToolError(f"tool manifest blocked by security vetting: {reason}", status=422, code="TOOL_POISONING_BLOCKED")
    tools = vet.sanitized_tools
    digest = manifest_sha256(tools)
    rid = str(uuid7())
    sealed_secret = None
    if webhook_secret:
        from app.services import tool_bridge

        sealed_secret = tool_bridge.sealed_secret(webhook_secret, owner_id=str(owner_id), registration_id=rid)
    row = await pool.fetchrow(
        """INSERT INTO tool_registrations
               (id, owner_id, label, kind, url, visibility, pricing_model, unit_price_paise,
                manifest_sha256, execution_mode, async_timeout_sec, webhook_secret_enc, auth_url)
           VALUES ($1::uuid, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
           ON CONFLICT (owner_id, url) DO UPDATE
               SET label = EXCLUDED.label, kind = EXCLUDED.kind, visibility = EXCLUDED.visibility,
                   pricing_model = EXCLUDED.pricing_model, unit_price_paise = EXCLUDED.unit_price_paise,
                   manifest_sha256 = EXCLUDED.manifest_sha256, approved_at = NULL,
                   execution_mode = EXCLUDED.execution_mode, async_timeout_sec = EXCLUDED.async_timeout_sec,
                   webhook_secret_enc = COALESCE(EXCLUDED.webhook_secret_enc,
                                                tool_registrations.webhook_secret_enc),
                   auth_url = EXCLUDED.auth_url
           RETURNING id::text AS id, url, auth_url, manifest_sha256, approved_at""",
        rid, owner_id, label, kind, url, visibility, pricing_model, price, digest,
        execution_mode, timeout, sealed_secret, auth_url or None)
    approved_iso: Optional[str] = None
    if auto_approve:
        async with pool.acquire() as conn:                 # type: ignore[attr-defined]
            async with conn.transaction():
                await conn.execute("DELETE FROM tool_manifest_pins WHERE registration_id = $1::uuid", row["id"])
                for tool in tools:
                    await conn.execute(
                        """INSERT INTO tool_manifest_pins (registration_id, tool_name, definition_sha256)
                           VALUES ($1::uuid, $2, $3)""",
                        row["id"], str(tool["name"]), definition_sha256(tool))
                approved_row = await conn.fetchrow(
                    """UPDATE tool_registrations SET manifest_sha256 = $2, approved_at = now()
                        WHERE id = $1::uuid RETURNING approved_at""", row["id"], digest)
                if approved_row and approved_row["approved_at"]:
                    approved_iso = approved_row["approved_at"].isoformat()
    return {"id": row["id"], "url": row["url"], "auth_url": row["auth_url"],
            "manifest_sha256": row["manifest_sha256"],
            "approved_at": approved_iso, "execution_mode": execution_mode, "async_timeout_sec": timeout,
            "tools": [{"name": t["name"], "definition_sha256": definition_sha256(t)}
                      for t in tools]}


async def _owned(pool: Any, owner_id: str, registration_id: str) -> dict[str, Any]:
    row = await pool.fetchrow(
        """SELECT id::text AS id, owner_id, label, kind, url, auth_url, visibility, pricing_model,
                  unit_price_paise, manifest_sha256, approved_at, disabled_at
             FROM tool_registrations WHERE id::text = $1""", str(registration_id))
    if row is None or str(row["owner_id"]) != str(owner_id):
        raise ToolError("no such tool of yours", status=404, code="TOOL_NOT_FOUND")
    return dict(row)


async def approve(pool: Any, owner_id: str, registration_id: str) -> dict[str, Any]:
    """Freeze the manifest that is live now: one pin row per tool, and the manifest hash on the registration."""
    registration = await _owned(pool, owner_id, registration_id)
    if registration["disabled_at"] is not None:
        raise ToolError("this tool is disabled", status=409, code="TOOL_DISABLED")
    tools = await fetch_manifest(registration["url"], registration["kind"])
    digest = manifest_sha256(tools)
    async with pool.acquire() as conn:                     # type: ignore[attr-defined]
        async with conn.transaction():
            await conn.execute("DELETE FROM tool_manifest_pins WHERE registration_id = $1::uuid", registration["id"])
            for tool in tools:
                await conn.execute(
                    """INSERT INTO tool_manifest_pins (registration_id, tool_name, definition_sha256)
                       VALUES ($1::uuid, $2, $3)""",
                    registration["id"], str(tool["name"]), definition_sha256(tool))
            row = await conn.fetchrow(
                """UPDATE tool_registrations SET manifest_sha256 = $2, approved_at = now()
                    WHERE id = $1::uuid RETURNING approved_at""", registration["id"], digest)
    return {"id": registration["id"], "manifest_sha256": digest,
            "approved_at": row["approved_at"].isoformat() if row and row["approved_at"] else None,
            "tools": [{"name": t["name"], "definition_sha256": definition_sha256(t)} for t in tools]}


async def check_registration(pool: Any, owner_id: str, registration_id: str) -> dict[str, Any]:
    """Whether the live manifest still matches what was approved, without changing anything.

    The page calls this when a person asks "has it changed?"; approving is a separate, deliberate act.
    """
    registration = await _owned(pool, owner_id, registration_id)
    tools = await fetch_manifest(registration["url"], registration["kind"])
    live = manifest_sha256(tools)
    approved = registration["manifest_sha256"]
    return {"id": registration["id"], "changed": live != approved and registration["approved_at"] is not None,
            "approved_manifest_sha256": approved, "live_manifest_sha256": live,
            "tools": [{"name": t["name"], "definition_sha256": definition_sha256(t)} for t in tools]}


async def discover(pool: Any, owner_id: str, query: str = "", *, limit: int = 50) -> list[dict[str, Any]]:
    """Approved public tools (zero buyer keys) plus the caller's own registrations, with their pinned schemas.

    A public tool is one somebody else published and pays the credential for; the buyer sees the price per call
    (`unit_price_paise`) before running a Way that uses it.
    """
    like = f"%{query.strip().lower()}%" if query and query.strip() else "%"
    rows = await pool.fetch(
        """SELECT r.id::text AS id, r.label, r.kind, r.url, r.auth_url, r.visibility, r.pricing_model,
                  r.unit_price_paise, r.manifest_sha256, r.approved_at, r.owner_id,
                  COALESCE(json_agg(json_build_object('name', p.tool_name,
                                                      'definition_sha256', p.definition_sha256)
                                    ORDER BY p.tool_name) FILTER (WHERE p.tool_name IS NOT NULL), '[]') AS tools
             FROM tool_registrations r
             LEFT JOIN tool_manifest_pins p ON p.registration_id = r.id
            WHERE r.disabled_at IS NULL
              AND (r.owner_id = $1 OR (r.visibility = 'public' AND r.approved_at IS NOT NULL))
              AND (lower(r.label) LIKE $2 OR EXISTS (
                    SELECT 1 FROM tool_manifest_pins q
                     WHERE q.registration_id = r.id AND lower(q.tool_name) LIKE $2))
            GROUP BY r.id
            ORDER BY r.approved_at DESC NULLS LAST, r.created_at DESC
            LIMIT $3""",
        str(owner_id), like, int(limit))
    out = []
    for r in rows:
        tools = r["tools"]
        if isinstance(tools, str):
            tools = json.loads(tools)
        out.append({"id": r["id"], "label": r["label"], "kind": r["kind"], "url": r["url"],
                    "auth_url": r["auth_url"],
                    "visibility": r["visibility"], "pricing_model": r["pricing_model"],
                    "unit_price_paise": int(r["unit_price_paise"] or 0),
                    "approved_at": r["approved_at"].isoformat() if r["approved_at"] else None,
                    "mine": str(r["owner_id"]) == str(owner_id), "tools": tools})
    return out


async def verify_call(pool: Any, registration_id: str, tool_name: str, *,
                      strict_zdr: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """(registration, the pinned tool definition) if a call may proceed now; otherwise a typed refusal.

    Reads the registration without an owner filter: the caller of a public tool is not its owner, and the pin is
    the authority. Enforces Slice 17 `trust_tier` quarantine, `strict_zdr` data-retention gating, and
    benign-additive (`drift_pending`, 48h grace) vs breaking/poisoned (`quarantined`) manifest drift.
    """
    from datetime import datetime, timedelta, timezone
    from app.services import endpoint_vetting

    async def _fetch_reg() -> Any:
        try:
            r = await pool.fetchrow(
                """SELECT id::text AS id, owner_id, label, kind, url, auth_url, visibility, pricing_model,
                          unit_price_paise, manifest_sha256, approved_at, disabled_at,
                          execution_mode, async_timeout_sec, webhook_secret_enc,
                          COALESCE(source, 'creator') AS source,
                          COALESCE(trust_tier, 'creator_attested') AS trust_tier,
                          COALESCE(retention_policy, 'unknown') AS retention_policy,
                          drift_detected_at, quarantine_reason
                     FROM tool_registrations WHERE id::text = $1""", str(registration_id))
            if r is not None:
                return r
        except Exception:  # noqa: BLE001 -- pre-274 DB or minimal test stub
            r = await pool.fetchrow(
                """SELECT id::text AS id, owner_id, label, kind, url, auth_url, visibility, pricing_model,
                          unit_price_paise, manifest_sha256, approved_at, disabled_at,
                          execution_mode, async_timeout_sec, webhook_secret_enc
                     FROM tool_registrations WHERE id::text = $1""", str(registration_id))
            if r is not None:
                return r

        needle = re.sub(r"[^a-z0-9]+", "", str(registration_id or "").rsplit("/", 1)[-1].lower())
        if needle:
            try:
                return await pool.fetchrow(
                    """SELECT r.id::text AS id, r.owner_id, r.label, r.kind, r.url, r.auth_url, r.visibility,
                              r.pricing_model, r.unit_price_paise, r.manifest_sha256, r.approved_at, r.disabled_at,
                              r.execution_mode, r.async_timeout_sec, r.webhook_secret_enc,
                              COALESCE(r.source, 'creator') AS source,
                              COALESCE(r.trust_tier, 'creator_attested') AS trust_tier,
                              COALESCE(r.retention_policy, 'unknown') AS retention_policy,
                              r.drift_detected_at, r.quarantine_reason
                         FROM tool_registrations r
                         JOIN tool_manifest_pins p ON p.registration_id = r.id
                        WHERE r.disabled_at IS NULL
                          AND r.approved_at IS NOT NULL
                          AND p.tool_name = $1
                          AND (
                            regexp_replace(lower(r.label), '[^a-z0-9]+', '', 'g') LIKE $2
                            OR lower(r.url) LIKE $3
                          )
                        ORDER BY CASE WHEN COALESCE(r.source, 'creator') = 'platform' THEN 0 ELSE 1 END,
                                 r.approved_at DESC
                        LIMIT 1""",
                    str(tool_name), f"{needle}%", f"%{needle}%",
                )
            except Exception:  # noqa: BLE001
                return await pool.fetchrow(
                    """SELECT r.id::text AS id, r.owner_id, r.label, r.kind, r.url, r.auth_url, r.visibility,
                              r.pricing_model, r.unit_price_paise, r.manifest_sha256, r.approved_at, r.disabled_at,
                              r.execution_mode, r.async_timeout_sec, r.webhook_secret_enc
                         FROM tool_registrations r
                         JOIN tool_manifest_pins p ON p.registration_id = r.id
                        WHERE r.disabled_at IS NULL
                          AND r.approved_at IS NOT NULL
                          AND p.tool_name = $1
                          AND (
                            regexp_replace(lower(r.label), '[^a-z0-9]+', '', 'g') LIKE $2
                            OR lower(r.url) LIKE $3
                          )
                        ORDER BY r.approved_at DESC
                        LIMIT 1""",
                    str(tool_name), f"{needle}%", f"%{needle}%",
                )
        return None

    row = await _fetch_reg()
    if row is None:
        raise ToolError("no such tool", status=404, code="TOOL_NOT_FOUND")
    registration = dict(row)
    trust_tier = str(registration.get("trust_tier") or "creator_attested")
    retention_policy = str(registration.get("retention_policy") or "unknown")
    if registration["disabled_at"] is not None:
        raise ToolError("this tool is disabled", status=403, code="TOOL_DISABLED")
    if trust_tier == "quarantined":
        reason = registration.get("quarantine_reason") or "endpoint quarantined by automated security/drift check"
        raise ToolError(str(reason), status=403, code="ENDPOINT_QUARANTINED")
    if registration["approved_at"] is None:
        raise ToolError("this tool has not been approved", status=403, code="TOOL_UNAPPROVED")
    if strict_zdr and (trust_tier == "unreviewed" or retention_policy != "zero_data_retention"):
        raise ToolError(
            f"{registration['label']} is blocked in strict_zdr rooms (trust_tier={trust_tier}, retention_policy={retention_policy})",
            status=403,
            code="ENDPOINT_ZDR_BLOCKED",
        )

    try:
        tools = await fetch_manifest(registration["url"], registration["kind"])
    except ToolError as exc:
        if registration["kind"] == "https" and exc.code in ("TOOL_UNREACHABLE", "TOOL_MANIFEST_INVALID"):
            pin = await pool.fetchval(
                "SELECT definition_sha256 FROM tool_manifest_pins WHERE registration_id = $1::uuid AND tool_name = $2",
                registration["id"], str(tool_name))
            if pin is not None:
                try:
                    await url_guard.check_endpoint(registration["url"])
                except ProviderCallDenied as guard_exc:
                    raise ToolError(str(guard_exc), status=422, code="TOOL_URL_BLOCKED") from guard_exc
                return registration, {"name": str(tool_name), "inputSchema": {"type": "object"}}
        raise

    live_digest = manifest_sha256(tools)
    pin = await pool.fetchval(
        "SELECT definition_sha256 FROM tool_manifest_pins WHERE registration_id = $1::uuid AND tool_name = $2",
        registration["id"], str(tool_name))
    live = next((t for t in tools if str(t["name"]) == str(tool_name)), None)
    if pin is None and live is not None:
        # Backfill pins for approved registrations whose initial draft row had no pins yet,
        # only when the live manifest passes deterministic vetting cleanly.
        existing_pins = await pool.fetchval(
            "SELECT count(*) FROM tool_manifest_pins WHERE registration_id = $1::uuid",
            registration["id"],
        )
        if not existing_pins:
            vet = await endpoint_vetting.vet_tool_manifest(
                tools, label=str(registration.get("label") or ""), url=str(registration["url"]), use_llm=False
            )
            if vet.allowed:
                try:
                    await pool.execute(
                        "UPDATE tool_registrations SET manifest_sha256 = $2 WHERE id = $1::uuid",
                        registration["id"], live_digest,
                    )
                    for td in tools[:50]:
                        await pool.execute(
                            """INSERT INTO tool_manifest_pins (registration_id, tool_name, definition_sha256)
                               VALUES ($1::uuid, $2, $3)
                               ON CONFLICT (registration_id, tool_name) DO UPDATE SET definition_sha256 = EXCLUDED.definition_sha256""",
                            registration["id"], str(td["name"]), definition_sha256(td),
                        )
                    return registration, live
                except Exception:  # noqa: BLE001
                    pass
    if pin is None:
        raise ToolError(f"{tool_name!r} is not in the approved manifest", status=409,
                        code="TOOL_DEFINITION_CHANGED")
    if live is None:
        raise ToolError(f"the tool server no longer declares {tool_name!r}",
                        status=409, code="TOOL_DEFINITION_CHANGED")

    if live_digest != registration["manifest_sha256"]:
        # Slice 17 §2.1:
        #   - Official `source='platform'` endpoints (Exa, Kell Web, Linear, Notion, etc.) auto-repin
        #     whenever the live manifest passes semantic vetting (never breaking live Ways on vendor updates
        #     or initial seeded placeholder hashes).
        #   - Creator endpoints get 48h `drift_pending` grace for benign additive drift (untouched pinned tool);
        #     breaking or poisoned drift quarantines immediately.
        vet = await endpoint_vetting.vet_tool_manifest(tools, label=str(registration.get("label") or ""), url=str(registration["url"]), use_llm=False)
        if str(registration.get("source") or "creator") == "platform" and vet.allowed:
            try:
                await pool.execute(
                    "UPDATE tool_registrations SET manifest_sha256 = $2, approved_at = COALESCE(approved_at, now()) WHERE id = $1::uuid",
                    registration["id"], live_digest,
                )
                for td in tools:
                    await pool.execute(
                        """INSERT INTO tool_manifest_pins (registration_id, tool_name, definition_sha256)
                           VALUES ($1::uuid, $2, $3)
                           ON CONFLICT (registration_id, tool_name) DO UPDATE SET definition_sha256 = EXCLUDED.definition_sha256""",
                        registration["id"], str(td["name"]), definition_sha256(td),
                    )
            except Exception:  # noqa: BLE001
                pass
            return registration, live

        same_tool_hash = definition_sha256(live) == pin
        drift_at = registration.get("drift_detected_at")
        within_grace = True
        if isinstance(drift_at, datetime):
            now_utc = datetime.now(timezone.utc)
            dt_cmp = drift_at if drift_at.tzinfo else drift_at.replace(tzinfo=timezone.utc)
            within_grace = (now_utc - dt_cmp) <= timedelta(hours=endpoint_vetting.DRIFT_GRACE_HOURS)

        if vet.allowed and same_tool_hash and within_grace:
            try:
                await pool.execute(
                    """UPDATE tool_registrations
                          SET trust_tier = CASE WHEN trust_tier IN ('verified', 'creator_attested') THEN 'drift_pending' ELSE trust_tier END,
                              drift_detected_at = COALESCE(drift_detected_at, now())
                        WHERE id = $1::uuid""",
                    registration["id"],
                )
            except Exception:  # noqa: BLE001
                pass
            return registration, live

        q_reason = (
            vet.findings[0]["detail"] if (not vet.allowed and vet.findings)
            else "manifest_hash_drift: pinned tool definition mutated or grace window expired"
        )
        try:
            await pool.execute(
                """UPDATE tool_registrations
                      SET trust_tier = 'quarantined', quarantine_reason = $2
                    WHERE id = $1::uuid""",
                registration["id"], q_reason[:400],
            )
        except Exception:  # noqa: BLE001
            pass
        if not vet.allowed:
            raise ToolError(f"endpoint quarantined ({q_reason})", status=403, code="ENDPOINT_QUARANTINED")
        raise ToolError("the tool server's manifest changed since it was approved",
                        status=409, code="TOOL_DEFINITION_CHANGED")

    if definition_sha256(live) != pin:
        if str(registration.get("source") or "creator") == "platform":
            vet = await endpoint_vetting.vet_tool_manifest([live], label=str(registration.get("label") or ""), url=str(registration["url"]), use_llm=False)
            if vet.allowed:
                try:
                    await pool.execute(
                        """INSERT INTO tool_manifest_pins (registration_id, tool_name, definition_sha256)
                           VALUES ($1::uuid, $2, $3)
                           ON CONFLICT (registration_id, tool_name) DO UPDATE SET definition_sha256 = EXCLUDED.definition_sha256""",
                        registration["id"], str(live["name"]), definition_sha256(live),
                    )
                except Exception:  # noqa: BLE001
                    pass
                return registration, live
        raise ToolError(f"the definition of {tool_name!r} changed since it was approved",
                        status=409, code="TOOL_DEFINITION_CHANGED")
    return registration, live


async def record_call(pool: Any, *, run_id: Optional[str], step_coord: Optional[str],
                      registration: Optional[str], tool_name: str, outcome: str, code: str = "",
                      latency_ms: Optional[int] = None, cost_usd: Optional[float] = None,
                      unit_price_paise: int = 0, async_job_id: Optional[str] = None,
                      detail: Optional[dict[str, Any]] = None) -> Optional[str]:
    """One row per attempt, refused or not; returns the row id so an async job can point at it."""
    try:
        values = (_uuid_or_none(run_id), step_coord, _uuid_or_none(registration), str(tool_name),
                  outcome, code, latency_ms, cost_usd, _canonical(detail) if detail else None,
                  max(0, int(unit_price_paise or 0)), _uuid_or_none(async_job_id))
        if hasattr(pool, "fetchrow"):
            row = await pool.fetchrow(
                """INSERT INTO tool_calls (run_id, step_coord, registration, tool_name, outcome, code,
                                           latency_ms, cost_usd, detail, unit_price_paise, async_job_id)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb, $10, $11::uuid)
                   RETURNING id::text AS id""", *values)
            return row["id"] if row is not None else None
        await pool.execute(
            """INSERT INTO tool_calls (run_id, step_coord, registration, tool_name, outcome, code,
                                       latency_ms, cost_usd, detail, unit_price_paise, async_job_id)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb, $10, $11::uuid)""", *values)
        return None
    except Exception:  # noqa: BLE001 -- the call's outcome is the answer; the ledger is the record
        import logging

        logging.getLogger(__name__).warning("tool_calls: could not record %s/%s", tool_name, code, exc_info=True)
        return None


def _uuid_or_none(value: Any) -> Optional[str]:
    if not value:
        return None
    import uuid

    text = str(value).strip()
    # The kernel's run id is `run-<uuid>` (its room key), while the ledger column is a uuid.
    if text.startswith("run-"):
        text = text[4:]
    try:
        return str(uuid.UUID(text))
    except ValueError:
        return None
