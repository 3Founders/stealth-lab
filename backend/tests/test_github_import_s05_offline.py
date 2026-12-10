"""GitHub import: the four S05 fixes (docs/blinkit/slice05spec.md 3.10).

Bounded survey, a real machine-checkable `## Verify`, a `room_blobs` ACL row for the frozen source,
`/chat?room=` URLs, and the canonical Goal a `publish_way` import resolves to.
"""
from __future__ import annotations

from typing import Any

import pytest

from app.services import github_importer as gi


class _Client:
    """Answers a fixed set of paths and refuses the rest, like the real contents API."""

    def __init__(self, files: dict[str, str]):
        self.files = files
        self.read: list[str] = []

    async def default_branch(self, owner, repo):
        return "main"

    async def resolve_commit(self, owner, repo, ref):
        return "a" * 40

    async def license(self, owner, repo):
        return "MIT", "MIT License"

    async def file_text(self, owner, repo, ref, path):
        self.read.append(path)
        if path not in self.files:
            raise gi.ImportRefused(f"`{path}` does not exist", status=404, code="NOT_FOUND")
        return self.files[path]


class _Pool:
    def __init__(self):
        self.executed: list[tuple[str, tuple]] = []

    async def execute(self, sql, *args):
        self.executed.append((sql, args))
        return "OK"

    async def fetchrow(self, sql, *args):
        return {"id": "room-1"}


async def _store(pool, data, *, content_type="text/plain"):
    return {"sha256": "f" * 64, "size_bytes": len(data)}


async def _room(pool, owner, title):
    return {"id": "room-1"}


@pytest.mark.asyncio
async def test_the_survey_reads_the_manifests_and_stays_bounded():
    client = _Client({"README.md": "readme", "pyproject.toml": "[project]", "package.json": "{}"})
    source, found, manifests = await gi.survey_sources(
        client, gi.GithubTarget("o", "r", "repo"), "a" * 40)
    assert found == ["README.md", "pyproject.toml", "package.json"]
    assert set(manifests) == {"pyproject.toml", "package.json"}
    assert len(client.read) <= len(gi.SURVEY_PATHS), "a fixed shortlist, never a tree walk"
    assert "===== pyproject.toml =====" in source


@pytest.mark.asyncio
async def test_the_survey_stops_at_the_byte_cap(monkeypatch):
    monkeypatch.setattr(gi, "MAX_SURVEY_BYTES", 10)
    client = _Client({"README.md": "x" * 50, "pyproject.toml": "y" * 50})
    source, found, _ = await gi.survey_sources(client, gi.GithubTarget("o", "r", "repo"), "a" * 40)
    assert len(source.encode("utf-8")) <= 10 + 64, "the cap bounds the source, headers included"
    assert found == ["README.md"]


def test_the_goal_has_a_machine_checkable_verify_before_the_person():
    md = gi.synthesize_goal_md(gi.GithubTarget("o", "r", "repo"), commit_sha="a" * 40,
                               manifests={"pyproject.toml": "x"})
    verify = md.split("## Verify", 1)[1]
    first = next(line for line in verify.splitlines() if line.strip())
    assert "[python]" in first, "a deterministic step, not a human-only gate"
    assert "assert: $.verified == 0" in verify
    assert "[human]" in verify, "the review is still there, after the deterministic check"


def test_a_goal_without_manifests_keeps_the_review_only():
    md = gi.synthesize_goal_md(gi.GithubTarget("o", "r", "repo"), commit_sha="a" * 40)
    assert "[python]" not in md


@pytest.mark.asyncio
async def test_the_frozen_source_gets_a_room_blobs_row(monkeypatch):
    client = _Client({"README.md": "readme", "pyproject.toml": "[project]"})
    pool = _Pool()
    imported = await gi.import_github(
        pool, client=client, owner_sub="user:me", url="https://github.com/o/r", mode="trial",
        store_blob=_store, create_room=_room, model_endpoint=None, model_name=None)
    inserts = [sql for sql, _ in pool.executed if "room_blobs" in sql]
    assert len(inserts) == 1
    row = next(args for sql, args in pool.executed if "room_blobs" in sql)
    assert row[0] == imported.room_id and row[1] == "f" * 64
    assert row[4] == "user:me", "created_by is the owner's subject"
