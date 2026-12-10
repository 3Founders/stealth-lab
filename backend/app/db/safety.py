"""Guard for hand-run dev/probe scripts.

Those scripts reach whatever `DATABASE_URL` says. A laptop that once pointed at production (or a
shell that inherited it) can then write there while somebody believes they are poking a local copy.
`STEALTHLAB_ENV=production` makes them refuse unless `ALLOW_PRODUCTION_WRITES=1` says the run is
deliberate. The deployed service does not set `STEALTHLAB_ENV` this way, and migrate/service code
does not call this helper.
"""
from __future__ import annotations

import os
from typing import Optional


def production_writes_refused(script: str, *, env: Optional[str] = None) -> bool:
    environment = (env if env is not None else os.environ.get("STEALTHLAB_ENV", "")).strip().lower()
    explicit = (os.environ.get("ALLOW_PRODUCTION_WRITES", "") or "").strip().lower() in ("1", "on", "true", "yes")
    return environment in ("production", "prod") and not explicit


def refuse_production_writes(script: str) -> None:
    """Call at the top of a dev/probe `main()`. Raises SystemExit with an actionable sentence."""
    if production_writes_refused(script):
        raise SystemExit(
            f"{script}: STEALTHLAB_ENV=production. This is a hand-run dev/probe script and will not "
            "touch the production database by accident. Re-run with ALLOW_PRODUCTION_WRITES=1 if that "
            "is really what you want, or unset STEALTHLAB_ENV to use the local database.")
