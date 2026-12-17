"""What a submission is, checked before anything is stored.

    {"goal": "ML research", "description": "...",
     "steps": [{"kind": "human", "description": "Search 'xyz' on abc.com and copy the top 5 links"},
               {"kind": "automated", "prompt": "Summarise the papers behind those links", "locator": "https://..."}]}

A step is `human` (a description of what the person does) or `automated` (a prompt to kell, a locator, or both). The
kind can be left out: a step with only a description is human, one with a prompt or a locator is automated. A locator
is a website (http/https), a file, a script, or a tool; a bare string is classified, or pass {"type", "value"}.

The mode is never asked for: fully_human (every step human), fully_ai (every step automated), human_ai (both).
`preview()` says which before the person submits.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

# No step count and no character caps at intake (owner, 2026-12-01: "we don't want to have max 20 texts thing, and
# character caps"). The previous limits -- 20 steps, 4000 characters of prose, 200 of name -- refused a real Way at the
# door for no reason the person could act on. A crisp Way is still the advice, and the surfaces that READ a Way clamp
# for their own budget, which is the right place for a budget: `retrieval_document` takes 40 steps / 4000 characters
# into the embedding, and `sentence_ranker` feeds a model 8. Those are lossy on purpose, so a long Way still ranks and
# runs; truncating at intake only denied it a home.
#
# What is still checked is the SHAPE (kind, a human step has a description, an automated one has a prompt or locator),
# not the size. Filenames are still capped by `artifacts.safe_name`, because a name reaches a Content-Disposition header
# and a download path; that is not a readability budget.
MAX_STEPS = None
MAX_TEXT = None
MAX_NAME = None
LOCATOR_TYPES = ("url", "file", "script", "tool", "procedure", "goal", "agent")
SCRIPT_EXT = (".py", ".sh", ".bash", ".ps1", ".js", ".mjs", ".ts", ".rb", ".pl", ".bat", ".cmd", ".ipynb")
MODE_LABEL = {"fully_human": "Fully Human", "human_ai": "Human+AI", "fully_ai": "Fully AI"}


class SubmissionError(ValueError):
    """The submission cannot be stored as sent; the message says what to change."""


@dataclass
class Step:
    order: int
    kind: str                                   # human | automated
    title: str
    description: str = ""
    prompt: str = ""
    locator: Optional[dict] = None              # {type, value}
    produces: Optional[list[str]] = None        # the file(s) this step hands back (db/222_step_produces.sql)
    coord: Optional[str] = None                 # optional hierarchical/parallel coordinate e.g. "2a", "2b", "2a.1"
    sweep: Optional[str] = None                 # optional fan-out expression e.g. "$.queries" or "$.step_2"
    harness: Optional[str] = None               # optional headless agent harness e.g. "auto", "pi", "opencode", "dsh"
    model: Optional[str] = None                 # optional model handle e.g. "auto", "hinoki/hinoki-1", "custom:<id>", or "https://api.hinoki.ai/v1::model"
    inputs: Optional[list[dict[str, Any]]] = None  # structured step intake fields (Slice 24B)
    check: Optional[str] = None                 # optional `- check:` assertion expression for the HTN kernel
    input_bindings: Optional[dict[str, str]] = None  # explicit `{ key: "$.path" | "\"literal\"" }` map for [procedure]/[goal] steps

    def as_dict(self) -> dict:
        out = {"order": self.order, "kind": self.kind, "title": self.title, "description": self.description,
               "prompt": self.prompt, "locator": self.locator, "produces": self.produces}
        if self.coord:
            out["coord"] = self.coord
        if self.sweep:
            out["sweep"] = self.sweep
        if self.harness:
            out["harness"] = self.harness
        if self.model:
            out["model"] = self.model
        if self.inputs:
            out["inputs"] = self.inputs
        if self.check:
            out["check"] = self.check
        if self.input_bindings:
            out["input_bindings"] = self.input_bindings
        return out


@dataclass
class Submission:
    goal: str
    description: str
    steps: list[Step] = field(default_factory=list)
    specializes: str = ""          # optional parent Goal name or id this Way's Goal specializes (goal_relations edge)
    forked_from_id: str = ""       # optional source submission UUID for a procedure-level FORKED_FROM edge

    @property
    def mode(self) -> str:
        return mode_of([s.kind for s in self.steps])


def mode_of(kinds: list[str]) -> str:
    kinds_set = set(kinds)
    if kinds_set == {"human"}:
        return "fully_human"
    if kinds_set == {"automated"}:
        return "fully_ai"
    return "human_ai"


def _text(value: Any, where: str, limit: Optional[int] = MAX_TEXT) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise SubmissionError(f"{where} must be text")
    text = value.strip()
    if limit is not None and len(text) > limit:
        raise SubmissionError(f"{where} is longer than {limit} characters")
    return text


def classify_produces(raw: Any, where: str) -> Optional[list[str]]:
    """The file(s) a step hands back, as sanitised names. None when the step produces no file.

    A name reaches a `Content-Disposition` header and a download path, so it is cleaned at intake rather than trusted
    later (`artifacts.safe_name`). Rejecting a traversal instead of silently rewriting it keeps a submitted Way
    honest: the author sees what kell stored.
    """
    from app.submissions.artifacts import safe_name

    if raw is None or raw == "":
        return None
    names: list[str] = []
    if isinstance(raw, str):
        names = [raw]
    elif isinstance(raw, dict):
        only = raw.get("name")
        if isinstance(only, str):
            names = [only]
    elif isinstance(raw, list):
        names = [n for n in raw if isinstance(n, str)]
    if not names:
        raise SubmissionError(f"{where}: give a filename, or a list of filenames")
    cleaned: list[str] = []
    for n in names:
        if "/" in n or "\\" in n or n.strip() in (".", ".."):
            raise SubmissionError(f"{where}: {n!r} must be a plain filename, not a path")
        safe = safe_name(n)
        if not safe:
            raise SubmissionError(f"{where}: {n!r} is not a usable filename")
        cleaned.append(safe)
    return list(dict.fromkeys(cleaned))[:10]


_WAY_URL_RE = re.compile(
    r"^(?:https?://(?:www\.)?kell\.org\.in)?/(?:way|solution|proc)/([0-9a-fA-F-]{36}|[A-Za-z0-9_-]+)/?(?:[?#].*)?$",
    re.I,
)
_DB_PROC_RE = re.compile(r"^db:(?://)?procedures?/([^/\s?#]+)/?(?:[?#].*)?$", re.I)


def extract_way_id(value: str) -> Optional[str]:
    """Return the id from `https://kell.org.in/proc/<id>`, `/way/<id>`, or `db:procedures/<id>`."""
    raw = str(value or "").strip()
    if not raw:
        return None
    m = _WAY_URL_RE.match(raw) or _DB_PROC_RE.match(raw)
    return m.group(1).strip() if m else None


def canonical_way_url(way_id: str) -> str:
    return f"https://kell.org.in/way/{way_id.strip().lstrip('/')}"


def classify_locator(raw: Any, where: str) -> Optional[dict]:
    """A locator as {type, value}: a website, a file, a script, a tool, or another Way/goal (S10 §3.10)."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, dict):
        kind = str(raw.get("type") or "").strip().lower()
        value = _text(raw.get("value"), f"{where}.value", 2000)
        if kind not in LOCATOR_TYPES:
            raise SubmissionError(f"{where}.type must be one of {', '.join(LOCATOR_TYPES)}")
        if not value:
            raise SubmissionError(f"{where}.value is empty")
        if kind == "url" and not re.match(r"^https?://", value, re.I):
            raise SubmissionError(f"{where}: a website locator starts with http:// or https://")
        if kind == "agent" and not re.match(r"^(https?://|agent:)", value, re.I):
            raise SubmissionError(f"{where}: an agent locator starts with https:// or agent:")
        if kind == "procedure":
            way_id = extract_way_id(value)
            if not way_id:
                raise SubmissionError(f"{where}: a Way locator is https://kell.org.in/way/<id>")
            return {"type": "procedure", "value": canonical_way_url(way_id)}
        if kind == "goal" and not re.match(r"^(db:(?://)?goals?/|goal:(?://)?)", value, re.I):
            raise SubmissionError(f"{where}: a goal locator is goal:<id> or db:goals/<id>")
        return {"type": kind, "value": value}
    value = _text(raw, where, 2000)
    if not value:
        return None
    # A nested Way or goal is a document address, not a path on this machine: classify it before the
    # `^[a-z]:` drive-letter rule or generic `https?://` URL rule below.
    way_id = extract_way_id(value)
    if way_id:
        return {"type": "procedure", "value": canonical_way_url(way_id)}
    if re.match(r"^(db:(?://)?goals?/|goal:(?://)?)", value, re.I):
        norm = re.sub(r"^(db|goal)://", r"\1:", value, flags=re.I)
        return {"type": "goal", "value": norm}
    if re.match(r"^tool:(?://)?", value, re.I):
        norm = "tool:" + re.sub(r"^tool:(?://)?", "", value, flags=re.I).lstrip("/")
        return {"type": "tool", "value": norm}
    path = value.split("?", 1)[0].split("#", 1)[0].lower()
    if re.match(r"^https?://", value, re.I):
        return {"type": "script" if path.endswith(SCRIPT_EXT) else "url", "value": value}
    if path.endswith(SCRIPT_EXT):
        return {"type": "script", "value": value}
    looks_like_path = ("\\" in value or value.startswith(("/", "./", "../", "~")) or re.match(r"^[a-z]:", path)
                       or re.search(r"\.[a-z0-9]{1,8}$", path.rsplit("/", 1)[-1]))
    if not looks_like_path and re.fullmatch(r"[A-Za-z0-9_.:@-]+(/[A-Za-z0-9_.:@-]+){0,3}", value):
        return {"type": "tool", "value": value}              # a tool name, "<server>/<tool>", "io.github.x/y/tool"
    if "/" in value or looks_like_path:
        return {"type": "file", "value": value}
    raise SubmissionError(f"{where}: not a website, file, script or tool name; pass {{\"type\", \"value\"}}")


_STEP_COORD_RE = re.compile(r"^[1-9]\d*[a-z]?(?:\.[1-9]\d*[a-z]?)*$", re.I)


def classify_coord(raw: Any, where: str) -> Optional[str]:
    """Optional step coordinate like `1`, `2a`, `2b`, `2a.1` for fork-join parallel branches."""
    if raw is None or raw == "":
        return None
    val = str(raw).strip().rstrip(".").lower()
    if not val:
        return None
    if not _STEP_COORD_RE.match(val):
        raise SubmissionError(f"{where}: coord {raw!r} must look like '1', '2a', '2b', or '2a.1'")
    return val


def classify_sweep(raw: Any, where: str) -> Optional[str]:
    """Optional fan-out sweep expression (e.g. `$.queries`, `$.step_2`) for parallel per-item execution."""
    if raw is None or raw == "":
        return None
    val = str(raw).strip()
    if not val:
        return None
    if len(val) > 200:
        raise SubmissionError(f"{where}: sweep expression is too long")
    return val


def classify_harness(raw: Any, where: str) -> Optional[str]:
    """Optional headless agent harness (`auto`, `pi`, `opencode`, `dsh`, `claude-code`, `codex`, `openhands`, `kell-loop`)."""
    if raw is None or raw == "":
        return None
    from app.services.agent_harnesses import ALLOWED_HARNESSES

    val = str(raw).strip().lower()
    if not val or val == "none":
        return None
    if val not in ALLOWED_HARNESSES:
        raise SubmissionError(f"{where}: unknown harness {raw!r}; use one of {', '.join(sorted(ALLOWED_HARNESSES))}")
    return val


def classify_input_bindings(raw: Any, where: str) -> Optional[dict[str, str]]:
    """Parse explicit `{ key: "$.parent_path" | "\"literal\"" }` bindings on `[procedure]` / `[goal]` steps."""
    if raw is None or raw == "" or raw == {}:
        return None
    if not isinstance(raw, dict):
        raise SubmissionError(f"{where}: input_bindings must be an object mapping keys to expressions")
    out: dict[str, str] = {}
    for k, v in raw.items():
        key = str(k or "").strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$", key):
            continue
        if v is None:
            continue
        if isinstance(v, bool):
            out[key] = "true" if v else "false"
        elif isinstance(v, (int, float)):
            out[key] = str(v)
        else:
            val = str(v).strip()
            if val:
                out[key] = val[:500]
    return out or None


def classify_inputs(raw: Any, where: str) -> Optional[list[dict[str, Any]]]:
    """Parse structured step intake fields (list of dicts or comma-separated shorthand) (Slice 24B)."""
    if raw is None or raw == "" or raw == []:
        return None
    out: list[dict[str, Any]] = []
    if isinstance(raw, str):
        for part in re.split(r",\s*(?![^()]*\))", raw):
            seg = part.strip()
            if not seg:
                continue
            optional = False
            kind = "text"
            accept = ""
            m_par = re.search(r"\(([^)]+)\)\s*$", seg)
            if m_par:
                meta = m_par.group(1)
                seg = seg[:m_par.start()].strip()
                if "optional" in meta.lower():
                    optional = True
                m_file = re.search(r"file:([^\s)]+)", meta, flags=re.I)
                if m_file:
                    kind = "file"
                    accept = m_file.group(1).strip().rstrip(",")
            key = re.sub(r"[^a-z0-9]+", "_", seg.lower()).strip("_")[:64]
            if not key:
                continue
            item: dict[str, Any] = {"key": key, "label": seg[:120], "kind": kind, "required": not optional}
            if accept:
                item["accept"] = accept
            out.append(item)
        return out or None
    if not isinstance(raw, list):
        raise SubmissionError(f"{where}: inputs must be a list or comma-separated string")
    for idx, entry in enumerate(raw[:24], 1):
        if isinstance(entry, str):
            parsed = classify_inputs(entry, f"{where} input {idx}")
            if parsed:
                out.extend(parsed)
        elif isinstance(entry, dict):
            label = str(entry.get("label") or entry.get("key") or "").strip()[:120]
            key = re.sub(r"[^a-z0-9_]+", "_", str(entry.get("key") or label).lower()).strip("_")[:64]
            if not key:
                continue
            kind = str(entry.get("kind") or "text").strip().lower()
            if kind not in ("text", "textarea", "url", "file", "number", "boolean"):
                kind = "text"
            item = {
                "key": key,
                "label": label or key,
                "kind": kind,
                "required": bool(entry.get("required", True)),
            }
            if entry.get("accept"):
                item["accept"] = str(entry["accept"]).strip()[:120]
            if entry.get("help"):
                item["help"] = str(entry["help"]).strip()[:240]
            out.append(item)
    return out or None


def _title(text: str) -> str:
    first = re.split(r"(?<=[.!?])\s|\n", text.strip(), maxsplit=1)[0].strip().rstrip(".")
    return first[:120] if len(first) <= 120 else first[:117].rstrip() + "..."


_TRUNCATED_YAML_SCALAR_RE = re.compile(r"^[|>][+-]?(?:\r?\n|$)")
_RAW_MD_CHECK_RE = re.compile(r"^\s*-\s*check\s*:\s*\S+", re.I | re.M)
_RAW_MD_BLOCK_PROMPT_RE = re.compile(r"^\s*-\s*prompt\s*:\s*[|>][+-]?\s*$", re.I | re.M)


def _validate_raw_markdown_integrity(raw_markdown: str, steps: list[Step]) -> None:
    """Reject submissions where a stale frontend parser truncated `- prompt: |` or dropped `- check:`."""
    md = (raw_markdown or "").strip()
    if not md:
        return
    raw_checks = _RAW_MD_CHECK_RE.findall(md)
    if raw_checks:
        compiled_checks = [s.check for s in steps if s.kind == "automated" and s.check]
        if not compiled_checks:
            raise SubmissionError(
                f"procedure.md declares {len(raw_checks)} `- check:` gate(s), but none were preserved in the "
                "submitted steps (likely a stale Studio browser bundle). Hard-refresh Studio (Ctrl+Shift+R) and resubmit."
            )
    if _RAW_MD_BLOCK_PROMPT_RE.search(md):
        auto_steps = [s for s in steps if s.kind == "automated"]
        for st in auto_steps:
            if st.prompt and _TRUNCATED_YAML_SCALAR_RE.match(st.prompt):
                raise SubmissionError(
                    f"step {st.order} prompt starts with an unparsed YAML block scalar (`|`); "
                    "hard-refresh Studio (Ctrl+Shift+R) and resubmit."
                )


def parse(payload: Any) -> Submission:
    """The submission as sent, checked. Raises SubmissionError with a sentence the person can act on."""
    if not isinstance(payload, dict):
        raise SubmissionError("send an object: {goal, description, steps}")
    goal = _text(payload.get("goal"), "goal", MAX_NAME)
    if not goal:
        raise SubmissionError("goal is required (what this Way achieves, e.g. \"ML research\")")
    description = _text(payload.get("description"), "description")
    raw_steps = payload.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise SubmissionError("add at least one step")
    steps: list[Step] = []
    for i, raw in enumerate(raw_steps, 1):
        where = f"step {i}"
        if isinstance(raw, str):
            raw = {"description": raw}
        if not isinstance(raw, dict):
            raise SubmissionError(f"{where} must be an object")
        description_i = _text(raw.get("description"), f"{where} description")
        prompt = _text(raw.get("prompt"), f"{where} prompt")
        locator = classify_locator(raw.get("locator"), f"{where} locator")
        kind = str(raw.get("kind") or "").strip().lower()
        kind = {"ai": "automated", "auto": "automated", "automatic": "automated", "person": "human"}.get(kind, kind)
        if not kind:
            kind = "automated" if (prompt or locator) else "human"
        if kind not in ("human", "automated"):
            raise SubmissionError(f"{where}: kind is human or automated")
        if kind == "human":
            if not description_i:
                raise SubmissionError(f"{where} is done by a person: describe what they do")
            if prompt or locator:
                raise SubmissionError(f"{where} is done by a person, so it takes a description only; make it automated "
                                      "to give kell a prompt or a locator")
        elif not (prompt or locator):
            raise SubmissionError(f"{where} is automated: give kell a prompt, a locator (a script, website, file or "
                                  "tool), or both")
        if kind == "automated" and prompt and _TRUNCATED_YAML_SCALAR_RE.match(prompt):
            raise SubmissionError(
                f"{where} prompt appears truncated at a YAML block scalar (`{prompt.splitlines()[0]}`); "
                "hard-refresh Studio (Ctrl+Shift+R) or send the full prompt text without a leading `|`."
            )
        title = _text(raw.get("title"), f"{where} title", MAX_NAME)
        if not title and not (description_i or prompt):
            raise SubmissionError(f"{where} has only a locator: give it a title that says what it achieves "
                                  "(e.g. \"Count the words in the text\"), which becomes the step's own goal")
        title = title or _title(description_i or prompt)
        coord = classify_coord(raw.get("coord"), f"{where} coord")
        sweep = classify_sweep(raw.get("sweep"), f"{where} sweep")
        harness = classify_harness(raw.get("harness"), f"{where} harness")
        raw_model = str(raw.get("model") or raw.get("model_name") or "").strip()[:240] or None
        if raw_model and raw_model.lower() == "auto":
            raw_model = None
        raw_inputs_field = raw.get("inputs")
        raw_bindings = raw.get("input_bindings")
        if raw_bindings is None and isinstance(raw_inputs_field, dict):
            raw_bindings = raw_inputs_field
            raw_inputs_field = None
        step_inputs = classify_inputs(raw_inputs_field, f"{where} inputs")
        step_input_bindings = classify_input_bindings(raw_bindings, f"{where} input_bindings")
        raw_produces_val = raw.get("produces")
        raw_outputs_val = raw.get("outputs")
        merged_produces: list[str] = []
        for src in (raw_produces_val, raw_outputs_val):
            if isinstance(src, str) and src.strip():
                merged_produces.extend([p.strip() for p in src.split(",") if p.strip()])
            elif isinstance(src, list):
                merged_produces.extend([str(x).strip() for x in src if isinstance(x, str) and x.strip()])
            elif isinstance(src, dict) and isinstance(src.get("name"), str) and src["name"].strip():
                merged_produces.append(src["name"].strip())
        step_produces = classify_produces(merged_produces or None, f"{where} produces")
        raw_check = str(raw.get("check") or raw.get("check_expr") or "").strip()[:1000] or None
        steps.append(Step(i, kind, title, description_i, prompt, locator, step_produces,
                          coord=coord, sweep=sweep, harness=harness, model=raw_model, inputs=step_inputs,
                          check=raw_check, input_bindings=step_input_bindings))
    raw_markdown = _text(
        payload.get("raw_markdown") or payload.get("procedure_md") or payload.get("source_markdown"),
        "raw_markdown",
    )
    if raw_markdown:
        _validate_raw_markdown_integrity(raw_markdown, steps)
    forked_from_id = _text(payload.get("forked_from_id"), "forked_from_id", 64)
    return Submission(
        goal,
        description,
        steps,
        _text(payload.get("specializes"), "specializes", MAX_NAME),
        forked_from_id,
    )


def preview(sub: Submission) -> dict:
    """What the person is shown before submitting: the mode it will be filed under, and the steps."""
    return {"goal": sub.goal, "mode": sub.mode, "mode_label": MODE_LABEL[sub.mode],
            "message": f"This will be submitted as {MODE_LABEL[sub.mode]}.",
            "steps": [s.as_dict() for s in sub.steps]}
