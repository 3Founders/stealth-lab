"""Built-in Streamable HTTP MCP bridge for the Kaggle REST API (`/v1/builtin-mcp/kaggle`).

Designed to be registered in Kell's Tool Registry as a public `byo_only` remote_mcp tool so buyers supply
their own Kaggle API credentials (`username:key` or raw `kaggle.json`) via Kell's encrypted credential vault.
Raw Kaggle keys NEVER enter a sandbox container.

Supported MCP tools:
  * `competitions_list`   — search active/past Kaggle competitions
  * `competitions_files`  — list data files for a competition
  * `datasets_search`     — search public Kaggle datasets
  * `datasets_files`      — list files inside a Kaggle dataset
  * `kernels_push`        — push a Python script/notebook to execute on the buyer's Kaggle CPU/GPU/TPU
  * `kernels_status`      — poll execution status of a pushed Kaggle kernel
  * `kernels_output`      — fetch logs & output file metadata from a finished Kaggle kernel
"""
from __future__ import annotations

import base64
import json
import logging
import re
from typing import Any, Optional
from urllib.parse import quote

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse

log = logging.getLogger(__name__)

KAGGLE_API_BASE = "https://www.kaggle.com/api/v1"
KAGGLE_TIMEOUT = 30.0
_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
_FULL_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}/[A-Za-z0-9._-]{1,120}$")

KAGGLE_TOOLS: list[dict[str, Any]] = [
    {
        "name": "competitions_list",
        "description": "Search or list Kaggle competitions by keyword, category, or sort order.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "search": {"type": "string", "description": "Optional keyword query"},
                "category": {"type": "string", "description": "Optional category (featured, research, playground, etc.)"},
                "sort_by": {"type": "string", "description": "Sort order (latestDeadline, prize, numberOfTeams, grouped)"},
                "page": {"type": "integer", "default": 1},
            },
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "competitions_files",
        "description": "List data files (names, sizes, descriptions) for a Kaggle competition.",
        "inputSchema": {
            "type": "object",
            "required": ["competition"],
            "properties": {
                "competition": {"type": "string", "description": "Competition slug, e.g. 'titanic' or 'arc-prize-2025'"},
            },
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "datasets_search",
        "description": "Search public Kaggle datasets by keyword.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "search": {"type": "string", "description": "Search query"},
                "sort_by": {"type": "string", "description": "hottest, votes, updated, active"},
                "file_type": {"type": "string", "description": "all, csv, sqlite, json, bigQuery"},
                "page": {"type": "integer", "default": 1},
            },
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "datasets_files",
        "description": "List files inside a Kaggle dataset (<owner_slug>/<dataset_slug>).",
        "inputSchema": {
            "type": "object",
            "required": ["owner_slug", "dataset_slug"],
            "properties": {
                "owner_slug": {"type": "string"},
                "dataset_slug": {"type": "string"},
            },
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "kernels_push",
        "description": (
            "Push a Python script or notebook to execute on the user's Kaggle CPU/GPU/TPU runtime. "
            "Returns the kernel ref, version number, and URL."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["slug", "title", "code"],
            "properties": {
                "slug": {"type": "string", "description": "Kernel slug '<kaggle_username>/<kernel-slug>'"},
                "title": {"type": "string", "description": "Kernel display title"},
                "code": {"type": "string", "description": "Python source code (or raw .ipynb JSON when code_type='notebook')"},
                "code_type": {"type": "string", "enum": ["script", "notebook"], "default": "script"},
                "language": {"type": "string", "enum": ["python", "r", "rmarkdown"], "default": "python"},
                "enable_gpu": {"type": "boolean", "default": True},
                "enable_tpu": {"type": "boolean", "default": False},
                "enable_internet": {"type": "boolean", "default": False},
                "is_private": {"type": "boolean", "default": True},
                "competition_data_sources": {"type": "array", "items": {"type": "string"}},
                "dataset_data_sources": {"type": "array", "items": {"type": "string"}},
            },
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "kernels_status",
        "description": "Check the execution status ('running', 'complete', 'error', 'cancelAcknowledged') of a Kaggle kernel.",
        "inputSchema": {
            "type": "object",
            "required": ["user_name", "kernel_slug"],
            "properties": {
                "user_name": {"type": "string"},
                "kernel_slug": {"type": "string"},
            },
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "kernels_output",
        "description": "Retrieve execution log and output file list/URLs for a completed Kaggle kernel.",
        "inputSchema": {
            "type": "object",
            "required": ["user_name", "kernel_slug"],
            "properties": {
                "user_name": {"type": "string"},
                "kernel_slug": {"type": "string"},
            },
        },
        "annotations": {"readOnlyHint": True},
    },
]


def parse_kaggle_auth(auth_header: Optional[str]) -> Optional[tuple[str, str]]:
    """Parse Kaggle `(username, key)` from an Authorization header.

    Accepts:
      * `Basic <base64(username:key)>`
      * `Bearer {"username": "...", "key": "..."}` (raw kaggle.json paste)
      * `Bearer username:key`
      * raw `username:key` or `{"username": "...", "key": "..."}`
    """
    raw = str(auth_header or "").strip()
    if not raw:
        return None
    if raw.lower().startswith("basic "):
        token = raw[6:].strip()
        try:
            decoded = base64.b64decode(token).decode("utf-8")
        except Exception:
            return None
        if ":" in decoded:
            u, k = decoded.split(":", 1)
            if u.strip() and k.strip():
                return u.strip(), k.strip()
        return None
    if raw.lower().startswith("bearer "):
        raw = raw[7:].strip()
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
        except Exception:
            return None
        if isinstance(obj, dict):
            u = str(obj.get("username") or "").strip()
            k = str(obj.get("key") or "").strip()
            if u and k:
                return u, k
        return None
    if ":" in raw:
        u, k = raw.split(":", 1)
        if u.strip() and k.strip():
            return u.strip(), k.strip()
    return None


def _basic_header(username: str, key: str) -> str:
    b64 = base64.b64encode(f"{username}:{key}".encode("utf-8")).decode("ascii")
    return f"Basic {b64}"


def _check_slug(val: Any, name: str, *, full: bool = False) -> str:
    s = str(val or "").strip()
    pat = _FULL_SLUG_RE if full else _SLUG_RE
    if not pat.match(s):
        raise ValueError(f"invalid {name}: {s!r}")
    return s


async def _call_kaggle_tool(
    tool_name: str,
    arguments: dict[str, Any],
    creds: tuple[str, str],
    *,
    client: Optional[httpx.AsyncClient] = None,
) -> dict[str, Any]:
    username, key = creds
    headers = {
        "Authorization": _basic_header(username, key),
        "Accept": "application/json",
    }
    own_client = client is None
    if own_client:
        client = httpx.AsyncClient(timeout=KAGGLE_TIMEOUT, follow_redirects=False)
    try:
        if tool_name == "competitions_list":
            params = {
                k: v for k, v in {
                    "search": arguments.get("search"),
                    "category": arguments.get("category"),
                    "sortBy": arguments.get("sort_by"),
                    "page": arguments.get("page") or 1,
                }.items() if v not in (None, "")
            }
            resp = await client.get(f"{KAGGLE_API_BASE}/competitions/list", params=params, headers=headers)
        elif tool_name == "competitions_files":
            comp = _check_slug(arguments.get("competition"), "competition")
            resp = await client.get(f"{KAGGLE_API_BASE}/competitions/data/list/{quote(comp, safe='')}", headers=headers)
        elif tool_name == "datasets_search":
            params = {
                k: v for k, v in {
                    "search": arguments.get("search"),
                    "sortBy": arguments.get("sort_by"),
                    "filetype": arguments.get("file_type"),
                    "page": arguments.get("page") or 1,
                }.items() if v not in (None, "")
            }
            resp = await client.get(f"{KAGGLE_API_BASE}/datasets/list", params=params, headers=headers)
        elif tool_name == "datasets_files":
            owner = _check_slug(arguments.get("owner_slug"), "owner_slug")
            ds = _check_slug(arguments.get("dataset_slug"), "dataset_slug")
            resp = await client.get(
                f"{KAGGLE_API_BASE}/datasets/list/{quote(owner, safe='')}/{quote(ds, safe='')}",
                headers=headers,
            )
        elif tool_name == "kernels_push":
            slug = _check_slug(arguments.get("slug"), "slug", full=True)
            title = str(arguments.get("title") or "").strip()
            code = str(arguments.get("code") or "")
            if not title or not code.strip():
                raise ValueError("title and code are required")
            payload = {
                "slug": slug,
                "newTitle": title[:120],
                "text": code,
                "language": str(arguments.get("language") or "python"),
                "kernelType": str(arguments.get("code_type") or "script"),
                "isPrivate": bool(arguments.get("is_private", True)),
                "enableGpu": bool(arguments.get("enable_gpu", True)),
                "enableTpu": bool(arguments.get("enable_tpu", False)),
                "enableInternet": bool(arguments.get("enable_internet", False)),
                "competitionDataSources": list(arguments.get("competition_data_sources") or []),
                "datasetDataSources": list(arguments.get("dataset_data_sources") or []),
                "kernelDataSources": [],
            }
            resp = await client.post(f"{KAGGLE_API_BASE}/kernels/push", json=payload, headers=headers)
        elif tool_name == "kernels_status":
            u = _check_slug(arguments.get("user_name"), "user_name")
            k = _check_slug(arguments.get("kernel_slug"), "kernel_slug")
            resp = await client.get(
                f"{KAGGLE_API_BASE}/kernels/status",
                params={"userName": u, "kernelSlug": k},
                headers=headers,
            )
        elif tool_name == "kernels_output":
            u = _check_slug(arguments.get("user_name"), "user_name")
            k = _check_slug(arguments.get("kernel_slug"), "kernel_slug")
            resp = await client.get(
                f"{KAGGLE_API_BASE}/kernels/output",
                params={"userName": u, "kernelSlug": k},
                headers=headers,
            )
        else:
            raise ValueError(f"unknown kaggle tool: {tool_name}")

        if resp.status_code >= 400:
            return {
                "ok": False,
                "status": resp.status_code,
                "error": resp.text[:800],
            }
        try:
            data = resp.json()
        except Exception:
            data = resp.text[:4000]
        return {"ok": True, "status": resp.status_code, "data": data}
    finally:
        if own_client and client is not None:
            await client.aclose()


def _rpc_ok(rpc_id: Any, result: dict[str, Any]) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "result": result})


def _rpc_err(rpc_id: Any, code: int, message: str, *, status: int = 200) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}, status_code=status)


def register(server: Any) -> None:
    """Mount `/v1/builtin-mcp/kaggle` on the FastMCP Starlette server."""

    @server.custom_route("/v1/builtin-mcp/kaggle", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def kaggle_mcp_endpoint(request: Request) -> JSONResponse:
        if request.method == "OPTIONS":
            return JSONResponse({}, status_code=204)
        try:
            body = await request.json()
        except Exception:
            return _rpc_err(None, -32700, "invalid JSON body", status=400)

        rpc_id = body.get("id")
        method = str(body.get("method") or "")
        params = body.get("params") or {}

        if method == "initialize":
            return _rpc_ok(rpc_id, {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "kell-builtin-kaggle", "version": "1.0.0"},
            })

        if method in ("notifications/initialized", "ping"):
            return _rpc_ok(rpc_id, {})

        if method == "tools/list":
            return _rpc_ok(rpc_id, {"tools": KAGGLE_TOOLS})

        if method == "tools/call":
            creds = parse_kaggle_auth(request.headers.get("authorization"))
            if creds is None:
                return _rpc_err(
                    rpc_id,
                    -32001,
                    "Kaggle credentials missing or invalid; connect your kaggle.json or 'username:key' in Kell",
                    status=401,
                )
            tool_name = str(params.get("name") or "").strip()
            arguments = params.get("arguments") or {}
            if not isinstance(arguments, dict):
                return _rpc_err(rpc_id, -32602, "arguments must be an object")
            try:
                out = await _call_kaggle_tool(tool_name, arguments, creds)
            except ValueError as exc:
                return _rpc_err(rpc_id, -32602, str(exc))
            except httpx.HTTPError as exc:
                log.warning("kaggle_mcp: upstream HTTP error on %s: %s", tool_name, exc.__class__.__name__)
                return _rpc_err(rpc_id, -32002, f"Kaggle API unreachable: {exc.__class__.__name__}")
            return _rpc_ok(rpc_id, {
                "content": [{"type": "text", "text": json.dumps(out, default=str)}],
                "isError": not bool(out.get("ok")),
            })

        return _rpc_err(rpc_id, -32601, f"unsupported MCP method: {method}")
