"""Preflight: measure what a person gives a run BEFORE they pay, place it in a tier, and fingerprint it so the price is
locked to exactly these inputs (docs/blinkit/marketplace_pricing_and_quality.md §4 steps 2-5).

Pure and offline: no model call. A Way declares the measure its cost follows ("pages", "words", "files", "rows",
"items"); preflight measures the task text and every file in that unit, finds the tier (way_pricing.tier_for), and
returns the quote and the input hash. A run started later must present inputs with the same hash, and anything added
mid-run is measured with the same function and counted against the tier's limit (`fits_after`).

Measures:
  words   words in the task text and every text-like file (pdf, docx, txt, md, csv, html, json)
  pages   PDF pages; other documents at WORDS_PER_PAGE words a page; images 1 page each
  files   number of files
  rows    data rows in csv / tsv / xlsx (header excluded)
  items   non-empty lines of the task text (one item per line: URLs, names, questions)
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import re
import zipfile
from dataclasses import dataclass
from typing import Any, Optional, Sequence

from app.services import way_pricing

MEASURES = ("words", "pages", "files", "rows", "items")
WORDS_PER_PAGE = 400
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff")
TEXT_EXT = (".txt", ".md", ".csv", ".tsv", ".json", ".html", ".htm", ".xml", ".py", ".js", ".ts", ".tex", ".yaml", ".yml")


@dataclass
class Given:
    """One file the person gives: a name and its bytes."""
    name: str
    data: bytes

    @classmethod
    def from_b64(cls, f: dict) -> "Given":
        return cls(str(f.get("name") or "file"), base64.b64decode(str(f.get("b64") or ""), validate=False))


def _ext(name: str) -> str:
    m = re.search(r"\.[A-Za-z0-9]+$", name or "")
    return m.group(0).lower() if m else ""


def _words(text: str) -> int:
    return len(re.findall(r"\w+", text or ""))


def file_text(f: Given) -> str:
    """The readable text of a file, best effort (PDF, DOCX, XLSX, plain text); '' when it has none."""
    e = _ext(f.name)
    try:
        if e == ".pdf":
            return "\n".join(_pdf_pages_text(f.data))
        if e == ".docx":
            with zipfile.ZipFile(io.BytesIO(f.data)) as z:
                xml = z.read("word/document.xml").decode("utf-8", "replace")
            return re.sub(r"<[^>]+>", " ", xml)
        if e == ".xlsx":
            with zipfile.ZipFile(io.BytesIO(f.data)) as z:
                names = [n for n in z.namelist() if n.startswith("xl/sharedStrings")]
                xml = z.read(names[0]).decode("utf-8", "replace") if names else ""
            return re.sub(r"<[^>]+>", " ", xml)
        if e in TEXT_EXT or not e:
            return f.data.decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 -- an unreadable file measures as no text, never as an error
        return ""
    return ""


def _pdf_pages_text(data: bytes) -> list[str]:
    """Each page's text: pypdf (in requirements.txt), else PyMuPDF; [] for an unreadable PDF."""
    try:
        from pypdf import PdfReader
        return [(p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages]
    except Exception:  # noqa: BLE001
        pass
    try:
        import fitz  # PyMuPDF, where installed
        with fitz.open(stream=data, filetype="pdf") as doc:
            return [p.get_text() for p in doc]
    except Exception:  # noqa: BLE001
        return []


def pages_of(f: Given) -> int:
    e = _ext(f.name)
    if e in IMAGE_EXT:
        return 1
    if e == ".pdf":
        return len(_pdf_pages_text(f.data))
    return max(1, -(-_words(file_text(f)) // WORDS_PER_PAGE)) if file_text(f).strip() else 0


def rows_of(f: Given) -> int:
    e = _ext(f.name)
    if e in (".csv", ".tsv"):
        text = f.data.decode("utf-8", "replace")
        rows = [r for r in csv.reader(io.StringIO(text), delimiter="\t" if e == ".tsv" else ",") if any(c.strip() for c in r)]
        return max(0, len(rows) - 1)
    if e == ".xlsx":
        try:
            with zipfile.ZipFile(io.BytesIO(f.data)) as z:
                sheets = [n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n)]
                return sum(max(0, len(re.findall(r"<row\b", z.read(n).decode("utf-8", "replace"))) - 1) for n in sheets)
        except Exception:  # noqa: BLE001
            return 0
    return 0


def measure(unit: str, task: str, files: Sequence[Given]) -> float:
    """The size of these inputs in the Way's own unit."""
    if unit not in MEASURES:
        raise ValueError(f"unknown measure {unit!r}; one of {', '.join(MEASURES)}")
    if unit == "words":
        return _words(task) + sum(_words(file_text(f)) for f in files)
    if unit == "pages":
        return max(1, -(-_words(task) // WORDS_PER_PAGE)) * bool(task.strip()) + sum(pages_of(f) for f in files)
    if unit == "files":
        return len(files)
    if unit == "rows":
        return sum(rows_of(f) for f in files)
    return len([ln for ln in (task or "").splitlines() if ln.strip()])


def input_hash(task: str, files: Sequence[Given], answers: Optional[dict] = None) -> str:
    """A fingerprint of exactly what was measured and paid for: the task, every file's name and bytes, the answers."""
    h = hashlib.sha256()
    h.update((task or "").strip().encode())
    for f in sorted(files, key=lambda x: (x.name, hashlib.sha256(x.data).hexdigest())):
        h.update(b"\0file\0" + f.name.encode() + b"\0" + hashlib.sha256(f.data).digest())
    h.update(b"\0answers\0" + json.dumps(answers or {}, sort_keys=True, default=str).encode())
    return h.hexdigest()


def quote(unit: str, task: str, files: Sequence[Given], tiers: Sequence[way_pricing.Tier], *,
          answers: Optional[dict] = None) -> dict[str, Any]:
    """-> {size, unit, tier (index), price_paise, limit, hash} or {refused: why} when no tier takes it."""
    size = measure(unit, task, files)
    t = way_pricing.tier_for(size, tiers)
    if t is None:
        biggest = max((x.size_max for x in tiers if x.size_max is not None), default=None)
        return {"refused": f"this is {size:g} {unit}; this Way takes up to {biggest:g} {unit}", "size": size, "unit": unit}
    return {"size": size, "unit": unit, "tier": list(tiers).index(t), "price_paise": t.floor_paise,
            "limit": t.size_max, "hash": input_hash(task, files, answers)}


def fits_after(unit: str, paid_size: float, limit: Optional[float], added_text: str, added: Sequence[Given]) -> tuple[bool, str]:
    """Something added mid-run (a note, an answer, a file): does the run still fit the tier it was paid for?"""
    if limit is None:
        return True, ""
    more = measure(unit, added_text, added) if unit != "items" else len([x for x in added_text.splitlines() if x.strip()])
    if paid_size + more <= limit:
        return True, ""
    return False, (f"this adds {more:g} {unit}, which takes the run to {paid_size + more:g} of the {limit:g} {unit} its "
                   f"tier covers: start a separate run for it, or a run in the larger tier")
