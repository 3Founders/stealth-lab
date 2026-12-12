"""Offline tests for backend LaTeX-to-PDF compiler service and `/v1/latex/compile` route."""
from __future__ import annotations

import base64
import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import latex as latex_api
from app.mcp_server.rest_routes import is_user_path
from app.services import latex_compiler as lc
from app.services.sandbox_providers import _needs_latex

SAMPLE_PDF_B64 = base64.b64encode(b"%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n").decode("ascii")


def test_normalize_latex_source_wraps_fragments_and_preserves_full_docs():
    full = "\\documentclass{article}\n\\begin{document}\nHello\n\\end{document}\n"
    assert lc.normalize_latex_source(full) == full

    frag = "\\section{Intro}\n$E=mc^2$"
    wrapped = lc.normalize_latex_source(frag, title="My Paper")
    assert "\\documentclass[11pt]{article}" in wrapped
    assert "\\title{My Paper}" in wrapped
    assert "\\begin{document}" in wrapped
    assert "\\end{document}" in wrapped
    assert "$E=mc^2$" in wrapped


def test_parse_missing_packages_extracts_styles_and_blocks_traversal():
    log = (
        "! LaTeX Error: File `tcolorbox.sty' not found.\n"
        "! LaTeX Error: File `neurips_2025.cls' not found.\n"
        "! I can't find file `../evil.sty'.\n"
    )
    assert lc.parse_missing_packages(log) == ["tcolorbox.sty", "neurips_2025.cls"]


def test_preferred_engine_routing():
    assert lc.preferred_engine("\\documentclass{article}\\begin{document}hi\\end{document}") == "tectonic"
    assert lc.preferred_engine("\\pdfoutput=1\n\\documentclass{article}") == "pdflatex"
    assert lc.preferred_engine("\\usepackage{neurips_2025}") == "pdflatex"
    assert lc.preferred_engine("\\documentclass{article}", engine="xelatex") == "xelatex"


def test_sandbox_script_triggers_latex_template_and_route_is_mounted():
    assert _needs_latex(lc._LATEX_SANDBOX_SCRIPT) is True
    assert is_user_path("/v1/latex/compile") is True


@pytest.mark.asyncio
async def test_compile_latex_uses_sandbox_and_caches_by_sha256():
    lc.clear_latex_cache()
    mock_run = AsyncMock(
        return_value={
            "provider": "agent37",
            "exit_code": 0,
            "stdout": json.dumps({
                "ok": True,
                "engine": "tectonic",
                "packages_downloaded": ["tcolorbox.sty"],
                "warnings": [],
                "error": None,
                "log_tail": "Compiled OK",
            }),
            "stderr": "",
            "artifacts": [
                {"filename": "document.pdf", "content_type": "application/pdf", "b64": SAMPLE_PDF_B64},
            ],
        }
    )

    tex = "\\documentclass{article}\\usepackage{tcolorbox}\\begin{document}Hi\\end{document}"
    with patch.object(lc, "run_in_sandbox", mock_run):
        first = await lc.compile_latex(tex, title="Test")
        second = await lc.compile_latex(tex, title="Test")

    assert first.ok is True
    assert first.cached is False
    assert first.engine == "tectonic"
    assert first.packages_downloaded == ["tcolorbox.sty"]
    assert first.pdf_base64 == SAMPLE_PDF_B64

    assert second.ok is True
    assert second.cached is True
    assert second.pdf_base64 == SAMPLE_PDF_B64
    assert mock_run.await_count == 1
    assert mock_run.await_args.kwargs["network"] == "public_only"


@pytest.mark.asyncio
async def test_compile_latex_rejects_traversal_aux_filename():
    with pytest.raises(ValueError, match="Invalid auxiliary filename"):
        await lc.compile_latex("\\documentclass{article}\\begin{document}x\\end{document}", files={"../secret.sty": "bad"})


def test_latex_compile_http_endpoint():
    lc.clear_latex_cache()
    latex_api._RATE_BUCKETS.clear()
    app = FastAPI()
    app.include_router(latex_api.router)

    mock_run = AsyncMock(
        return_value={
            "provider": "agent37",
            "exit_code": 0,
            "stdout": json.dumps({
                "ok": True,
                "engine": "pdflatex",
                "packages_downloaded": ["algorithm2e.sty"],
                "warnings": ["LaTeX Warning: Reference `sec:1' undefined"],
                "error": None,
                "log_tail": "Output written on main.pdf (1 page).",
            }),
            "stderr": "",
            "artifacts": [
                {"filename": "document.pdf", "content_type": "application/pdf", "b64": SAMPLE_PDF_B64},
            ],
        }
    )

    with patch.object(lc, "run_in_sandbox", mock_run):
        client = TestClient(app)
        resp = client.post(
            "/v1/latex/compile",
            json={"source": "\\documentclass{article}\\begin{document}Hello\\end{document}", "title": "Paper"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["engine"] == "pdflatex"
        assert body["packages_downloaded"] == ["algorithm2e.sty"]
        assert body["pdf_base64"] == SAMPLE_PDF_B64

        bad = client.post(
            "/v1/latex/compile",
            json={"source": "\\documentclass{article}\\begin{document}Hello\\end{document}", "files": {"../bad.sty": "x"}},
        )
        assert bad.status_code == 400
