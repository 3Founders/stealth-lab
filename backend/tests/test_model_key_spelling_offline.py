"""Which model id a listing and a connection are keyed on (docs/blinkit/slice03spec.md §3.2).

Found live: the route passed `params.unit` ("deepseek-v4.1-flash|direct") into the lookup, while a
listing and the provider body are keyed on the bare model id. Every creator/BYO lookup missed and the
run silently fell back to the platform tier - the exact substitution failure the slice exists to
prevent, arriving through a string suffix.
"""
from __future__ import annotations

import pytest

from app.providers.chat import parse_chat_body
from app.services import user_models


def test_the_body_gives_the_route_both_spellings():
    params = parse_chat_body({"model": "deepseek-v4.1-flash", "messages": [{"role": "user", "content": "hi"}]})
    assert params.model == "deepseek-v4.1-flash"
    assert params.unit == "deepseek-v4.1-flash|direct"
    # The lookup and the outbound body use `model`; only routing keys on `unit`.
    assert params.model != params.unit


class _Pool:
    def __init__(self, listing):
        self.listing = listing
        self.seen = None

    async def fetch(self, sql, *args):
        self.seen = args
        # The real query matches on the model argument, so the fake must too, or the test proves nothing.
        return [self.listing] if self.listing and self.listing["model"] == args[0] else []


@pytest.mark.asyncio
async def test_a_listing_matches_the_bare_model_id():
    pool = _Pool({"id": "l1", "owner_id": "user:creator", "provider_key": None,
                  "model": "deepseek-v4.1-flash", "visibility": "public"})
    found = await user_models.listing_for_model(pool, model="deepseek-v4.1-flash", owner_id="user:buyer")
    assert found is not None
    assert pool.seen[0] == "deepseek-v4.1-flash"


@pytest.mark.asyncio
async def test_a_listing_does_not_match_the_unit_spelling():
    pool = _Pool({"id": "l1", "owner_id": "user:creator", "provider_key": None,
                  "model": "deepseek-v4.1-flash", "visibility": "public"})
    found = await user_models.listing_for_model(pool, model="deepseek-v4.1-flash|direct", owner_id="user:buyer")
    assert found is None, "the unit is not a model id; a listing is keyed on the name"


def test_the_connection_sends_the_bare_model_name():
    key = user_models._stored({
        "id": "k1", "owner_id": "user:creator", "provider": "deepinfra",
        "base_url": "https://api.deepinfra.com/v1/openai", "label": "", "scope": "way",
        "way_row_id": "11111111-1111-1111-1111-111111111111", "per_run_cap_paise": None,
        "key_hint": "abcd", "ciphertext": b"sealed"})
    _conn, spec = user_models.connection_for_key(key, model="deepseek-v4.1-flash")
    assert spec.model == "deepseek-v4.1-flash"
    assert spec.sent_model == "deepseek-v4.1-flash", "what goes to the provider is the model, not the unit"
