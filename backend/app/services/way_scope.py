"""Does what the buyer asked fit what the Way does? (docs/blinkit/marketplace_pricing_and_quality.md §4 step 2)

One cheap model call reads the Way (name, goal, step titles) and the buyer's task and answers yes / no / unsure.
Only a clear "no" stops anything:
  - in the price check (POST .../quote) it is a warning shown before paying;
  - when a paid run starts, it refuses before any step runs, so the purchase is not used up and the buyer can
    rephrase. A free Way is never checked.
The check fails open: a model that does not answer, or an empty task, counts as fitting.

RUN_SCOPE=off turns it off; RUN_SCOPE=warn only records the verdict on the run (never refuses).
"""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Optional

log = logging.getLogger(__name__)

MIN_TASK_CHARS = 12

PROMPT = """You decide whether a person's request fits what an automated procedure (a "Way") does, before they pay \
for one run of it.

Answer "no" ONLY when the request clearly asks for something this Way does not do: a different kind of output, a \
different subject area the steps cannot handle, or a task the steps plainly cannot produce. Answer "yes" when it fits, \
even loosely, and "unsure" when you cannot tell. Different wording, a narrower or broader topic within the Way's \
purpose, or missing details are NOT reasons for "no".

Answer with JSON only: {"fits": "yes" | "no" | "unsure", "reason": "<one short sentence, to the person>", \
"suggest": "<if no: what to ask this Way for instead, one short sentence; else empty>"}"""


def mode() -> str:
    m = (os.environ.get("RUN_SCOPE") or "enforce").strip().lower()
    return m if m in ("off", "warn", "enforce") else "enforce"


def _way_text(way: dict) -> str:
    steps = way.get("steps") or []
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except ValueError:
            steps = []
    titles = [str(s.get("title") or "") for s in steps if isinstance(s, dict)][:20]
    return (f"NAME: {way.get('name') or ''}\nWHAT IT DOES: {str(way.get('goal') or '')[:1500]}\n"
            f"STEPS:\n" + "\n".join(f"{i + 1}. {t[:160]}" for i, t in enumerate(titles)))


def _parse(text: str) -> Optional[dict]:
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        data = json.loads(m.group(0)) if m else None
    except ValueError:
        return None
    if not isinstance(data, dict) or str(data.get("fits", "")).lower() not in ("yes", "no", "unsure"):
        return None
    return {"fits": str(data["fits"]).lower(), "reason": str(data.get("reason") or "")[:300],
            "suggest": str(data.get("suggest") or "")[:300]}


async def check(way: dict, task: str, *, file_names: Optional[list[str]] = None, complete: Any = None) -> dict:
    """-> {"fits": "yes" | "no" | "unsure", "reason", "suggest", "checked": bool}."""
    task = (task or "").strip()
    if mode() == "off" or len(task) < MIN_TASK_CHARS:
        return {"fits": "yes", "reason": "", "suggest": "", "checked": False}
    from app.services.untrusted import wrap_untrusted

    if complete is None:
        from app.submissions.review import complete
    files = ", ".join(n for n in (file_names or []) if n)[:500]
    user = (f"THE WAY:\n{_way_text(way)}\n\nTHE PERSON'S REQUEST:\n{wrap_untrusted(task[:4000], label='request')}"
            + (f"\n\nFILES THEY ATTACHED: {files}" if files else ""))
    try:
        text, _model = await complete([{"role": "system", "content": PROMPT}, {"role": "user", "content": user}],
                                      max_tokens=300)
    except Exception:  # noqa: BLE001 -- no answer: let it run
        log.warning("scope check: no model answered", exc_info=True)
        return {"fits": "unsure", "reason": "", "suggest": "", "checked": False}
    got = _parse(text)
    if got is None:
        return {"fits": "unsure", "reason": "", "suggest": "", "checked": False}
    return {**got, "checked": True}


def refusal(verdict: dict) -> str:
    """What the buyer is told when a paid run will not start."""
    why = verdict.get("reason") or "it asks for something this Way does not do"
    tip = f" {verdict['suggest']}" if verdict.get("suggest") else ""
    return (f"This request does not look like something this Way does: {why}.{tip} Your purchase was not used; "
            f"rephrase the request and start again, or ask kell for a refund.").replace("..", ".")
