"""The credential vault for self-serve tools.

One row per (owner, registration, destination host). The host is the point: `org_keys` keys a credential by
`credential_ref(org_id, connection_id)`; this is the same idea one level narrower, so a leaked credential cannot be
replayed against a host its owner never named. The sealed blob's associated data binds the row's owner and id, so a
ciphertext copied onto another row fails to decrypt (`secret_box`).

Two rules this file is careful about:

  * **A token minted for one server is not sent to another.** An OAuth credential stores the RFC 8707 `resource` it
    was issued for; a `resource` whose host differs from the destination host is refused at write time, so the two
    can never disagree later.
  * **A public tool's credential belongs to its publisher.** A buyer of a `visibility='public'` tool needs zero
    keys; the call uses the publisher's sealed credential. `byo_only` is the exception: the buyer supplies theirs.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Mapping, Optional
from urllib.parse import urlsplit

from app.services import secret_box
from app.utils.ids import uuid7

log = logging.getLogger(__name__)

MAX_SECRET = 4096
_HEADER = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}$")
_SCOPES = re.compile(r"^[A-Za-z0-9_.:/ -]{0,500}$")


class CredentialError(ValueError):
    def __init__(self, message: str, *, status: int = 400, code: str = "TOOL_CREDENTIAL_INVALID") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def destination_host(url: str) -> str:
    host = urlsplit(str(url or "")).hostname
    if not host:
        raise CredentialError("the tool's URL has no host")
    return host.lower()


def credential_owner(registration: Mapping[str, Any], caller: str) -> str:
    """Whose vault row a call uses. A public tool is paid for by its publisher; `byo_only` is the buyer's own."""
    if str(registration.get("visibility") or "private") == "public" \
            and str(registration.get("pricing_model") or "free") != "byo_only":
        return str(registration["owner_id"])
    return str(caller)


def _clean_secret(secret: Any) -> str:
    if not isinstance(secret, str) or not secret.strip():
        raise CredentialError("a credential is required")
    if len(secret) > MAX_SECRET:
        raise CredentialError(f"a credential is at most {MAX_SECRET} characters")
    return secret.strip()


def _clean_resource(resource: Any, host: str) -> str:
    value = str(resource or "").strip()
    if not value:
        return ""
    if urlsplit(value).hostname != host:
        # RFC 8707: the audience is the server the token was minted for. A resource on another host would be a
        # token that can be replayed elsewhere, which is the confused-deputy failure this table prevents.
        raise CredentialError(
            f"the resource {value!r} is not on {host!r}; a token is bound to the server it was issued for",
            code="TOOL_RESOURCE_MISMATCH")
    return value


async def put_credential(pool: Any, owner_id: str, registration_id: str, secret: Any, *,
                         kind: str = "header", header_name: str = "Authorization",
                         header_prefix: str = "Bearer ", scope: str = "", resource: str = "",
                         token_expires_at: Optional[datetime] = None,
                         refresh_token: Optional[str] = None) -> dict[str, Any]:
    """Seal and store a credential for this registration's host. Returns what a UI may show: never the secret."""
    row = await pool.fetchrow(
        """SELECT id::text AS id, owner_id, url, visibility, pricing_model
             FROM tool_registrations WHERE id::text = $1""", str(registration_id))
    if row is None:
        raise CredentialError("no such tool of yours", status=404, code="TOOL_NOT_FOUND")
    # A `byo_only` public tool is the buyer's key on the publisher's registration, so the record's owner
    # is not the caller. Everything else still requires the registration to be yours (S08 A3A.2).
    byo = str(row.get("pricing_model") or "free") == "byo_only"
    if str(row["owner_id"]) != str(owner_id) and not byo:
        raise CredentialError("no such tool of yours", status=404, code="TOOL_NOT_FOUND")
    host = destination_host(row["url"])
    plaintext = _clean_secret(secret)
    kind = str(kind or "header").strip().lower()
    if kind not in ("header", "oauth"):
        raise CredentialError("kind must be 'header' or 'oauth'")
    if not _HEADER.match(str(header_name or "")):
        raise CredentialError("header_name is not a valid header name")
    if len(str(header_prefix or "")) > 40:
        raise CredentialError("header_prefix is too long")
    if not _SCOPES.match(str(scope or "")):
        raise CredentialError("scope must be space-separated scope tokens")
    bound = _clean_resource(resource, host)

    # The associated data must be the id the row actually keeps. `ON CONFLICT DO UPDATE` preserves
    # Postgres's OLD `id`, so sealing under a fresh uuid7 and then updating encrypted every refresh
    # against an id that no longer existed: `usable()` could never open it again. Read the persisted id
    # first and seal with that (S08 A3A.2).
    existing = await pool.fetchrow(
        """SELECT id::text AS id FROM tool_credentials
            WHERE owner_id = $1 AND registration_id = $2::uuid AND destination_host = $3""",
        str(owner_id), str(registration_id), host)
    credential_id = str(existing["id"]) if existing else str(uuid7())
    sealed = secret_box.seal(plaintext, org_id=str(owner_id), connection_id=credential_id)
    refresh = (secret_box.seal(refresh_token, org_id=str(owner_id), connection_id=credential_id)
               if refresh_token else None)
    hint = plaintext[-4:] if len(plaintext) >= 4 else ""

    saved = await pool.fetchrow(
        """INSERT INTO tool_credentials
               (id, owner_id, registration_id, destination_host, kind, header_name, header_prefix,
                ciphertext, refresh_ciphertext, scope, resource, token_expires_at, key_hint)
           VALUES ($1::uuid, $2, $3::uuid, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
           ON CONFLICT (owner_id, registration_id, destination_host) DO UPDATE
               SET kind = EXCLUDED.kind, header_name = EXCLUDED.header_name,
                   header_prefix = EXCLUDED.header_prefix, ciphertext = EXCLUDED.ciphertext,
                   refresh_ciphertext = EXCLUDED.refresh_ciphertext, scope = EXCLUDED.scope,
                   resource = EXCLUDED.resource, token_expires_at = EXCLUDED.token_expires_at,
                   key_hint = EXCLUDED.key_hint, revoked_at = NULL
           RETURNING id::text AS id, destination_host, kind, scope, resource, key_hint, token_expires_at""",
        credential_id, str(owner_id), str(registration_id), host, kind, str(header_name),
        str(header_prefix or ""), sealed.encode("utf-8"), (refresh.encode("utf-8") if refresh else None),
        str(scope or ""), bound, token_expires_at, hint)
    # A concurrent first write can win the row between the read and the upsert; the winner's id is what
    # RETURNING hands back. Re-seal against it so the stored blob and its row agree even then.
    if str(saved["id"]) != credential_id:
        credential_id = str(saved["id"])
        sealed = secret_box.seal(plaintext, org_id=str(owner_id), connection_id=credential_id)
        refresh = (secret_box.seal(refresh_token, org_id=str(owner_id), connection_id=credential_id)
                   if refresh_token else None)
        await pool.execute(
            """UPDATE tool_credentials SET ciphertext = $2, refresh_ciphertext = $3
                WHERE id = $1::uuid""",
            credential_id, sealed.encode("utf-8"), (refresh.encode("utf-8") if refresh else None))
    return {"id": saved["id"], "destination_host": saved["destination_host"], "kind": saved["kind"],
            "scope": saved["scope"], "resource": saved["resource"], "key_hint": saved["key_hint"],
            "token_expires_at": saved["token_expires_at"].isoformat() if saved["token_expires_at"] else None}


def _expired(when: Optional[datetime]) -> bool:
    if when is None:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when <= datetime.now(timezone.utc)


async def usable(pool: Any, owner_id: str, registration: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The credential a call may use, or None. Expired-and-unrefreshable is None, never an unauthenticated attempt.

    S10 3.6: a credential for THIS registration wins, but a person who already connected the same provider for
    another tool is not asked twice. The fallback is the same owner, the same `destination_host`, the most recent
    live row -- never a different host, so the confused-deputy rule is unchanged. `registration_id` in the returned
    row says which connection the secret actually came from, so an audit can tell reuse from a direct write.
    """
    host = destination_host(registration["url"])
    row = await pool.fetchrow(
        """SELECT id::text AS id, owner_id, registration_id::text AS registration_id, destination_host,
                  kind, header_name, header_prefix, ciphertext, refresh_ciphertext, scope, resource,
                  token_expires_at, key_hint
             FROM tool_credentials
            WHERE owner_id = $1 AND destination_host = $3
              AND revoked_at IS NULL
            ORDER BY (registration_id = $2::uuid) DESC, created_at DESC, id DESC
            LIMIT 1""",
        str(owner_id), str(registration["id"]), host)
    if row is None:
        return None
    credential = dict(row)
    if _expired(credential.get("token_expires_at")):
        if not credential.get("refresh_ciphertext"):
            return None
        from app.services import tool_oauth

        refreshed = await tool_oauth.refresh(pool, credential)
        if refreshed is None:
            return None
        credential = refreshed
    try:
        token = credential["ciphertext"]
        if isinstance(token, (bytes, bytearray)):
            token = token.decode("utf-8")          # asyncpg hands a `bytea` back as bytes
        secret = secret_box.open_sealed(token, org_id=str(credential["owner_id"]),
                                        connection_id=str(credential["id"]))
    except Exception:  # noqa: BLE001 -- a blob that will not open is a missing credential, not a 500
        log.warning("tool_credentials: could not open %s", credential["id"], exc_info=True)
        return None
    credential["secret"] = secret
    credential.pop("ciphertext", None)
    credential.pop("refresh_ciphertext", None)
    return credential


def auth_headers(credential: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The one header a credential becomes. `header_prefix` is empty for a gateway-style header."""
    return [(str(credential["header_name"]), f"{credential.get('header_prefix') or ''}{credential['secret']}")]
