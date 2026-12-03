"""Preflight measurement, tier quotes, the input hash and mid-run limits (app/services/run_preflight.py)."""
from __future__ import annotations

import io
import zipfile

import pytest

from app.services import run_preflight as rp
from app.services import way_pricing as wp


def pdf(pages: int, words_per_page: int = 50) -> bytes:
    import fitz
    doc = fitz.open()
    for _ in range(pages):
        doc.new_page().insert_text((72, 72), " ".join(["word"] * words_per_page))
    out = doc.tobytes()
    doc.close()
    return out


def docx(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", f"<w:document><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>")
    return buf.getvalue()


def test_pages_count_pdf_pages_images_and_text():
    files = [rp.Given("a.pdf", pdf(3)), rp.Given("b.png", b"\x89PNG"), rp.Given("c.txt", (" w" * 900).encode())]
    assert rp.measure("pages", "", files) == 3 + 1 + 3          # 900 words at 400 a page -> 3


def test_words_read_pdf_docx_and_text():
    files = [rp.Given("a.pdf", pdf(2, 10)), rp.Given("b.docx", docx("one two three")), rp.Given("c.md", b"four five")]
    assert rp.measure("words", "six seven", files) == 20 + 3 + 2 + 2


def test_rows_and_files_and_items():
    files = [rp.Given("d.csv", b"name,score\nA,1\nB,2\n\nC,3\n")]
    assert rp.measure("rows", "", files) == 3
    assert rp.measure("files", "", files * 3) == 3
    assert rp.measure("items", "https://a\n\nhttps://b\nhttps://c", []) == 3


def test_an_unreadable_file_measures_as_nothing_not_an_error():
    assert rp.measure("words", "", [rp.Given("x.pdf", b"not a pdf")]) == 0


def test_unknown_measure_is_refused():
    with pytest.raises(ValueError):
        rp.measure("tokens", "", [])


def test_the_hash_is_stable_and_changes_with_any_input():
    a = [rp.Given("a.txt", b"x"), rp.Given("b.txt", b"y")]
    h = rp.input_hash("task", a)
    assert rp.input_hash("task", list(reversed(a))) == h                   # order does not matter
    assert rp.input_hash("task ", a) == h                                  # surrounding space does not
    assert rp.input_hash("task!", a) != h
    assert rp.input_hash("task", [rp.Given("a.txt", b"x"), rp.Given("b.txt", b"z")]) != h
    assert rp.input_hash("task", a, {"1.board": "CBSE"}) != h


def _tiers():
    small = [(s, 5.0) for s in range(1, 21)]
    large = [(s, 40.0) for s in range(80, 100)]
    return wp.tiers(small + large)


def test_quote_places_the_input_in_its_tier():
    ts = _tiers()
    q = rp.quote("pages", "", [rp.Given("a.pdf", pdf(5))], ts)
    assert q["tier"] == 0 and q["price_paise"] == ts[0].floor_paise and q["size"] == 5 and len(q["hash"]) == 64
    q = rp.quote("pages", "", [rp.Given("a.pdf", pdf(90))], ts)
    assert q["tier"] == 1 and q["price_paise"] == ts[1].floor_paise


def test_mid_run_additions_count_against_the_paid_tier():
    ok, _ = rp.fits_after("pages", 15, 20, "", [rp.Given("more.pdf", pdf(3))])
    assert ok
    ok, why = rp.fits_after("pages", 15, 20, "", [rp.Given("more.pdf", pdf(9))])
    assert not ok and "24 of the 20 pages" in why
    assert rp.fits_after("pages", 500, None, "", [rp.Given("x.pdf", pdf(50))])[0]     # the last tier has no bound
