"""Offline unit tests for sandbox workspace-file hydration and S1-1 catalog/latex rate-limit fixes."""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.api import account_models, latex
from app.services import agent_harnesses, sealed_ways
from app.services.auth_context import AnonymousContext, AuthContext


class _FakePool:
    def __init__(self, room_id: str, rows: list[dict]):
        self._room_id = room_id
        self._rows = rows

    async def fetchrow(self, sql: str, *args):
        if "FROM rooms" in sql:
            return {"id": self._room_id}
        return None

    async def fetch(self, sql: str, *args):
        if "FROM room_blobs" in sql:
            wanted = set(args[1])
            return [r for r in self._rows if r["sha256"] in wanted]
        return []


class _FakeBlobStore:
    def __init__(self, blobs: dict[str, bytes]):
        self._blobs = blobs

    async def get(self, locator: str) -> bytes:
        return self._blobs[locator]


@pytest.mark.asyncio
async def test_workspace_hydration_authorizes_verifies_and_blocks_traversal(monkeypatch, tmp_path):
    patch_bytes = b"diff --git a/x.py b/x.py\n+fix\n"
    patch_sha = hashlib.sha256(patch_bytes).hexdigest()
    tampered_sha = "a" * 64
    unauth_sha = "b" * 64

    pool = _FakePool(
        "room-123",
        [
            {"sha256": patch_sha, "locator": "loc-patch"},
            {"sha256": tampered_sha, "locator": "loc-tampered"},
        ],
    )
    store = _FakeBlobStore({
        "loc-patch": patch_bytes,
        "loc-tampered": b"wrong-bytes",
    })
    monkeypatch.setattr("app.services.object_storage.get_store", lambda: store)

    inputs = {
        "__htn_workspace_files": {
            "/out/src_only.patch": {"uri": f"bb:sha256/{patch_sha}", "size_bytes": len(patch_bytes)},
            "/out/tampered.txt": {"uri": f"bb:sha256/{tampered_sha}", "size_bytes": 11},
            "/out/unauth.txt": {"uri": f"bb:sha256/{unauth_sha}", "size_bytes": 5},
            "/out/../etc/passwd": {"uri": f"bb:sha256/{patch_sha}", "size_bytes": len(patch_bytes)},
            "/etc/hosts": {"uri": f"bb:sha256/{patch_sha}", "size_bytes": len(patch_bytes)},
        }
    }
    preamble, paths = await agent_harnesses._build_workspace_hydration_preamble(
        inputs, run_id="run-123", pool=pool
    )
    assert paths == ["/out/src_only.patch"]
    assert patch_sha in preamble

    # Execute the generated preamble redirected to tmp_path/out to verify exact byte restoration.
    out_dir = tmp_path / "out"
    rewritten = preamble.replace("/out/src_only.patch", str(out_dir / "src_only.patch").replace("\\", "/"))
    exec(compile(rewritten, "<hydration>", "exec"), {})
    assert (out_dir / "src_only.patch").read_bytes() == patch_bytes


def test_models_catalog_blocks_xff_rotation_and_forged_bearer(monkeypatch):
    fresh_guard = sealed_ways.CatalogScrapeGuard()
    monkeypatch.setattr(sealed_ways, "CATALOG_SCRAPE_GUARD", fresh_guard)

    app = FastAPI()
    app.state.pool = None
    app.include_router(account_models.probe_router)
    client = TestClient(app)

    # 20 anonymous requests with rotating X-Forwarded-For + garbage Bearer hit 429 on #21.
    statuses = []
    for i in range(25):
        r = client.get(
            "/v1/models/catalog",
            headers={
                "X-Forwarded-For": f"10.0.{i // 250}.{i % 250 + 1}",
                "Authorization": f"Bearer forged-garbage-{i}",
            },
        )
        statuses.append(r.status_code)
    assert 429 in statuses, f"expected 429 after 20 anon requests, got {statuses}"
    assert statuses[:20] == [200] * 20
    assert statuses[20] == 429


def test_latex_rate_key_ignores_spoofed_xff():
    req = SimpleNamespace(
        headers={"x-forwarded-for": "1.2.3.4, 5.6.7.8"},
        client=SimpleNamespace(host="198.51.100.42"),
    )
    anon = AnonymousContext()
    assert latex._rate_key(req, anon) == "ip:198.51.100.42"

    authed = SimpleNamespace(subject="user-42")
    assert latex._rate_key(req, authed) == "sub:user-42"
