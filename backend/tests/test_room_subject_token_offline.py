"""The gateway's subject token (docs/blinkit/slice01spec.md §4 contract 4).

`X-HTN-Subject` is a claim; this is the gateway signing it. These pin the three properties the
kernel relies on: only the holder of the key can mint one, it is addressed to `kell-kernel` alone,
and it stops working after a minute.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

import pytest

from app.api import room_canvas


def _decode(segment: str) -> dict:
    return json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))


def _verify(token: str, key: str) -> dict:
    header_b64, payload_b64, signature_b64 = token.split(".")
    expected = base64.urlsafe_b64encode(
        hmac.new(key.encode(), f"{header_b64}.{payload_b64}".encode(), hashlib.sha256).digest()
    ).rstrip(b"=").decode()
    assert hmac.compare_digest(expected, signature_b64), "the signature covers header and payload"
    return _decode(payload_b64)


def test_a_token_names_one_subject_and_one_tenant_for_this_kernel():
    token = room_canvas.subject_token("user:abc", "tenant-a", key="signing-key", now=1_700_000_000)
    assert token is not None
    claims = _verify(token, "signing-key")
    assert claims["sub"] == "user:abc"
    assert claims["tenant"] == "tenant-a"
    assert claims["aud"] == room_canvas.SUBJECT_TOKEN_AUDIENCE == "kell-kernel"
    assert claims["exp"] - claims["iat"] == room_canvas.SUBJECT_TOKEN_TTL_S


def test_a_token_lives_a_minute_not_a_week():
    assert room_canvas.SUBJECT_TOKEN_TTL_S <= 300


def test_another_key_cannot_mint_one_we_believe():
    token = room_canvas.subject_token("user:abc", None, key="signing-key", now=1_700_000_000)
    with pytest.raises(AssertionError):
        _verify(token, "another-key")


def test_no_key_means_no_token_and_the_older_headers_are_used(monkeypatch):
    monkeypatch.delenv("HTN_SUBJECT_SIGNING_KEY", raising=False)
    assert room_canvas.subject_token("user:abc") is None


def test_the_header_is_sent_when_the_key_is_configured(monkeypatch):
    monkeypatch.setenv("HTN_SUBJECT_SIGNING_KEY", "signing-key")
    token = room_canvas.subject_token("user:abc", "tenant-a")
    assert token is not None
    claims = _verify(token, "signing-key")
    assert claims["aud"] == "kell-kernel"
    assert claims["exp"] > int(time.time()) - 1


@pytest.mark.asyncio
async def test_the_bridge_sends_the_signed_subject_alongside_the_token(monkeypatch):
    """The kernel prefers the signed token; the plain headers stay for a kernel that predates it."""
    monkeypatch.setenv("HTN_SUBJECT_SIGNING_KEY", "signing-key")
    monkeypatch.setenv("HTN_INTERNAL_TOKEN", "the-shared-secret")
    sent: dict = {}

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def request(self, method, url, json=None, headers=None):
            sent.update(headers or {})
            import httpx

            return httpx.Response(200, json={"ok": True})

    # The bridge now keeps one pooled client per process; reset it so this test's fake is the one used.
    monkeypatch.setattr(room_canvas, "_KERNEL_CLIENT", None)
    monkeypatch.setattr(room_canvas.httpx, "AsyncClient", lambda **kwargs: _Client())
    await room_canvas._kernel_call("GET", "/api/rooms/x", subject="user:abc", tenant="tenant-a")

    assert sent["X-HTN-Internal-Token"] == "the-shared-secret"
    assert sent["X-HTN-Subject"] == "user:abc"
    assert sent["X-HTN-Tenant"] == "tenant-a"
    claims = _verify(sent["X-HTN-Subject-Token"], "signing-key")
    assert claims["sub"] == "user:abc"
    assert claims["tenant"] == "tenant-a"
