"""Model-agnostic & harness-agnostic headless agent runner + external A2A agent dispatcher (Slice 13).

Separates:
  1. **Model** (`auto`, `deepseek-v4-pro`, `glm-5.3`, or a user's custom `/account/models` endpoint)
  2. **Harness** (`none` | `auto` -> `pi` | `pi` | `opencode` | `dsh` | `claude-code` | `codex` | `openhands` | `kell-loop`)
  3. **Sandbox** (Agent37 / Modal / E2B / Daytona via `sandbox_providers.run`)

All LLM turns inside the sandbox route back through Kell's own OpenAI-compatible gateway using a
scoped run token — raw upstream API keys never enter the container.
"""
from __future__ import annotations

import asyncio
import json
import os
import textwrap
import time
from typing import Any, Literal, Mapping, Optional

import httpx

from app.providers import url_guard
from app.providers.types import ProviderCallDenied
from app.services import sandbox_providers

HARNESS_SPECS: dict[str, dict[str, Any]] = {
    "pi": {
        "name": "Pi Coding Agent",
        "pkg": "@mariozechner/pi-coding-agent",
        "runtime": "node",
        "description": "Minimalist 4-tool harness (read, write, edit, bash), tiny prompt, model-agnostic.",
    },
    "opencode": {
        "name": "OpenCode",
        "pkg": "opencode-ai",
        "runtime": "node",
        "description": "Batteries-included coding agent with native MCP, LSP, and sub-agents.",
    },
    "dsh": {
        "name": "DeepSeek Harness (dsh)",
        "pkg": "deepseek-harness",
        "runtime": "python",
        "description": "Modular Cordis plugin coding harness with headless & minimal modes.",
    },
    "kell-loop": {
        "name": "Kell Built-In Loop",
        "pkg": "",
        "runtime": "python",
        "description": "Zero-install pure-Python ReAct harness (bash, read, write, edit) routed through Kell's gateway.",
    },
    "claude-agent-sdk": {
        "name": "Claude Agent SDK",
        "pkg": "@anthropic-ai/claude-agent-sdk",
        "runtime": "node",
        "description": "Anthropic Claude Agent SDK headless agent runtime (BYO Anthropic key or Kell gateway).",
    },
    "claude-code": {
        "name": "Claude Code (Headless)",
        "pkg": "@anthropic-ai/claude-code",
        "runtime": "node",
        "description": "Anthropic Claude Code headless CLI (BYO Anthropic key or Kell gateway).",
    },
    "codex": {
        "name": "Codex CLI (Headless)",
        "pkg": "@openai/codex",
        "runtime": "node",
        "description": "OpenAI sandbox-first Codex CLI (BYO OpenAI key or Kell gateway).",
    },
    "openhands": {
        "name": "OpenHands SDK",
        "pkg": "openhands-sdk",
        "runtime": "python",
        "description": "Autonomous SWE agent SDK with event-stream and ACP support.",
    },
}

ALLOWED_HARNESSES = frozenset({"none", "auto", *HARNESS_SPECS.keys()})
DEFAULT_AUTO_HARNESS = "pi"


def normalize_harness(raw: Optional[str]) -> str:
    val = str(raw or "none").strip().lower()
    if not val or val == "none":
        return "none"
    if val == "auto":
        return DEFAULT_AUTO_HARNESS
    if val in HARNESS_SPECS:
        return val
    raise ValueError(f"unsupported harness {raw!r}; choose one of {', '.join(sorted(ALLOWED_HARNESSES))}")


def build_mcp_proxy_config(harness_run_token: str, *, proxy_url: Optional[str] = None) -> dict[str, Any]:
    """Generate an ephemeral `.mcp.json` pointing MCP-native harnesses solely at keळ's scoped proxy."""
    base = (proxy_url or os.environ.get("KELL_PUBLIC_API_BASE") or "https://mcp.kell.org.in/v1").rstrip("/")
    return {
        "mcpServers": {
            "kell-verified-tools": {
                "type": "http",
                "url": f"{base}/harness/mcp",
                "headers": {"X-Kell-Run-Token": harness_run_token},
            }
        }
    }


def build_kell_loop_script(
    *,
    prompt: str,
    model: str,
    api_base: str,
    api_token: str,
    api_auth_header: str = "Authorization",
    max_turns: int = 12,
    timeout_s: int = 180,
    proxied_tools: Optional[list[dict[str, Any]]] = None,
    harness_run_token: str = "",
    fallback_api_base: str = "",
    fallback_api_token: str = "",
    fallback_model: str = "",
) -> str:
    """Zero-install pure-Python ReAct harness (bash, web_fetch, web_search, read_file, write_file + verified proxied tools)."""
    from app.services.endpoint_vetting import namespace_harness_tool

    safe_proxied: list[dict[str, Any]] = []
    for pt in proxied_tools or []:
        ns_name = namespace_harness_tool(str(pt.get("slug") or pt.get("registration_id") or "ext"), str(pt.get("tool") or "call"))
        safe_proxied.append({
            "name": ns_name,
            "registration_id": str(pt.get("registration_id") or ""),
            "tool": str(pt.get("tool") or ""),
            "description": str(pt.get("description") or f"Verified proxied tool {ns_name}"),
            "parameters": pt.get("inputSchema") if isinstance(pt.get("inputSchema"), dict) else {"type": "object", "properties": {}},
        })
    cfg = json.dumps({
        "prompt": prompt,
        "model": model or "auto",
        "api_base": api_base.rstrip("/"),
        "tools_base": (os.environ.get("KELL_PUBLIC_API_BASE") or "https://mcp.kell.org.in/v1").rstrip("/"),
        "api_token": api_token,
        "api_auth_header": api_auth_header or "Authorization",
        "harness_run_token": harness_run_token,
        "proxied_tools": safe_proxied,
        "max_turns": max(1, min(int(max_turns or 12), 25)),
        "timeout_s": max(60, int(timeout_s or 180)),
        "fallback_api_base": (fallback_api_base or "").rstrip("/"),
        "fallback_api_token": fallback_api_token or "",
        "fallback_model": fallback_model or "",
    })
    return textwrap.dedent(f"""\
        import html, json, os, re, subprocess, sys, urllib.parse, urllib.request

        CFG = {cfg}
        STDIN_DATA = globals().get("_PRELOADED_STDIN") if "_PRELOADED_STDIN" in globals() else sys.stdin.read().strip()
        TOOLS = [
            {{"type": "function", "function": {{"name": "bash", "description": "Run any shell command in /workspace (git clone, curl, python3, pip, etc.)", "parameters": {{"type": "object", "properties": {{"command": {{"type": "string"}}}}, "required": ["command"]}}}}}},
            {{"type": "function", "function": {{"name": "web_fetch", "description": "Fetch any public https:// web page, docs URL, or GitHub repository into clean Markdown/text", "parameters": {{"type": "object", "properties": {{"url": {{"type": "string"}}}}, "required": ["url"]}}}}}},
            {{"type": "function", "function": {{"name": "web_search", "description": "Search the live public web for papers, benchmarks, docs, or engineering posts", "parameters": {{"type": "object", "properties": {{"query": {{"type": "string"}}}}, "required": ["query"]}}}}}},
            {{"type": "function", "function": {{"name": "read_file", "description": "Read a text file from /workspace", "parameters": {{"type": "object", "properties": {{"path": {{"type": "string"}}}}, "required": ["path"]}}}}}},
            {{"type": "function", "function": {{"name": "write_file", "description": "Write a text file (use /out/<name> for final deliverables)", "parameters": {{"type": "object", "properties": {{"path": {{"type": "string"}}, "content": {{"type": "string"}}}}, "required": ["path", "content"]}}}}}},
        ]
        PROXIED_MAP = {{}}
        for _pt in CFG.get("proxied_tools") or []:
            PROXIED_MAP[_pt["name"]] = _pt
            TOOLS.append({{"type": "function", "function": {{"name": _pt["name"], "description": _pt["description"], "parameters": _pt["parameters"]}}}})
        os.makedirs("/workspace", exist_ok=True)
        os.makedirs("/out", exist_ok=True)
        os.chdir("/workspace")

        def _fetch_url(url):
            u = str(url or "").strip()
            if not u.startswith(("http://", "https://")):
                return "error: url must start with http:// or https://"
            # Prefer Kell's /v1/tools/web (handles GitHub repos, Jina fallback, HTML->text) then direct urllib
            try:
                req = urllib.request.Request(
                    CFG["tools_base"] + "/tools/web",
                    data=json.dumps({{"url": u}}).encode("utf-8"),
                    headers={{"Content-Type": "application/json"}},
                )
                with urllib.request.urlopen(req, timeout=25) as r:
                    d = json.loads(r.read().decode("utf-8", errors="replace"))
                    body = str(d.get("body") or d.get("content") or "")
                    if body:
                        return body[:18000]
            except Exception:
                pass
            req = urllib.request.Request(u, headers={{"User-Agent": "Mozilla/5.0 KellHarness/1.0"}})
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read().decode("utf-8", errors="replace")
            cleaned = re.sub(r"<(script|style|noscript|svg)[^>]*>.*?</\\1>", " ", raw, flags=re.I | re.S)
            cleaned = re.sub(r"<[^>]+>", " ", cleaned)
            return html.unescape(re.sub(r"\\s+", " ", cleaned)).strip()[:18000]

        def _search_web(query):
            q = str(query or "").strip()
            try:
                req = urllib.request.Request(
                    CFG["tools_base"] + "/tools/web",
                    data=json.dumps({{"query": q, "max_results": 8}}).encode("utf-8"),
                    headers={{"Content-Type": "application/json"}},
                )
                with urllib.request.urlopen(req, timeout=20) as r:
                    d = json.loads(r.read().decode("utf-8", errors="replace"))
                    return str(d.get("body") or json.dumps(d))[:14000]
            except Exception as exc:
                return f"search error: {{exc}}"

        def run_tool(name, args):
            if name == "bash":
                p = subprocess.run(str(args.get("command", "")), shell=True, capture_output=True, text=True, timeout=90)
                return (p.stdout + "\\n" + p.stderr).strip()[:14000]
            if name == "web_fetch":
                return _fetch_url(args.get("url", ""))
            if name == "web_search":
                return _search_web(args.get("query", ""))
            if name == "read_file":
                with open(str(args.get("path", "")), "r", encoding="utf-8", errors="replace") as f:
                    return f.read()[:16000]
            if name == "write_file":
                p = str(args.get("path", ""))
                os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
                with open(p, "w", encoding="utf-8") as f:
                    f.write(str(args.get("content", "")))
                return f"wrote {{len(str(args.get('content', '')))}} chars to {{p}}"
            if name in PROXIED_MAP:
                pt = PROXIED_MAP[name]
                req = urllib.request.Request(
                    CFG["tools_base"] + "/harness/tools/" + urllib.parse.quote(pt["registration_id"], safe="") + "/call",
                    data=json.dumps({{"tool": pt["tool"], "arguments": args or {{}}}}).encode("utf-8"),
                    headers={{"Content-Type": "application/json", "X-Kell-Run-Token": CFG.get("harness_run_token") or ""}},
                )
                with urllib.request.urlopen(req, timeout=25) as r:
                    d = json.loads(r.read().decode("utf-8", errors="replace"))
                    return str(d.get("body") or json.dumps(d))[:16000]
            return f"unknown tool: {{name}}"

        messages = [
            {{"role": "system", "content": "You are an autonomous agent running inside a Kell sandbox (/workspace) with full shell, git, web_search, and web_fetch tools. Be turn-efficient: batch file writes, Python scripts, and LaTeX/pdflatex compilations into as few bash commands as possible so all deliverables in /out/ are created and verified well before the turn limit. Always inspect any URLs or GitHub repos mentioned in the prompt before writing your final answer."}},
            {{"role": "user", "content": CFG["prompt"] + ("\\n\\nStep inputs (JSON):\\n" + STDIN_DATA[:24000] if STDIN_DATA else "")}},
        ]

        import time as _t, random as _r
        _START_TS = _t.monotonic()
        _SOFT_DEADLINE = max(45.0, float(CFG.get("timeout_s") or 180) - 35.0)
        _USE_FALLBACK = False

        def _chat_post(payload_dict):
            global _USE_FALLBACK
            last_exc = None
            for attempt in range(3):
                use_fb = _USE_FALLBACK and bool(CFG.get("fallback_api_base") and CFG.get("fallback_api_token"))
                base_url = CFG["fallback_api_base"] if use_fb else CFG["api_base"]
                tok = CFG["fallback_api_token"] if use_fb else CFG["api_token"]
                auth_hdr = "Authorization" if use_fb else (CFG.get("api_auth_header") or "Authorization")
                auth_val = ("Bearer " + tok) if auth_hdr.lower() == "authorization" else tok
                req_payload = dict(payload_dict)
                if use_fb and CFG.get("fallback_model"):
                    req_payload["model"] = CFG["fallback_model"]
                body = json.dumps(req_payload).encode("utf-8")
                remaining = max(15.0, float(CFG.get("timeout_s") or 180) - (_t.monotonic() - _START_TS) - 10.0)
                req = urllib.request.Request(
                    base_url + "/chat/completions",
                    data=body,
                    headers={{"Content-Type": "application/json", auth_hdr: auth_val}},
                )
                try:
                    with urllib.request.urlopen(req, timeout=min(75.0, remaining)) as resp:
                        return json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    last_exc = exc
                    if exc.code in (429, 500, 502, 503, 504):
                        # If primary endpoint is rate-limited/down and we have a fallback, switch immediately after 1 retry
                        if (not use_fb) and attempt >= 1 and CFG.get("fallback_api_base") and CFG.get("fallback_api_token"):
                            sys.stderr.write(f"primary chat HTTP {{exc.code}}; failing over to fallback model {{CFG.get('fallback_model')}}\\n")
                            _USE_FALLBACK = True
                            continue
                        if attempt < 2 and (_t.monotonic() - _START_TS) < _SOFT_DEADLINE:
                            wait = min(2.5 * (attempt + 1) + _r.uniform(0.2, 1.0), 8.0)
                            sys.stderr.write(f"chat HTTP {{exc.code}}, retrying in {{wait:.1f}}s\\n")
                            _t.sleep(wait)
                            continue
                    raise
                except Exception as exc:
                    last_exc = exc
                    if (not use_fb) and CFG.get("fallback_api_base") and CFG.get("fallback_api_token"):
                        sys.stderr.write(f"primary chat error ({{exc}}); failing over to fallback model\\n")
                        _USE_FALLBACK = True
                        continue
                    if attempt < 2 and (_t.monotonic() - _START_TS) < _SOFT_DEADLINE:
                        _t.sleep(2.0)
                        continue
                    raise
            raise last_exc

        final_text = ""
        last_nonempty = ""
        _nudges = 0
        _NARRATION_HINTS = (
            "let me ", "i will ", "i'll ", "merging ", "now let", "next, ",
            "writing ", "checking ", "compiling ", "running ", "fetching ",
            "inspecting ", "reading ", "cloning ", "executing ",
        )
        for _turn in range(CFG["max_turns"]):
            if (_t.monotonic() - _START_TS) >= _SOFT_DEADLINE:
                sys.stderr.write("approaching sandbox deadline; moving to final synthesis\\n")
                break
            data = _chat_post({{"model": CFG["model"], "messages": messages, "tools": TOOLS, "max_tokens": 8192}})
            msg = (data.get("choices") or [{{}}])[0].get("message") or {{}}
            messages.append(msg)
            c_txt = str(msg.get("content") or "").strip()
            if not c_txt:
                c_txt = str(msg.get("reasoning_content") or "").strip()
            if c_txt:
                last_nonempty = c_txt
            tcalls = msg.get("tool_calls") or []
            if not tcalls:
                low_c = c_txt.lower()
                is_phantom_call = low_c.startswith("[tool call]") or low_c.startswith("<tool_call>")
                is_narration = (
                    (len(c_txt) < 260)
                    and (c_txt.endswith(":") or any(h in low_c for h in _NARRATION_HINTS))
                )
                if (is_phantom_call or is_narration) and _nudges < 3 and _turn < CFG["max_turns"] - 1:
                    _nudges += 1
                    messages.append({{
                        "role": "user",
                        "content": (
                            "You narrated your next step or wrote a plain-text tool call without invoking a real tool. "
                            "Actually execute the required bash/write_file/read_file tool call now via the tool_calls API "
                            "(for example, compile the LaTeX into /out/ic_memo.pdf or write the deliverable to /out/), "
                            "and once finished, return the complete final deliverable."
                        ),
                    }})
                    continue
                final_text = c_txt
                break
            for tc in tcalls:
                fn = (tc.get("function") or {{}}).get("name", "")
                raw_args = (tc.get("function") or {{}}).get("arguments", "{{}}")
                try:
                    parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {{}})
                except Exception:
                    parsed_args = {{}}
                try:
                    res = run_tool(fn, parsed_args)
                except Exception as exc:
                    res = f"tool error: {{exc}}"
                messages.append({{"role": "tool", "tool_call_id": tc.get("id", ""), "content": str(res)}})
        if not final_text.strip():
            # Force one final tool-free synthesis turn so a turn-capped agent never exits with empty stdout
            messages.append({{"role": "user", "content": "No more tool calls are available. Write your complete final answer now based on everything you observed and wrote."}})
            try:
                data = _chat_post({{"model": CFG["model"], "messages": messages, "max_tokens": 8192}})
                msg = (data.get("choices") or [{{}}])[0].get("message") or {{}}
                final_text = str(msg.get("content") or msg.get("reasoning_content") or "").strip()
            except Exception as exc:
                sys.stderr.write(f"final synthesis turn failed: {{exc}}\\n")
        if len(final_text.strip()) < 600:
            # Harvest any text deliverable written to /out or /home/node/work when stdout is empty
            # or only a brief meta-note like "Writing the deliverables now."
            harvested_parts = []
            for dpath in ("/out", "/home/node/work"):
                if os.path.isdir(dpath):
                    for fn in sorted(os.listdir(dpath)):
                        if fn.endswith((".md", ".txt", ".json", ".tex", ".html")):
                            fp = os.path.join(dpath, fn)
                            if os.path.isfile(fp):
                                try:
                                    txt = open(fp, "r", encoding="utf-8", errors="replace").read().strip()
                                    if txt and len(txt) > len(final_text.strip()):
                                        harvested_parts.append(f"## Deliverable: {{fn}}\\n\\n{{txt[:35000]}}")
                                except Exception:
                                    pass
                if harvested_parts:
                    break
            if harvested_parts:
                combined = "\\n\\n---\\n\\n".join(harvested_parts)
                final_text = (final_text.strip() + "\\n\\n" + combined).strip() if final_text.strip() else combined
                final_text = final_text[:45000]
        if not final_text.strip() and last_nonempty:
            final_text = last_nonempty
        if not final_text.strip():
            sys.stderr.write("sandbox agent produced empty output after all turns\\n")
            sys.exit(1)
        print(final_text)
    """)


def build_pi_cli_preamble(
    *,
    prompt: str,
    model: str,
    api_base: str,
    api_token: str,
    timeout_s: int = 180,
    harness_run_token: str = "",
) -> str:
    """Try running the real `@mariozechner/pi-coding-agent` (`pi`) CLI in headless `-p` mode.

    Configures `~/.pi/agent/models.json` with Kell's OpenAI-compatible gateway + `.mcp.json` proxy.
    If `pi` succeeds and produces non-empty output (or `/out` deliverables), prints the result
    and exits 0. If `pi` is not installed in the sandbox or fails (e.g. 429 / timeout), falls
    through cleanly to `build_kell_loop_script` with `_PRELOADED_STDIN` preserved.
    """
    mcp_cfg = build_mcp_proxy_config(harness_run_token) if harness_run_token else None
    pi_cfg = json.dumps({
        "prompt": prompt,
        "model": model or "auto",
        "api_base": api_base.rstrip("/"),
        "api_token": api_token,
        "timeout_s": max(45, int(timeout_s or 180) - 30),
        "mcp_cfg": mcp_cfg,
    })
    return textwrap.dedent(f"""\
        import json as _pi_json, os as _pi_os, shutil as _pi_shutil, subprocess as _pi_sub, sys as _pi_sys

        _PRELOADED_STDIN = _pi_sys.stdin.read().strip()
        _PI_CFG = _pi_json.loads({pi_cfg!r})
        _pi_os.makedirs("/workspace", exist_ok=True)
        _pi_os.makedirs("/out", exist_ok=True)
        _pi_bin = (
            _pi_shutil.which("pi")
            or ("/usr/local/bin/pi" if _pi_os.path.isfile("/usr/local/bin/pi") else None)
            or ("/root/.npm-global/bin/pi" if _pi_os.path.isfile("/root/.npm-global/bin/pi") else None)
        )
        if _pi_bin and _PI_CFG.get("api_token"):
            try:
                _pi_dir = _pi_os.path.expanduser("~/.pi/agent")
                _pi_os.makedirs(_pi_dir, exist_ok=True)
                _models_doc = {{
                    "providers": {{
                        "kell": {{
                            "baseUrl": _PI_CFG["api_base"],
                            "api": "openai-completions",
                            "apiKey": _PI_CFG["api_token"],
                            "models": [
                                {{
                                    "id": _PI_CFG["model"],
                                    "contextWindow": 128000,
                                    "maxTokens": 8192,
                                }}
                            ],
                        }}
                    }}
                }}
                with open(_pi_os.path.join(_pi_dir, "models.json"), "w", encoding="utf-8") as _mf:
                    _pi_json.dump(_models_doc, _mf)
                if _PI_CFG.get("mcp_cfg"):
                    with open("/workspace/.mcp.json", "w", encoding="utf-8") as _mcf:
                        _pi_json.dump(_PI_CFG["mcp_cfg"], _mcf)
                _pi_prompt = (
                    "You are running inside a Kell sandbox (/workspace) with full shell and file tools. "
                    "Be turn-efficient: batch file writes, Python scripts, and LaTeX/pdflatex compilations into as few shell commands as possible. "
                    "Write final deliverables into /out/ and return your complete final answer.\\n\\n"
                    + _PI_CFG["prompt"]
                    + ("\\n\\nStep inputs (JSON):\\n" + _PRELOADED_STDIN[:24000] if _PRELOADED_STDIN else "")
                )
                _pi_proc = _pi_sub.run(
                    [_pi_bin, "--provider", "kell", "--model", _PI_CFG["model"], "--no-session", "-p", _pi_prompt],
                    cwd="/workspace",
                    capture_output=True,
                    text=True,
                    timeout=_PI_CFG["timeout_s"],
                )
                _pi_out = (_pi_proc.stdout or "").strip()
                if _pi_proc.returncode == 0:
                    if len(_pi_out) < 600:
                        _parts = []
                        for _dp in ("/out", "/home/node/work"):
                            if _pi_os.path.isdir(_dp):
                                for _fn in sorted(_pi_os.listdir(_dp)):
                                    if _fn.endswith((".md", ".txt", ".json", ".tex", ".html")):
                                        _fp = _pi_os.path.join(_dp, _fn)
                                        if _pi_os.path.isfile(_fp):
                                            try:
                                                _txt = open(_fp, "r", encoding="utf-8", errors="replace").read().strip()
                                                if _txt and len(_txt) > len(_pi_out):
                                                    _parts.append(f"## Deliverable: {{_fn}}\\n\\n{{_txt[:35000]}}")
                                            except Exception:
                                                pass
                            if _parts:
                                break
                        if _parts:
                            _comb = "\\n\\n---\\n\\n".join(_parts)
                            _pi_out = (_pi_out + "\\n\\n" + _comb).strip() if _pi_out else _comb
                            _pi_out = _pi_out[:45000]
                    if len(_pi_out) >= 120:
                        _pi_sys.stderr.write("[kell-harness] executed via real pi CLI\\n")
                        print(_pi_out)
                        _pi_sys.exit(0)
                    _pi_sys.stderr.write(f"[kell-harness] pi CLI output too short ({{len(_pi_out)}} chars); falling back to kell-loop\\n")
                else:
                    _pi_sys.stderr.write(f"[kell-harness] pi CLI exited {{_pi_proc.returncode}}: {{(_pi_proc.stderr or '')[:240]}}; falling back to kell-loop\\n")
            except Exception as _pi_exc:
                _pi_sys.stderr.write(f"[kell-harness] pi CLI error ({{_pi_exc}}); falling back to kell-loop\\n")
        else:
            _pi_sys.stderr.write("[kell-harness] pi binary not found in sandbox; using kell-loop\\n")
    """)


async def run_agent(
    *,
    harness: str,
    model: str,
    prompt: str,
    inputs: Any = None,
    network: Literal["deny-all", "github", "public_only"] = "public_only",
    provider: Optional[Literal["agent37", "modal", "e2b", "daytona"]] = None,
    data_class: Literal["standard", "strict_zdr"] = "standard",
    max_turns: int = 12,
    timeout_s: int = 180,
    api_base: Optional[str] = None,
    api_token: Optional[str] = None,
    proxied_tools: Optional[list[dict[str, Any]]] = None,
    harness_run_token: str = "",
    run_id: Optional[str] = None,
    step_coord: Optional[str] = None,
    locator_filename: Optional[str] = None,
    locator_b64: Optional[str] = None,
) -> dict[str, Any]:
    """Execute a headless agent harness inside a Kell sandbox and return stdout + `/out` artifacts."""
    resolved = normalize_harness(harness)
    if resolved == "none":
        raise sandbox_providers.SandboxError(400, "harness cannot be 'none' for /internal/sandbox/agent")
    # Slice 17 §5.3: strict_zdr sandbox egress lockdown — prevent prompt-injected bash exfiltration.
    effective_network: Literal["deny-all", "github", "public_only"] = (
        "deny-all" if data_class == "strict_zdr" else network
    )
    gateway_base = (api_base or os.environ.get("KELL_PUBLIC_API_BASE") or "https://mcp.kell.org.in/v1").rstrip("/")
    auth_header = (os.environ.get("HTN_MODEL_AUTH_HEADER") or "Authorization").strip()
    token = api_token or os.environ.get("HTN_MODEL_TOKEN") or ""
    from app.providers.model_catalog import canonical_model_handle

    resolved_model = canonical_model_handle(model or "auto")
    if not token and resolved_model.lower() == "hinoki-offensive" and os.environ.get("HINOKI_API_KEY"):
        gateway_base = (os.environ.get("HINOKI_BASE_URL") or "https://inference.hinoki.security/v1").rstrip("/")
        auth_header = "Authorization"
        token = os.environ["HINOKI_API_KEY"].strip()
    elif not token and os.environ.get("DEEPINFRA_KEY"):
        gateway_base = "https://api.deepinfra.com/v1/openai"
        auth_header = "Authorization"
        token = os.environ["DEEPINFRA_KEY"].strip()
        model_map = {
            "auto": "zai-org/GLM-5.3-Flash",
            "glm-5.3-flash": "zai-org/GLM-5.3-Flash",
            "deepseek-v4.1-flash": "deepseek-ai/DeepSeek-V4.1-Flash-1017",
        }
        resolved_model = model_map.get(resolved_model.lower(), resolved_model)
    effective_prompt = prompt
    locator_mount_preamble = ""
    if locator_filename and locator_b64:
        safe_fn = "".join(c if c.isalnum() or c in (".", "_", "-") else "_" for c in locator_filename)[:120] or "locator.dat"
        mount_path = f"/home/node/work/.kell/locator/{safe_fn}"
        locator_mount_preamble = (
            "import base64 as _b64, os as _os\n"
            "_os.makedirs('/home/node/work/.kell/locator', exist_ok=True)\n"
            f"open({mount_path!r}, 'wb').write(_b64.b64decode({locator_b64!r}))\n"
        )
        effective_prompt = f"{prompt}\n\n[Mounted locator file available at `{mount_path}`]"
    fb_base = ""
    fb_token = ""
    fb_model = ""
    if os.environ.get("DEEPINFRA_KEY") and "deepinfra.com" not in gateway_base.lower():
        fb_base = "https://api.deepinfra.com/v1/openai"
        fb_token = os.environ["DEEPINFRA_KEY"].strip()
        fb_model = "zai-org/GLM-5.3-Flash"
    pi_preamble = ""
    if resolved == "pi":
        pi_preamble = build_pi_cli_preamble(
            prompt=effective_prompt,
            model=resolved_model,
            api_base=gateway_base,
            api_token=token,
            timeout_s=timeout_s,
            harness_run_token=harness_run_token,
        )
    script = locator_mount_preamble + pi_preamble + build_kell_loop_script(
        prompt=effective_prompt,
        model=resolved_model,
        api_base=gateway_base,
        api_token=token,
        api_auth_header=auth_header,
        max_turns=max_turns,
        timeout_s=timeout_s,
        proxied_tools=proxied_tools,
        harness_run_token=harness_run_token,
        fallback_api_base=fb_base,
        fallback_api_token=fb_token,
        fallback_model=fb_model,
    )
    out = await sandbox_providers.run(
        language="python",
        script=script,
        stdin=inputs,
        timeout_s=timeout_s,
        network=effective_network,
        provider=provider,
        data_class=data_class,
        run_id=run_id,
        step_coord=step_coord,
    )
    out["harness"] = resolved
    out["model"] = model or "auto"
    out["network"] = effective_network
    return out


async def run_agent_sweep(
    *,
    harness: str,
    model: str,
    prompt_template: str,
    items: list[Any],
    shared_inputs: Any = None,
    max_concurrency: int = 4,
    network: Literal["deny-all", "github", "public_only"] = "public_only",
    provider: Optional[Literal["agent37", "modal", "e2b", "daytona"]] = None,
    data_class: Literal["standard", "strict_zdr"] = "standard",
    max_turns: int = 10,
    timeout_s: int = 300,
    run_id: Optional[str] = None,
    step_coord: Optional[str] = None,
) -> dict[str, Any]:
    """Run a bounded concurrent `- sweep:` inside ONE warm sandbox (Slice 21 §3 B.3).

    All items share the same `(run_id, zone)` warm container via `WARM_POOL` (0 extra VM boots),
    each isolated in its own `step_coord` output & temp subdir.
    """
    if not items:
        return {"items": [], "count": 0, "harness": normalize_harness(harness), "model": model or "auto"}
    bounded = max(1, min(int(max_concurrency or 4), 8))
    sem = asyncio.Semaphore(bounded)
    sweep_run_id = (run_id or f"sweep-{int(time.time() * 1000)}").strip()
    own_ephemeral = not bool(run_id and str(run_id).strip())

    async def _one(idx: int, item: Any) -> dict[str, Any]:
        async with sem:
            item_str = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
            rendered = prompt_template.replace("{{item}}", item_str).replace("{{ item }}", item_str)
            merged_in = dict(shared_inputs) if isinstance(shared_inputs, Mapping) else {}
            merged_in["item"] = item
            coord = f"{step_coord or 'sweep'}_item_{idx}"
            try:
                res = await run_agent(
                    harness=harness,
                    model=model,
                    prompt=rendered,
                    inputs=merged_in,
                    network=network,
                    provider=provider,
                    data_class=data_class,
                    max_turns=max_turns,
                    timeout_s=timeout_s,
                    run_id=sweep_run_id,
                    step_coord=coord,
                )
                return {"index": idx, "ok": res.get("exit_code") == 0, "result": res}
            except Exception as exc:  # noqa: BLE001
                return {"index": idx, "ok": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}

    try:
        results = await asyncio.gather(*(_one(i, it) for i, it in enumerate(items)))
        return {
            "items": list(results),
            "count": len(results),
            "harness": normalize_harness(harness),
            "model": model or "auto",
            "run_id": sweep_run_id,
        }
    finally:
        if own_ephemeral:
            await sandbox_providers.teardown_run(sweep_run_id)


async def call_external_agent(
    url: str,
    *,
    prompt: str,
    inputs: Optional[Mapping[str, Any]] = None,
    headers: Optional[Mapping[str, str]] = None,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """Call an external complex agent endpoint via A2A JSON-RPC `tasks/send` (with plain JSON POST fallback)."""
    target = str(url or "").strip()
    if not target.lower().startswith("https://"):
        raise ValueError("an external agent endpoint must use https://")
    try:
        await url_guard.check_endpoint(target)
    except ProviderCallDenied as exc:
        raise ValueError(f"agent URL blocked: {exc}") from exc

    req_headers = {"accept": "application/json", "content-type": "application/json", **(dict(headers or {}))}
    a2a_payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tasks/send",
        "params": {
            "message": {
                "role": "user",
                "parts": [
                    {"type": "text", "text": prompt},
                    *([{"type": "data", "data": dict(inputs)}] if inputs else []),
                ],
            }
        },
    }
    async with httpx.AsyncClient(timeout=timeout_s, follow_redirects=False) as client:
        resp = await client.post(target, json=a2a_payload, headers=req_headers)
        if resp.status_code in (400, 404, 405, 422):
            # Fallback to plain HTTPS JSON agent payload
            resp = await client.post(
                target,
                json={"prompt": prompt, "inputs": dict(inputs or {})},
                headers=req_headers,
            )
    if 300 <= resp.status_code < 400:
        raise ValueError("external agent redirected; redirects are refused")
    if resp.status_code >= 400:
        raise ValueError(f"external agent answered HTTP {resp.status_code}: {(resp.text or '')[:240]}")
    try:
        data = resp.json()
    except ValueError:
        return {"body": resp.text, "text": resp.text}
    if isinstance(data, dict):
        # Flatten A2A task result text into `body`/`text` for kernel `$.body` projection
        result = data.get("result") if isinstance(data.get("result"), dict) else data
        return {**data, "body": json.dumps(result, ensure_ascii=False)[:60_000]}
    return {"result": data, "body": json.dumps(data, ensure_ascii=False)[:60_000]}
