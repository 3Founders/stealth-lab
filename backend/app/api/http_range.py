"""One HTTP `Range` implementation for the file routes that hand a browser a video or a PDF.

Without `Accept-Ranges`/`206`, a browser cannot seek an MP4 and some refuse to play one at all, and a 50 MB file is read
into memory to be sent whole (docs/blinkit/slice02spec.md §3.7). RFC 7233 is small enough to implement once and share:

* one range only — a multi-range request is answered with the WHOLE file (a `200`), which the spec allows; browsers ask
  for one range at a time when seeking;
* a range that starts past the end is `416` with `Content-Range: bytes */<size>`, never an empty `200`;
* the caller decides permission FIRST. A range is not a capability: it narrows a response the caller may already read.
"""

from __future__ import annotations

from typing import Optional


class RangeNotSatisfiable(Exception):
    """The requested range cannot be served: answer `416` with `Content-Range: bytes */<size>`."""

    def __init__(self, size: int) -> None:
        super().__init__("the requested range is outside the file")
        self.size = int(size)


def parse_range(header: Optional[str], size: int) -> Optional[tuple[int, int]]:
    """(first, last) inclusive byte positions, `None` when the whole file should be sent.

    `None`/unparseable -> the whole file. `bytes=100-`, `bytes=-500` (the last 500 bytes) and `bytes=0-1023` are
    understood. A multi-range request and a `bytes=5-2` (last before first) are read as "send it all" rather than
    failing a request the browser will simply retry.
    """
    size = int(size)
    if not header:
        return None
    text = header.strip()
    if not text.lower().startswith("bytes="):
        return None
    spec = text[6:].strip()
    if "," in spec or "-" not in spec:
        return None
    head, _, tail = spec.partition("-")
    head, tail = head.strip(), tail.strip()
    suffix = head == ""
    if not ((head.isdigit() or suffix) and (tail.isdigit() or tail == "")):
        return None                                  # a range we do not understand is the whole file, never a 500
    if suffix:                                       # the LAST n bytes
        if tail == "":
            return None
        length = int(tail)
        if length <= 0:
            raise RangeNotSatisfiable(size)
        return (max(0, size - length), size - 1) if size else None
    first = int(head)
    last = int(tail) if tail and int(tail) > 0 else size - 1
    if tail and int(tail) < first:
        return None                                  # `bytes=5-2`: backwards, so send it all
    if first >= size:
        raise RangeNotSatisfiable(size)
    return (first, min(last, size - 1))


def ranged_response(data: bytes, *, header: Optional[str], media_type: str, headers: dict[str, str]):
    """A `200` (whole file, `Accept-Ranges: bytes`) or a `206` (the asked-for slice, `Content-Range`), or `416`."""
    from starlette.responses import Response

    size = len(data)
    base = {**headers, "Accept-Ranges": "bytes"}
    try:
        span = parse_range(header, size)
    except RangeNotSatisfiable:
        return Response(b"", status_code=416, headers={**base, "Content-Range": f"bytes */{size}"})
    except Exception:  # a range implementation must never turn a request into a 500
        span = None
    if span is None:
        return Response(content=data, media_type=media_type, headers=base)
    first, last = span
    return Response(
        content=data[first:last + 1],
        status_code=206,
        media_type=media_type,
        headers={**base, "Content-Range": f"bytes {first}-{last}/{size}"},
    )
