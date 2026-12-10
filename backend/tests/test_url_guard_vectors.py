"""One SSRF corpus, two implementations (docs/blinkit/slice04spec.md §3.2, exit test 1).

The file is the contract: `backend/tests/fixtures/ssrf_vectors.json`. The Rust guard in
`htn-kernel/crates/htn-runtime-native/tests/ssrf_vectors.rs` reads the same bytes with `include_str!`, so a vector
added here is a failing test in both languages until both refuse it. Neither guard may drift.

Every vector must be refused by *shape* or by *address*. A public name that resolves to loopback
(`localtest.me`) is refused at resolution; offline it does not resolve, which is also a refusal — the test asserts
the refusal, not the reason, because "does not resolve" is a safe answer too.
"""

from __future__ import annotations

import asyncio
import json
import pathlib

import pytest

from app.providers.types import ProviderCallDenied
from app.providers.url_guard import check_endpoint, validate_url_shape

VECTORS = json.loads(
    (pathlib.Path(__file__).parent / "fixtures" / "ssrf_vectors.json").read_text(encoding="utf-8")
)


def _refused(url: str) -> bool:
    try:
        validate_url_shape(url)
        asyncio.run(check_endpoint(url))
    except ProviderCallDenied:
        return True
    return False


def test_the_corpus_is_not_empty_and_carries_a_reason():
    # An empty or unlabelled corpus would pass every parametrised test below while proving nothing.
    assert len(VECTORS) >= 10
    assert all(isinstance(v.get("url"), str) and v.get("why") for v in VECTORS)


@pytest.mark.parametrize("vector", VECTORS, ids=[v["why"] for v in VECTORS])
def test_every_vector_is_refused(vector: dict[str, str]) -> None:
    assert _refused(vector["url"]), f"{vector['why']} was allowed: {vector['url']}"


def test_a_normal_https_endpoint_is_still_allowed():
    # The corpus is a blocklist test; it must not have been "passed" by refusing everything.
    assert validate_url_shape("https://api.example.com/v1/tools") == ("https", "api.example.com", 443)
