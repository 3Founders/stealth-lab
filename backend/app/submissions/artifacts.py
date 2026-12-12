"""
The files a Way produces, kept so the person who paid can download them.

Measured 2026-11-22: a run stored only text. A step that says "write this into literaturereview.md" produced a
paragraph *describing* a file, and the buyer received the description. Nothing anywhere wrote or served bytes: the
sandbox returns only `stdout`, and its instance is deleted in a `finally` before anyone could ask for a file.

A Way's deliverable is usually a file — a `.tex`, a `.md`, a PDF, a set of source files — so that is two separate
gaps, and both are fixed here:

1. **Declared `produces`** (model/script steps). A step names what it makes. The step's own output *is* the file's
   body, so no sandbox is needed and every existing step becomes downloadable by declaring one field.
2. **Captured from the sandbox** (`script` / `tool` steps). A script writes into `$KELL_OUT`; kell reads those files
   back over the same exec channel *before* the instance is deleted, and the step's text becomes a summary of what
   it wrote rather than the whole file.

Two rules that are easy to get wrong and expensive to get wrong:

- **A truncated body is not a file.** `max_tokens` cuts a model's output mid-sentence; writing that to `.tex` gives
  the buyer a file that will not compile. `looks_truncated()` refuses to store it, and the step reports why.
- **Bytes go to object storage; Neon keeps the pointer** (`docs/procedure_outputs.md` §0). This module stores no
  bytes in Postgres: it writes the blob through `services/object_storage.py` and returns a 300-byte locator.
"""
from __future__ import annotations

import hashlib
import io
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional

# Extension -> media type. Anything unlisted is served as octet-stream, which downloads rather than renders —
# the safe default for a file kell did not write itself.
MEDIA_TYPES: dict[str, str] = {
    ".md": "text/markdown", ".txt": "text/plain", ".tex": "application/x-tex", ".bib": "application/x-bibtex",
    ".pdf": "application/pdf", ".json": "application/json", ".csv": "text/csv", ".py": "text/x-python",
    ".js": "text/javascript", ".ts": "text/typescript", ".html": "text/html", ".css": "text/css",
    ".yaml": "application/yaml", ".yml": "application/yaml", ".toml": "application/toml", ".zip": "application/zip",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".svg": "image/svg+xml",
}

# A single artifact is capped well below the object store's hard limit: a Way's deliverable is a document, not a
# dataset, and a runaway step must not be able to fill a bucket.
MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
MAX_ARTIFACTS_PER_STEP = 20
MAX_ARTIFACTS_PER_RUN = 60

# Where a script writes the files it wants to hand back. Matches the `printf`-into-exec pattern in sandbox.py.
OUT_DIR = "/out"


@dataclass(frozen=True)
class Artifact:
    """One file a run produced. `object_key` is a pointer; the bytes are in the bucket."""

    name: str
    media_type: str
    size_bytes: int
    sha256: str
    object_key: str
    order: int                       # the step that made it
    text: bool                       # safe to show inline on the page

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "media_type": self.media_type, "size_bytes": self.size_bytes,
                "sha256": self.sha256, "object_key": self.object_key, "order": self.order, "text": self.text}


def media_type_for(name: str) -> str:
    _, ext = posixpath.splitext(name.lower())
    return MEDIA_TYPES.get(ext, "application/octet-stream")


def safe_name(name: str) -> str:
    """A filename that cannot escape the download directory or be read as HTML by a browser.

    A step author is a stranger (contributions are open), so the name is untrusted input: strip directories, refuse
    `..`, drop anything that is not a conservative filename character, and never return an empty name.
    """
    base = posixpath.basename(str(name or "").replace("\\", "/")).strip()
    if base in ("", ".", "..") or base.startswith("-"):
        return "output.txt"
    # Take the extension only when it really is one (`.md`, `.tex`): `splitext` on `<script>x</script>.md` splits at
    # the dot inside the tag, which would keep the tag as part of the "extension".
    m = re.search(r"\.([A-Za-z0-9]{1,10})$", base)
    ext = m.group(1).lower() if m else ""
    stem = base[: -len(ext) - 1] if ext else base
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip(".-")
    if not cleaned:
        return f"output.{ext}" if ext else "output.txt"
    return f"{cleaned[:100]}{'.' + ext if ext else ''}"


def looks_truncated(text: str, *, output_cap_tokens: Optional[int] = None) -> Optional[str]:
    """Why this body cannot be trusted as a file, or None when it can.

    The two failure modes are both silent today: the model hit `max_tokens` (so the file ends mid-sentence), or the
    model wrapped the file in a code fence and the fence never closed (so the body is prose *about* a file).
    """
    if not text or not text.strip():
        return "the step produced no text to write"
    stripped = text.strip()
    # An unclosed fence means the closing fence was cut off — a reliable truncation signal.
    if stripped.count("```") % 2 == 1:
        return "the output ends inside an unclosed code fence (the reply was cut off)"
    if output_cap_tokens and len(stripped) // 4 >= output_cap_tokens * 0.95:
        return f"the output used its whole {output_cap_tokens}-token cap (the reply was probably cut off)"
    return None


def strip_fence(text: str) -> str:
    """The body of a fenced block when the whole reply is one fenced block, else the reply as-is."""
    stripped = text.strip()
    if not stripped.startswith("```") or stripped.count("```") < 2:
        return text
    first_end = stripped.find("\n")
    last = stripped.rfind("```")
    if first_end == -1 or last <= first_end:
        return text
    if stripped[last + 3:].strip():
        return text          # prose after the fence: the reply is not just a file
    return stripped[first_end + 1:last]


# --- a JSON reply written into a document ---------------------------------------------------------
#
# A Way's step often asks for both at once: "Output JSON: {research_question, entries:[...]}" *and* a prose
# deliverable (`produces: evidence_ledger.md`). The step's reply is then the envelope, and storing it verbatim gave the
# buyer a `.md` that opens as a wall of JSON -- which is exactly what the right-hand canvas showed (owner, 2026-12-05:
# "canvas is rendering some json"). Measured on the deck Way's own runs: evidence_ledger.md, terminology_ledger.md,
# speaker_script.md and final_gate_report.md were all JSON in a .md.
#
# The conversion keeps every value exactly as it arrived and only makes the punctuation readable: keys become headings,
# a list of objects becomes a table, a list of scalars a bullet list. A `.json` target is untouched -- there the JSON
# *is* the file -- and so is any reply that is not JSON at all.

# Extensions where a JSON reply is a document someone will read, rather than the file they asked for.
PROSE_EXTS = (".md", ".markdown", ".txt")

# A fenced block at the very start of a document: ```lang \n body \n ``` -- the language tag is not used, only the
# body's shape decides whether it becomes a document.
_FIRST_FENCE = re.compile(r"^```[^\n]*\n(.*?)\n[ \t]*```[ \t]*(?:\n+|$)", re.DOTALL)


def _humanise(key: object) -> str:
    return re.sub(r"[_-]+", " ", str(key)).strip().capitalize()


def _cell(value: object) -> str:
    """One value inside a table cell or a bullet: never a Python repr, never a newline that breaks the row."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        import json

        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value).replace("|", "\\|").replace("\r", "").replace("\n", " ")


def _table(rows: list[dict], md: bool) -> list[str]:
    keys: list[str] = []
    for row in rows:
        for k in row:
            if k not in keys:
                keys.append(k)
    if not keys:
        return []
    if not md:
        return ["- " + ", ".join(f"{_humanise(k)}: {_cell(row.get(k))}" for k in keys) for row in rows]
    head = "| " + " | ".join(_humanise(k) for k in keys) + " |"
    rule = "|" + "|".join(" --- " for _ in keys) + "|"
    return [head, rule] + ["| " + " | ".join(_cell(row.get(k)) for k in keys) + " |" for row in rows]


def _sections(rows: list[dict], md: bool) -> list[str]:
    """A list of objects whose values are too long for a table: one short block per item, every value kept."""
    out: list[str] = []
    for i, row in enumerate(rows, start=1):
        label = next((_cell(v) for v in row.values() if not isinstance(v, (dict, list)) and _cell(v)), f"Item {i}")
        out.append(f"### {label}" if md else f"{label}")
        out.append("")
        out.extend(_block(row, md))
        out.append("")
    return out


def _block(value: object, md: bool) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, dict):
        mark = "- **{}:** {}" if md else "- {}: {}"
        return [mark.format(_humanise(k), _cell(v)) for k, v in value.items()]
    if isinstance(value, list):
        if value and all(isinstance(x, dict) for x in value):
            # A speaker script's `script` is a paragraph: a table would put it in one cell and lose it.
            wide = any(isinstance(v, str) and len(v) > 120 for row in value for v in row.values())
            return _sections(value, md) if wide else _table(value, md)  # type: ignore[arg-type]
        return [f"- {_cell(x)}" for x in value]
    return [_cell(value)]


def _as_markdown(text: str, ext: str) -> Optional[str]:
    """The JSON in `text` as prose, or None when it is not a non-empty JSON object or list."""
    import json

    try:
        body = json.loads(text.strip())
    except (TypeError, ValueError):
        return None
    if isinstance(body, dict) and body:
        md = ext != ".txt"
        lines: list[str] = []
        for key, value in body.items():
            lines.append(f"## {_humanise(key)}" if md else _humanise(key))
            lines.append("")
            lines.extend(_block(value, md))
            lines.append("")
        return "\n".join(lines).strip() + "\n"
    if isinstance(body, list) and body:
        return "\n".join(_block(body, ext != ".txt")).strip() + "\n"
    return None


def as_document(text: str, name: str) -> str:
    """A step's reply that is a JSON object, written as the prose file the step declared.

    Everything the model said is kept; only the shape changes. Anything that is not JSON, not an object or a list, or
    headed for a `.json` file comes back exactly as it went in -- this is a reading aid, never a rewrite.
    """
    ext = posixpath.splitext(name.lower())[1]
    if ext not in PROSE_EXTS:
        return text
    out = _as_markdown(text, ext)
    if out is not None:
        return out
    # A fenced JSON block followed by prose is the other shape the deck Way produces (its `final_gate_report.md`):
    # the model answers in a ```json block and then writes a recommendation under it. `strip_fence` refuses that
    # (correctly -- the reply is not *only* a file), so the block is converted here and the prose after it is kept.
    stripped = text.lstrip()
    m = _FIRST_FENCE.match(stripped)
    if m:
        out = _as_markdown(m.group(1), ext)
        if out is not None:
            rest = stripped[m.end():].strip()
            return (out.rstrip() + ("\n\n" + rest if rest else "")).strip() + "\n"
    return text


def document_bytes(data: bytes, name: str) -> bytes:
    """The same rule as `as_document`, for bytes a step wrote itself rather than text we derived.

    A headless run's AI step works in the sandbox and hands back the files it wrote, which are stored verbatim
    (`way_runs._collect_artifacts`). Those files never pass through `artifacts_from_step_output`, so a step that asks
    for `Output JSON: {...}` and declares `produces: evidence_ledger.md` left the JSON envelope in a `.md` -- measured
    2026-12-05: 32 of 62 stored files across 13 runs were JSON inside a document, and the right-hand canvas rendered
    exactly that. Applying the reading aid here covers both the sandbox and the script path without touching a byte of
    anything that is not a UTF-8 document: a `.json`, a `.tex`, an image or a binary keeps its exact bytes.
    """
    if posixpath.splitext(name.lower())[1] not in PROSE_EXTS:
        return data
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    out = as_document(text, name)
    return data if out == text else out.encode("utf-8")


async def put_artifact(data: bytes, *, name: str, order: int, store: Any) -> Artifact:
    """Write one file to the object store (never to Postgres) and return its pointer."""
    if len(data) > MAX_ARTIFACT_BYTES:
        raise ValueError(f"{name} is {len(data) // 1024} KB, over the {MAX_ARTIFACT_BYTES // 1024} KB limit")
    name = safe_name(name)
    media_type = media_type_for(name)
    # Every ObjectStore returns (sha256, locator) — NOT (locator, sha). Getting this backwards stores a bare hex
    # digest as the object key, so every download later fails with "object not found" on a file that was written.
    # Pinned by test_put_artifact_stores_the_locator_not_the_digest.
    sha, locator = await store.put(data, content_type=media_type)
    return Artifact(name=name, media_type=media_type, size_bytes=len(data), sha256=sha,
                    object_key=locator, order=order, text=media_type.startswith("text/") or media_type in
                    ("application/json", "application/x-tex", "application/x-bibtex", "application/yaml"))


def produced_names(step: Mapping[str, Any]) -> list[str]:
    """What a step declares it makes. Absent = the step's output is prose, as it was before artifacts existed."""
    produces = step.get("produces")
    out: list[str] = []
    if isinstance(produces, str) and produces.strip():
        out.append(safe_name(produces))
    elif isinstance(produces, Mapping):
        n = produces.get("name")
        if isinstance(n, str) and n.strip():
            out.append(safe_name(n))
    elif isinstance(produces, Iterable):
        for p in produces:
            if isinstance(p, str) and p.strip():
                out.append(safe_name(p))
            elif isinstance(p, Mapping) and isinstance(p.get("name"), str):
                out.append(safe_name(p["name"]))
    return [n for n in dict.fromkeys(out)][:MAX_ARTIFACTS_PER_STEP]


async def artifacts_from_step_output(
    *, text: str, step: Mapping[str, Any], order: int, store: Any,
) -> tuple[list[Artifact], Optional[str]]:
    """Turn a declared step's reply into the file it asked for.

    Returns `(artifacts, refusal)`. A refusal is not an error in the run: the step's text is still a real result,
    it simply could not be trusted as a file, and saying so beats shipping a `.tex` that will not compile.
    """
    names = produced_names(step)
    if not names or store is None:
        return [], None
    cap = step.get("output_cap_tokens")
    why = looks_truncated(text, output_cap_tokens=cap if isinstance(cap, int) else None)
    if why:
        return [], why

    body = strip_fence(text)
    made: list[Artifact] = []
    declared_stems_pdf = {
        posixpath.splitext(n.lower())[0]
        for n in names
        if n.lower().endswith(".pdf")
    }
    for name in names:
        try:
            # A JSON reply written into a `.md`/`.txt` deliverable becomes a readable document (as_document); a
            # `.json`, a `.tex` or anything else keeps the bytes the step produced.
            data = document_bytes(body.encode("utf-8"), name)
            made.append(await put_artifact(data, name=name, order=order, store=store))
        except Exception as exc:  # noqa: BLE001 -- a storage fault must not lose the step's text
            return made, f"{name} could not be stored: {exc}"
        # Keep the rendered PDF directly in the step's outputs alongside every `.tex` deliverable.
        if name.lower().endswith(".tex"):
            stem = posixpath.splitext(name)[0]
            if stem.lower() not in declared_stems_pdf:
                try:
                    import base64 as _b64
                    from app.services.latex_compiler import compile_latex

                    compiled = await compile_latex(body, title=name, timeout_s=90)
                    if compiled.ok and compiled.pdf_base64:
                        pdf_bytes = _b64.b64decode(compiled.pdf_base64)
                        if pdf_bytes.startswith(b"%PDF"):
                            pdf_name = safe_name(f"{stem}.pdf")
                            made.append(await put_artifact(pdf_bytes, name=pdf_name, order=order, store=store))
                            declared_stems_pdf.add(stem.lower())
                except Exception:  # noqa: BLE001 -- best-effort: keep the `.tex` even if PDF compile fails
                    pass
    return made, None


def zip_artifacts(files: Iterable[tuple[str, bytes]], *, root: str = "way-output") -> bytes:
    """One download for a multi-file deliverable (main.tex + literaturereview.md + refs.bib)."""
    buf = io.BytesIO()
    seen: set[str] = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files:
            safe = safe_name(name)
            # Two steps can legitimately produce the same filename; the archive must keep both.
            if safe in seen:
                stem, dot, ext = safe.partition(".")
                n = 2
                while f"{stem}-{n}{dot}{ext}" in seen:
                    n += 1
                safe = f"{stem}-{n}{dot}{ext}"
            seen.add(safe)
            z.writestr(f"{root}/{safe}", data)
    return buf.getvalue()


def capture_script(*, produced: Iterable[str], order: int) -> str:
    """The shell tail appended to a script so its files come back over exec as `stdout`.

    Agent37's exec returns only `stdout`, so the file bytes have to travel through it. Each file is emitted as a
    length-prefixed block, base64'd so binary (a PDF, a PNG) survives a text channel.
    """
    import base64  # local: this function is the only place the encoding is needed

    lines = ["import base64, json, os, pathlib",
             "out = []",
             f"for rel in {list(map(str, produced))!r}:",
             f"    p = pathlib.Path({OUT_DIR!r}) / rel",
             "    if p.is_file():",
             "        out.append({'name': p.name, 'b64': base64.b64encode(p.read_bytes()).decode()})",
             "print('\\nKELL_ARTIFACTS:' + json.dumps(out))"]
    return "\n".join(lines)


def parse_captured(stdout: str) -> tuple[str, list[tuple[str, bytes]]]:
    """Split a script's `stdout` into (what it printed, the files it wrote)."""
    import base64

    marker = "\nKELL_ARTIFACTS:"
    idx = stdout.find(marker)
    if idx == -1:
        return stdout, []
    visible, payload = stdout[:idx], stdout[idx + len(marker):].strip()
    import json

    try:
        rows = json.loads(payload.splitlines()[0] if payload else "[]")
    except ValueError:
        return visible, []
    files: list[tuple[str, bytes]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            continue
        try:
            data = base64.b64decode(row.get("b64") or "", validate=True)
        except Exception:  # noqa: BLE001 -- a corrupt block drops that file, not the step
            continue
        if len(data) <= MAX_ARTIFACT_BYTES:
            files.append((safe_name(row["name"]), data))
        if len(files) >= MAX_ARTIFACTS_PER_STEP:
            break
    return visible, files


def content_disposition(name: str) -> str:
    """`attachment` forces a download. Without it a `.html` output renders and can run script on our origin."""
    safe = safe_name(name)
    return f'attachment; filename="{safe}"'


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
