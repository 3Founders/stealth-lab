"""Keenable's tools in MCP shape, for discover_tools(server="keenable") and the gateway."""
from __future__ import annotations

from typing import Any

from app.tool_providers.keenable.client import TOOLS

TYPES: dict[str, str] = {
    "query": "Natural-language description of the ideal web page to find",
    "objective": "2-3 sentences of task context explaining what facts a useful page should state",
    "max_results": "Number of results to return (1-20, default 5)",
    "snippet_max_length": "Maximum characters of snippet text per result (180-10000, default 600)",
    "site": "Restrict search results to a single domain (e.g. 'arxiv.org')",
    "exclude_domains": "Domains to exclude from results (e.g. ['pinterest.com'])",
    "published_after": "Only pages published after this date or relative offset (e.g. '2026-01-01', '7d')",
    "published_before": "Only pages published before this date or relative offset",
    "query_time": "Point-in-time upper bound (Time Machine search): ISO date or offset like '30d'",
    "mode": "Search mode: 'pro' (default, higher quality) or 'realtime' (lowest latency)",
    "url": "Single web page URL to read as clean Markdown",
    "urls": "List of web page URLs to read in one call (up to 20 keyed, 10 keyless)",
    "prompt": "Optional extraction instruction to answer from each fetched page instead of full Markdown",
    "max_chars": "Hard cap on returned characters per page (default 6000)",
    "max_age_hours": "Max age in hours for Keenable's indexed copy (0 = always fetch live)",
}
INTEGERS = {"max_results", "snippet_max_length", "max_chars"}
NUMBERS = {"max_age_hours"}
STRING_ARRAYS = {"urls", "exclude_domains"}


def list_tools() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for name, spec in TOOLS.items():
        props: dict[str, Any] = {}
        for p in spec["params"]:
            if p in STRING_ARRAYS:
                props[p] = {"type": "array", "items": {"type": "string"}, "description": TYPES.get(p, p)}
            elif p in INTEGERS:
                props[p] = {"type": "integer", "description": TYPES.get(p, p)}
            elif p in NUMBERS:
                props[p] = {"type": "number", "description": TYPES.get(p, p)}
            elif p == "mode":
                props[p] = {"type": "string", "enum": ["pro", "realtime"], "description": TYPES.get(p, p)}
            else:
                props[p] = {"type": "string", "description": TYPES.get(p, p)}
        out.append({
            "name": name,
            "description": spec["description"],
            "inputSchema": {
                "type": "object",
                "required": [p for p, req in spec["params"].items() if req],
                "properties": props,
            },
        })
    return out
