"""Publishing a document (docs/blinkit/slice05spec.md 3.4, exit tests 7-12).

Normalisation, validation naming the line, byte-for-byte body + sha256, immutable version + 1,
cost-drift, and the Goal attach/ambiguity/merged cases.
"""
from __future__ import annotations

import hashlib

import pytest

from app.services import goals as goals_service
from app.services import publication

DOC = """# Make a deck
Needs: metrics, audience
## Steps
1. [Draft][model][https://mcp.kell.org.in/v1/chat/completions]
   - prompt: draft from {{metrics}}
"""


class _Pool:
    def __init__(self, *, version=1, owner="user:creator"):
        self.version = version
        self.owner = owner
        self.inserts: list[tuple[str, tuple]] = []

    async def fetchrow(self, sql, *args):
        if "INSERT INTO procedures" in sql:
            self.inserts.append((sql, args))
            return {"id": "row-1", "procedure_id": "proc-1", "version": self.version}
        if "FROM procedures WHERE id" in sql:
            return {"owner_id": self.owner}
        return None

    async def fetch(self, sql, *args):
        return []

    async def execute(self, sql, *args):
        return "INSERT 0 1"

    async def fetchval(self, sql, *args):
        return self.owner


@pytest.mark.asyncio
async def test_a_publish_round_trip_stores_the_normalized_body_and_its_hash():
    pool = _Pool()
    out = await publication.publish_document(pool, body_md=DOC, owner_id="user:creator")
    assert out["body_md"].startswith("# Make a deck\n## Inputs")
    assert out["content_sha256"] == hashlib.sha256(out["body_md"].encode()).hexdigest()
    sql, args = pool.inserts[0]
    assert "MAX(version), 0) + 1" in sql, "the next version is derived, never written in place"
    assert args[4] == out["body_md"], "body_md is stored byte for byte"


@pytest.mark.asyncio
async def test_a_bad_document_is_refused_naming_the_line_and_writes_nothing():
    pool = _Pool()
    bad = "# T\n## Steps\n1. [x][nonsense][https://x]\n"
    with pytest.raises(publication.DocumentRefused) as caught:
        await publication.publish_document(pool, body_md=bad, owner_id="user:creator")
    assert caught.value.line == 3
    assert "unknown executor" in caught.value.message
    assert pool.inserts == []


@pytest.mark.asyncio
async def test_a_document_with_no_steps_is_refused():
    with pytest.raises(publication.DocumentRefused) as caught:
        await publication.publish_document(_Pool(), body_md="# T\n", owner_id="user:creator")
    assert "## Steps" in caught.value.message


@pytest.mark.asyncio
async def test_cost_drift_is_refused_rather_than_shipped():
    with pytest.raises(publication.DocumentRefused) as caught:
        await publication.publish_document(
            _Pool(), body_md=DOC, owner_id="user:creator", price_paise=5000, measured_cost_paise=90_000)
    assert caught.value.code == "COST_DRIFT"


@pytest.mark.asyncio
async def test_an_ambiguous_goal_returns_the_candidates_not_a_guess(monkeypatch):
    async def ambiguous(pool, **kwargs):
        return {"decision": "ambiguous", "goal": None,
                "candidates": [{"id": "a", "canonical_name": "A"}, {"id": "b", "canonical_name": "B"}]}

    monkeypatch.setattr(goals_service, "resolve_or_create_goal", ambiguous)
    with pytest.raises(publication.GoalAmbiguous) as caught:
        await publication.publish_document(_Pool(), body_md=DOC, owner_id="user:creator", goal_name="deck")
    assert len(caught.value.as_json()["candidates"]) == 2


@pytest.mark.asyncio
async def test_the_resolved_survivor_is_attached(monkeypatch):
    async def exact(pool, **kwargs):
        return {"decision": "exact", "goal": {"id": "survivor-1", "canonical_name": "Make a deck"},
                "candidates": []}

    monkeypatch.setattr(goals_service, "resolve_or_create_goal", exact)
    out = await publication.publish_document(
        _Pool(), body_md=DOC, owner_id="user:creator", goal_name="Make a deck")
    assert out["achieves_goal_id"] == "survivor-1"


@pytest.mark.asyncio
async def test_a_creative_way_is_ai_approved_and_a_verifiable_one_is_not():
    creative = await publication.publish_document(
        _Pool(), body_md=DOC, owner_id="user:creator", creative=True)
    assert creative["verification"] == "ai_approved"
    hard = DOC + "2. [Check][wasm][https://x/check.wasm]\n"
    verified = await publication.publish_document(
        _Pool(), body_md=hard, owner_id="user:creator", creative=True)
    assert verified["verification"] == "submitted", "a real verifier means the soft-check is not used"


def test_normalisation_never_emits_the_banned_word_and_keeps_colon_urns():
    out = publication.normalize_simple_markdown("1. [A][human][human://review]\n")
    assert "human:review" in out and "human://" not in out
    # The normaliser never INVENTS the word; a document that carries it is refused by validation.
    assert "hypergoal" not in publication.normalize_simple_markdown("# Make a deck\n## Steps\n").lower()
    assert publication.validate_document("# HyperGoal\n## Steps\n1. [a][http][https://x]\n")
