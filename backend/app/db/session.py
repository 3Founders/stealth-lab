"""
Connection pool setup.

The JSONB codec registration below is not optional. Without it asyncpg
returns JSONB columns as raw `str`, so every `properties` / `io_schema` /
`change_set` field silently arrives as a string that looks fine until
something tries to subscript it. Registering the codec at pool init is
the only place this needs handling.
"""
from __future__ import annotations

import json
import os
from typing import Optional

import asyncpg

from app.config import settings

_pool: Optional[asyncpg.Pool] = None


async def _init_connection(conn: asyncpg.Connection) -> None:
    await conn.set_type_codec(
        "jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
    )
    await conn.set_type_codec(
        "json", encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
    )


RESET_TIMEOUT_S = float(os.environ.get("DB_RESET_TIMEOUT_SECONDS", "30"))
COMMAND_TIMEOUT_S = float(os.environ.get("DB_COMMAND_TIMEOUT_SECONDS", "300"))


class BoundedConnection(asyncpg.Connection):
    """asyncpg resets a connection when it goes back to its pool, with NO timeout. A connection that died silently
    (a network blip; a hosted compute restarted, e.g. on a compute-size change) never answers, so the reset -- and the
    task returning it -- waited forever: production 2026-10-01, a whole ingestion run froze in Pool.release. With a
    bound, a reset that does not answer fails, and asyncpg then terminates that connection and opens a new one."""

    async def reset(self, *, timeout=None):
        return await super().reset(timeout=timeout if timeout is not None else RESET_TIMEOUT_S)


def bounded_pool_kwargs(kwargs: dict) -> dict:
    """Defaults every pool in this codebase uses: the bounded reset above, and a command timeout so that no query
    waits forever on a dead connection (generous: 5 minutes; DB_COMMAND_TIMEOUT_SECONDS)."""
    kwargs.setdefault("connection_class", BoundedConnection)
    kwargs.setdefault("command_timeout", COMMAND_TIMEOUT_S)
    return kwargs


async def create_pool(dsn: Optional[str] = None, **kwargs) -> asyncpg.Pool:
    """
    HOSTED-POSTGRES NOTE (Phase 1 portability audit,
    .scratch/postgres_portability.md): a pooled connection string from a
    provider like Supabase or Neon fronts the real database with
    PgBouncer in TRANSACTION mode -- asyncpg's default server-side
    prepared-statement caching is a real, documented incompatibility
    with that (statements silently fail as "prepared statement ... does
    not exist" once a session-bound backend connection changes
    mid-pool-lifetime). `**kwargs` already forwards to
    `asyncpg.create_pool`/`asyncpg.connect`, so no code change is needed
    here -- a caller deploying against a POOLED hosted connection string
    should pass `statement_cache_size=0` explicitly:

        create_pool(pooled_dsn, statement_cache_size=0)

    A DIRECT (non-pooled/session-mode) connection string needs no such
    flag. `scripts/migrate.py` in particular should always target the
    direct connection string, never the pooled one -- DDL under a
    transaction-mode pooler is a second, independent hazard beyond
    prepared statements.
    """
    dsn = dsn or settings.require("database_url")
    if "statement_cache_size" not in kwargs and _is_transaction_pooler(dsn):
        kwargs["statement_cache_size"] = 0   # PgBouncer transaction mode: see the note above
    return await asyncpg.create_pool(
        dsn,
        init=_init_connection,
        min_size=kwargs.pop("min_size", settings.db_pool_min_size),
        max_size=kwargs.pop("max_size", settings.db_pool_max_size),
        **bounded_pool_kwargs(kwargs),
    )


def _is_transaction_pooler(dsn: str) -> bool:
    """Whether the DSN points at a PgBouncer-style transaction pooler.

    Neon's pooled endpoint carries `-pooler` in its host, but a self-hosted PgBouncer does not: it may
    be named `pgbouncer`, sit behind a `pooler.` prefix, listen on 6432, or be declared in the query
    string. asyncpg's prepared-statement cache must be off behind any of them (S08 A3A.2).
    """
    from urllib.parse import parse_qs, urlparse

    try:
        parts = urlparse(dsn)
        host = (parts.hostname or "").lower()
        port = parts.port
        query = {k.lower(): v for k, v in parse_qs(parts.query).items()}
    except ValueError:
        return False
    if "pgbouncer" in host or "pooler" in host:
        return True
    if port == 6432:
        return True
    if any(v and v[0].strip().lower() in ("true", "1", "on")
           for k, v in query.items() if k in ("pgbouncer", "pgbouncer_transaction")):
        return True
    mode = (query.get("pool_mode") or [""])[0].strip().lower()
    return mode == "transaction"


async def get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        _pool = await create_pool()
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
