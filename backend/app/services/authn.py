"""
Identity gate (Band 2.9 / ROADMAP item 9): OIDC-only authentication — real
identity BEFORE multi-user exposure.

What this module is, and is deliberately not:

  IT IS
    - token validation: RS256-only OIDC ID/access tokens verified against a
      JWKS (signature, iss, aud, exp/nbf, required sub). No introspection,
      no session machinery.
    - actor propagation: a validated identity rides a contextvar so service-
      layer write boundaries (events, ChangeSets, review events) can stamp
      WHO without every signature growing an actor parameter.
    - the frozen posture: boot-time refusal of every half-enabled identity
      configuration. Single-tenant public commons stays the only mode until
      OIDC is configured; flipping exposure flags without it cannot boot.
  IT IS NOT
    - user management (no users table writes, no provisioning, no UI).
    - authorization beyond what access.py already does with viewer_id.
    - tenancy filtering (that's HARDENING H1's predicate builder — this
      module deliberately keeps identity ACQUISITION separate from tenancy
      FILTERING so H1 can consume Actors uncoupled).

The spoof this closes: today `get_scope` trusts X-Viewer-Id and
/v1/traces trusts payload `actor_id` — fine while everything is public,
catastrophic the moment private visibility or multi-user exposure turns on.
After this module: a VALIDATED token subject always overrides both; header/
payload identities survive only in the public posture where they grant
nothing world-readable that wasn't already.

WHY A PURE-ASGI MIDDLEWARE, NOT BaseHTTPMiddleware: BaseHTTPMiddleware runs
the downstream app in a separate task; contextvars set before call_next are
inherited by that task, but the indirection has bitten enough asyncio code
that we don't gamble attribution on it. Pure ASGI wraps the downstream app
IN THE SAME TASK, so set/reset of the contextvar brackets the request
exactly, with no framework task plumbing to audit.

JWKS fetching happens via asyncio.to_thread (stdlib urllib): key fetches are
rare (cached, refreshed on unknown kid) but must never block the event loop
— the same discipline 1.8b applied to z3.

Fail-loud rules:
  - a PRESENT but invalid bearer token is always 401 — a bad token must
    never silently degrade into anonymous traffic;
  - a MISSING token is anonymous ONLY in the public posture; once private
    visibility is on, everything except the exemption list (/health,
    OpenAPI docs) requires a valid token;
  - boot refuses: multi-user exposure without OIDC; real_auth_enabled
    without OIDC (half-enabled identity is worse than honest headers);
    private visibility without any real auth (the pre-existing deps.py
    guard, kept intact because its contract is pinned by tests).
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import re
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

import jwt

# ---------------------------------------------------------------------------
# Actor: the validated identity, and its contextvar carrier.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Actor:
    """A validated OIDC identity. `subject` is the only field attributed
    downstream (actor_id columns); the rest is diagnostic."""

    subject: str
    issuer: Optional[str] = None
    email: Optional[str] = None
    name: Optional[str] = None
    claims: Mapping[str, Any] = field(default_factory=dict)


_actor_cv: contextvars.ContextVar[Optional[Actor]] = contextvars.ContextVar(
    "current_actor", default=None
)


def set_current_actor(actor: Optional[Actor]) -> "contextvars.Token":
    return _actor_cv.set(actor)


def reset_current_actor(token: "contextvars.Token") -> None:
    _actor_cv.reset(token)


def current_actor() -> Optional[Actor]:
    return _actor_cv.get()


def current_actor_id() -> Optional[str]:
    actor = current_actor()
    return actor.subject if actor else None


# The verified SERVICE identity (worker/maintenance credential), if the request
# carried one. Kept apart from the human Actor on purpose: a request is one or
# the other, never both (the middleware rejects a request presenting both).
_service_cv: contextvars.ContextVar[Optional[Any]] = contextvars.ContextVar(
    "current_service", default=None
)


def set_current_service(ctx: Optional[Any]) -> "contextvars.Token":
    return _service_cv.set(ctx)


def reset_current_service(token: "contextvars.Token") -> None:
    _service_cv.reset(token)


def current_service() -> Optional[Any]:
    """The ServiceAuthContext for this request, or None."""
    return _service_cv.get()


# ---------------------------------------------------------------------------
# Configuration + frozen-posture guard.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OidcConfig:
    issuer: str
    audience: str
    jwks_url: str
    allowed_algs: tuple[str, ...] = ("RS256",)

    @classmethod
    def from_settings(cls, settings: Any) -> Optional["OidcConfig"]:
        # --- Supabase Auth preset (Phase 1 P0) -----------------------------
        # Supabase Auth is canonical identity per the launch decision. It is
        # OIDC-shaped: issuer is {project_url}/auth/v1 and the JWKS lives at
        # {issuer}/.well-known/jwks.json. Two settings name it
        # (supabase_project_url + supabase_jwt_audience); setting EXACTLY
        # ONE of them is a half-configured posture, and a half-configured
        # identity preset must fail LOUD here rather than silently vanish
        # into "OIDC not configured" — the same refuse-to-boot discipline
        # assert_boot_posture enforces for the generic path.
        supabase_url = getattr(settings, "supabase_project_url", None)
        supabase_aud = getattr(settings, "supabase_jwt_audience", None)
        if (supabase_url is None) != (supabase_aud is None):
            raise RuntimeError(
                "supabase_project_url and supabase_jwt_audience must be set "
                "TOGETHER (Supabase Auth preset). Half-configured identity "
                "is worse than none: set both, or neither."
            )
        if supabase_url and supabase_aud:
            issuer = supabase_url.rstrip("/") + "/auth/v1"
            # Supabase signing keys are asymmetric (ES256 modern default,
            # RS256 legacy). HS256 is NEVER allowed: verifying an HS256
            # token against the leaked anon key would be signature-
            # validation theater. The legacy shared-secret JWT mode is
            # intentionally unsupported by this preset.
            return cls(
                issuer=issuer,
                audience=supabase_aud,
                jwks_url=issuer + "/.well-known/jwks.json",
                allowed_algs=("ES256", "RS256"),
            )

        # --- Generic OIDC path (unchanged) ---------------------------------
        issuer = getattr(settings, "oidc_issuer", None)
        audience = getattr(settings, "oidc_audience", None)
        if not issuer or not audience:
            return None
        jwks_url = getattr(settings, "oidc_jwks_url", None) or issuer.rstrip("/") + "/.well-known/jwks.json"
        return cls(issuer=issuer, audience=audience, jwks_url=jwks_url)


def supabase_token_allowed(actor: "Actor", config: Optional[OidcConfig], *, surface: str,
                           split: bool = True) -> Optional[str]:
    """None when this validated token may be used on `surface` ("mcp" or "api"), else the reason it may not.

    Supabase gives every access token aud="authenticated", so audience can't tell services apart. What does:
    tokens minted through Supabase's OAuth 2.1 server -- the flow ChatGPT, Claude Code and opencode use for the
    MCP server -- carry the OAuth app's `client_id`; a website session (sign-in on the frontend) does not. The
    MCP server takes only the former and the REST API only the latter, so a token leaked from an MCP client
    can't drive the website API, and a website session can't be replayed against the MCP server. Applies only to
    the Supabase preset (issuer {project}/auth/v1); generic OIDC and `split=False` allow everything."""
    if not split or config is None or not config.issuer.endswith("/auth/v1"):
        return None
    oauth_app = bool((actor.claims or {}).get("client_id"))
    if surface == "mcp" and not oauth_app:
        return "this is a website session token; MCP clients must sign in through the MCP login (OAuth)"
    if surface == "api" and oauth_app:
        return "this token was issued to a connected MCP app; it can't be used on the website API"
    return None


def oidc_configured(settings: Any) -> bool:
    return OidcConfig.from_settings(settings) is not None


def assert_boot_posture(
    *,
    private_visibility_enabled: bool,
    real_auth_enabled: bool,
    oidc_configured_: bool,
    multi_user_exposure_enabled: bool,
    hosted_execution_enabled: bool = False,
) -> None:
    """Refuse to boot on every half-enabled identity posture.

    The single-tenant PUBLIC commons (all flags off) is the only mode that
    boots without OIDC. Each refusal names the exact lie the flag
    combination would tell, per ROADMAP Band 2.9: the posture must be able
    to silently slip to Band 5 in no direction.

    NOTE: the legacy private-without-real-auth guard lives in
    app/api/deps.py::require_trustworthy_identity and stays there — its
    message text is pinned by test_access.py. This function ADDS the two
    new teeth; main.py calls both at startup.
    """
    if multi_user_exposure_enabled and not oidc_configured_:
        raise RuntimeError(
            "multi_user_exposure_enabled requires OIDC configuration "
            "(OIDC_ISSUER + OIDC_AUDIENCE). Multi-user traffic with "
            "header/payload-asserted identity means anyone can be anyone. "
            "This is the Band 2.9 gate: real identity comes first."
        )
    if real_auth_enabled and not oidc_configured_:
        raise RuntimeError(
            "real_auth_enabled is on, but OIDC is not configured "
            "(set OIDC_ISSUER + OIDC_AUDIENCE). Half-enabled identity is "
            "worse than none: it claims trust the request path cannot "
            "verify."
        )
    if hosted_execution_enabled and not oidc_configured_:
        raise RuntimeError(
            "hosted_execution_enabled is on, but OIDC is not configured "
            "(set OIDC_ISSUER + OIDC_AUDIENCE, or the Supabase Auth preset "
            "SUPABASE_PROJECT_URL + SUPABASE_JWT_AUDIENCE). Hosted mode is "
            "an authorization boundary over multi-tenant workspaces; with "
            "anonymous callers there is no one to authorize and the "
            "boundary would be decorative."
        )


def assert_deployment_mode_posture(
    *,
    deployment_mode: str,
    oidc_issuer: Optional[str],
    oidc_audience: Optional[str],
) -> None:
    """MCP server boot-time guard (app/mcp_server/server.py), same "refuse
    to boot on a bad combination" shape as assert_boot_posture above and
    tasks_extension.assert_single_worker -- an explicit settings check, not
    runtime introspection.

    The gap this closes: OidcAwareTokenVerifier's shared-STEALTHLAB_MCP_TOKEN
    fallback (no per-caller .subject) is fine for local/single-user dev, but
    nothing stopped a real hosted/multi-user deployment from running on it
    by accident, silently losing per-user write attribution -- no error, no
    log, just every caller attributed as the same identity forever.

    deployment_mode="single_user" (the default, unchanged pre-existing
    behavior) never raises here, regardless of OIDC config -- this guard is
    additive, not a new requirement for existing dev setups.
    deployment_mode="shared" is the explicit hosted/multi-user opt-in: it
    requires BOTH oidc_issuer and oidc_audience, naming exactly which is
    missing (either can be absent independently), and pointing at the two
    real fixes -- configure OIDC, or admit this is genuinely single-user and
    set DEPLOYMENT_MODE=single_user instead.
    """
    if deployment_mode != "shared":
        return
    missing = [
        name for name, value in (("OIDC_ISSUER", oidc_issuer), ("OIDC_AUDIENCE", oidc_audience))
        if not value
    ]
    if missing:
        raise RuntimeError(
            f"deployment_mode='shared' requires {' and '.join(missing)} to be set "
            f"({'it is' if len(missing) == 1 else 'they are'} currently missing), so "
            "this MCP server would run on the shared-token fallback with no "
            "per-caller identity in a real multi-user deployment. Fix: set "
            f"{' and '.join(missing)} in backend/.env (see README_MCP_SERVER.md's "
            "OIDC section), or, if this deployment is genuinely single-user, set "
            "DEPLOYMENT_MODE=single_user explicitly instead of leaving it unset."
        )


# ---------------------------------------------------------------------------
# Token validation.
# ---------------------------------------------------------------------------


class TokenRejected(Exception):
    """A presented token failed validation. Message is safe for a 401 body:
    it says WHY in validator terms, never leaking token contents."""


def _b64url_uint(data: bytes) -> int:
    import base64

    pad = "=" * (-len(data) % 4)
    return int.from_bytes(base64.urlsafe_b64decode(data + pad), "big")


def jwk_from_public_numbers(n_bytes: bytes, e_bytes: bytes, kid: str) -> dict[str, Any]:
    """Build a minimal RSA JWK dict from raw big-endian modulus/exponent —
    the offline-test seam (real JWKS responses have exactly these fields)."""

    def _b64u(b: bytes) -> str:
        import base64

        return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")

    return {
        "kty": "RSA",
        "kid": kid,
        "n": _b64u(n_bytes),
        "e": _b64u(e_bytes),
        "alg": "RS256",
        "use": "sig",
    }


class StaticJwks:
    """In-memory JWKS source: {kid: jwk_dict}. Tests and offline proofs use
    this; production uses FetchingJwks below."""

    def __init__(self, keys: Mapping[str, Mapping[str, Any]]):
        self._keys = dict(keys)
        self.refresh_calls = 0

    def get_key(self, kid: Optional[str]) -> dict[str, Any]:
        self.refresh_calls += 1  # counts lookups; refresh hook contract below
        if kid is None or kid not in self._keys:
            raise KeyError(kid)
        return dict(self._keys[kid])


class FetchingJwks:
    """JWKS over HTTPS with a TTL cache and one refresh attempt on unknown
    kid (IdPs rotate keys; a cache miss after rotation must recover instead
    of failing until restart). Fetch runs OFF the event loop via
    asyncio.to_thread — rare, but never allowed to block it."""

    def __init__(self, url: str, *, ttl_seconds: float = 300.0):
        self.url = url
        self.ttl_seconds = ttl_seconds
        self._keys: Optional[dict[str, dict[str, Any]]] = None
        self._fetched_at: float = 0.0

    async def get_key(self, kid: Optional[str]) -> dict[str, Any]:
        now = time.monotonic()
        if self._keys is None or now - self._fetched_at > self.ttl_seconds:
            await self._refresh()
        if kid not in (self._keys or {}):
            # One forced refresh before giving up: rotation tolerance.
            await self._refresh()
        try:
            return (self._keys or {})[kid]  # type: ignore[index]
        except KeyError:
            raise KeyError(kid) from None

    async def _refresh(self) -> None:
        def _fetch() -> dict[str, dict[str, Any]]:
            with urllib.request.urlopen(self.url, timeout=10) as resp:  # noqa: S310 - configured URL
                doc = json.loads(resp.read().decode("utf-8"))
            # Keep every asymmetric signing key. RSA (RS256) AND EC (ES256) --
            # Supabase Auth's modern signing keys are EC/P-256, so filtering
            # to kty=="RSA" here silently dropped the only key and every
            # authenticated request 500'd with KeyError(kid). PyJWT's
            # PyJWK.from_dict handles both families; validate_token's alg
            # whitelist is the real gate.
            return {
                k["kid"]: k
                for k in doc.get("keys", [])
                if k.get("kid") and k.get("kty") in ("RSA", "EC")
            }

        self._keys = await asyncio.to_thread(_fetch)
        self._fetched_at = time.monotonic()


def validate_token(
    token: str,
    *,
    config: OidcConfig,
    jwks_provider: Any,
) -> Actor:
    """Validate one token against config; returns the Actor or raises
    TokenRejected. Synchronous and network-free given a warm provider —
    callers on the event loop wrap cold fetches themselves (the middleware
    does exactly that)."""
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise TokenRejected(f"unparseable token header: {exc}") from exc
    except Exception as exc:  # noqa: BLE001 - garbage bytes must be a 401, not a 500
        raise TokenRejected("unparseable token header") from exc

    alg = header.get("alg")
    if alg not in config.allowed_algs:
        # Checked BEFORE any key material is touched: alg confusion
        # (none / HS256-vs-RS256) is the classic JWT break, and PyJWT will
        # happily verify whatever alg the caller lists — so the whitelist
        # is enforced here, not delegated.
        raise TokenRejected(f"token alg {alg!r} not allowed (allowed: {config.allowed_algs})")

    kid = header.get("kid")
    getter = jwks_provider.get_key
    try:
        maybe_coro = getter(kid)
    except KeyError:
        raise TokenRejected(f"no signing key for kid {kid!r}") from None
    if asyncio.iscoroutine(maybe_coro):
        raise TokenRejected("jwks provider returned a coroutine to sync validate_token")

    try:
        jwk = maybe_coro
    except KeyError:
        raise TokenRejected(f"no signing key for kid {kid!r}") from None

    try:
        key = jwt.PyJWK.from_dict(jwk).key
    except Exception as exc:  # noqa: BLE001 - malformed JWK is a rejection, not a crash
        raise TokenRejected(f"unusable JWK for kid {kid!r}: {exc}") from exc

    try:
        claims = jwt.decode(
            token,
            key=key,
            algorithms=list(config.allowed_algs),
            audience=config.audience,
            issuer=config.issuer,
            options={"require": ["exp", "sub"]},
        )
    except jwt.MissingRequiredClaimError as exc:
        raise TokenRejected(f"token missing required claim: {exc}") from exc
    except jwt.ImmatureSignatureError as exc:
        raise TokenRejected("token not yet valid (nbf)") from exc
    except jwt.ExpiredSignatureError as exc:
        raise TokenRejected("token expired") from exc
    except jwt.InvalidAudienceError as exc:
        raise TokenRejected("token audience mismatch") from exc
    except jwt.InvalidIssuerError as exc:
        raise TokenRejected("token issuer mismatch") from exc
    except jwt.InvalidSignatureError as exc:
        raise TokenRejected("token signature invalid") from exc
    except jwt.PyJWTError as exc:
        raise TokenRejected(f"token rejected: {exc}") from exc

    subject = claims.get("sub")
    if not subject:
        raise TokenRejected("token has empty sub")
    return Actor(
        subject=str(subject),
        issuer=claims.get("iss"),
        email=claims.get("email"),
        name=_claim_name(claims),
        claims=dict(claims),
    )


async def validate_token_async(token: str, *, config: OidcConfig, jwks_provider: Any) -> Actor:
    """Async twin: same checks, provider may fetch off-loop."""
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise TokenRejected(f"unparseable token header: {exc}") from exc
    except Exception as exc:  # noqa: BLE001 - garbage bytes must be a 401, not a 500
        raise TokenRejected("unparseable token header") from exc
    alg = header.get("alg")
    if alg not in config.allowed_algs:
        raise TokenRejected(f"token alg {alg!r} not allowed (allowed: {config.allowed_algs})")
    kid = header.get("kid")
    try:
        jwk = jwks_provider.get_key(kid)
    except KeyError:
        raise TokenRejected(f"no signing key for kid {kid!r}") from None
    if asyncio.iscoroutine(jwk):
        jwk = await jwk
    try:
        key = jwt.PyJWK.from_dict(jwk).key
    except Exception as exc:  # noqa: BLE001
        raise TokenRejected(f"unusable JWK for kid {kid!r}: {exc}") from exc
    try:
        claims = jwt.decode(
            token,
            key=key,
            algorithms=list(config.allowed_algs),
            audience=config.audience,
            issuer=config.issuer,
            options={"require": ["exp", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise TokenRejected(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - garbage bytes must be a 401, not a 500
        raise TokenRejected("unparseable token") from exc
    subject = claims.get("sub")
    if not subject:
        raise TokenRejected("token has empty sub")
    return Actor(
        subject=str(subject),
        issuer=claims.get("iss"),
        email=claims.get("email"),
        name=_claim_name(claims),
        claims=dict(claims),
    )


# ---------------------------------------------------------------------------
# Middleware (pure ASGI — see module docstring for why).
# ---------------------------------------------------------------------------

EXEMPT_PATHS = frozenset({"/health", "/docs", "/redoc", "/openapi.json"})

# Path PREFIXES for the public commons' own read surface -- every route
# under these already resolves an anonymous caller to AccessScope.anonymous()
# (app/api/deps.py::get_scope) or a 404 that leaks nothing (contributors'
# public_profile), so the blanket private_visibility_enabled gate below is
# redundant for them and, left unexempted, contradicts this module's own
# documented contract ("public-read routes see public rows") -- confirmed
# live 2026-09-23: with PRIVATE_VISIBILITY_ENABLED=true (turned on this
# session for the identity feature), anonymous /v1/problems and /v1/search
# 401'd outright, breaking the site's entire public browsing surface for
# every signed-out visitor. Any WRITE route nested under one of these
# prefixes (e.g. POST /v1/benchmarks) still enforces its own
# require_authenticated_user / require_scopes dependency independently --
# this only stops the pre-emptive reject from shadowing that route-level
# check for the READ routes that were never supposed to need one.
#
# "/v1/problems" -> "/v1/goals" 2026-09-23: migration 110 folded Problem
# into Goal and retired app/api/problems.py in favor of app/api/goals.py;
# this list wasn't updated at the same time, silently re-blocking every
# anonymous visitor from the entire Goals surface (the exact regression
# this list exists to prevent) until caught live testing the rename.
EXEMPT_PATH_PREFIXES = (
    "/v1/goals", "/v1/best-way", "/v1/benchmarks", "/v1/evaluations",
    "/v1/search", "/v1/contributors", "/v1/procedures",
    # /v1/economy has real private routes (credits/standing by contributor
    # id, submission review) too, but every one of them already enforces
    # its own require_authenticated_user + self-or-admin/scope check
    # independently -- confirmed by reading each route before adding this,
    # same as every other prefix in this tuple. Missing from the original
    # 2026-09-23 fix entirely (not just a stale "/v1/problems" leftover);
    # caught testing the Goal detail page anonymously, which calls
    # /v1/economy/goals/{id}/procedures/ranked and .../contributors.
    "/v1/economy",
    # /internal/* is the kernel's side door, and it has no Supabase session
    # to present: it authenticates with a shared secret instead. Every route
    # under this prefix enforces that secret itself
    # (app/api/internal_sandbox.py::_require_token,
    # app/api/internal_blobs.py::_require_kernel), and refuses closed when
    # the secret is not configured -- so the blanket "is there a user token?"
    # check here is not just redundant, it is wrong: it 401s the kernel
    # before the route can check the secret that is the actual gate.
    # Found 2026-12-09 while wiring the blob bridge (slice S01): with
    # PRIVATE_VISIBILITY_ENABLED=true, /internal/sandbox was already
    # unreachable for the same reason.
    "/internal/",
    # The tool bridge (S04) is versioned beside the surface it serves, so it
    # lives at /v1/internal/tools/... rather than /internal/tools/... It is
    # the same caller and the same rule: `internal_tools.py::_require_token`
    # checks the shared secret and refuses closed when it is unset. Without
    # this the kernel's tool call would be 401'd for lacking a user session.
    "/v1/internal/",
    # Open-web `.procedure.md` for free public Ways (paid Ways return 402, private Ways return 404).
    "/v1/ways/",
    # Public anonymous landing-visit beacon for UTM / referral attribution.
    "/v1/attribution/visit",
)


_AGENT_HANDOFF_PATH_RE = re.compile(
    r"^/v1/rooms/[^/]+/agent-(brief|wait|resume|blobs/[0-9a-fA-F]{64})$"
)


def _is_exempt_path(path: str) -> bool:
    return (
        path in EXEMPT_PATHS
        or path.startswith(EXEMPT_PATH_PREFIXES)
        or bool(_AGENT_HANDOFF_PATH_RE.match(path))
    )


def extract_bearer(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None
    scheme, _, rest = authorization.partition(" ")
    if scheme.lower() != "bearer" or not rest.strip():
        return None
    return rest.strip()


SERVICE_TOKEN_HEADER = "x-stealth-service-token"


async def _reject(send, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode("utf-8")
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json")]})
    await send({"type": "http.response.body", "body": body})


def make_actor_middleware(
    config: Optional[OidcConfig],
    jwks_provider: Any,
    *,
    private_visibility_enabled: bool,
    service_verifier: Optional[Callable[[str], Any]] = None,
    split_supabase_tokens: bool = True,
):
    """Pure-ASGI middleware factory: validates a presented bearer against
    config (human) or a service credential header (worker), publishes the
    identity on a contextvar for the whole downstream request, and enforces the
    missing-token policy implied by the posture.

    Returns the standard wrap(app)->ASGI-callable shape, so it installs via
    add_middleware exactly like a class would.

    With config=None and no service verifier (TEST posture, OIDC unconfigured)
    it is an exact pass-through; runtime_guard refuses to boot that posture
    outside TEST.

    A request with no credential is anonymous; scope-gated routes 401 in their
    own dependency (deps.require_scopes), public-read routes see public rows."""

    def wrap(app):  # noqa: ANN001 - ASGI signature

        async def actor_middleware(scope, receive, send):  # noqa: ANN001
            if scope["type"] != "http":
                await app(scope, receive, send)
                return

            headers = {
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in scope.get("headers", [])
            }
            token = extract_bearer(headers.get("authorization"))
            service_token = (headers.get(SERVICE_TOKEN_HEADER) or "").strip() or None
            actor: Optional[Actor] = None
            service_ctx: Optional[Any] = None

            if service_token is not None:
                if token is not None:
                    await _reject(send, 400, "ambiguous credentials: present a user token OR a service token, not both")
                    return
                if service_verifier is None:
                    await _reject(send, 401, "service authentication is not configured")
                    return
                try:
                    service_ctx = await service_verifier(service_token)
                except Exception as exc:  # noqa: BLE001 - any verifier failure is a 401, never a 500 and never anonymous
                    import logging

                    logging.getLogger(__name__).warning(
                        "service credential rejected: %s", getattr(exc, "reason", type(exc).__name__))
                    await _reject(send, 401, "invalid service credential")
                    return
            elif config is not None:
                if token is not None:
                    try:
                        actor = await validate_token_async(token, config=config, jwks_provider=jwks_provider)
                    except TokenRejected as exc:
                        await _reject(send, 401, f"invalid token: {exc}")
                        return
                    refused = supabase_token_allowed(actor, config, surface="api", split=split_supabase_tokens)
                    if refused:
                        await _reject(send, 401, refused)
                        return
                elif private_visibility_enabled and not _is_exempt_path(scope.get("path") or ""):
                    await _reject(send, 401, "authentication required")
                    return

            tok = set_current_actor(actor)
            stok = set_current_service(service_ctx)
            try:
                await app(scope, receive, send)
            finally:
                reset_current_service(stok)
                reset_current_actor(tok)

        return actor_middleware

    return wrap


def install_actor_middleware(app: Any, settings: Any, jwks_provider: Any = None, service_verifier: Any = None) -> None:
    """Wire onto a FastAPI/Starlette app. Idempotent-ish: guards against
    double-install because re-wrapping would validate twice per request."""
    if getattr(app.state, "actor_middleware_installed", False):
        return
    config = OidcConfig.from_settings(settings)
    provider = jwks_provider or (FetchingJwks(config.jwks_url) if config else None)
    if service_verifier is None:
        service_verifier = build_service_verifier(app, settings)
    app.add_middleware(
        make_actor_middleware(
            config,
            provider,
            private_visibility_enabled=bool(getattr(settings, "private_visibility_enabled", False)),
            service_verifier=service_verifier,
            split_supabase_tokens=bool(getattr(settings, "split_supabase_tokens", True)),
        )
    )
    app.state.actor_middleware_installed = True


def build_service_verifier(app: Any, settings: Any):
    """Service-credential verifier bound to this app's pool (resolved lazily —
    the pool is created in lifespan, after middleware installation). Returns
    None when service tokens are not configured."""
    from app.services.service_identity import PgServiceRegistry, ServiceTokenConfig, verify_service_token

    cfg = ServiceTokenConfig.from_settings(settings)
    if cfg is None:
        return None

    async def verify(token: str):
        registry = getattr(app.state, "service_registry", None)
        if registry is None:
            registry = PgServiceRegistry(app.state.pool, ttl=float(getattr(settings, "auth_cache_ttl", 30.0)))
            app.state.service_registry = registry
        return await verify_service_token(token, config=cfg, registry=registry)

    return verify


# ---------------------------------------------------------------------------
# Tenancy resolution (HARDENING H1 — CORE-A): Actor -> user row ->
# memberships -> TenantScope.
#
# Deliberately APPENDED, not woven in: everything above validates WHO you
# are; everything below asks WHICH organization's data that entitles you
# to. The two halves stay uncoupled so the predicate builder in
# services/access.py consumes scopes here without this module ever
# building SQL fragments itself — resolution produces the scope object;
# only access.py turns scopes into SQL.
#
# Posture note: zero memberships resolves to the seeded commons
# organization (the V0 default tenant every existing row carries), NOT
# to an error and not to unrestricted. Today's deployment IS the commons;
# refusing membership-less identities would lock out every valid user
# until provisioning exists. When real multi-tenancy goes live, flipping
# zero-memberships to fail-closed is a change to exactly this one
# function — the flip-on-cheap property, same as visibility.
# ---------------------------------------------------------------------------


class IdentityInactive(Exception):
    """The users row for a VALID token is deactivated or expired. A valid
    JWT proves who the caller is, not that they may still act."""


class AmbiguousTenant(Exception):
    """The user holds active memberships in more than one organization.
    Fails LOUD instead of silently picking one — implicit tenant choice
    is exactly the decorative-isolation failure H1 exists to end."""


@dataclass(frozen=True)
class ResolvedMembership:
    organization_id: str
    organization_name: str
    organization_slug: str
    role_name: str


_USER_SELECT = (
    "SELECT id, is_active, t_expired FROM users "
    "WHERE issuer = $1 AND external_subject = $2"
)
_USER_INSERT = (
    "INSERT INTO users (issuer, external_subject, display_name, email) "
    "VALUES ($1, $2, $3, $4) "
    "ON CONFLICT (issuer, external_subject) DO NOTHING RETURNING id"
)
_MEMBERSHIP_SELECT = (
    "SELECT m.organization_id, o.name AS organization_name, "
    "o.slug AS organization_slug, r.name AS role_name "
    "FROM org_memberships m "
    "JOIN organizations o ON o.id = m.organization_id "
    "JOIN roles r ON r.id = m.role_id "
    "WHERE m.user_id = $1::uuid "
    "AND m.t_expired IS NULL AND o.t_expired IS NULL "
    "ORDER BY m.organization_id, r.name"
)


def _claim_name(claims: Mapping[str, Any]) -> Optional[str]:
    """The person's display name from token claims. Supabase keeps the name a person typed (or their Google/GitHub name) under
    ``user_metadata``, not as a top-level ``name`` claim, so look there too; before this, people showed up as "member" in rooms."""
    meta = claims.get("user_metadata")
    meta = meta if isinstance(meta, Mapping) else {}
    for value in (claims.get("preferred_username"), claims.get("name"), meta.get("display_name"), meta.get("full_name"), meta.get("name")):
        if isinstance(value, str) and value.strip():
            return value.strip()[:80]
    return None


async def ensure_user(pool: Any, actor: Actor) -> str:
    """Get-or-create the users row for a validated Actor; returns its id.

    Creation is explicit here rather than a middleware side effect: the
    first successful login provisions the row, and the INSERT rides
    ON CONFLICT so a concurrent first login cannot double-create.
    Raises IdentityInactive when the row exists but has been
    deactivated — a valid token for a dead account stays dead."""
    row = await pool.fetchrow(_USER_SELECT, actor.issuer or "", actor.subject)
    if row is None:
        inserted = await pool.fetchrow(
            _USER_INSERT,
            actor.issuer or "",
            actor.subject,
            actor.name,
            actor.email,
        )
        if inserted is not None:
            return str(inserted["id"])
        # Lost a create race: the concurrent winner's row is ours to use.
        row = await pool.fetchrow(_USER_SELECT, actor.issuer or "", actor.subject)
        if row is None:
            raise RuntimeError("user row vanished during concurrent provisioning")
    if not row["is_active"] or row["t_expired"] is not None:
        raise IdentityInactive(f"user {actor.subject} is inactive")
    await _sync_display_name(pool, actor)
    return str(row["id"])


_NAME_SYNCED: set[tuple[str, str, str]] = set()


async def _sync_display_name(pool: Any, actor: Actor) -> None:
    """Keep users.display_name in step with the name on the token, so a name changed on the website shows in rooms. Best effort
    (a failure never blocks sign-in) and once per process per value, so it adds no query to ordinary requests."""
    if not actor.name:
        return
    key = (actor.issuer or "", actor.subject, actor.name)
    if key in _NAME_SYNCED:
        return
    try:
        await pool.execute(
            "UPDATE users SET display_name = $3 WHERE issuer = $1 AND external_subject = $2 AND display_name IS DISTINCT FROM $3",
            actor.issuer or "", actor.subject, actor.name)
        _NAME_SYNCED.add(key)
    except Exception:  # noqa: BLE001 -- cosmetic; try again on a later request
        return


async def resolve_memberships(pool: Any, user_id: str) -> list[ResolvedMembership]:
    """Active memberships of one user, roles joined in."""
    rows = await pool.fetch(_MEMBERSHIP_SELECT, user_id)
    return [
        ResolvedMembership(
            organization_id=str(r["organization_id"]),
            organization_name=r["organization_name"],
            organization_slug=r["organization_slug"],
            role_name=r["role_name"],
        )
        for r in rows
    ]


def tenant_scope_for(memberships: list[ResolvedMembership]) -> "TenantScope":
    """Pure picker over resolved memberships.

    Zero -> the commons organization (posture note above).
    One  -> that organization.
    Many -> AmbiguousTenant naming every candidate: no implicit pick."""
    from app.services.access import TenantScope

    if not memberships:
        return TenantScope.commons()
    orgs = {m.organization_id for m in memberships}
    if len(orgs) > 1:
        detail = ", ".join(
            sorted(f"{m.organization_slug}({m.organization_id})" for m in memberships)
        )
        raise AmbiguousTenant(
            f"active memberships in multiple organizations: {detail}"
        )
    return TenantScope.for_tenant(next(iter(orgs)))


async def tenant_scope_for_actor(pool: Any, actor: Actor) -> tuple[str, TenantScope]:
    """One-call seam for request paths: validated Actor in, (user_id,
    TenantScope) out. This is what deps-style resolvers will call once
    query paths adopt the builder."""
    user_id = await ensure_user(pool, actor)
    memberships = await resolve_memberships(pool, user_id)
    return user_id, tenant_scope_for(memberships)
