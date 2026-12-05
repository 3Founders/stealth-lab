"""Files a Way produces (app/submissions/artifacts.py, docs/procedure_outputs.md).

Measured 2026-11-22: a run stored text only. A step saying "write this into literaturereview.md" produced a
paragraph describing a file, and the buyer received the description. These tests pin the three things that make the
fix safe:

  1. **A truncated body is refused, not stored.** `max_tokens` cuts mid-sentence; that is not a `.tex` file.
  2. **A name from a stranger cannot escape the download directory** or be rendered as HTML.
  3. **A multi-file deliverable arrives as one archive** without one file overwriting another.
"""
from __future__ import annotations

import asyncio
import io
import zipfile

from app.submissions import artifacts as art
from app.submissions.sandbox import ScriptResult


class FakeStore:
    """The object_storage.ObjectStore interface, in memory.

    Returns **(sha256, locator)** — the order every real store uses (MemoryStore, LocalFileStore, S3Store). A fake
    that returned them the other way round is how a reversed unpack survived 31 tests once.
    """

    def __init__(self) -> None:
        self.blobs: dict[str, tuple[bytes, str]] = {}

    async def put(self, data: bytes, *, content_type: str = "application/octet-stream") -> tuple[str, str]:
        sha = art.digest(data)
        locator = f"s3://bucket/{sha}"
        self.blobs[locator] = (data, content_type)
        return sha, locator

    async def get(self, locator: str) -> bytes:
        if locator not in self.blobs:
            raise KeyError(locator)
        return self.blobs[locator][0]


def _store() -> FakeStore:
    return FakeStore()


# --- declared produces: a model step's text becomes its file -----------------------------------------------------

def test_a_declared_step_writes_its_file():
    store = _store()
    step = {"order": 1, "produces": "literaturereview.md"}
    made, refusal = asyncio.run(art.artifacts_from_step_output(
        text="# Review\n\nSome prose.", step=step, order=1, store=store))
    assert refusal is None
    assert [a.name for a in made] == ["literaturereview.md"]
    assert made[0].media_type == "text/markdown"
    assert made[0].text is True


def test_a_step_that_declares_nothing_writes_nothing():
    """Every existing step keeps working exactly as it did: prose in, no file."""
    made, refusal = asyncio.run(art.artifacts_from_step_output(
        text="just an answer", step={"order": 1}, order=1, store=_store()))
    assert made == [] and refusal is None


def test_the_bytes_are_the_text_not_a_description_of_it():
    store = _store()
    body = "# Review\n\nThe actual content."
    made, _ = asyncio.run(art.artifacts_from_step_output(
        text=body, step={"order": 1, "produces": "r.md"}, order=1, store=store))
    assert asyncio.run(store.get(made[0].object_key)) == body.encode()


def test_a_fenced_reply_stores_the_body_without_the_fence():
    """Models habitually wrap a file in ```; the fence is not part of the .tex."""
    store = _store()
    text = "```latex\n\\documentclass{article}\n\\begin{document}hi\\end{document}\n```"
    made, _ = asyncio.run(art.artifacts_from_step_output(
        text=text, step={"order": 1, "produces": "main.tex"}, order=1, store=store))
    stored = asyncio.run(store.get(made[0].object_key)).decode()
    assert "```" not in stored
    assert stored.startswith("\\documentclass")


# --- a JSON reply into a document: the canvas must not open as a wall of JSON --------------------------------------
#
# Measured 2026-12-05 on the deck Way's own runs: steps ask for `Output JSON: {...}` and declare a `.md` deliverable,
# so evidence_ledger.md, terminology_ledger.md, speaker_script.md and final_gate_report.md were JSON in a .md and the
# right-hand canvas rendered the envelope (owner: "canvas is rendering some json").

JSON_REPLY = """{
  "research_question": "Does a natural-language HTN survive a renamed input field?",
  "entries": [
    {"id": "E1", "claim_or_value": "Preconditions read user_name", "verified": true},
    {"id": "E2", "claim_or_value": "The web app posts email", "verified": false}
  ],
  "gaps": ["No public baseline for the renamed case"]
}"""


def test_a_json_reply_into_markdown_is_written_as_a_document():
    store = _store()
    made, refusal = asyncio.run(art.artifacts_from_step_output(
        text=JSON_REPLY, step={"order": 4, "produces": "evidence_ledger.md"}, order=4, store=store))
    assert refusal is None and [a.name for a in made] == ["evidence_ledger.md"]
    stored = asyncio.run(store.get(made[0].object_key)).decode()
    # Keys are headings, a list of objects is a table, a list of strings a bullet list.
    assert "## Research question" in stored
    assert "## Entries" in stored
    assert "| Id | Claim or value | Verified |" in stored
    assert "- No public baseline for the renamed case" in stored
    # Not the envelope: no braces, no quoted keys, no JSON punctuation.
    assert not stored.lstrip().startswith("{")
    assert '"research_question"' not in stored
    # Every value survives, exactly.
    for value in ("E1", "Preconditions read user_name", "yes", "no"):
        assert value in stored


def test_a_json_reply_into_a_json_file_is_left_alone():
    """A `.json` deliverable IS the JSON: it must round-trip byte for byte."""
    store = _store()
    made, _ = asyncio.run(art.artifacts_from_step_output(
        text=JSON_REPLY, step={"order": 1, "produces": "ledger.json"}, order=1, store=store))
    stored = asyncio.run(store.get(made[0].object_key)).decode()
    assert stored == JSON_REPLY


def test_a_latex_deliverable_is_never_rewritten():
    """A `.tex` is LaTeX, not Markdown: a JSON reply there stays exactly as it came (and is not made worse)."""
    store = _store()
    made, _ = asyncio.run(art.artifacts_from_step_output(
        text=JSON_REPLY, step={"order": 1, "produces": "main.tex"}, order=1, store=store))
    assert asyncio.run(store.get(made[0].object_key)).decode() == JSON_REPLY


def test_prose_is_unchanged_by_the_document_rule():
    """The common case -- a step that writes prose -- keeps its bytes."""
    store = _store()
    body = "# Review\n\nSome prose that is not JSON."
    made, _ = asyncio.run(art.artifacts_from_step_output(
        text=body, step={"order": 1, "produces": "review.md"}, order=1, store=store))
    assert asyncio.run(store.get(made[0].object_key)) == body.encode()


def test_a_plain_text_deliverable_gets_the_same_values_without_markdown():
    store = _store()
    made, _ = asyncio.run(art.artifacts_from_step_output(
        text=JSON_REPLY, step={"order": 1, "produces": "ledger.txt"}, order=1, store=store))
    stored = asyncio.run(store.get(made[0].object_key)).decode()
    assert "## " not in stored and "|" not in stored
    assert "Research question" in stored and "E2" in stored


# --- the same rule for bytes a step wrote itself (the sandbox path) ------------------------------------------------
#
# A headless run's AI step works in Agent37 and hands back the files it wrote; `way_runs._collect_artifacts` stores
# those verbatim. Measured 2026-12-05: 32 of 62 stored files across 13 runs were JSON inside a `.md` (the deck Way's
# evidence_ledger.md, terminology_ledger.md, speaker_script.md, final_gate_report.md), and the canvas rendered the
# envelope. The sandbox path has to apply the same reading aid.

def test_a_json_document_captured_from_the_sandbox_is_stored_as_a_document(monkeypatch):
    from app.execution import way_runs

    store = _store()
    monkeypatch.setattr("app.services.object_storage.get_store", lambda: store)
    entry: dict = {}
    step = {"order": 4, "produces": "evidence_ledger.md"}
    run = {"_captured": [("evidence_ledger.md", JSON_REPLY.encode("utf-8"))]}
    asyncio.run(way_runs._collect_artifacts(step, run, JSON_REPLY, entry))

    assert [f["name"] for f in entry["files"]] == ["evidence_ledger.md"]
    stored = asyncio.run(store.get(entry["files"][0]["object_key"])).decode()
    assert "## Research question" in stored and "## Entries" in stored
    assert not stored.lstrip().startswith("{")
    assert '"research_question"' not in stored


def test_a_json_file_captured_from_the_sandbox_keeps_its_bytes(monkeypatch):
    from app.execution import way_runs

    store = _store()
    monkeypatch.setattr("app.services.object_storage.get_store", lambda: store)
    entry: dict = {}
    step = {"order": 1, "produces": "ledger.json"}
    run = {"_captured": [("ledger.json", JSON_REPLY.encode("utf-8"))]}
    asyncio.run(way_runs._collect_artifacts(step, run, JSON_REPLY, entry))

    assert asyncio.run(store.get(entry["files"][0]["object_key"])) == JSON_REPLY.encode("utf-8")


def test_a_captured_image_is_never_decoded_or_rewritten():
    """Binary files must survive the document rule byte for byte: a PNG that starts with `{` is still a PNG."""
    png = b"\x89PNG\r\n\x1a\n" + b"{\"not\": \"json\"}"
    assert art.document_bytes(png, "chart.png") == png
    assert art.document_bytes(b"\xff\xfe\x00bad", "notes.md") == b"\xff\xfe\x00bad"


def test_a_prose_document_captured_is_unchanged():
    body = "# Review\n\nSome prose that is not JSON."
    assert art.document_bytes(body.encode("utf-8"), "review.md") == body.encode("utf-8")


# --- the deck Way's gate report: a fenced JSON block *and* prose under it -----------------------------------------
#
# Measured 2026-12-05 on the stored runs: 7 of the 8 documents that still opened as JSON were
# `final_gate_report.md`, which the model writes as a ```json block followed by a recommendation. Neither the
# whole-text rule nor `strip_fence` (which refuses a reply that is not *only* a file) touched it.

FENCED_REPLY = """```json
{"cohesivity": {"pass": false, "evidence": "Slide 3 has no bridge"}, "slides": 14}
```

Re-run steps 10 and 14, then this gate again."""


def test_a_fenced_json_block_with_prose_under_it_becomes_a_document():
    out = art.as_document(FENCED_REPLY, "final_gate_report.md")
    assert "## Cohesivity" in out
    assert "**Pass:** no" in out
    assert not out.lstrip().startswith("```")
    # The prose under the block is kept, exactly.
    assert out.rstrip().endswith("Re-run steps 10 and 14, then this gate again.")


def test_a_fenced_json_block_with_nothing_after_it_is_a_document():
    out = art.as_document('```json\n{"a": 1}\n```', "gate.md")
    assert out == "## A\n\n1\n"


def test_a_fenced_code_block_that_is_not_json_is_left_alone():
    src = "```python\nprint(1)\n```\n\nA note."
    assert art.as_document(src, "notes.md") == src


def test_a_fenced_block_is_never_rewritten_in_a_json_target():
    assert art.as_document(FENCED_REPLY, "gate.json") == FENCED_REPLY


def test_a_fenced_json_captured_from_the_sandbox_is_stored_as_a_document(monkeypatch):
    from app.execution import way_runs

    store = _store()
    monkeypatch.setattr("app.services.object_storage.get_store", lambda: store)
    entry: dict = {}
    step = {"order": 15, "produces": "final_gate_report.md"}
    run = {"_captured": [("final_gate_report.md", FENCED_REPLY.encode("utf-8"))]}
    asyncio.run(way_runs._collect_artifacts(step, run, FENCED_REPLY, entry))

    stored = asyncio.run(store.get(entry["files"][0]["object_key"])).decode()
    assert "## Cohesivity" in stored and "```json" not in stored
    assert "Re-run steps 10 and 14" in stored




def test_a_long_script_is_sections_not_one_giant_table_row():
    """The deck Way's speaker_script.md is a list of slides whose `script` is a paragraph each."""
    store = _store()
    reply = ('{"slides": [{"n": 1, "script": "' + ("word " * 60).strip() + '", "words": 120},'
             ' {"n": 2, "script": "' + ("more " * 60).strip() + '", "words": 110}]}')
    made, _ = asyncio.run(art.artifacts_from_step_output(
        text=reply, step={"order": 14, "produces": "speaker_script.md"}, order=14, store=store))
    stored = asyncio.run(store.get(made[0].object_key)).decode()
    assert "### 1" in stored and "### 2" in stored        # one block per slide
    assert "| ---" not in stored                          # not a table with a paragraph in a cell
    assert "**Script:** word word" in stored


def test_a_reply_that_is_prose_around_a_fence_is_not_stripped():
    """Only a reply that IS a file gets unwrapped; prose with an example must not lose its example."""
    prose = "Here is the file:\n```\nx\n```\nHope that helps."
    assert art.strip_fence(prose) == prose


# --- refusal: a body that is not a usable file ----------------------------------------------------------------

def test_a_truncated_reply_is_refused_rather_than_stored():
    step = {"order": 1, "produces": "main.tex", "output_cap_tokens": 100}
    made, refusal = asyncio.run(art.artifacts_from_step_output(
        text="x" * 400, step=step, order=1, store=_store()))
    assert made == []
    assert refusal and "cap" in refusal


def test_an_unclosed_code_fence_is_read_as_truncation():
    why = art.looks_truncated("```tex\n\\section{Intro}\n")
    assert why and "fence" in why


def test_an_empty_step_output_is_refused():
    assert art.looks_truncated("   ") is not None


def test_a_healthy_body_passes():
    assert art.looks_truncated("# Review\n\nComplete.") is None


# --- untrusted names -------------------------------------------------------------------------------------------

def test_a_name_cannot_escape_the_download_directory():
    assert art.safe_name("../../etc/passwd") == "passwd"
    assert art.safe_name("..\\..\\windows\\system32\\cmd.exe") == "cmd.exe"


def test_a_dotfile_or_dotdot_becomes_a_safe_default():
    assert art.safe_name("..") == "output.txt"
    assert art.safe_name("") == "output.txt"


def test_a_name_cannot_smuggle_markup():
    """A stranger names their output; the name must not carry `<script>` into a header or the served filename."""
    for hostile in ("<script>alert(1)</script>.md", "a<b>c</b>.tex", "x\"onload=y.html"):
        got = art.safe_name(hostile)
        assert "<" not in got and ">" not in got and '"' not in got, got
        assert got.endswith((".md", ".tex", ".html")), got


def test_a_space_in_a_name_does_not_break_the_header():
    assert art.safe_name("main tex.tex") == "main-tex.tex"


def test_html_is_forced_to_download_never_rendered():
    assert art.content_disposition("x.html").startswith("attachment;")
    assert 'filename="x.html"' in art.content_disposition("x.html")


def test_an_unknown_extension_is_octet_stream():
    """The safe default: a browser downloads a type it cannot render."""
    assert art.media_type_for("thing.xyz") == "application/octet-stream"


# --- producing several files -----------------------------------------------------------------------------------

def test_a_step_may_declare_several_files():
    names = art.produced_names({"produces": ["main.tex", "refs.bib"]})
    assert names == ["main.tex", "refs.bib"]


def test_a_declared_produces_object_is_accepted():
    assert art.produced_names({"produces": {"name": "report.pdf"}}) == ["report.pdf"]


def test_the_zip_holds_every_file():
    data = art.zip_artifacts([("main.tex", b"\\documentclass{article}"), ("refs.bib", b"@book{a}")])
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert sorted(z.namelist()) == ["way-output/main.tex", "way-output/refs.bib"]
    assert art.media_type_for("out.zip") == "application/zip"


def test_two_steps_writing_the_same_name_keep_both_in_the_zip():
    """Otherwise the archive silently loses one of a buyer's files."""
    data = art.zip_artifacts([("notes.md", b"first"), ("notes.md", b"second")])
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = sorted(z.namelist())
        assert names == ["way-output/notes-2.md", "way-output/notes.md"]
        assert z.read("way-output/notes.md") == b"first"
        assert z.read("way-output/notes-2.md") == b"second"


def test_put_artifact_stores_the_locator_not_the_digest():
    """Every ObjectStore returns (sha256, locator). Reversing them stores a bare hex digest as the object key, so
    the file is written and every later download fails — a bug that only shows up on a real download."""
    store = _store()
    a = asyncio.run(art.put_artifact(b"hello", name="x.md", order=1, store=store))
    assert a.object_key.startswith("s3://bucket/"), a.object_key
    assert a.sha256 == art.digest(b"hello")
    assert asyncio.run(store.get(a.object_key)) == b"hello", "the stored key must actually resolve"


def test_a_file_over_the_size_limit_is_refused():
    try:
        asyncio.run(art.put_artifact(b"x" * (art.MAX_ARTIFACT_BYTES + 1), name="big.bin", order=1, store=_store()))
    except ValueError as exc:
        assert "limit" in str(exc)
    else:
        raise AssertionError("an oversized file must not be stored")


# --- the script path: real bytes written inside the sandbox -----------------------------------------------------

def test_a_script_that_wrote_nothing_returns_a_plain_result():
    """No `produces` means the script path is byte-for-byte what it was."""
    out, files = art.parse_captured("hello\nworld")
    assert out == "hello\nworld" and files == []


def test_captured_files_come_back_out_of_stdout_as_bytes():
    """Agent37's exec returns only stdout, so a file has to travel through it — base64, binary-safe."""
    import base64
    import json

    payload = json.dumps([{"name": "chart.png", "b64": base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()}])
    visible, files = art.parse_captured("made 1 file\nKELL_ARTIFACTS:" + payload)
    assert visible.rstrip() == "made 1 file"
    assert files == [("chart.png", b"\x89PNG\r\n\x1a\n")]


def test_a_corrupt_capture_block_drops_that_file_not_the_step():
    visible, files = art.parse_captured("done\nKELL_ARTIFACTS:[{\"name\": \"a.md\", \"b64\": \"!!!not-base64\"}]")
    assert visible.rstrip() == "done" and files == []


def test_a_captured_name_is_still_sanitised():
    import base64
    import json

    payload = json.dumps([{"name": "../../x.sh", "b64": base64.b64encode(b"echo hi").decode()}])
    _, files = art.parse_captured("\nKELL_ARTIFACTS:" + payload)
    assert files[0][0] == "x.sh"


def test_the_capture_tail_asks_only_for_declared_files():
    tail = art.capture_script(produced=["main.tex"], order=1)
    assert "main.tex" in tail and "KELL_ARTIFACTS" in tail
    assert art.OUT_DIR == "/out"


def test_script_result_shape_is_unchanged():
    """The new `produces` argument must not alter what an existing caller receives."""
    r = ScriptResult(0, "out", "")
    assert (r.exit_code, r.stdout, r.stderr) == (0, "out", "")


# --- imports into the sandbox: the literature.md -> .tex case ---------------------------------------------

def test_an_imported_file_is_written_into_out_before_the_step_runs():
    from app.submissions.sandbox import _materialise_agent37_command

    cmd = _materialise_agent37_command({"literaturereview.md": "# Review\n\nBody."})
    assert "/out/literaturereview.md" in cmd
    assert "base64 -d" in cmd, "binary inputs must survive a text channel"
    assert cmd.startswith("mkdir -p /out")


def test_a_large_import_is_chunked_under_the_request_cap():
    """Agent37 caps an exec request body at 1 MB; a 2 MB import must not be sent as one command."""
    from app.submissions.sandbox import _materialise_agent37_command

    big = "x" * 3_000_000
    cmd = _materialise_agent37_command({"big.md": big})
    # 3 MB base64s to ~4 MB, so it must arrive as several appends rather than one.
    assert cmd.count("base64 -d >>") >= 4
    assert all(len(part) < 1_000_000 for part in cmd.split(" && "))


def test_an_import_round_trips_byte_for_byte():
    """The encoding is the whole risk: a corrupted .tex compiles wrong or not at all."""
    import base64
    import re

    from app.submissions.sandbox import _materialise_agent37_command

    body = "\\documentclass{article}\n\\begin{document}\nnäive — 日本語\n\\end{document}\n"
    cmd = _materialise_agent37_command({"main.tex": body})
    pieces = re.findall(r"printf '%s' '([A-Za-z0-9+/=]+)' \| base64 -d", cmd)
    assert base64.b64decode("".join(pieces)).decode() == body


def test_an_import_name_cannot_walk_out_of_out():
    from app.submissions.sandbox import _safe_relpath

    assert _safe_relpath("../../etc/passwd").startswith("etc/passwd")


def test_a_path_escaping_out_is_refused():
    from app.submissions.sandbox import _safe_relpath

    assert _safe_relpath("a/b.md") == "a/b.md"
    try:
        _safe_relpath("..")
    except Exception:
        pass
    else:
        raise AssertionError("a name with no legal path must be refused, not silently kept")

