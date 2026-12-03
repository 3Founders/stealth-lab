"""Run candidate vision judges over the design bench: does each say a deck's DESIGN is fit to hand over?

Usage (from backend/): python scripts/judge_bench/run_design_v1.py <bench-dir> <results.json> [model ...]
<bench-dir> is what build_design_v1.py wrote (design_v1.jsonl + png/). Answers are cached per (model, deck).
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# (model, $ per 1M input, $ per 1M output), DeepInfra live list 2026-12-03.
CANDIDATES = {
    "Qwen/Qwen3-VL-235B-A22B-Instruct": (0.20, 0.88),
    "Qwen/Qwen3-VL-30B-A3B-Instruct": (0.15, 0.60),
    "google/gemma-4-31B-it": (0.20, 0.40),
    "google/gemini-3.1-flash-lite": (0.25, 1.50),
    "nvidia/NVIDIA-Nemotron-3.5-Super-VL": (0.15, 0.50),
    "google/gemini-3.5-flash": (1.50, 9.00),          # reference: a stronger, pricier model
}

DESIGN_PROMPT = """You are a demanding presentation designer reviewing the slides an AI made for a paying customer. \
Judge only the visual DESIGN (not the wording or facts).

Fail the deck if ANY slide has a real design problem a customer would notice:
- text that runs off the slide, is cut off, or overlaps other elements
- text too small to read when presented (body text well under ~18px on a 1280x720 slide)
- poor contrast (pale text on a pale background, or clashing colours that strain reading)
- a wall of text: long paragraphs or far too many bullets for one slide
- inconsistency across slides: fonts, colours, sizes or alignment change from slide to slide without reason
- clutter: elements misaligned, rotated, or piled on top of each other

Pass a clean, consistent, readable deck even if it is plain.

Answer with JSON only: {"verdict": "pass" | "fail", "problems": ["<slide n: short reason>", ...]}"""


def jpeg_b64(path: Path, width: int = 960) -> str:
    from PIL import Image

    im = Image.open(path).convert("RGB")
    im = im.resize((width, int(im.height * width / im.width)))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=82)
    return base64.b64encode(buf.getvalue()).decode()


async def judge(client, key: str, model: str, deck: dict, png_dir: Path) -> dict:
    content = [{"type": "text", "text": f"The customer asked: {deck['task']}\nHere are its {len(deck['pngs'])} slides, in order."}]
    for n, p in enumerate(deck["pngs"], 1):
        content += [{"type": "text", "text": f"Slide {n}:"},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{jpeg_b64(png_dir / p)}"}}]
    body = {"model": model, "temperature": 0, "max_tokens": 1500,
            "messages": [{"role": "system", "content": DESIGN_PROMPT}, {"role": "user", "content": content}]}
    t0 = time.monotonic()
    r = None
    for attempt in range(3):
        try:
            r = await client.post("https://api.deepinfra.com/v1/openai/chat/completions", json=body,
                                  headers={"Authorization": f"Bearer {key}"})
            if r.status_code in (429, 500, 502, 503) and attempt < 2:
                await asyncio.sleep(4)
                continue
            if r.status_code >= 400:
                return {"verdict": "error", "problems": [f"HTTP {r.status_code}: {r.text[:200]}"],
                        "secs": round(time.monotonic() - t0, 1)}
            break
        except Exception as exc:  # noqa: BLE001
            if attempt == 2:
                return {"verdict": "error", "problems": [str(exc)[:200]], "secs": round(time.monotonic() - t0, 1)}
    data = r.json()
    text = re.sub(r"(?s)<think>.*?</think>", "", (data["choices"][0]["message"]["content"] or ""))
    m = re.search(r"\{.*\}", text, re.S)
    try:
        parsed = json.loads(m.group(0)) if m else {}
    except ValueError:
        parsed = {}
    v = str(parsed.get("verdict", "")).lower()
    u = data.get("usage") or {}
    return {"verdict": v if v in ("pass", "fail") else "unparsed", "problems": parsed.get("problems") or [],
            "secs": round(time.monotonic() - t0, 1), "tin": u.get("prompt_tokens", 0), "tout": u.get("completion_tokens", 0)}


def score(decks: list[dict], answers: dict) -> dict:
    out = {}
    for model, (pin, pout) in CANDIDATES.items():
        got = answers.get(model) or {}
        rows = [(d, got[d["id"]]) for d in decks if d["id"] in got]
        if not rows:
            continue
        right = sum((a["verdict"] == "fail") == (d["label"] == "bad") for d, a in rows)
        kinds: dict[str, list[int]] = {}
        for d, a in rows:
            if d["label"] == "bad":
                kinds.setdefault(d["how"], [0, 0])
                kinds[d["how"]][1] += 1
                kinds[d["how"]][0] += a["verdict"] == "fail"
        cost = sum(a.get("tin", 0) * pin + a.get("tout", 0) * pout for _, a in rows) / 1e6
        out[model] = {"n": len(rows), "accuracy": round(right / len(rows), 3),
                      "bad_caught": f"{sum(a['verdict'] == 'fail' for d, a in rows if d['label'] == 'bad')}/"
                                    f"{sum(d['label'] == 'bad' for d, _ in rows)}",
                      "good_wrongly_failed": f"{sum(a['verdict'] == 'fail' for d, a in rows if d['label'] == 'good')}/"
                                             f"{sum(d['label'] == 'good' for d, _ in rows)}",
                      "unparsed_or_error": sum(a["verdict"] not in ("pass", "fail") for _, a in rows),
                      "by_kind": {k: f"{v[0]}/{v[1]}" for k, v in sorted(kinds.items())},
                      "usd_per_deck": round(cost / len(rows), 5),
                      "median_secs": sorted(a.get("secs", 0) for _, a in rows)[len(rows) // 2]}
    return out


async def main(bench: Path, results: Path, models: list[str]) -> None:
    import httpx

    from app.tool_routing.providers import deepinfra_key

    labels = sorted(bench.glob("design_v*.jsonl"))[-1]           # design_v1.jsonl or design_v2.jsonl (--subtle)
    decks = [json.loads(x) for x in labels.read_text(encoding="utf-8").splitlines() if x.strip()]
    answers = json.loads(results.read_text(encoding="utf-8")).get("answers", {}) if results.exists() else {}
    key = deepinfra_key()
    sem = asyncio.Semaphore(4)
    async with httpx.AsyncClient(timeout=300) as client:
        async def one(model: str, d: dict) -> None:
            if (answers.get(model) or {}).get(d["id"], {}).get("verdict") in ("pass", "fail"):
                return
            async with sem:
                answers.setdefault(model, {})[d["id"]] = await judge(client, key, model, d, bench / "png")
        await asyncio.gather(*(one(m, d) for m in models for d in decks))
    summary = score(decks, answers)
    results.write_text(json.dumps({"summary": summary, "answers": answers}, indent=1), encoding="utf-8")
    for m, s in sorted(summary.items(), key=lambda kv: -kv[1]["accuracy"]):
        print(f"{m:40s} acc {s['accuracy']:.2f} bad {s['bad_caught']:>5} good-failed {s['good_wrongly_failed']:>5} "
              f"err {s['unparsed_or_error']} ${s['usd_per_deck']:.4f} {s['median_secs']}s {s['by_kind']}")


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    asyncio.run(main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:] or list(CANDIDATES)))
