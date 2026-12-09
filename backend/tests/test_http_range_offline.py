"""HTTP Range on the file routes (docs/blinkit/slice02spec.md §3.7, §5 tests 11–12).

A browser cannot seek an MP4 without `Accept-Ranges`/`206`, and some browsers refuse to play one at all. The licence
check still runs FIRST — a range narrows a response the caller may already read, it is never a way in — so these
tests are about the byte arithmetic and the status codes, which is the half that is easy to get subtly wrong.
"""

from __future__ import annotations

import pytest

from app.api.http_range import RangeNotSatisfiable, parse_range, ranged_response

DATA = bytes(range(256)) * 8          # 2048 bytes


def test_no_range_sends_the_whole_file_and_says_it_accepts_ranges():
    res = ranged_response(DATA, header=None, media_type="video/mp4", headers={})
    assert res.status_code == 200
    assert res.headers["accept-ranges"] == "bytes"
    assert int(res.headers["content-length"]) == len(DATA)


def test_a_closed_range_is_a_206_with_the_right_content_range():
    """`Range: bytes=0-1023` -> 206 and `bytes 0-1023/2048`, which is what makes a video seekable."""
    res = ranged_response(DATA, header="bytes=0-1023", media_type="video/mp4", headers={})
    assert res.status_code == 206
    assert res.headers["content-range"] == f"bytes 0-1023/{len(DATA)}"
    assert len(res.body) == 1024
    assert res.body == DATA[:1024]


def test_an_open_range_runs_to_the_end():
    res = ranged_response(DATA, header="bytes=2000-", media_type="video/mp4", headers={})
    assert res.status_code == 206
    assert res.headers["content-range"] == f"bytes 2000-2047/{len(DATA)}"


def test_a_suffix_range_is_the_last_n_bytes():
    assert parse_range("bytes=-100", len(DATA)) == (len(DATA) - 100, len(DATA) - 1)


def test_a_range_past_the_end_is_416_with_the_size():
    """§5 test 12: `bytes=99999999-` -> 416 and `Content-Range: bytes */<size>`, never an empty 200."""
    res = ranged_response(DATA, header=f"bytes={len(DATA) + 1}-", media_type="video/mp4", headers={})
    assert res.status_code == 416
    assert res.headers["content-range"] == f"bytes */{len(DATA)}"
    assert res.body == b""


def test_a_last_range_past_the_end_is_clamped_not_a_416():
    """A browser asking for a byte past the end of a growing file: the spec says clamp, and it must not fail."""
    assert parse_range("bytes=2000-999999", len(DATA)) == (2000, len(DATA) - 1)


def test_a_backwards_or_malformed_range_sends_the_whole_file():
    for header in ("bytes=5-2", "bytes=abc-def", "items=0-1", "bytes=0-1,4-5", ""):
        assert parse_range(header, len(DATA)) is None


def test_parse_refuses_a_suffix_of_nothing():
    with pytest.raises(RangeNotSatisfiable):
        parse_range("bytes=-0", len(DATA))
