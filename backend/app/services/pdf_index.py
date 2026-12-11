"""Vectorless PageIndex-style PDF & large-text indexer (Slice 16 §6.2).

Instead of dumping raw 100-page PDF text into an LLM prompt (causing 413 / context rot) or
maintaining a brittle 512-token vector chunk store that severs tables and citations, this module
deterministically extracts:
  - `toc_tree`: hierarchical headings -> 1-indexed inclusive `[start_page, end_page]` ranges + char counts + previews
  - `page_map`: per-page compact map `[{page, chars, preview}]`
  - `read_pdf_pages(pdf_bytes, start_page, end_page)`: lossless text slice for exact requested pages

Also supports large UTF-8 text / Markdown / CSV / JSON files via line-indexed sections so models
can inspect big text artifacts on demand without loading megabytes into one prompt.
"""
from __future__ import annotations

import io
import re
from typing import Any

_HEADING_RE = re.compile(
    r"^(?:"
    r"(?:chapter|section|part|unit|module|appendix)\s+[A-Za-z0-9IVXivx]+[:.\s\-].{2,100}"
    r"|(?:\d+(?:\.\d+){0,3})[\s.)]+[A-Z][^\n]{2,100}"
    r"|[A-Z][A-Z0-9\s\-:&/]{4,72}"
    r")$"
)

_MD_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")


def _clean_preview(text: str, limit: int = 180) -> str:
    compact = " ".join((text or "").split())
    if len(compact) <= limit:
        return compact
    return compact[: max(0, limit - 1)].rstrip() + "…"


def _extract_outline_entries(reader: Any) -> list[tuple[int, str, int]]:
    """Flatten native PDF bookmarks into `(level, title, 1-indexed page)` tuples."""
    entries: list[tuple[int, str, int]] = []
    try:
        outline = reader.outline
    except Exception:  # noqa: BLE001
        return entries

    def walk(nodes: Any, level: int) -> None:
        if not isinstance(nodes, list):
            return
        for node in nodes:
            if isinstance(node, list):
                walk(node, level + 1)
                continue
            title = str(getattr(node, "title", None) or "").strip()
            if not title:
                continue
            try:
                page_idx = reader.get_destination_page_number(node)
            except Exception:  # noqa: BLE001
                continue
            if isinstance(page_idx, int) and page_idx >= 0:
                entries.append((level, title[:140], page_idx + 1))

    walk(outline, 1)
    return entries


def _heuristic_headings(page_texts: list[str]) -> list[tuple[int, str, int]]:
    """Fallback heading detector when a PDF has no embedded bookmarks/outline."""
    found: list[tuple[int, str, int]] = []
    for idx, text in enumerate(page_texts, start=1):
        lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
        for ln in lines[:12]:
            if len(ln) < 4 or len(ln) > 110:
                continue
            if _HEADING_RE.match(ln):
                level = 2 if re.match(r"^\d+\.\d+", ln) else 1
                found.append((level, ln[:120], idx))
                break
    return found


def _load_pdf_pages_and_outline(pdf_bytes: bytes) -> tuple[list[str], list[tuple[int, str, int]]]:
    """Extract `(page_texts, outline_entries)` using pypdf, PyMuPDF (`fitz`), or pdfplumber."""
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes))
        page_texts = []
        for page in reader.pages:
            try:
                page_texts.append(page.extract_text() or "")
            except Exception:  # noqa: BLE001
                page_texts.append("")
        return page_texts, _extract_outline_entries(reader)
    except ImportError:
        pass

    try:
        import fitz  # PyMuPDF

        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            page_texts = [page.get_text("text") or "" for page in doc]
            outline = [
                (int(lvl), str(title).strip()[:140], int(pg))
                for lvl, title, pg in (doc.get_toc() or [])
                if str(title).strip() and int(pg) >= 1
            ]
            return page_texts, outline
        finally:
            doc.close()
    except ImportError:
        pass

    import pdfplumber

    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        page_texts = [(page.extract_text() or "") for page in pdf.pages]
    return page_texts, []


def build_pdf_index(pdf_bytes: bytes, *, filename: str = "document.pdf") -> dict[str, Any]:
    """Build a compact PageIndex `toc_tree` + `page_map` for a PDF (1-indexed pages)."""
    page_texts, outline_entries = _load_pdf_pages_and_outline(pdf_bytes)
    total_pages = len(page_texts)
    page_map: list[dict[str, Any]] = []
    total_chars = 0

    for i, txt in enumerate(page_texts, start=1):
        chars = len(txt)
        total_chars += chars
        page_map.append({"page": i, "chars": chars, "preview": _clean_preview(txt, 180)})

    raw_headings = outline_entries or _heuristic_headings(page_texts)
    # Deduplicate consecutive identical (title, page) pairs and clamp pages.
    cleaned: list[tuple[int, str, int]] = []
    for lvl, title, pg in raw_headings:
        pg = max(1, min(total_pages, pg)) if total_pages else 1
        if cleaned and cleaned[-1][1] == title and cleaned[-1][2] == pg:
            continue
        cleaned.append((lvl, title, pg))

    toc_tree: list[dict[str, Any]] = []
    if cleaned and total_pages > 0:
        for idx, (lvl, title, start_pg) in enumerate(cleaned):
            next_start = cleaned[idx + 1][2] if idx + 1 < len(cleaned) else total_pages + 1
            end_pg = max(start_pg, min(total_pages, next_start - 1 if next_start > start_pg else start_pg))
            section_chars = sum(len(page_texts[p - 1]) for p in range(start_pg, end_pg + 1))
            toc_tree.append({
                "title": title,
                "level": lvl,
                "start_page": start_pg,
                "end_page": end_pg,
                "char_count": section_chars,
                "preview": _clean_preview(page_texts[start_pg - 1], 160),
            })
    elif total_pages > 0:
        # Uniform page-window index (every 5 pages) when document has no headings at all.
        step = 5
        for start_pg in range(1, total_pages + 1, step):
            end_pg = min(total_pages, start_pg + step - 1)
            section_chars = sum(len(page_texts[p - 1]) for p in range(start_pg, end_pg + 1))
            toc_tree.append({
                "title": f"Pages {start_pg}-{end_pg}",
                "level": 1,
                "start_page": start_pg,
                "end_page": end_pg,
                "char_count": section_chars,
                "preview": _clean_preview(page_texts[start_pg - 1], 160),
            })

    return {
        "kind": "pdf",
        "filename": filename,
        "total_pages": total_pages,
        "total_chars": total_chars,
        "toc_tree": toc_tree,
        "page_map": page_map,
    }


def read_pdf_pages(
    pdf_bytes: bytes,
    *,
    start_page: int = 1,
    end_page: int | None = None,
    max_chars: int = 80_000,
) -> dict[str, Any]:
    """Extract lossless text for 1-indexed inclusive `[start_page, end_page]`."""
    page_texts, _ = _load_pdf_pages_and_outline(pdf_bytes)
    total_pages = len(page_texts)
    if total_pages == 0:
        return {"kind": "pdf", "total_pages": 0, "start_page": 0, "end_page": 0, "truncated": False, "pages": []}

    s = max(1, min(total_pages, int(start_page)))
    e = max(s, min(total_pages, int(end_page if end_page is not None else s)))
    pages: list[dict[str, Any]] = []
    used = 0
    truncated = False

    for p in range(s, e + 1):
        txt = page_texts[p - 1]
        if max_chars > 0 and used + len(txt) > max_chars:
            rem = max(0, max_chars - used)
            pages.append({"page": p, "text": txt[:rem], "chars": rem, "truncated": True})
            truncated = True
            break
        pages.append({"page": p, "text": txt, "chars": len(txt), "truncated": False})
        used += len(txt)

    return {
        "kind": "pdf",
        "total_pages": total_pages,
        "start_page": s,
        "end_page": pages[-1]["page"] if pages else e,
        "truncated": truncated,
        "pages": pages,
    }


def build_text_index(data: bytes, *, filename: str = "document.txt", lines_per_page: int = 80) -> dict[str, Any]:
    """Build a compact line-window / markdown-heading index for large UTF-8 text files."""
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    total_lines = len(lines)
    total_pages = max(1, (total_lines + lines_per_page - 1) // lines_per_page) if total_lines else 0
    toc_tree: list[dict[str, Any]] = []

    for idx, ln in enumerate(lines, start=1):
        m = _MD_HEADING_RE.match(ln)
        if m:
            pg = ((idx - 1) // lines_per_page) + 1
            toc_tree.append({
                "title": m.group(2).strip()[:120],
                "level": len(m.group(1)),
                "start_page": pg,
                "end_page": pg,
                "start_line": idx,
            })

    page_map: list[dict[str, Any]] = []
    for p in range(1, total_pages + 1):
        lo = (p - 1) * lines_per_page
        hi = min(total_lines, lo + lines_per_page)
        chunk = "\n".join(lines[lo:hi])
        page_map.append({
            "page": p,
            "start_line": lo + 1,
            "end_line": hi,
            "chars": len(chunk),
            "preview": _clean_preview(chunk, 160),
        })

    return {
        "kind": "text",
        "filename": filename,
        "total_pages": total_pages,
        "total_lines": total_lines,
        "total_chars": len(text),
        "lines_per_page": lines_per_page,
        "toc_tree": toc_tree,
        "page_map": page_map,
    }


def read_text_pages(
    data: bytes,
    *,
    start_page: int = 1,
    end_page: int | None = None,
    lines_per_page: int = 80,
    max_chars: int = 80_000,
) -> dict[str, Any]:
    """Slice a UTF-8 text file by 1-indexed logical page windows."""
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    total_lines = len(lines)
    total_pages = max(1, (total_lines + lines_per_page - 1) // lines_per_page) if total_lines else 0
    if total_pages == 0:
        return {"kind": "text", "total_pages": 0, "start_page": 0, "end_page": 0, "truncated": False, "pages": []}

    s = max(1, min(total_pages, int(start_page)))
    e = max(s, min(total_pages, int(end_page if end_page is not None else s)))
    pages: list[dict[str, Any]] = []
    used = 0
    truncated = False

    for p in range(s, e + 1):
        lo = (p - 1) * lines_per_page
        hi = min(total_lines, lo + lines_per_page)
        chunk = "\n".join(lines[lo:hi])
        if max_chars > 0 and used + len(chunk) > max_chars:
            rem = max(0, max_chars - used)
            pages.append({"page": p, "start_line": lo + 1, "end_line": hi, "text": chunk[:rem], "chars": rem, "truncated": True})
            truncated = True
            break
        pages.append({"page": p, "start_line": lo + 1, "end_line": hi, "text": chunk, "chars": len(chunk), "truncated": False})
        used += len(chunk)

    return {
        "kind": "text",
        "total_pages": total_pages,
        "start_page": s,
        "end_page": pages[-1]["page"] if pages else e,
        "truncated": truncated,
        "pages": pages,
    }
