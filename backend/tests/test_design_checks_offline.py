"""Measured design checks and the design review (app/execution/design_checks.py)."""
from __future__ import annotations

import asyncio

import pytest

from app.execution import design_checks as dc


def slide(n, **k):
    base = {"n": n, "min_px": 24, "low_contrast": [], "overflow": [], "overlap": 0, "h_font": "Arial", "h_left": 96,
            "list_left": 96}
    return {**base, **k}


def deck(*slides):
    return {"paged": False, "slides": list(slides)}


def test_a_clean_deck_has_no_problems():
    assert dc.problems(deck(*(slide(i) for i in range(1, 6)))) == []


@pytest.mark.parametrize("bad,expect", [
    ({"min_px": 13}, "13px"),
    ({"low_contrast": [{"text": "Revenue", "ratio": 1.8, "px": 28}]}, "1.8:1"),
    ({"overflow": ["Top-Line Revenue"]}, "runs off the edge"),
    ({"overlap": 2}, "overlap"),
])
def test_each_measured_problem(bad, expect):
    out = dc.problems(deck(slide(1), slide(2, **bad), slide(3)))
    assert len(out) == 1 and expect in out[0]


def test_mixed_heading_fonts_and_drifting_alignment():
    d = deck(slide(1, h_left=200), slide(2, h_font="Georgia"), slide(3, h_font="Impact", h_left=140), slide(4))
    out = " | ".join(dc.problems(d))
    assert "3 different heading fonts" in out and "headings do not line up" in out


def test_the_title_slide_may_be_laid_out_differently():
    assert dc.problems(deck(slide(1, h_left=300), slide(2), slide(3), slide(4))) == []


def test_a_page_has_a_lower_size_floor_and_no_slide_rules():
    page = {"paged": True, "slides": [slide(1, min_px=15, h_font="X", overflow=["wide"])]}
    assert dc.problems(page) == []


def test_html_detection():
    assert dc.looks_like_html("<!DOCTYPE html><html><body>x</body></html>")
    assert dc.looks_like_html('<section class="slide">x</section>')
    assert not dc.looks_like_html("# A markdown report\n\nwith text")


def test_review_fails_on_either_and_is_unjudged_without_a_browser(monkeypatch):
    monkeypatch.setattr(dc, "check_html", lambda html: {"measured": False, "problems": []})
    out = asyncio.run(dc.review("<html><body>x</body></html>", "make slides"))
    assert out["verdict"] == "unjudged"

    monkeypatch.setattr(dc, "check_html", lambda html: {"measured": True, "problems": ["text as small as 13px"]})
    monkeypatch.setattr(dc, "screenshots", lambda html, **k: [b"png"])

    async def says_pass(model, messages):
        return {"verdict": "pass", "problems": []}
    monkeypatch.setattr(dc, "vision_verdict", lambda shots, task, ask=None: says_pass(None, None))
    out = asyncio.run(dc.review("<html></html>", "make slides"))
    assert out["verdict"] == "fail" and "13px" in out["problems"][0]


GOOD = """<!doctype html><html><head><style>*{margin:0}.slide{width:1280px;height:720px;position:relative;
background:#fff;color:#111;font-family:Arial;padding:60px 90px;box-sizing:border-box}h2{font-size:40px}
ul{font-size:26px;margin-top:30px;padding-left:30px}</style></head><body>
<section class="slide"><h2>One</h2><ul><li>First point</li></ul></section>
<section class="slide"><h2>Two</h2><ul><li>Second point</li></ul></section>
<section class="slide"><h2>Three</h2><ul><li>Third point</li></ul></section></body></html>"""


@pytest.mark.skipif(dc.chromium() is None, reason="needs a headless Chromium")
def test_real_browser_measures_a_clean_and_a_broken_deck():
    assert dc.check_html(GOOD) == {"measured": True, "problems": [], "slides": 3}
    broken = GOOD.replace("color:#111", "color:#ddd").replace("font-size:26px", "font-size:12px")
    out = " | ".join(dc.check_html(broken)["problems"])
    assert "12px" in out and "low contrast" in out
