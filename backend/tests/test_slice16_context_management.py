"""Slice 16 unit tests: PageIndex PDF/text indexing, page slicing, and structured 413 limits."""
from __future__ import annotations

import io
import pytest

from app.services import pdf_index as pi


def _make_sample_pdf(pages_text: list[str], *, bookmarks: list[tuple[str, int]] | None = None) -> bytes:
    """Create a real multi-page PDF in memory using PyMuPDF (`fitz`) or `pypdf`."""
    try:
        import fitz

        doc = fitz.open()
        for text in pages_text:
            page = doc.new_page(width=612, height=792)
            page.insert_text((72, 72), text, fontsize=12)
        if bookmarks:
            doc.set_toc([[1, title, page_idx + 1] for title, page_idx in bookmarks])
        data = doc.tobytes()
        doc.close()
        return data
    except ImportError:
        pass

    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    for text in pages_text:
        page = writer.add_blank_page(width=612, height=792)
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        font_ref = writer._add_object(font)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
        })
        lines = text.splitlines()
        ops = ["BT", "/F1 12 Tf", "72 720 Td", "16 TL"]
        for ln in lines:
            esc = ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"({esc}) Tj T*")
        ops.append("ET")
        stream = DecodedStreamObject()
        stream.set_data("\n".join(ops).encode("latin-1", errors="ignore"))
        stream_ref = writer._add_object(stream)
        page[NameObject("/Contents")] = stream_ref

    if bookmarks:
        for title, page_idx in bookmarks:
            writer.add_outline_item(title, page_idx)

    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_pdf_index_extracts_bookmarks_and_page_map():
    pdf = _make_sample_pdf(
        [
            "Chapter 1: Foundations\nLinear algebra and eigenvalues.",
            "More linear algebra examples and proofs.",
            "Chapter 2: Optimization\nGradient descent and convexity.",
            "Stochastic gradient descent notes.",
        ],
        bookmarks=[("Chapter 1: Foundations", 0), ("Chapter 2: Optimization", 2)],
    )
    idx = pi.build_pdf_index(pdf, filename="notes.pdf")
    assert idx["kind"] == "pdf"
    assert idx["filename"] == "notes.pdf"
    assert idx["total_pages"] == 4
    assert len(idx["page_map"]) == 4
    assert len(idx["toc_tree"]) == 2
    assert idx["toc_tree"][0]["title"] == "Chapter 1: Foundations"
    assert idx["toc_tree"][0]["start_page"] == 1
    assert idx["toc_tree"][0]["end_page"] == 2
    assert idx["toc_tree"][1]["title"] == "Chapter 2: Optimization"
    assert idx["toc_tree"][1]["start_page"] == 3
    assert idx["toc_tree"][1]["end_page"] == 4


def test_pdf_index_falls_back_to_heuristics_without_bookmarks():
    pdf = _make_sample_pdf([
        "1. Introduction\nOverview of context engineering.",
        "Details of observation masking.",
        "2. Experiments\nBenchmark results across models.",
    ])
    idx = pi.build_pdf_index(pdf, filename="paper.pdf")
    assert idx["total_pages"] == 3
    titles = [t["title"] for t in idx["toc_tree"]]
    assert any("Introduction" in t for t in titles)
    assert any("Experiments" in t for t in titles)


def test_read_pdf_pages_slices_and_clamps_bounds():
    pdf = _make_sample_pdf([
        "Page One Content",
        "Page Two Content",
        "Page Three Content",
    ])
    res = pi.read_pdf_pages(pdf, start_page=2, end_page=3)
    assert res["total_pages"] == 3
    assert res["start_page"] == 2
    assert res["end_page"] == 3
    assert res["truncated"] is False
    assert len(res["pages"]) == 2
    assert "Page Two Content" in res["pages"][0]["text"]
    assert "Page Three Content" in res["pages"][1]["text"]

    clamped = pi.read_pdf_pages(pdf, start_page=99, end_page=120)
    assert clamped["start_page"] == 3
    assert clamped["end_page"] == 3
    assert len(clamped["pages"]) == 1


def test_text_index_and_page_slice():
    md = "\n".join(
        ["# Section One"]
        + [f"line {i}" for i in range(1, 90)]
        + ["## Section Two"]
        + [f"tail {i}" for i in range(1, 30)]
    ).encode("utf-8")
    idx = pi.build_text_index(md, filename="guide.md", lines_per_page=80)
    assert idx["kind"] == "text"
    assert idx["total_pages"] == 2
    assert [t["title"] for t in idx["toc_tree"]] == ["Section One", "Section Two"]

    sliced = pi.read_text_pages(md, start_page=2, end_page=2, lines_per_page=80)
    assert sliced["start_page"] == 2
    assert sliced["end_page"] == 2
    assert "## Section Two" in sliced["pages"][0]["text"]


def test_chat_routes_body_caps_differentiate_service_and_browser():
    from app.mcp_server import chat_routes as cr

    assert cr.MAX_SERVICE_BODY_BYTES >= 6 * 1024 * 1024
    assert cr.MAX_BODY_BYTES >= 512 * 1024
    assert cr.MAX_SERVICE_BODY_BYTES > cr.MAX_BODY_BYTES


def test_scanned_blank_pdf_is_handled_gracefully():
    """Scanned/image-only PDFs with 0 extracted text must not crash PageIndex or page slicing."""
    pdf = _make_sample_pdf(["", ""])
    idx = pi.build_pdf_index(pdf, filename="scanned.pdf")
    assert idx["kind"] == "pdf"
    assert idx["total_pages"] == 2
    assert idx["total_chars"] == 0
    assert len(idx["page_map"]) == 2

    sliced = pi.read_pdf_pages(pdf, start_page=1, end_page=2)
    assert sliced["total_pages"] == 2
    assert len(sliced["pages"]) == 2
    assert sliced["truncated"] is False


def test_read_pdf_pages_enforces_max_chars_truncation_flag():
    block = "\n".join(f"Line {i:02d}: structured context observation data" for i in range(1, 20))
    pdf = _make_sample_pdf([block, block, block])
    res = pi.read_pdf_pages(pdf, start_page=1, end_page=3, max_chars=400)
    assert res["truncated"] is True
    total_returned = sum(p["chars"] for p in res["pages"])
    assert total_returned <= 420


def test_multibyte_utf8_text_index_and_slicing():
    """Devanagari, LaTeX math symbols, and emojis must slice cleanly with zero UTF-8 corruption."""
    md = "\n".join(
        ["# keळ — सन्दर्भ सूचकांक 🚀"]
        + [f"Equation {i}: ∑∫αβ ≤ γ (keळ)" for i in range(1, 50)]
        + ["## परिणाम ✅"]
        + [f"Result {i}: ₹{i * 10} · 99.4% accuracy" for i in range(1, 30)]
    ).encode("utf-8")
    idx = pi.build_text_index(md, filename="multibyte.md", lines_per_page=40)
    assert idx["total_pages"] == 2
    assert any("keळ" in t["title"] for t in idx["toc_tree"])
    assert any("परिणाम" in t["title"] for t in idx["toc_tree"])

    p2 = pi.read_text_pages(md, start_page=2, end_page=2, lines_per_page=40)
    assert "परिणाम ✅" in p2["pages"][0]["text"]
    assert "₹" in p2["pages"][0]["text"]


def test_chat_routes_structured_413_error_shape():
    """Verify chat_routes exposes structured 413 error helper/metadata for kernel retry."""
    import inspect
    from app.mcp_server import chat_routes as cr

    src = inspect.getsource(cr)
    assert "request_too_large" in src
    assert "max_bytes" in src
    assert "received_bytes" in src

