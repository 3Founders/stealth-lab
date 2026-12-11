"""Built-in, zero-key Kell web tools: `web_fetch` and `web_search`.

Served at `GET /v1/tools/web` (manifest) and `POST /v1/tools/web` (execution) so every Way can fetch
public web pages into clean Markdown/text and run web searches without requiring an Exa key or any
third-party credential. Every outbound URL passes `url_guard.check_endpoint`.
"""
from __future__ import annotations

import html
import re
from typing import Any, Mapping
from urllib.parse import quote, quote_plus, unquote

import httpx

from app.providers import url_guard
from app.providers.types import ProviderCallDenied

TIMEOUT = 15.0
MAX_CHARS_DEFAULT = 24_000
MAX_CHARS_HARD = 60_000
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

MANIFEST: dict[str, Any] = {
    "tools": [
        {
            "name": "web_fetch",
            "description": "Fetch a public https:// web page and return clean Markdown/text with its title. Zero API keys required.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Public https:// URL to fetch"},
                    "max_chars": {"type": "integer", "description": "Maximum characters to return (default 24000)"},
                },
                "required": ["url"],
            },
        },
        {
            "name": "web_search",
            "description": "Search the public web for recent pages, docs, or videos and return titles, URLs, and snippets. Zero API keys required.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query"},
                    "max_results": {"type": "integer", "description": "Maximum results (default 8, max 15)"},
                },
                "required": ["query"],
            },
        },
    ]
}


class WebToolError(ValueError):
    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _html_to_text(raw_html: str) -> tuple[str, str]:
    title_m = re.search(r"<title[^>]*>(.*?)</title>", raw_html, re.I | re.S)
    title = html.unescape(re.sub(r"\s+", " ", title_m.group(1))).strip() if title_m else ""
    cleaned = re.sub(r"<(script|style|noscript|svg|iframe|nav|footer)[^>]*>.*?</\1>", " ", raw_html, flags=re.I | re.S)
    cleaned = re.sub(r"<(br|p|div|li|tr|h[1-6]|section|article)[^>]*>", "\n", cleaned, flags=re.I)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    text = html.unescape(cleaned)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    body = "\n".join(ln for ln in lines if ln)
    return title[:240], body


async def fetch_page(url: str, *, max_chars: int = MAX_CHARS_DEFAULT) -> dict[str, Any]:
    target = str(url or "").strip()
    if not target.lower().startswith(("https://", "http://")):
        raise WebToolError("url must start with https:// or http://", status=422)
    try:
        await url_guard.check_endpoint(target)
    except ProviderCallDenied as exc:
        raise WebToolError(str(exc), status=422) from exc

    limit = max(1000, min(int(max_chars or MAX_CHARS_DEFAULT), MAX_CHARS_HARD))
    headers = {"User-Agent": UA, "Accept": "text/html, text/markdown, text/plain, application/json;q=0.9"}

    title = ""
    content = ""
    via = "direct"

    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True, max_redirects=4) as client:
        try:
            resp = await client.get(target, headers=headers)
            if resp.status_code < 400:
                ct = (resp.headers.get("content-type") or "").lower()
                raw = resp.text or ""
                if "html" in ct:
                    title, content = _html_to_text(raw)
                else:
                    content = raw.strip()
        except httpx.HTTPError:
            content = ""

        # If direct fetch was blocked or returned a thin JS shell, fall back to Jina Reader Markdown proxy.
        if len(content) < 250:
            jina_url = f"https://r.jina.ai/{target}"
            try:
                jr = await client.get(jina_url, headers={"User-Agent": UA, "Accept": "text/markdown, text/plain"})
                if jr.status_code < 400 and len(jr.text.strip()) > len(content):
                    content = jr.text.strip()
                    via = "jina_reader"
                    if not title:
                        first_h = re.search(r"^Title:\s*(.+)$", content, re.M)
                        if first_h:
                            title = first_h.group(1).strip()[:240]
            except httpx.HTTPError:
                pass

    if not content:
        raise WebToolError(f"could not fetch readable content from {target}", status=502)

    body_text = content[:limit]
    return {
        "url": target,
        "title": title,
        "content": body_text,
        "chars": len(body_text),
        "truncated": len(content) > limit,
        "via": via,
        "body": f"# {title}\nURL: {target}\n\n{body_text}" if title else f"URL: {target}\n\n{body_text}",
    }


def _parse_ddg_html(raw_html: str, limit: int) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    # Match result links and snippets from DuckDuckGo HTML endpoint
    blocks = re.split(r'<div[^>]+class="[^"]*result[^"]*"', raw_html)
    for blk in blocks[1:]:
        link_m = re.search(r'<a[^>]+class="[^"]*result__a[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', blk, re.I | re.S)
        if not link_m:
            continue
        href = html.unescape(link_m.group(1)).strip()
        # Unwrap DDG redirect `/l/?uddg=<encoded>`
        uddg_m = re.search(r"[?&]uddg=([^&]+)", href)
        if uddg_m:
            href = unquote(uddg_m.group(1))
        if not href.startswith(("http://", "https://")):
            continue
        title = html.unescape(re.sub(r"<[^>]+>", "", link_m.group(2))).strip()
        snip_m = re.search(r'class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|div|span)>', blk, re.I | re.S)
        snippet = html.unescape(re.sub(r"<[^>]+>", "", snip_m.group(1))).strip() if snip_m else ""
        results.append({"title": title[:200], "url": href, "snippet": snippet[:400]})
        if len(results) >= limit:
            break
    return results


def _parse_ddg_lite(raw_html: str, limit: int) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    links = list(re.finditer(
        r'<a[^>]+rel="nofollow"[^>]+href="([^"]+)"[^>]+class=[\'"]result-link[\'"][^>]*>(.*?)</a>',
        raw_html, re.I | re.S,
    ))
    if not links:
        links = list(re.finditer(
            r'<a[^>]+href="([^"]+)"[^>]+class=[\'"]result-link[\'"][^>]*>(.*?)</a>',
            raw_html, re.I | re.S,
        ))
    snippets = [
        html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
        for m in re.finditer(r'class=[\'"]result-snippet[\'"][^>]*>(.*?)</td>', raw_html, re.I | re.S)
    ]
    for idx, m in enumerate(links):
        href = html.unescape(m.group(1)).strip()
        uddg_m = re.search(r"[?&]uddg=([^&]+)", href)
        if uddg_m:
            href = unquote(uddg_m.group(1))
        if href.startswith("//"):
            href = "https:" + href
        if not href.startswith(("http://", "https://")):
            continue
        title = html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        snippet = snippets[idx] if idx < len(snippets) else ""
        results.append({"title": title[:200], "url": href, "snippet": snippet[:400]})
        if len(results) >= limit:
            break
    return results


async def search_web(query: str, *, max_results: int = 8) -> dict[str, Any]:
    q = str(query or "").strip()
    if not q:
        raise WebToolError("query is required", status=422)
    lim = max(1, min(int(max_results or 8), 15))
    results: list[dict[str, str]] = []
    via = "duckduckgo_lite"

    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True, max_redirects=3) as client:
        try:
            r = await client.post(
                "https://lite.duckduckgo.com/lite/",
                data={"q": q},
                headers={"User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded"},
            )
            if r.status_code < 400 and r.text:
                results = _parse_ddg_lite(r.text, lim)
        except httpx.HTTPError:
            results = []

        if not results:
            try:
                r = await client.post(
                    "https://html.duckduckgo.com/html/",
                    data={"q": q},
                    headers={"User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded"},
                )
                if r.status_code < 400 and r.text:
                    results = _parse_ddg_html(r.text, lim)
                    if results:
                        via = "duckduckgo_html"
            except httpx.HTTPError:
                results = []

        if not results:
            # Fallback 1: Hacker News Algolia API (keyless, datacenter-friendly, strong technical/systems coverage)
            try:
                hn = await client.get(
                    "https://hn.algolia.com/api/v1/search",
                    params={"query": q, "optionalWords": q, "tags": "story", "hitsPerPage": lim},
                    headers={"User-Agent": UA},
                )
                if hn.status_code < 400:
                    hits = (hn.json() or {}).get("hits") or []
                    for h in hits:
                        u = str(h.get("url") or "").strip()
                        if not u and h.get("objectID"):
                            u = f"https://news.ycombinator.com/item?id={h['objectID']}"
                        t = str(h.get("title") or "").strip()
                        if u and t:
                            pts = h.get("points") or 0
                            cmts = h.get("num_comments") or 0
                            results.append({
                                "title": t[:200],
                                "url": u,
                                "snippet": f"HN discussion ({pts} pts, {cmts} comments)"[:400],
                            })
                        if len(results) >= lim:
                            break
                    if results:
                        via = "hn_algolia"
            except (httpx.HTTPError, ValueError):
                results = []

        if len(results) < min(3, lim):
            # Fallback 2: Wikipedia Search API (keyless, datacenter-friendly)
            try:
                wk = await client.get(
                    "https://en.wikipedia.org/w/api.php",
                    params={
                        "action": "query",
                        "list": "search",
                        "srsearch": q,
                        "srlimit": max(3, lim - len(results)),
                        "format": "json",
                    },
                    headers={"User-Agent": UA},
                )
                if wk.status_code < 400:
                    hits = ((wk.json() or {}).get("query") or {}).get("search") or []
                    for h in hits:
                        t = str(h.get("title") or "").strip()
                        if not t:
                            continue
                        u = f"https://en.wikipedia.org/wiki/{quote(t.replace(' ', '_'))}"
                        snip = html.unescape(re.sub(r"<[^>]+>", "", str(h.get("snippet") or ""))).strip()
                        results.append({"title": t[:200], "url": u, "snippet": snip[:400]})
                        if len(results) >= lim:
                            break
                    if results and via == "duckduckgo_lite":
                        via = "wikipedia"
            except (httpx.HTTPError, ValueError):
                pass

    formatted = "\n\n".join(
        f"Title: {item['title']}\nURL: {item['url']}\nSnippet: {item['snippet']}"
        for item in results
    )
    return {
        "query": q,
        "results": results,
        "count": len(results),
        "via": via,
        "body": formatted or f"No web results found for: {q}",
    }


def _fallback_query_from_args(args: Mapping[str, Any]) -> str:
    for pref in ("query", "q", "topic", "question", "prompt", "objective"):
        v = args.get(pref)
        if isinstance(v, str) and v.strip() and not v.strip().startswith("bb:sha256/"):
            return v.strip()[:300]
    parts: list[str] = []
    for k, v in args.items():
        if str(k).startswith("step_") or not isinstance(v, str):
            continue
        s = v.strip()
        if not s or s.startswith("bb:sha256/"):
            continue
        parts.append(s[:120])
        if sum(len(p) for p in parts) >= 240:
            break
    return " ".join(parts).strip()[:300]


async def dispatch_call(args: Mapping[str, Any]) -> dict[str, Any]:
    """Handle `POST /v1/tools/web` for both `web_fetch` (when `url` is given) and `web_search`."""
    url = str(args.get("url") or "").strip()
    if url and url.lower().startswith(("http://", "https://")):
        return await fetch_page(url, max_chars=int(args.get("max_chars") or MAX_CHARS_DEFAULT))
    q = _fallback_query_from_args(args)
    if not q:
        raise WebToolError("pass either `url` (for web_fetch) or `query` (for web_search)", status=422)
    return await search_web(q, max_results=int(args.get("max_results") or 8))
