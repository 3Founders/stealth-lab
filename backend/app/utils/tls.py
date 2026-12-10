"""One TLS context per process for outbound HTTPS.

Every new httpx client (and so every new OpenAI client) builds an SSL context and loads the CA bundle from disk. On
Windows that took 0.4-2.6 s of blocking CPU each time (measured 2026-10-02: 13.7 s of a 26.7 s find_ways was
`load_verify_locations`, from clients built per call). An `ssl.SSLContext` is safe to share across clients, threads
and event loops, so build it once and hand it to every client via `verify=`.
"""
from __future__ import annotations

import functools
import os
import ssl


@functools.lru_cache(maxsize=1)
def shared_ssl_context() -> ssl.SSLContext:
    """The same trust store httpx would load by default (SSL_CERT_FILE / SSL_CERT_DIR, else certifi), built once."""
    if os.environ.get("SSL_CERT_FILE"):
        return ssl.create_default_context(cafile=os.environ["SSL_CERT_FILE"])
    if os.environ.get("SSL_CERT_DIR"):
        return ssl.create_default_context(capath=os.environ["SSL_CERT_DIR"])
    import certifi

    return ssl.create_default_context(cafile=certifi.where())


def async_http_client(**kwargs):
    """An httpx.AsyncClient on the shared TLS context (for OpenAI(http_client=...) and direct use)."""
    import httpx

    kwargs.setdefault("verify", shared_ssl_context())
    return httpx.AsyncClient(**kwargs)


def sync_http_client(**kwargs):
    import httpx

    kwargs.setdefault("verify", shared_ssl_context())
    return httpx.Client(**kwargs)


#: One keep-alive client per running event loop. A process-wide client cannot be shared across loops
#: (httpx binds its transport to the loop that created it), and a fresh client per call pays a new TLS
#: handshake and socket every time. Keyed weakly, so a finished loop's client is dropped with it.
_POOLED: "weakref.WeakKeyDictionary" = __import__("weakref").WeakKeyDictionary()


def pooled_async_client(**kwargs):
    """A reused httpx.AsyncClient for the current event loop.

    Callers must NOT close it: it outlives the request that borrowed it. Tests that need a transport
    keep replacing the module-level factory (`adapters.http_client`) as before.
    """
    import asyncio

    import httpx

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:                      # no loop: the caller owns a one-off client
        return async_http_client(**kwargs)
    client = _POOLED.get(loop)
    if client is None or getattr(client, "is_closed", True):
        kwargs.setdefault("verify", shared_ssl_context())
        kwargs.setdefault("follow_redirects", False)
        kwargs.setdefault("limits", httpx.Limits(max_connections=100, max_keepalive_connections=20))
        client = httpx.AsyncClient(**kwargs)
        _POOLED[loop] = client
    return client


async def aclose_pooled_clients() -> None:
    """Close every pooled client at shutdown. A client from an already-closed loop is skipped."""
    for client in list(_POOLED.values()):
        try:
            if not getattr(client, "is_closed", True):
                await client.aclose()
        except Exception:  # noqa: BLE001 -- a loop already gone cannot be closed again
            pass
    _POOLED.clear()
