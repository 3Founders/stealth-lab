"""Measured design checks for HTML output (slides or a page): the parts of "taste" that code measures better than a model.

docs/blinkit/marketplace_pricing_and_quality.md §5.2. On the subtle design bench (2026-12-03) no vision model, not even
Gemini-3.5-flash, caught mixed heading fonts or 20-50px misalignment, and the cheap ones missed 16px body text; the
slide-generation literature (SlidesGen-Bench) found the same: computed metrics agree with people better than an LLM
judge. So these are measured in a real browser, and the vision judge is left what cannot be measured.

How: a copy of the page gets a small script that measures every slide (section.slide, .slide, or the whole page) and
writes the numbers into the DOM; headless Chromium loads it and dumps the DOM (`--dump-dom`), and we read them back.
No network: the page is a local file and Chromium runs with networking off.

Thresholds (1280x720 slide; a page is measured at 1280 wide):
  min text size       < 18px for body text on a slide (14px on a page)
  contrast            < 4.5:1 (3:1 for text >= 24px or bold >= 19px): WCAG 2.x AA
  overflow            text whose box runs past the slide's edge
  overlap             two text blocks overlapping by > 15% of the smaller one
  heading fonts       more than 2 distinct heading font families across slides
  alignment           the first heading's left edge differs across slides by > 12px (same for the main list)
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

MEASURE_JS = r"""
(function(){
 function rgba(s){var m=s.match(/rgba?\(([^)]+)\)/);if(!m)return null;var p=m[1].split(',').map(parseFloat);
  return {r:p[0],g:p[1],b:p[2],a:p.length>3?p[3]:1};}
 function lum(c){function f(v){v/=255;return v<=0.03928?v/12.92:Math.pow((v+0.055)/1.055,2.4);}
  return 0.2126*f(c.r)+0.7152*f(c.g)+0.0722*f(c.b);}
 function bgOf(el){while(el){var c=rgba(getComputedStyle(el).backgroundColor);if(c&&c.a>0.5)return c;el=el.parentElement;}
  return {r:255,g:255,b:255,a:1};}
 function blend(fg,bg){var a=fg.a;return {r:fg.r*a+bg.r*(1-a),g:fg.g*a+bg.g*(1-a),b:fg.b*a+bg.b*(1-a),a:1};}
 var slides=[].slice.call(document.querySelectorAll('section.slide,.slide'));
 var paged=slides.length===0; if(paged)slides=[document.body];
 var out=[];
 slides.forEach(function(s,i){
  var sr=s.getBoundingClientRect(); var rec={n:i+1,min_px:null,low_contrast:[],overflow:[],overlap:0,h_font:null,h_left:null,list_left:null};
  var blocks=[];
  var els=[].slice.call(s.querySelectorAll('*'));
  els.forEach(function(el){
   var own=[].slice.call(el.childNodes).filter(function(n){return n.nodeType===3&&n.textContent.trim().length>1;});
   if(!own.length)return; var st=getComputedStyle(el); if(st.visibility==='hidden'||st.display==='none'||parseFloat(st.opacity)===0)return;
   var r=el.getBoundingClientRect(); if(r.width<2||r.height<2)return;
   var px=parseFloat(st.fontSize); var txt=own.map(function(n){return n.textContent.trim();}).join(' ').slice(0,40);
   if(rec.min_px===null||px<rec.min_px)rec.min_px=px;
   var fg=rgba(st.color); if(fg){var bg=bgOf(el);var f=blend(fg,bg);var l1=lum(f),l2=lum(bg);
    var cr=(Math.max(l1,l2)+0.05)/(Math.min(l1,l2)+0.05); var large=px>=24||(px>=19&&parseInt(st.fontWeight)>=700);
    if(cr<(large?3:4.5))rec.low_contrast.push({text:txt,ratio:Math.round(cr*100)/100,px:px});}
   if(!paged&&(r.right>sr.right+2||r.bottom>sr.bottom+2||r.left<sr.left-2))rec.overflow.push(txt);
   if(st.display!=='inline')blocks.push(r);
  });
  for(var a=0;a<blocks.length;a++)for(var b=a+1;b<blocks.length;b++){var A=blocks[a],B=blocks[b];
   var w=Math.min(A.right,B.right)-Math.max(A.left,B.left),h=Math.min(A.bottom,B.bottom)-Math.max(A.top,B.top);
   if(w>0&&h>0){var small=Math.min(A.width*A.height,B.width*B.height);
    var inside=(A.left>=B.left&&A.right<=B.right&&A.top>=B.top&&A.bottom<=B.bottom)||(B.left>=A.left&&B.right<=A.right&&B.top>=A.top&&B.bottom<=A.bottom);
    if(!inside&&w*h>0.15*small)rec.overlap++;}}
  var h=s.querySelector('h1,h2,h3'); if(h){rec.h_font=getComputedStyle(h).fontFamily.split(',')[0].replace(/["']/g,'').trim();
   rec.h_left=Math.round(h.getBoundingClientRect().left-sr.left);}
  var ul=s.querySelector('ul,ol'); if(ul)rec.list_left=Math.round(ul.getBoundingClientRect().left-sr.left);
  out.push(rec);});
 var pre=document.createElement('pre');pre.id='__kell_measure';pre.textContent=JSON.stringify({paged:paged,slides:out});
 document.body.appendChild(pre);
})();
"""


def chromium() -> Optional[str]:
    """A headless Chromium: DESIGN_CHECK_CHROMIUM, Playwright's headless shell, or a system Chrome. None = cannot measure."""
    env = os.environ.get("DESIGN_CHECK_CHROMIUM")
    if env and Path(env).exists():
        return env
    home = Path.home()
    for pattern in ("AppData/Local/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-win64/chrome-headless-shell.exe",
                    ".cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell"):
        found = sorted(home.glob(pattern))
        if found:
            return str(found[-1])
    for p in ("/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome",
              r"C:\Program Files\Google\Chrome\Application\chrome.exe"):
        if Path(p).exists():
            return p
    return None


def measure(html: str, *, timeout: int = 60) -> Optional[dict]:
    """Load the page in headless Chromium with the measuring script; -> {"paged", "slides": [...]} or None."""
    exe = chromium()
    if exe is None:
        return None
    marked = html.replace("</body>", f"<script>{MEASURE_JS}</script></body>") if "</body>" in html \
        else html + f"<script>{MEASURE_JS}</script>"
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "page.html"
        page.write_text(marked, encoding="utf-8")
        try:
            r = subprocess.run([exe, "--headless=new", "--no-sandbox", "--in-process-gpu", "--hide-scrollbars",
                                "--window-size=1280,720", "--force-device-scale-factor=1", "--dump-dom",
                                "--proxy-server=127.0.0.1:9", "--proxy-bypass-list=<-loopback>",
                                "--virtual-time-budget=3000", page.resolve().as_uri()],
                               capture_output=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            return None
    m = re.search(r'<pre id="__kell_measure">(.*?)</pre>', r.stdout.decode("utf-8", "replace"), re.S)
    if not m:
        return None
    import html as _html
    try:
        return json.loads(_html.unescape(m.group(1)))
    except ValueError:
        return None


def problems(m: dict) -> list[str]:
    """The measurements -> the design problems a person would notice (empty = it measured clean)."""
    out: list[str] = []
    slides = m.get("slides") or []
    paged = m.get("paged")
    floor = 14 if paged else 18
    small = [s["n"] for s in slides if s.get("min_px") is not None and s["min_px"] < floor]
    if small:
        px = min(s["min_px"] for s in slides if s["n"] in small)
        out.append(f"text as small as {px:.0f}px on {'the page' if paged else 'slides ' + _list(small)} "
                   f"(at least {floor}px is readable)")
    low = [(s["n"], c) for s in slides for c in s.get("low_contrast") or []]
    if low:
        worst = min(low, key=lambda x: x[1]["ratio"])
        out.append(f"low contrast on {_list(sorted({n for n, _ in low}))}: e.g. \"{worst[1]['text']}\" at "
                   f"{worst[1]['ratio']}:1 (WCAG AA needs 4.5:1, 3:1 for large text)")
    over = [s["n"] for s in slides if s.get("overflow")] if not paged else []      # a page may scroll
    if over:
        out.append(f"text runs off the edge on slides {_list(over)}")
    lap = [s["n"] for s in slides if s.get("overlap")]
    if lap:
        out.append(f"text blocks overlap on slides {_list(lap)}")
    if not paged and len(slides) >= 3:
        fonts = {s["h_font"] for s in slides if s.get("h_font")}
        if len(fonts) > 2:
            out.append(f"{len(fonts)} different heading fonts across the slides ({', '.join(sorted(fonts))})")
        # Alignment: skip the title slide (its heading is laid out on purpose differently).
        for key, what in (("h_left", "headings"), ("list_left", "bullet lists")):
            xs = [s[key] for s in slides[1:] if s.get(key) is not None]
            if len(xs) >= 2 and max(xs) - min(xs) > 12:
                out.append(f"{what} do not line up across slides (left edges vary by {max(xs) - min(xs)}px)")
    return out


def _list(ns: list[int]) -> str:
    return ", ".join(str(n) for n in ns[:8]) + ("…" if len(ns) > 8 else "")


def check_html(html: str) -> dict:
    """-> {"measured": bool, "problems": [...]} for one HTML output."""
    m = measure(html)
    if m is None:
        return {"measured": False, "problems": []}
    return {"measured": True, "problems": problems(m), "slides": len(m.get("slides") or [])}


# --------------------------------------------------------------------------------------------------- the review

VISION_JUDGE = "google/gemini-3.1-flash-lite"      # 100% with these checks on both design benches (2026-12-03)

DESIGN_PROMPT = """You are a demanding presentation designer reviewing the slides an AI made for a paying customer. \
Judge only the visual DESIGN (not the wording or facts).

Fail the deck if ANY slide has a real design problem a customer would notice:
- text that runs off the slide, is cut off, or overlaps other elements
- text too small to read when presented
- poor contrast, or clashing colours that strain reading
- a wall of text: long paragraphs or far too many bullets for one slide
- inconsistency across slides: fonts, colours, sizes or alignment change without reason
- clutter: elements misaligned, rotated, or piled on top of each other

Pass a clean, consistent, readable deck even if it is plain.

Answer with JSON only: {"verdict": "pass" | "fail", "problems": ["<slide n: short reason>", ...]}"""


def screenshots(html: str, *, max_slides: int = 8) -> list[bytes]:
    """PNG bytes, one per slide (or one of the page), rendered by headless Chromium with networking off."""
    exe = chromium()
    if exe is None:
        return []
    head, sep, body = html.partition("<body")
    sections = re.findall(r"(?s)<section[^>]*class=\"[^\"]*slide[^\"]*\"[^>]*>.*?</section>", html)
    pages = ([f"{head}<body style='margin:0;overflow:hidden'>{s}</body></html>" for s in sections[:max_slides]]
             if sections and sep else [html])
    shots: list[bytes] = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, page_html in enumerate(pages):
            page, png = Path(tmp) / f"p{i}.html", Path(tmp) / f"p{i}.png"
            page.write_text(page_html, encoding="utf-8")
            try:
                subprocess.run([exe, "--headless=new", "--no-sandbox", "--in-process-gpu", "--hide-scrollbars",
                                "--window-size=1280,720", "--force-device-scale-factor=1", f"--screenshot={png}",
                                "--proxy-server=127.0.0.1:9", "--proxy-bypass-list=<-loopback>",
                                "--virtual-time-budget=3000", page.resolve().as_uri()],
                               capture_output=True, timeout=60)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if png.exists():
                shots.append(png.read_bytes())
    return shots


async def vision_verdict(shots: list[bytes], task: str, *, ask=None) -> Optional[dict]:
    """The vision judge on the rendered slides. -> {"verdict", "problems"} or None (no answer)."""
    import base64
    import io

    from PIL import Image

    from app.execution.run_judge import DEEPINFRA_CHAT, _parse

    content: list[dict] = [{"type": "text", "text": f"The customer asked: {task[:1500]}\nHere are the slides, in order."}]
    for n, png in enumerate(shots, 1):
        im = Image.open(io.BytesIO(png)).convert("RGB")
        im = im.resize((960, int(im.height * 960 / im.width)))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=82)
        content += [{"type": "text", "text": f"Slide {n}:"},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,"
                                                               + base64.b64encode(buf.getvalue()).decode()}}]
    messages = [{"role": "system", "content": DESIGN_PROMPT}, {"role": "user", "content": content}]
    if ask is not None:
        return await ask(VISION_JUDGE, messages)
    import httpx

    from app.tool_routing.providers import deepinfra_key

    key = deepinfra_key()
    if not key:
        return None
    async with httpx.AsyncClient(timeout=120) as c:
        try:
            r = await c.post(DEEPINFRA_CHAT, headers={"Authorization": f"Bearer {key}"},
                             json={"model": VISION_JUDGE, "messages": messages, "temperature": 0, "max_tokens": 1200})
        except httpx.HTTPError:
            return None
    if r.status_code != 200:
        return None
    body = r.json()
    from app.execution import judge_spend

    judge_spend.note(VISION_JUDGE, body)
    return _parse(((body.get("choices") or [{}])[0].get("message") or {}).get("content") or "")


def looks_like_html(text: str) -> bool:
    t = (text or "").lstrip()[:2000].lower()
    return t.startswith("<!doctype html") or "<html" in t or ("<section" in t and "slide" in t)


async def review(html: str, task: str, *, ask=None) -> dict:
    """Measured checks, then the vision judge; the design fails if either finds a problem.
    -> {"verdict": pass|fail|unjudged, "problems": [...], "measured": bool, "by": {...}}"""
    import asyncio

    checked = await asyncio.to_thread(check_html, html)
    shots = await asyncio.to_thread(screenshots, html) if checked["measured"] else []
    seen = await vision_verdict(shots, task, ask=ask) if shots else None
    problems = list(checked["problems"])
    if seen and seen["verdict"] == "fail":
        problems += [p for p in seen["problems"] if p not in problems]
    by = {"measured": "fail" if checked["problems"] else ("pass" if checked["measured"] else "not measured"),
          VISION_JUDGE.split("/")[-1]: seen["verdict"] if seen else "no answer"}
    if not checked["measured"] and not seen:
        return {"verdict": "unjudged", "problems": [], "measured": False, "by": by}
    return {"verdict": "fail" if problems else "pass", "problems": problems[:8], "measured": checked["measured"], "by": by}
