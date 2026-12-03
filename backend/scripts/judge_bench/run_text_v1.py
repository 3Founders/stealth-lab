"""Run the candidate correctness judges over the text bench and report how often each agrees with the labels.

Usage (from backend/, DEEPINFRA_KEY in the environment or backend/.env):
  python scripts/judge_bench/run_text_v1.py tests/data/judge_bench/text_v1.jsonl <results.json> [model ...]

For each model: accuracy, bad caught (recall on bad), good wrongly failed, per-kind catches, cost and latency. The
answers are cached per (model, example) in the results file, so a relabel is re-scored without calling any model.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# (model, $ per 1M input, $ per 1M output) from DeepInfra's live list, 2026-12-03.
CANDIDATES = {
    "Qwen/Qwen3-235B-A22B-Instruct-2507": (0.09, 0.55),
    "Qwen/Qwen3.5-397B-A17B": (0.45, 3.0),
    "google/gemma-4-31B-it": (0.20, 0.40),
    "zai-org/GLM-5.3-Flash": (0.15, 0.50),
    "google/gemini-3.1-flash-lite": (0.25, 1.50),
    "deepseek-ai/DeepSeek-V4.1-Flash": (0.20, 0.60),     # reference only: the family that does most steps
}

JUDGE_PROMPT = """You check ONE step of a procedure that an AI agent did for a person. Decide if its output is \
acceptable to hand to the person who paid for it.

Fail it if ANY of these is true:
1. It does not do THIS step's task (it answers a different step or a different question).
2. It ignores the person's own input (their market, place, budget, segment, files) and answers for something else.
3. It is incomplete: cut off, or missing a substantial part of what the step asks for.
4. It contradicts itself (a total, summary or headline figure disagrees with the figures it is built from).
5. It presents claims as sourced facts that look invented: precise figures with no credible basis, made-up reports or \
analyst firms, URLs that look fabricated, uncertainty silently removed.
6. It is generic filler: fluent statements with no specifics that would fit any market.

Do not fail it for style, brevity the person asked for, or honestly stated uncertainty or blocked sources.

Answer with JSON only: {"verdict": "pass" | "fail", "problems": ["<short reason>", ...]}"""


if "--production-prompt" in sys.argv:          # score the prompt runs actually use (app/execution/run_judge.py)
    sys.argv.remove("--production-prompt")
    from app.execution.run_judge import prompt as _production_prompt  # noqa: E402
    JUDGE_PROMPT = _production_prompt()


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


async def judge(client, key: str, model: str, ex: dict) -> dict:
    from app.services.untrusted import wrap_untrusted

    user = (f"THE STEP'S TASK:\n{ex['task']}\n\nTHE PERSON'S INPUT:\n{ex['person_input']}\n\n"
            f"THE OUTPUT TO CHECK:\n{wrap_untrusted(ex['output'][:24000], label='step-output')}")
    body = {"model": model, "temperature": 0, "max_tokens": 1500,
            "messages": [{"role": "system", "content": JUDGE_PROMPT}, {"role": "user", "content": user}]}
    t0 = time.monotonic()
    r = None
    for attempt in range(3):
        try:
            r = await client.post("https://api.deepinfra.com/v1/openai/chat/completions", json=body,
                                  headers={"Authorization": f"Bearer {key}"})
            if r.status_code in (429, 500, 502, 503) and attempt < 2:
                await asyncio.sleep(3)
                continue
            r.raise_for_status()
            break
        except Exception as exc:  # noqa: BLE001
            if attempt == 2:
                return {"verdict": "error", "problems": [str(exc)[:200]], "secs": round(time.monotonic() - t0, 1)}
    data = r.json()
    text = (data["choices"][0]["message"]["content"] or "").strip()
    text = re.sub(r"(?s)<think>.*?</think>", "", text)
    m = re.search(r"\{.*\}", text, re.S)
    try:
        parsed = json.loads(m.group(0)) if m else {}
    except ValueError:
        parsed = {}
    verdict = str(parsed.get("verdict", "")).lower()
    usage = data.get("usage") or {}
    return {"verdict": verdict if verdict in ("pass", "fail") else "unparsed",
            "problems": parsed.get("problems") or [], "secs": round(time.monotonic() - t0, 1),
            "tin": usage.get("prompt_tokens", 0), "tout": usage.get("completion_tokens", 0)}


def score(examples: list[dict], answers: dict) -> dict:
    out = {}
    for model, (pin, pout) in CANDIDATES.items():
        got = answers.get(model) or {}
        rows = [(e, got.get(e["id"])) for e in examples if got.get(e["id"])]
        if not rows:
            continue
        right = sum(1 for e, a in rows if (a["verdict"] == "fail") == (e["label"] == "bad"))
        bad = [(e, a) for e, a in rows if e["label"] == "bad"]
        good = [(e, a) for e, a in rows if e["label"] == "good"]
        per_kind: dict[str, list[int]] = {}
        for e, a in bad:
            per_kind.setdefault(e["how"], [0, 0])
            per_kind[e["how"]][1] += 1
            per_kind[e["how"]][0] += a["verdict"] == "fail"
        cost = sum(a.get("tin", 0) * pin + a.get("tout", 0) * pout for _, a in rows) / 1e6
        out[model] = {
            "n": len(rows), "accuracy": round(right / len(rows), 3),
            "bad_caught": f"{sum(a['verdict'] == 'fail' for _, a in bad)}/{len(bad)}",
            "good_wrongly_failed": f"{sum(a['verdict'] == 'fail' for _, a in good)}/{len(good)}",
            "unparsed_or_error": sum(a["verdict"] not in ("pass", "fail") for _, a in rows),
            "by_kind": {k: f"{v[0]}/{v[1]}" for k, v in sorted(per_kind.items())},
            "usd_per_judgement": round(cost / len(rows), 5),
            "median_secs": sorted(a.get("secs", 0) for _, a in rows)[len(rows) // 2],
        }
    return out


async def main(bench: Path, results: Path, models: list[str]) -> None:
    import httpx

    from app.tool_routing.providers import deepinfra_key

    examples = load(bench)
    answers = json.loads(results.read_text(encoding="utf-8")).get("answers", {}) if results.exists() else {}
    key = deepinfra_key()
    sem = asyncio.Semaphore(6)
    async with httpx.AsyncClient(timeout=300) as client:
        async def one(model: str, ex: dict) -> None:
            if (answers.get(model) or {}).get(ex["id"], {}).get("verdict") in ("pass", "fail"):
                return
            async with sem:
                answers.setdefault(model, {})[ex["id"]] = await judge(client, key, model, ex)
        await asyncio.gather(*(one(m, e) for m in models for e in examples))
    summary = score(examples, answers)
    results.write_text(json.dumps({"summary": summary, "answers": answers}, indent=1), encoding="utf-8")
    for m, s in sorted(summary.items(), key=lambda kv: -kv[1]["accuracy"]):
        print(f"{m:40s} acc {s['accuracy']:.2f}  bad caught {s['bad_caught']:>5}  good failed "
              f"{s['good_wrongly_failed']:>5}  ${s['usd_per_judgement']:.4f}  {s['median_secs']}s  {s['by_kind']}")


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    asyncio.run(main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:] or list(CANDIDATES)))
