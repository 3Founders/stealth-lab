"""Round two of the sweeps: tighter, fielded queries.

Round one (sweep.py) used loose arXiv/OpenAlex queries and returned mostly noise.
This one searches titles/abstracts with quoted phrases and relevance sorting.
"""
from __future__ import annotations

import io
import json
import os
import re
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
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


E = env()


def get(url: str, timeout: int = 60) -> str:
    with urllib.request.urlopen(urllib.request.Request(url), timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def post(url: str, body: dict, headers: dict, timeout: int = 60) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(),
        headers={"content-type": "application/json", **headers}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


# ---------------------------------------------------------------- Exa round 2
EXA = [
    "one bootstrap request instead of many: aggregate page data server side",
    "HTTP/2 multiplexing removes six connection limit SSE streaming",
    "cache stampede single flight Go x/sync/singleflight",
    "database connection pool size formula latency queueing",
    "stale-while-revalidate dashboard cache invalidation pattern",
    "optimistic UI update from SSE event payload without refetch",
]


def exa() -> str:
    key = E.get("EXA_API_KEY")
    if not key:
        return "EXA_API_KEY not set\n"
    out = ["# Exa sweep, round two\n"]
    for q in EXA:
        out.append(f"\n## {q}\n")
        try:
            data = post("https://api.exa.ai/search", {
                "query": q, "type": "auto", "numResults": 6,
                "contents": {"text": {"maxCharacters": 1600}}}, {"x-api-key": key})
        except Exception as exc:  # noqa: BLE001
            out.append(f"- ERROR {type(exc).__name__}: {exc}\n")
            continue
        for r in data.get("results", []):
            out.append("### %s\n<%s>\n%s\n\n" % (
                (r.get("title") or "").strip(), r.get("url") or "",
                re.sub(r"\s+", " ", r.get("text") or "").strip()[:1300]))
        time.sleep(0.4)
    return "".join(out)


# ---------------------------------------------------------------- arXiv round 2
ARXIV = [
    'abs:"N+1" AND abs:query AND abs:database',
    'abs:"materialized view" AND abs:maintenance',
    'abs:"incremental view maintenance"',
    'abs:prefetching AND abs:"web" AND abs:latency',
    'abs:"tail latency" AND abs:cache',
    'abs:"connection pooling"',
    'abs:"request coalescing"',
    'abs:"speculative execution" AND abs:"web"',
    'abs:"page load" AND abs:latency',
    'abs:"read model" AND abs:"eventual consistency"',
]


def arxiv() -> str:
    out = ["# arXiv sweep, round two\n"]
    for q in ARXIV:
        out.append(f"\n## {q}\n")
        url = "http://export.arxiv.org/api/query?" + urllib.parse.urlencode(
            {"search_query": q, "start": 0, "max_results": 5, "sortBy": "relevance"})
        try:
            root = ET.fromstring(get(url))
        except Exception as exc:  # noqa: BLE001
            out.append(f"- ERROR {type(exc).__name__}: {exc}\n")
            continue
        ns = {"a": "http://www.w3.org/2005/Atom"}
        for e in root.findall("a:entry", ns):
            title = re.sub(r"\s+", " ", e.findtext("a:title", "", ns) or "").strip()
            out.append("- **%s** (%s) <%s>\n  %s\n" % (
                title, (e.findtext("a:published", "", ns) or "")[:10],
                (e.findtext("a:id", "", ns) or "").strip(),
                re.sub(r"\s+", " ", e.findtext("a:summary", "", ns) or "").strip()[:800]))
        time.sleep(3.1)
    return "".join(out)


# ---------------------------------------------------------------- OpenAlex round 2
OPENALEX = [
    "N+1 query problem",
    "incremental view maintenance",
    "materialized view maintenance",
    "web prefetching",
    "tail latency caching",
    "database connection pooling",
    "server-sent events",
    "query result caching web applications",
    "read model eventual consistency",
    "latency optimization web applications",
]


def openalex() -> str:
    key = E.get("OPENALEX_API_KEY")
    out = ["# OpenAlex sweep, round two (title/abstract search, relevance)\n"]
    for q in OPENALEX:
        out.append(f"\n## {q}\n")
        params = {
            "filter": f"title_and_abstract.search:{q}",
            "per-page": 6,
            "select": "id,doi,title,publication_year,cited_by_count,abstract_inverted_index",
        }
        if key:
            params["api_key"] = key
        try:
            data = json.loads(get("https://api.openalex.org/works?" + urllib.parse.urlencode(params)))
        except Exception as exc:  # noqa: BLE001
            out.append(f"- ERROR {type(exc).__name__}: {exc}\n")
            continue
        for w in data.get("results", []):
            inv = w.get("abstract_inverted_index") or {}
            words = sorted((p, wd) for wd, ps in inv.items() for p in ps)
            out.append("- **%s** (%s) cited %s <%s>\n  %s\n" % (
                (w.get("title") or "").strip(), w.get("publication_year"), w.get("cited_by_count"),
                w.get("doi") or w.get("id"), " ".join(wd for _, wd in words)[:700]))
        time.sleep(0.3)
    return "".join(out)


if __name__ == "__main__":
    import sys

    for name in sys.argv[1:] or ["exa", "arxiv", "openalex"]:
        text = globals()[name]()
        path = os.path.join(HERE, f"{name}_round2.md")
        io.open(path, "w", encoding="utf-8", newline="\n").write(text)
        print(f"{name}: {len(text)} chars -> {path}")
