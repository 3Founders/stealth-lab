"""Verify Google Drive & hosted script fetching, runtime detection, and review script_source attachment."""
from __future__ import annotations

import asyncio

import pytest

from app.submissions import review, runs, sandbox


def test_raw_url_normalizes_gdrive_and_github_repo_entry():
    assert runs.raw_url("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrSt/view?usp=sharing") == (
        "https://drive.usercontent.google.com/download?id=1AbCdEfGhIjKlMnOpQrSt&export=download&confirm=t"
    )
    assert runs.raw_url("https://drive.google.com/open?id=1AbCdEfGhIjKlMnOpQrSt") == (
        "https://drive.usercontent.google.com/download?id=1AbCdEfGhIjKlMnOpQrSt&export=download&confirm=t"
    )
    assert runs.raw_url("https://github.com/acme/repo@main#scripts/discover.py") == (
        "https://raw.githubusercontent.com/acme/repo/main/scripts/discover.py"
    )


def test_runtime_for_source_detects_extensionless_gdrive_python_script():
    gdrive_url = "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrSt/view"
    assert sandbox.runtime_for(gdrive_url) is None
    py_src = "#!/usr/bin/env python3\nimport json\nprint(json.dumps({'ok': True}))\n"
    assert sandbox.runtime_for_source(gdrive_url, py_src) == sandbox.RUNTIMES[".py"]
    sh_src = "#!/bin/bash\nset -e\necho hi\n"
    assert sandbox.runtime_for_source(gdrive_url, sh_src) == sandbox.RUNTIMES[".sh"]


def test_review_check_step_fetches_script_source_for_gdrive_url_step(monkeypatch):
    fetched: list[str] = []

    async def _fake_fetch_text(url: str, *, as_code: bool = False, limit: int = runs.MAX_PAGE) -> str:
        fetched.append(url)
        assert as_code is True
        return "#!/usr/bin/env python3\nimport urllib.request\ndef discover():\n    return ['arxiv', 'hf']\n"

    monkeypatch.setattr(runs, "fetch_text", _fake_fetch_text)
    step = {
        "order": 2,
        "kind": "automated",
        "title": "Run hosted discovery script",
        "prompt": "Execute the hosted Python discovery script over arXiv, HF, OpenReview, and SWHID.",
        "locator": {
            "type": "url",
            "value": "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrSt/view?usp=sharing",
        },
    }
    res = asyncio.run(review.check_step(None, step))
    assert res["ok"] is True, res
    assert len(fetched) == 1
    assert "def discover():" in res["script_source"]


def test_review_check_step_rejects_private_gdrive_html_interstitial(monkeypatch):
    async def _fake_fetch_text(url: str, *, as_code: bool = False, limit: int = runs.MAX_PAGE) -> str:
        raise runs.RunError("Google Drive returned an HTML sign-in or interstitial page instead of raw script source")

    monkeypatch.setattr(runs, "fetch_text", _fake_fetch_text)
    step = {
        "order": 2,
        "kind": "automated",
        "title": "Run hosted discovery script",
        "prompt": "Execute Python script from Google Drive",
        "locator": {
            "type": "script",
            "value": "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrSt/view",
        },
    }
    res = asyncio.run(review.check_step(None, step))
    assert res["ok"] is False
    assert any("Google Drive" in p for p in res["problems"])
