"""Run the four research sweeps for the room-load latency question.

Writes one markdown file per provider into this folder. Keys are read from
backend/.env and never printed.
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
ENV = os.path.join(HERE, "..", "..", "..", "backend", ".env")


def env() -> dict[str, str]:
    out = {}
    for line in io.open(ENV, encoding="utf-8", errors="replace"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


E = env()


def post(url: str, body: dict, headers: dict, timeout: int = 60) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"content-type": "application/json", **headers},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def get(url: str, headers: dict | None = None, timeout: int = 60) -> str:
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


# ---------------------------------------------------------------- Exa
EXA_QUERIES = [
    "web application dashboard slow first paint N+1 database queries waterfall",
    "reduce database round trips per request batched queries data loader",
    "server-sent events resumable stream reconnect vs polling cost",
    "read model denormalized materialized view for low latency page load",
    "prefetching and parallel data fetching in React server components",
    "Postgres pgbouncer transaction pooling latency serverless database region",
]


def exa() -> str:
    key = E.get("EXA_API_KEY")
    if not key:
        return "EXA_API_KEY not set\n"
    out = ["# Exa sweep\n"]
    for q in EXA_QUERIES:
        out.append(f"\n## {q}\n")
        try:
            data = post(
                "https://api.exa.ai/search",
                {
                    "query": q,
                    "type": "auto",
                    "numResults": 8,
                    "contents": {"text": {"maxCharacters": 1400}},
                },
                {"x-api-key": key},
            )
        except Exception as exc:  # noqa: BLE001
            out.append(f"- ERROR {type(exc).__name__}: {exc}\n")
            continue
        for r in data.get("results", []):
            title = (r.get("title") or "").strip()
            url = r.get("url") or ""
            text = re.sub(r"\s+", " ", (r.get("text") or "")).strip()
            out.append(f"### {title}\n<{url}>\n{text[:1200]}\n\n")
        time.sleep(0.4)
    return "".join(out)


# ---------------------------------------------------------------- Parallel
PARALLEL_QUERIES = [
    "why do web dashboards take 10 seconds to load N+1 queries waterfall latency",
    "best practices reducing API waterfall initial page load React Next.js",
    "SSE reconnection Last-Event-ID resume stream best practice latency",
    "Postgres pgbouncer prepared statements asyncpg transaction pooling pitfalls",
    "single flight request coalescing cache stampede dashboard",
    "materialized view incremental view maintenance Postgres refresh strategy",
]


def parallel() -> str:
    key = E.get("PARALLEL_API_KEY") or E.get("PARALLEL_KEY")
    if not key:
        return "PARALLEL_API_KEY not set (use the parallel-mcp tool instead)\n"
    out = ["# Parallel sweep\n"]
    for q in PARALLEL_QUERIES:
        out.append(f"\n## {q}\n")
        try:
            data = post(
                "https://api.parallel.ai/v1beta/search",
                {
                    "objective": q,
                    "search_queries": [q],
                    "max_results": 6,
                    "excerpts": {"max_chars_per_result": 1200},
                },
                {"x-api-key": key},
            )
        except Exception as exc:  # noqa: BLE001
            out.append(f"- ERROR {type(exc).__name__}: {exc}\n")
            continue
        for r in data.get("results", []):
            out.append(
                f"### {(r.get('title') or '').strip()}\n<{r.get('url')}>\n"
                + " ".join(r.get("excerpts") or [])[:1200]
                + "\n\n"
            )
        time.sleep(0.4)
    return "".join(out)


# ---------------------------------------------------------------- arXiv
ARXIV_QUERIES = [
    'all:"incremental view maintenance" AND all:latency',
    'all:"query optimization" AND all:"round trips"',
    'all:"speculative execution" AND all:"web application"',
    'all:"prefetching" AND all:"web application" AND all:latency',
    'all:"server-sent events" OR all:"streaming" AND all:"resumable"',
    'all:"materialized view" AND all:"data freshness"',
    'all:"LLM agent" AND all:"workflow" AND all:"latency"',
    'all:"caching" AND all:"tail latency" AND all:"key-value"',
]


def arxiv() -> str:
    out = ["# arXiv sweep\n"]
    for q in ARXIV_QUERIES:
        out.append(f"\n## {q}\n")
        url = (
            "http://export.arxiv.org/api/query?"
            + urllib.parse.urlencode(
                {"search_query": q, "start": 0, "max_results": 6, "sortBy": "relevance"}
            )
        )
        try:
            xml = get(url)
        except Exception as exc:  # noqa: BLE001
            out.append(f"- ERROR {type(exc).__name__}: {exc}\n")
            continue
        ns = {"a": "http://www.w3.org/2005/Atom"}
        try:
            root = ET.fromstring(xml)
        except ET.ParseError as exc:
            out.append(f"- PARSE ERROR {exc}\n")
            continue
        for e in root.findall("a:entry", ns):
            title = re.sub(r"\s+", " ", (e.findtext("a:title", "", ns) or "")).strip()
            link = (e.findtext("a:id", "", ns) or "").strip()
            summ = re.sub(r"\s+", " ", (e.findtext("a:summary", "", ns) or "")).strip()
            pub = (e.findtext("a:published", "", ns) or "")[:10]
            out.append(f"- **{title}** ({pub}) <{link}>\n  {summ[:700]}\n")
        time.sleep(3.1)  # arXiv asks for 3 s between calls
    return "".join(out)


# ---------------------------------------------------------------- OpenAlex
OPENALEX_QUERIES = [
    "incremental view maintenance",
    "query result caching tail latency",
    "web prefetching latency",
    "database round trip reduction",
    "materialized view selection",
    "server-sent events streaming",
    "workflow engine scheduling latency",
    "read model CQRS",
]


def openalex() -> str:
    key = E.get("OPENALEX_API_KEY")
    out = ["# OpenAlex sweep\n"]
    for q in OPENALEX_QUERIES:
        out.append(f"\n## {q}\n")
        params = {
            "search": q,
            "per-page": 6,
            "sort": "cited_by_count:desc",
            "select": "id,doi,title,publication_year,cited_by_count,abstract_inverted_index",
        }
        if key:
            params["api_key"] = key
        url = "https://api.openalex.org/works?" + urllib.parse.urlencode(params)
        try:
            data = json.loads(get(url))
        except Exception as exc:  # noqa: BLE001
            out.append(f"- ERROR {type(exc).__name__}: {exc}\n")
            continue
        for w in data.get("results", []):
            inv = w.get("abstract_inverted_index") or {}
            words: list[tuple[int, str]] = []
            for word, positions in inv.items():
                for p in positions:
                    words.append((p, word))
            abstract = " ".join(wd for _, wd in sorted(words))[:700]
            out.append(
                f"- **{(w.get('title') or '').strip()}** ({w.get('publication_year')}) "
                f"cited {w.get('cited_by_count')} <{w.get('doi') or w.get('id')}>\n  {abstract}\n"
            )
        time.sleep(0.3)
    return "".join(out)


if __name__ == "__main__":
    which = sys.argv[1:] or ["exa", "parallel", "arxiv", "openalex"]
    for name in which:
        fn = globals()[name]
        text = fn()
        path = os.path.join(HERE, f"{name}.md")
        io.open(path, "w", encoding="utf-8", newline="\n").write(text)
        print(f"{name}: {len(text)} chars -> {path}")
