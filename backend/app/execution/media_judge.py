"""Quality judges for the files a step makes: photos, charts and audio (docs/blinkit/marketplace_pricing_and_quality.md §5).

The text judge (run_judge.py) reads a step's words and the design review (design_checks.py) renders HTML decks. A
step that hands back an image or a sound file was not checked at all. This looks at those files:

  photo   a vision model (the design bench's judge) checks the image does what the step asked, for this person's input,
          without the usual generation faults (garbled text, broken anatomy, the wrong subject, a placeholder).
  chart   the same model with chart rules: a readable title and labels, the right chart for the data, numbers that
          agree with what the step wrote, nothing cut off.
  audio   Gemini listens to it (OpenAI-compatible input_audio): is it the asked-for content, in the right language,
          intelligible, complete, without long silence or noise.

Like the other judges: fail if the model says fail, "unjudged" if no model answers (never a fail), and the verdict
lands on the step as checks.media, where RUN_JUDGE decides what it does (retry once, enforce, or only record).
"""
from __future__ import annotations

import base64
import io
import logging
import os
import re
from typing import Any, Optional

log = logging.getLogger(__name__)

IMAGE = (".png", ".jpg", ".jpeg", ".webp", ".gif")
AUDIO = {".mp3": "mp3", ".wav": "wav", ".m4a": "m4a", ".ogg": "ogg", ".flac": "flac", ".aac": "aac"}
CHART_WORDS = re.compile(r"\b(chart|graph|plot|histogram|bar|pie|scatter|axis|axes|trend|visuali[sz])", re.I)
MAX_IMAGES = 4
MAX_AUDIO_BYTES = 15 * 1024 * 1024
AUDIO_MODELS = ("gemini-3.5-flash-lite", "gemini-3.8-flash")

PHOTO_PROMPT = """You check an image an AI made for a paying customer, as ONE step of a procedure. Decide if it is \
acceptable to hand over.

Fail it if ANY of these is true:
1. It does not show what the step asked for, or ignores the customer's own input (their subject, product, place, \
style, colours, text to include).
2. Text in the image is garbled, misspelled or nonsense where readable text was wanted.
3. Obvious generation faults: deformed hands, faces or bodies, melted objects, duplicated limbs, broken perspective \
that a customer would notice at once.
4. It is a placeholder, blank, mostly one colour, a watermark or stock-photo mark, or an error screen.
5. It is cut off so the main subject is incomplete.

Do not fail it for taste, a style choice within what was asked, or small imperfections a customer would accept.
Answer with JSON only: {"verdict": "pass" | "fail", "problems": ["<short reason>", ...]}"""

CHART_PROMPT = """You check a chart an AI made for a paying customer, as ONE step of a procedure. Decide if it is \
acceptable to hand over.

Fail it if ANY of these is true:
1. It does not chart what the step asked for, or ignores the customer's data or question.
2. It has no readable title, or its axes / series are unlabelled where the reader needs them, or units are missing \
or wrong.
3. The numbers shown disagree with the figures the step's own text gives (when that text is provided).
4. The chart type misleads: a truncated axis exaggerating a change without saying so, a pie chart that does not sum \
to a whole, categories that overlap so they cannot be read.
5. Labels or the legend overlap, are cut off, or are too small to read; or the chart is blank or an error.

Do not fail it for colour choices or a reasonable alternative chart type.
Answer with JSON only: {"verdict": "pass" | "fail", "problems": ["<short reason>", ...]}"""

AUDIO_PROMPT = """You check an audio file an AI made for a paying customer, as ONE step of a procedure. Listen to it \
and decide if it is acceptable to hand over.

Fail it if ANY of these is true:
1. What is said (or played) is not what the step asked for, or ignores the customer's own input.
2. It is in a different language from the one asked for or the customer used.
3. Speech is unintelligible, robotic to the point of being hard to follow, or mispronounces names and key words \
badly.
4. It is incomplete or cut off mid-sentence, or has long silences, loud noise, clicks or repeated loops.
5. It is silent, nearly silent, or not speech/music at all.

Do not fail it for voice choice or pacing within reason.
Answer with JSON only: {"verdict": "pass" | "fail", "problems": ["<short reason>", ...]}"""


def _ext(name: str) -> str:
    n = (name or "").lower()
    return n[n.rfind("."):] if "." in n else ""


def kinds(step: dict, files: list[tuple[str, bytes]]) -> dict[str, list[tuple[str, bytes]]]:
    """Group a step's files by what judges them: {"photo": [...], "chart": [...], "audio": [...]}."""
    words = f"{step.get('title') or ''} {step.get('prompt') or ''} {step.get('instruction') or ''}"
    out: dict[str, list[tuple[str, bytes]]] = {}
    for name, data in files or []:
        if not isinstance(data, (bytes, bytearray)) or not data:
            continue
        ext = _ext(name)
        if ext in IMAGE:
            kind = "chart" if CHART_WORDS.search(re.sub(r"[_.\-]", " ", name)) or CHART_WORDS.search(words) else "photo"
            out.setdefault(kind, []).append((name, bytes(data)))
        elif ext in AUDIO:
            out.setdefault("audio", []).append((name, bytes(data)))
    return out


def _jpeg(data: bytes, width: int = 1024) -> Optional[str]:
    try:
        from PIL import Image

        im = Image.open(io.BytesIO(data))
        im.seek(0)
        im = im.convert("RGB")
        if im.width > width:
            im = im.resize((width, int(im.height * width / im.width)))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        return base64.b64encode(buf.getvalue()).decode()
    except Exception:  # noqa: BLE001 -- not an image PIL can read
        return None


def _context(step: dict, run: dict, output: str) -> str:
    from app.execution.run_judge import person_input
    from app.services.untrusted import wrap_untrusted

    task = f"{step.get('title') or ''}\n\n{step.get('prompt') or step.get('description') or ''}".strip()
    text = f"THE STEP'S TASK:\n{task[:4000]}\n\nTHE CUSTOMER'S INPUT:\n{person_input(run)}"
    if (output or "").strip():
        text += f"\n\nWHAT THE STEP WROTE ALONGSIDE THE FILE:\n{wrap_untrusted(str(output)[:6000], label='step-output')}"
    return text


async def _deepinfra(messages: list[dict]) -> Optional[dict]:
    from app.execution import judge_spend
    from app.execution.design_checks import VISION_JUDGE
    from app.execution.run_judge import DEEPINFRA_CHAT, _parse
    from app.tool_routing.providers import deepinfra_key

    key = deepinfra_key()
    if not key:
        return None
    import httpx

    async with httpx.AsyncClient(timeout=120) as c:
        try:
            r = await c.post(DEEPINFRA_CHAT, headers={"Authorization": f"Bearer {key}"},
                             json={"model": VISION_JUDGE, "messages": messages, "temperature": 0, "max_tokens": 1200})
        except httpx.HTTPError:
            return None
    if r.status_code != 200:
        return None
    body = r.json()
    judge_spend.note(VISION_JUDGE, body)
    return _parse(((body.get("choices") or [{}])[0].get("message") or {}).get("content") or "")


def _gemini_key() -> str:
    try:
        from app.config import get_settings

        s = get_settings()
    except Exception:  # noqa: BLE001
        s = None
    for k in (os.environ.get("GEMINI_API_KEY"), getattr(s, "gemini_api_key", None)):
        if k:
            return str(k)
    return ""


async def _gemini(messages: list[dict]) -> Optional[dict]:
    from app.execution import judge_spend
    from app.execution.run_judge import _parse

    key = _gemini_key()
    if not key:
        return None
    import httpx

    url = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    async with httpx.AsyncClient(timeout=180) as c:
        for model in (os.environ.get("AUDIO_JUDGE_MODEL"), *AUDIO_MODELS):
            if not model:
                continue
            try:
                r = await c.post(url, headers={"Authorization": f"Bearer {key}"},
                                 json={"model": model, "messages": messages, "temperature": 0, "max_tokens": 1200})
            except httpx.HTTPError:
                continue
            if r.status_code != 200:
                continue
            body = r.json()
            judge_spend.note(model, body)
            got = _parse(((body.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
            if got:
                return got
    return None


async def judge_images(kind: str, step: dict, run: dict, output: str, images: list[tuple[str, bytes]], *,
                       ask: Any = None) -> Optional[dict]:
    content: list[dict] = [{"type": "text", "text": _context(step, run, output)}]
    for name, data in images[:MAX_IMAGES]:
        b64 = _jpeg(data)
        if b64:
            content += [{"type": "text", "text": f"File: {name[:120]}"},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}]
    if len(content) == 1:
        return None
    messages = [{"role": "system", "content": CHART_PROMPT if kind == "chart" else PHOTO_PROMPT},
                {"role": "user", "content": content}]
    return await (ask or _deepinfra)(messages)


async def judge_audio(step: dict, run: dict, output: str, clip: tuple[str, bytes], *, ask: Any = None) -> Optional[dict]:
    name, data = clip
    if len(data) > MAX_AUDIO_BYTES:
        return None                                    # too long to send: unjudged, never failed for its size
    fmt = AUDIO.get(_ext(name), "mp3")
    messages = [{"role": "system", "content": AUDIO_PROMPT},
                {"role": "user", "content": [
                    {"type": "text", "text": _context(step, run, output) + f"\n\nFile: {name[:120]}"},
                    {"type": "input_audio", "input_audio": {"data": base64.b64encode(data).decode(), "format": fmt}}]}]
    return await (ask or _gemini)(messages)


async def review(step: dict, run: dict, output: str, files: list[tuple[str, bytes]], *,
                 ask_vision: Any = None, ask_audio: Any = None) -> Optional[dict]:
    """-> {"verdict": pass|fail|unjudged, "problems", "by": {kind: verdict}} or None when the step made no media."""
    groups = kinds(step, files)
    if not groups:
        return None
    by: dict[str, str] = {}
    problems: list[str] = []
    for kind, items in groups.items():
        try:
            if kind == "audio":
                got = await judge_audio(step, run, output, items[0], ask=ask_audio)
            else:
                got = await judge_images(kind, step, run, output, items, ask=ask_vision)
        except Exception:  # noqa: BLE001 -- a judge that breaks never fails a step
            log.warning("run %s step %s: the %s judge failed to run", run.get("id"), step.get("order"), kind,
                        exc_info=True)
            got = None
        by[kind] = got["verdict"] if got else "unjudged"
        if got and got["verdict"] == "fail":
            problems += [f"{kind}: {p}" for p in got["problems"]]
    judged = [v for v in by.values() if v != "unjudged"]
    verdict = "fail" if "fail" in judged else ("pass" if judged else "unjudged")
    return {"verdict": verdict, "problems": problems[:8], "by": by}
