"""
A Way running inside a Room, as a presentation a person steps through.

The flow a buyer sees (docs/blinkit/presentation_rooms.md):

    paid -> /chat?room=...   the room exists, the run has NOT started
         -> the main pane asks only for the inputs the run needs
         -> they press Start -> steps run one at a time, each showing its result
         -> if a step is wrong they edit it and restart from there, paying for the steps it re-runs
         -> at the end, Ways that claim to apply afterwards are offered

Three rules this module exists to keep:

1. **A room never starts a run by itself.** Preparing and starting are separate calls, because a person who lands on
   a paid page should read what is needed before anything spends money.
2. **A run's prompts are frozen at start.** `way_runs.plan` is the snapshot the executor follows; nothing here accepts
   a prompt edit mid-run. The only thing a person may change is a step's *inputs*, which is what a restart edits.
3. **A restart is charged for what it re-runs.** The price is split per step (`cost_estimate.per_step_prices`), so a
   restart from step 3 costs steps 3..N. The purchase is re-opened rather than a new one created — the buyer already
   paid for this output and is redoing part of it.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
from typing import Any, Mapping, Optional

import httpx

log = logging.getLogger(__name__)


class RoomRunError(ValueError):
    """A refusal a person can read, with the status it answers.

    `detail` carries a STRUCTURED body when the refusal is one a client can act on (the hard input
    cap names the measured size, the limit and the next tier). Flattening that to a string is how
    the pane lost the upgrade button: it received "this is 60 pages" and nothing to compare it to.
    """

    def __init__(self, message: str, status_code: int = 400,
                 detail: Optional[dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail


# A failed run may be continued this many times, and a step that DID produce may be re-run this many times
# (owner, 2026-12-08: "let the cap be 2 times, so once and once again"). Enforced here, never in the page.
MAX_CONTINUES = 2
MAX_STEP_RETRIES = 2


def _slug(goal: str) -> str:
    """The room title. `rooms.title` is a slug with a CHECK constraint, so the goal name cannot be one verbatim."""
    base = re.sub(r"[^a-z0-9]+", "-", (goal or "way").lower()).strip("-")[:56] or "way"
    return f"#{base}"


async def prepare(pool: Any, *, owner_sub: str, submission_id: str, new_room: bool = False) -> dict[str, Any]:
    """Create (or find) the room for a paid Way, and return what the presentation needs. Does NOT start the run.

    Idempotent per (owner, Way): pressing Run twice must not make two rooms or two charges. `new_room` is
    the one exception, for "duplicate this room and pay again": a spent Way can only run again in a new
    room, so that path asks for one explicitly.
    """
    row = await pool.fetchrow(
        """SELECT g.id::text AS id, g.goal_name, g.description, g.status, g.parent_procedure_id::text AS parent
           FROM goal_submissions g WHERE g.id::text = $1""", str(submission_id))
    if row is None:
        raise RoomRunError("no such Way", 404)
    if row["status"] not in ("approved", "ai_approved"):
        raise RoomRunError(f"this Way is {str(row['status']).replace('_', ' ')}; only an approved Way runs", 409)

    existing = None
    run = None
    if not new_room:
        existing = await pool.fetchrow(
            """SELECT id::text AS id, title, display_name FROM rooms
               WHERE owner_sub = $1 AND way_submission_id = $2::uuid AND deleted_at IS NULL
               ORDER BY created_at DESC LIMIT 1""",
            str(owner_sub), str(submission_id))
        if existing is not None:
            run = await _live_run(pool, str(existing["id"]))
            # Strict 1-run-per-room invariant: only reuse a completely empty room (no run started yet).
            # Any room that already has a run stays independent in the leftmost sidebar, and a new run
            # opens a brand-new room.
            if run is not None:
                existing = None
                run = None
    if existing is None:
        title = _slug(row.get("goal_name") or "")
        # The slug is unique per owner; each new run of the same Way gets a numeric suffix (#2, #3, ...).
        taken = {r["title"] for r in await pool.fetch(
            "SELECT title FROM rooms WHERE owner_sub = $1 AND deleted_at IS NULL", str(owner_sub))}
        candidate, n = title, 2
        while candidate in taken:
            candidate = f"{title}-{n}"
            n += 1
        base_name = str(row.get("goal_name") or candidate).strip()
        display_name = base_name
        from app.services import rooms as rooms_service
        from app.utils.ids import uuid7

        created = await rooms_service.create_room(pool, str(owner_sub), candidate, room_id=str(uuid7()))
        room_id = created["id"] if isinstance(created, dict) else created
        await pool.execute(
            "UPDATE rooms SET display_name = $2, way_submission_id = $3::uuid WHERE id = $1::uuid",
            str(room_id), display_name, str(submission_id))
        existing = {"id": str(room_id), "title": candidate, "display_name": display_name}
        run = None
    elif run is None:
        run = await _live_run(pool, str(existing["id"]))
    return {"room_id": str(existing["id"]), "title": existing["title"],
            "display_name": existing["display_name"] or existing["title"],
            "run": run}


async def _live_run(pool: Any, room_id: str) -> Optional[dict[str, Any]]:
    """The room's most recent run, with what the pane and `resume` need to act on it.

    Despite the name this deliberately returns a FINISHED run too: `readiness` needs to know a run exists and how
    it ended in order to say "done"/"failed", and `start` refuses a second run only when one is still in flight
    (it checks `status` itself). What a caller must not assume is that a non-None answer means "work happening".

    `waiting` is what names the paused step (a run stopped on a person is indistinguishable from a stuck one
    without it), and `owner_id` is what `resume` checks before letting anyone continue it.
    """
    row = await pool.fetchrow(
        """SELECT id::text AS id, status, next_step, owner_id, waiting,
                  COALESCE(NULLIF(error, ''), last_error, '') AS error,
                  step_records, retries, continues,
                  addition_seq, plan, outputs, step_inputs, room_key
           FROM way_runs WHERE room_id = $1::uuid ORDER BY started_at DESC LIMIT 1""", str(room_id))
    if row is None:
        return None
    # `waiting` and `owner_id` are absent from older fixtures (and from any caller that selected less); treat a
    # missing column as "not waiting", never as an error -- a run with no waiting state is an ordinary one.
    # `set(...)`: asyncpg's Record.keys() is a one-shot ITERATOR, not a view. Holding it and testing membership
    # repeatedly consumed it: `"waiting" in keys` walked past owner_id, so the next test said the column was absent
    # and every run read back as ownerless -- which `resume` then refused with "this run is not yours" (2026-12-08).
    keys = set(row.keys())

    def json_col(name: str, fallback: Any) -> Any:
        if name not in keys:
            return fallback
        value = row[name]
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                value = fallback
        return fallback if value is None else value

    waiting = json_col("waiting", None)
    return {"id": row["id"], "run_id": row["id"], "status": row["status"],
            "next_step": row["next_step"] if "next_step" in keys else None,
            "owner_id": row["owner_id"] if "owner_id" in keys else None,
            "waiting": waiting,
            # What each step actually did (db/243) and how many times each was re-run: readiness turns these into
            # "which step resumes" and "which steps a person may retry".
            "step_records": json_col("step_records", []) if "step_records" in keys else None,
            "retries": json_col("retries", {}),
            "continues": int(row["continues"] or 0) if "continues" in keys else 0,
            "addition_seq": int(row["addition_seq"] or 0) if "addition_seq" in keys else 0,
            "plan": json_col("plan", []),
            # What the run was started with, per step: readiness shows it for a step that has not produced yet, so a
            # step the environment stopped can be run again with the same answers.
            "step_inputs": json_col("step_inputs", {}),
            "outputs": json_col("outputs", []),
            # The run's one stored message: why it failed, or on a finished run whether the purchase was used
            # (way_runs._settle_purchase: "not used up, run it again" / "being refunded").
            "error": (row["error"] or None) if "error" in keys else None,
            "room_key": row["room_key"] if "room_key" in keys else None}


#: What an author may declare an input to be. Closed on purpose: the pane draws one control per kind, and an
#: unknown one would silently fall back to a text box while the author believed otherwise.
INPUT_KINDS = ("text", "file", "choice", "multi", "url", "repo", "number", "json")
MAX_CHOICES = 20
MAX_CHOICE_LEN = 80


#: Spellings older Ways (and hand-written declarations) use for the same kind. The authoring route stays
#: strict; only the READ side aliases, so what an old Way already stores keeps surfacing in the form.
KIND_ALIASES: dict[str, str] = {
    "string": "text", "str": "text", "markdown": "text", "textarea": "text", "longtext": "text",
    "upload": "file", "attachment": "file", "pdf": "file", "image": "file", "document": "file",
    "bool": "boolean", "checkbox": "boolean", "switch": "boolean",
    "int": "number", "float": "number", "integer": "number", "decimal": "number", "currency": "number",
    "array": "list", "list": "list", "tags": "list",
    "select": "choice", "dropdown": "choice", "radio": "choice",
    "multiselect": "multi", "multi_select": "multi", "multichoice": "multi",
    "repository": "repo", "git": "repo",
}


def _legacy_key(item: Mapping[str, Any], *, step: int, index: int) -> str:
    """A deterministic key for a declaration that never had one.

    It must be stable across reads (the form and `missing_required` have to agree on the name), so it
    is derived from the label or title and, when those are empty, the step and position.
    """
    raw = str(item.get("label") or item.get("title") or item.get("name") or "").strip()
    slug = re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_")[:40]
    return slug or f"input_{step}_{index}"


def normalize_declared_input(item: Mapping[str, Any], *, strict: bool = True,
                             step: int = 0, index: int = 0) -> dict[str, Any]:
    """One author-declared input, in the single shape the authoring route stores and the run hands the form.

    Only the fields a kind uses are kept. Raises ValueError on a declaration that cannot be drawn, so the
    authoring route can refuse it with a sentence instead of storing something the form must guess at.
    """
    key = str(item.get("key") or "").strip()
    if not key:
        if strict:
            raise ValueError("each input needs a key")
        key = _legacy_key(item, step=step, index=index)
    kind = str(item.get("kind") or "text").strip().lower()
    if kind not in INPUT_KINDS:
        if strict:
            raise ValueError(f"input kind must be one of {', '.join(INPUT_KINDS)}")
        # An older spelling, or something we have never seen: draw it as text rather than dropping the
        # input. Dropping it is how a required field disappeared from the form and the run started
        # without it (the exact failure this fallback exists to stop).
        kind = KIND_ALIASES.get(kind, "text")
    out: dict[str, Any] = {
        "key": key,
        "label": str(item.get("label") or key)[:120],
        "kind": kind,
        "required": bool(item.get("required", True)),
        "help": str(item.get("help") or "")[:300],
    }
    example = str(item.get("example") or "").strip()[:1000]
    if example:
        out["example"] = example
    if kind == "file":
        accept = str(item.get("accept") or "").strip()[:200]
        if accept:
            out["accept"] = accept
    if kind in ("choice", "multi"):
        choices = [str(c).strip()[:MAX_CHOICE_LEN] for c in (item.get("choices") or [])]
        choices = [c for c in choices if c][:MAX_CHOICES]
        if not choices:
            raise ValueError("a choice input needs at least one option")
        out["choices"] = choices
        if kind == "multi":
            out["multiple"] = True
    if kind == "number":
        # `step_by`, not `step`: every input already carries the step's own order as `step`, and a numeric
        # input's increment must not overwrite it.
        for field, out_key in (("min", "min"), ("max", "max"), ("step", "step_by")):
            value = item.get(field)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                out[out_key] = value
    return out


async def _resolve_child_submission_id(pool: Any, way_ref: str) -> Optional[str]:
    """Resolve a nested Way id (submission id or parent_procedure_id) to its submission_id."""
    if not way_ref or pool is None or not hasattr(pool, "fetchval"):
        return None
    try:
        val = await pool.fetchval(
            """SELECT id::text
                 FROM goal_submissions
                WHERE (id::text = $1 OR parent_procedure_id::text = $1)
                  AND status IN ('approved', 'ai_approved')
                  AND hidden_at IS NULL
                ORDER BY (id::text = $1) DESC, created_at DESC
                LIMIT 1""",
            str(way_ref).strip(),
        )
        return str(val) if val else None
    except Exception:  # noqa: BLE001 -- older test fakes
        return None


def _locator_way_id(raw_loc: Any) -> Optional[str]:
    """Return the nested Way id if a step locator points at another Kell Way, else None."""
    from app.submissions.intake import extract_way_id

    loc = raw_loc
    while isinstance(loc, str) and loc.strip().startswith("{"):
        try:
            loc = json.loads(loc)
        except ValueError:
            break
    if isinstance(loc, Mapping):
        val = str(loc.get("value") or "").strip()
        loc_type = str(loc.get("type") or "").strip().lower()
        way_id = extract_way_id(val)
        if way_id:
            return way_id
        if loc_type == "procedure" and val:
            return val
        return None
    if isinstance(loc, str):
        return extract_way_id(loc)
    return None


async def inputs_needed(
    pool: Any,
    *,
    submission_id: str,
    _visited: Optional[set[str]] = None,
    _depth: int = 0,
) -> list[dict[str, Any]]:
    """The inputs the buyer must supply before the run can start, flattened across steps, in step order.

    Read from each step's declared `inputs` (db/226) AND recursively from any nested `[procedure]`
    sub-Ways (S10 §3.10), deduplicated by input key so a parent that already declares the same field
    is not asked twice.
    """
    visited = set(_visited or ())
    sub_key = str(submission_id)
    if sub_key in visited or _depth > 4:
        return []
    visited.add(sub_key)

    rows = await pool.fetch(
        """SELECT step_order, title, kind, locator, inputs FROM goal_submission_steps
           WHERE submission_id = $1::uuid ORDER BY step_order""", sub_key)
    out: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    seen_automated = False
    for r in rows:
        order = int(r["step_order"])
        kind = str(r.get("kind") or "").strip().lower()
        raw_loc = r.get("locator")
        has_locator = bool(raw_loc)
        child_way_id = _locator_way_id(raw_loc) if has_locator else None
        # Nested sub-procedure step: pull in any declared inputs from the child Way that the parent
        # hasn't already asked for, so the Start Run form asks for them upfront.
        if child_way_id:
            seen_automated = True
            child_sub = await _resolve_child_submission_id(pool, child_way_id)
            if child_sub and child_sub not in visited:
                child_inputs = await inputs_needed(
                    pool, submission_id=child_sub, _visited=visited, _depth=_depth + 1
                )
                for ci in child_inputs:
                    ckey = str(ci.get("key") or "").strip()
                    if not ckey or ckey in seen_keys:
                        continue
                    seen_keys.add(ckey)
                    out.append({
                        "step": order,
                        "step_title": r["title"],
                        **{k: v for k, v in ci.items() if k not in ("step", "step_title")},
                    })
            continue
        # Only leading intake steps ask the buyer for values before the run starts:
        # - A mid-run `human` step (after an automated step) is an HITL checkpoint answered when the run pauses there.
        # - A downstream `automated` tool/script step (order > 1 with a locator) receives bindings from earlier steps.
        if kind == "human" and seen_automated:
            continue
        if kind == "automated":
            seen_automated = True
            if order > 1 and has_locator:
                continue
        declared = r["inputs"]
        while isinstance(declared, str):
            try:
                declared = json.loads(declared)
            except ValueError:
                declared = None
                break
        for position, item in enumerate(declared or []):
            if not isinstance(item, Mapping):
                continue
            # READ side: an old Way's declaration is reconciled here (missing key, legacy kind
            # spelling) instead of being skipped. A room must open, and every input the author
            # declared must still be asked for.
            try:
                clean = normalize_declared_input(item, strict=False, step=int(r["step_order"]),
                                                 index=position)
            except ValueError:
                clean = normalize_declared_input({"label": "input"}, strict=False,
                                                 step=int(r["step_order"]), index=position)
            ckey = str(clean.get("key") or "").strip()
            if ckey:
                seen_keys.add(ckey)
            out.append({"step": int(r["step_order"]), "step_title": r["title"], **clean})
    return out


async def _step_declared_inputs(pool: Any, *, submission_id: str, order: int) -> tuple[list[dict[str, Any]], str]:
    """Declared inputs and description for one step (used when a mid-run HITL checkpoint pauses)."""
    try:
        row = await pool.fetchrow(
            """SELECT title, description, inputs FROM goal_submission_steps
                WHERE submission_id = $1::uuid AND step_order = $2""",
            str(submission_id), int(order),
        )
    except Exception:  # noqa: BLE001 -- older test fakes may not stub this query
        return [], ""
    if not row:
        return [], ""
    declared = row["inputs"]
    while isinstance(declared, str):
        try:
            declared = json.loads(declared)
        except ValueError:
            declared = None
            break
    out: list[dict[str, Any]] = []
    for position, item in enumerate(declared or []):
        if not isinstance(item, Mapping):
            continue
        try:
            clean = normalize_declared_input(item, strict=False, step=int(order), index=position)
        except ValueError:
            clean = normalize_declared_input({"label": "input"}, strict=False, step=int(order), index=position)
        out.append({"step": int(order), "step_title": row.get("title") or f"Step {order}", **clean})
    return out, str(row.get("description") or "")


def missing_required(needed: list[dict[str, Any]], supplied: Mapping[str, Any]) -> list[str]:
    """Which required inputs have no value. Supplied values are keyed `f"{step}.{key}"` so two steps may share a key."""
    out = []
    for item in needed:
        if not item.get("required"):
            continue
        v = supplied.get(f"{item['step']}.{item['key']}")
        if v is None or (isinstance(v, str) and not v.strip()):
            out.append(f"{item['step']}.{item['key']}")
    return out


def inputs_for_step(supplied: Mapping[str, Any], step: int) -> dict[str, Any]:
    """This step's own answers, without the `"{step}."` prefix, so a step sees `topic`, not `2.topic`.

    A blank or whitespace-only answer is dropped: it is not an answer, and passing it on would tell a step that the
    person supplied something they left empty.

    A FILE answer stays a mapping (`{name, b64, sha256, size}`, what `resolve_supplied` froze at start). It used to be
    run through `str()` like everything else, which turned it into a Python repr string -- and every consumer below
    checks `isinstance(v, Mapping)` to decide "this is a file". So a file input pasted its own base64 into the prompt
    and wrote nothing to the workspace, while each unit test, handed a dict directly, stayed green. Only text is
    stringified now (owner, 2026-12-02).
    """
    prefix = f"{int(step)}."
    out: dict[str, Any] = {}
    for k, v in (supplied or {}).items():
        if not isinstance(k, str) or not k.startswith(prefix) or v is None or v == "":
            continue
        if isinstance(v, Mapping):
            # A resolved upload. Kept whole: its bytes are what reach the workspace, and its name is what the prompt
            # points at instead of the bytes themselves.
            if v.get("b64") or v.get("file_id"):
                out[k[len(prefix):]] = dict(v)
            continue
        text = str(v)
        if not text.strip():
            continue
        out[k[len(prefix):]] = text
    return out


def with_inputs(step: Mapping[str, Any], answers: Mapping[str, str]) -> dict[str, Any]:
    """A step's prompt with the person's answers appended, as the step's own context.

    The prompt itself is never rewritten — this is the runtime copy the executor calls with, not the stored step, so
    "prompts are frozen" still holds: what the Way *is* cannot change, but what the person *supplies* is part of
    running it.

    Answers are labelled as the person's own input, not as instructions from kell, so a step cannot be steered by
    text that happens to look like a directive.
    """
    out = dict(step)
    if not answers:
        return out
    # A file input's value is the resolved upload ({name, b64, size}). Its BYTES go into the workspace, not into the
    # prompt: dumping base64 at a model burns the context for nothing it can read. The person is told the file is there,
    # by name, which is what a step that opens it needs to know.
    lines = []
    # Whether this step can actually OPEN a file. A script or a prompt step runs in the sandbox with a working
    # directory, so a file input is written there and pointed at. A TOOL step runs through the MCP gateway on kell's
    # server, which never sees that directory -- telling it "the file is in the working directory" made a tool read a
    # file that was not there, so it is told what the person supplied instead of where to find it.
    can_open_files = not (isinstance(step.get("kind"), str) and step["kind"] == "tool")
    for k, v in answers.items():
        if isinstance(v, Mapping):
            # A resolved upload ({name, b64, size}). Its BYTES are written into the working directory; the prompt gets a
            # pointer, because base64 is unreadable to a model and would spend its whole context. A mapping that is not
            # an upload has no bytes to point at, so it is described by its own name rather than dumped.
            name = v.get("name") or k
            if v.get("b64") and can_open_files:
                lines.append(f"- {k}: the file {name} ({v.get('size', 0)} bytes), in the working directory")
            else:
                lines.append(f"- {k}: {name}")
        else:
            lines.append(f"- {k}: {v}")
    given = "\n".join(lines)
    base = str(out.get("prompt") or "")
    out["prompt"] = (base + "\n\nThe person running this step supplied:\n" + given).strip()
    return out


async def resolve_supplied(pool: Any, *, room_id: Optional[str], owner_id: str,
                           supplied: Mapping[str, Any]) -> dict[str, Any]:
    """Turn a file input's upload into the bytes the run will write, and leave text answers alone.

    Owner, 2026-12-01: "inputs like files and answers to questions that might be important to the procedure". A file
    answer arrives as `{"file_id": ..., "name": ...}` -- the room's upload, already stored and deduped by sha256. It is
    resolved HERE, at start, and frozen into `way_runs.step_inputs` as `{"name", "b64", "sha256"}` so:
      * the executor writes the real bytes into the workspace without needing a pool, a room, or a membership check
        (it runs inside the sandbox path, where none of those are in scope), and
      * a restart cannot see a different file from the one the person started with.
    The cost is that the bytes are copied into the run row. They are bounded by the room's own upload cap (25 MB by
    default) and there is one copy per run, which is the same trade the run's outputs already make for their text.
    """
    import base64
    import hashlib

    from app.services import room_files

    out: dict[str, Any] = {}
    for key, value in (supplied or {}).items():
        if not isinstance(value, Mapping) or not value.get("file_id"):
            out[key] = value
            continue
        if not room_id:
            # A run started outside a room (the API, `run_way`) has no upload to read. Say so plainly rather than
            # writing the string "{'file_id': ...}" into a file, which is what the old code would have done.
            raise RoomRunError("a file input can only be supplied in a room, where the file was uploaded", 400)
        meta, data = await room_files.fetch(pool, str(owner_id), str(room_id), str(value["file_id"]))
        out[key] = {"name": str(meta["name"]), "b64": base64.b64encode(data).decode("ascii"),
                    "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
    return out


def input_files(step: Mapping[str, Any], answers: Mapping[str, Any]) -> dict[str, bytes]:
    """The files this step should find on disk in the workspace, named as the author declared them.

    Three cases, in the order they used to be conflated:
      * a FILE input the person uploaded (`{"name", "b64"}` after `resolve_supplied`) -> those real bytes, under the
        uploaded name;
      * a TEXT input whose value names a filename (`report.pdf`) -> the person's text written under that name, so a
        script that expects to open it finds it. This is the old behaviour and it stays for text-only inputs, but it is
        no longer how a *file* input is answered;
      * anything with no usable name -> skipped rather than guessed at.
    """
    import base64

    declared = step.get("inputs")
    if isinstance(declared, str):
        try:
            declared = json.loads(declared)
        except ValueError:
            declared = None
    files: dict[str, bytes] = {}
    for item in declared or []:
        if not isinstance(item, Mapping):
            continue
        key = str(item.get("key") or "")
        value = answers.get(key)
        if value is None:
            continue
        # An uploaded file carries its own name and its own bytes.
        if isinstance(value, Mapping) and value.get("b64"):
            name = str(value.get("name") or item.get("file") or "")
            if name and re.match(r"^[A-Za-z0-9._-]{1,120}$", name):
                try:
                    files[name] = base64.b64decode(str(value["b64"]))
                except (ValueError, TypeError):
                    continue
            continue
        name = str(item.get("file") or item.get("name") or "")
        if name and re.match(r"^[A-Za-z0-9._-]{1,120}$", name):
            files[name] = str(value).encode("utf-8")
    return files


async def start(
    pool: Any, *, room_id: str, submission_id: str, supplied: Mapping[str, Any], owner_id: str,
) -> dict[str, Any]:
    """Begin the room's run with the person's inputs. This is the ONE place a run starts from a room.

    Separate from `prepare` on purpose: a person who lands on a paid page should read what the Way needs before
    anything spends their output, so creating the room never starts work.

    Refused when a required input is missing — a step that reads a blank produces a plausible document from nothing,
    which is the failure mode this whole flow exists to prevent. The supplied values are frozen into
    `way_runs.step_inputs` at start, so a run cannot silently change its inputs later; only a restart can, and that is
    charged for the steps it re-runs.
    """
    room = await pool.fetchrow(
        "SELECT id::text AS id, way_submission_id::text AS way FROM rooms WHERE id = $1::uuid AND deleted_at IS NULL",
        str(room_id))
    if room is None or room["way"] != str(submission_id):
        raise RoomRunError("this room is not for that Way", 404)
    # Only work in flight blocks a start. `_live_run` also returns a FINISHED run (readiness needs that), so testing
    # it for None refused every second purchase: the person bought another output, came back to the one room this
    # (owner, Way) is allowed, and was told "already running" by a run that ended hours ago (proven 2026-11-24 --
    # the licence gate allowed the run while this check refused it). `verified`/`rolled_back` are the Rust
    # kernel's terminal statuses, not live work (S08 A3A.2).
    in_flight = await _live_run(pool, str(room_id))
    if in_flight is not None and in_flight["status"] not in (
            "done", "failed", "cancelled", "verified", "rolled_back"):
        raise RoomRunError("this Way is already running in this room", 409)

    needed = await inputs_needed(pool, submission_id=str(submission_id))
    # A file input is answered with the room's own upload (`{file_id, name}`); resolve it to bytes now, before anything
    # is charged, so a file that cannot be read refuses the start instead of failing halfway through the run.
    supplied = await resolve_supplied(pool, room_id=str(room_id), owner_id=str(owner_id or ""), supplied=supplied)
    missing = missing_required(needed, supplied)
    if missing:
        raise RoomRunError(f"these inputs are needed first: {', '.join(missing)}", 400)
    # A retried Start (the same request arriving twice) makes a new run only once: the run this room just made FROM
    # these answers is returned instead, identified by a digest of them, so the step that never ran is tried without
    # the person's inputs being handed over a second time (owner, 2026-12-08).
    digest = _inputs_digest(needed, supplied)
    recent = await _same_inputs_run(pool, room_id=str(room_id), digest=digest)
    if recent is not None:
        return recent

    # Answer the licence question here, in the room's own words, BEFORE `way_runs.start` reaches its gate. The gate
    # raises ProcedureAlreadyUsed, which is not a RoomRunError, so the route would let it through as a 500 and the
    # pane would show nothing actionable. Checking first means a spent purchase reads as the plain sentence below.
    purchase, price = await _purchase_standing(pool, room_id=str(room_id), submission_id=str(submission_id),
                                               owner_id=None if owner_id is None else str(owner_id))
    if price and purchase == "used":
        raise RoomRunError(
            "this output was already produced and this Way is paid per output; buy another output from the Way's "
            "page to run it again", 402)
    if price and purchase == "nobody":
        raise RoomRunError("sign in to run this Way: it is paid per output", 401)
    if price and purchase != "paid":
        raise RoomRunError("this Way is paid per output and there is no unbought output for you; "
                           "buy one from the Way's page", 402)

    from app.execution import way_runs

    row = await pool.fetchrow(
        "SELECT parent_procedure_id::text AS parent FROM goal_submissions WHERE id = $1::uuid", str(submission_id))
    if row is None or not row["parent"]:
        raise RoomRunError("this Way has no procedure version to run", 409)

    # The hard input cap, before anything spends (docs/blinkit/slice05spec.md 3.8 / Slice 33 P0-1):
    # a Rs 50 run must never ingest a 500-page PDF. `enforce` measures files, words, items and media and fails closed.
    from app.services import way_tiers

    summary = "\n".join(f"{v}" for k, v in sorted(dict(supplied).items()) if isinstance(v, str) and v.strip())
    try:
        quote = await way_tiers.enforce(pool, row["parent"], task=summary, step_inputs=dict(supplied))
    except way_tiers.InputExceedsTier as exc:
        raise RoomRunError(str(exc), 422, detail=exc.as_json()) from exc

    if _use_kernel():
        return await _start_on_kernel(
            pool, room_id=str(room_id), submission_id=str(submission_id), parent=str(row["parent"]),
            supplied=supplied, owner_id=str(owner_id), summary=summary,
            paid=bool(price and purchase == "paid"))

    # `way_runs.start` runs the licence gate and binds the purchase itself (one purchase, one run), so this path does
    # not repeat either — doing it twice would bind a purchase twice and fail the second time.
    # One purchase, one room (docs/blinkit/slice05spec.md 3.2). The purchase is the idempotency key:
    # a retried Start finds the room the first one made and answers with it instead of making another
    # room that would hold a lease and, in headless mode, a budget.
    from app.services import procedure_billing as pb

    purchase_id = None
    if price and purchase == "paid":
        try:
            purchase_id = await pb.paid_purchase_id(pool, procedure_row_id=row["parent"],
                                                   buyer_user_id=str(owner_id or "") or None)
        except Exception:  # noqa: BLE001 -- before 255 the column is absent: behave as before
            purchase_id = None

    def _answered(existing: str) -> dict[str, Any]:
        return {"room_id": str(room_id), "run_id": existing, "state": "running",
                "run": {"run_id": existing, "status": "running"}, "inputs": needed}

    async def _create() -> dict[str, Any]:
        # The room and the person's answers go in with the run, so every step (the first included)
        # reads them. `cost_cap` is the tier's own ceiling: a runaway loop trips it before it can
        # exceed the margin.
        made = await way_runs.start(pool, row["parent"], owner_id=str(owner_id), input=summary, mode="headless",
                                    room_id=str(room_id), step_inputs=dict(supplied),
                                    cost_cap=(quote or {}).get("cap_rupees"))
        return made

    if purchase_id:
        existing = await pb.room_for_purchase(pool, purchase_id)
        if existing:
            return _answered(existing)
        async with pb.purchase_lock(pool, purchase_id):
            existing = await pb.room_for_purchase(pool, purchase_id)
            if existing:
                return _answered(existing)
            run = await _create()
            new_id = str(run.get("run_id") or run.get("id") or "")
            if new_id and not await pb.claim_room_for_purchase(pool, purchase_id, new_id):
                winner = await pb.room_for_purchase(pool, purchase_id)
                if winner:
                    return _answered(winner)
    else:
        run = await _create()
    run_id = str(run.get("run_id") or run.get("id") or "")
    # Remember the answers, so the same Start arriving again is answered with THIS run (see _same_inputs_run).
    try:
        await pool.execute("UPDATE way_runs SET input_digest = $2 WHERE id = $1::uuid", run_id, digest)
    except Exception:  # noqa: BLE001 -- before db/246 is applied: every Start makes its own run, as before
        log.warning("run %s: could not record its input digest", run_id, exc_info=True)
    return {"room_id": str(room_id), "run_id": run_id,
            "state": "running" if run_id else "failed", "run": {"run_id": run_id, "status": "running"},
            "inputs": needed}


def _use_kernel() -> bool:
    """htn-kernel is the sole standalone executor — legacy Python fallback is permanently disabled."""
    return True


def _select_pdf_vision_pages(data: bytes, *, max_pages: int = 8) -> list[int]:
    """Slice 33 P0-1: Per-page selective PDF routing — only rasterize pages that actually need
    vision (sparse text < 80 chars/page or embedded images/charts), skipping clean text-only pages."""
    if not data or data[:5] != b"%PDF-":
        return []
    try:
        import io
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        selected: list[int] = []
        for idx, page in enumerate(reader.pages):
            txt = (page.extract_text() or "").strip()
            has_img = False
            try:
                has_img = len(getattr(page, "images", ()) or ()) > 0
            except Exception:  # noqa: BLE001
                has_img = False
            if len(txt) < 80 or has_img:
                selected.append(idx)
                if len(selected) >= max_pages:
                    break
        return selected
    except Exception:  # noqa: BLE001
        return list(range(max(1, int(max_pages))))


def _render_pdf_pages_as_png(
    data: bytes, *, max_pages: int = 8, dpi: int = 120, page_indices: Optional[list[int]] = None,
) -> list[bytes]:
    """Rasterize selected pages of a PDF to PNG bytes for multimodal vision models (Slice 33 P0-1).

    Uses `pypdfium2` (installed transitively via `pdfplumber`) with a Pillow PNG encoder.
    Returns an empty list on any error so plain-text / non-PDF flows are never broken.
    """
    if not data or data[:5] != b"%PDF-":
        return []
    pages_png: list[bytes] = []
    try:
        import io
        import pypdfium2 as pdfium  # type: ignore[import-untyped]

        doc = pdfium.PdfDocument(data)
        try:
            scale = max(1.0, float(dpi) / 72.0)
            indices = (
                [i for i in page_indices if 0 <= i < len(doc)][:max_pages]
                if page_indices is not None
                else list(range(min(len(doc), max(1, int(max_pages)))))
            )
            for idx in indices:
                page = doc[idx]
                try:
                    bitmap = page.render(scale=scale)
                    pil_img = bitmap.to_pil()
                    buf = io.BytesIO()
                    pil_img.save(buf, format="PNG", optimize=True)
                    pages_png.append(buf.getvalue())
                finally:
                    page.close()
        finally:
            doc.close()
        return pages_png
    except Exception:  # noqa: BLE001
        log.debug("pypdfium2 PDF rasterization unavailable; trying pdfplumber fallback", exc_info=True)
    try:
        import io
        import pdfplumber  # type: ignore[import-untyped]

        with pdfplumber.open(io.BytesIO(data)) as pdf:
            indices = (
                [i for i in page_indices if 0 <= i < len(pdf.pages)][:max_pages]
                if page_indices is not None
                else list(range(min(len(pdf.pages), max(1, int(max_pages)))))
            )
            for idx in indices:
                img = pdf.pages[idx].to_image(resolution=dpi).original
                buf = io.BytesIO()
                img.save(buf, format="PNG", optimize=True)
                pages_png.append(buf.getvalue())
        return pages_png
    except Exception:  # noqa: BLE001
        log.warning("PDF page rasterization failed; falling back to text-only extraction", exc_info=True)
        return []


def _extract_file_text(name: str, data: bytes, *, limit: int = 24_000) -> str:
    """Readable text from an uploaded document (PDF, Markdown, LaTeX, plain text) for kernel model steps."""
    if not data:
        return ""
    lower = (name or "").lower()
    if lower.endswith(".pdf") or data[:5] == b"%PDF-":
        try:
            import io
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(data))
            parts: list[str] = []
            total = 0
            for page in reader.pages:
                txt = (page.extract_text() or "").strip()
                if txt:
                    parts.append(txt)
                    total += len(txt)
                    if total >= limit:
                        break
            text = "\n\n".join(parts)
            return text[:limit] if text else f"[PDF attachment: {name} ({len(data)} bytes, no extractable text)]"
        except Exception:  # noqa: BLE001
            return f"[PDF attachment: {name} ({len(data)} bytes)]"
    if b"\x00" not in data[:4096]:
        try:
            return data.decode("utf-8", errors="replace")[:limit]
        except Exception:  # noqa: BLE001
            pass
    return f"[binary attachment: {name} ({len(data)} bytes)]"


def _needs_pdf_vision_fallback(name: str, data: bytes, extracted: str) -> bool:
    """True when a PDF has little or no embedded text layer (scanned / handwritten / image-only PDF)."""
    lower = (name or "").lower()
    if not (lower.endswith(".pdf") or data[:5] == b"%PDF-"):
        return False
    stripped = (extracted or "").strip()
    if not stripped or stripped.startswith("[PDF attachment:"):
        return True
    try:
        import io
        from pypdf import PdfReader

        num_pages = max(1, len(PdfReader(io.BytesIO(data)).pages))
    except Exception:  # noqa: BLE001
        num_pages = 1
    return (len(stripped) / num_pages) < 40.0


_GDRIVE_FILE_RE = re.compile(
    r"^https?://drive\.google\.com/(?:(?:u/\d+/)?file/(?:u/\d+/)?d/([A-Za-z0-9_-]{10,})|(?:u/\d+/)?(?:open|uc)\?[^#]*\bid=([A-Za-z0-9_-]{10,}))",
    re.I,
)
_GITHUB_BLOB_RE = re.compile(r"^https?://github\.com/([^/]+)/([^/]+)/blob/(.+)$", re.I)
_GITHUB_REPO_ENTRY_RE = re.compile(r"^https?://github\.com/([^/]+)/([^/@#]+)@([^#]+)#(.+)$", re.I)
_GITLAB_BLOB_RE = re.compile(r"^https?://gitlab\.com/(.+?)/-/blob/(.+)$", re.I)
_SCRIPT_EXTS = (".py", ".sh", ".bash", ".js", ".mjs")


def _resolve_raw_script_url(url: str) -> str:
    """Normalize hosted script links (Google Drive, GitHub blob, GitHub repo@ref#entry, GitLab blob) to raw URLs."""
    u = str(url or "").strip()
    m = _GDRIVE_FILE_RE.match(u)
    if m:
        fid = m.group(1) or m.group(2)
        return f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t"
    m = _GITHUB_REPO_ENTRY_RE.match(u)
    if m:
        return f"https://raw.githubusercontent.com/{m.group(1)}/{m.group(2)}/{m.group(3)}/{m.group(4).lstrip('/')}"
    m = _GITHUB_BLOB_RE.match(u)
    if m:
        return f"https://raw.githubusercontent.com/{m.group(1)}/{m.group(2)}/{m.group(3)}"
    m = _GITLAB_BLOB_RE.match(u)
    if m:
        return f"https://gitlab.com/{m.group(1)}/-/raw/{m.group(2)}"
    return u


def _is_hosted_script(loc_type: str, loc_val: str, prompt: str, title: str) -> bool:
    """True when a step's locator points to an executable hosted script rather than a web page to read."""
    u = str(loc_val or "").strip()
    if not u.lower().startswith("https://"):
        return False
    if loc_type == "script":
        return True
    path = u.split("?", 1)[0].split("#", 1)[0].lower()
    if path.endswith(_SCRIPT_EXTS) or _GITHUB_REPO_ENTRY_RE.match(u):
        return True
    if _GDRIVE_FILE_RE.match(u) or "drive.usercontent.google.com/download" in u.lower():
        text = f"{title} {prompt}".lower()
        if any(tok in text for tok in (".py", "python", "script", "stdin", "--input", "execute ", "compile_and_verify")):
            return True
    return False


async def _kernel_document(pool: Any, *, submission_id: str, parent: str) -> str:
    """The canonical `.procedure.md` a Way runs: its published body, else its approved steps."""
    body = await pool.fetchval("SELECT body_md FROM procedures WHERE id = $1::uuid", str(parent))
    if body and str(body).strip():
        return str(body)
    goal = await pool.fetchrow(
        "SELECT goal_name FROM goal_submissions WHERE id = $1::uuid", str(submission_id))
    try:
        steps = await pool.fetch(
            """SELECT step_order, step_coord, sweep, model_name, harness, check_expr, input_bindings,
                      kind, title, description, prompt, locator, inputs, produces
                 FROM goal_submission_steps
                WHERE submission_id = $1::uuid ORDER BY step_order""", str(submission_id))
    except Exception:  # noqa: BLE001 -- fallback before migration 285 / 284 / 275
        try:
            steps = await pool.fetch(
                """SELECT step_order, step_coord, sweep, model_name, harness, check_expr,
                          kind, title, description, prompt, locator, inputs, produces
                     FROM goal_submission_steps
                    WHERE submission_id = $1::uuid ORDER BY step_order""", str(submission_id))
        except Exception:  # noqa: BLE001
            try:
                steps = await pool.fetch(
                    """SELECT step_order, step_coord, sweep, model_name, harness,
                              kind, title, description, prompt, locator, inputs, produces
                         FROM goal_submission_steps
                        WHERE submission_id = $1::uuid ORDER BY step_order""", str(submission_id))
            except Exception:  # noqa: BLE001
                steps = await pool.fetch(
                    """SELECT step_order, step_coord, sweep, kind, title, description, prompt, locator, inputs, produces
                         FROM goal_submission_steps
                        WHERE submission_id = $1::uuid ORDER BY step_order""", str(submission_id))
    model_url = (os.environ.get("HTN_MODEL_ENDPOINT")
                 or "https://mcp.kell.org.in/v1/chat/completions").strip()
    step_lines: list[str] = []
    total_step_budget = 0
    # Track declared buyer inputs (key, is_file, required) and prior step outputs (stage, output_key) so
    # downstream model steps receive the actual document text and user answers rather than running blind,
    # while sibling parallel branches (e.g. `2a`, `2b`) do NOT try to read each other's unfinished outputs.
    buyer_inputs: list[tuple[str, bool, bool]] = []
    prior_outputs: list[tuple[int, str, str, str]] = []
    declared_outputs: list[tuple[int, str, str]] = []

    def _path(key: str, required: bool) -> str:
        """The kernel expression for one declared input.

        `$.seed_doc?` is the optional spelling (S10 §3.9): a field the buyer may skip evaluates to
        null instead of crashing the run with `no such path`. A required input keeps the bare
        `$.key`, so a typo still fails loudly.
        """
        return f"$.{key}" if required else f"$.{key}?"

    def _stage_of(coord_str: str, fallback: int) -> int:
        m = re.match(r"^(\d+)", coord_str)
        return int(m.group(1)) if m else fallback

    for step in steps or []:
        order = int(step["step_order"])
        raw_coord = str(step.get("step_coord") or "").strip().rstrip(".").lower() if "step_coord" in step else ""
        coord = raw_coord or str(order)
        coord_slug = coord.replace(".", "_")
        stage = _stage_of(coord, order)
        raw_sweep = str(step.get("sweep") or "").strip() if "sweep" in step else ""
        sweep_expr = (raw_sweep if raw_sweep.startswith("$") else f"$.{raw_sweep}") if raw_sweep else ""
        def _is_visible_prior(p_stage: int, p_coord: str) -> bool:
            if p_stage < stage:
                return True
            if p_stage == stage and p_coord != coord:
                # Same branch chain (e.g. `2a` -> `2a.1` -> `2a.2`) runs sequentially, so later
                # steps in that branch can read earlier steps; sibling branches (`2a` vs `2b`) cannot.
                return p_coord.split(".")[0] == coord.split(".")[0]
            return False

        visible_prior = [(out_key, out_label) for st, pc, out_key, out_label in prior_outputs if _is_visible_prior(st, pc)]
        visible_declared = [
            dk for st, pc, dk in declared_outputs
            if dk and _is_visible_prior(st, pc)
        ]
        title = (step.get("title") or "Step").replace("[", "(").replace("]", ")")
        kind = str(step.get("kind") or "prompt").lower()
        # Extract ALL declared output identifiers from `produces` (supports comma-separated `- outputs: a, b, c`
        # or JSON arrays) so multi-output steps bind every named field on the blackboard alongside `step_{coord_slug}`.
        declared_out_keys: list[str] = []
        raw_produces = step.get("produces") if "produces" in step else None
        raw_cands: list[str] = []
        if isinstance(raw_produces, str) and raw_produces.strip():
            cand = raw_produces.strip()
            if cand.startswith("["):
                try:
                    arr = json.loads(cand)
                    if isinstance(arr, list):
                        raw_cands = [str(x).strip() for x in arr if x]
                except ValueError:
                    raw_cands = []
            else:
                raw_cands = [p.strip() for p in cand.split(",") if p.strip()]
        elif isinstance(raw_produces, (list, tuple)):
            raw_cands = [str(x).strip() for x in raw_produces if x]
        for cand in raw_cands:
            slug = re.sub(r"[^A-Za-z0-9_]+", "_", cand).strip("_")
            if re.match(r"^[A-Za-z][A-Za-z0-9_]{0,63}$", slug) and not slug.startswith("step_") and slug not in declared_out_keys:
                declared_out_keys.append(slug)
        declared_out_key = declared_out_keys[0] if declared_out_keys else ""

        def _out_clause(src_expr: str, *, is_script: bool = False) -> str:
            bindings: list[str] = [f"step_{coord_slug}: {src_expr}"]
            if is_script:
                bindings.append(f"step_{coord_slug}_artifacts: $.artifacts?")
                for dk in declared_out_keys:
                    if len(declared_out_keys) == 1 and not dk.endswith(("_pdf", "_png", "_jpg", "_html", "_csv")):
                        bindings.append(f"{dk}: {src_expr}")
                    else:
                        bindings.append(f"{dk}: $.{dk}?")
            elif len(declared_out_keys) == 1:
                bindings.append(f"{declared_out_keys[0]}: {src_expr}")
            else:
                for dk in declared_out_keys:
                    bindings.append(f"{dk}: $.{dk}?")
            return "{ " + ", ".join(bindings) + " }"
        loc = step.get("locator")
        if isinstance(loc, str) and loc.strip().startswith("{"):
            try:
                loc = json.loads(loc)
            except ValueError:
                pass
        loc_type = str(loc.get("type") or "").strip().lower() if isinstance(loc, Mapping) else ""
        loc_val = str(loc.get("value") if isinstance(loc, Mapping) else (loc or "")).strip()
        raw_inputs = step.get("inputs")
        if isinstance(raw_inputs, str):
            try:
                raw_inputs = json.loads(raw_inputs)
            except ValueError:
                raw_inputs = []
        if isinstance(raw_inputs, str):
            try:
                raw_inputs = json.loads(raw_inputs)
            except ValueError:
                raw_inputs = []
        parsed_inputs = [
            (
                str(it.get("key") or "").strip(),
                str(it.get("kind") or "text").lower() == "file",
                bool(it.get("required", True)),
            )
            for it in (raw_inputs or [])
            if isinstance(it, Mapping) and str(it.get("key") or "").strip()
        ]
        input_keys = [k for k, _f, _r in parsed_inputs]

        raw_harness = str(step.get("harness") or "").strip().lower() if "harness" in step else ""
        has_harness = bool(raw_harness and raw_harness != "none")
        raw_check = str(step.get("check_expr") or step.get("check") or "").strip() if ("check_expr" in step or "check" in step) else ""

        is_tool_step = bool(loc_val) and (
            kind == "tool"
            or loc_type == "tool"
            or loc_val.lower().startswith(("tool://", "tool:"))
        )
        # Never downgrade an explicitly harnessed step (e.g. `[model][auto][pi]` with a hosted
        # script `- locator:`) to a bare `[python]` step: the Pi agent needs to invoke the script
        # with CLI flags and perform bounded repair loops.
        is_script_step = (not is_tool_step) and (not has_harness) and _is_hosted_script(
            loc_type, loc_val, str(step.get("prompt") or ""), title
        )
        # A nested Way/goal (S10 §3.10): the step runs another document in a child room, so the kernel
        # needs an explicit `[procedure]` / `[goal]` executor. Nested Ways compile to their canonical
        # HTTPS URL (`https://kell.org.in/way/<id>`), which `kell-kernel` resolves over its authenticated
        # internal bridge without ever exposing paid prompts publicly.
        from app.submissions.intake import canonical_way_url, extract_way_id

        way_ref_id = extract_way_id(loc_val) if loc_val else None
        is_procedure_step = bool(loc_val) and (loc_type == "procedure" or way_ref_id is not None)
        is_goal_step = bool(loc_val) and (
            loc_type == "goal"
            or loc_val.lower().startswith(("db:goals/", "db:goal/", "db://goals/", "db://goal/", "goal://", "goal:"))
        )
        if kind == "human":
            step_lines.append(f"{coord}. [{title}][human][human:self]")
            step_lines.append("   - assignee: buyer")
            if input_keys:
                kv = ", ".join(f"{k}: {_path(k, req)}" for k, _f, req in parsed_inputs)
                step_lines.append(f"   - inputs: {{ {kv} }}")
                step_lines.append(f"   - outputs: {{ {kv} }}")
                for k, is_file, req in parsed_inputs:
                    if not any(existing == k for existing, _f, _r in buyer_inputs):
                        # Only Step 1's initial file uploads get `*_text` extracted into `initial_fields`;
                        # mid-run human checkpoints write their declared output key directly on callback.
                        buyer_inputs.append((k, is_file and order == 1, req))
            else:
                step_lines.append(f"   - outputs: {{ step_{coord_slug}: $.text }}")
                prior_outputs.append((stage, coord, f"step_{coord_slug}", title))
        elif is_procedure_step or is_goal_step:
            executor = "procedure" if is_procedure_step else "goal"
            if is_procedure_step:
                target = canonical_way_url(way_ref_id or loc_val)
            else:
                target = loc_val
                if target.lower().startswith("db://"):
                    target = "db:" + target[len("db://"):]
                elif target.lower().startswith("goal://"):
                    target = "goal:" + target[len("goal://"):]
                elif not target.lower().startswith(("db:", "goal:")):
                    target = f"db:goals/{target.lstrip('/')}"
            step_lines.append(f"{coord}. [{title}][{executor}][{target}]")
            step_lines.append("   - trust: PinnedDomain")
            step_lines.append("   - max_cost_inr: 50")
            total_step_budget += 50
            # Explicit `- inputs: { child_key: $.parent_path, key2: "literal" }` bindings take
            # precedence on `[procedure]` / `[goal]` steps. Otherwise auto-forward the parent's
            # own inputs + visible prior outputs, and make any unmapped child inputs optional
            # (`$.key?`) so the kernel never crashes with `no such path` on absent parent keys.
            raw_bindings = step.get("input_bindings") if "input_bindings" in step else None
            for _ in range(2):
                if isinstance(raw_bindings, str) and raw_bindings.strip():
                    try:
                        raw_bindings = json.loads(raw_bindings)
                    except ValueError:
                        raw_bindings = None
                        break
                else:
                    break

            def _yaml_binding_expr(val: Any) -> str:
                s = str(val or "").strip()
                if not s:
                    return '""'
                if s.startswith("$") or s in ("true", "false", "null") or re.match(r"^-?\d+(?:\.\d+)?$", s):
                    return s
                # Preserve string literals for `htn-core`'s `projection::eval`: YAML strips one
                # layer of quotes, so `"\"test\""` hands `projection::eval` the quoted literal `"test"`.
                if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
                    return json.dumps(s)
                return json.dumps(json.dumps(s))

            forwarded: dict[str, str] = {}
            if isinstance(raw_bindings, Mapping) and len(raw_bindings) > 0:
                for bk, bv in raw_bindings.items():
                    k_clean = str(bk or "").strip()
                    if k_clean and bv is not None and str(bv).strip():
                        forwarded[k_clean] = _yaml_binding_expr(bv)
            else:
                for k, is_file, req in buyer_inputs:
                    var = f"{k}_text" if is_file else k
                    forwarded[var] = _path(var, req)
                for out_key, _out_label in visible_prior:
                    forwarded[out_key] = f"$.{out_key}"
                if is_procedure_step and (way_ref_id or loc_val):
                    child_sub = await _resolve_child_submission_id(pool, way_ref_id or loc_val)
                    if child_sub and child_sub != str(submission_id):
                        child_inputs = await inputs_needed(pool, submission_id=child_sub)
                        for ci in child_inputs:
                            ck = str(ci.get("key") or "").strip()
                            if not ck:
                                continue
                            var = f"{ck}_text" if str(ci.get("kind") or "").lower() == "file" else ck
                            if var not in forwarded:
                                # Safety guard: this child key is NOT declared on the parent's Step 1,
                                # so never emit a required `$.var` that would crash with `no such path`.
                                forwarded[var] = f"$.{var}?"
            if forwarded:
                kv = ", ".join(f"{k}: {v}" for k, v in forwarded.items())
                step_lines.append(f"   - inputs: {{ {kv} }}")
            # `$` is the child's whole output object (its settled outputs, else its fields). Naming a
            # single key like `$.body` would write null for a child that never had one.
            step_lines.append(f"   - outputs: {{ step_{coord_slug}: $ }}")
            if raw_check:
                step_lines.append(f"   - assert: {json.dumps(raw_check)}")
            prior_outputs.append((stage, coord, f"step_{coord_slug}", title))
        elif is_tool_step:
            if loc_val.lower().startswith("tool://"):
                tool_url = "tool:" + loc_val[len("tool://"):].lstrip("/")
            elif loc_val.lower().startswith("tool:"):
                tool_url = "tool:" + loc_val[len("tool:"):].lstrip("/")
            else:
                tool_url = f"tool:{loc_val.lstrip('/')}"
            if "/" not in tool_url[len("tool:"):]:
                tool_url = f"{tool_url}/run"
            step_lines.append(f"{coord}. [{title}]({tool_url})")
            step_lines.append("   - trust: PinnedDomain")
            step_lines.append("   - max_cost_inr: 5")
            total_step_budget += 5
            if sweep_expr:
                step_lines.append(f"   - sweep: {sweep_expr}")
            tool_inputs: dict[str, str] = {}
            for k, is_file, req in buyer_inputs:
                var = f"{k}_text" if is_file else k
                tool_inputs[var] = _path(var, req)
            for out_key, _out_label in (visible_prior[-4:] if len(visible_prior) > 4 else visible_prior):
                tool_inputs[out_key] = f"$.{out_key}"
            if tool_inputs:
                kv = ", ".join(f"{k}: {v}" for k, v in tool_inputs.items())
                step_lines.append(f"   - inputs: {{ {kv} }}")
            step_lines.append(f"   - outputs: {_out_clause('$.body')}")
            prior_outputs.append((stage, coord, f"step_{coord_slug}", f"{title} / {declared_out_key}" if declared_out_key else title))
            for dk in declared_out_keys:
                declared_outputs.append((stage, coord, dk))
        elif is_script_step:
            script_url = _resolve_raw_script_url(loc_val)
            step_lines.append(f"{coord}. [{title}][python][{script_url}]")
            step_lines.append("   - trust: PinnedDomain")
            step_lines.append("   - max_cost_inr: 10")
            total_step_budget += 10
            if sweep_expr:
                step_lines.append(f"   - sweep: {sweep_expr}")
            script_inputs: dict[str, str] = {}
            for k, is_file, req in buyer_inputs:
                var = f"{k}_text" if is_file else k
                script_inputs[var] = _path(var, req)
            for out_key, _out_label in visible_prior:
                script_inputs[out_key] = f"$.{out_key}"
            for dk in visible_declared:
                if dk not in script_inputs:
                    script_inputs[dk] = f"$.{dk}"
            if script_inputs:
                kv = ", ".join(f"{k}: {v}" for k, v in script_inputs.items())
                step_lines.append(f"   - inputs: {{ {kv} }}")
            step_lines.append(f"   - outputs: {_out_clause('$.stdout', is_script=True)}")
            if raw_check:
                step_lines.append(f"   - assert: {json.dumps(raw_check)}")
            prior_outputs.append((stage, coord, f"step_{coord_slug}", f"{title} / {declared_out_key}" if declared_out_key else title))
            for dk in declared_out_keys:
                declared_outputs.append((stage, coord, dk))
        elif loc_type == "agent" and loc_val:
            step_lines.append(f"{coord}. [{title}][agent][{loc_val}]")
            step_lines.append("   - trust: PinnedDomain")
            step_lines.append("   - max_cost_inr: 25")
            total_step_budget += 25
            agent_inputs: dict[str, str] = {}
            for k, is_file, req in buyer_inputs:
                var = f"{k}_text" if is_file else k
                agent_inputs[var] = _path(var, req)
            for out_key, _out_label in (visible_prior[-4:] if len(visible_prior) > 4 else visible_prior):
                agent_inputs[out_key] = f"$.{out_key}"
            if agent_inputs:
                kv = ", ".join(f"{k}: {v}" for k, v in agent_inputs.items())
                step_lines.append(f"   - inputs: {{ {kv} }}")
            step_lines.append(f"   - outputs: {_out_clause('$.body')}")
            prior_outputs.append((stage, coord, f"step_{coord_slug}", f"{title} / {declared_out_key}" if declared_out_key else title))
        else:
            step_lines.append(f"{coord}. [{title}][model][{model_url}]")
            step_lines.append("   - trust: PinnedDomain")
            step_lines.append("   - max_cost_inr: 10")
            total_step_budget += 10
            declared_model = str(step.get("model_name") or step.get("model") or "").strip() if ("model_name" in step or "model" in step) else ""
            if declared_model and declared_model.lower() != "auto":
                # If author wrote `https://inference.hinoki.security/v1::my-model`, extract the model handle (`my-model`)
                # so it routes safely through Kell's governed gateway (`model_url`) instead of direct-dialling.
                if "::" in declared_model and declared_model.lower().startswith(("http://", "https://")):
                    declared_model = declared_model.split("::", 1)[1].strip() or "glm-5.3-flash"
                from app.providers.model_catalog import canonical_model_handle

                declared_model = canonical_model_handle(declared_model)
                # Flash-only policy: clamp non-flash flagship models to their Flash counterparts.
                low_m = declared_model.lower()
                if low_m in ("glm-5.3", "zai-org/glm-5.3"):
                    declared_model = "glm-5.3-flash"
                elif low_m in ("deepseek-v4-pro", "deepseek-ai/deepseek-v4-pro"):
                    declared_model = "deepseek-v4.1-flash"
                elif "kimi-k3" in low_m or "kimi-k2" in low_m:
                    declared_model = "glm-5.3-flash"
                step_lines.append(f"   - model_name: {declared_model}")
            else:
                step_lines.append("   - model_name: glm-5.3-flash")
            raw_harness = str(step.get("harness") or "").strip().lower() if "harness" in step else ""
            if raw_harness and raw_harness != "none":
                step_lines.append(f"   - harness: {raw_harness}")
            if sweep_expr:
                step_lines.append(f"   - sweep: {sweep_expr}")
            instr = str(step.get("prompt") or step.get("description") or title).strip()
            instr_low = instr.lower()
            # Slice 33 P0-1 + 33.1: Eliminate O(K^2) context & 8-PNG vision snowballing across multi-step Ways.
            # 1) Vision/blob keys (`{k}`, `{k}_mime`, `{k}_pages`) are attached ONLY to the first model step
            #    or steps whose prompt explicitly requests visual inspection (no false hits on "write a 5-page PDF").
            is_first_model = len(visible_prior) == 0
            wants_vision = is_first_model or any(
                kw in instr_low for kw in ("image", "vision", "visual", "screenshot", "scanned", "handwritten", "photo", "diagram", "chart", "figure")
            )
            wants_file_text = is_first_model or any(
                kw in instr_low for kw in ("file", "document", "report", "paper", "attachment", "upload", "source", "transcript", "pdf")
            )
            model_inputs: dict[str, str] = {}
            ctx_lines: list[str] = []
            for k, is_file, req in buyer_inputs:
                var = f"{k}_text" if is_file else k
                if is_file and not (wants_file_text or k.lower() in instr_low or f"{k}_text".lower() in instr_low):
                    continue
                model_inputs[var] = _path(var, req)
                ctx_lines.append(f"{k}:\n{{{{{var}}}}}")
                if is_file and (wants_vision or f"{k}_pages".lower() in instr_low):
                    model_inputs[k] = f"$.{k}?"
                    model_inputs[f"{k}_mime"] = f"$.{k}_mime?"
                    model_inputs[f"{k}_pages"] = f"$.{k}_pages?"
            # 2) Scope prior step outputs: if prompt explicitly references specific prior steps/outputs,
            #    bind those + the immediately preceding stage; otherwise bound unreferenced history to the
            #    most recent 4 outputs so 16-step Ways stay O(K) instead of O(K^2).
            if visible_prior:
                explicit_hits: list[tuple[str, str]] = []
                for out_key, out_label in visible_prior:
                    coord_part = out_key.removeprefix("step_")
                    label_aliases = [p.strip().lower() for p in (out_label or "").split("/") if p.strip()]
                    if (
                        out_key.lower() in instr_low
                        or re.search(rf"\bstep\s*{re.escape(coord_part)}\b", instr_low)
                        or any(
                            (len(a) >= 4 and (f"$.{a}" in instr_low or f"{{{{{a}}}}}" in instr_low or a in instr_low))
                            for a in label_aliases[1:]
                        )
                    ):
                        explicit_hits.append((out_key, out_label))
                if explicit_hits:
                    # Always include the immediately preceding step so linear handoffs never starve.
                    last_prior = visible_prior[-1]
                    selected_prior = list(explicit_hits)
                    if last_prior not in selected_prior:
                        selected_prior.append(last_prior)
                elif len(visible_prior) > 4:
                    selected_prior = visible_prior[-4:]
                else:
                    selected_prior = list(visible_prior)
                for out_key, out_label in selected_prior:
                    model_inputs[out_key] = f"$.{out_key}"
                    header = f"{out_key} ({out_label})" if out_label else out_key
                    ctx_lines.append(f"{header}:\n{{{{{out_key}}}}}")
            # Guard against undeclared `{{var}}` placeholders in author-written prompts: htn-core refuses
            # any `{{name}}` not present in this step's `- inputs:` block. Keep declared ones live (and
            # `{{item}}` when sweeping), and flatten undeclared ones to plain names.
            allowed_vars = set(model_inputs.keys()) | ({"item"} if sweep_expr else set())
            instr = re.sub(
                r"\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}",
                lambda m: m.group(0) if m.group(1) in allowed_vars else m.group(1),
                instr,
            )
            if ctx_lines:
                instr = (
                    f"{instr}\n\nProvided context (note: prior step outputs are keyed as `step_N (<step title>)`; "
                    f"map any `$.<name>` references in the instructions above to the matching prior step output below):\n"
                    + "\n\n".join(ctx_lines)
                )
            if instr:
                step_lines.append(f"   - prompt: {json.dumps(instr)}")
            if model_inputs:
                kv = ", ".join(f"{k}: {v}" for k, v in model_inputs.items())
                step_lines.append(f"   - inputs: {{ {kv} }}")
            if loc_val:
                step_lines.append(f"   - locator: {json.dumps(loc_val)}")
            step_lines.append(f"   - outputs: {_out_clause('$.text')}")
            if raw_check:
                step_lines.append(f"   - assert: {json.dumps(raw_check)}")
            prior_outputs.append((stage, coord, f"step_{coord_slug}", f"{title} / {declared_out_key}" if declared_out_key else title))
            for dk in declared_out_keys:
                declared_outputs.append((stage, coord, dk))
    doc_ceiling = max(50, total_step_budget)
    lines = [
        "---",
        "htn_type: procedure",
        "trust_ceiling: PINNED_DOMAIN",
        f"max_cost_inr: {doc_ceiling}",
        "---",
        f"# {goal['goal_name'] if goal else 'Way'}",
        "",
        "## Steps",
        "",
        *step_lines,
    ]
    return "\n".join(lines).rstrip() + "\n"


_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,120}$")


def _apply_model_overrides(document: str, overrides: Mapping[int, str]) -> str:
    """Replace (or insert) `- model_name:` on specified steps in a `.procedure.md` document."""
    if not overrides:
        return document
    clean: dict[int, str] = {}
    for k, v in overrides.items():
        name = str(v or "").strip()
        if _MODEL_NAME_RE.match(name):
            clean[int(k)] = name
    if not clean:
        return document
    lines = document.splitlines()
    out: list[str] = []
    cur_step: Optional[int] = None
    replaced: set[int] = set()
    step_header_re = re.compile(r"^\s*(\d+)\.\s+\[")
    model_line_re = re.compile(r"^(\s*-\s*model_name\s*:\s*).*$")

    def _flush_missing(step_num: Optional[int]) -> None:
        if step_num is not None and step_num in clean and step_num not in replaced:
            out.append(f"   - model_name: {clean[step_num]}")
            replaced.add(step_num)

    for line in lines:
        m = step_header_re.match(line)
        if m:
            _flush_missing(cur_step)
            cur_step = int(m.group(1))
            out.append(line)
            continue
        if cur_step is not None and cur_step in clean:
            mm = model_line_re.match(line)
            if mm:
                out.append(f"{mm.group(1)}{clean[cur_step]}")
                replaced.add(cur_step)
                continue
        out.append(line)
    _flush_missing(cur_step)
    return "\n".join(out).rstrip() + "\n"


async def _start_on_kernel(pool: Any, *, room_id: str, submission_id: str, parent: str,
                           supplied: Mapping[str, Any], owner_id: str, summary: str,
                           paid: bool, document_override: Optional[str] = None) -> dict[str, Any]:
    """S10 adapter: create/start the room on `kell-kernel` and record `way_runs.room_key`.

    The kernel owns execution once the row carries a `room_key`; `kell-run-worker` filters those rows
    out with `AND room_key IS NULL`, so the two engines never run the same room.
    """
    from app.api import room_canvas
    from app.services import procedure_billing

    purchase_id = None
    if paid:
        try:
            purchase_id = await procedure_billing.paid_purchase_id(
                pool, procedure_row_id=parent, buyer_user_id=owner_id)
        except Exception:  # noqa: BLE001 -- an older schema: the kernel can still start the room
            purchase_id = None
        if purchase_id:
            # A rolled-back / failed run did not consume the purchase. Release its unique purchase_id slot
            # so `kell-kernel` creates a fresh room instead of returning the old rolled-back row on conflict.
            try:
                await pool.execute(
                    "UPDATE way_runs SET purchase_id = NULL "
                    "WHERE purchase_id = $1::uuid AND status IN ('rolled_back', 'failed', 'cancelled')",
                    str(purchase_id))
            except Exception:  # noqa: BLE001
                pass
    document = document_override or await _kernel_document(pool, submission_id=submission_id, parent=parent)
    # Plan and step rules, in the same shape `way_runs.start` writes, so the Guided Deck has steps immediately.
    from app.execution import way_runs as _wr

    try:
        way = await _wr._way(pool, parent, owner_id)          # noqa: SLF001 -- the same row start uses
        plan = await _wr.expand(pool, way, owner_id)
        await _wr.step_checks.attach(pool, plan)
    except Exception:  # noqa: BLE001 -- a plan failure must not lose the kernel room
        log.warning("kernel room: could not build the plan for %s", parent, exc_info=True)
        plan = []
    # File inputs become kernel blob refs (`bb:sha256/<hex>`) in `initial_fields`; the bytes are uploaded to the
    # kernel right after the room exists, and the digest is the address on both sides.
    import base64
    import hashlib

    def _guess_mime(fname: str) -> str:
        ext = os.path.splitext(fname)[1].lower()
        return {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".gif": "image/gif",
            ".pdf": "application/pdf",
            ".csv": "text/csv",
            ".json": "application/json",
            ".md": "text/markdown",
            ".txt": "text/plain",
        }.get(ext, "application/octet-stream")

    initial: dict[str, Any] = {}
    files: dict[str, dict[str, Any]] = {}
    for key, value in dict(supplied).items():
        if value is None or value == "" or (isinstance(value, Mapping) and not value):
            continue
        step_prefixed = re.match(r"^\d+\.(.+)$", str(key))
        bare = step_prefixed.group(1).strip() if step_prefixed else str(key).strip()
        target_key = bare or str(key)
        if isinstance(value, Mapping) and value.get("b64"):
            data = base64.b64decode(str(value.get("b64") or ""))
            digest = hashlib.sha256(data).hexdigest()
            fname = str(value.get("name") or "upload.bin")
            mime = str(value.get("mime") or value.get("media_type") or _guess_mime(fname))
            files[key] = {**dict(value), "_data": data, "_mime": mime}
            mapped: Any = f"bb:sha256/{digest}"
            extracted = _extract_file_text(fname, data)
            if bare:
                # Slice 33 P0-1: Per-page selective PDF vision routing — only rasterize pages that are
                # scanned/sparse (<80 chars) or contain embedded images, skipping clean text-only pages.
                if _needs_pdf_vision_fallback(fname, data, extracted):
                    vision_pages = _select_pdf_vision_pages(data, max_pages=8)
                    rendered_pages = _render_pdf_pages_as_png(data, max_pages=8, dpi=120, page_indices=vision_pages)
                    if rendered_pages:
                        page_refs: list[str] = []
                        for p_idx, p_bytes in enumerate(rendered_pages, start=1):
                            p_digest = hashlib.sha256(p_bytes).hexdigest()
                            p_name = f"{os.path.splitext(fname)[0]}_page_{p_idx}.png"
                            files[f"{key}__page_{p_idx}"] = {
                                "name": p_name,
                                "_data": p_bytes,
                                "_mime": "image/png",
                            }
                            page_refs.append(f"bb:sha256/{p_digest}")
                        initial[f"{bare}_pages"] = page_refs
                        note = (
                            f"[Scanned PDF: {fname} — {len(rendered_pages)} page(s) rendered as PNG images "
                            "and attached for vision inspection]"
                        )
                        extracted = f"{note}\n\n{extracted}".strip() if extracted and not extracted.startswith("[PDF attachment:") else note
                # An empty extraction is "no text", not a row: seeding `""` is exactly the pollution
                # the optional path exists to remove (S10 §3.9).
                if extracted.strip():
                    initial[f"{bare}_text"] = extracted
                initial[f"{bare}_name"] = fname
                if mime.startswith("image/"):
                    initial[f"{bare}_mime"] = mime
        else:
            mapped = value
            # Auto-hydrate public GitHub repository URLs supplied as user inputs so downstream
            # model & search steps immediately see the repo tree, README, and key code/report files.
            if isinstance(mapped, str) and "github.com/" in mapped.lower():
                gh_m = re.search(r"https?://(?:www\.)?github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/tree/[^\s?#]+)?", mapped)
                if gh_m:
                    try:
                        from app.services import web_tools

                        repo_doc = await web_tools.fetch_github_repo(gh_m.group(0), max_chars=18_000)
                        repo_body = str(repo_doc.get("body") or "").strip()
                        if repo_body:
                            mapped = f"{mapped.strip()}\n\n{repo_body}"
                    except Exception:  # noqa: BLE001 -- private/unreachable repo keeps raw URL gracefully
                        log.warning("kernel room: could not hydrate GitHub repo %s", gh_m.group(0), exc_info=True)
        # Buyer answers arrive prefixed as `"<step>.<key>"` (e.g. `"1.topic"`), while kernel procedures
        # declare bare input names (`topic`). Seed only the bare name so the blackboard has no dead `1.*` duplicates.
        # A blank answer is not seeded at all: an optional field the buyer skipped must be *absent*
        # from the blackboard (the kernel reads `$.key?` as null), not present and empty.
        if target_key not in initial and not (isinstance(mapped, str) and not mapped.strip()):
            initial[target_key] = mapped

    # Omitted optional inputs are deliberately NOT seeded as empty strings (S10 §3.9). The kernel's
    # `$.key?` makes an absent optional field a null, so `auto_complete_intake` no longer needs a fake
    # `""` to complete Step 1 — and a fake seed polluted the Blackboard Inspector and every prompt.
    needed = await inputs_needed(pool, submission_id=str(submission_id))

    headers = {"Accept": "application/json", "X-HTN-Subject": owner_id, **room_canvas._trace_headers()}
    internal = room_canvas._internal_token()
    if internal:
        headers["X-HTN-Internal-Token"] = internal
    signed = room_canvas.subject_token(owner_id, None)
    if signed:
        headers["X-HTN-Subject-Token"] = signed
    payload = {"procedure": document, "inputs": {}, "owner_id": owner_id, "room_id": room_id,
               "purchase_id": purchase_id, "initial_fields": initial,
               "auto_complete_intake": True}
    try:
        response = await room_canvas._client().post(
            f"{room_canvas._kernel()}/api/rooms", json=payload, headers=headers)
    except httpx.HTTPError as exc:
        raise RoomRunError(f"the execution kernel is unreachable: {exc.__class__.__name__}", 502) from exc
    if response.status_code >= 300:
        raise RoomRunError(f"the execution kernel refused the run: {response.text[:300]}", 502)
    data = response.json() if response.content else {}
    raw = str(data.get("run_id") or data.get("room_id") or data.get("id") or "")
    if not raw:
        raise RoomRunError("the execution kernel returned no room", 502)
    rid = re.sub(r"^run-", "", raw)

    updated = await pool.fetchval(
        "UPDATE way_runs SET room_key = $2, room_id = $3, owner_id = $4, plan = $5::jsonb, "
        "  step_inputs = $6::jsonb, procedure_row_id = COALESCE(procedure_row_id, $7::uuid) "
        "WHERE id = $1::uuid RETURNING 1",
        rid, raw, room_id, owner_id, json.dumps(plan), json.dumps(dict(supplied)), parent)
    if not updated:
        await pool.execute(
            """INSERT INTO way_runs
                 (id, procedure_row_id, owner_id, room_id, room_key, status, mode, input, step_inputs,
                  plan, outputs, step_records, retries)
               VALUES ($1::uuid, $2::uuid, $3, $4::uuid, $5, 'running', 'headless', $6, $7::jsonb,
                       $8::jsonb, '[]'::jsonb, '[]'::jsonb, '{}'::jsonb)
               ON CONFLICT (id) DO UPDATE
                 SET room_key = EXCLUDED.room_key, room_id = EXCLUDED.room_id, plan = EXCLUDED.plan""",
            rid, parent, owner_id, room_id, raw, summary, json.dumps(dict(supplied)), json.dumps(plan))
    # The room page resolves its kernel document from `rooms.way_run_id`; without this it answered 409 Conflict.
    await pool.execute("UPDATE rooms SET way_run_id = $2 WHERE id = $1::uuid", room_id, raw)

    # Files travel to the kernel's own blob space; a failed upload is recorded but does not lose the run.
    for value in files.values():
        try:
            await room_canvas._client().post(
                f"{room_canvas._kernel()}/api/rooms/{raw}/blobs",
                content=value.get("_data") or b"",
                headers={**headers, "content-type": str(value.get("_mime") or "application/octet-stream"),
                         "x-blob-name": str(value.get("name") or "upload.bin")})
        except Exception:  # noqa: BLE001
            log.warning("kernel room %s: could not upload an input file", raw, exc_info=True)

    return {"room_id": room_id, "run_id": rid, "state": "running",
            "run": {"run_id": rid, "status": "running"}, "inputs": needed,
            "execution": "kernel", "purchase_id": purchase_id}


async def retry_with_model(pool: Any, *, room_id: str, owner_id: str, step: int, model: str) -> dict[str, Any]:
    """Retry a failed Way run in a fresh room with a different model on `step`, reusing saved inputs."""
    model = str(model or "").strip()
    if not _MODEL_NAME_RE.match(model):
        raise RoomRunError("choose a valid model name", 400)
    if int(step) < 1:
        raise RoomRunError("step must be >= 1", 400)
    room = await pool.fetchrow(
        "SELECT id::text AS id, owner_sub, way_submission_id::text AS sub_id FROM rooms WHERE id = $1::uuid",
        str(room_id))
    if room is None:
        raise RoomRunError("no such room", 404)
    if str(room["owner_sub"]) != str(owner_id):
        raise RoomRunError("this room is not yours", 403)
    sub_id = room["sub_id"]
    if not sub_id:
        raise RoomRunError("this room is not a Way run", 400)
    sub = await pool.fetchrow(
        "SELECT parent_procedure_id::text AS parent FROM goal_submissions WHERE id = $1::uuid", str(sub_id))
    if sub is None or not sub["parent"]:
        raise RoomRunError("no published procedure for this Way", 404)
    parent = str(sub["parent"])
    price = await pool.fetchval("SELECT COALESCE(price_paise, 0) FROM procedures WHERE id = $1::uuid", parent)
    live = await pool.fetchrow(
        """SELECT id::text AS id, status, step_inputs, procedure_text, input
             FROM way_runs WHERE room_id = $1::uuid ORDER BY started_at DESC LIMIT 1""",
        str(room_id))
    if live is None:
        raise RoomRunError("there is no run in this room to retry", 404)
    saved_inputs = live["step_inputs"]
    if isinstance(saved_inputs, str):
        try:
            saved_inputs = json.loads(saved_inputs)
        except ValueError:
            saved_inputs = {}
    if not isinstance(saved_inputs, Mapping):
        saved_inputs = {}
    base_doc = str(live["procedure_text"] or "").strip() or await _kernel_document(
        pool, submission_id=str(sub_id), parent=parent)
    patched_doc = _apply_model_overrides(base_doc, {int(step): model})
    fresh = await prepare(pool, owner_sub=str(owner_id), submission_id=str(sub_id), new_room=True)
    new_room_id = str(fresh["room_id"])
    started = await _start_on_kernel(
        pool, room_id=new_room_id, submission_id=str(sub_id), parent=parent,
        supplied=saved_inputs, owner_id=str(owner_id), summary=str(live["input"] or ""),
        paid=bool(int(price or 0) > 0), document_override=patched_doc)
    return {**started, "room_id": new_room_id, "step": int(step), "model": model}


async def readiness(pool: Any, *, room_id: str, submission_id: str,
                    owner_id: Optional[str] = None) -> dict[str, Any]:
    """What the main pane should show: the inputs to ask for, or the running steps.

    Also answers *whether another run is possible at all*, which the pane cannot work out for itself. A one-run
    Way is bought once and produces one output (docs/procedure_billing.md, db/217), so a finished run on a paid
    Way whose purchases are spent must NOT offer "Run again" -- pressing it would call way_runs.start, hit the
    licence gate and raise ProcedureAlreadyUsed, which the room route does not catch. The person then sits on the
    step surface with no way forward, which is what "it still goes to that page" was (owner, 2026-11-24).

    `purchase` is the buyer's standing on THIS version: none | paid | used | refunded. `can_run` means a Start
    would be accepted right now. A free Way is always runnable; a paid one only while an output is unbought.
    """
    # Three independent reads, waited for together instead of one after another. Every query costs the full
    # client↔database latency (the database is in another region), so opening a room paid that latency three times
    # for facts that do not depend on each other (measured 2026-12-08: ~2 s to open a room).
    needed, live, (parent, price), tier = await asyncio.gather(
        inputs_needed(pool, submission_id=submission_id),
        _live_run(pool, room_id),
        _price_of(pool, submission_id=submission_id),
        _tier_of(pool, submission_id=submission_id, owner_id=owner_id),
    )

    # Wave 2: run purchase standing, kernel snapshot, and (only for non-terminal runs) credential lookup
    # concurrently instead of paying 3 sequential cross-region round-trips on every room switch.
    async def _fetch_snap():
        if live is not None and live.get("room_key"):
            from app.execution import way_runs as _wr

            return await _wr.kernel_snapshot(pool, live)
        return None

    async def _fetch_cred():
        if not live:
            return None
        if str(live.get("status") or "").lower() in ("verified", "done", "failed", "rolled_back", "cancelled"):
            return None
        return await _needs_credential(pool, live["id"])

    purchase, snap, needs_credential = await asyncio.gather(
        _standing(pool, parent=parent, price=price, owner_id=owner_id),
        _fetch_snap(),
        _fetch_cred(),
    )
    if live is not None and snap is not None:
        from app.execution import way_runs as _wr

        _wr.project_kernel(live, snap)
        # If a kernel run just verified on an unpriced Way, seed its measured cost & price in the background.
        if (
            parent
            and price is None
            and str(live.get("status") or "").lower() == "verified"
            and isinstance(snap, Mapping)
        ):
            try:
                spent = float(snap.get("spent_inr") or snap.get("actual_cost_inr") or 0.0)
            except (TypeError, ValueError):
                spent = 0.0
            if spent >= 0:
                from app.services import auto_price

                asyncio.create_task(
                    auto_price.record_kernel_run_cost(pool, procedure_row_id=str(parent), cost_inr=spent)
                )
    # A free Way (no price) is always runnable. A priced one only with an unbought output, and only for a signed-in
    # buyer -- 'nobody' and 'used' are both refusals the licence gate would make, so `can_run` mirrors it exactly.
    can_run = purchase == "paid" if price else True

    if live and live["status"] not in ("cancelled",):
        # Pass the run's own status through instead of collapsing the waiting states into "finished": the pane needs
        # to tell a run that is working from one paused on a person (2026-11-23 -- a paused run rendered as finished).
        # S10: a kernel-backed run uses the kernel's vocabulary; map it onto the product's four states.
        raw_status = str(live["status"] or "").lower()
        if raw_status == "suspended" and not live.get("waiting") and live.get("room_key"):
            try:
                cb = await pool.fetchrow(
                    """SELECT coord FROM way_run_callbacks
                        WHERE run_id IN ($1, $2) AND consumed_at IS NULL
                        ORDER BY at_ms DESC LIMIT 1""",
                    str(live["room_key"]), str(live["id"]),
                )
                if cb:
                    c_order = int(str(cb["coord"]).split(".")[0]) if str(cb["coord"]).split(".")[0].isdigit() else 1
                    live["waiting"] = {"kind": "step", "order": c_order, "title": f"Step {c_order}"}
            except Exception:  # noqa: BLE001
                pass
        if isinstance(live.get("waiting"), dict) and live["waiting"].get("order"):
            w_order = int(live["waiting"]["order"])
            if not live["waiting"].get("inputs"):
                w_inputs, w_desc = await _step_declared_inputs(pool, submission_id=submission_id, order=w_order)
                if w_inputs:
                    live["waiting"]["inputs"] = w_inputs
                if w_desc and not live["waiting"].get("description"):
                    live["waiting"]["description"] = w_desc
        kernel_state = {"waiting_tool_job": "running", "waiting_child": "running",
                        "verified": "done", "rolled_back": "failed",
                        "suspended": "waiting_human" if live.get("waiting") else "running"}.get(raw_status)
        state = kernel_state or (
            raw_status if raw_status in ("waiting_human", "waiting_session", "done", "failed") else "running")
        status_note = live.get("kernel_status_note") or (
            raw_status if kernel_state == "running" and raw_status not in ("running",) else None)
        # A finished run and an unbought output together mean the room is showing LAST run's files while a new run
        # is available -- the re-buyer's case. `state` stays "done" so the files stay where they are; this flag is
        # what tells the pane to offer Start above them. Without it the person pays again and sees "Finished".
        finished = state in ("done", "failed")
        # A failed run can be resumed rather than thrown away: the steps that produced are kept, and only the step that
        # did not produce runs again. Capped, so a run that keeps failing is not retried forever (owner, 2026-12-08).
        return {"state": state, "run": live, "inputs": needed, "waiting": live.get("waiting"),
                "submission_id": str(submission_id), "purchase": purchase, "can_run": can_run,
                "can_start_again": bool(finished and can_run),
                **({"status_note": status_note} if status_note else {}),
                **({"resume": _resume_plan(live, needed)} if state == "failed" else {}),
                **({"needs_credential": needs_credential} if needs_credential else {}),
                "price_paise": price, "tier": tier}
    if needed:
        return {"state": "needs_inputs", "run": None, "inputs": needed,
                "submission_id": str(submission_id), "purchase": purchase, "can_run": can_run,
                **({"needs_credential": needs_credential} if needs_credential else {}),
                "price_paise": price, "tier": tier}
    # No declared inputs: the person still presses Start, because a run must never begin from a page they landed on.
    return {"state": "ready", "run": None, "inputs": [],
            "submission_id": str(submission_id), "purchase": purchase, "can_run": can_run,
            "price_paise": price, "tier": tier}


async def _tier_of(pool: Any, *, submission_id: str, owner_id: Optional[str]) -> Optional[dict[str, Any]]:
    """The size the buyer paid for: `{measure, limit}`, or None when nothing was bought.

    The intake meter (`WayRunPanel`, slice02spec §3.8 #1) shows "14 / 25 pages" only when a limit exists;
    a free Way has none and the meter shows the count alone. One query, in the same `gather` as the rest of
    readiness, so it costs no extra round trip.
    """
    if not owner_id:
        return None
    row = await pool.fetchrow(
        """SELECT pp.measure, pp.size_limit
             FROM procedure_purchases pp
             JOIN goal_submissions g ON g.id = $1::uuid
            WHERE pp.procedure_row_id = g.parent_procedure_id
              AND pp.buyer_user_id = $2::uuid
              AND pp.status = 'paid'
              AND pp.consumed_at IS NULL
            ORDER BY pp.created_at DESC LIMIT 1""",
        str(submission_id), str(owner_id))
    if row is None:
        return None
    # `dict(...)` + `.get`: a purchase row from an older database (or a caller's fake) need not carry the
    # tier columns, and a missing limit is "no meter", never a 500 on the room's first paint.
    row = dict(row)
    if not row.get("measure"):
        return None
    limit = row.get("size_limit")
    return {"measure": str(row["measure"]),
            "limit": None if limit is None else float(limit)}


_KNOWN_TOOL_PROVIDERS: tuple[tuple[str, str, str, str], ...] = (
    ("exa.ai", "Exa AI", "https://dashboard.exa.ai",
     "Exa includes free monthly search credits — open your Exa dashboard, copy an API key, and paste it below to resume."),
    ("keenable.ai", "Keenable AI", "https://app.keenable.ai/console",
     "Keenable includes 100,000 free monthly search/fetch requests — create a free API key in your Keenable console and paste it below to resume."),
    ("parallel.ai", "Parallel", "https://platform.parallel.ai/signup",
     "Parallel includes a free tier for web search & research — sign up on Parallel, copy your key (or sign in with OAuth), and resume."),
    ("monid.ai", "Monid", "https://app.monid.ai/access/api-keys",
     "Monid includes starter free credits — sign in with OAuth or create an API key on Monid and paste it below to resume."),
    ("githubcopilot.com", "GitHub", "https://github.com/settings/tokens",
     "Sign in with GitHub OAuth or paste a personal access token to resume."),
    ("slack.com", "Slack", "https://api.slack.com/apps",
     "Connect your Slack workspace via OAuth or paste a bot token to resume."),
    ("linear.app", "Linear", "https://linear.app/settings/api",
     "Connect Linear via OAuth or create a personal API key to resume."),
    ("notion.com", "Notion", "https://www.notion.so/profile/integrations",
     "Connect Notion via OAuth or create an integration token to resume."),
    ("explee.com", "Explee", "https://explee.com",
     "Open Explee to copy your API key, then paste it below to resume."),
)


def _provider_signup_info(resource: Optional[str]) -> dict[str, Optional[str]]:
    if not resource:
        return {"provider_name": None, "signup_url": None, "free_tier_note": None}
    try:
        from urllib.parse import urlparse

        host = (urlparse(str(resource)).hostname or "").lower()
    except Exception:  # noqa: BLE001
        host = ""
    for suffix, name, url, note in _KNOWN_TOOL_PROVIDERS:
        if host == suffix or host.endswith("." + suffix):
            return {"provider_name": name, "signup_url": url, "free_tier_note": note}
    if host:
        return {"provider_name": host, "signup_url": f"https://{host}", "free_tier_note": None}
    return {"provider_name": None, "signup_url": None, "free_tier_note": None}


async def _needs_credential(pool: Any, run_id: str) -> Optional[dict[str, Any]]:
    """The tool credential this run is parked on, or None (S04 §3.5).

    Read from the ledger rather than a second table: the gateway already wrote a refused `tool_calls` row with the
    resource and scopes the missing credential would need, and that row *is* the record of why the run stopped. A
    run whose credential has since been stored still shows the row; the panel hides it when the tool is usable.
    """
    try:
        row = await pool.fetchrow(
            """SELECT registration, tool_name, detail, code
                 FROM tool_calls
                WHERE run_id = $1::uuid AND outcome = 'refused'
                  AND code IN ('TOOL_CREDENTIAL_MISSING', 'TOOL_CREDENTIAL_REJECTED',
                               'TOOL_INSUFFICIENT_SCOPE')
                ORDER BY at DESC LIMIT 1""", str(run_id))
    except Exception:  # noqa: BLE001 -- an older database without tool_calls: no tool pause exists
        return None
    if row is None:
        return None
    keys = set(row.keys())
    if "tool_name" not in keys:
        # A caller's fake (or a row shape from another query) is not a tool refusal. Refuse to guess.
        return None
    detail = row["detail"] if "detail" in keys else None
    if isinstance(detail, str):
        try:
            detail = json.loads(detail)
        except ValueError:
            detail = None
    detail = detail if isinstance(detail, dict) else {}
    code = str(row["code"]) if ("code" in keys and row["code"]) else "TOOL_CREDENTIAL_MISSING"
    resource = detail.get("resource")
    provider = _provider_signup_info(resource)
    registration = str(row["registration"]) if ("registration" in keys and row["registration"]) else None
    # S10 3.6: a registration may name the exact page a person gets the key from. It wins over the hostname-derived
    # guess below, because a generic `https://<host>` is a homepage and the owner knows their own API-keys screen.
    signup_url = provider["signup_url"]
    signup_host: Optional[str] = None
    if registration:
        try:
            stored = await pool.fetchrow(
                "SELECT auth_url FROM tool_registrations WHERE id = $1::uuid", registration)
        except Exception:  # noqa: BLE001 -- an older row/fake pool: the derived link is still correct
            stored = None
        auth_url = (str(stored["auth_url"] or "").strip()
                    if stored is not None and "auth_url" in stored else "")
        if auth_url:
            from urllib.parse import urlparse

            signup_url = auth_url
            signup_host = (urlparse(auth_url).hostname or "").lower() or None
    return {"registration": registration,
            "tool": row["tool_name"],
            "resource": resource,
            "scopes": detail.get("scopes") or [],
            "provider_name": provider["provider_name"],
            "signup_url": signup_url,
            # The exact host a person will see in the link, so the room can say "Opens dashboard.exa.ai".
            "signup_host": signup_host,
            "free_tier_note": provider["free_tier_note"],
            # A tool that demanded a scope is OAuth by definition; otherwise the gateway's discovery decides,
            # so the room offers the consent that can actually work.
            "oauth": bool(detail.get("oauth_supported")) or code == "TOOL_INSUFFICIENT_SCOPE",
            "code": code,
            "reason": detail.get("reason") or "a credential is needed before this step can run"}


def _resume_plan(run: Mapping[str, Any], needed: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    """Whether a failed run may be continued, where from, and what a person may retry (2026-12-08).

    The owner's rules, in one place:

      * a step is "done" only when it produced its output -- the record, not a list length, says which;
      * a step that did not produce is the one that resumes, never the ones that already produced;
      * a step that DID produce may be re-run, but only on request and only `MAX_STEP_RETRIES` times;
      * the whole run may be continued `MAX_CONTINUES` times, so a Way that cannot finish does not retry forever.
    """
    plan = run.get("plan") or []
    if isinstance(plan, str):
        try:
            plan = json.loads(plan)
        except ValueError:
            plan = []
    from app.execution import way_runs

    next_step = int(run.get("next_step") or 1)
    records = [r for r in (run.get("step_records") or []) if isinstance(r, dict)]
    # A record list is what `_step_state` reads; an old run has none and is read from its outputs instead.
    view_run = {**run, "step_records": records}
    # The journal folded per step (docs/blinkit/slice02spec.md §3.9): the eight states, `attempt`, `attempts` and the
    # attempt's `source`, so the rail can read "ready to run" / "running · attempt 2" / "failed" from one place.
    folded = way_runs.fold_step_states(records, run_live=way_runs.run_is_live(run))
    retries = {str(k): int(v or 0) for k, v in (run.get("retries") or {}).items()}
    continues = int(run.get("continues") or 0)
    # The answers this run was started with, per step, by NAME only (a file's bytes never leave the row for the page).
    supplied = run.get("step_inputs") or {}
    if isinstance(supplied, str):
        try:
            supplied = json.loads(supplied)
        except ValueError:
            supplied = {}
    # What the form actually called each answer ("Venue", not "venue"): the labels the Way declares, by pointer.
    labelled = {f"{i['step']}.{i['key']}" for i in (needed or [])}
    steps = []
    for s in plan:
        order = int(s.get("order") or 0)
        state = way_runs._step_state(view_run, order)  # noqa: SLF001
        retryable = state == "produced" and retries.get(str(order), 0) < MAX_STEP_RETRIES
        environment = state in ("not_run", "", "failed")
        keeps = (environment and keeps_step(run) == order and retries.get(str(order), 0) < MAX_STEP_RETRIES)
        step = {"order": order, "title": s.get("title"), "state": state or "not_run",
                "retries": retries.get(str(order), 0),
                # The folded journal for this step (§3.9.3): its own lifecycle, not the run's status. `state` above
                # stays the strength of the OUTPUT (produced/empty/failed) for the retry rules; `stage` is where the
                # step is right now, including `inputs_recorded`, `queued`, `retrying` and `interrupted`.
                **({"stage": folded[order]["state"], "attempt": folded[order]["attempt"],
                    "attempts": folded[order]["attempts"], "source": folded[order]["source"],
                    **({"rerun_of": folded[order]["rerun_of"]} if folded[order].get("rerun_of") else {})}
                   if order in folded else {}),
                **({"retryable": True} if retryable else {}),
                **({"keeps": keeps} if keeps else {})}
        # The answers this run holds for a step, by the step's own key (`venue`, not `1.venue`). Shown on every step,
        # produced or not (owner, 2026-12-09: "if inputs are stored, the person must see them" — before this, a finished
        # run drew nobody's answers at all). Keyed by what the form called the answer (its label), so the page shows
        # "Venue: NeurIPS 2026" and never a bare `venue`; `givenKeys` says whether the Way declared these inputs, so a
        # page knows whether it is looking at declared answers or at the run-wide "anything else" box.
        label_of = {f"{i['step']}.{i['key']}": i["label"] for i in (needed or [])}
        own = {str(k)[len(str(order)) + 1:]: v for k, v in (supplied or {}).items()
               if str(k).startswith(f"{order}.")} if isinstance(supplied, Mapping) else {}
        if own:
            step["given"] = {label_of.get(f"{order}.{k}", k):
                             ({"name": v.get("name"), "sha256": v.get("sha256")} if isinstance(v, Mapping) else v)
                             for k, v in own.items()}
            step["givenKeys"] = [f"{order}.{k}" for k in own if f"{order}.{k}" in labelled]
        elif state != "produced":
            # The step this run STARTS at (the one after the last output): the form asked for its inputs, even when
            # they were keyed to an earlier step (a human step that took the document).
            starts_at = len([o for o in (run.get("outputs") or []) if isinstance(o, Mapping)]) + 1
            if order == starts_at and isinstance(supplied, Mapping):
                started_with = {str(k).partition(".")[2] or str(k): (
                    {"name": v.get("name"), "sha256": v.get("sha256")} if isinstance(v, Mapping) else v)
                    for k, v in supplied.items()}
                if started_with:
                    step["given"] = started_with
        steps.append(step)
    is_kernel = bool(run.get("room_key"))
    resumable = (not is_kernel) and continues < MAX_CONTINUES and next_step <= len(plan)
    why = (
        "this run was rolled back and refunded — start a new run instead" if is_kernel
        else f"this run has already been continued {continues} times, which is the limit"
        if next_step <= len(plan) else "every step of this run has run"
    )
    return {
        "from_step": next_step,
        "continues": continues, "continues_left": 0 if is_kernel else max(0, MAX_CONTINUES - continues),
        "step_retries_left": 0 if is_kernel else MAX_STEP_RETRIES,
        "can_continue": resumable,
        # A step that produced and is under the cap is offered by name, not inferred by the page.
        "retryable": [] if is_kernel else [s["order"] for s in steps if s.get("retryable")],
        # A step that never ran (or ran and nothing came out) because of the environment — the sandbox was not there,
        # the provider failed — may be run again with the SAME answers: the person's inputs are already in the run
        # (owner, 2026-12-08: "if the step didn't run but I gave inputs, I should have the option to rerun using the
        # same inputs, and as the fields haven't changed this should be trivial").
        "keeps": [] if is_kernel else [s["order"] for s in steps if s.get("keeps")],
        **({} if resumable else {"why": why}),
        "steps": steps,
    }


# Failures that are the ENVIRONMENT's, not the step's own work: the sandbox was not there, a provider failed, the
# network dropped. A step that stopped on one of these was never really tried, so it is offered again as-is.
_ENVIRONMENT_ERRORS = (
    "the sandbox ", "the run's sandbox", "providerrequestfailed", "providercallfailed", "readtimeout",
    "connecterror", "connecttimeout", "did not answer", "no sandbox", "agent37", "try_again",
)


def keeps_step(run: Mapping[str, Any]) -> Optional[int]:
    """A step that was STARTED and never got an outcome (the run crashed, the request was dropped): try it again.

    Two failures are the ENVIRONMENT's, not the step's work:
      * the run's message names the environment (`_ENVIRONMENT_ERRORS`), and the step it stopped on never produced;
      * or the step itself is recorded `started` with no outcome, whoever wrote the failure.
    Either way its answers are already in the run, so it runs again with exactly what the person gave.
    """
    if not run or str(run.get("status")) != "failed":
        return None
    plan = run.get("plan") or []
    if isinstance(plan, str):
        try:
            plan = json.loads(plan)
        except ValueError:
            plan = []
    orders = [int(s.get("order") or 0) for s in plan if isinstance(s, Mapping)]
    records = [r for r in (run.get("step_records") or []) if isinstance(r, Mapping)]
    latest = {}
    for r in records:
        latest[int(r.get("order") or 0)] = str(r.get("state") or "")
    produced = {o for o, st in latest.items() if st == "produced"}

    def unfinished(order: int) -> bool:
        return order not in produced

    next_step = int(run.get("next_step") or 0)
    err = str(run.get("error") or "").lower()
    if next_step in orders and unfinished(next_step) and next_step not in latest:
        return next_step                       # it never even started: nothing was tried
    if next_step in orders and latest.get(next_step) == "started":
        return next_step                       # started, no outcome: the environment cut it off
    if next_step in orders and latest.get(next_step) == "failed" \
            and any(marker in err for marker in _ENVIRONMENT_ERRORS):
        return next_step
    # The message was the environment's but the step that has no output is the first one without a `produced`.
    if any(marker in err for marker in _ENVIRONMENT_ERRORS):
        for order in orders:
            if unfinished(order):
                return order
    return None


async def _price_of(pool: Any, *, submission_id: str) -> tuple[Optional[str], Optional[int]]:
    """(the procedure version this Way runs, its price in paise if it is priced), in one query.

    The price lives on the procedure version; the submission only names it. Asking for both together saves a
    round-trip on every room open (the database is in another region, so a query is ~0.5 s from here).
    """
    row = await pool.fetchrow(
        """SELECT g.parent_procedure_id::text AS parent, p.price_paise
           FROM goal_submissions g
           LEFT JOIN procedures p ON p.id = g.parent_procedure_id AND p.t_invalid IS NULL
           WHERE g.id = $1::uuid""", str(submission_id))
    if row is None or not row["parent"]:
        return None, None
    price = row["price_paise"] if "price_paise" in row else None
    return str(row["parent"]), (int(price) if price and int(price) > 0 else None)


async def _standing(pool: Any, *, parent: Optional[str], price: Optional[int],
                    owner_id: Optional[str]) -> str:
    """The buyer's standing on this version: none | paid | used | refunded | nobody."""
    if not price:
        return "none"
    if not owner_id:
        # A priced Way and nobody signed in: the licence gate refuses this, so say so rather than letting the pane
        # draw a Start that is guaranteed to fail.
        return "nobody"
    from app.services import procedure_billing as pb

    return await pb.purchase_status(pool, procedure_row_id=str(parent), buyer_user_id=str(owner_id))


async def _purchase_standing(pool: Any, *, room_id: str, submission_id: str,
                             owner_id: Optional[str]) -> tuple[str, Optional[int]]:
    """(purchase status for this buyer on this version, price in paise).

    A room knows the Way it runs but not who is looking; the route passes the signed-in subject. Without one, the
    answer is "none": the pane then shows the normal Start, and the licence gate still refuses at the one place
    that matters rather than this function inventing a refusal.
    """
    parent, price = await _price_of(pool, submission_id=submission_id)
    return await _standing(pool, parent=parent, price=price, owner_id=owner_id), price


def _inputs_digest(needed: list[dict[str, Any]], supplied: Mapping[str, Any]) -> str:
    """A digest of the answers a Start is given, over the keys this Way declares (sorted, and a file's bytes by hash).

    Two Starts with the same answers produce the same digest, which is how a retried request is told apart from a
    genuine second start: the room already has a run from exactly these answers, so it is handed back.
    """
    declared = sorted({str(i.get("key")) for i in needed if isinstance(i, Mapping) and i.get("key")})
    body = {}
    for key in declared:
        for full, value in (supplied or {}).items():
            if str(full).endswith(f".{key}") or str(full) == key:
                body[str(full)] = ({"sha256": value.get("sha256"), "name": value.get("name")}
                                   if isinstance(value, Mapping) else str(value))
                break
    if not body:                                    # a Way with no declared inputs: the free task and files decide
        body = {str(k): ({"sha256": v.get("sha256")} if isinstance(v, Mapping) else str(v))
                for k, v in sorted((supplied or {}).items())}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode("utf-8")).hexdigest()


async def _same_inputs_run(pool: Any, *, room_id: str, digest: str) -> Optional[dict[str, Any]]:
    """The room's most recent run started from the same answers, while it is still the one in flight.

    Only a run that has not finished counts: a finished run is history, and a Start after it is a deliberate second
    attempt with the same answers.
    """
    try:
        row = await pool.fetchrow(
            """SELECT id::text AS id, run_id::text AS run_id, procedure_row_id::text AS way_id, owner_id, input, mode,
                      plan, status, next_step, outputs, error, waiting, step_inputs, sandbox, additions, started_at,
                      finished_at, step_records, retries, room_id::text AS room_id
               FROM way_runs WHERE room_id = $1::uuid AND input_digest = $2
               ORDER BY started_at DESC LIMIT 1""", str(room_id), digest)
    except Exception:  # noqa: BLE001 -- before db/246 is applied: every Start is a new run, as before
        return None
    if row is None or str(row["status"]) in ("done", "failed", "cancelled", "verified", "rolled_back"):
        return None
    return {"room_id": str(room_id), "run_id": str(row["id"]), "state": "running",
            "run": {"run_id": str(row["id"]), "status": str(row["status"])},
            "already": True}


async def _room_files(pool: Any, *, room_id: str, owner_id: str, file_ids: Any) -> list[dict[str, str]]:
    """The room's uploads, by id, as [{name, b64}] for a run (an answer's files, or a mid-run addition)."""
    import base64

    from app.services import room_files

    out = []
    for fid in file_ids or []:
        if not isinstance(fid, str) or not fid.strip():
            raise RoomRunError("each file is the id of an upload in this room", 400)
        try:
            meta, data = await room_files.fetch(pool, str(owner_id), str(room_id), fid.strip())
        except Exception as exc:  # noqa: BLE001 -- not this room's, or gone: said plainly
            raise RoomRunError("a file could not be read from this room; upload it again", 400) from exc
        out.append({"name": str(meta["name"]), "b64": base64.b64encode(data).decode("ascii")})
    return out


async def add(pool: Any, *, room_id: str, owner_id: str, text: str = "", file_ids: Any = None) -> dict[str, Any]:
    """Anything the person adds to this room's run while it is going: a note, files, both (way_runs.add)."""
    live = await _live_run(pool, room_id)
    if live is None:
        raise RoomRunError("this room has no run to add to", 409)
    if str(live.get("owner_id") or "") != str(owner_id):
        raise RoomRunError("this run is not yours", 403)
    files = await _room_files(pool, room_id=room_id, owner_id=owner_id, file_ids=file_ids)
    from app.execution import run_additions, way_runs

    try:
        out = await way_runs.add(pool, str(live["id"]), owner_id=str(owner_id), text=text, files=files)
    except (way_runs.RunError, run_additions.AdditionError) as exc:
        raise RoomRunError(str(exc), 409 if isinstance(exc, way_runs.RunError) else 400) from exc
    return {"run": {"run_id": str(live["id"]), "status": out.get("status")}, "additions": out.get("additions", [])}


async def resume(pool: Any, *, room_id: str, note: str, owner_id: str, file_ids: Any = None,
                 submission_seq: Optional[int] = None, answers: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """Answer the human step this room's run is paused on and continue from it.

    The counterpart of `start`: a run that stops at a human step needs a way back in, and the room is where the
    person is looking. Only the run's own owner may answer it, and only while it really is waiting -- answering a
    finished run, or one belonging to someone else, is refused with the same sentence the rest of this module uses.

    `submission_seq` is the number the client was given in readiness (`addition_seq`). A retried request sends the
    same number; the second one is acknowledged without storing the answer again, which is what stored one PDF twice
    when a double Continue arrived (owner, 2026-12-08). It is claimed atomically, so two requests in flight at the
    same moment cannot both append.
    """
    live = await _live_run(pool, room_id)
    if live is None:
        raise RoomRunError("this room has no run to continue", 409)
    if str(live.get("owner_id") or "") != str(owner_id):
        raise RoomRunError("this run is not yours", 403)
    room_key = str(live.get("room_key") or "").strip()
    if room_key and live["status"] in ("suspended", "waiting_human"):
        # Native Rust kernel room: deliver the answer to `POST /api/rooms/{room_key}/steps/{coord}/human-callback`
        # instead of the legacy Python runner (`way_runs.report`), which cannot wake a kernel-parked run.
        cb = await pool.fetchrow(
            """SELECT coord, callback_id FROM way_run_callbacks
                WHERE run_id IN ($1, $2) AND consumed_at IS NULL
                ORDER BY at_ms DESC LIMIT 1""",
            room_key, str(live["id"]),
        )
        if cb is None:
            raise RoomRunError("no pending checkpoint callback found for this run", 409)
        coord = str(cb["coord"])
        callback_id = str(cb["callback_id"])
        step_num = int(coord.split(".")[0]) if coord.split(".")[0].isdigit() else 1
        payload_obj: dict[str, Any] = {"text": str(note or "").strip()}
        if isinstance(answers, Mapping):
            for k, v in answers.items():
                if k:
                    payload_obj[str(k)] = v
        # Merge saved step_inputs for this step (e.g. Step 1 intake) and default omitted optional fields to ""
        # so the kernel's `complete_step` output projection always succeeds cleanly.
        raw_step_inputs = live.get("step_inputs")
        if isinstance(raw_step_inputs, str):
            try:
                raw_step_inputs = json.loads(raw_step_inputs)
            except ValueError:
                raw_step_inputs = {}
        if isinstance(raw_step_inputs, Mapping):
            for k, v in raw_step_inputs.items():
                m = re.match(r"^(\d+)\.(.+)$", str(k))
                if not (m and int(m.group(1)) == step_num and m.group(2) not in payload_obj):
                    continue
                saved = v if not isinstance(v, Mapping) else str(v.get("name") or "")
                # A blank saved answer is not an answer: leaving the key out lets the kernel treat the
                # optional input as absent instead of writing an empty row (S10 §3.9).
                if isinstance(saved, str) and not saved.strip():
                    continue
                payload_obj[m.group(2)] = saved
        # Also populate any declared keys for this step from goal_submission_steps
        sub_id = await pool.fetchval(
            "SELECT way_submission_id::text FROM rooms WHERE id = $1::uuid", str(room_id)
        )
        if sub_id:
            step_row = await pool.fetchrow(
                "SELECT inputs FROM goal_submission_steps WHERE submission_id = $1::uuid AND step_order = $2",
                sub_id, step_num,
            )
            decl = step_row["inputs"] if step_row else None
            while isinstance(decl, str):
                try:
                    decl = json.loads(decl)
                except ValueError:
                    decl = None
                    break
            for item in (decl or []):
                if not isinstance(item, Mapping):
                    continue
                k = str(item.get("key") or "").strip()
                if not k:
                    continue
                # Only pass an optional input the person actually filled (S10 §3.9). Backfilling the
                # note into `required == False` keys is how a blank optional became an empty row.
                if not bool(item.get("required", True)):
                    continue
                # A note is not a file: a file key stays absent until the person uploads one.
                if str(item.get("kind") or "").lower() == "file":
                    continue
                if k not in payload_obj:
                    payload_obj[k] = str(note or "").strip()
        from app.api import room_canvas
        resp = await room_canvas._kernel_call(
            "POST",
            f"/api/rooms/{room_key}/steps/{coord}/human-callback",
            json_body={"callback_id": callback_id, "payload": payload_obj},
            subject=str(owner_id),
        )
        if resp.status_code >= 300:
            raise RoomRunError(f"could not resume checkpoint: {resp.text[:240]}", resp.status_code if resp.status_code < 500 else 502)
        return {"state": "running", "run": {"run_id": str(live["id"]), "status": "running"}}
    if live["status"] not in ("waiting_human", "waiting_session"):
        # The SAME submission arriving again after the first one was applied: it is not an error, and it must not
        # append a second copy. Anything else is a run that is not waiting, which is refused as before.
        if submission_seq is not None and int(submission_seq) == int(live.get("addition_seq") or 0):
            return {"state": "running", "run": {"run_id": str(live["id"]), "status": live["status"]},
                    "already": True}
        raise RoomRunError(f"this run is not waiting for you (it is {live['status']})", 409)
    from app.execution import run_additions, way_runs

    # Files with the answer: to a step's question (the step then runs again with them) or with a finished human step.
    given = await _room_files(pool, room_id=room_id, owner_id=owner_id, file_ids=file_ids) if file_ids else None
    if submission_seq is not None and not await _claim_submission(pool, live, int(submission_seq)):
        return {"state": "running", "run": {"run_id": str(live["id"]), "status": live["status"]}, "already": True}
    try:
        out = await way_runs.report(pool, str(live["id"]), owner_id=str(owner_id), done=True, note=note, given=given)
    except run_additions.AdditionError as exc:
        raise RoomRunError(str(exc), 400) from exc
    except way_runs.RunError as exc:
        raise RoomRunError(str(exc), 409) from exc
    return {"state": "running", "run": {"run_id": str(live["id"]), "status": out.get("status", "running")}}


async def _claim_submission(pool: Any, live: Mapping[str, Any], seq: int) -> bool:
    """True when this submission number is new. False when it (or a later one) was already accepted.

    One atomic UPDATE decides it: the row only moves forward to `seq`, so two requests carrying the same number
    cannot both win, whichever order the database answers them in.
    """
    if seq <= int(live.get("addition_seq") or 0):
        return False
    won = await pool.fetchval(
        "UPDATE way_runs SET addition_seq = $2 WHERE id = $1::uuid AND addition_seq < $2 RETURNING 1",
        str(live["id"]), int(seq))
    return bool(won)


async def continue_run(pool: Any, *, room_id: str, owner_id: str) -> dict[str, Any]:
    """Carry a FAILED run on from the step that did not produce, instead of starting the Way again from step 1.

    The steps that produced are kept; only the one that failed (or never ran) is tried. Capped at MAX_CONTINUES so a
    Way that cannot finish stops rather than retrying forever (owner, 2026-12-08).

    `status` is changed with a conditional UPDATE, so a second click cannot start the same run twice.
    """
    from app.execution import way_runs

    live = await _live_run(pool, room_id)
    if live is None:
        raise RoomRunError("this room has no run to continue", 409)
    if str(live.get("owner_id") or "") != str(owner_id):
        raise RoomRunError("this run is not yours", 403)
    if live["status"] != "failed":
        raise RoomRunError(f"this run is {live['status']}; only a failed run is continued", 409)
    plan = _resume_plan(live)
    if not plan["can_continue"]:
        raise RoomRunError(plan.get("why") or "this run cannot be continued", 409)
    won = await pool.fetchval(
        """UPDATE way_runs SET status = 'running', error = '', waiting = NULL, continues = continues + 1,
                  finished_at = NULL, updated_at = now()
           WHERE id = $1::uuid AND status = 'failed' AND continues < $2 RETURNING 1""",
        str(live["id"]), MAX_CONTINUES)
    if not won:
        raise RoomRunError("this run was already continued elsewhere; reload the room", 409)
    run = await way_runs._load(pool, str(live["id"]), str(owner_id))   # noqa: SLF001 -- the row now says running
    if way_runs._in_background(run, None):                             # noqa: SLF001
        out = way_runs._go_on(pool, run, None)                         # noqa: SLF001
    else:
        out = await way_runs.advance(pool, run)
        await way_runs._settle_purchase(pool, out)                     # noqa: SLF001
    return {"state": out.get("status") or "running", "run": {"run_id": str(live["id"]), "status": out.get("status")},
            **({"view": out} if isinstance(out, dict) else {})}


async def retry_step(pool: Any, *, room_id: str, order: int, owner_id: str) -> dict[str, Any]:
    """Run one step AGAIN, but only one that produced, and only MAX_STEP_RETRIES times (owner, 2026-12-08).

    The steps before it keep their outputs; the step's own output is dropped so `advance` re-runs it in the middle of
    the plan (everything after it runs again, as it did before).

    A step that never produced because the ENVIRONMENT failed (the sandbox was not there, a provider failed) is the
    other half: `keeps`, counted in the same per-step cap. Its answers are already in the run (`step_inputs`), so it
    runs again with exactly what the person gave, and nothing is asked of them.
    """
    from app.execution import way_runs

    live = await _live_run(pool, room_id)
    if live is None:
        raise RoomRunError("this room has no run", 409)
    if str(live.get("owner_id") or "") != str(owner_id):
        raise RoomRunError("this run is not yours", 403)
    plan = _resume_plan(live)
    step = next((s for s in plan["steps"] if int(s["order"]) == int(order)), None)
    if step is None:
        raise RoomRunError(f"step {order} is not in this run", 404)
    if step.get("keeps"):
        return await _keep_step(pool, live, order, owner_id, produces=False)
    if live["status"] not in ("done", "failed"):
        raise RoomRunError(f"this run is {live['status']}; a step is re-run after the run has stopped", 409)
    if step["state"] != "produced":
        raise RoomRunError(f"step {order} did not produce an output, so there is nothing to retry: continue the run "
                           "to try it for the first time", 409)
    if not step.get("retryable"):
        raise RoomRunError(f"step {order} has already been re-run {MAX_STEP_RETRIES} times, which is the limit", 409)
    won = await pool.fetchval(
        """UPDATE way_runs SET retries = coalesce(retries, '{}'::jsonb) ||
                  jsonb_build_object($2::text, (coalesce(retries, '{}'::jsonb) ->> $2::text)::int + 1),
                  status = 'running', next_step = $3, error = '', waiting = NULL,
                  finished_at = NULL, updated_at = now()
           WHERE id = $1::uuid AND status IN ('done', 'failed')
             AND coalesce((coalesce(retries, '{}'::jsonb) ->> $2::text)::int, 0) < $4 RETURNING 1""",
        str(live["id"]), str(int(order)), int(order), MAX_STEP_RETRIES)
    if not won:
        raise RoomRunError(f"step {order} could not be retried: it may have been re-run already, or the run has "
                           "moved", 409)
    run = await way_runs._load(pool, str(live["id"]), str(owner_id))   # noqa: SLF001
    # Everything before the step keeps its output; the step and after it run again (advance reads next_step).
    run["outputs"] = [o for o in run["outputs"] if int(o.get("order") or 0) < int(order)]
    # The attempt opens BEFORE dispatch (§3.9.4): a crash mid-rerun then reads as `interrupted` on attempt n+1, not as
    # a silent extra try.
    way_runs._record_step(run, run["plan"][int(order) - 1], state="started", source="retry")   # noqa: SLF001
    await way_runs._save(pool, run)                                    # noqa: SLF001
    if way_runs._in_background(run, None):                             # noqa: SLF001
        out = way_runs._go_on(pool, run, None)                         # noqa: SLF001
    else:
        out = await way_runs.advance(pool, run)
        await way_runs._settle_purchase(pool, out)                     # noqa: SLF001
    return {"state": out.get("status") or "running", "run": {"run_id": str(live["id"]), "status": out.get("status")}}


async def _keep_step(pool: Any, live: Mapping[str, Any], order: int, owner_id: str, *, produces: bool) -> dict[str, Any]:
    """Run a step again with the SAME answers, counted against MAX_STEP_RETRIES.

    The run is failed on a step the environment stopped (the sandbox was not there, a provider failed); the answers
    are already frozen in `step_inputs`, so this only moves the run back to that step. One conditional UPDATE claims
    it, like continue and retry.
    """
    from app.execution import way_runs

    won = await pool.fetchval(
        """UPDATE way_runs SET retries = coalesce(retries, '{}'::jsonb) ||
                  jsonb_build_object($2::text, (coalesce(retries, '{}'::jsonb) ->> $2::text)::int + 1),
                  status = 'running', next_step = $3, error = '', waiting = NULL,
                  finished_at = NULL, updated_at = now()
           WHERE id = $1::uuid AND status = 'failed'
             AND coalesce((coalesce(retries, '{}'::jsonb) ->> $2::text)::int, 0) < $4 RETURNING 1""",
        str(live["id"]), str(int(order)), int(order), MAX_STEP_RETRIES)
    if not won:
        raise RoomRunError(f"step {order} could not be run again: it may have been tried already, or the run has "
                           "moved", 409)
    run = await way_runs._load(pool, str(live["id"]), str(owner_id))   # noqa: SLF001
    # A step that produced keeps its record until the new attempt; one that never did has nothing to drop.
    run["outputs"] = [o for o in run["outputs"] if int(o.get("order") or 0) < int(order)]
    # The attempt opens BEFORE dispatch (§3.9.4): a crash mid-rerun then reads as `interrupted` on this attempt.
    way_runs._record_step(run, run["plan"][int(order) - 1], state="started", source="keep")   # noqa: SLF001
    await way_runs._save(pool, run)                                    # noqa: SLF001
    if way_runs._in_background(run, None):                             # noqa: SLF001
        out = way_runs._go_on(pool, run, None)                         # noqa: SLF001
    else:
        out = await way_runs.advance(pool, run)
        await way_runs._settle_purchase(pool, out)                     # noqa: SLF001
    return {"state": out.get("status") or "running", "run": {"run_id": str(live["id"]), "status": out.get("status")}}


async def _step_prices(pool: Any, run: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The run's plan, priced per step, with the inputs already supplied counted as context."""
    from app.submissions.cost_estimate import per_step_prices

    plan = run.get("plan") or []
    if isinstance(plan, str):
        plan = json.loads(plan)
    supplied = run.get("step_inputs") or {}
    if isinstance(supplied, str):
        try:
            supplied = json.loads(supplied)
        except ValueError:
            supplied = {}
    # What the buyer typed is real input: it belongs in the context the estimate prices.
    as_text = "\n".join(str(v) for v in (supplied or {}).values() if isinstance(v, str))
    return per_step_prices(plan, run_input=as_text)


async def restart(
    pool: Any, *, room_id: str, from_step: int, edits: Mapping[str, Any], owner_id: Optional[str] = None,
) -> dict[str, Any]:
    """Restart the room's run from `from_step`, with the person's edits applied, paying only for what re-runs.

    Refused when:
      * there is no finished run to restart from,
      * `edits` is empty — re-running unchanged steps produces the same result for the same cost,
      * the step is out of the plan's range.

    The purchase is **re-opened, not re-bought**: the buyer paid for this output and is redoing part of it, so a new
    purchase would charge twice for one deliverable. `restarts` counts it, so a charge cannot be dodged by restarting
    in a loop, and the returned `estimate` prices only steps `from_step..N`.
    """
    from app.submissions.cost_estimate import suffix_from
    from app.services import procedure_billing

    run = await pool.fetchrow(
        """SELECT r.id::text AS id, r.status, r.plan, r.step_inputs, r.restarts, r.procedure_row_id::text AS proc
           FROM way_runs r WHERE r.room_id = $1::uuid ORDER BY r.started_at DESC LIMIT 1""", str(room_id))
    if run is None:
        raise RoomRunError("this room has no run to restart", 404)
    if run["status"] not in ("done", "failed"):
        raise RoomRunError(f"the run is {run['status']}; restart applies to a finished run", 409)
    if not edits:
        raise RoomRunError(
            "change something before restarting: re-running the same steps costs the same and produces the same result",
            409)

    plan = run["plan"] if isinstance(run["plan"], list) else json.loads(run["plan"] or "[]")
    orders = [int(s.get("order") or i + 1) for i, s in enumerate(plan)]
    if int(from_step) not in orders:
        raise RoomRunError(f"step {from_step} is not in this run (steps {orders[0]}..{orders[-1]})", 400)

    prices = await _step_prices(pool, run)
    estimate = suffix_from(prices, int(from_step))

    # The charge: the steps this restart re-runs, at the same per-step prices the page showed. Not the whole Way —
    # the earlier steps already produced good output and are not re-run — and not nothing, which is what re-opening
    # the purchase alone amounted to.
    amount_paise = int(estimate["price_high_paise"])
    purchase = await pool.fetchrow(
        """SELECT id::text AS id, buyer_user_id::text AS buyer FROM procedure_purchases
           WHERE used_by_run_id = $1::uuid AND status = 'paid' ORDER BY created_at DESC LIMIT 1""", str(run["id"]))
    if purchase is None:
        raise RoomRunError("no paid purchase is tied to this run, so a restart cannot be charged", 409)

    # Re-open the purchase and write the charge in ONE transaction, fenced on the run still being
    # finished: two concurrent restarts must not both charge, and a restart must not strand a row in
    # 'running' with nothing picking it up. The dispatch below is the same one continue/retry use
    # (S08 A3A.2).
    from app.services.access import TenantScope, tenant_transaction
    from app.execution import way_runs

    async with tenant_transaction(pool, TenantScope.unrestricted()) as conn:
        kept = [o for o in json.loads(await conn.fetchval(
            "SELECT outputs::text FROM way_runs WHERE id = $1::uuid", str(run["id"])) or "[]")
            if int(o.get("order") or 0) < int(from_step)]
        supplied = run["step_inputs"] if isinstance(run["step_inputs"], dict) else json.loads(run["step_inputs"] or "{}")
        merged = {**(supplied or {})}
        for k, v in dict(edits).items():
            merged[str(k)] = v

        won = await conn.fetchval(
            """UPDATE way_runs
                  SET next_step = $2, status = 'running', outputs = $3::jsonb, step_inputs = $4::jsonb,
                      restarts = restarts + 1, charged_paise = charged_paise + $5,
                      error = '', finished_at = NULL, updated_at = now()
                WHERE id = $1::uuid AND status IN ('done', 'failed', 'verified', 'rolled_back')
                RETURNING 1""",
            str(run["id"]), int(from_step), json.dumps(kept), json.dumps(merged), amount_paise)
        if not won:
            raise RoomRunError("this run is no longer finished: it may have been restarted or continued elsewhere", 409)

        # Status stays 'paid' — the buyer did pay — and the charge for the redo is recorded separately.
        await conn.execute(
            """UPDATE procedure_purchases SET consumed_at = NULL, used_by_run_id = $1::uuid
               WHERE id = $2::uuid AND status = 'paid'""", str(run["id"]), str(purchase["id"]))
        await conn.execute(
            """INSERT INTO restart_charges
                   (run_id, purchase_id, buyer_user_id, from_step, steps_charged, amount_paise,
                    estimate_low_paise, estimate_high_paise, edit_summary)
               VALUES ($1::uuid, $2::uuid, $3::uuid, $4, $5, $6, $7, $8, $9)""",
            str(run["id"]), str(purchase["id"]), purchase["buyer"], int(from_step),
            int(estimate["steps_paid_for"]), amount_paise,
            int(estimate["price_low_paise"]), int(estimate["price_high_paise"]),
            # Never the full text the person typed: a summary is enough to audit the charge without storing their input.
            " | ".join(f"{k}: {len(str(v))} chars" for k, v in dict(edits).items())[:500])

    # Picking it up now is what keeps a restarted run from sitting in 'running' forever. A sandbox run
    # goes back on the durable queue; anything else is advanced in this process (the same split continue
    # and retry use). A pool without the full row (a narrow caller) simply records the restart.
    try:
        restarted = await way_runs._load(pool, str(run["id"]), None)      # noqa: SLF001
    except Exception:  # noqa: BLE001 -- the restart is committed; dispatch is best effort
        log.warning("run %s: restarted but could not be reloaded for dispatch", run.get("id"), exc_info=True)
    else:
        if way_runs._in_background(restarted, None):                      # noqa: SLF001
            await way_runs._enqueue(pool, restarted)                      # noqa: SLF001
        else:
            way_runs._go_on(pool, restarted, None)                        # noqa: SLF001

    return {"run_id": str(run["id"]), "from_step": int(from_step), "restarts": int(run["restarts"] or 0) + 1,
            "charge_paise": amount_paise,
            "estimate": {"price_low_paise": estimate["price_low_paise"],
                         "price_high_paise": estimate["price_high_paise"],
                         "steps_paid_for": estimate["steps_paid_for"],
                         "steps": estimate["steps"]},
            "note": (f"charged {amount_paise} paise for the {estimate['steps_paid_for']} step(s) this restart re-runs")}
