"""Editing a field from the room (docs/blinkit/slice02spec.md §3.6 pin/unpin, §3.9.4 the replay key).

Two facts are pinned here, both about a request the browser may send twice:

* `pinned` must survive the gateway. `None` keeps "an edit pins" (today's behaviour), `false` unpins, `true` pins an
  unchanged value — and the kernel, not the gateway, decides what each means.
* the same `edit_key` twice must apply ONCE. A 30 s proxy timeout on a request that did apply is the case this
  exists for: without the key the retry is a `409` (stale base) or, with no base, a second revision.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api import room_canvas
from app.services.auth_context import AuthContext

ROOM = "00000000-0000-0000-0000-000000000001"


class _Pool:
    async def fetchrow(self, _sql: str, *_args: Any) -> Any:
        return {"id": ROOM, "room_type": "execution", "way_run_id": "run-1", "owner_sub": "me",
                "source_github_url": None, "source_commit_sha": None, "source_spdx": None}


class _Kernel:
    """Records what the gateway sent and answers like the kernel: revision 6 on success, 409 on a stale base."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def __call__(self, method: str, path: str, *, json_body=None, **_kwargs: Any):
        self.sent.append(json_body or {})
        import httpx

        return httpx.Response(200, json={"revision": 5 + len(self.sent)}, headers={"content-type": "application/json"})


@pytest.fixture()
def client(monkeypatch):
    from fastapi import FastAPI

    kernel = _Kernel()
    monkeypatch.setattr(room_canvas, "_kernel_call", kernel)
    room_canvas._EDITS_SEEN.clear()
    app = FastAPI()
    app.include_router(room_canvas.router)
    app.state.pool = _Pool()
    from app.api.deps import require_authenticated_user

    app.dependency_overrides[require_authenticated_user] = lambda: AuthContext(user_id="u-me", subject="me")
    return TestClient(app), kernel


def test_an_edit_without_a_flag_pins_as_it_always_did(client):
    http, kernel = client
    res = http.patch(f"/v1/rooms/{ROOM}/canvas/fields",
                     json={"edits": [{"key": "topic", "value": "x"}], "base_revision": 4})
    assert res.status_code == 200
    assert "pinned" not in kernel.sent[0], "absent means pin: the gateway must not decide for the caller"
    assert kernel.sent[0]["base_revision"] == 4


def test_unpin_and_pin_are_forwarded_as_the_kernel_s_three_cases(client):
    http, kernel = client
    for flag in (False, True):
        http.patch(f"/v1/rooms/{ROOM}/canvas/fields",
                   json={"edits": [{"key": "topic", "value": None, "pinned": flag}], "base_revision": 4})
    assert [body.get("pinned") for body in kernel.sent] == [False, True]
    assert "value" in kernel.sent[0] and kernel.sent[0]["value"] is None


def test_the_same_edit_key_twice_applies_once(client):
    http, kernel = client
    body = {"edits": [{"key": "topic", "value": "x"}], "base_revision": 4, "edit_key": "edit-0000-1111-2222"}
    first = http.patch(f"/v1/rooms/{ROOM}/canvas/fields", json=body)
    second = http.patch(f"/v1/rooms/{ROOM}/canvas/fields", json=body)
    assert first.status_code == second.status_code == 200
    assert len(kernel.sent) == 1, "the retry was answered from the first result, not applied again"
    assert second.json() == first.json(), "the person sees what the first attempt did"


def test_a_new_edit_key_is_a_new_edit(client):
    http, kernel = client
    for key in ("edit-aaaa-0000", "edit-bbbb-1111"):
        http.patch(f"/v1/rooms/{ROOM}/canvas/fields",
                   json={"edits": [{"key": "topic", "value": "x"}], "edit_key": key})
    assert len(kernel.sent) == 2, "a deliberate second edit is not swallowed by the dedupe"


def test_no_key_means_no_dedupe(client):
    """An older client sends no key: every request is applied, exactly as before."""
    http, kernel = client
    for _ in range(2):
        http.patch(f"/v1/rooms/{ROOM}/canvas/fields", json={"edits": [{"key": "topic", "value": "x"}]})
    assert len(kernel.sent) == 2
