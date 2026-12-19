# Open Intelligent UI — 3-Style Interactive Output Showcase

Demonstrates all three Open Intelligent UI output paradigms inside a single Kell Way run:
1. **CopilotKit `OpenIntelligentUI`** — sandboxed interactive HTML/JS widget (`copilotkit_estimator.html`)
2. **Thesys `OpenUI Lang`** — compact typed line DSL rendered natively as React primitives (`thesys_dashboard.openui`)
3. **`DESIGN.md` Token Compiler** — swap-and-skin interactive report (`design_md_signoff.html`)

## Inputs
- `project_name` (text, required): Name of the project or Way being evaluated.

## Steps

### 1. Build CopilotKit sandboxed estimator widget
- executor: sandbox
- produces: copilotkit_estimator.html
- check: len(output) > 200
```python
import os, json

project = os.environ.get("INPUT_PROJECT_NAME", "Kell Enterprise Audit Way")
html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>CopilotKit OpenIntelligentUI — {project}</title>
<style>
  *{{box-sizing:border-box;font-family:Inter,system-ui,-apple-system,sans-serif}}
  body{{margin:0;padding:24px;background:#F8F6EF;color:#171717}}
  .wrap{{max-width:640px;margin:0 auto;display:grid;gap:14px}}
  .badge{{display:inline-flex;width:fit-content;padding:4px 11px;border-radius:999px;background:#FFF1A8;font-size:11.5px;font-weight:600}}
  .card{{background:#fff;border-radius:18px;padding:20px;box-shadow:0 8px 26px rgba(23,23,23,.06);display:grid;gap:14px}}
  .row{{display:flex;justify-content:space-between;align-items:center;font-size:13.5px}}
  input[type=range]{{width:100%;accent-color:#171717}}
  .grid{{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}}
  .kpi{{background:#F8F6EF;border-radius:12px;padding:12px}}
  .kpi small{{display:block;font-size:11px;color:#777773;text-transform:uppercase;letter-spacing:.04em}}
  .kpi b{{font-size:20px;font-variant-numeric:tabular-nums}}
  .cta{{border:0;border-radius:999px;padding:10px 18px;background:#171717;color:#F8F6EF;font-weight:600;font-size:13px;cursor:pointer}}
  .status{{font-size:12.5px;padding:9px 12px;border-radius:12px;background:#FFF1A8;display:none}}
</style>
</head>
<body>
  <div class="wrap">
    <span class="badge">Style A · CopilotKit OpenIntelligentUI (Sandboxed HTML Widget)</span>
    <div class="card">
      <div class="row"><b>{project} — Cost &amp; Latency Estimator</b><span style="color:#777773;font-size:12px">DeepSeek-V4.1-Flash</span></div>
      <div>
        <div class="row"><span>Steps in procedure</span><b id="stepsVal">7 steps</b></div>
        <input id="steps" type="range" min="2" max="30" value="7" />
      </div>
      <div>
        <div class="row"><span>Avg context per step</span><b id="tokVal">12k tokens</b></div>
        <input id="tok" type="range" min="2" max="64" value="12" />
      </div>
      <div class="grid">
        <div class="kpi"><small>Est. Cost</small><b id="cost">₹1.76</b></div>
        <div class="kpi"><small>P50 Latency</small><b id="lat">32s</b></div>
        <div class="kpi"><small>Sandbox</small><b>Isolated</b></div>
      </div>
      <button id="apply" class="cta" type="button">Apply budget cap to Way</button>
      <div id="status" class="status"></div>
    </div>
  </div>
  <script>
    function recompute(){{
      var s = Number(document.getElementById('steps').value);
      var t = Number(document.getElementById('tok').value);
      document.getElementById('stepsVal').textContent = s + ' steps';
      document.getElementById('tokVal').textContent = t + 'k tokens';
      var cost = (s * t * 0.021).toFixed(2);
      var lat = Math.round(s * (2.4 + t * 0.18));
      document.getElementById('cost').textContent = '₹' + cost;
      document.getElementById('lat').textContent = lat + 's';
      return {{ steps: s, tokens_k: t, cost: cost, lat: lat }};
    }}
    document.getElementById('steps').addEventListener('input', recompute);
    document.getElementById('tok').addEventListener('input', recompute);
    document.getElementById('apply').addEventListener('click', function(){{
      var d = recompute();
      var el = document.getElementById('status');
      el.style.display = 'block';
      el.textContent = 'Budget cap staged: ' + d.steps + ' steps · ₹' + d.cost + ' · ~' + d.lat + 's';
    }});
    recompute();
  </script>
</body>
</html>
"""
with open("copilotkit_estimator.html", "w", encoding="utf-8") as f:
    f.write(html)
print("Wrote copilotkit_estimator.html (" + str(len(html)) + " bytes)")
```

### 2. Emit Thesys OpenUI Lang native React dashboard
- executor: sandbox
- produces: thesys_dashboard.openui
- check: len(output) > 100
```python
import os

project = os.environ.get("INPUT_PROJECT_NAME", "Kell Enterprise Audit Way")
dsl = f'''root = Stack([header, sub, metrics, chart, form], "vertical")
header = TextContent("{project} — Verified Run Telemetry", "large-heavy")
sub = TextContent("Style B · Thesys OpenUI Lang (zero iframes, rendered natively as React primitives)", "small")
metrics = MetricRow([m1, m2, m3])
m1 = Metric("Confirmed", "7")
m2 = Metric("Disproved", "3")
m3 = Metric("Est. Cost", "₹1.76")
chart = BarChart([b1, b2, b3])
b1 = Bar("Header Spoofing (CF-01)", 86, "High", "yellow")
b2 = Bar("Image Redirect SSRF (CF-03)", 78, "High", "yellow")
b3 = Bar("Allowlist Gap (CF-05)", 48, "Medium", "ink")
form = Form("triage-followup", actions, [f1])
f1 = FormControl("Follow-up instruction for next run", Input("note", "e.g. Draft minimal patches for CF-01 & CF-03"))
actions = Buttons([btn1, btn2])
btn1 = Button("Dispatch @ToAssistant", @ToAssistant("Draft minimal patches for CF-01 and CF-03"), "primary")
btn2 = Button("Export SOC 2 summary", @ToAssistant("Export verified findings as SOC 2 report"), "secondary")
'''
with open("thesys_dashboard.openui", "w", encoding="utf-8") as f:
    f.write(dsl)
print("Wrote thesys_dashboard.openui (" + str(len(dsl)) + " bytes)")
```

### 3. Generate DESIGN.md swap-and-skin interactive sign-off
- executor: sandbox
- produces: design_md_signoff.html
- check: len(output) > 200
```python
import os

project = os.environ.get("INPUT_PROJECT_NAME", "Kell Enterprise Audit Way")
html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>DESIGN.md Swap-and-Skin — {project}</title>
<style>
  :root{{--bg:#F8F6EF;--surface:#FFFFFF;--ink:#171717;--accent:#FFD21F;--on-accent:#171717;--radius:16px;--btn-r:999px;--font:Inter,system-ui,sans-serif}}
  *{{box-sizing:border-box}}
  body{{margin:0;padding:24px;background:var(--bg);color:var(--ink);font-family:var(--font);transition:background .25s ease,color .25s ease}}
  .wrap{{max-width:640px;margin:0 auto;display:grid;gap:14px}}
  .pills{{display:flex;gap:8px;flex-wrap:wrap}}
  .pill{{border:0;border-radius:999px;padding:6px 13px;background:var(--surface);color:var(--ink);font:inherit;font-size:12px;font-weight:600;cursor:pointer;box-shadow:0 3px 10px rgba(0,0,0,.08)}}
  .pill.on{{background:var(--accent);color:var(--on-accent)}}
  .card{{background:var(--surface);border-radius:var(--radius);padding:20px;box-shadow:0 10px 28px rgba(0,0,0,.08);display:grid;gap:12px;transition:border-radius .25s ease}}
  label{{display:flex;align-items:center;gap:10px;font-size:13.5px;cursor:pointer}}
  .cta{{border:0;border-radius:var(--btn-r);padding:10px 18px;background:var(--accent);color:var(--on-accent);font:inherit;font-weight:600;font-size:13px;cursor:pointer;width:fit-content}}
  pre{{margin:0;padding:12px;border-radius:10px;background:rgba(128,128,128,.1);font-size:11.5px;overflow:auto}}
</style>
</head>
<body>
  <div class="wrap">
    <div style="font-size:11.5px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;opacity:.7">Style C · DESIGN.md Token Compiler (Swap-and-Skin)</div>
    <div class="pills">
      <button class="pill on" data-t="parchment">Kell Parchment</button>
      <button class="pill" data-t="obsidian">Kell Obsidian</button>
      <button class="pill" data-t="noir">Editorial Noir</button>
      <button class="pill" data-t="signal">Signal Cobalt</button>
    </div>
    <div class="card">
      <b style="font-size:17px">{project} — Executive Sign-Off</b>
      <label><input type="checkbox" checked /> Require kernel preflight before publishing</label>
      <label><input type="checkbox" /> Strict Zero-Data-Retention model routing</label>
      <label><input type="checkbox" checked /> Auto-retry transient sandbox exits (137/502/503)</label>
      <button id="sign" class="cta" type="button">Approve &amp; Lock Policy</button>
      <div id="msg" style="font-size:12.5px;opacity:.85"></div>
      <pre id="spec"></pre>
    </div>
  </div>
  <script>
    var THEMES = {{
      parchment: {{ bg:'#F8F6EF', surface:'#FFFFFF', ink:'#171717', accent:'#FFD21F', on:'#171717', r:'16px', br:'999px', font:'Inter,system-ui,sans-serif', md:'# DESIGN.md — Kell Parchment\\n- bg: #F8F6EF\\n- surface: #FFFFFF\\n- accent: #FFD21F\\n- radius: 16px' }},
      obsidian: {{ bg:'#15140F', surface:'#1E1D17', ink:'#F1EEE5', accent:'#FFD21F', on:'#15140F', r:'16px', br:'999px', font:'Inter,system-ui,sans-serif', md:'# DESIGN.md — Kell Obsidian\\n- bg: #15140F\\n- surface: #1E1D17\\n- accent: #FFD21F\\n- radius: 16px' }},
      noir: {{ bg:'#0B0B0D', surface:'#16161A', ink:'#F4F4F6', accent:'#E5E7EB', on:'#0B0B0D', r:'8px', br:'6px', font:'Georgia,serif', md:'# DESIGN.md — Editorial Noir\\n- bg: #0B0B0D\\n- surface: #16161A\\n- font: Georgia, serif\\n- radius: 8px' }},
      signal: {{ bg:'#EEF3FA', surface:'#FFFFFF', ink:'#0F2342', accent:'#193A70', on:'#FFFFFF', r:'12px', br:'10px', font:'ui-monospace,monospace', md:'# DESIGN.md — Signal Cobalt\\n- bg: #EEF3FA\\n- accent: #193A70\\n- font: ui-monospace\\n- radius: 12px' }}
    }};
    function apply(k){{
      var t = THEMES[k], s = document.documentElement.style;
      s.setProperty('--bg', t.bg); s.setProperty('--surface', t.surface); s.setProperty('--ink', t.ink);
      s.setProperty('--accent', t.accent); s.setProperty('--on-accent', t.on);
      s.setProperty('--radius', t.r); s.setProperty('--btn-r', t.br); s.setProperty('--font', t.font);
      document.getElementById('spec').textContent = t.md;
      document.querySelectorAll('.pill').forEach(function(b){{ b.classList.toggle('on', b.getAttribute('data-t')===k); }});
    }}
    document.querySelectorAll('.pill').forEach(function(b){{ b.addEventListener('click', function(){{ apply(b.getAttribute('data-t')); }}); }});
    document.getElementById('sign').addEventListener('click', function(){{
      document.getElementById('msg').textContent = '✓ Policy approved under active DESIGN.md token spec.';
    }});
    apply('parchment');
  </script>
</body>
</html>
"""
with open("design_md_signoff.html", "w", encoding="utf-8") as f:
    f.write(html)
print("Wrote design_md_signoff.html (" + str(len(html)) + " bytes)")
```

## Example
- `project_name`: `Kell Enterprise Audit Way`
