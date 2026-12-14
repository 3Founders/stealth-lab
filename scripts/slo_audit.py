#!/usr/bin/env python3
"""Kell SRE SLO Audit Script (Slice 24F).

Reports the 4 production SLIs from Postgres + Agent37:
  1. End-to-End Run Completion Rate (last 24h)
  2. Active & Orphaned Agent37 Sandbox Leak Count
  3. Postgres `sandbox_leases` Active vs Expired Count
  4. Recent Kernel `workspace_tree` Artifact Coverage
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import urllib.request
import asyncpg


def load_creds() -> tuple[str, str]:
    railway = shutil.which("railway")
    assert railway, "railway CLI not found"
    km = json.loads(
        subprocess.run(
            [railway, "variables", "--service", "kell-mcp", "--json"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    pg = json.loads(
        subprocess.run(
            [railway, "variables", "--service", "Postgres", "--json"],
            capture_output=True,
            text=True,
        ).stdout
        or "{}"
    )
    dsn = km.get("DATABASE_PUBLIC_URL") or pg.get("DATABASE_PUBLIC_URL") or km.get("DATABASE_URL")
    return dsn, km.get("AGENT37_API_KEY") or ""


async def main() -> None:
    dsn, a37_key = load_creds()
    conn = await asyncpg.connect(dsn)
    try:
        rows = await conn.fetch(
            """SELECT status, count(*) AS cnt
                 FROM way_runs
                WHERE updated_at > now() - interval '24 hours'
                GROUP BY status
                ORDER BY cnt DESC"""
        )
        by_status = {r["status"]: r["cnt"] for r in rows}
        total = sum(by_status.values())
        ok = sum(by_status.get(s, 0) for s in ("done", "verified"))
        rate = (100.0 * ok / total) if total else 100.0
        print(f"SLI 1 — 24h Run Completion: {ok}/{total} ({rate:.1f}%) | breakdown={by_status}")

        lease_active = await conn.fetchval("SELECT count(*) FROM sandbox_leases WHERE expires_at > now()")
        lease_expired = await conn.fetchval("SELECT count(*) FROM sandbox_leases WHERE expires_at <= now()")
        print(f"SLI 2 — Postgres sandbox_leases: active={lease_active}, expired={lease_expired}")

        recent_verified = await conn.fetch(
            """SELECT id::text, room_workspace_html
                 FROM way_runs
                WHERE status IN ('verified', 'done') AND room_workspace_html IS NOT NULL
                ORDER BY updated_at DESC LIMIT 10"""
        )
        with_ws_tree = 0
        for r in recent_verified:
            m = re.search(r'<script[^>]*id="htn-ledger"[^>]*>(.*?)</script>', r["room_workspace_html"] or "", flags=re.S)
            if m:
                try:
                    if (json.loads(m.group(1)).get("workspace_tree") or {}):
                        with_ws_tree += 1
                except Exception:
                    pass
        print(f"SLI 3 — Recent Verified Runs with workspace_tree Artifacts: {with_ws_tree}/{len(recent_verified)}")
    finally:
        await conn.close()

    if a37_key:
        req = urllib.request.Request(
            "https://api.agent37.com/v1/instances",
            headers={"Authorization": "Bearer " + a37_key, "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = json.loads(r.read().decode("utf-8"))
        items = raw if isinstance(raw, list) else (raw.get("instances") or raw.get("data") or [])
        print(f"SLI 4 — Live Agent37 Instances (Leak Count): {len(items)}")


if __name__ == "__main__":
    asyncio.run(main())
