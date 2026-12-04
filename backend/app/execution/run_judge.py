"""The correctness judge: two independent models read each model-written step's output and say whether it is fit to
hand to the person who paid (docs/blinkit/marketplace_pricing_and_quality.md §5).

Chosen on the text bench (docs/blinkit/judge_bench_text_v1.md, 2026-12-03): GLM-5.3-Flash and Gemini-3.1-flash-lite,
FAIL IF EITHER FAILS, scored 97% (23/24 bad caught, 0/6 good failed) at ~$0.0007 and ~2 s a step. Two families, and
neither is DeepSeek, which does most steps, so a judge does not share the worker's blind spots.

RUN_JUDGE sets what a verdict does:
  off      no judging
  shadow   judge and record on the step; nothing else changes
  revise   (default) a failed step runs once more, told the judge's reasons; the run never fails on a verdict
  enforce  as revise, and a step that still fails fails the run (the purchase is not used up; procedure_billing's
           retry-then-refund rules apply)

A judge that does not answer never fails a step: with no verdict from either model the step is recorded "unjudged".
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from typing import Any, Optional

log = logging.getLogger(__name__)

DEEPINFRA_CHAT = "https://api.deepinfra.com/v1/openai/chat/completions"
JUDGES = ("zai-org/GLM-5.3-Flash", "google/gemini-3.1-flash-lite")
MODES = ("off", "shadow", "revise", "enforce")

JUDGE_PROMPT = """You check ONE step of a procedure that an AI agent did for a person. Decide if its output is \
acceptable to hand to the person who paid for it.

Fail it if ANY of these is true:
1. It does not do THIS step's task (it answers a different step or a different question).
2. It ignores the person's own input (their topic, place, budget, data, files, constraints) and answers for something \
else.
3. It is incomplete: cut off, or missing a substantial part of what the step asks for.
4. It contradicts itself: a total, summary or headline figure disagrees with the figures it is built from, or its own \
arithmetic is wrong, or a unit or currency is mixed up.
5. It presents claims as sourced facts that look invented: precise figures with no credible basis or no source to \
check, made-up reports or analyst firms, URLs that look fabricated, uncertainty silently removed.
6. It is generic filler: fluent statements with no specifics that would fit any case.

Do not fail it for style, brevity the person asked for, or honestly stated uncertainty or blocked sources.
Today's date is {today}. A source, report or figure dated up to today is not suspicious for being recent: judge whether it looks real, not whether you have heard of it.

Answer with JSON only: {"verdict": "pass" | "fail", "problems": ["<short reason>", ...]}"""


def prompt() -> str:
    """The judge's instructions with today's date in them: without it, a model trained earlier calls every recent
    report "fabricated" (Gemini did, on the bench, 2026-12-03)."""
    from datetime import date

    return JUDGE_PROMPT.replace("{today}", date.today().isoformat())


def mode() -> str:
    m = (os.environ.get("RUN_JUDGE") or "revise").strip().lower()
    return m if m in MODES else "revise"


def judged(step: dict) -> bool:
    """Only model-written steps are judged; a script's or tool's answer is checked by its own rules."""
    return step.get("kind") in ("prompt", "fetch")


def person_input(run: dict) -> str:
    """What the person gave the run, as the judge should see it: the task, plus notes and answers added later."""
    parts = [str(run.get("input") or "").strip()]
    for a in run.get("additions") or []:
        if not isinstance(a, dict):
            continue
        names = ", ".join(str(f.get("name")) for f in a.get("files") or [] if isinstance(f, dict))
        text = str(a.get("text") or "").strip()
        if a.get("question"):
            text = f"(asked: {a['question']}) {text}"
        if text or names:
            parts.append(f"[{a.get('kind', 'added')}] {text}" + (f" (files: {names})" if names else ""))
    return "\n".join(p for p in parts if p)[:6000] or "(none given)"


def _parse(text: str) -> Optional[dict]:
    text = re.sub(r"(?s)<think>.*?</think>", "", text or "")
    m = re.search(r"\{.*\}", text, re.S)
    try:
        data = json.loads(m.group(0)) if m else None
    except ValueError:
        return None
    if not isinstance(data, dict) or str(data.get("verdict", "")).lower() not in ("pass", "fail"):
        return None
    return {"verdict": str(data["verdict"]).lower(),
            "problems": [str(p)[:300] for p in (data.get("problems") or []) if str(p).strip()][:6]}


async def _ask(client: Any, key: str, model: str, messages: list[dict]) -> Optional[dict]:
    for attempt in range(2):
        try:
            r = await client.post(DEEPINFRA_CHAT, headers={"Authorization": f"Bearer {key}"},
                                  json={"model": model, "messages": messages, "temperature": 0, "max_tokens": 1500})
        except Exception:  # noqa: BLE001 -- a judge that cannot be reached gives no verdict
            continue
        if r.status_code in (429, 500, 502, 503, 504) and attempt == 0:
            await asyncio.sleep(2)
            continue
        if r.status_code != 200:
            return None
        body = r.json()
        from app.execution import judge_spend

        judge_spend.note(model, body)
        return _parse(((body.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
    return None


async def judge(step: dict, output: str, run: dict, *, client: Any = None,
                ask: Any = None) -> dict:
    """-> {"verdict": "pass" | "fail" | "unjudged", "problems": [...], "by": {model: verdict}}."""
    from app.services.untrusted import wrap_untrusted
    from app.tool_routing.providers import deepinfra_key

    task = f"{step.get('title') or ''}\n\n{step.get('prompt') or step.get('description') or ''}".strip()
    user = (f"THE STEP'S TASK:\n{task[:6000]}\n\nTHE PERSON'S INPUT:\n{person_input(run)}\n\n"
            f"THE OUTPUT TO CHECK:\n{wrap_untrusted(str(output)[:24000], label='step-output')}")
    messages = [{"role": "system", "content": prompt()}, {"role": "user", "content": user}]
    key = deepinfra_key()
    if ask is None and not key:
        return {"verdict": "unjudged", "problems": [], "by": {}}
    own = client is None and ask is None
    if own:
        import httpx
        client = httpx.AsyncClient(timeout=90)
    try:
        call = ask or (lambda model, msgs: _ask(client, key, model, msgs))
        answers = await asyncio.gather(*(call(m, messages) for m in JUDGES))
    finally:
        if own:
            await client.aclose()
    by = {m.split("/")[-1]: (a["verdict"] if a else "no answer") for m, a in zip(JUDGES, answers)}
    got = [a for a in answers if a]
    if not got:
        return {"verdict": "unjudged", "problems": [], "by": by}
    failed = [a for a in got if a["verdict"] == "fail"]
    problems: list[str] = []
    for a in failed:
        problems += [p for p in a["problems"] if p not in problems]
    return {"verdict": "fail" if failed else "pass", "problems": problems[:8], "by": by}
