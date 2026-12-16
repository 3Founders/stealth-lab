"""Public/authenticated LaTeX compilation API for Kell Canvas (`POST /v1/latex/compile`)."""
from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.deps import get_auth_context
from app.services.auth_context import Principal
from app.services.latex_compiler import MAX_SOURCE_BYTES, compile_latex, get_cached_pdf_bytes

router = APIRouter(prefix="/v1/latex", tags=["latex"])

_RATE_WINDOW_S = 60.0
_RATE_LIMIT = 20
_MAX_RATE_BUCKETS = 50_000
_RATE_BUCKETS: dict[str, deque[float]] = defaultdict(deque)


class LatexCompileRequest(BaseModel):
    source: str = Field(..., min_length=1, max_length=MAX_SOURCE_BYTES)
    engine: Literal["auto", "tectonic", "pdflatex", "xelatex"] = "auto"
    title: Optional[str] = Field(default=None, max_length=240)
    files: Optional[dict[str, str]] = None


def _rate_key(request: Request, principal: Principal) -> str:
    subj = getattr(principal, "subject", None)
    if subj:
        return f"sub:{subj}"
    client = getattr(request, "client", None)
    return f"ip:{getattr(client, 'host', 'unknown')}"


def _enforce_rate_limit(key: str) -> None:
    now = time.monotonic()
    if key not in _RATE_BUCKETS and len(_RATE_BUCKETS) >= _MAX_RATE_BUCKETS:
        stale = [k for k, dq in _RATE_BUCKETS.items() if not dq or now - dq[-1] > _RATE_WINDOW_S]
        for k in stale:
            _RATE_BUCKETS.pop(k, None)
        if len(_RATE_BUCKETS) >= _MAX_RATE_BUCKETS:
            raise HTTPException(status_code=503, detail="LaTeX compile rate-limiter busy; retry shortly.")
    q = _RATE_BUCKETS[key]
    while q and now - q[0] > _RATE_WINDOW_S:
        q.popleft()
    if len(q) >= _RATE_LIMIT:
        raise HTTPException(status_code=429, detail="Too many LaTeX compile requests; wait a moment and try again.")
    q.append(now)


@router.post("/compile")
async def compile_latex_route(
    body: LatexCompileRequest,
    request: Request,
    principal: Principal = Depends(get_auth_context),
) -> dict:
    _enforce_rate_limit(_rate_key(request, principal))
    try:
        res = await compile_latex(
            body.source,
            engine=body.engine,
            title=body.title,
            files=body.files,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return res.to_dict()


@router.get("/pdf/{digest}.pdf")
async def get_compiled_pdf(digest: str) -> Response:
    """Serve a compiled LaTeX PDF by SHA-256 digest."""
    pdf_bytes = get_cached_pdf_bytes(digest)
    if pdf_bytes is None:
        raise HTTPException(status_code=404, detail="Compiled PDF not found in cache.")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "Content-Disposition": f'inline; filename="{digest[:12]}.pdf"',
        },
    )
