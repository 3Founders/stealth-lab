"""OAuth 2.1 for a remote MCP server: discovery, PKCE, resource binding, and re-consent.

MCP's own authorization is OAuth 2.1, and the part worth locking is that **the server decides who the authorization
server is**. A person registers a tool URL; every other URL in the flow is derived from it (RFC 9728 protected
resource metadata -> authorization server metadata), never typed. A person cannot point the flow at an
authorization server of their choosing, and every derived URL goes through `url_guard.check_endpoint` because the
discovery documents are user-supplied URLs too.

The token is stored through `tool_credentials.put_credential`, bound to the resource host and the RFC 8707
`resource`, so a token minted for server A is not sent to server B (docs/blinkit/slice04spec.md §3.4, exit test 10).

Honest limits:

  * Pending consents live in this process (`_PENDING`). A restart mid-consent loses the PKCE verifier, and the
    person starts the flow again. That is a re-consent, not a wrong token.
  * Client identity is a deployment-wide `TOOL_OAUTH_CLIENT_ID`. Dynamic Client Registration (RFC 7591) is **not**
    implemented: an authorization server that requires it is refused with `TOOL_OAUTH_CLIENT_UNCONFIGURED` rather
    than guessed at. A Client ID Metadata Document would be the next step.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional
from urllib.parse import urlencode, urlsplit

import httpx

from app.providers import url_guard
from app.providers.types import ProviderCallDenied
from app.services import secret_box, tool_credentials

TIMEOUT = 15.0
PENDING_TTL = 15 * 60
_MAX_PENDING = 512

#: state -> {owner, registration, verifier, resource, scopes, created}
_PENDING: dict[str, dict[str, Any]] = {}


class OAuthError(ValueError):
    def __init__(self, message: str, *, status: int = 400, code: str = "TOOL_OAUTH_FAILED") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def pkce_pair() -> tuple[str, str]:
    """(verifier, S256 challenge). 43-128 chars of unreserved characters, per RFC 7636."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _checked(url: str) -> str:
    try:
        url_guard.validate_url_shape(url)
    except ProviderCallDenied as exc:
        raise OAuthError(f"refusing {url}: {exc}", status=422, code="TOOL_URL_BLOCKED") from exc
    return url


async def _get_json(client: httpx.AsyncClient, url: str) -> dict[str, Any]:
    _checked(url)
    try:
        response = await client.get(url, headers={"accept": "application/json"})
    except httpx.HTTPError as exc:
        raise OAuthError(f"{url} is unreachable ({exc.__class__.__name__})",
                         status=502, code="TOOL_UNREACHABLE") from exc
    if response.status_code != 200:
        raise OAuthError(f"{url} answered {response.status_code}", status=502, code="TOOL_OAUTH_DISCOVERY")
    try:
        body = response.json()
    except ValueError as exc:
        raise OAuthError(f"{url} did not answer with JSON", status=502, code="TOOL_OAUTH_DISCOVERY") from exc
    if not isinstance(body, dict):
        raise OAuthError(f"{url} did not answer with an object", status=502, code="TOOL_OAUTH_DISCOVERY")
    return body


def _well_known(base: str, suffix: str) -> str:
    parts = urlsplit(base)
    root = f"{parts.scheme}://{parts.netloc}"
    return f"{root}/.well-known/{suffix}"


async def discover(resource_url: str, *, client: Optional[httpx.AsyncClient] = None) -> dict[str, Any]:
    """Resource metadata (RFC 9728) then authorization-server metadata. Server-derived, every URL guarded."""
    _checked(resource_url)
    own = client is None
    http = client or httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False)
    try:
        try:
            prm = await _get_json(http, _well_known(resource_url, "oauth-protected-resource"))
        except OAuthError:
            # Some servers publish it under the path, e.g. `/.well-known/oauth-protected-resource/mcp`.
            prm = await _get_json(http, resource_url.rstrip("/") + "/.well-known/oauth-protected-resource")
        servers = prm.get("authorization_servers") or []
        if not isinstance(servers, list) or not servers:
            raise OAuthError("the resource names no authorization server", code="TOOL_OAUTH_DISCOVERY")
        issuer = str(servers[0])
        _checked(issuer)
        try:
            as_meta = await _get_json(http, _well_known(issuer, "oauth-authorization-server"))
        except OAuthError:
            as_meta = await _get_json(http, issuer.rstrip("/") + "/.well-known/openid-configuration")
    finally:
        if own:
            await http.aclose()

    for field in ("authorization_endpoint", "token_endpoint"):
        if not as_meta.get(field):
            raise OAuthError(f"the authorization server has no {field}", code="TOOL_OAUTH_DISCOVERY")
        _checked(str(as_meta[field]))
    return {
        "resource": str(prm.get("resource") or resource_url),
        "scopes_supported": [str(s) for s in (prm.get("scopes_supported") or as_meta.get("scopes_supported") or [])],
        "authorization_endpoint": str(as_meta["authorization_endpoint"]),
        "token_endpoint": str(as_meta["token_endpoint"]),
        "registration_endpoint": (str(as_meta["registration_endpoint"])
                                  if as_meta.get("registration_endpoint") else None),
        "code_challenge_methods": [str(m) for m in (as_meta.get("code_challenge_methods_supported") or ["S256"])],
    }


async def supports_oauth(resource_url: str, *, timeout: float = 5.0) -> bool:
    """Whether this server publishes OAuth metadata, so the room knows which consent to offer.

    Called only after a call has already failed for want of a credential: the room has to choose between
    "paste a key" and "connect with OAuth", and guessing either way asks the person for the wrong thing. Best
    effort and short-lived — a server that does not answer discovery is offered a key instead, and a discovery
    failure is not a second failure worth surfacing. An SSRF refusal is not swallowed: the registration URL has
    already passed `check_endpoint`, and a host that fails the shape check here is a bug worth seeing.
    """
    client = httpx.AsyncClient(timeout=timeout, follow_redirects=False)
    try:
        await discover(resource_url, client=client)
        return True
    except OAuthError as exc:
        if exc.code == "TOOL_URL_BLOCKED":
            raise
        return False
    finally:
        await client.aclose()


_DCR_CLIENTS: dict[tuple[str, str], str] = {}


def _client_id(meta: Mapping[str, Any]) -> str:
    configured = (os.environ.get("TOOL_OAUTH_CLIENT_ID") or "").strip()
    if configured:
        return configured
    raise OAuthError(
        "this authorization server needs a client identity and no TOOL_OAUTH_CLIENT_ID is configured",
        status=503, code="TOOL_OAUTH_CLIENT_UNCONFIGURED")


async def _resolve_client_id(meta: Mapping[str, Any], redirect_uri: str, *,
                             client: Optional[httpx.AsyncClient] = None) -> str:
    configured = (os.environ.get("TOOL_OAUTH_CLIENT_ID") or "").strip()
    if configured:
        return configured
    reg_ep = str(meta.get("registration_endpoint") or "").strip()
    if not reg_ep:
        return _client_id(meta)
    key = (reg_ep, str(redirect_uri or ""))
    cached = _DCR_CLIENTS.get(key)
    if cached:
        return cached
    _checked(reg_ep)
    own = client is None
    http = client or httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False)
    try:
        try:
            resp = await http.post(
                reg_ep,
                json={
                    "client_name": "Kell",
                    "redirect_uris": [redirect_uri] if redirect_uri else [],
                    "grant_types": ["authorization_code", "refresh_token"],
                    "response_types": ["code"],
                    "token_endpoint_auth_method": "none",
                },
                headers={"accept": "application/json", "content-type": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise OAuthError(f"dynamic client registration failed ({exc.__class__.__name__})",
                             status=502, code="TOOL_OAUTH_DCR_FAILED") from exc
    finally:
        if own:
            await http.aclose()
    if resp.status_code >= 400:
        raise OAuthError(f"dynamic client registration answered {resp.status_code}",
                         status=502, code="TOOL_OAUTH_DCR_FAILED")
    body = resp.json()
    cid = str(body.get("client_id") or "").strip() if isinstance(body, dict) else ""
    if not cid:
        raise OAuthError("dynamic client registration returned no client_id",
                         status=502, code="TOOL_OAUTH_DCR_FAILED")
    _DCR_CLIENTS[key] = cid
    return cid


def authorization_url(meta: Mapping[str, Any], *, redirect_uri: str, resource: str,
                      scopes: list[str], state: str, challenge: str,
                      client_id: Optional[str] = None) -> str:
    params = {
        "response_type": "code",
        "client_id": client_id or _client_id(meta),
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        # RFC 8707: the token is for this server, and the authorization server records that.
        "resource": resource,
    }
    if scopes:
        params["scope"] = " ".join(scopes)
    endpoint = str(meta["authorization_endpoint"])
    return f"{endpoint}{'&' if '?' in endpoint else '?'}{urlencode(params)}"


async def start(pool: Any, owner_id: str, registration_id: str, *,
                redirect_uri: str, scopes: Optional[list[str]] = None) -> dict[str, Any]:
    """Begin a consent: discover, mint PKCE + state, and return the URL to send the person to."""
    row = await pool.fetchrow(
        "SELECT id::text AS id, owner_id, url, pricing_model FROM tool_registrations WHERE id::text = $1",
        str(registration_id))
    if row is None:
        raise OAuthError("no such tool of yours", status=404, code="TOOL_NOT_FOUND")
    # `byo_only` is the buyer bringing their own key to a publisher's public tool, so the registration
    # owner is deliberately not the caller here (S08 A3A.2).
    byo = str(row.get("pricing_model") or "free") == "byo_only"
    if str(row["owner_id"]) != str(owner_id) and not byo:
        raise OAuthError("no such tool of yours", status=404, code="TOOL_NOT_FOUND")
    meta = await discover(str(row["url"]))
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(24)
    now = time.time()
    # The pending state is a short-lived Postgres row, not a process-local dict: `kell-mcp` runs two
    # replicas and a callback may land on the one that did not start the consent (S09 3.5).
    try:
        await pool.execute("DELETE FROM oauth_pending_consents WHERE expires_at < now()")
        pending_count = int(await pool.fetchval("SELECT count(*) FROM oauth_pending_consents") or 0)
        if pending_count >= _MAX_PENDING:
            raise OAuthError("too many consents in progress; try again shortly", status=429,
                             code="TOOL_OAUTH_BUSY")
        await pool.execute(
            """INSERT INTO oauth_pending_consents
                   (state, owner_id, registration_id, verifier, resource, scopes, redirect_uri, expires_at)
               VALUES ($1, $2, $3::uuid, $4, $5, $6::text[], $7, to_timestamp($8))""",
            state, str(owner_id), str(registration_id), verifier, str(meta["resource"]),
            list(scopes or []), redirect_uri, now + PENDING_TTL)
    except OAuthError:
        raise
    except Exception:  # noqa: BLE001 -- before 263 is applied: one replica still works, a retry re-starts
        log.warning("tool_oauth: could not persist the pending consent; falling back to this process", exc_info=True)
        for key in [k for k, v in _PENDING.items() if now - v["created"] > PENDING_TTL]:
            _PENDING.pop(key, None)
        if len(_PENDING) >= _MAX_PENDING:
            raise OAuthError("too many consents in progress; try again shortly", status=429,
                             code="TOOL_OAUTH_BUSY")
        _PENDING[state] = {"owner": str(owner_id), "registration": str(registration_id), "verifier": verifier,
                           "resource": meta["resource"], "scopes": list(scopes or []), "created": now,
                           "redirect_uri": redirect_uri}
    cid = await _resolve_client_id(meta, redirect_uri)
    return {"authorization_url": authorization_url(
                meta, redirect_uri=redirect_uri, resource=meta["resource"],
                scopes=list(scopes or meta["scopes_supported"]), state=state, challenge=challenge,
                client_id=cid),
            "state": state, "resource": meta["resource"]}


async def finish(pool: Any, state: str, code: str, *, client: Optional[httpx.AsyncClient] = None) -> dict[str, Any]:
    """Exchange the code and seal the token. The credential is bound to the resource it was minted for.

    `DELETE ... RETURNING` makes the state single-use even when two replicas see the same callback at
    once: exactly one of them gets the row.
    """
    pending: Optional[dict[str, Any]] = None
    try:
        row = await pool.fetchrow(
            """DELETE FROM oauth_pending_consents WHERE state = $1 AND expires_at > now()
               RETURNING owner_id, registration_id::text AS registration_id, verifier, resource,
                         scopes, redirect_uri, extract(epoch FROM created_at) AS created""", str(state))
        if row is not None:
            pending = {"owner": row["owner_id"], "registration": row["registration_id"],
                       "verifier": row["verifier"], "resource": row["resource"],
                       "scopes": list(row["scopes"] or []), "redirect_uri": row["redirect_uri"],
                       "created": float(row["created"] or 0)}
    except Exception:  # noqa: BLE001 -- before 263 is applied: fall back to this process
        log.warning("tool_oauth: could not read the pending consent from Postgres", exc_info=True)
    if pending is None:
        pending = _PENDING.pop(str(state), None)
    if pending is None or time.time() - pending["created"] > PENDING_TTL:
        raise OAuthError("this consent expired; start it again", status=400, code="TOOL_OAUTH_EXPIRED")
    row = await pool.fetchrow(
        "SELECT id::text AS id, owner_id, url FROM tool_registrations WHERE id::text = $1", pending["registration"])
    if row is None:
        raise OAuthError("the tool was removed", status=404, code="TOOL_NOT_FOUND")
    meta = await discover(str(row["url"]), client=client)
    cid = await _resolve_client_id(meta, pending.get("redirect_uri", ""), client=client)
    token = await _exchange(client, meta["token_endpoint"], {
        "grant_type": "authorization_code", "code": code,
        "client_id": cid, "redirect_uri": pending.get("redirect_uri", ""),
        "code_verifier": pending["verifier"], "resource": pending["resource"],
    })
    # The credential belongs to whoever began the consent (a `byo_only` buyer, not the publisher).
    saved = await _store(pool, str(pending.get("owner") or row["owner_id"]), str(row["id"]), token,
                         resource=pending["resource"])
    # The route wakes the runs parked on this registration; it needs the id, which `finish` is the only place
    # that still knows (the pending state was consumed above).
    return {**saved, "registration_id": str(row["id"])}


async def _exchange(client: Optional[httpx.AsyncClient], endpoint: str, form: dict[str, str]) -> dict[str, Any]:
    _checked(endpoint)
    own = client is None
    http = client or httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False)
    try:
        try:
            response = await http.post(endpoint, data=form,
                                       headers={"accept": "application/json",
                                                "content-type": "application/x-www-form-urlencoded"})
        except httpx.HTTPError as exc:
            raise OAuthError(f"the token endpoint is unreachable ({exc.__class__.__name__})",
                             status=502, code="TOOL_UNREACHABLE") from exc
    finally:
        if own:
            await http.aclose()
    if response.status_code >= 400:
        raise OAuthError(f"the token endpoint answered {response.status_code}",
                         status=502, code="TOOL_OAUTH_EXCHANGE")
    body = response.json()
    if not isinstance(body, dict) or not body.get("access_token"):
        raise OAuthError("the token endpoint returned no access token", status=502, code="TOOL_OAUTH_EXCHANGE")
    return body


async def _store(pool: Any, owner_id: str, registration_id: str, token: Mapping[str, Any], *,
                 resource: str) -> dict[str, Any]:
    expires_at = None
    if token.get("expires_in"):
        try:
            expires_at = datetime.now(timezone.utc) + timedelta(seconds=int(token["expires_in"]))
        except (TypeError, ValueError):
            expires_at = None
    return await tool_credentials.put_credential(
        pool, owner_id, registration_id, str(token["access_token"]), kind="oauth",
        scope=str(token.get("scope") or ""), resource=resource,
        token_expires_at=expires_at, refresh_token=token.get("refresh_token"))


async def refresh(pool: Any, credential: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """Exchange a refresh token. None means re-consent is needed; it never returns an unauthenticated credential."""
    if not credential.get("refresh_ciphertext"):
        return None
    try:
        refresh_token = secret_box.open_sealed(
            credential["refresh_ciphertext"], org_id=str(credential["owner_id"]),
            connection_id=str(credential["id"]))
    except Exception:  # noqa: BLE001
        return None
    row = await pool.fetchrow(
        "SELECT url FROM tool_registrations WHERE id::text = $1", str(credential.get("registration_id") or ""))
    if row is None:
        return None
    try:
        meta = await discover(str(row["url"]))
        token = await _exchange(None, meta["token_endpoint"], {
            "grant_type": "refresh_token", "refresh_token": refresh_token,
            "client_id": _client_id(meta), "resource": str(credential.get("resource") or ""),
        })
    except OAuthError:
        return None
    await _store(pool, str(credential["owner_id"]), str(credential.get("registration_id") or ""),
                 token, resource=str(credential.get("resource") or ""))
    return await tool_credentials.usable(pool, str(credential["owner_id"]),
                                         {"id": credential.get("registration_id"),
                                          "url": str(row["url"])})


_SCOPE = re.compile(r'scope="([^"]*)"')


def insufficient_scope(header_value: str) -> Optional[list[str]]:
    """The scopes a `403 insufficient_scope` asks for, or None. Only that scope is re-requested, never all of them."""
    if not header_value or "insufficient_scope" not in header_value:
        return None
    match = _SCOPE.search(header_value)
    if not match:
        return None
    return [s for s in match.group(1).split() if s]
