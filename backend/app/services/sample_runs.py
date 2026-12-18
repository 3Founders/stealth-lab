"""Sample runs: kell runs a Way on generated inputs of different sizes to measure what it costs
(docs/blinkit/marketplace_pricing_and_quality.md §2 "Sample runs before sale", §10.6).

Each sample is a real headless run (way_runs.start with purpose="sample"): never sold, never gated by a purchase, and
its measured cost and input size become samples for the Way's tiers (way_tiers.recompute), exactly like a live run.

  plan_sizes(measure)          the sizes to try, small to large, in the Way's own unit
  generate(way, measure, size) a model writes a realistic task (and step inputs, and a document) of about that size
  materialise(...)             turns the model's answer into run inputs, padding documents / rows to the target size
  run(pool, row_id, ...)       runs the samples within a rupee budget, then recomputes the tiers

kell pays for these (owner, 2026-12-03). The budget is a hard stop: once the samples have spent it, no more start.

CLI (production env via `railway run`; needs the owner's go, it spends money):
    python -m app.services.sample_runs --way <procedures row id | submission id> [--per-size 1] [--budget 300]
"""
from __future__ import annotations

import asyncio
import base64
import csv
import io
import json
import logging
import random
import re
from typing import Any, Optional

from app.services import way_tiers

log = logging.getLogger(__name__)

SAMPLE_OWNER = "kell-sample-runs"
DEFAULT_BUDGET_RUPEES = 300.0          # §10.6: cap sample spend per Way
SAMPLE_TIMEOUT_S = 15 * 60             # minimum timeout per sample (short Ways); longer Ways scale up to 35m
MAX_SAMPLE_TIMEOUT_S = 45 * 60         # hard cap so 30-40 step Ways can finish while still bounding stalls
SECONDS_PER_STEP = 150


def _sample_timeout_s(way: dict) -> int:
    """Scale sample timeout with step count so 12-16 step Ways aren't killed mid-run while still bounding stalls."""
    steps = way.get("steps") or []
    n = len(steps) if isinstance(steps, list) else 0
    return min(MAX_SAMPLE_TIMEOUT_S, max(SAMPLE_TIMEOUT_S, n * SECONDS_PER_STEP))
WORDS_PER_PAGE = 400

SIZES = {
    "words": [60, 400, 1500, 4000],
    "pages": [1, 4, 12, 30],
    "rows": [10, 100, 600],
    "items": [1, 5, 15],
    "files": [1, 3, 6],
}

GEN_PROMPT = """You write sane, realistic, domain-authentic test inputs for an automated procedure (a "Way"), so it can be run to measure its cost and preview a real outcome on the Way's page.
You are given the Way and the size the input should have. Write what a real, thoughtful customer would plausibly give it.

Rules for sane inputs:
- Every declared input key must receive a concrete, domain-appropriate value (never placeholder text like "test", "foo", "sample", or lorem ipsum).
- Respect the exact type/format each input asks for (e.g. realistic financial figures, valid CSV headers/rows, specific technical questions, real-sounding invented company/project names).
- Leave optional inputs concise or empty when not needed; never stuff repetitive filler.

Answer ONLY a JSON object:
{
  "task": "what the customer asks for, in their words (1-3 crisp sentences)",
  "inputs": {"<key>": "<value>", ...},        // a sane value for EVERY required declared input key listed
  "document": "a realistic document the customer attaches, or empty",
  "items": ["one item per entry", ...],        // only when the size is counted in items
  "csv_header": ["col", ...], "csv_rows": [["v", ...], ...]   // only when the size is counted in rows: 5-8 realistic rows
}
Keep the document under 700 words; kell repeats and varies it to reach the size. Use invented but realistic names, companies and numbers. Never real private people."""


PERSON_PROMPT = """You play the customer of an automated procedure (a "Way") that is being test-run to measure its cost.
The run has reached a step that a PERSON does, or it asks the person a question. Write what a real customer would
reply there: the brief, the choice, the details or the confirmation the step asks for, consistent with the task they
gave. Invented but realistic; never real private people. Answer with the reply text only, under 300 words."""
MAX_PERSON_TURNS = 8


async def person_reply(way: dict, waiting: dict, task: str, *, complete: Any = None) -> str:
    """What the sample's 'customer' says at a step that waits on a person.

    Prefers the author's sanitized example reply (from `## Example` or the step's declared example inputs)
    so sample outputs match what real buyers provide at every human checkpoint.
    """
    example = example_inputs_for_way(way)
    if example:
        order = waiting.get("order") or waiting.get("step_order")
        coord = str(waiting.get("coord") or order or "").strip().lower()
        title = str(waiting.get("title") or "").strip()
        candidates: list[str] = []
        if coord:
            candidates.extend([f"step_{coord}", f"step {coord}", f"step_{coord}_{_slug(title)}"])
            for k, v in example.items():
                if re.match(rf"^step\s+{re.escape(coord)}\b", k, re.I) or k.lower().startswith(f"step_{coord}_"):
                    return v
        if title:
            candidates.extend([title, _slug(title)])
        for c in candidates:
            if c and example.get(c):
                return example[c]

    if complete is None:
        from app.submissions.review import complete
    from app.services.untrusted import wrap_untrusted

    asked = json.dumps({k: waiting.get(k) for k in ("title", "description", "question", "question_text", "given")
                        if waiting.get(k)}, default=str)[:3000]
    messages = [{"role": "system", "content": PERSON_PROMPT},
                {"role": "user", "content": wrap_untrusted(_way_text(way), label="way")
                 + "\n\nThe customer's task: " + task[:2000]
                 + "\n\nThe step waiting on them:\n" + wrap_untrusted(asked, label="step")}]
    answer, _model = await complete(messages, max_tokens=700)
    return (answer or "").strip() or "Done, as described."


async def _drive(pool: Any, way: dict, result: dict, task: str, *, complete: Any, report: Any, get: Any) -> dict:
    """Carry a sample run to an end: wait while it runs in the background, answer steps that wait on a person."""
    rid = str(result.get("run_id") or result.get("id"))
    turns = 0
    while True:
        status = result.get("status")
        if status in ("running", "queued"):
            await asyncio.sleep(5 if status == "queued" else 15)
            result = await get(pool, rid, owner_id=SAMPLE_OWNER)
            continue
        if status == "waiting_human" and turns < MAX_PERSON_TURNS:
            waiting = result.get("waiting_on") or result.get("waiting") or {}
            if str(waiting.get("kind") or "").lower() == "signin":
                return result
            turns += 1
            note = await person_reply(way, waiting, task, complete=complete)
            log.warning("sample %s: answered a person's step (%s)", rid[:8], str(waiting.get("title") or "")[:80])
            result = await report(pool, rid, owner_id=SAMPLE_OWNER, done=True, note=note)
            continue
        return result


def plan_sizes(measure: str) -> list[float]:
    return [float(x) for x in SIZES.get(measure, SIZES["words"])]


def declared_inputs(way: dict) -> list[dict]:
    """[{key: "<order>.<name>", label, type}] for every input the Way's steps declare."""
    steps = way.get("steps") or []
    if isinstance(steps, str):
        steps = json.loads(steps)
    out = []
    for idx, s in enumerate(steps if isinstance(steps, list) else [], start=1):
        if not isinstance(s, dict):
            continue
        order = int(s.get("order") or s.get("step_order") or idx)
        raw_inputs = s.get("inputs") or []
        if isinstance(raw_inputs, str):
            try:
                raw_inputs = json.loads(raw_inputs)
            except ValueError:
                raw_inputs = []
        for i in raw_inputs if isinstance(raw_inputs, list) else []:
            if not isinstance(i, dict):
                continue
            name = str(i.get("key") or i.get("name") or "").strip()
            if name:
                out.append({
                    "key": f"{order}.{name}",
                    "label": str(i.get("label") or i.get("description") or name),
                    "type": str(i.get("kind") or i.get("type") or "text").lower(),
                    "required": bool(i.get("required", True)),
                    "accept": str(i.get("accept") or ""),
                })
    return out


def _way_text(way: dict) -> str:
    steps = way.get("steps") or []
    if isinstance(steps, str):
        steps = json.loads(steps)
    lines = [f"Name: {way.get('name') or ''}", f"Goal: {way.get('goal') or ''}", "Steps:"]
    for s in steps if isinstance(steps, list) else []:
        if isinstance(s, dict):
            body = str(s.get("instruction") or s.get("prompt") or s.get("description") or "")[:400]
            lines.append(f"- {s.get('title') or ''}: {body}")
    return "\n".join(lines)[:6000]


def _slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (label or "").lower()).strip("_")


def parse_example_inputs(body_md: str) -> dict[str, str]:
    """Extract sanitized `- Label: value` pairs from an optional `## Example` section in `procedure.md`.

    Every value is screened with `scan_for_injection` and `redact_document_text` so an author cannot
    smuggle prompt injection or secrets into automated sample runs or public `/way/[id]` previews.
    """
    if not body_md:
        return {}
    m = re.search(r"(?im)^##\s+Examples?\s*$\n([\s\S]*?)(?=^##\s+|\Z)", body_md)
    if not m:
        return {}
    from app.services.screening import redact_document_text
    from app.services.trace_redaction import PERSONAL_DATA_PATTERNS
    from app.services.untrusted import scan_for_injection

    personal = {label for label, _ in PERSONAL_DATA_PATTERNS}
    out: dict[str, str] = {}
    for line in m.group(1).splitlines():
        kv = re.match(r"^\s*[-*]\s+([^:]{1,80}):\s*(.+?)\s*$", line)
        if not kv:
            continue
        label, val = kv.group(1).strip(), kv.group(2).strip()
        if not val or scan_for_injection(val):
            continue
        redacted, found = redact_document_text(val)
        if any(lbl not in personal for lbl in found):
            continue
        out[label] = redacted[:4000]
        slug = _slug(label)
        if slug and slug not in out:
            out[slug] = redacted[:4000]
    return out


def _sanitize_generated(got: dict) -> dict:
    """Drop any LLM-synthesized sample value that looks like a prompt injection."""
    from app.services.untrusted import scan_for_injection

    cleaned = dict(got)
    if isinstance(cleaned.get("task"), str) and scan_for_injection(cleaned["task"]):
        cleaned["task"] = ""
    if isinstance(cleaned.get("document"), str) and scan_for_injection(cleaned["document"]):
        cleaned["document"] = ""
    if isinstance(cleaned.get("inputs"), dict):
        cleaned["inputs"] = {
            k: v for k, v in cleaned["inputs"].items()
            if not (isinstance(v, str) and scan_for_injection(v))
        }
    return cleaned


def _sanitize_example_value(val: str) -> Optional[str]:
    """Screen a single author-supplied example value for prompt injection and non-PII secrets."""
    text = (val or "").strip()
    if not text:
        return None
    from app.services.screening import redact_document_text
    from app.services.trace_redaction import PERSONAL_DATA_PATTERNS
    from app.services.untrusted import scan_for_injection

    if scan_for_injection(text):
        return None
    personal = {label for label, _ in PERSONAL_DATA_PATTERNS}
    redacted, found = redact_document_text(text)
    if any(lbl not in personal for lbl in found):
        return None
    return redacted[:4000]


def example_inputs_for_way(way: dict) -> dict[str, str]:
    """Collect sanitized example inputs from both `body_md` (`## Example`) and structured `steps[*].inputs[*].example`."""
    out = parse_example_inputs(str(way.get("body_md") or ""))
    steps = way.get("steps") or []
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except ValueError:
            steps = []
    for idx, s in enumerate(steps if isinstance(steps, list) else [], start=1):
        if not isinstance(s, dict):
            continue
        order = int(s.get("order") or s.get("step_order") or idx)
        coord = str(s.get("coord") or order).strip().lower()
        step_ex = _sanitize_example_value(str(s.get("example_response") or ""))
        if step_ex:
            out.setdefault(f"step_{coord}", step_ex)
            title = str(s.get("title") or "").strip()
            if title:
                out.setdefault(title, step_ex)
                out.setdefault(_slug(title), step_ex)
        for inp in s.get("inputs") or []:
            if isinstance(inp, str):
                continue
            if not isinstance(inp, dict):
                continue
            ex = _sanitize_example_value(str(inp.get("example") or ""))
            if not ex:
                continue
            name = str(inp.get("key") or inp.get("name") or "").strip()
            label = str(inp.get("label") or "").strip()
            if name:
                out.setdefault(f"{order}.{name}", ex)
                out.setdefault(name, ex)
            if label:
                out.setdefault(label, ex)
                slug = _slug(label)
                if slug:
                    out.setdefault(slug, ex)
    return out


async def generate(way: dict, measure: str, size: float, *, seed: int = 0, use_example: bool = False,
                   include_example_hint: bool = True, complete: Any = None) -> dict:
    """One example/pricing input:
    - When `use_example=True`, uses the creator's sanitized example inputs directly (falling back to LLM synthesis
      only for any missing fields).
    - When `include_example_hint=False`, generates completely independent realistic inputs WITHOUT the creator's
      examples so pricing & judging test generalizability without overfitting.
    """
    if complete is None:
        from app.submissions.review import complete
    from app.services.untrusted import wrap_untrusted

    decl = declared_inputs(way)
    example = example_inputs_for_way(way) if (use_example or include_example_hint) else {}
    matched_example: dict[str, str] = {}
    if example:
        for d in decl:
            bare = d["key"].split(".", 1)[-1]
            val = (
                example.get(d["key"])
                or example.get(bare)
                or example.get(d["label"])
                or example.get(_slug(d["label"]))
            )
            if val:
                matched_example[d["key"]] = val

    if use_example and matched_example:
        missing_required = [d for d in decl if d.get("required", True) and d["key"] not in matched_example]
        if not missing_required:
            parts = [
                f"{d['label']}: {matched_example[d['key']]}"
                for d in decl
                if d["key"] in matched_example and matched_example[d["key"]]
            ]
            way_name = str(way.get("name") or "this Way").strip()
            task_text = f"Run {way_name} with the provided inputs. " + "; ".join(parts)
            return {
                "task": task_text[:2000],
                "inputs": dict(matched_example),
                "document": "",
                "_author_example": True,
            }

    example_hint = (
        f"\nAuthor-supplied sanitized example inputs (stay 100% consistent with this exact domain/course/entity; do NOT invent a different university, company, or topic, and leave optional inputs empty unless needed): {json.dumps(matched_example)}\n"
        if (include_example_hint and matched_example) else ""
    )
    variation_line = (
        "Keep every missing field consistent with the author-supplied example above; leave optional fields empty."
        if (use_example and matched_example)
        else f"Variation #{seed}: make it different from other samples (another industry, tone or situation)."
    )
    ask = (f"The size is counted in {measure}; this sample should be about {size:g} {measure}.\n"
           f"Declared input keys: {json.dumps(decl)}\n"
           f"{example_hint}"
           f"{variation_line}")
    messages = [{"role": "system", "content": GEN_PROMPT},
                {"role": "user", "content": wrap_untrusted(_way_text(way), label="way") + "\n\n" + ask}]
    answer, _model = await complete(messages, json_mode=True, max_tokens=2500)
    try:
        got = json.loads(answer)
    except ValueError:
        got = {}
    got = _sanitize_generated(got if isinstance(got, dict) else {})
    if (use_example or seed == 0) and matched_example:
        req_keys = {d["key"] for d in decl if d.get("required", True)}
        merged_inputs = {
            k: v for k, v in (got.get("inputs") or {}).items()
            if k in req_keys and str(v or "").strip()
        }
        merged_inputs.update(matched_example)
        got["inputs"] = merged_inputs
        got["_author_example"] = True
        if not got.get("task"):
            got["task"] = next(iter(matched_example.values()))
    return got


def _pad_words(text: str, words: int, rng: random.Random) -> str:
    """Repeat a document's paragraphs, shuffled, until it has about `words` words (cost follows length)."""
    paras = [p for p in (text or "").split("\n") if p.strip()] or ["(no document)"]
    out, n = [], 0
    while n < words:
        p = paras[rng.randrange(len(paras))]
        out.append(p)
        n += len(p.split())
    return "\n\n".join(out)


def _b64(data: bytes, name: str) -> dict:
    return {"name": name, "b64": base64.b64encode(data).decode("ascii")}


def materialise(measure: str, size: float, got: dict, way: dict, *, seed: int = 0) -> tuple[str, dict]:
    """(task text, step_inputs incl. run-wide files "0.fileN") reaching about `size` in `measure`."""
    rng = random.Random(seed)
    task = str(got.get("task") or "Please run this on the attached input.").strip()
    inputs = got.get("inputs") if isinstance(got.get("inputs"), dict) else {}
    is_author_example = bool(got.get("_author_example"))
    doc = str(got.get("document") or "")
    supplied: dict[str, Any] = {}
    decl = declared_inputs(way)
    decl_by_key = {d["key"]: d for d in decl}
    file_keys = [d["key"] for d in decl if d["type"] in ("file", "files", "upload", "document")]
    for d in decl:
        if d["key"] not in file_keys:
            raw_val = str(inputs.get(d["key"]) or "").strip()
            if raw_val:
                supplied[d["key"]] = raw_val[:4000]
            elif d.get("required", True):
                supplied[d["key"]] = task[:4000]

    # When the author provided an explicit example for a declared file input, materialize that exact
    # sanitized text as the attached file instead of replacing it with LLM-padded filler.
    remaining_file_keys: list[str] = []
    for k in file_keys:
        ex_val = str(inputs.get(k) or "").strip()
        if is_author_example and ex_val:
            bare = k.split(".", 1)[-1]
            supplied[k] = _b64(ex_val.encode("utf-8"), f"{bare}.md")
        elif not is_author_example or decl_by_key.get(k, {}).get("required", True):
            remaining_file_keys.append(k)

    files: list[dict] = []
    if not (is_author_example and not remaining_file_keys):
        if measure == "words":
            target = max(0, int(size) - len(task.split()))
            if target > 40:
                files.append(_b64(_pad_words(doc or task, target, rng).encode(), "brief.md"))
        elif measure == "pages":
            files.append(_b64(_pad_words(doc or task, int(size * WORDS_PER_PAGE), rng).encode(), "document.md"))
        elif measure == "files":
            for i in range(int(size)):
                files.append(_b64(_pad_words(doc or task, 300, random.Random(seed * 100 + i)).encode(), f"file{i + 1}.md"))
        elif measure == "rows":
            header = [str(x) for x in (got.get("csv_header") or ["name", "value"])]
            base = [r for r in (got.get("csv_rows") or []) if isinstance(r, list)] or [["a", "1"]]
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(header)
            for i in range(int(size)):
                row = list(base[i % len(base)])
                row = [f"{c} {i + 1}" if j == 0 else c for j, c in enumerate(row)]
                w.writerow(row)
            files.append(_b64(buf.getvalue().encode(), "data.csv"))
        elif measure == "items":
            items = [str(x) for x in (got.get("items") or []) if str(x).strip()] or [task]
            task = task + "\n" + "\n".join(items[i % len(items)] for i in range(int(size)))

    # A declared file input takes the first file; the rest are run-wide attachments.
    # Never stuff an incompatible generated file (e.g. a synthetic `data.csv`) into an optional file input
    # whose `accept` list excludes that extension.
    for k in remaining_file_keys:
        if not files:
            break
        meta = decl_by_key.get(k, {})
        accept = str(meta.get("accept") or "").lower()
        cand_name = str(files[0].get("name") or "").lower()
        cand_ext = "." + cand_name.rsplit(".", 1)[-1] if "." in cand_name else ""
        if not meta.get("required", True) and accept and cand_ext and cand_ext not in accept:
            continue
        supplied[k] = files.pop(0)
    for i, f in enumerate(files):
        supplied[f"0.file{i + 1}"] = f
    if is_author_example:
        supplied["_source"] = "author_example"
    return task, supplied


async def _spent(pool: Any, run_id: str) -> float:
    v = await pool.fetchval("SELECT coalesce(sum(estimated_cost), 0) FROM llm_spend WHERE run_id = $1::uuid", run_id)
    return float(v or 0) * way_tiers.inr_per_usd()


async def run(pool: Any, ref: str, *, per_size: int = 1, budget_rupees: float = DEFAULT_BUDGET_RUPEES,
              complete: Any = None, start: Any = None) -> dict:
    """Run the samples for one Way version, smallest size first, and stop at the budget. -> a report."""
    from app.execution import way_runs
    from app.services.procedure_billing import procedure_row

    if start is None:
        start = way_runs.start
    report_fn, get_fn = way_runs.report, way_runs.get
    head = await procedure_row(pool, ref)
    if head is None:
        raise LookupError(f"no active Way {ref}")
    row = await pool.fetchrow(
        "SELECT id::text AS id, name, goal, steps, body_md FROM procedures WHERE id = $1::uuid",
        head["id"],
    )
    way = dict(row)
    if isinstance(way["steps"], str):
        way["steps"] = json.loads(way["steps"])
    # Hydrate declared step inputs (including author-supplied `example` values) from `goal_submission_steps`,
    # because `procedures.steps` only stores lightweight subprocedure references for submitted Ways.
    try:
        sub_steps = await pool.fetch(
            """SELECT s.step_order AS "order", s.step_coord AS coord, s.kind, s.title,
                      s.description, s.prompt, s.inputs
                 FROM goal_submission_steps s
                 JOIN goal_submissions g ON g.id = s.submission_id
                WHERE g.parent_procedure_id = $1::uuid
                ORDER BY s.step_order""",
            head["id"],
        )
        if sub_steps:
            by_order: dict[int, dict] = {}
            for ss in sub_steps:
                d = dict(ss)
                if isinstance(d.get("inputs"), str):
                    try:
                        d["inputs"] = json.loads(d["inputs"])
                    except ValueError:
                        d["inputs"] = []
                by_order[int(d["order"])] = d
            merged_steps: list[dict] = []
            for idx, st in enumerate(way["steps"] if isinstance(way["steps"], list) else [], start=1):
                if not isinstance(st, dict):
                    continue
                ord_num = int(st.get("order") or st.get("step_order") or idx)
                extra = by_order.get(ord_num)
                if extra:
                    merged_steps.append({
                        **st,
                        "inputs": extra.get("inputs") or st.get("inputs") or [],
                        "description": extra.get("description") or st.get("description") or "",
                        "prompt": extra.get("prompt") or st.get("prompt") or "",
                        "coord": extra.get("coord") or st.get("coord"),
                    })
                else:
                    merged_steps.append(st)
            if merged_steps:
                way["steps"] = merged_steps
            elif by_order:
                way["steps"] = [by_order[k] for k in sorted(by_order)]
    except Exception:  # noqa: BLE001 -- older test fakes without goal_submission_steps
        pass
    measure = await way_tiers.measure_for(pool, way)
    # Samples left "running"/"queued" by a process that died (one at a time per Way, so none of them is still live).
    await pool.execute("UPDATE way_runs SET status = 'cancelled', finished_at = now(), error = 'sample run: abandoned' "
                       "WHERE procedure_row_id = $1::uuid AND owner_id = $2 AND status IN ('running', 'queued')",
                       way["id"], SAMPLE_OWNER)
    spent, report = 0.0, []
    # Two-pass pricing & example pipeline:
    #   Pass 1 (`author_example`): runs using the creator's submitted example inputs -> produces the live Example output on /way/[id].
    #   Pass 2 (`synthetic`):      runs WITHOUT the creator's examples (independent realistic inputs) -> verifies generalizability & measures cost.
    sizes = plan_sizes(measure)
    base_size = sizes[0] if sizes else 1.0
    second_size = sizes[1] if len(sizes) > 1 else base_size
    plan = [
        ("author_example", base_size, True, True),
        ("synthetic", second_size, False, False),
    ]
    for run_idx, (run_mode, size, use_example, include_example_hint) in enumerate(plan):
        for k in range(per_size):
            if spent >= budget_rupees:
                report.append({"mode": run_mode, "size": size, "skipped": "budget reached"})
                continue
            seed = (run_idx + 1) * 100 + k

            def progress(event: dict, _size: float = size) -> None:
                log.warning("sample %s %g %s: %s", way["id"][:8], _size, measure,
                            {k: event.get(k) for k in ("type", "order", "title", "status") if event.get(k) is not None})

            try:
                got = await generate(
                    way,
                    measure,
                    size,
                    seed=seed,
                    use_example=use_example,
                    include_example_hint=include_example_hint,
                    complete=complete,
                )
                task, supplied = materialise(measure, size, got, way, seed=seed)
                # on_progress keeps the run in the foreground: without it a Way that wants a sandbox is handed to a
                # background task and start() returns "running", which a sample would mistake for a finished attempt.
                async def one() -> dict:
                    first = await start(pool, way["id"], owner_id=SAMPLE_OWNER, input=task, mode="headless",
                                        step_inputs=supplied, purpose="sample", on_progress=progress,
                                        cost_cap=max(1.0, budget_rupees - spent))   # cannot overshoot the budget
                    return await _drive(pool, way, first, task, complete=complete, report=report_fn, get=get_fn)

                result = await asyncio.wait_for(one(), _sample_timeout_s(way))
            except Exception as exc:  # noqa: BLE001 -- one bad sample must not stop the rest
                log.warning("sample run %s (%s) at %s %s did not finish", way["id"], run_mode, size, measure, exc_info=True)
                if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
                    try:
                        await pool.execute(
                            "UPDATE way_runs SET status = 'cancelled', finished_at = now(), error = 'sample run: timed out' "
                            "WHERE procedure_row_id = $1::uuid AND owner_id = $2 AND status IN ('running', 'queued')",
                            way["id"], SAMPLE_OWNER)
                    except Exception:  # noqa: BLE001
                        log.warning("could not stop the timed-out sample", exc_info=True)
                report.append({"mode": run_mode, "size": size, "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
                continue
            rid = str(result.get("run_id") or result.get("id"))
            cost = await _spent(pool, rid)
            spent += cost
            status = result.get("status")
            if status not in ("done", "failed", "cancelled"):
                # Waiting on a person or a session: a sample cannot answer, so it ends here (its cost still counts).
                await pool.execute("UPDATE way_runs SET status = 'cancelled', finished_at = now(), "
                                   "error = 'sample run: stopped where it needed a person' WHERE id = $1::uuid", rid)
                status = "stopped (needed a person)"
            report.append({"mode": run_mode, "size": size, "run_id": rid, "status": status, "cost_rupees": round(cost, 4),
                           "error": (result.get("error") or "")[:200]})
    tiers = await way_tiers.recompute(pool, way["id"], way=way)
    return {"way": way["name"], "row_id": way["id"], "measure": measure, "spent_rupees": round(spent, 2),
            "budget_rupees": budget_rupees, "runs": report, "tiers": tiers}


def main() -> None:
    import argparse
    import os

    ap = argparse.ArgumentParser()
    ap.add_argument("--way", required=True)
    ap.add_argument("--per-size", type=int, default=1)
    ap.add_argument("--budget", type=float, default=DEFAULT_BUDGET_RUPEES, help="rupees")
    args = ap.parse_args()

    async def go() -> None:
        from app.db.session import create_pool       # the server's pool: JSON codec, pooler-safe statements

        # Run from a laptop, a pooled connection left idle through a long model call is dropped silently by the
        # network, and the next query on it hangs for the 5-minute command timeout (2026-12-04). Close idle ones fast.
        pool = await create_pool(os.environ["DATABASE_URL"], min_size=0, max_size=4,
                                 max_inactive_connection_lifetime=20)
        try:
            # Wire the server's tool gateway so `[tool]` steps (e.g. exa/web_search_exa) work from CLI runs too.
            try:
                from app.mcp_server import server as _mcp_srv

                _mcp_srv._LIFESPAN_STATE["pool"] = pool
            except Exception:  # noqa: BLE001 -- best-effort in minimal environments
                log.warning("sample_runs CLI: could not attach MCP tool gateway", exc_info=True)
            out = await run(pool, args.way, per_size=args.per_size, budget_rupees=args.budget)
            print(json.dumps(out, indent=2, default=str), flush=True)
        finally:
            await pool.close()

    asyncio.run(go())


if __name__ == "__main__":
    main()
