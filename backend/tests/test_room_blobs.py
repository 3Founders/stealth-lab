"""S01: one canonical byte store, one authorization row, and the identity the kernel is given.

Three things are proved here, all offline (a hand-rolled pool and the in-memory object store):

* a file uploaded through `POST /v1/rooms/{id}/blobs` can be downloaded through
  `GET /v1/rooms/{id}/blobs/{sha}` - which is the bug this slice exists to fix, because the upload
  used to write `generated_files` while the download read `raw_objects`;
* the same bytes uploaded by another room are **not** readable, even though the digest is the same
  and `raw_objects` has one row - the digest is an address, not a permission;
* `_kernel_call` sends the caller's subject, their tenant, and the internal token, so the kernel
  authorizes the person rather than treating every request as the owner.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from typing import Any, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import internal_blobs, room_canvas
from app.services.auth_context import AuthContext
from app.services.object_storage import MemoryStore, set_store

ROOM_A = uuid.uuid4()
ROOM_B = uuid.uuid4()
ALICE = "alice-subject"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Pool:
    """Just enough of asyncpg's pool for the two blob routes and the kernel's side door."""

    def __init__(self) -> None:
        self.rooms = {
            str(ROOM_A): {"id": ROOM_A, "way_run_id": f"run-{ROOM_A}"},
            str(ROOM_B): {"id": ROOM_B, "way_run_id": f"run-{ROOM_B}"},
        }
        self.members = {str(ROOM_A): {ALICE}, str(ROOM_B): {ALICE}}
        self.raw: dict[str, dict[str, Any]] = {}
        self.grants: dict[tuple[str, str], dict[str, Any]] = {}

    async def fetchrow(self, sql: str, *a: Any):
        if "FROM rooms r" in sql and "room_members" in sql:
            room_id, subject = str(a[0]), a[1]
            if room_id in self.rooms and subject in self.members.get(room_id, set()):
                return dict(self.rooms[room_id])
            return None
        if "FROM rooms" in sql and "WHERE id::text = $1 OR way_run_id = $1" in sql:
            key = str(a[0])
            if key in self.rooms:
                return {"id": self.rooms[key]["id"]}
            for room in self.rooms.values():
                if room["way_run_id"] == key:
                    return {"id": room["id"]}
            return None
        if "FROM room_blobs b" in sql:
            room_key, sha = str(a[0]), a[1]
            grant = self.grants.get((room_key, sha))
            if grant is None:
                return None
            raw = self.raw.get(sha)
            if raw is None:
                return None
            return {"locator": raw["locator"], "content_type": grant["content_type"]}
        return None

    async def fetchval(self, sql: str, *a: Any):
        if "FROM room_blobs WHERE room_key" in sql:
            return 1 if (str(a[0]), a[1]) in self.grants else None
        if "SELECT locator FROM raw_objects" in sql:
            raw = self.raw.get(a[0])
            return raw["locator"] if raw else None
        return None

    async def execute(self, sql: str, *a: Any):
        if "INSERT INTO raw_objects" in sql:
            self.raw[a[0]] = {"locator": a[1], "content_type": a[4]}
            return "INSERT 0 1"
        if "INSERT INTO room_blobs" in sql:
            self.grants[(str(a[0]), a[1])] = {
                "display_name": a[2],
                "content_type": a[3],
                "size": a[4],
                "created_by": a[5],
            }
            return "INSERT 0 1"
        return "INSERT 0 1"


@pytest.fixture()
def pool() -> Pool:
    set_store(MemoryStore())
    return Pool()


@pytest.fixture()
def client(pool: Pool) -> TestClient:
    app = FastAPI()
    app.state.pool = pool
    app.include_router(room_canvas.router)
    app.include_router(internal_blobs.router)
    app.dependency_overrides[room_canvas.require_authenticated_user] = lambda: AuthContext(
        user_id="user-1", subject=ALICE
    )
    return TestClient(app)


PDF = b"%PDF-1.7 a vendor invoice"


def test_an_upload_can_be_downloaded_back(client: TestClient, pool: Pool) -> None:
    """Exit test 8. This is the pair that disagreed before the slice."""
    uploaded = client.post(
        f"/v1/rooms/{ROOM_A}/blobs",
        content=PDF,
        headers={"content-type": "application/pdf"},
        params={"name": "invoice.pdf"},
    )
    assert uploaded.status_code == 200, uploaded.text
    body = uploaded.json()
    assert body["sha256"] == digest(PDF)
    assert body["bb_uri"] == f"bb://sha256/{digest(PDF)}"
    # The bytes are in the canonical store, and the room has a grant. Two rows, two jobs.
    assert digest(PDF) in pool.raw
    assert (str(ROOM_A), digest(PDF)) in pool.grants

    fetched = client.get(f"/v1/rooms/{ROOM_A}/blobs/{digest(PDF)}")
    assert fetched.status_code == 200
    assert fetched.content == PDF


def test_the_same_bytes_in_another_room_are_not_readable(client: TestClient, pool: Pool) -> None:
    """Exit test 7's second half: knowledge of the SHA-256 must not grant a read."""
    assert client.post(f"/v1/rooms/{ROOM_A}/blobs", content=PDF).status_code == 200
    # Room B is a room Alice belongs to, so this is not a membership refusal - it is the grant.
    refused = client.get(f"/v1/rooms/{ROOM_B}/blobs/{digest(PDF)}")
    assert refused.status_code == 404, refused.text
    assert (str(ROOM_B), digest(PDF)) not in pool.grants

    # And once B uploads the same bytes, one object serves both rooms.
    assert client.post(f"/v1/rooms/{ROOM_B}/blobs", content=PDF).status_code == 200
    assert client.get(f"/v1/rooms/{ROOM_B}/blobs/{digest(PDF)}").content == PDF
    assert len([k for k in pool.raw if k == digest(PDF)]) == 1


def test_the_kernel_door_refuses_an_unconfigured_or_wrong_token(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HTN_INTERNAL_TOKEN", raising=False)
    closed = client.get(f"/internal/blobs/{ROOM_A}/{digest(PDF)}")
    assert closed.status_code == 503, "an unauthenticated blob reader is not the fallback"

    monkeypatch.setenv("HTN_INTERNAL_TOKEN", "s3cret")
    assert client.get(f"/internal/blobs/{ROOM_A}/{digest(PDF)}").status_code == 401
    wrong = client.get(
        f"/internal/blobs/{ROOM_A}/{digest(PDF)}", headers={"x-htn-internal-token": "nope"}
    )
    assert wrong.status_code == 401


def test_the_kernel_door_resolves_either_room_id_and_checks_the_grant(
    client: TestClient, pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HTN_INTERNAL_TOKEN", "s3cret")
    assert client.post(f"/v1/rooms/{ROOM_A}/blobs", content=PDF).status_code == 200
    headers = {"x-htn-internal-token": "s3cret"}

    # The kernel only knows its own room key (`rooms.way_run_id`), not the product's uuid.
    by_kernel_key = client.get(f"/internal/blobs/run-{ROOM_A}/{digest(PDF)}", headers=headers)
    assert by_kernel_key.status_code == 200
    assert by_kernel_key.content == PDF

    by_room_id = client.get(f"/internal/blobs/{ROOM_A}/{digest(PDF)}", headers=headers)
    assert by_room_id.status_code == 200

    # A digest this room was never granted is a 404, even with the right token.
    other = digest(b"somebody else's file")
    assert client.get(f"/internal/blobs/{ROOM_A}/{other}", headers=headers).status_code == 404


def test_a_kernel_produced_blob_lands_in_the_same_place(
    client: TestClient, pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HTN_INTERNAL_TOKEN", "s3cret")
    headers = {"x-htn-internal-token": "s3cret", "content-type": "application/pdf"}
    written = client.post(f"/internal/blobs/{ROOM_A}", content=PDF, headers=headers)
    assert written.status_code == 200, written.text
    assert written.json()["uri"] == f"bb://sha256/{digest(PDF)}"
    # The room can now read what its own step produced, through the person-facing route.
    assert client.get(f"/v1/rooms/{ROOM_A}/blobs/{digest(PDF)}").content == PDF


class _Captured:
    """Stands in for `httpx.AsyncClient`, recording what the bridge actually sends."""

    calls: list[dict[str, Any]] = []

    def __init__(self, *a: Any, **kw: Any) -> None:
        pass

    async def __aenter__(self) -> "_Captured":
        return self

    async def __aexit__(self, *a: Any) -> None:
        return None

    async def request(self, method: str, url: str, *, json: Any = None, headers: Any = None):
        _Captured.calls.append({"method": method, "url": url, "headers": dict(headers or {})})

        class _Response:
            status_code = 200
            content = b"{}"
            text = "{}"

            def __init__(self) -> None:
                self.headers = {"content-type": "application/json"}

        return _Response()


def test_the_kernel_is_told_who_is_calling(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exit test 6: the subject is the authenticated one, and the token proves the gateway sent it."""
    _Captured.calls = []
    monkeypatch.setattr(room_canvas.httpx, "AsyncClient", _Captured)
    monkeypatch.setenv("HTN_INTERNAL_TOKEN", "s3cret")

    asyncio.run(
        room_canvas._kernel_call(
            "GET",
            "/api/rooms/run-1",
            subject=ALICE,
            tenant="tenant-a",
        )
    )
    sent = _Captured.calls[0]["headers"]
    assert sent["X-HTN-Subject"] == ALICE
    assert sent["X-HTN-Tenant"] == "tenant-a"
    assert sent["X-HTN-Internal-Token"] == "s3cret"

    # With no token configured the header is absent rather than empty: the kernel reads an empty
    # token as a mismatch, and a deployment without one should not send a lie.
    monkeypatch.delenv("HTN_INTERNAL_TOKEN", raising=False)
    _Captured.calls = []
    asyncio.run(room_canvas._kernel_call("GET", "/api/rooms/run-1", subject=ALICE))
    assert "X-HTN-Internal-Token" not in _Captured.calls[0]["headers"]
