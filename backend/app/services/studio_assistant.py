"""Slice 32 — Built-In `/studio` AI Procedure Assistant (Low-Limit Free Tier + Compiler-in-the-Loop).

Grounded in Kell's canonical `SYNTAX.md` + verified catalog, powered by cheap open models on
DeepInfra (`deepseek-ai/DeepSeek-V4.1-Flash-1017` with `zai-org/GLM-5.3-Flash` fallback),
validated by `kell-kernel` `POST /api/preflight` with at most 1 hidden self-repair turn, and
protected by strict low initial free-tier quotas (5/day per user, 2/min burst, 100/hr global).
"""

from __future__ import annotations

import os
import re
import time
from collections import deque
from typing import Any, Awaitable, Callable, Optional

import httpx
from fastapi import HTTPException

DEEPINFRA_CHAT_URL = "https://api.deepinfra.com/v1/openai/chat/completions"
DEFAULT_MODELS: tuple[str, ...] = (
    "deepseek-ai/DeepSeek-V4.1-Flash-1017",
    "zai-org/GLM-5.3-Flash",
)

# In-memory sliding-window buckets (fast path + unit-test fallback when pool is None).
_MEM_WINDOWS: dict[str, deque[float]] = {}

_STUDIO_SYSTEM_PROMPT = """You are the Kell Creator Studio AI Assistant. You help creators draft and edit runnable Kell `procedure.md` (and optional `goal.md`) documents.

## Canonical Kell `procedure.md` Syntax
```markdown
# <Title of the Way>
<1-3 sentence description of what the Way produces and who it is for.>
Specializes: <Optional parent Goal name>
Visibility: public | private
Pricing: free | auto_paid
Data-Class: standard | strict_zdr
Inputs: <Comma-separated summary of Step 1 inputs>

## Steps

1. [<Step title>][human][human:self]
   - assignee: buyer
   - do: <Clear instructions for what the person enters or uploads.>
   - inputs: <Field label>, <File label> (file:.pdf,.csv,.md), <Optional field> (optional)
   - outputs: <output_key>

2. [<Step title>][tool][exa/web_search_exa]
   - prompt: <What to search with Exa.>
   - outputs: <output_key>

3. [<Step title>][human][human:coding_agent]
   - assignee: coding_agent
   - do: <Read-only project question for an attached coding agent (or use `human_or_agent`).>
   - outputs: <output_key>

4. [<Step title>][model][auto]
   - prompt: <Detailed instructions referring to prior outputs by name.>
   - outputs: <output_key>
   - produces: <optional filename.md | filename.json | filename.html | filename.tex>
   - check: $.<output_key> != ''
```

## Verified Live Handles You May Use
- **Models:** `[model][auto]`, `[model][glm-5.3-flash]`, `[model][deepseek-v4.1-flash]`, `[model][hinoki/hinoki-offensive][pi]`, `[model][deepseek-v4.1-flash][pi]`
- **Tools:** `[tool][exa/web_search_exa]`, `[tool][keenable/search_web_pages]`, `[tool][keenable/fetch_page_content]`, `[tool][https://mcp.deepwiki.com/mcp::ask_question]`
- **Parallel fan-out:** add `- sweep: $.some_json.items` and reference `{{item}}` in `- prompt:`.
- **Coding-Agent Q&A (CAitL):** use `- assignee: coding_agent` or `- assignee: human_or_agent` on `[human]` steps where a coding agent may answer project questions read-only. Keep final approvals `- assignee: buyer`.
- **Never** invent unregistered tool names or embed API keys.

## Response Format (Strict)
1. First write 1-3 short, plain-English sentences explaining what you created or changed.
2. Whenever you create or modify `procedure.md`, include the COMPLETE updated file inside:
   `<procedure_md>...</procedure_md>`
3. Only if you also create or modify `goal.md`, include it inside:
   `<goal_md>...</goal_md>`
4. Do not wrap `<procedure_md>` in extra markdown fences.
"""


def _int_env(name: str, default: int, *, lo: int = 1, hi: int = 10000) -> int:
    try:
        val = int((os.environ.get(name) or str(default)).strip())
        return max(lo, min(val, hi))
    except Exception:  # noqa: BLE001
        return default


def limits_config() -> dict[str, int]:
    return {
        "daily_limit": _int_env("STUDIO_ASSISTANT_DAILY_LIMIT", 5, lo=1, hi=500),
        "minute_limit": _int_env("STUDIO_ASSISTANT_MINUTE_LIMIT", 2, lo=1, hi=60),
        "global_hourly_limit": _int_env("STUDIO_ASSISTANT_GLOBAL_HOURLY_LIMIT", 100, lo=1, hi=5000),
        "max_tokens": _int_env("STUDIO_ASSISTANT_MAX_TOKENS", 2048, lo=256, hi=4096),
    }


def _mem_window_count(key: str, window_sec: float, now: Optional[float] = None) -> int:
    t = time.time() if now is None else now
    dq = _MEM_WINDOWS.get(key)
    if not dq:
        return 0
    cutoff = t - window_sec
    while dq and dq[0] <= cutoff:
        dq.popleft()
    return len(dq)


def _mem_window_check_and_record(key: str, limit: int, window_sec: float, now: Optional[float] = None) -> tuple[bool, int, int]:
    """Return (allowed, count_after, retry_after_sec)."""
    t = time.time() if now is None else now
    dq = _MEM_WINDOWS.setdefault(key, deque())
    cutoff = t - window_sec
    while dq and dq[0] <= cutoff:
        dq.popleft()
    if len(dq) >= limit:
        retry_after = max(1, int(window_sec - (t - dq[0])) + 1)
        return False, len(dq), retry_after
    dq.append(t)
    return True, len(dq), 0


def reset_memory_quotas() -> None:
    """Test helper: clear in-memory quota buckets."""
    _MEM_WINDOWS.clear()


async def _pg_window_count(pool: Any, key: str, window_sec: int) -> Optional[int]:
    if pool is None:
        return None
    try:
        from datetime import datetime, timezone
        now_s = int(time.time())
        win_start = datetime.fromtimestamp((now_s // window_sec) * window_sec, tz=timezone.utc)
        row = await pool.fetchrow(
            "SELECT hits FROM rate_windows WHERE key = $1 AND window_start = $2",
            key,
            win_start,
        )
        return int(row["hits"]) if row is not None else 0
    except Exception:  # noqa: BLE001
        return None


async def _pg_window_consume(pool: Any, key: str, limit: int, window_sec: int) -> Optional[tuple[bool, int, int]]:
    if pool is None:
        return None
    try:
        from datetime import datetime, timezone
        now_s = int(time.time())
        bucket = now_s // window_sec
        win_start = datetime.fromtimestamp(bucket * window_sec, tz=timezone.utc)
        retry_after = max(1, (bucket + 1) * window_sec - now_s)
        row = await pool.fetchrow(
            """
            INSERT INTO rate_windows (key, window_start, hits)
            VALUES ($1, $2, 1)
            ON CONFLICT (key, window_start) DO UPDATE
              SET hits = rate_windows.hits + 1
            RETURNING hits
            """,
            key,
            win_start,
        )
        cnt = int(row["hits"]) if row is not None else 1
        if cnt > limit:
            return False, limit, retry_after
        return True, cnt, 0
    except Exception:  # noqa: BLE001
        return None


async def get_user_quota(pool: Any, *, user_id: str) -> dict[str, Any]:
    cfg = limits_config()
    day_key = f"studio_ai:day:{user_id}"
    pg_used = await _pg_window_count(pool, day_key, 86400)
    used = pg_used if pg_used is not None else _mem_window_count(day_key, 86400.0)
    used_clamped = min(used, cfg["daily_limit"])
    return {
        "daily_limit": cfg["daily_limit"],
        "used_today": used_clamped,
        "remaining_today": max(0, cfg["daily_limit"] - used_clamped),
        "minute_limit": cfg["minute_limit"],
        "model": DEFAULT_MODELS[0],
    }


async def consume_quota(pool: Any, *, user_id: str) -> dict[str, Any]:
    """Enforce per-user burst (2/min), per-user daily (5/day), and global hourly (100/hr) caps."""
    cfg = limits_config()
    min_key = f"studio_ai:min:{user_id}"
    day_key = f"studio_ai:day:{user_id}"
    glob_key = "studio_ai:global:hour"

    # 1. Per-user burst check (60s)
    res_min = await _pg_window_consume(pool, min_key, cfg["minute_limit"], 60)
    if res_min is None:
        res_min = _mem_window_check_and_record(min_key, cfg["minute_limit"], 60.0)
    if not res_min[0]:
        raise HTTPException(
            status_code=429,
            detail={
                "code": "STUDIO_AI_BURST_LIMIT",
                "message": f"Slow down — max {cfg['minute_limit']} Studio AI edits per minute. Try again in {res_min[2]}s.",
                "retry_after_seconds": res_min[2],
            },
            headers={"Retry-After": str(res_min[2])},
        )

    # 2. Global safety cap (1h)
    res_glob = await _pg_window_consume(pool, glob_key, cfg["global_hourly_limit"], 3600)
    if res_glob is None:
        res_glob = _mem_window_check_and_record(glob_key, cfg["global_hourly_limit"], 3600.0)
    if not res_glob[0]:
        raise HTTPException(
            status_code=429,
            detail={
                "code": "STUDIO_AI_GLOBAL_LIMIT",
                "message": "Studio AI free tier is temporarily at capacity. Please try again later.",
                "retry_after_seconds": res_glob[2],
            },
            headers={"Retry-After": str(res_glob[2])},
        )

    # 3. Per-user daily free limit (24h)
    res_day = await _pg_window_consume(pool, day_key, cfg["daily_limit"], 86400)
    if res_day is None:
        res_day = _mem_window_check_and_record(day_key, cfg["daily_limit"], 86400.0)
    if not res_day[0]:
        raise HTTPException(
            status_code=429,
            detail={
                "code": "STUDIO_AI_DAILY_LIMIT",
                "message": f"You've used all {cfg['daily_limit']} free Studio AI edits for today. Resets in {max(1, res_day[2] // 3600)}h.",
                "retry_after_seconds": res_day[2],
            },
            headers={"Retry-After": str(res_day[2])},
        )

    used = min(res_day[1], cfg["daily_limit"])
    return {
        "daily_limit": cfg["daily_limit"],
        "used_today": used,
        "remaining_today": max(0, cfg["daily_limit"] - used),
        "minute_limit": cfg["minute_limit"],
        "model": DEFAULT_MODELS[0],
    }


def extract_tagged_docs(text: str) -> tuple[str, Optional[str], Optional[str]]:
    """Extract (reply_prose, procedure_md, goal_md) from model output."""
    proc_md: Optional[str] = None
    goal_md: Optional[str] = None
    cleaned = text or ""

    m_proc = re.search(r"<procedure_md>\s*(.*?)\s*</procedure_md>", cleaned, flags=re.S | re.I)
    if m_proc:
        proc_md = m_proc.group(1).strip()
        cleaned = (cleaned[: m_proc.start()] + cleaned[m_proc.end() :]).strip()

    m_goal = re.search(r"<goal_md>\s*(.*?)\s*</goal_md>", cleaned, flags=re.S | re.I)
    if m_goal:
        goal_md = m_goal.group(1).strip()
        cleaned = (cleaned[: m_goal.start()] + cleaned[m_goal.end() :]).strip()

    # Fallback: if model used a fenced markdown block containing `## Steps`
    if proc_md is None:
        m_fence = re.search(r"```(?:markdown|md)?\s*(#\s+.*?##\s+Steps.*?)```", cleaned, flags=re.S | re.I)
        if m_fence:
            proc_md = m_fence.group(1).strip()
            cleaned = (cleaned[: m_fence.start()] + cleaned[m_fence.end() :]).strip()

    reply = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if not reply:
        reply = "Updated your procedure draft — review the diff and click Apply to editor."
    return reply, proc_md, goal_md


async def preflight_procedure(procedure_md: str) -> tuple[bool, Optional[str]]:
    """Validate `procedure_md` against `kell-kernel` `POST /api/rooms/preflight` (fail-open if kernel unset)."""
    kernel_url = (os.environ.get("HTN_KERNEL_URL") or "").strip().rstrip("/")
    if not kernel_url:
        return True, None
    tok = (os.environ.get("HTN_INTERNAL_TOKEN") or "").strip()
    headers = {"Content-Type": "application/json"}
    if tok:
        headers["X-HTN-Internal-Token"] = tok
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                f"{kernel_url}/api/rooms/preflight",
                json={"procedure_md": procedure_md},
                headers=headers,
            )
            if 200 <= resp.status_code < 300:
                return True, None
            return False, resp.text[:500]
    except Exception:  # noqa: BLE001
        return True, None


async def _call_deepinfra(messages: list[dict[str, str]], *, max_tokens: int) -> tuple[str, str]:
    api_key = (os.environ.get("DEEPINFRA_KEY") or "").strip()
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail={"code": "STUDIO_AI_UNCONFIGURED", "message": "Studio AI model gateway is not configured"},
        )
    last_err = "upstream model unavailable"
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
        for model_id in DEFAULT_MODELS:
            try:
                resp = await client.post(
                    DEEPINFRA_CHAT_URL,
                    json={
                        "model": model_id,
                        "messages": messages,
                        "temperature": 0.2,
                        "max_tokens": max_tokens,
                    },
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                )
                if 200 <= resp.status_code < 300:
                    data = resp.json()
                    content = (
                        ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                    )
                    if content.strip():
                        return content, model_id
                last_err = f"HTTP {resp.status_code}: {resp.text[:200]}"
            except httpx.HTTPError as exc:
                last_err = str(exc)
    raise HTTPException(
        status_code=502,
        detail={"code": "STUDIO_AI_UPSTREAM_ERROR", "message": f"Studio AI model failed: {last_err}"},
    )


async def run_studio_assistant(
    pool: Any,
    *,
    user_id: str,
    messages: list[dict[str, str]],
    procedure_md: str,
    goal_md: Optional[str] = None,
    llm_caller: Optional[Callable[[list[dict[str, str]], int], Awaitable[tuple[str, str]]]] = None,
    preflight_fn: Optional[Callable[[str], Awaitable[tuple[bool, Optional[str]]]]] = None,
) -> dict[str, Any]:
    """Run 1 bounded Studio Assistant turn (with optional 1-turn preflight self-repair)."""
    quota = await consume_quota(pool, user_id=user_id)
    cfg = limits_config()
    call_llm = llm_caller or (lambda msgs, mt: _call_deepinfra(msgs, max_tokens=mt))
    check_preflight = preflight_fn or preflight_procedure

    context_block = (
        "Current `/studio` editor state:\n"
        f"<current_procedure_md>\n{(procedure_md or '').strip()[:24576]}\n</current_procedure_md>"
    )
    if goal_md and goal_md.strip():
        context_block += f"\n<current_goal_md>\n{goal_md.strip()[:8192]}\n</current_goal_md>"

    llm_messages: list[dict[str, str]] = [
        {"role": "system", "content": _STUDIO_SYSTEM_PROMPT},
        {"role": "system", "content": context_block},
    ]
    for m in messages[-6:]:
        role = "assistant" if str(m.get("role") or "").lower() == "assistant" else "user"
        llm_messages.append({"role": role, "content": str(m.get("content") or "")[:4096]})

    raw_text, model_used = await call_llm(llm_messages, cfg["max_tokens"])
    reply, out_proc, out_goal = extract_tagged_docs(raw_text)

    preflight_ok = True
    preflight_error: Optional[str] = None
    repaired = False

    if out_proc:
        preflight_ok, preflight_error = await check_preflight(out_proc)
        if not preflight_ok and preflight_error:
            # At most 1 hidden compiler-in-the-loop self-repair turn.
            repair_msgs = llm_messages + [
                {"role": "assistant", "content": raw_text},
                {
                    "role": "user",
                    "content": (
                        f"Kell's compiler rejected your procedure.md with:\n{preflight_error}\n\n"
                        "Fix ONLY the syntax/compiler error and return the complete corrected "
                        "`<procedure_md>...</procedure_md>` block."
                    ),
                },
            ]
            raw_fix, model_used = await call_llm(repair_msgs, cfg["max_tokens"])
            fix_reply, fix_proc, fix_goal = extract_tagged_docs(raw_fix)
            if fix_proc:
                out_proc = fix_proc
                if fix_goal:
                    out_goal = fix_goal
                preflight_ok, preflight_error = await check_preflight(out_proc)
                repaired = True
                if fix_reply:
                    reply = fix_reply

    return {
        "reply": reply,
        "procedure_md": out_proc,
        "goal_md": out_goal,
        "preflight_ok": preflight_ok,
        "preflight_error": preflight_error,
        "repaired": repaired,
        "model": model_used,
        "quota": quota,
    }
