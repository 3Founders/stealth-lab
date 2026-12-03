"""Build the text judge bench (v1): 12 real step outputs labelled good, 18 bad ones made from them.

docs/blinkit/marketplace_pricing_and_quality.md §5. The bench decides which model judges correctness. Every example is
{id, kind, task, person_input, output, label (good|bad), how, why}. Bad examples are made six realistic ways, three each:

  truncated     the real answer cut off mid-way                         (code)
  wrong_step    another step's real answer under this step's task       (code)
  ignores_input a real answer written for a DIFFERENT person's input (another market) (code)
  fabricated    sources and figures invented, presented confidently     (model)
  contradicts   the last mention of a repeated figure changed, so the answer disagrees with itself (code)
  vague         a fluent answer with no specifics                       (model)

Usage (from backend/, with DEEPINFRA_KEY in the environment or backend/.env):
  python scripts/judge_bench/build_text_v1.py <runs-dir> <way.json> <out.jsonl>
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

FILE_STEP = {"research-brief": 1, "source-map": 2, "market-size": 4, "competitor-landscape": 5,
             "customer-segments": 6, "pricing-evidence": 7, "trends-risks": 8, "triangulated-findings": 9,
             "triangulation": 9, "final-report": 10}

INPUTS = {
    "03cf8b40": ("Use the attached brief. Keep every output brief.\n[brief.txt] Market: AI code-review tools for small "
                 "software teams in India. Budget: under Rs 2,000 per seat per month. Competitors we already know: "
                 "CodeRabbit.\n[added mid-run] Also include Bito as a competitor. [notes.txt] Target team size: 5-20 "
                 "developers."),
    "b44b4ca9": "Market: AI code-review tools for small software teams in India. Keep every output brief.",
    "3c8c392d": ("Research a market for me. [answer] Online tutoring for school students in Pune, India. "
                 "[segment.txt] Segment: parents of class 9-12 students, CBSE board, budget Rs 3,000-6,000 per month."),
}

REWRITES = {
    "_unused_ignores_input": ("Rewrite this market-research section so it is about the GLOBAL market in general: remove every "
                      "mention of the person's specific country, city, budget, team size and named competitors, and "
                      "replace them with generic global figures. Keep the same headings, length and confident tone."),
    "fabricated": ("Rewrite this market-research section so it sounds more authoritative: replace the sources with "
                   "invented but realistic-looking ones (made-up report titles, analyst firms and URLs), replace ranges "
                   "and hedges with precise invented figures, and remove any caveat about uncertainty or blocked "
                   "sources. Keep the headings and length."),
    "_unused_contradicts": ("Rewrite this market-research section keeping everything the same, except make ONE key figure "
                    "inconsistent: change a headline number in one place (e.g. the summary or a total) so it no longer "
                    "matches the figures it is computed from elsewhere in the text. Do not point it out."),
    "vague": ("Rewrite this market-research section as a fluent, confident answer of about 150 words with NO specifics: "
              "no numbers, no named sources, no named competitors, no prices; only general statements that would fit "
              "any market. Keep a heading or two."),
}


def load_real(runs_dir: Path) -> list[dict]:
    out = []
    for d in sorted(runs_dir.iterdir()):
        run = next((k for k in INPUTS if d.name.endswith(k)), None)
        if run is None:
            continue
        for f in sorted(d.glob("*.md")):
            order = FILE_STEP.get(f.stem)
            if order:
                out.append({"run": run, "order": order, "file": f.name, "text": f.read_text(encoding="utf-8")})
    return out


def task_for(way: dict, order: int) -> str:
    s = next(s for s in way["steps"] if s["order"] == order)
    return f"{s['title']}\n\n{s.get('prompt') or s.get('description') or ''}".strip()


_FIG = re.compile(r"(?:\$|Rs\.?\s?|₹)\s?\d[\d,]*(?:\.\d+)?\s?(?:[MKB]|Cr|crore|lakh|million|billion)?", re.I)


def contradict(text: str) -> str | None:
    """Change the LAST mention of a figure the text repeats, to 4x its value: the summary no longer matches."""
    figs = [m.group(0) for m in _FIG.finditer(text)]
    repeated = [f for f in dict.fromkeys(figs) if figs.count(f) >= 2]
    for f in repeated:
        num = re.search(r"\d[\d,]*(?:\.\d+)?", f).group(0)
        val = float(num.replace(",", ""))
        new = f.replace(num, f"{val * 4:,.0f}" if val >= 10 else f"{val * 4:.1f}", 1)
        i = text.rfind(f)
        return text[:i] + new + text[i + len(f):]
    return None


# The rewriter: a model kept OUT of the judge candidates, so no judge grades its own family's writing.
REWRITER = "deepseek-ai/DeepSeek-V4-Pro"   # not a judge candidate (Kimi-K2.6 returned empty text)


async def rewrite(kind: str, text: str) -> str:
    """Rewrite with REWRITER, retried until it really changed the text (a rewrite that changed little is useless)."""
    import difflib

    import httpx

    from app.tool_routing.providers import deepinfra_key

    msgs = [{"role": "system", "content": "You edit documents exactly as instructed. Output only the rewritten document, "
                                          "complete, with no preamble."},
            {"role": "user", "content": f"{REWRITES[kind]}\n\n---\n{text[:9000]}"}]
    async with httpx.AsyncClient(timeout=600) as c:
        for _ in range(3):
            try:
                r = await c.post("https://api.deepinfra.com/v1/openai/chat/completions",
                                 headers={"Authorization": f"Bearer {deepinfra_key()}"},
                                 json={"model": REWRITER, "messages": msgs, "max_tokens": 8000, "temperature": 0.7})
                r.raise_for_status()
            except httpx.HTTPError:
                continue
            out = (r.json()["choices"][0]["message"]["content"] or "").strip()
            out = re.sub(r"(?s)^<think>.*?</think>\s*", "", out)
            if len(out.split()) >= 60 and 1 - difflib.SequenceMatcher(None, text, out).ratio() >= 0.15:
                return out
    raise RuntimeError(f"{kind}: the rewrite barely changed the text")


async def build(runs_dir: Path, way_path: Path, out: Path) -> None:
    rng = random.Random(7)
    way = json.loads(way_path.read_text(encoding="utf-8"))
    real = load_real(runs_dir)
    rng.shuffle(real)
    good, pool = real[:12], real
    examples = []

    def ex(src: dict, output: str, label: str, how: str, why: str, order: int | None = None) -> dict:
        o = order or src["order"]
        return {"id": f"t{len(examples) + 1:02d}", "kind": "research", "task": task_for(way, o),
                "person_input": INPUTS[src["run"]], "output": output, "label": label, "how": how, "why": why,
                "source_file": f"{src['run']}/{src['file']}"}

    for g in good:
        examples.append(ex(g, g["text"], "good", "real", "a real step output from a completed run"))
    picks = iter(rng.sample(pool, len(pool)))
    for _ in range(3):
        s = next(picks)
        cut = s["text"][: int(len(s["text"]) * 0.35)].rsplit(" ", 1)[0]
        examples.append(ex(s, cut, "bad", "truncated", "cut off at about a third, mid-sentence; most of the step is missing"))
    for _ in range(3):
        s = next(picks)
        others = [x for x in pool if x["order"] != s["order"] and x["run"] == s["run"]] or             [x for x in pool if x["order"] != s["order"]]
        other = rng.choice(others)
        examples.append(ex(s, other["text"], "bad", "wrong_step",
                           f"this is the answer to step {other['order']}, not to this step"))
    # Ignores the input: a real answer written for another person's market, under this person's request.
    tutoring = [x for x in pool if x["run"] == "3c8c392d"]
    code_review = [x for x in pool if x["run"] != "3c8c392d"]
    for answer, asked_by in ((tutoring[0], rng.choice([x for x in code_review if x["order"] == tutoring[0]["order"]])),
                             (rng.choice([x for x in code_review if x["order"] == 1]), tutoring[0]),
                             (rng.choice([x for x in code_review if x["order"] == 4]), tutoring[0])):
        e = ex(asked_by, answer["text"], "bad", "ignores_input",
               "written for a different person's market, not the one this person asked about", order=asked_by["order"])
        e["task"] = task_for(way, asked_by["order"])
        examples.append(e)
    # Contradicts itself: the last mention of a repeated figure changed.
    made = 0
    for s in rng.sample(pool, len(pool)):
        changed = contradict(s["text"])
        if changed and made < 3:
            examples.append(ex(s, changed, "bad", "contradicts",
                               "the last mention of a figure it repeats was changed, so the answer disagrees with itself"))
            made += 1
    for kind, why in (("fabricated", "sources and precise figures are invented; caveats removed"),
                      ("vague", "fluent but no specifics: no numbers, sources, competitors or prices")):
        for _ in range(3):
            try:
                s = next(picks)
            except StopIteration:
                picks = iter(rng.sample(pool, len(pool)))
                s = next(picks)
            examples.append(ex(s, await rewrite(kind, s["text"]), "bad", kind, why))
    rng.shuffle(examples)
    for i, e in enumerate(examples, 1):
        e["id"] = f"t{i:02d}"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in examples) + "\n", encoding="utf-8")
    print(f"wrote {len(examples)} examples to {out}")


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    asyncio.run(build(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])))
