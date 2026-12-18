"""A person's own provider keys, and the models they brought (docs/blinkit/slice03spec.md §3.1, §3.4, §3.5).

The chat key lives in the browser (`lib/byok/vault.ts`, mode 1) and never reaches kell, which is right for chat. A
kernel run cannot use it: the worker makes the model call on a machine the browser is not on. So this module is
**mode 2** — a key stored server-side for runs — and it says so plainly rather than pretending otherwise:

    kell can decrypt this key while a run is using it.

What bounds that exposure:

  * `secret_box` at rest (AES-256-GCM, org key from the environment, associated data binding the row's owner and id);
  * a key is bound to ONE host (`base_url`), and a connection that reaches another host is refused, not retried there;
  * a `scope='way'` key belongs to one procedure and is used only for runs of it — never for chat, never for another
    Way — and a caller can never name the key it wants used (the lookup is by the Way, not by the caller);
  * no key reaches a sandbox. The run token stays the only credential a sandbox holds.

Everything a browser is shown goes through `public()`; the ciphertext never leaves this module except through
`open_key`, which is called by the gateway at the moment of the call and discards the plaintext when it returns.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import urlparse

import httpx

from app.providers import url_guard
from app.providers.types import Connection, ProviderCallDenied, UnitSpec
from app.services import secret_box
from app.services.url_guard import AuthUrlError, check_auth_url
from app.utils.ids import uuid7_str

SCOPES = ("chat", "runs", "way")

#: The hosts a key may be bound to. A key pasted for a provider goes to the provider's own API and nowhere else: a
#: typo'd or hostile host would otherwise receive the secret. Loopback is allowed for a person testing a gateway.
KNOWN_HOSTS: dict[str, tuple[str, ...]] = {
    "deepinfra": ("api.deepinfra.com",),
    "openai": ("api.openai.com",),
    "anthropic": ("api.anthropic.com",),
    "openrouter": ("openrouter.ai",),
    "groq": ("api.groq.com",),
    "together": ("api.together.xyz",),
    "mistral": ("api.mistral.ai",),
    "huggingface": ("api-inference.huggingface.co", "router.huggingface.co"),
    "hinoki": ("inference.hinoki.security", "api.hinoki.ai"),
}
LOOPBACK = ("localhost", "127.0.0.1", "::1")


class UserModelError(ValueError):
    """A refusal a person can read. `status` is the HTTP code the route answers with."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class StoredKey:
    """One row of `user_provider_keys`, as the gateway needs it. Never carries the plaintext."""

    id: str
    owner_id: str
    provider: str
    base_url: str
    label: str
    scope: str
    way_row_id: Optional[str]
    per_run_cap_paise: Optional[int]
    daily_spend_cap_paise: Optional[int]
    auth_url: Optional[str]
    destination_host: Optional[str]
    key_hint: str


def _host(url: str) -> str:
    try:
        return (urlparse(url or "").hostname or "").strip().lower()
    except ValueError:
        return ""


def check_base_url(provider: str, base_url: str) -> str:
    """The host a key for `provider` may be bound to, or a refusal.

    A provider with no known API takes any https host (a person's own compatible gateway) — the value of `base_url` is
    then what keeps the key there, which is the same rule one step later. A known provider is held to its own API so a
    pasted key cannot be pointed at somewhere it would be harvested.
    """
    provider = (provider or "").strip().lower()
    try:
        parsed = urlparse(base_url or "")
    except ValueError as exc:
        raise UserModelError("that base_url is not a URL") from exc
    if parsed.scheme not in ("https", "http"):
        raise UserModelError("a key's base_url must be https (http only for localhost)")
    host = (parsed.hostname or "").lower()
    if not host:
        raise UserModelError("that base_url has no host")
    if parsed.scheme == "http" and host not in LOOPBACK:
        raise UserModelError("a key may only be sent over https, except to localhost")
    known = KNOWN_HOSTS.get(provider)
    if known and host not in known and host not in LOOPBACK:
        raise UserModelError(
            f"a {provider} key goes to {known[0]} and nowhere else; {host!r} is not that host. "
            f"To send it somewhere else, use a provider name kell does not know (it then trusts your base_url).")
    return base_url.rstrip("/")


def _check_scope(scope: str, way_row_id: Optional[str]) -> str:
    scope = (scope or "runs").strip().lower()
    if scope not in SCOPES:
        raise UserModelError(f"scope must be one of {', '.join(SCOPES)}")
    if scope == "way" and not way_row_id:
        raise UserModelError("a key with scope 'way' must name the Way it belongs to")
    if scope != "way" and way_row_id:
        raise UserModelError("only a scope 'way' key belongs to a Way")
    return scope


def public(row: Mapping[str, Any]) -> dict[str, Any]:
    """What a browser may see: never the ciphertext, never more of the key than its hint."""
    return {
        "id": str(row["id"]),
        "provider": row["provider"],
        "base_url": row["base_url"],
        "label": row.get("label") or "",
        "scope": row["scope"],
        "way_row_id": str(row["way_row_id"]) if row.get("way_row_id") else None,
        "per_run_cap_paise": int(row["per_run_cap_paise"]) if row.get("per_run_cap_paise") is not None else None,
        "daily_spend_cap_paise": int(row["daily_spend_cap_paise"])
        if row.get("daily_spend_cap_paise") is not None else None,
        "auth_url": row.get("auth_url") or None,
        "destination_host": row.get("destination_host") or _host(row.get("base_url") or ""),
        "key_hint": row.get("key_hint") or "",
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        "revoked_at": row["revoked_at"].isoformat() if row.get("revoked_at") else None,
    }


# ------------------------------------------------------------------ writing

async def put_key(pool: Any, *, owner_id: str, provider: str, base_url: str, api_key: str, label: str = "",
                  scope: str = "runs", way_row_id: Optional[str] = None,
                  per_run_cap_paise: Optional[int] = None,
                  daily_spend_cap_paise: Optional[int] = None,
                  auth_url: Optional[str] = None) -> dict[str, Any]:
    """Store (or replace) one of this person's keys. The same (owner, provider, label) is one row."""
    secret = (api_key or "").strip()
    if not secret:
        raise UserModelError("the key is empty")
    if len(secret) < 8:
        raise UserModelError("that does not look like a key")
    provider = (provider or "").strip().lower()
    if not provider:
        raise UserModelError("name the provider this key is for")
    base_url = check_base_url(provider, base_url)
    scope = _check_scope(scope, way_row_id)
    if per_run_cap_paise is not None and per_run_cap_paise < 0:
        raise UserModelError("a per-run cap cannot be negative")
    if daily_spend_cap_paise is not None and daily_spend_cap_paise < 0:
        raise UserModelError("a daily cap cannot be negative")
    # S10 3.6: the optional "get a key here" page is display-only, and it must share the key's own registrable
    # domain. A key bound to api.exa.ai may not point its signup link at exa-keys.evil.com.
    auth_url = str(auth_url or "").strip()
    try:
        check_auth_url(base_url, auth_url)
    except AuthUrlError as exc:
        raise UserModelError(f"{exc.code}: {exc}", exc.status) from exc
    destination_host = _host(base_url) or None
    label = (label or "").strip()[:80]
    key_id = uuid7_str()
    try:
        sealed = secret_box.seal(secret, org_id=str(owner_id), connection_id=key_id)
    except secret_box.SecretBoxError as exc:
        raise UserModelError(f"keys cannot be stored on this server yet: {exc}", 503) from exc
    row = await pool.fetchrow(
        """INSERT INTO user_provider_keys
             (id, owner_id, provider, base_url, label, scope, way_row_id, per_run_cap_paise, ciphertext, key_hint,
              auth_url, destination_host, daily_spend_cap_paise)
           VALUES ($1::uuid, $2, $3, $4, $5, $6, $7::uuid, $8, $9, $10, $11, $12, $13)
           ON CONFLICT (owner_id, provider, label) DO UPDATE SET
             base_url = EXCLUDED.base_url, scope = EXCLUDED.scope, way_row_id = EXCLUDED.way_row_id,
             per_run_cap_paise = EXCLUDED.per_run_cap_paise, ciphertext = EXCLUDED.ciphertext,
             key_hint = EXCLUDED.key_hint, auth_url = EXCLUDED.auth_url,
             destination_host = EXCLUDED.destination_host,
             daily_spend_cap_paise = EXCLUDED.daily_spend_cap_paise, revoked_at = NULL
           RETURNING *""",
        key_id, str(owner_id), provider, base_url, label, scope, way_row_id, per_run_cap_paise, sealed,
        secret_box.hint(secret), auth_url or None, destination_host, daily_spend_cap_paise)
    return public(row)


def is_deepinfra_url(url: Optional[str]) -> bool:
    """True iff `url` targets DeepInfra's exact API host (`api.deepinfra.com`)."""
    return _host(str(url or "")) == "api.deepinfra.com"


async def probe_models(base_url: str, *, api_key: Optional[str] = None) -> dict[str, Any]:
    """S10 3.6 + Slice 17: `GET {base_url}/models` for the Models page & Studio Verification Modal.

    Accepts an optional transient `api_key` (never logged or stored here) so auth-gated OpenAI-compatible
    providers like Hinoki (`https://api.hinoki.ai/v1`) can immediately list their models during onboarding.
    If `base_url` is DeepInfra (`api.deepinfra.com`), Kell's platform `DEEPINFRA_KEY` is used directly.
    Every dialled URL passes the SSRF guard, redirects are refused, and the call is capped at 5 s.
    """
    raw = str(base_url or "").strip().rstrip("/")
    if not raw:
        raise UserModelError("give the model server's base URL")
    try:
        await url_guard.check_endpoint(raw)
    except ProviderCallDenied as exc:
        raise UserModelError(f"that URL is not allowed: {exc}", 422) from exc
    host = _host(raw)
    if not host:
        raise UserModelError("that base URL has no host")
    target = f"{raw}/models"
    headers = {"accept": "application/json"}
    effective_key = str(api_key).strip() if (api_key and str(api_key).strip()) else ""
    if is_deepinfra_url(raw):
        from app.tool_routing.providers import deepinfra_key
        effective_key = deepinfra_key() or effective_key
    if effective_key:
        headers["authorization"] = f"Bearer {effective_key}"
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
            response = await client.get(target, headers=headers)
    except httpx.HTTPError as exc:
        raise UserModelError(f"the model server is unreachable: {exc.__class__.__name__}", 502) from exc
    if response.status_code in (401, 403):
        return {"base_url": raw, "destination_host": host, "models": [], "auth_required": True}
    if 300 <= response.status_code < 400:
        raise UserModelError("the model server redirected; a redirect is a new destination and needs its own check", 502)
    if response.status_code >= 400:
        raise UserModelError(f"the model server answered {response.status_code}", 502)
    try:
        body = response.json()
    except ValueError as exc:
        raise UserModelError("the model server did not answer with JSON", 502) from exc
    items = body.get("data") if isinstance(body, Mapping) else None
    if not isinstance(items, list) and isinstance(body, Mapping):
        items = body.get("models")                       # some compatible servers use a `models` key
    ids: list[str] = []
    for item in items or []:
        if not isinstance(item, Mapping):
            continue
        model_id = str(item.get("id") or item.get("name") or "").strip()
        if model_id and model_id not in ids:
            ids.append(model_id)
    return {"base_url": raw, "destination_host": host, "models": ids[:200], "auth_required": False}


async def revoke_key(pool: Any, *, owner_id: str, key_id: str) -> bool:
    """Mark a key unusable. The row stays (so its spend history keeps its name); the ciphertext is destroyed."""
    gone = await pool.fetchrow(
        """UPDATE user_provider_keys SET revoked_at = now(), ciphertext = ''
           WHERE id = $1::uuid AND owner_id = $2 AND revoked_at IS NULL RETURNING id""",
        str(key_id), str(owner_id))
    return gone is not None


# ------------------------------------------------------------------ reading

async def list_keys(pool: Any, *, owner_id: str, include_revoked: bool = False) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        """SELECT * FROM user_provider_keys
           WHERE owner_id = $1 AND ($2 OR revoked_at IS NULL)
           ORDER BY created_at DESC""", str(owner_id), bool(include_revoked))
    return [public(r) for r in rows]


def _stored(row: Mapping[str, Any]) -> StoredKey:
    return StoredKey(
        id=str(row["id"]), owner_id=row["owner_id"], provider=row["provider"], base_url=row["base_url"],
        label=row.get("label") or "", scope=row["scope"],
        way_row_id=str(row["way_row_id"]) if row.get("way_row_id") else None,
        per_run_cap_paise=int(row["per_run_cap_paise"]) if row.get("per_run_cap_paise") is not None else None,
        daily_spend_cap_paise=int(row["daily_spend_cap_paise"])
        if row.get("daily_spend_cap_paise") is not None else None,
        auth_url=row.get("auth_url") or None,
        destination_host=(row.get("destination_host") or _host(row.get("base_url") or "") or None),
        key_hint=row.get("key_hint") or "")


async def key_for_way(pool: Any, *, way_row_id: str) -> Optional[StoredKey]:
    """The creator's key for one Way, if it has one. Looked up BY THE WAY, never by the caller (§3.2).

    This is the rule that stops a buyer spending a creator's account on a different Way: the buyer never names a key,
    the run names its Way, and only that Way's own credential can answer.
    """
    row = await pool.fetchrow(
        """SELECT * FROM user_provider_keys
           WHERE way_row_id = $1::uuid AND scope = 'way' AND revoked_at IS NULL
           ORDER BY created_at DESC LIMIT 1""", str(way_row_id))
    return _stored(row) if row is not None else None


async def keys_for_owner(pool: Any, *, owner_id: str) -> list[StoredKey]:
    """This person's own keys (scope 'runs' or 'chat') for their own runs, and any of their 'way' keys, which are only
    ever served through `key_for_way`."""
    rows = await pool.fetch(
        """SELECT * FROM user_provider_keys
           WHERE owner_id = $1 AND scope IN ('runs', 'chat') AND revoked_at IS NULL
           ORDER BY created_at ASC""", str(owner_id))
    return [_stored(r) for r in rows]


async def open_key(pool: Any, *, key_id: str) -> str:
    """Decrypt one key for ONE call. The plaintext lives in the caller's stack and nowhere else."""
    row = await pool.fetchrow("SELECT * FROM user_provider_keys WHERE id = $1::uuid AND revoked_at IS NULL",
                              str(key_id))
    if row is None:
        raise UserModelError("that key is not stored (or was revoked)", 404)
    try:
        return secret_box.open_sealed(row["ciphertext"], org_id=str(row["owner_id"]), connection_id=str(row["id"]))
    except secret_box.SecretBoxError as exc:
        raise UserModelError(f"that key cannot be decrypted: {exc}", 409) from exc


# ------------------------------------------------------------------ spend

async def spend_by_key(pool: Any, *, owner_id: str) -> dict[str, dict[str, Any]]:
    """How much each of this person's connections has cost, summed from `model_attempts` (§3.6 section 2).

    A stored key's "connection" is `userkey:<key id>` (see `registry`); a custom listing's is its provider's. The
    readout is the sum of what actually ran, not an estimate, so it is the same number the record holds.
    """
    rows = await pool.fetch(
        """SELECT connection,
                  count(*) FILTER (WHERE outcome = 'ok')       AS calls,
                  count(*) FILTER (WHERE outcome <> 'ok')      AS refused,
                  coalesce(sum(cost_usd), 0)                   AS cost_usd,
                  max(at)                                      AS last_at
             FROM model_attempts
            WHERE owner_id = $1
            GROUP BY connection""", str(owner_id))
    return {str(r["connection"]): {"calls": int(r["calls"]), "refused": int(r["refused"]),
                                   "cost_usd": float(r["cost_usd"]), "last_at": r["last_at"].isoformat()
                                   if r["last_at"] else None}
            for r in rows}


# ------------------------------------------------------------------ custom models

async def put_model(pool: Any, *, owner_id: str, model: str, display_name: str = "",
                    context_tokens: Optional[int] = None, input_per_mtok: Optional[float] = None,
                    output_per_mtok: Optional[float] = None,
                    provider_key: Optional[str] = None,
                    base_url: Optional[str] = None,
                    visibility: str = "private") -> dict[str, Any]:
    """A model this person brought (from any OpenAI-compatible company, keyed or keyless)."""
    model = (model or "").strip()
    if not model:
        raise UserModelError("the model id is empty")
    vis = str(visibility or "private").strip().lower()
    if vis not in ("private", "public"):
        raise UserModelError("visibility must be 'private' or 'public'")
    if (input_per_mtok is None) != (output_per_mtok is None):
        raise UserModelError("give both prices, or neither (an unpriced listing cannot price a Way)")
    if input_per_mtok is not None and (input_per_mtok < 0 or output_per_mtok < 0):
        raise UserModelError("a price cannot be negative")
    if context_tokens is not None and context_tokens <= 0:
        raise UserModelError("context must be a positive number of tokens")
    clean_base = check_base_url("custom", base_url) if (base_url and str(base_url).strip()) else None
    if provider_key is not None:
        owned = await pool.fetchval("SELECT 1 FROM user_provider_keys WHERE id = $1::uuid AND owner_id = $2 "
                                    "AND revoked_at IS NULL", str(provider_key), str(owner_id))
        if not owned:
            raise UserModelError("that key is not one of yours", 404)
    # Case-insensitive upsert: if this owner already registered the same model with different casing,
    # reuse its stored key so we update in place instead of creating case-duplicate listings.
    try:
        existing_model = await pool.fetchval(
            "SELECT model FROM custom_model_listings WHERE owner_id = $1 AND lower(model) = lower($2) LIMIT 1",
            str(owner_id), model,
        )
        if existing_model:
            model = str(existing_model)
    except Exception:  # noqa: BLE001
        pass
    try:
        row = await pool.fetchrow(
            """INSERT INTO custom_model_listings
                 (id, owner_id, provider_key, model, display_name, context_tokens, input_per_mtok, output_per_mtok,
                  visibility, base_url)
               VALUES ($1::uuid, $2, $3::uuid, $4, $5, $6, $7, $8, $9, $10)
               ON CONFLICT (owner_id, model) DO UPDATE SET
                 provider_key = EXCLUDED.provider_key, display_name = EXCLUDED.display_name,
                 context_tokens = EXCLUDED.context_tokens, input_per_mtok = EXCLUDED.input_per_mtok,
                 output_per_mtok = EXCLUDED.output_per_mtok, visibility = EXCLUDED.visibility,
                 base_url = COALESCE(EXCLUDED.base_url, custom_model_listings.base_url),
                 revoked_at = NULL
               RETURNING *""",
            uuid7_str(), str(owner_id), provider_key, model, (display_name or "").strip()[:120], context_tokens,
            input_per_mtok, output_per_mtok, vis, clean_base)
    except Exception:  # noqa: BLE001 -- pre-274 DB fallback without base_url column
        row = await pool.fetchrow(
            """INSERT INTO custom_model_listings
                 (id, owner_id, provider_key, model, display_name, context_tokens, input_per_mtok, output_per_mtok, visibility)
               VALUES ($1::uuid, $2, $3::uuid, $4, $5, $6, $7, $8, $9)
               ON CONFLICT (owner_id, model) DO UPDATE SET
                 provider_key = EXCLUDED.provider_key, display_name = EXCLUDED.display_name,
                 context_tokens = EXCLUDED.context_tokens, input_per_mtok = EXCLUDED.input_per_mtok,
                 output_per_mtok = EXCLUDED.output_per_mtok, visibility = EXCLUDED.visibility, revoked_at = NULL
               RETURNING *""",
            uuid7_str(), str(owner_id), provider_key, model, (display_name or "").strip()[:120], context_tokens,
            input_per_mtok, output_per_mtok, vis)
    return public_model(row)


async def revoke_model(pool: Any, *, owner_id: str, model_row_id: str) -> bool:
    gone = await pool.fetchrow(
        "UPDATE custom_model_listings SET revoked_at = now() WHERE id = $1::uuid AND owner_id = $2 "
        "AND revoked_at IS NULL RETURNING id", str(model_row_id), str(owner_id))
    return gone is not None


def public_model(row: Mapping[str, Any]) -> dict[str, Any]:
    unpriced = row.get("input_per_mtok") is None
    return {
        "id": str(row["id"]),
        "model": row["model"],
        "display_name": row.get("display_name") or "",
        "context_tokens": int(row["context_tokens"]) if row.get("context_tokens") is not None else None,
        "input_per_mtok": float(row["input_per_mtok"]) if not unpriced else None,
        "output_per_mtok": float(row["output_per_mtok"]) if row.get("output_per_mtok") is not None else None,
        # A listing without a price is usable and marked, and a Way may not be priced from it (§3.6).
        "unpriced": unpriced,
        "provider_key": str(row["provider_key"]) if row.get("provider_key") else None,
        "visibility": str(row.get("visibility") or "private"),
        "trust_tier": str(row.get("trust_tier") or "unreviewed"),
        "retention_policy": str(row.get("retention_policy") or "unknown"),
        "base_url": row.get("base_url") or None,
        "domain_verified": row.get("domain_verified_at") is not None,
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        "revoked_at": row["revoked_at"].isoformat() if row.get("revoked_at") else None,
    }


async def list_models(pool: Any, *, owner_id: str, include_revoked: bool = False) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        """SELECT * FROM custom_model_listings
           WHERE owner_id = $1 AND ($2 OR revoked_at IS NULL)
           ORDER BY created_at DESC""", str(owner_id), bool(include_revoked))
    return [public_model(r) for r in rows]


async def unpriced_models(pool: Any, *, owner_id: str) -> set[str]:
    """The model ids this person brought without a price: a Way priced from one of these is refused at publish."""
    rows = await pool.fetch(
        """SELECT model FROM custom_model_listings
           WHERE owner_id = $1 AND revoked_at IS NULL AND input_per_mtok IS NULL""", str(owner_id))
    return {str(r["model"]) for r in rows}


def describe(keys: Sequence[dict[str, Any]]) -> str:
    """One sentence for the page and the docs, so the honest cost of mode 2 is said in the product itself."""
    if not keys:
        return "You have no keys stored. Ways run on kell's own models."
    return ("While a run uses one of your keys, kell can decrypt it. Chat keeps keys in your browser; a Way runs on "
            "kell's servers, so the key has to be here for that run.")


def as_json(value: Any) -> Any:  # small helper for callers that hold a jsonb column as text
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


# ------------------------------------------------------------------ which credential a RUN uses

#: Data classes that may only be sent to an endpoint that has DECLARED zero retention. `USER_PRIVATE`
#: is the gateway's default and is what platform endpoints accept; these are the stricter ones, where
#: "we do not keep it" has to be a declaration rather than an assumption.
STRICT_CLASSES = frozenset({
    "EXECUTION_SECRET", "PERSONAL_DATA", "CONFIDENTIAL_DATA", "SECURITY_DATA", "AUDIT_DATA",
})


@dataclass(frozen=True)
class RunModel:
    """The credential choice for one run's model call."""

    tier: str                       # platform | creator | byo
    key: Optional[StoredKey] = None
    listing: Optional[dict[str, Any]] = None
    reason: str = ""


@dataclass(frozen=True)
class RunRow:
    owner_id: Optional[str]
    way_row_id: Optional[str]


async def run_row(pool: Any, run_id: str) -> Optional[RunRow]:
    """The buyer and the Way behind a run. The kernel sends `run-<uuid>`; the row is keyed by uuid."""
    if not run_id:
        return None
    ident = run_id.strip()
    if ident.startswith("run-"):
        ident = ident[4:]
    row = await pool.fetchrow(
        "SELECT owner_id, procedure_row_id FROM way_runs WHERE id = $1::uuid", ident)
    if row is None:
        return None
    way = row["procedure_row_id"]
    return RunRow(owner_id=(str(row["owner_id"]) if row["owner_id"] else None),
                  way_row_id=(str(way) if way else None))


async def listing_for_model(pool: Any, *, model: str, owner_id: Optional[str]) -> Optional[dict[str, Any]]:
    """The listing that names this model (by model ID or `custom:<uuid>`): the caller's own first, then public."""
    raw = (model or "").strip()
    if raw.startswith("custom:"):
        cid = raw[7:].strip()
        rows = await pool.fetch(
            """SELECT * FROM custom_model_listings
                WHERE id::text = $1 AND revoked_at IS NULL
                  AND (visibility = 'public' OR owner_id = $2)
                LIMIT 1""",
            cid,
            owner_id,
        )
        return dict(rows[0]) if rows else None
    rows = await pool.fetch(
        """SELECT * FROM custom_model_listings
            WHERE lower(model) = lower($1) AND revoked_at IS NULL
              AND (visibility = 'public' OR owner_id = $2)
            ORDER BY (owner_id = $2) DESC, created_at DESC
            LIMIT 1""", raw, owner_id)
    return dict(rows[0]) if rows else None


async def key_row(pool: Any, key_id: str) -> Optional[StoredKey]:
    row = await pool.fetchrow(
        "SELECT * FROM user_provider_keys WHERE id = $1::uuid AND revoked_at IS NULL", str(key_id))
    return _stored(row) if row is not None else None


async def run_spend_usd(pool: Any, run_id: str) -> float:
    """What this run has spent so far, summed from the record the attempts module writes."""
    ident = (run_id or "").strip()
    if ident.startswith("run-"):
        ident = ident[4:]
    if not ident:
        return 0.0
    try:
        total = await pool.fetchval(
            "SELECT COALESCE(SUM(cost_usd), 0) FROM model_attempts WHERE run_id = $1::uuid", ident)
    except Exception:  # noqa: BLE001 -- a missing record means "unknown", and unknown is not over a cap
        return 0.0
    return float(total or 0.0)


def connection_for_key(key: StoredKey, *, model: str, listing: Optional[dict[str, Any]] = None,
                       provider_model: Optional[str] = None) -> tuple[Connection, UnitSpec]:
    """A one-model connection over a stored key, so the whole gateway (failover, budget, ledger,
    health) runs unchanged: the key is just another credential reference on an endpoint.

    `base_url` comes from the KEY, not from a registry record: that binding is what stops a stolen
    row being replayed somewhere its owner never named (3.4).
    """
    price_in = listing.get("input_per_mtok") if listing else None
    price_out = listing.get("output_per_mtok") if listing else None
    spec = UnitSpec(
        model=model,
        provider_model=provider_model,
        input_per_mtok=float(price_in) if price_in is not None else None,
        output_per_mtok=float(price_out) if price_out is not None else None,
    )
    allowed = tuple(listing["allowed_data_classes"]) if listing and listing.get("allowed_data_classes") else ("public",)
    conn = Connection(
        connection_id=f"userkey:{key.id}",
        kind="openai_compatible",
        base_url=key.base_url,
        units=(spec,),
        owner=key.owner_id,
        provider=key.provider,
        credential_ref=f"userkey:{key.id}",
        credential_owner="customer",
        allowed_data_classes=allowed,
    )
    return conn, spec


async def resolve_for_run(pool: Any, *, run_id: str, model: str,
                          platform_provider: Optional[str] = None,
                          platform_destination_host: Optional[str] = None) -> RunModel:
    """Pick the tier for this run's model call (3.2). Never raises for "no key": platform is the default.

    The Way is the buyer's, the credential is the creator's. A creator key is chosen BY THE WAY THE
    RUN NAMES, never by the caller, so a buyer cannot spend somebody else's account on a different Way.
    """
    row = await run_row(pool, run_id)
    listing = await listing_for_model(pool, model=model, owner_id=row.owner_id if row else None)
    if listing and str(listing.get("trust_tier") or "") == "quarantined":
        reason = listing.get("quarantine_reason") or "custom model endpoint quarantined"
        raise UserModelError(f"ENDPOINT_QUARANTINED: {reason}", 403)
    if listing and listing.get("provider_key"):
        key = await key_row(pool, str(listing["provider_key"]))
        if key is not None:
            is_public_verified = (
                str(listing.get("visibility") or "private") == "public"
                and str(listing.get("trust_tier") or "creator_attested") in ("verified", "creator_attested", "drift_pending")
            )
            if key.scope == "way":
                if not row or not row.way_row_id or str(key.way_row_id) != row.way_row_id:
                    raise UserModelError(
                        "this model is served by a creator key for a different Way; a key is used only by the "
                        "Way that owns it", 403)
                tier = "creator"
            elif is_public_verified:
                # Slice 17: a public creator-attested/verified model (e.g. Hinoki) is callable across Ways
                # using its publisher's bound key with Slice 14 `model_host` attribution.
                tier = "creator"
            else:
                if not row or not row.owner_id or key.owner_id != row.owner_id:
                    raise UserModelError(
                        "that model is listed privately by somebody else; a person's key is never used for "
                        "another person's run", 403)
                tier = "byo"
            await _check_run_cap(pool, run_id=run_id, key=key, model=model)
            return RunModel(tier=tier, key=key, listing=listing,
                            reason=f"{tier} key {key.key_hint or key.id}")
    elif listing and listing.get("base_url"):
        # Slice 17: Any OpenAI-compatible endpoint routes via `listing['base_url']` through keळ's governed gateway.
        # If the URL is DeepInfra (`api.deepinfra.com`), directly inject Kell's platform `DEEPINFRA_KEY` (billed to users).
        listing_base = str(listing["base_url"]).strip().rstrip("/")
        if is_deepinfra_url(listing_base):
            synth_key = StoredKey(
                id=f"platform_deepinfra:{listing['id']}",
                owner_id=str(listing.get("owner_id") or ""),
                provider="deepinfra",
                base_url=listing_base,
                label=str(listing.get("display_name") or "DeepInfra"),
                scope="runs",
                way_row_id=None,
                per_run_cap_paise=None,
                daily_spend_cap_paise=None,
                auth_url=None,
                destination_host="api.deepinfra.com",
                key_hint="kell:deepinfra",
            )
            return RunModel(
                tier="platform",
                key=synth_key,
                listing=listing,
                reason=f"platform DeepInfra key ({listing_base})",
            )
        is_public_verified = (
            str(listing.get("visibility") or "private") == "public"
            and str(listing.get("trust_tier") or "creator_attested") in ("verified", "creator_attested", "drift_pending")
        )
        if not is_public_verified and (not row or not row.owner_id or str(listing.get("owner_id") or "") != row.owner_id):
            raise UserModelError(
                "that custom model endpoint is a private unverified draft belonging to another creator", 403)
        synth_key = StoredKey(
            id=f"keyless:{listing['id']}",
            owner_id=str(listing.get("owner_id") or ""),
            provider="custom",
            base_url=listing_base,
            label=str(listing.get("display_name") or _host(listing_base) or "custom"),
            scope="runs",
            way_row_id=None,
            per_run_cap_paise=None,
            daily_spend_cap_paise=None,
            auth_url=None,
            destination_host=_host(listing_base) or None,
            key_hint="keyless",
        )
        return RunModel(
            tier="creator" if is_public_verified else "byo",
            key=synth_key,
            listing=listing,
            reason=f"custom endpoint {listing_base}",
        )
    # No listing: a person's own key may still serve their own run for this model when the platform
    # connection that offers it speaks to the same provider. A key for another provider is not used.
    if row and row.owner_id and (platform_provider or platform_destination_host):
        own = await keys_for_owner(pool, owner_id=row.owner_id)
        for key in own:
            if (key.provider or "").strip().lower() == (platform_provider or "").strip().lower():
                await _check_run_cap(pool, run_id=run_id, key=key, model=model)
                return RunModel(tier="byo", key=key, listing=listing, reason=f"your {key.provider} key")
        # S10 3.6: the same provider may be named differently by the person ("my-exa" gateway), but a key is bound
        # to a host, and that binding is exact. Reuse it only when the destination host is the one the platform
        # would have dialled -- never a lookalike.
        if platform_destination_host:
            wanted = platform_destination_host.strip().lower()
            for key in own:
                if (key.destination_host or _host(key.base_url)) == wanted:
                    await _check_run_cap(pool, run_id=run_id, key=key, model=model)
                    return RunModel(tier="byo", key=key, listing=listing,
                                    reason=f"your key for {wanted}")
    return RunModel(tier="platform", reason="the platform's key")


async def _check_run_cap(pool: Any, *, run_id: str, key: StoredKey, model: str) -> None:
    """A per-key per-run cap refuses; it never reroutes to something cheaper (3.3)."""
    if key.per_run_cap_paise is None:
        return
    cap_usd = float(key.per_run_cap_paise) / 100.0 / 83.0      # paise -> rupees -> a conservative USD
    spent = await run_spend_usd(pool, run_id)
    if spent >= cap_usd:
        raise UserModelError(
            f"BUDGET_EXCEEDED: {model} has used {spent:.4f} of its {cap_usd:.4f} USD cap on this run; this is "
            f"refused rather than run on a cheaper model, because the price was measured on this one", 402)


class UserKeyResolver:
    """`userkey:<id>` -> the plaintext, for exactly one call. Registered under the `userkey` scheme."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def resolve(self, ref: str) -> str:
        key_id = ref.partition(":")[2]
        if not key_id:
            raise UserModelError("a user key reference is empty")
        if key_id.startswith("keyless:"):
            return ""
        if key_id.startswith("platform_deepinfra:"):
            from app.tool_routing.providers import deepinfra_key
            return deepinfra_key() or ""
        return await open_key(self._pool, key_id=key_id)
