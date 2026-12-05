"""Writes compositions/*.html and index.html for the kell film (see SPEC.md). Run: python build_scenes.py"""
from pathlib import Path

ROOT = Path(__file__).parent
COMP = ROOT / "compositions"
COMP.mkdir(exist_ok=True)

BASE = """
@font-face { font-family: 'Barlow'; src: url('assets/fonts/barlow-latin-400-normal.woff2') format('woff2'); font-weight: 400; }
@font-face { font-family: 'Barlow'; src: url('assets/fonts/barlow-latin-500-normal.woff2') format('woff2'); font-weight: 500; }
@font-face { font-family: 'Barlow'; src: url('assets/fonts/barlow-latin-600-normal.woff2') format('woff2'); font-weight: 600; }
#root { position: absolute; inset: 0; background: #F8F6EF; color: #171717; font-family: 'Barlow', sans-serif; overflow: hidden; }
.t-title { position: absolute; font-size: 112px; font-weight: 500; letter-spacing: -0.015em; line-height: 1.02; }
.t-sub { position: absolute; font-size: 40px; font-weight: 400; color: #777773; }
.panel { position: absolute; background: #FFFFFF; border-radius: 22px; box-shadow: 0 24px 60px rgba(0,0,0,.12); border: 1px solid rgba(23,23,23,.13); }
.cursor { position: absolute; width: 64px; height: 64px; z-index: 50; }
.hl { background: #FFD21F; padding: 0 10px; border-radius: 6px; }
"""

CURSOR = ('<svg class="cursor {cls}" id="{id}" viewBox="0 0 24 24"><path d="M4 2l15 11-7 1-4 7z" fill="#171717" '
          'stroke="#fff" stroke-width="1.4" stroke-linejoin="round"/></svg>')


def scene(sid: str, dur: float, css: str, body: str, js: str) -> str:
    return f"""<template>
  <style>{BASE}{css}</style>
  <div id="root" data-composition-id="{sid}" data-width="1920" data-height="1080">
{body}
  </div>
  <script>
    const tl = gsap.timeline({{ paused: true }});
{js}
    window.__timelines["{sid}"] = tl;
  </script>
</template>
"""


S = {}

# S1 -------------------------------------------------------------------- tabs pile up
tabs = ["market size india - Search", "competitors.xlsx", "draft v3 FINAL.docx", "AI chat - rewrite intro",
        "notes.txt", "pricing page - Bito", "report template", "sources?? - Search"]
tab_html = "\n".join(
    f'    <div class="tab clip" id="s1-tab{i}" data-start="0" data-duration="3.5" style="left:{60 + (i % 4) * 450}px; top:{60 + (i // 4) * 92}px">'
    f'<i></i><span>{t}</span><b>x</b></div>' for i, t in enumerate(tabs))
todo_rows = "\n".join(
    f'      <div class="row"><span class="bar" style="width:{w}px"></span>{tag}</div>' for w, tag in
    [(620, ""), (540, '<em class="todo" id="s1-todo0">[TODO: market size]</em>'), (700, ""),
     (480, '<em class="todo" id="s1-todo1">[TODO: sources]</em>'), (600, ""), (360, '<em class="todo" id="s1-todo2">[TODO: finish]</em>')])
S["s1"] = scene("s1", 3.5, """
.tab { position: absolute; width: 430px; height: 76px; background: #fff; border: 1px solid rgba(23,23,23,.18); border-radius: 14px 14px 4px 4px;
  display: flex; align-items: center; gap: 14px; padding: 0 20px; font-size: 28px; box-shadow: 0 8px 20px rgba(0,0,0,.06); }
.tab i { width: 20px; height: 20px; border-radius: 50%; background: #c9c6bd; flex: none; }
.tab span { flex: 1; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tab b { color: #777773; font-weight: 400; }
#s1-doc { left: 60px; top: 300px; width: 1000px; height: 560px; padding: 54px 60px; display: grid; gap: 30px; align-content: start; }
#s1-doc .row { display: flex; align-items: center; gap: 22px; }
#s1-doc .bar { height: 22px; border-radius: 11px; background: #e4e1d8; display: block; }
.todo { font-style: normal; font-size: 30px; color: #b42318; font-weight: 600; }
#s1-title { left: 1130px; top: 520px; width: 760px; }
""", f"""{tab_html}
    <div class="panel clip" id="s1-doc" data-start="0" data-duration="3.5">
{todo_rows}
    </div>
    <h1 class="t-title clip" id="s1-title" data-start="0" data-duration="3.5">Started.<br>Not finished.</h1>""", """
    tl.fromTo("#s1-doc", { y: 20 }, { y: 0, duration: 0.5, ease: "power3.out" }, 0);
    for (let i = 2; i < 8; i++) tl.fromTo("#s1-tab" + i, { y: -40, opacity: 0, rotation: -2 }, { y: 0, opacity: 1, rotation: 0, duration: 0.35, ease: "power3.out" }, 0.1 + (i - 2) * 0.2);
    for (let i = 0; i < 3; i++) tl.fromTo("#s1-todo" + i, { opacity: 0, scale: 0.8 }, { opacity: 1, scale: 1, duration: 0.25, ease: "back.out(1.6)" }, 0.7 + i * 0.35);
    tl.fromTo("#s1-title", { x: 20 }, { x: 0, duration: 0.5, ease: "power3.out" }, 0);
""")

# S2 -------------------------------------------------------------------- the unchecked answer
S["s2"] = scene("s2", 3.5, """
#s2-chat { left: 90px; top: 150px; width: 1050px; height: 780px; padding: 56px; display: grid; gap: 34px; align-content: start; font-size: 34px; line-height: 1.45; }
.me { justify-self: end; background: #F8F6EF; border-radius: 22px; padding: 22px 28px; max-width: 760px; }
.ai { display: grid; gap: 14px; }
.ai p { margin: 0; overflow: hidden; white-space: nowrap; }
.cite { color: #b42318; font-weight: 600; }
#s2-q { position: absolute; left: 1010px; top: 640px; width: 120px; height: 120px; border-radius: 50%; background: #171717; color: #F8F6EF;
  font-size: 84px; font-weight: 600; display: grid; place-items: center; }
#s2-title { left: 1200px; top: 420px; width: 680px; }
""", f"""    <div class="panel clip" id="s2-chat" data-start="0" data-duration="3.5">
      <div class="me">Write a market research report on AI code review in India.</div>
      <div class="ai">
        <p id="s2-l0">Here is a draft of your report.</p>
        <p id="s2-l1">The market is growing quickly, driven by</p>
        <p id="s2-l2">adoption across engineering teams.</p>
        <p id="s2-l3">Market size: <span class="cite">[citation needed]</span></p>
      </div>
    </div>
    <div class="clip" id="s2-q" data-start="0" data-duration="3.5">?</div>
    <h1 class="t-title clip" id="s2-title" data-start="0" data-duration="3.5">And is it even right?</h1>""", """
    tl.fromTo("#s2-chat", { y: 40, opacity: 0 }, { y: 0, opacity: 1, duration: 0.45, ease: "power3.out" }, 0);
    for (let i = 0; i < 4; i++) tl.fromTo("#s2-l" + i, { clipPath: "inset(0 100% 0 0)" }, { clipPath: "inset(0 0% 0 0)", duration: 0.4, ease: "none" }, 0.35 + i * 0.4);
    tl.fromTo("#s2-q", { scale: 0, opacity: 0 }, { scale: 1, opacity: 1, duration: 0.4, ease: "back.out(1.6)" }, 2.1);
    tl.fromTo("#s2-title", { x: 60, opacity: 0 }, { x: 0, opacity: 1, duration: 0.5, ease: "power3.out" }, 1.2);
""")

# S3 -------------------------------------------------------------------- one search
query = "market research report"
chars = "".join(f'<span class="ch" id="s3-c{i}">{c if c != " " else "&nbsp;"}</span>' for i, c in enumerate(query))
S["s3"] = scene("s3", 3.5, """
#s3-pill { position: absolute; left: 260px; top: 470px; width: 1400px; height: 140px; background: #fff; border: 2px solid #171717; border-radius: 999px;
  display: flex; align-items: center; gap: 28px; padding: 0 16px 0 48px; box-shadow: 0 0 0 10px #FFF1A8; }
#s3-pill svg { width: 52px; height: 52px; flex: none; }
#s3-text { flex: 1; font-size: 56px; white-space: nowrap; }
#s3-ph { position: absolute; left: 140px; font-size: 52px; color: #9a978e; }
#s3-btn { background: #171717; color: #F8F6EF; border-radius: 999px; font-size: 44px; font-weight: 500; padding: 22px 52px; }
#s3-title { left: 260px; top: 250px; width: 1400px; font-size: 96px; }
.ch { opacity: 0; }
""", f"""    <h1 class="t-title clip" id="s3-title" data-start="0" data-duration="3.5">One place to get it done</h1>
    <div class="clip" id="s3-pill" data-start="0" data-duration="3.5">
      <svg viewBox="0 0 24 24" fill="none" stroke="#777773" stroke-width="2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>
      <span id="s3-ph">Search Ways, e.g. a market research report</span>
      <span id="s3-text">{chars}</span>
      <span id="s3-btn">Search</span>
    </div>""", f"""
    tl.fromTo("#s3-pill", {{ scale: 0.55, opacity: 0 }}, {{ scale: 1, opacity: 1, duration: 0.6, ease: "expo.inOut" }}, 0);
    tl.fromTo("#s3-title", {{ y: 30, opacity: 0 }}, {{ y: 0, opacity: 1, duration: 0.5, ease: "power3.out" }}, 0.35);
    tl.fromTo("#s3-ph", {{ opacity: 1 }}, {{ opacity: 0, duration: 0.1 }}, 1.0);
    for (let i = 0; i < {len(query)}; i++) tl.fromTo("#s3-c" + i, {{ opacity: 0 }}, {{ opacity: 1, duration: 0.01 }}, 1.0 + i * 0.04);
    tl.fromTo("#s3-btn", {{ scale: 1 }}, {{ scale: 0.92, duration: 0.08, yoyo: true, repeat: 1, ease: "power2.inOut" }}, 2.75);
""")

# S4 -------------------------------------------------------------------- the Way card
S["s4"] = scene("s4", 3.5, """
#s4-bar { position: absolute; left: 260px; top: 60px; width: 1400px; height: 96px; background: #fff; border: 1px solid rgba(23,23,23,.4); border-radius: 999px;
  display: flex; align-items: center; padding: 0 40px; font-size: 40px; gap: 20px; }
#s4-card { left: 420px; top: 210px; width: 1080px; height: 800px; overflow: hidden; }
#s4-thumb { height: 420px; background: linear-gradient(135deg, #e9a978, #d97a56); position: relative; }
#s4-thumb i { position: absolute; border-radius: 26px; background: rgba(255,255,255,.35); }
#s4-body { padding: 40px 50px; display: grid; gap: 18px; }
#s4-body h2 { margin: 0; font-size: 50px; font-weight: 500; line-height: 1.15; }
#s4-body .facts { font-size: 32px; color: #777773; display: flex; gap: 28px; }
.ghost { position: absolute; top: 260px; width: 300px; height: 700px; background: #fff; border-radius: 22px; opacity: .55; border: 1px solid rgba(23,23,23,.13); }
""", f"""    <div class="clip" id="s4-bar" data-start="0" data-duration="3.5">
      <svg viewBox="0 0 24 24" width="40" height="40" fill="none" stroke="#777773" stroke-width="2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>market research report</div>
    <div class="ghost clip" id="s4-g0" data-start="0" data-duration="3.5" style="left:60px"></div>
    <div class="ghost clip" id="s4-g1" data-start="0" data-duration="3.5" style="left:1560px"></div>
    <div class="panel clip" id="s4-card" data-start="0" data-duration="3.5">
      <div id="s4-thumb"><i style="left:80px;top:90px;width:300px;height:150px"></i><i style="left:640px;top:200px;width:200px;height:200px;border-radius:50%"></i></div>
      <div id="s4-body">
        <h2>Market research: size a market, map competitors and recommend an entry</h2>
        <div class="facts"><span>Fully AI</span><span>10 steps</span><span>AI approved</span></div>
      </div>
    </div>
    {CURSOR.format(cls="clip", id="s4-cur").replace('class="cursor clip"', 'class="cursor clip" data-start="0" data-duration="3.5"')}""", """
    tl.fromTo("#s4-bar", { y: 380, scale: 1.05 }, { y: 0, scale: 1, duration: 0.6, ease: "expo.inOut" }, 0);
    tl.fromTo("#s4-card", { y: 200, opacity: 0 }, { y: 0, opacity: 1, duration: 0.6, ease: "power3.out" }, 0.3);
    tl.fromTo("#s4-cur", { x: 1900, y: 1000 }, { x: 960, y: 520, duration: 0.8, ease: "power2.inOut" }, 1.4);
    tl.to("#s4-card", { scale: 0.98, duration: 0.08, yoyo: true, repeat: 1 }, 2.3);
    tl.to("#s4-card", { scale: 1.06, duration: 0.6, ease: "expo.inOut" }, 2.6);
""")

# S5 -------------------------------------------------------------------- the buy box
S["s5"] = scene("s5", 4.5, """
#s5-box { left: 1010px; top: 150px; width: 820px; height: 800px; padding: 60px 64px; display: grid; gap: 34px; align-content: start; }
#s5-price { display: flex; align-items: baseline; gap: 16px; }
#s5-price b { font-size: 120px; font-weight: 500; letter-spacing: -0.01em; }
#s5-price span { font-size: 40px; color: #777773; }
#s5-illus { font-size: 28px; color: #777773; border: 1px solid rgba(23,23,23,.25); border-radius: 999px; padding: 4px 14px; justify-self: start; }
#s5-buy { background: #171717; color: #F8F6EF; border-radius: 999px; font-size: 46px; font-weight: 500; text-align: center; padding: 30px 0; }
#s5-prom { display: grid; gap: 22px; border-top: 1px solid rgba(23,23,23,.13); padding-top: 32px; font-size: 34px; color: #4a4a46; }
#s5-prom div { display: grid; grid-template-columns: 44px 1fr; }
#s5-prom div::before { content: "\\2713"; color: #171717; font-weight: 600; }
#s5-p0 { position: relative; }
#s5-mark { position: absolute; left: 44px; bottom: -6px; height: 10px; width: 620px; background: #FFD21F; transform-origin: left center; border-radius: 5px; }
#s5-title { left: 90px; top: 380px; width: 860px; }
""", f"""    <h1 class="t-title clip" id="s5-title" data-start="0" data-duration="4.5">Checked before you pay</h1>
    <div class="panel clip" id="s5-box" data-start="0" data-duration="4.5">
      <div id="s5-price"><b>&#8377;29</b><span>per run</span></div>
      <span id="s5-illus">illustrative price</span>
      <div id="s5-buy">Buy now</div>
      <div id="s5-prom">
        <div id="s5-p0">Charged only if the result passes kell&rsquo;s quality check<i id="s5-mark"></i></div>
        <div>Free retry, and a refund if it fails twice</div>
        <div>Secure payment by Razorpay</div>
      </div>
    </div>
    {CURSOR.format(cls="clip", id="s5-cur").replace('class="cursor clip"', 'class="cursor clip" data-start="0" data-duration="4.5"')}""", """
    tl.fromTo("#s5-box", { x: 160, opacity: 0, scale: 0.94 }, { x: 0, opacity: 1, scale: 1, duration: 0.6, ease: "expo.inOut" }, 0);
    tl.fromTo("#s5-title", { x: -60, opacity: 0 }, { x: 0, opacity: 1, duration: 0.5, ease: "power3.out" }, 0.3);
    tl.to("#s5-box", { scale: 1.16, transformOrigin: "50% 75%", duration: 0.6, ease: "expo.inOut" }, 1.2);
    tl.fromTo("#s5-mark", { scaleX: 0 }, { scaleX: 1, duration: 0.5, ease: "power2.inOut" }, 1.6);
    tl.to("#s5-box", { scale: 1, duration: 0.5, ease: "expo.inOut" }, 2.7);
    tl.fromTo("#s5-cur", { x: 1900, y: 1060 }, { x: 1420, y: 520, duration: 0.6, ease: "power2.inOut" }, 3.1);
    tl.fromTo("#s5-buy", { scale: 1 }, { scale: 0.95, duration: 0.08, yoyo: true, repeat: 1 }, 3.8);
""")

# S6 -------------------------------------------------------------------- every step checked
rail = [("&#8627;", "Inputs", "x"), ("1", "Research brief: market boundary, questions and decision", "d"),
        ("2", "Source map: authoritative sources and what each covers", "d"),
        ("3", "Source evidence: market-size figures, definitions and dates", "r"), ("+", "7 more steps", "w")]
rail_html = "\n".join(
    f'        <div class="ri" id="s6-ri{i}" data-k="{k}"><span class="mk" id="s6-mk{i}">{n}</span><span>{t}</span></div>'
    for i, (n, t, k) in enumerate(rail))
S["s6"] = scene("s6", 8.0, """
#s6-frame { left: 90px; top: 210px; width: 1740px; height: 820px; display: grid; grid-template-columns: 560px 1fr; overflow: hidden; }
#s6-rail { background: #F8F6EF; border-right: 1px solid rgba(23,23,23,.13); padding: 28px 22px; display: grid; gap: 10px; align-content: start; }
.ri { display: grid; grid-template-columns: 52px 1fr; gap: 16px; align-items: center; font-size: 28px; line-height: 1.3; padding: 14px 16px; border-radius: 14px; color: #4a4a46; }
.ri[data-k="r"] { background: #FFF1A8; color: #171717; font-weight: 500; }
.mk { width: 46px; height: 46px; border-radius: 50%; border: 2px solid rgba(23,23,23,.7); display: grid; place-items: center; font-size: 28px; }
#s6-page { padding: 50px 60px; display: grid; gap: 26px; align-content: start; position: relative; }
#s6-page h2 { margin: 0; font-size: 46px; font-weight: 500; line-height: 1.2; }
#s6-page .meta { font-size: 28px; color: #777773; }
.ln { height: 20px; border-radius: 10px; background: #e7e4dc; }
#s6-badge { position: absolute; left: 60px; top: 560px; display: flex; align-items: center; gap: 18px; font-size: 34px; padding: 22px 30px; border-radius: 18px;
  border: 2px solid #171717; background: #fff; }
#s6-badge2 { position: absolute; left: 60px; top: 560px; display: flex; align-items: center; gap: 18px; font-size: 34px; padding: 22px 30px; border-radius: 18px;
  background: #FFD21F; font-weight: 500; }
#s6-redo { position: absolute; left: 60px; top: 680px; font-size: 30px; color: #193A70; }
#s6-title { left: 90px; top: 50px; width: 1740px; font-size: 96px; }
""", f"""    <h1 class="t-title clip" id="s6-title" data-start="0" data-duration="8">Every step checked. Redone if not.</h1>
    <div class="panel clip" id="s6-frame" data-start="0" data-duration="8">
      <div id="s6-rail">
{rail_html}
      </div>
      <div id="s6-page">
        <span class="meta">Step 3 of 10</span>
        <h2>Source evidence: market-size figures, definitions and dates</h2>
        <div class="ln" style="width:92%"></div><div class="ln" style="width:84%"></div><div class="ln" style="width:88%"></div><div class="ln" style="width:60%"></div>
        <div id="s6-badge">2 reviewers: not yet &middot; two figures have no source</div>
        <div id="s6-badge2">&#10003; 2 reviewers: passed</div>
        <div id="s6-redo">Redone with the reviewers&rsquo; reasons&hellip;</div>
      </div>
    </div>""", """
    tl.fromTo("#s6-frame", { y: 120, opacity: 0 }, { y: 0, opacity: 1, duration: 0.6, ease: "power3.out" }, 0);
    tl.fromTo("#s6-title", { y: 30, opacity: 0 }, { y: 0, opacity: 1, duration: 0.5, ease: "power3.out" }, 0.3);
    tl.fromTo("#s6-mk1", { backgroundColor: "#ffffff" }, { backgroundColor: "#171717", color: "#F8F6EF", duration: 0.2 }, 0.8);
    tl.fromTo("#s6-mk2", { backgroundColor: "#ffffff" }, { backgroundColor: "#171717", color: "#F8F6EF", duration: 0.2 }, 1.2);
    tl.fromTo("#s6-badge", { scale: 0.6, opacity: 0 }, { scale: 1, opacity: 1, duration: 0.4, ease: "back.out(1.6)" }, 2.0);
    tl.fromTo("#s6-redo", { opacity: 0 }, { opacity: 1, duration: 0.3 }, 2.8);
    tl.to("#s6-badge", { opacity: 0, duration: 0.25, ease: "power2.in" }, 4.8);
    tl.to("#s6-redo", { opacity: 0, duration: 0.25 }, 4.8);
    tl.fromTo("#s6-badge2", { scale: 0.6, opacity: 0 }, { scale: 1, opacity: 1, duration: 0.45, ease: "back.out(1.6)" }, 5.0);
    tl.fromTo("#s6-mk3", { backgroundColor: "#ffffff" }, { backgroundColor: "#171717", color: "#F8F6EF", duration: 0.2 }, 5.4);
""")

# S7 -------------------------------------------------------------------- the result
S["s7"] = scene("s7", 4.5, """
#s7-frame { left: 90px; top: 210px; width: 1740px; height: 820px; padding: 60px 80px; display: grid; gap: 30px; align-content: start; }
#s7-frame .meta { font-size: 28px; color: #777773; letter-spacing: .06em; text-transform: uppercase; }
#s7-frame h2 { margin: 0; font-size: 60px; font-weight: 500; }
.fhead { display: flex; justify-content: space-between; align-items: center; font-size: 34px; font-weight: 500; }
.dl { font-size: 30px; font-weight: 500; border: 2px solid #171717; border-radius: 999px; padding: 12px 30px; }
.fr { display: flex; align-items: center; gap: 24px; font-size: 36px; border-top: 1px solid rgba(23,23,23,.13); padding: 24px 0; }
.fr .nm { font-family: 'JetBrains Mono', monospace; font-size: 34px; }
.fr .sz { color: #777773; flex: 1; }
.fr .b { font-size: 28px; border: 1.5px solid rgba(23,23,23,.8); border-radius: 999px; padding: 8px 26px; }
#s7-more { font-size: 32px; color: #777773; }
#s7-title { left: 90px; top: 50px; width: 1740px; font-size: 96px; }
""", """    <h1 class="t-title clip" id="s7-title" data-start="0" data-duration="4.5">Done. Not just started.</h1>
    <div class="panel clip" id="s7-frame" data-start="0" data-duration="4.5">
      <span class="meta">Results &middot; ran on this computer</span>
      <h2>What this run produced</h2>
      <div class="fhead"><span>Files (9)</span><span class="dl" id="s7-all">Download all</span></div>
      <div class="fr" id="s7-r0"><span class="nm">research-brief.md</span><span class="sz">5 KB</span><span class="b">View</span><span class="b">Download</span></div>
      <div id="s7-more">and 8 more files from the run&rsquo;s steps</div>
    </div>""", """
    tl.fromTo("#s7-frame", { scale: 0.9, opacity: 0 }, { scale: 1, opacity: 1, duration: 0.6, ease: "expo.inOut" }, 0);
    tl.fromTo("#s7-title", { y: 30, opacity: 0 }, { y: 0, opacity: 1, duration: 0.5, ease: "power3.out" }, 0.5);
    tl.fromTo("#s7-r0", { x: -80, opacity: 0 }, { x: 0, opacity: 1, duration: 0.45, ease: "power3.out" }, 0.9);
    tl.fromTo("#s7-more", { opacity: 0 }, { opacity: 1, duration: 0.4 }, 1.4);
    tl.fromTo("#s7-all", { backgroundColor: "rgba(255,210,31,0)" }, { backgroundColor: "#FFD21F", duration: 0.3 }, 2.2);
""")

# S8 -------------------------------------------------------------------- the claim
S["s8"] = scene("s8", 3.5, """
#s8-a { left: 150px; top: 330px; width: 1620px; font-size: 150px; }
#s8-b { left: 156px; top: 560px; width: 1620px; font-size: 48px; }
""", """    <h1 class="t-title clip" id="s8-a" data-start="0" data-duration="3.5">Not right? <span class="hl">You don&rsquo;t pay.</span></h1>
    <p class="t-sub clip" id="s8-b" data-start="0" data-duration="3.5">Free retry. Refund if it fails twice.</p>""", """
    tl.fromTo("#s8-a", { y: 50, opacity: 0 }, { y: 0, opacity: 1, duration: 0.5, ease: "power3.out" }, 0.1);
    tl.fromTo("#s8-b", { y: 30, opacity: 0 }, { y: 0, opacity: 1, duration: 0.5, ease: "power3.out" }, 0.8);
""")

# S9 -------------------------------------------------------------------- one slot, three products
items = [("Run Ways on your computer", "kell for Windows"), ("Work with your team and agents", "Rooms"),
         ("Know how to get something done?", "Publish a Way and earn from every run")]
slot = "\n".join(
    f'    <div class="slot clip" id="s9-i{i}" data-start="0" data-duration="7"><h2>{a}</h2><p>{b}</p></div>' for i, (a, b) in enumerate(items))
S["s9"] = scene("s9", 7.0, """
.slot { position: absolute; left: 150px; top: 360px; width: 1620px; }
.slot h2 { margin: 0; font-size: 104px; font-weight: 500; letter-spacing: -0.015em; }
.slot p { margin: 18px 0 0; font-size: 50px; color: #777773; }
#s9-tag { position: absolute; left: 154px; top: 290px; font-size: 32px; color: #777773; }
""", f"""    <span class="clip" id="s9-tag" data-start="0" data-duration="7">Also from kell</span>
{slot}""", """
    tl.fromTo("#s9-tag", { opacity: 0 }, { opacity: 1, duration: 0.3 }, 0);
    const T = [0.1, 2.4, 4.7];
    for (let i = 0; i < 3; i++) {
      tl.fromTo("#s9-i" + i, { opacity: 0, y: 70 }, { opacity: 1, y: 0, duration: 0.45, ease: "power3.out" }, T[i]);
      if (i < 2) tl.to("#s9-i" + i, { opacity: 0, y: -70, duration: 0.3, ease: "power2.in" }, T[i + 1] - 0.32);
    }
""")

# S10 ------------------------------------------------------------------- end card
S["s10"] = scene("s10", 4.0, """
#s10-word { position: absolute; left: 610px; top: 250px; width: 700px; height: 385px; }
#s10-url { position: absolute; left: 0; width: 1920px; top: 680px; text-align: center; font-size: 46px; color: #4a4a46; }
#s10-btn { position: absolute; left: 790px; top: 780px; width: 340px; text-align: center; background: #171717; color: #F8F6EF; border-radius: 999px;
  font-size: 44px; font-weight: 500; padding: 24px 0; }
""", """    <img class="clip" id="s10-word" data-start="0" data-duration="4" src="assets/img/kel-wordmark.png" alt="kell">
    <p class="clip" id="s10-url" data-start="0" data-duration="4">kell.org.in</p>
    <div class="clip" id="s10-btn" data-start="0" data-duration="4">Find a Way</div>""", """
    tl.fromTo("#s10-word", { scale: 0.4, rotation: -6, opacity: 0 }, { scale: 1, rotation: 0, opacity: 1, duration: 0.6, ease: "back.out(1.6)" }, 0.1);
    tl.fromTo("#s10-url", { opacity: 0, y: 20 }, { opacity: 1, y: 0, duration: 0.4, ease: "power3.out" }, 0.8);
    tl.fromTo("#s10-btn", { opacity: 0, scale: 0.9 }, { opacity: 1, scale: 1, duration: 0.4, ease: "back.out(1.6)" }, 1.05);
""")

# Sound: only on visible actions (SPEC.md). Each clip is placed so its measured peak lands one frame after its picture.
F = 1 / 30
def clip(cid, src, peak_at, peak_in_file, dur, vol, media_start=0.0, track=5):
    start = round(peak_at + F - (peak_in_file - media_start), 3)
    return (f'    <audio id="{cid}" class="clip" src="assets/sfx/{src}" data-start="{start}" data-duration="{dur}" '
            f'data-media-start="{media_start}" data-volume="{vol}" data-track-index="{track}"></audio>')
SFX = [
    clip("a-tab0", "click.mp3", 0.1, 0.073, 0.3, 0.355), clip("a-tab1", "click.mp3", 0.5, 0.073, 0.3, 0.35),
    clip("a-tab2", "click.mp3", 0.9, 0.073, 0.3, 0.35),
    clip("a-cut1", "whoosh.mp3", 7.0, 2.503, 1.6, 0.55, media_start=1.7, track=6),
    clip("a-type", "typing.mp3", 8.0, 0.454, 1.0, 0.5),
    clip("a-search", "click.mp3", 9.75, 0.073, 0.3, 0.35),
    clip("a-card", "click.mp3", 12.8, 0.073, 0.3, 0.35),
    clip("a-buy", "click.mp3", 17.8, 0.073, 0.3, 0.35),
    clip("a-pass", "click.mp3", 23.5, 0.073, 0.3, 0.35),
    clip("a-riser", "riser.mp3", 26.95, 3.472, 4.3, 0.5, track=7),
    clip("a-cut2", "whoosh.mp3", 36.9, 2.503, 1.6, 0.45, media_start=1.9, track=6),
    clip("a-end", "click.mp3", 42.55, 0.073, 0.3, 0.35),
]

# Narration: HeyGen "Janet" (the website film's voice, kel-film-2/make_voice.py), one file per line (make_voice.py).
VOICE_AT = {"v1": 0.3, "v2": 7.2, "v3": 14.2, "v4": 19.3, "v5": 26.7, "v6": 31.0, "v7": 35.6, "v8": 42.1}
import json as _json
_dur = _json.loads((ROOT / "assets/voice/durations.json").read_text(encoding="utf-8"))
VOICE = [f'    <audio id="a-{k}" class="clip" src="assets/voice/{k}.wav" data-start="{t}" data-duration="{round(_dur[k]["duration"], 2)}" '
         f'data-volume="1" data-track-index="9"></audio>' for k, t in VOICE_AT.items()]
# Music: the October track (the website film's), entered 44.4 s in so its own ending lands on the end card.
MUSIC = ['    <audio id="a-music" class="clip" src="assets/music/october.mp3" data-start="0" data-duration="45.5" '
         'data-media-start="44.4" data-volume="0.16" data-fade-in="0.4" data-fade-out="1.2" data-track-index="8"></audio>']
SFX = SFX + VOICE + MUSIC

for sid, html in S.items():
    (COMP / f"{sid}.html").write_text(html, encoding="utf-8")

TIMING = [("s1", 0, 3.5), ("s2", 3.5, 3.5), ("s3", 7.0, 3.5), ("s4", 10.5, 3.5), ("s5", 14.0, 4.5), ("s6", 18.5, 8.0),
          ("s7", 26.5, 4.5), ("s8", 31.0, 3.5), ("s9", 34.5, 7.0), ("s10", 41.5, 4.0)]
hosts = "\n".join(
    f'      <div id="{sid}" data-composition-id="{sid}" data-composition-src="compositions/{sid}.html" data-start="{st}" '
    f'data-duration="{d}" data-track-index="1" data-track-kind="graphics" data-width="1920" data-height="1080"></div>'
    for sid, st, d in TIMING)
total = TIMING[-1][1] + TIMING[-1][2]
SFX_HTML = "\n".join(SFX)
(ROOT / "index.html").write_text(f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=1920, height=1080" />
    <script src="assets/vendor/gsap.min.js"></script>
    <style>
      * {{ margin: 0; padding: 0; box-sizing: border-box; }}
      html, body {{ margin: 0; width: 1920px; height: 1080px; overflow: hidden; background: #F8F6EF; }}
      #root {{ position: relative; width: 100%; height: 100%; }}
    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-duration="{total}" data-width="1920" data-height="1080">
{hosts}
{SFX_HTML}
    </div>
    <script>
      window.__timelines = window.__timelines || {{}};
      window.__timelines["main"] = gsap.timeline({{ paused: true }});
    </script>
  </body>
</html>
""", encoding="utf-8")
print("wrote", len(S), "scenes; total", total, "s")
