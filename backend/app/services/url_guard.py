"""The second URL of a self-serve connection: where a human gets the credential.

A tool or model registration already has a **usage URL** (`tool_registrations.url`, `user_provider_keys.base_url`):
the resource a secret is sent to. S10 3.6 adds an optional **auth URL**: the page a person opens to create or copy
that secret (an Exa dashboard, a provider's API-key screen). Keeping them as two fields is what lets the room say
"Opens dashboard.exa.ai" instead of guessing a signup link from a hostname.

The security rule is the same for both kinds of connection: an auth URL must be on the same *registrable* domain as
the usage URL. Otherwise a registration could send a person to `https://exa-keys.evil.com` while the real credential
still goes to `mcp.exa.ai`, which is a phishing flow with a trusted-looking step:

    https://mcp.exa.ai/mcp      ->  https://dashboard.exa.ai       same registrable domain: exa.ai
    https://mcp.exa.ai/mcp      ->  https://exa-keys.evil.com      refused: AUTH_URL_DOMAIN_MISMATCH

Two limits are deliberate and stated rather than implied:

  * The auth URL is **display-only**. Kell never fetches it, so this module checks its shape (https, no credentials
    in the URL, a public host) and never resolves it. `app.providers.url_guard.check_endpoint` remains the guard for
    every URL that is actually dialled.
  * "Registrable domain" here is a small, explicit suffix table, not the Public Suffix List. It covers the suffixes
    kell's providers use; a domain under an unlisted multi-part suffix is compared by its last two labels, which is
    stricter than the PSL (it treats two unrelated sites under that suffix as different, never the reverse).
"""
from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from app.providers.url_guard import validate_url_shape

#: Multi-part suffixes where the registrable domain is the last THREE labels. Kept explicit: guessing at the Public
#: Suffix List would be worse than naming the suffixes this product actually encounters.
_TWO_PART_SUFFIXES = frozenset({
    "co.uk", "org.uk", "ac.uk", "gov.uk", "net.uk",
    "co.in", "org.in", "net.in", "ac.in", "gov.in",
    "com.au", "net.au", "org.au", "edu.au", "gov.au",
    "co.nz", "net.nz", "org.nz",
    "co.jp", "or.jp", "ne.jp", "ac.jp",
    "co.kr", "or.kr",
    "com.br", "com.mx", "com.sg", "com.tr", "com.za", "com.hk", "com.tw",
    "co.za", "org.za",
})


class AuthUrlError(ValueError):
    """A refused auth URL. `status`/`code` are what the route hands the caller."""

    def __init__(self, message: str, *, code: str = "AUTH_URL_DOMAIN_MISMATCH", status: int = 400) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def _host(url: str) -> str:
    try:
        return (urlsplit(str(url or "")).hostname or "").strip().lower()
    except ValueError as exc:  # malformed IPv6 brackets, for example
        raise AuthUrlError(f"{url!r} is not a URL") from exc


def _is_address(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def registrable_domain(host: str) -> str:
    """The last two labels, or three under a known two-part suffix. `mcp.exa.ai` -> `exa.ai`."""
    host = (host or "").strip().lower().rstrip(".")
    if not host:
        return ""
    labels = [label for label in host.split(".") if label]
    if len(labels) <= 2:
        return ".".join(labels)
    if ".".join(labels[-2:]) in _TWO_PART_SUFFIXES:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _require_https_public(url: str, *, field: str) -> str:
    """Validate shape (no DNS) and return the lowercased host. Refuses http, IPs, and `localhost`."""
    try:
        scheme, host, _port = validate_url_shape(url)
    except Exception as exc:  # noqa: BLE001 -- every shape refusal becomes this module's typed error
        raise AuthUrlError(f"{field} is not an allowed URL: {exc}", code="AUTH_URL_INVALID") from exc
    if scheme != "https":
        raise AuthUrlError(f"{field} must be https://", code="AUTH_URL_INVALID")
    host = host.strip().lower().rstrip(".")
    if _is_address(host):
        # A signup page is a website with a name; an IP or localhost is never a legitimate credential page.
        raise AuthUrlError(f"{field} must be a public hostname, not {host!r}", code="AUTH_URL_INVALID")
    return host


def same_registrable_domain(usage_url: str, auth_url: str) -> bool:
    """True when both are https public URLs on the same registrable domain.

    Raises `AuthUrlError` when either URL is not a usable public https URL (that is a shape problem, not a domain
    mismatch). Returns False when both are usable but belong to different registrable domains; callers turn that
    into `AUTH_URL_DOMAIN_MISMATCH` via `check_auth_url`.
    """
    if not str(auth_url or "").strip():
        return True
    usage_host = _require_https_public(str(usage_url or "").strip(), field="the resource URL")
    auth_host = _require_https_public(str(auth_url).strip(), field="the auth URL")
    return registrable_domain(usage_host) == registrable_domain(auth_host)


def check_auth_url(usage_url: str, auth_url: str) -> None:
    """Refuse a cross-domain auth URL with a 400 `AUTH_URL_DOMAIN_MISMATCH`. Empty means "no auth URL"."""
    if not str(auth_url or "").strip():
        return
    if same_registrable_domain(usage_url, auth_url):
        return
    usage_host = _host(usage_url)
    auth_host = _host(auth_url)
    raise AuthUrlError(
        f"the auth URL {auth_host!r} is not on the same domain as {usage_host!r} "
        f"({registrable_domain(usage_host)}); a credential page must share the resource's registrable domain",
        code="AUTH_URL_DOMAIN_MISMATCH")
