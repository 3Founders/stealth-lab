"""Keenable web search and page fetch: works keyless out of the box and upgrades automatically with KEENABLE_API_KEY.

R0: read-only public web data. Results are third-party data: every answer is labelled untrusted and scanned for
prompt-injection shapes (app/services/untrusted.py), which flags, never cleans.
"""
from app.tool_providers.keenable.client import (
    ADAPTER_ONLY,
    ALIASES,
    BASE_URL,
    GOALS,
    RISK,
    SERVERS,
    TOOLS,
    available,
    call,
)
from app.tool_providers.keenable.mcp_server import list_tools

__all__ = [
    "ADAPTER_ONLY",
    "ALIASES",
    "BASE_URL",
    "GOALS",
    "RISK",
    "SERVERS",
    "TOOLS",
    "available",
    "call",
    "list_tools",
]
