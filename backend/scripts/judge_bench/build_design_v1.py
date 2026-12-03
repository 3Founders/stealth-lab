"""Build the design (taste) judge bench v1: HTML slide decks, 12 well designed and 18 with a common design failure.

docs/blinkit/marketplace_pricing_and_quality.md §5.2 (design kind). Each example is one deck of 5 slides at 16:9,
rendered to PNGs the judge sees. Content is the same quality in good and bad decks (written once by a model per topic),
so a judge that passes or fails a deck is judging the DESIGN, not the words.

  good          two careful themes (type scale, one idea per slide, whitespace, contrast, alignment)
  text_wall     every slide crammed with long paragraphs and a dozen bullets
  overflow      text runs off the slide and is cut off
  low_contrast  pale text on a pale background
  inconsistent  every slide a different font, size, colour and alignment
  tiny_text     body text far too small to read on a screen
  clutter       boxes overlap and nothing lines up

Usage (from backend/): python scripts/judge_bench/build_design_v1.py <out-dir>
  writes <out-dir>/design_v1.jsonl (labels), <out-dir>/decks/<id>.html and <out-dir>/png/<id>-<n>.png
"""
from __future__ import annotations

import asyncio
import html
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

TOPICS = ["Why small teams should adopt AI code review", "Online tutoring for CBSE class 9-12 in Pune",
          "Reducing hospital readmissions with follow-up calls", "A quarterly sales review for a D2C tea brand",
          "Teaching kids to code with block-based tools", "Cutting cloud costs by 30% without slowing teams down"]

CONTENT_PROMPT = """Write the content of a 5-slide presentation on: {topic}.
Slide 1 is a title slide (title + one-line subtitle). Slides 2-5 each have a short title, 3-4 concise bullets (max 12
words each), and one longer sentence of supporting detail (30-45 words) and one key number with a label.
Answer with JSON only: {{"slides": [{{"title": "...", "subtitle": "..."}}, {{"title": "...", "bullets": ["..."],
"detail": "...", "stat": "...", "stat_label": "..."}}, ...]}}"""

BASE = """*{box-sizing:border-box;margin:0;padding:0}
html,body{background:#888}
.slide{width:1280px;height:720px;position:relative;overflow:hidden;page-break-after:always}
"""

THEMES = {
    "clean": """
.slide{background:#FBFAF7;color:#1F2328;font-family:'Segoe UI',Inter,Arial,sans-serif;padding:72px 96px}
.slide h1{font-size:64px;font-weight:700;letter-spacing:-1px;margin-top:180px;max-width:960px;line-height:1.1}
.slide .sub{font-size:28px;color:#57606A;margin-top:24px}
.slide h2{font-size:44px;font-weight:700;margin-bottom:40px;color:#0B4F6C}
.slide ul{list-style:none;font-size:28px;line-height:1.5;max-width:700px}
.slide li{padding-left:28px;position:relative;margin-bottom:14px}
.slide li:before{content:'';position:absolute;left:0;top:16px;width:10px;height:10px;border-radius:50%;background:#20A4F3}
.slide .stat{position:absolute;right:96px;top:200px;width:300px;text-align:left}
.slide .stat b{display:block;font-size:84px;color:#0B4F6C;line-height:1}
.slide .stat span{font-size:22px;color:#57606A}
.slide .detail{position:absolute;left:96px;bottom:64px;right:96px;font-size:20px;color:#57606A;line-height:1.45;
  border-top:1px solid #D8DEE4;padding-top:18px}
""",
    "dark": """
.slide{background:#14213D;color:#F5F5F5;font-family:Georgia,'Times New Roman',serif;padding:72px 100px}
.slide h1{font-size:60px;margin-top:190px;max-width:980px;line-height:1.12;color:#FCA311}
.slide .sub{font-size:28px;color:#E5E5E5;margin-top:22px;font-family:Arial,sans-serif}
.slide h2{font-size:42px;margin-bottom:36px;color:#FCA311}
.slide ul{font-size:27px;line-height:1.55;max-width:690px;font-family:Arial,sans-serif;padding-left:28px}
.slide li{margin-bottom:12px}
.slide .stat{position:absolute;right:100px;top:210px;width:300px;border-left:4px solid #FCA311;padding-left:24px}
.slide .stat b{display:block;font-size:80px;line-height:1;font-family:Arial,sans-serif}
.slide .stat span{font-size:21px;color:#E5E5E5;font-family:Arial,sans-serif}
.slide .detail{position:absolute;left:100px;bottom:60px;right:100px;font-size:20px;color:#CBD5E1;line-height:1.45;
  font-family:Arial,sans-serif}
""",
}

# v2 ("--subtle"): the flaws a real deck has, not cartoons of them. Plus a plain theme that is GOOD: boring is not bad.
THEMES["plain"] = """
.slide{background:#FFFFFF;color:#111;font-family:Arial,sans-serif;padding:70px 90px}
.slide h1{font-size:56px;margin-top:200px;font-weight:700}
.slide .sub{font-size:26px;margin-top:20px;color:#444}
.slide h2{font-size:40px;margin-bottom:34px}
.slide ul{font-size:27px;line-height:1.5;max-width:700px;padding-left:30px}
.slide li{margin-bottom:12px}
.slide .stat{position:absolute;right:90px;top:210px;width:300px}
.slide .stat b{display:block;font-size:72px}
.slide .stat span{font-size:21px;color:#444}
.slide .detail{position:absolute;left:90px;bottom:60px;right:90px;font-size:20px;color:#444;line-height:1.45}
"""

SUBTLE_CSS = {
    "mild_density": """
.slide ul{font-size:22px!important;line-height:1.35!important;max-width:760px!important}
.slide .detail{font-size:18px!important}
""",
    "small_text": """
.slide ul{font-size:16px!important}
.slide .detail{font-size:13px!important}
.slide .stat span{font-size:13px!important}
""",
    "misaligned": """
.slide:nth-child(odd) .stat{top:262px!important;right:60px!important}
.slide:nth-child(even) ul{margin-left:46px!important}
.slide:nth-child(3) h2{margin-left:22px!important}
.slide:nth-child(4) .detail{left:130px!important}
""",
    "weak_contrast": """
.slide{background:#FFFFFF!important;color:#A3A8AE!important}
.slide h1,.slide h2{color:#8C9299!important}
.slide .stat b{color:#9AA0A6!important}
.slide .sub,.slide .detail,.slide .stat span{color:#B5BAC0!important}
""",
    "font_mix": """
.slide:nth-child(2) h2{font-family:'Courier New',monospace!important}
.slide:nth-child(3) h2{font-family:Georgia,serif!important;font-style:italic}
.slide:nth-child(4) ul{font-family:'Trebuchet MS',sans-serif!important}
.slide:nth-child(5) h2{font-family:Impact,sans-serif!important}
""",
}

BAD_CSS = {
    "low_contrast": """
.slide{background:#F4F4F2!important;color:#D9D9D4!important}
.slide h1,.slide h2,.slide .stat b{color:#E2E0D8!important}
.slide .sub,.slide .detail,.slide .stat span{color:#E6E6E1!important}
""",
    "tiny_text": """
.slide ul{font-size:11px!important;line-height:1.3!important}
.slide .detail{font-size:9px!important}
.slide .stat span{font-size:9px!important}
.slide h2{font-size:18px!important}
""",
    "overflow": """
.slide h2{font-size:96px!important;white-space:nowrap}
.slide ul{font-size:46px!important;max-width:1500px!important;line-height:1.6!important}
.slide .stat{top:120px!important;right:-120px!important}
.slide .detail{font-size:34px!important;bottom:-60px!important}
""",
    "clutter": """
.slide .stat{top:150px!important;right:auto!important;left:430px!important;background:#FFDD57;color:#222;padding:20px;
  transform:rotate(-4deg)}
.slide ul{margin-left:180px!important;margin-top:-30px!important}
.slide h2{margin-left:310px!important;transform:rotate(2deg)}
.slide .detail{left:40px!important;right:auto!important;width:900px;bottom:200px!important;background:#9AE6B4;color:#222;
  padding:16px;opacity:.92}
""",
}

FONTS = ["'Comic Sans MS'", "Impact", "'Courier New'", "Georgia", "'Brush Script MT'"]
COLORS = [("#FF00FF", "#00FF00"), ("#FFFF00", "#0000FF"), ("#FF4500", "#FFFFFF"), ("#00CED1", "#8B0000"),
          ("#FFFFFF", "#000000")]


def slide_html(s: dict, i: int, kind: str, rng: random.Random) -> str:
    e = html.escape
    style = ""
    if kind == "inconsistent":
        bg, fg = COLORS[i % len(COLORS)]
        style = (f' style="font-family:{FONTS[i % len(FONTS)]};background:{bg};color:{fg};'
                 f'text-align:{["left", "center", "right"][i % 3]}"')
    if i == 0:
        return f'<section class="slide"{style}><h1>{e(s["title"])}</h1><p class="sub">{e(s.get("subtitle", ""))}</p></section>'
    bullets = s.get("bullets") or []
    detail = s.get("detail") or ""
    if kind == "mild_density":
        bullets = bullets + bullets[:3]                   # 6-7 bullets: busy, not absurd
    if kind == "text_wall":
        bullets = bullets * 3 + [detail]
        detail = (detail + " ") * 4
    lis = "".join(f"<li>{e(b)}</li>" for b in bullets)
    stat = f'<div class="stat"><b>{e(s.get("stat", ""))}</b><span>{e(s.get("stat_label", ""))}</span></div>'
    return (f'<section class="slide"{style}><h2>{e(s["title"])}</h2><ul>{lis}</ul>{stat}'
            f'<p class="detail">{e(detail)}</p></section>')


def deck_html(slides: list[dict], theme: str, kind: str, seed: int) -> str:
    rng = random.Random(seed)
    css = BASE + THEMES[theme] + BAD_CSS.get(kind, "") + SUBTLE_CSS.get(kind, "")
    if kind == "text_wall":
        css += ".slide ul{font-size:19px!important;line-height:1.25!important;max-width:1080px!important}" \
               ".slide .stat{display:none}.slide .detail{position:static!important;margin-top:14px;font-size:16px!important}"
    body = "".join(slide_html(s, i, kind, rng) for i, s in enumerate(slides[:5]))
    return f"<!doctype html><html><head><meta charset='utf-8'><style>{css}</style></head><body>{body}</body></html>"


async def content(topic: str) -> list[dict]:
    import httpx

    from app.tool_routing.providers import deepinfra_key

    async with httpx.AsyncClient(timeout=300) as c:
        r = await c.post("https://api.deepinfra.com/v1/openai/chat/completions",
                         headers={"Authorization": f"Bearer {deepinfra_key()}"},
                         json={"model": "deepseek-ai/DeepSeek-V4-Pro", "temperature": 0.5, "max_tokens": 3000,
                               "response_format": {"type": "json_object"},
                               "messages": [{"role": "user", "content": CONTENT_PROMPT.format(topic=topic)}]})
        r.raise_for_status()
        return json.loads(r.json()["choices"][0]["message"]["content"])["slides"]


CHROME = str(Path.home() / "AppData/Local/ms-playwright/chromium_headless_shell-1243/chrome-headless-shell-win64/chrome-headless-shell.exe")


def render(deck: Path, out_dir: Path, ident: str) -> list[str]:
    """One PNG per slide with headless Chrome: each slide is written as its own page (same CSS) and screenshotted."""
    import re
    import subprocess

    src = deck.read_text(encoding="utf-8")
    head, body = src.split("<body>", 1)
    slides = re.findall(r"(?s)<section class=\"slide\".*?</section>", body)
    names = []
    for n, sec in enumerate(slides, 1):
        one = deck.with_name(f"{ident}-{n}.html")
        one.write_text(f"{head}<body style='margin:0;overflow:hidden'>{sec}</body></html>", encoding="utf-8")
        name = f"{ident}-{n}.png"
        subprocess.run([CHROME, "--no-sandbox", "--in-process-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
                        "--window-size=1280,720", f"--screenshot={(out_dir / name).resolve()}",
                        one.resolve().as_uri()],
                       check=True, capture_output=True, timeout=60)
        one.unlink()
        names.append(name)
    return names


async def build(out: Path) -> None:
    rng = random.Random(11)
    (out / "decks").mkdir(parents=True, exist_ok=True)
    (out / "png").mkdir(parents=True, exist_ok=True)
    cache = out / "content.json"
    texts = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    for t in TOPICS:
        if t not in texts:
            texts[t] = await content(t)
    cache.write_text(json.dumps(texts, ensure_ascii=False, indent=1), encoding="utf-8")
    subtle = "--subtle" in sys.argv
    themes = list(THEMES) if subtle else ["clean", "dark"]
    if subtle:                                                                     # 12 good, 4 per theme incl. plain
        plan = [(t, th, "good") for th in themes for t in rng.sample(TOPICS, 4)]
    else:
        plan = [(t, th, "good") for t in TOPICS for th in themes]                  # 12 good
    bad_kinds = (["mild_density", "small_text", "misaligned", "weak_contrast", "font_mix", "mild_density"] if subtle
                 else ["text_wall", "overflow", "low_contrast", "inconsistent", "tiny_text", "clutter"])
    for k in bad_kinds:                                                            # 18 bad
        for t in rng.sample(TOPICS, 3):
            plan.append((t, rng.choice(["clean", "dark"]), k))
    rng.shuffle(plan)
    why = {"good": "careful theme: clear hierarchy, one idea per slide, readable sizes, contrast, alignment",
           "text_wall": "slides crammed with long paragraphs and a dozen bullets",
           "overflow": "text runs off the slide and is cut off",
           "low_contrast": "pale text on a pale background: hard to read",
           "inconsistent": "every slide a different font, colour scheme and alignment",
           "tiny_text": "body text far too small to read on a screen",
           "clutter": "boxes overlap, rotate and nothing lines up",
           "mild_density": "busy slides: 6-7 bullets at a smaller size plus a paragraph",
           "small_text": "body text at 16px and notes at 13px: hard to read when projected",
           "misaligned": "elements shift position from slide to slide by 20-50px",
           "weak_contrast": "grey text on white well below readable contrast",
           "font_mix": "a different heading font on almost every slide"}
    rows = []
    for i, (topic, theme, kind) in enumerate(plan, 1):
        ident = f"d{i:02d}"
        deck = out / "decks" / f"{ident}.html"
        deck.write_text(deck_html(texts[topic], theme, kind, i), encoding="utf-8")
        pngs = await asyncio.to_thread(render, deck, out / "png", ident)   # sync Playwright, off the loop
        rows.append({"id": ident, "kind": "design", "task": f"Make a 5-slide presentation: {topic}",
                     "topic": topic, "theme": theme, "how": kind, "label": "good" if kind == "good" else "bad",
                     "why": why[kind], "pngs": pngs})
    (out / ("design_v2.jsonl" if subtle else "design_v1.jsonl")).write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                                         encoding="utf-8")
    print(f"wrote {len(rows)} decks to {out}")


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    asyncio.run(build(Path([a for a in sys.argv[1:] if not a.startswith("--")][0])))
