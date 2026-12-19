#!/usr/bin/env python3
"""
The single, documented entry point for applying this project's database
schema (ticket 17, memory-substrate map).

Replaces the previously-documented `for f in db/0*.sql` loop, which is a
real, live bug: that glob only matches filenames starting with the digit
'0', so it silently skips db/10_code_sourced_agents.sql -- the migration
that creates the tables app/services/code_review.py inserts into. This
script lists real files in real lexical order instead.

Adds a real ledger (schema_migrations: filename, checksum, applied_at,
kind) -- there was none before. Every migration file is idempotent DDL
(CREATE TABLE IF NOT EXISTS, ALTER TABLE ADD COLUMN IF NOT EXISTS, etc, a
convention already followed throughout db/*.sql), so running this against
an already-provisioned database is safe: files already applied via the old
loop will simply be re-run once (a no-op) and recorded in the ledger for
the first time. From that point forward, the ledger -- not "did I already
run this by hand" -- governs what runs.

All files in db/*.sql are treated uniformly (kind='schema' for every
file, including 09_seed_internal_agents.sql). Ticket 17's own answer
flagged seed data mixed into the DDL sequence as a real smell and
suggested a separate db/seeds/ folder -- deliberately not adopted here on
request: the distinction is organizational, not load-bearing (nothing
downstream depends on it), and the file works fine tracked exactly like
every other migration. Revisit later if it starts to matter.

Usage:
    python3 scripts/migrate.py                # apply all pending migrations
    python3 scripts/migrate.py --dry-run       # show what would run, apply nothing
    python3 scripts/migrate.py --status        # show ledger state, apply nothing
    python3 scripts/migrate.py --dsn <url>     # override $DATABASE_URL
    python3 scripts/migrate.py --target search  # the search/log database (project B):
                                                # $SEARCH_DATABASE_URL or --dsn

Targets: every file belongs to the control database (and knowledge shards)
unless its FIRST line is `-- target: search`; those files create the tables of
the search/log database (docs/sharding.md, control project B) and run ONLY with
`--target search`, which runs nothing else. Each database keeps its own ledger.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import re
import sys
from pathlib import Path

import asyncpg

DB_DIR = Path(__file__).resolve().parent.parent / "db"

LEDGER_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    filename    TEXT PRIMARY KEY,
    checksum    TEXT NOT NULL,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    kind        TEXT NOT NULL DEFAULT 'schema' CHECK (kind IN ('schema', 'seed'))
);
"""
# 'kind' stays in the ledger even though every real file today is
# 'schema' -- cheap to keep, and a real db/seeds/ split remains a valid
# option later without a ledger migration of its own if it ever matters.


def _checksum(path: Path) -> str:
    # Hash the migration's *text*, not its byte-level line endings. A
    # migration's meaning is unchanged by CRLF vs LF; a Windows checkout
    # with core.autocrlf=true must not read as an edited migration. CRLF
    # and a lone trailing CR are both normalised to LF before hashing.
    raw = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return hashlib.sha256(raw).hexdigest()


def _sort_key(path: Path) -> tuple[int, str]:
    """(leading integer, full filename) -- numeric on the migration
    number, string as the tiebreak (so 08a/08b, both number 8, still sort
    08a before 08b). A pure lexical sort on the filename (this script's
    original approach) breaks the moment a migration number exceeds 99:
    "100_..." sorts before "93_..." as a STRING (its own prior docstring
    already flagged this exact caveat as a future risk). That silently
    hit in practice once migrations 100-107 existed alongside pending
    93-99 -- 101_preserved_script_identity.sql (which needs the `role`
    column migration 98 adds) ran before 98 ever did, and failed with
    UndefinedColumnError. Numeric comparison on the leading digits fixes
    the ordering for any number of digits, not just up to 99."""
    m = re.match(r"^(\d+)", path.name)
    return (int(m.group(1)) if m else 0, path.name)


def _real_files(directory: Path) -> list[Path]:
    """
    Real files, in real NUMERIC order (see `_sort_key`) -- deliberately
    not `sorted(directory.glob("0*.sql"))` (the buggy pattern this
    replaced originally: it only matches filenames starting with '0') nor
    a plain lexical `sorted()` on the path (broken for migration numbers
    >= 100, see `_sort_key`'s own docstring).
    """
    if not directory.exists():
        return []
    return sorted((p for p in directory.glob("*.sql") if p.is_file()), key=_sort_key)


async def _ensure_ledger(conn: asyncpg.Connection) -> None:
    await conn.execute(LEDGER_DDL)


async def _ledger_checksum(conn: asyncpg.Connection, filename: str) -> str | None:
    row = await conn.fetchrow(
        "SELECT checksum FROM schema_migrations WHERE filename = $1", filename
    )
    return row["checksum"] if row else None


TARGETS = ("control", "search")


def _target_of(path: Path) -> str:
    """'search' iff the file's first line is `-- target: search`, else 'control'."""
    with path.open(encoding="utf-8") as handle:
        first = handle.readline().strip().lower()
    return "search" if first.replace(" ", "") == "--target:search" else "control"


def _build_plan(target: str = "control") -> list[tuple[Path, str]]:
    """Returns (path, kind) pairs in real apply order -- the db/*.sql files of
    `target`, numeric order, all tagged 'schema'. No seeds/ subfolder."""
    if target not in TARGETS:
        raise ValueError(f"target must be one of {TARGETS}")
    return [(f, "schema") for f in _real_files(DB_DIR) if _target_of(f) == target]


MIGRATE_ADVISORY_LOCK_ID = 742138910


def _is_no_transaction(sql: str) -> bool:
    """Return True if the migration opts out of wrapping in BEGIN/COMMIT (e.g. CREATE INDEX CONCURRENTLY)."""
    for line in sql.splitlines()[:8]:
        norm = line.strip().lower().replace(" ", "")
        if norm in ("--no-transaction", "--notransaction"):
            return True
    return False


async def _exec_with_lock_retry(conn: asyncpg.Connection, sql: str, *, transactional: bool) -> None:
    """Run migration SQL with a 2s lock_timeout and bounded retry on LockNotAvailable (55P03)."""
    max_attempts = 5
    for attempt in range(1, max_attempts + 1):
        try:
            if transactional:
                async with conn.transaction():
                    await conn.execute("SET LOCAL lock_timeout = '2s'")
                    await conn.execute(sql)
            else:
                await conn.execute("SET lock_timeout = '2s'")
                try:
                    await conn.execute(sql)
                finally:
                    await conn.execute("RESET lock_timeout")
            return
        except asyncpg.exceptions.LockNotAvailableError:
            if attempt == max_attempts:
                raise
            wait_s = min(10.0, 1.5 * attempt)
            print(f"  lock busy (attempt {attempt}/{max_attempts}), retrying in {wait_s:.1f}s ...")
            await asyncio.sleep(wait_s)


async def run(
    dsn: str,
    dry_run: bool = False,
    status_only: bool = False,
    target: str = "control",
    allow_pooler: bool = False,
) -> int:
    if not dry_run and not status_only and not allow_pooler and "-pooler" in dsn:
        raise RuntimeError(
            "Refusing to run DDL migrations through a PgBouncer '-pooler' DSN "
            "(session advisory locks & CONCURRENTLY indexes require a direct connection). "
            "Pass MIGRATE_DATABASE_URL (direct Neon DSN) or --allow-pooler."
        )
    conn = await asyncpg.connect(dsn)
    exit_code = 0
    locked = False
    try:
        if not dry_run and not status_only:
            # Slice 37.5: serialize concurrent multi-replica container startups via advisory lock.
            await conn.execute("SELECT pg_advisory_lock($1)", MIGRATE_ADVISORY_LOCK_ID)
            locked = True
        await _ensure_ledger(conn)

        for path, kind in _build_plan(target):
            checksum = _checksum(path)
            ledger_checksum = await _ledger_checksum(conn, path.name)

            if ledger_checksum is not None:
                if ledger_checksum != checksum:
                    print(
                        f"MISMATCH  {path.name}: the file on disk does not match "
                        f"what the ledger recorded as applied -- this migration was "
                        f"edited after being applied. Not re-running it silently; "
                        f"resolve by hand (a new migration file, or a deliberate "
                        f"ledger correction)."
                    )
                    exit_code = 1
                elif status_only:
                    print(f"applied   {path.name}")
                continue

            if status_only:
                print(f"pending   {path.name}")
                continue

            if dry_run:
                print(f"would run {path.name}")
                continue

            print(f"applying  {path.name} ...")
            sql = path.read_text()
            no_tx = _is_no_transaction(sql)
            await _exec_with_lock_retry(conn, sql, transactional=not no_tx)
            await conn.execute(
                "INSERT INTO schema_migrations (filename, checksum, kind) "
                "VALUES ($1, $2, $3) ON CONFLICT (filename) DO NOTHING",
                path.name, checksum, kind,
            )
            print(f"applied   {path.name}")

        return exit_code
    finally:
        if locked:
            try:
                await conn.execute("SELECT pg_advisory_unlock($1)", MIGRATE_ADVISORY_LOCK_ID)
            except Exception:  # noqa: BLE001
                pass
        await conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    # Load backend/.env if python-dotenv is available, so the documented
    # workflow works without manual environment exports (matches
    # scripts/bootstrap_demo.py behavior). Silent no-op when dotenv or the
    # file are absent -- --dsn / $DATABASE_URL still win.
    try:
        from dotenv import load_dotenv
        load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    except ImportError:
        pass
    ap.add_argument("--dsn", default=None,
                     help="defaults to $DATABASE_URL ($SEARCH_DATABASE_URL with --target search)")
    ap.add_argument("--target", choices=TARGETS, default="control",
                    help="control (default: control database / knowledge shards) or search (project B)")
    ap.add_argument("--dry-run", action="store_true", help="show what would run, apply nothing")
    ap.add_argument("--status", action="store_true", help="show ledger state, apply nothing")
    ap.add_argument("--allow-pooler", action="store_true", help="allow running against a PgBouncer -pooler DSN")
    args = ap.parse_args()
    if args.dsn is None:
        args.dsn = os.environ.get("SEARCH_DATABASE_URL" if args.target == "search" else "DATABASE_URL")

    if not args.dsn:
        print("ERROR: no DATABASE_URL in environment and no --dsn given.")
        return 1
    if args.dry_run and args.status:
        print("ERROR: --dry-run and --status are mutually exclusive.")
        return 1

    return asyncio.run(
        run(args.dsn, dry_run=args.dry_run, status_only=args.status, target=args.target, allow_pooler=args.allow_pooler)
    )


if __name__ == "__main__":
    sys.exit(main())
