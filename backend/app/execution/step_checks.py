"""Per-step "done when" rules: code checks a step's output must pass before the run moves on.

docs/blinkit/marketplace_pricing_and_quality.md §5.1. The first layer of quality checking: cheap, deterministic, and
run after every automated step. A step that fails is run once more with what failed; a second failure fails the run
(and the purchase rules in procedure_billing apply: a retry, then a refund).

Two sources of rules:

* BUILT-IN, on every automated step of every Way, no drafting needed: the output is not empty, is not a refusal,
  has no placeholders, and every file the step declares (`produces`) was made.
* DRAFTED per step (`way_step_checks`, db/233), by a model at review time or by the backfill. A drafted rule starts in
  SHADOW: evaluated and recorded, never enforced, so a wrong rule cannot fail a good run. It becomes ACTIVE after it
  held on PROMOTE_AFTER successful runs without breaking, and is RETIRED if it breaks on RETIRE_AFTER runs that
  otherwise succeeded (a rule that fails good outputs is the rule's fault).

Rules are data, never code: a small closed set of types, each with bounded parameters (RULE_TYPES).
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Iterable, Optional

log = logging.getLogger(__name__)

PROMOTE_AFTER = 5           # successful runs a shadow rule must hold on before it is enforced
RETIRE_AFTER = 2            # successful runs it may break on before it is dropped
MAX_RULES = 6               # drafted rules per step

# A refusal or a non-answer, in the first ~300 characters (a long answer that quotes "I can't" later is fine).
_REFUSAL = re.compile(
    r"^\W*(i\s*(?:am|'m)\s*(?:sorry|unable|not able)|i\s*can(?:no|')t|i\s*cannot|as an ai\b|unfortunately,? i\b|"
    r"i\s*do(?:n't| not) have (?:access|the ability))", re.I)
_PLACEHOLDER = re.compile(
    r"(\blorem ipsum\b|\b(?:TODO|TBD|FIXME|XXX)\b|\[insert [^\]]{0,40}\]|<insert [^>]{0,40}>|"
    r"\{\{[^}]{0,40}\}\}|\bplaceholder text\b)", re.I)
# Models occasionally leak a raw XML tool-call block as plain text instead of invoking the tool; catching it here
# triggers the step's automatic retry instead of saving `<tool_call>...</tool_call>` as the user's finished output.
_RAW_TOOL_CALL = re.compile(r"<\s*tool_call\b|</\s*tool_call\s*>|<\s*function_call\b", re.I)
_URL = re.compile(r"https?://[^\s)\]>'\"]+")
_ITEM = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+\S", re.M)
_HEADING = re.compile(r"^\s{0,3}(?:#{1,6}\s+|\*\*)(.+?)(?:\*\*)?\s*$", re.M)

# type -> (parameter kind, bounds). The model may only draft these; anything else is dropped.
RULE_TYPES: dict[str, tuple[str, Any]] = {
    "min_words":    ("int", (1, 20000)),
    "max_words":    ("int", (10, 100000)),
    "has_sections": ("list", 12),          # headings or labelled parts the output must contain
    "min_links":    ("int", (1, 200)),     # URLs (sources) cited
    "min_items":    ("int", (1, 200)),     # bullet or numbered items
    "format":       ("enum", ("json", "csv", "markdown_table")),
    "mentions":     ("list", 8),           # fixed terms the step must always cover (not the person's own inputs)
}


# --------------------------------------------------------------------------------------------------- evaluating

def _words(text: str) -> int:
    return len(re.findall(r"\w+", text))


def _sections_missing(text: str, wanted: Iterable[str]) -> list[str]:
    heads = [h.strip().lower() for h in _HEADING.findall(text)]
    # LaTeX: \section{Introduction}, \subsection*{...}, \begin{abstract}; HTML: <h2>Risks</h2>.
    heads += [h.strip().lower() for h in re.findall(r"\\(?:sub)*section\*?\{([^}]*)\}", text)]
    heads += [h.strip().lower() for h in re.findall(r"\\begin\{(abstract)\}", text)]
    heads += [re.sub(r"<[^>]+>", "", h).strip().lower() for h in re.findall(r"<h[1-6][^>]*>(.*?)</h[1-6]>", text, re.S)]
    low = text.lower()
    missing = []
    for w in wanted:
        k = str(w).strip().lower()
        if not k:
            continue
        # A heading that contains it, or a line that starts with it as a label ("Risks:", "TAM -").
        if not any(k in h for h in heads) and not re.search(rf"(?m)^\W*{re.escape(k)}\b", low):
            missing.append(str(w))
    return missing


def _format_ok(text: str, fmt: str) -> bool:
    body = text.strip()
    fence = re.search(r"```(?:\w+)?\n(.*?)```", body, re.S)
    if fence:
        body = fence.group(1).strip()
    if fmt == "json":
        try:
            json.loads(body)
            return True
        except ValueError:
            return False
    if fmt == "csv":
        rows = [r for r in body.splitlines() if r.strip()]
        return len(rows) >= 2 and len({r.count(",") for r in rows[:20]}) == 1 and rows[0].count(",") >= 1
    if fmt == "markdown_table":
        return bool(re.search(r"(?m)^\s*\|.+\|\s*$\n^\s*\|?\s*:?-{3,}", body))
    return True


def check_one(rule: dict, text: str) -> Optional[str]:
    """None when the rule holds, else a short reason a person (and the step's retry) can act on."""
    t, v = rule.get("type"), rule.get("value")
    if t == "min_words" and _words(text) < int(v):
        return f"it has {_words(text)} words; at least {v} are needed"
    if t == "max_words" and _words(text) > int(v):
        return f"it has {_words(text)} words; at most {v} are allowed"
    if t == "has_sections":
        missing = _sections_missing(text, v or [])
        if missing:
            return "it is missing these parts: " + ", ".join(missing)
    if t == "min_links":
        n = len(set(_URL.findall(text)))
        if n < int(v):
            return f"it cites {n} source link(s); at least {v} are needed"
    if t == "min_items":
        n = len(_ITEM.findall(text))
        if n < int(v):
            return f"it lists {n} item(s); at least {v} are needed"
    if t == "format" and not _format_ok(text, str(v)):
        return f"it is not valid {str(v).replace('_', ' ')}"
    if t == "mentions":
        low = text.lower()
        missing = [m for m in (v or []) if str(m).strip() and str(m).strip().lower() not in low]
        if missing:
            return "it does not cover: " + ", ".join(missing)
    return None


def builtin_failures(step: dict, text: str, files: Optional[list] = None) -> list[str]:
    """The checks every model-written step gets (a prompt or fetch step; a script or tool answer may rightly be short).
    The file check runs only when the step's files are known (`files` is not None)."""
    out: list[str] = []
    if step.get("kind") not in ("prompt", "fetch"):
        return out
    body = (text or "").strip()
    if not re.search(r"\w", body) and not files:
        out.append("the output is empty")
        return out
    if _REFUSAL.search(body[:300]):
        out.append("the output refuses or says it cannot do the step instead of doing it")
    if _RAW_TOOL_CALL.search(body):
        out.append("the output contains a raw <tool_call> tag instead of the finished result; run the tool and write the final answer")
    if m := _PLACEHOLDER.search(body):
        out.append(f"the output still has a placeholder ({m.group(0)[:40]})")
    wanted = step.get("produces")
    if wanted and files is not None:
        names = wanted if isinstance(wanted, list) else [wanted]
        made = {str(f.get("name")) for f in (files or []) if isinstance(f, dict)}
        missing = [n for n in names if isinstance(n, str) and n not in made]
        if missing:
            out.append("these files were not made: " + ", ".join(missing))
    return out


def evaluate(step: dict, text: str, files: Optional[list] = None) -> dict:
    """-> {"passed": bool, "failed": [reasons that count], "shadow": [{rule, reason}] for shadow rules that broke,
    "held": [ids of shadow rules that held]}. Only built-in and active rules decide `passed`."""
    failed = builtin_failures(step, text, files)
    shadow, held = [], []
    for rule in step.get("checks") or []:
        why = check_one(rule, text or "")
        if rule.get("state") == "active":
            if why:
                failed.append(why)
        elif rule.get("state") == "shadow":
            if why:
                shadow.append({"id": rule.get("id"), "reason": why})
            else:
                held.append(rule.get("id"))
    return {"passed": not failed, "failed": failed, "shadow": shadow, "held": held}


def retry_prompt(step: dict, failed: list[str]) -> dict:
    """The same step, told what its last attempt got wrong. The stored plan is untouched."""
    fix = ("Your previous attempt at this step was rejected by its checks: " + "; ".join(failed)
           + ". Do the whole step again and make sure the new answer passes them.")
    return {**step, "prompt": f"{step.get('prompt') or ''}\n\n{fix}".strip(), "_check_retry": True}


# --------------------------------------------------------------------------------------------------- storage

async def attach(pool: Any, plan: list[dict]) -> list[dict]:
    """Put each step's drafted rules (shadow and active) on the run's plan. Best-effort: no table, no rules."""
    ids = sorted({str(s["way"]) for s in plan if s.get("way") and s.get("kind") != "human"})
    if not ids or pool is None:
        return plan
    try:
        rows = await pool.fetch(
            "SELECT procedure_row_id::text AS way, rules FROM way_step_checks WHERE procedure_row_id = ANY($1::uuid[])",
            ids)
    except Exception:  # noqa: BLE001 -- before db/233, or a read error: the built-ins still apply
        log.debug("step checks: none attached", exc_info=True)
        return plan
    by_way = {r["way"]: _rules(r["rules"]) for r in rows}
    for s in plan:
        rules = [r for r in by_way.get(str(s.get("way")), []) if r.get("state") in ("shadow", "active")]
        if rules:
            s["checks"] = rules
    return plan


def _rules(raw: Any) -> list[dict]:
    while isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    return [r for r in raw or [] if isinstance(r, dict)]


async def record(pool: Any, run: dict) -> None:
    """A run finished `done`: count, per drafted rule, whether it held or broke on this good run, then promote a shadow
    rule that has held long enough and retire one that keeps breaking. Best-effort."""
    if pool is None or run.get("status") != "done":
        return
    tallies: dict[str, dict[str, set]] = {}
    for o in run.get("outputs") or []:
        c = o.get("checks") if isinstance(o, dict) else None
        way = o.get("way") if isinstance(o, dict) else None
        if not c or not way:
            continue
        t = tallies.setdefault(str(way), {"held": set(), "broke": set()})
        t["held"].update(i for i in c.get("held") or [] if i)
        t["broke"].update(s.get("id") for s in c.get("shadow") or [] if s.get("id"))
    for way, t in tallies.items():
        try:
            async with pool.acquire() as conn, conn.transaction():
                raw = await conn.fetchval(
                    "SELECT rules FROM way_step_checks WHERE procedure_row_id = $1::uuid FOR UPDATE", way)
                rules = _rules(raw)
                changed = False
                for r in rules:
                    if r.get("state") != "shadow":
                        continue
                    if r.get("id") in t["held"]:
                        r["held"] = int(r.get("held") or 0) + 1
                        changed = True
                    if r.get("id") in t["broke"]:
                        r["broke"] = int(r.get("broke") or 0) + 1
                        changed = True
                    if int(r.get("broke") or 0) >= RETIRE_AFTER:
                        r["state"] = "retired"
                    elif int(r.get("held") or 0) >= PROMOTE_AFTER and not int(r.get("broke") or 0):
                        r["state"] = "active"
                if changed:
                    await conn.execute(
                        "UPDATE way_step_checks SET rules = $2::text::jsonb, updated_at = now() WHERE procedure_row_id = $1::uuid",
                        way, json.dumps(rules))
        except Exception:  # noqa: BLE001 -- bookkeeping must never touch the run
            log.warning("step checks: could not record run %s for %s", run.get("id"), way, exc_info=True)


# --------------------------------------------------------------------------------------------------- drafting

DRAFT_PROMPT = """You write the "done when" checks for ONE step of a procedure. A program (not a person) will check \
every future output of this step against them, so each check must hold for ANY good answer, whatever the user's \
own input was.

Allowed checks (use only these; at most 6; fewer is better; none is fine):
- {"type": "min_words", "value": <int>}           the answer is at least this long
- {"type": "max_words", "value": <int>}           the step asks for something brief
- {"type": "has_sections", "value": [<str>, ...]} parts the step explicitly asks for, by the step's own names
- {"type": "min_links", "value": <int>}           the step asks for cited sources
- {"type": "min_items", "value": <int>}           the step asks for a list of at least N things
- {"type": "format", "value": "json"|"csv"|"markdown_table"}  the step asks for that format
- {"type": "mentions", "value": [<str>, ...]}     fixed terms the step itself requires (never the user's topic)

Only write a check the step's own text clearly asks for. Be lenient with numbers (a minimum well below what a good \
answer has). Never check facts, opinions, or anything that depends on the user's input.

Answer with JSON only: {"checks": [...]}"""


def clean_drafted(raw: Any) -> list[dict]:
    """Keep only well-formed rules of the allowed types, with bounded values; give each an id and SHADOW state."""
    items = raw.get("checks") if isinstance(raw, dict) else raw
    out: list[dict] = []
    seen: set[str] = set()
    for i, r in enumerate(items if isinstance(items, list) else []):
        if not isinstance(r, dict) or r.get("type") not in RULE_TYPES:
            continue
        kind, bound = RULE_TYPES[r["type"]]
        v = r.get("value")
        if kind == "int":
            try:
                v = int(v)
            except (TypeError, ValueError):
                continue
            if not bound[0] <= v <= bound[1]:
                continue
        elif kind == "list":
            if not isinstance(v, list):
                continue
            v = [str(x).strip()[:80] for x in v if str(x).strip()][:bound]
            if not v:
                continue
        elif kind == "enum" and v not in bound:
            continue
        key = f"{r['type']}:{json.dumps(v, sort_keys=True)}"
        if key in seen:
            continue
        seen.add(key)
        out.append({"id": f"r{len(out) + 1}", "type": r["type"], "value": v, "state": "shadow", "held": 0, "broke": 0})
        if len(out) >= MAX_RULES:
            break
    return out


async def draft(step: dict, *, complete: Any = None) -> list[dict]:
    """A model drafts the rules for one step from its own text. -> clean rules (possibly none)."""
    if complete is None:
        from app.submissions.review import complete
    from app.services.untrusted import wrap_untrusted

    text = "\n".join(x for x in (
        f"Title: {step.get('title') or ''}",
        f"Instruction: {step.get('prompt') or step.get('instruction') or step.get('description') or ''}",
        f"Files it must produce: {step.get('produces')}" if step.get("produces") else "") if x)
    messages = [{"role": "system", "content": DRAFT_PROMPT},
                {"role": "user", "content": wrap_untrusted(text[:6000], label="procedure-step")}]
    answer, _model = await complete(messages, json_mode=True, max_tokens=600)
    try:
        return clean_drafted(json.loads(answer))
    except ValueError:
        return []


async def draft_for_ways(pool: Any, way_rows: list[dict], *, complete: Any = None, replace: bool = False) -> int:
    """Draft and store rules for each one-step Way given as {id, steps}.
    Slice 33.1: Batches all eligible automated steps of a submission into 1 single JSON LLM call
    (instead of N sequential calls) and skips steps that already declare an explicit check."""
    eligible: list[tuple[str, dict]] = []
    for w in way_rows:
        steps = w.get("steps")
        if isinstance(steps, str):
            steps = json.loads(steps)
        step = next((s for s in steps or [] if isinstance(s, dict)), None)
        if step is None or step.get("actor") == "human" or step.get("subprocedure_ref"):
            continue
        if step.get("check_expr") or step.get("assert"):
            continue
        if not replace and await pool.fetchval(
                "SELECT 1 FROM way_step_checks WHERE procedure_row_id = $1::uuid", str(w["id"])):
            continue
        prompt = step.get("prompt") or (step.get("binding") or {}).get("parameters", {}).get("prompt")
        eligible.append((str(w["id"]), {**step, "prompt": prompt}))
    if not eligible:
        return 0

    if len(eligible) == 1:
        wid, st = eligible[0]
        try:
            rules = await draft(st, complete=complete)
        except Exception:  # noqa: BLE001
            log.warning("step checks: drafting failed for %s", wid, exc_info=True)
            return 0
        await pool.execute(
            "INSERT INTO way_step_checks (procedure_row_id, rules, drafted_by) VALUES ($1::uuid, $2::text::jsonb, 'model') "
            "ON CONFLICT (procedure_row_id) DO UPDATE SET rules = EXCLUDED.rules, drafted_by = EXCLUDED.drafted_by, "
            "updated_at = now()", wid, json.dumps(rules))
        return 1

    # Single batched LLM call for all eligible steps in this Way.
    if complete is None:
        from app.submissions.review import complete as _complete
        complete = _complete
    from app.services.untrusted import wrap_untrusted

    batch_items = [
        {
            "id": wid,
            "title": str(st.get("title") or "")[:200],
            "instruction": str(st.get("prompt") or st.get("instruction") or st.get("description") or "")[:1500],
            "produces": st.get("produces") or None,
        }
        for wid, st in eligible
    ]
    batch_prompt = (
        DRAFT_PROMPT
        + '\n\nYou are given a JSON list of steps. Return ONE JSON object mapping each step `"id"` '
          "to its drafted rule list (same schema as above)."
    )
    messages = [
        {"role": "system", "content": batch_prompt},
        {"role": "user", "content": wrap_untrusted(json.dumps(batch_items, ensure_ascii=False)[:18000], label="procedure-steps")},
    ]
    try:
        answer, _model = await complete(messages, json_mode=True, max_tokens=min(4096, 350 * len(eligible)))
        parsed = json.loads(answer)
    except Exception:  # noqa: BLE001
        log.warning("step checks: batched drafting failed for %d steps", len(eligible), exc_info=True)
        return 0
    if not isinstance(parsed, dict):
        return 0
    n = 0
    for wid, _st in eligible:
        raw_rules = parsed.get(wid)
        rules = clean_drafted(raw_rules) if raw_rules is not None else []
        await pool.execute(
            "INSERT INTO way_step_checks (procedure_row_id, rules, drafted_by) VALUES ($1::uuid, $2::text::jsonb, 'model') "
            "ON CONFLICT (procedure_row_id) DO UPDATE SET rules = EXCLUDED.rules, drafted_by = EXCLUDED.drafted_by, "
            "updated_at = now()", wid, json.dumps(rules))
        n += 1
    return n


async def draft_for_submission(pool: Any, submission_id: str) -> int:
    """Every automated step of a published submission gets drafted rules (its one-step Ways)."""
    rows = await pool.fetch(
        "SELECT p.id::text AS id, p.steps FROM goal_submission_steps s JOIN procedures p ON p.id = s.procedure_row_id "
        "WHERE s.submission_id = $1::uuid AND s.kind = 'automated'", str(submission_id))
    return await draft_for_ways(pool, [dict(r) for r in rows])


_TASKS: set = set()


def draft_soon(pool: Any, submission_id: str) -> None:
    """Draft a just-published submission's rules in the background; never blocks publishing. Off with STEP_CHECKS=off
    (the tests set it, so no model is called)."""
    import asyncio
    import os

    if os.environ.get("STEP_CHECKS", "on").lower() == "off":
        return

    async def run() -> None:
        try:
            await draft_for_submission(pool, submission_id)
        except Exception:  # noqa: BLE001 -- the built-in checks still apply; the backfill can try again
            log.warning("step checks: drafting for submission %s failed", submission_id, exc_info=True)

    try:
        task = asyncio.get_running_loop().create_task(run())
    except RuntimeError:
        return
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


async def backfill(pool: Any, *, limit: int = 500) -> int:
    """Draft rules for every published submission step that has none yet."""
    rows = await pool.fetch(
        "SELECT p.id::text AS id, p.steps FROM goal_submission_steps s "
        "JOIN goal_submissions g ON g.id = s.submission_id AND g.status IN ('ai_approved', 'approved') "
        "JOIN procedures p ON p.id = s.procedure_row_id "
        "WHERE s.kind = 'automated' AND NOT EXISTS (SELECT 1 FROM way_step_checks c WHERE c.procedure_row_id = p.id) "
        "LIMIT $1", limit)
    return await draft_for_ways(pool, [dict(r) for r in rows])


def main() -> None:
    """python -m app.execution.step_checks --backfill  (drafts rules for published steps that have none)."""
    import argparse
    import asyncio
    import os

    import asyncpg

    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--limit", type=int, default=500)
    args = ap.parse_args()

    async def go() -> None:
        from app.db.session import create_pool

        pool = await create_pool(os.environ["DATABASE_URL"], min_size=1, max_size=2)
        try:
            if args.backfill:
                print("drafted rules for", await backfill(pool, limit=args.limit), "steps")
        finally:
            await pool.close()

    asyncio.run(go())


if __name__ == "__main__":
    main()
