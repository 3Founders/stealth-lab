"""Append-only double-entry ledger (docs/blinkit/CreatorEarnings_slice14spec.md §5).

Every financial event posts one `ledger_journals` row (keyed by a unique `idempotency_key`) and two or
more `ledger_entries` rows whose integer debits equal integer credits to the exact paisa:

    SUM(debit amount_paise) == SUM(credit amount_paise)

`ledger_entries` has a Postgres trigger rejecting UPDATE and DELETE; corrections are posted as new
reversing journals so the full audit trail is preserved.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

log = logging.getLogger(__name__)


class LedgerError(ValueError):
    """Raised when a journal is unbalanced, empty, or carries non-positive amounts."""


@dataclass(frozen=True)
class Entry:
    account: str
    direction: str  # "debit" | "credit"
    amount_paise: int

    def __post_init__(self) -> None:
        if not self.account or not self.account.strip():
            raise LedgerError("ledger entry account must be non-empty")
        if self.direction not in ("debit", "credit"):
            raise LedgerError(f"direction must be 'debit' or 'credit', got {self.direction!r}")
        if not isinstance(self.amount_paise, int) or isinstance(self.amount_paise, bool) or self.amount_paise <= 0:
            raise LedgerError(f"amount_paise must be a positive int, got {self.amount_paise!r}")


def debit(account: str, amount_paise: int) -> Entry:
    return Entry(account=account, direction="debit", amount_paise=int(amount_paise))


def credit(account: str, amount_paise: int) -> Entry:
    return Entry(account=account, direction="credit", amount_paise=int(amount_paise))


def verify_balanced(entries: Sequence[Entry]) -> int:
    """Validate that `entries` is non-empty and SUM(debits) == SUM(credits). Returns the total side sum."""
    if len(entries) < 2:
        raise LedgerError("a double-entry journal requires at least 2 entries")
    debits = sum(e.amount_paise for e in entries if e.direction == "debit")
    credits = sum(e.amount_paise for e in entries if e.direction == "credit")
    if debits <= 0 or debits != credits:
        raise LedgerError(f"unbalanced journal: debits={debits} != credits={credits}")
    return debits


async def post_journal(
    conn: Any,
    *,
    idempotency_key: str,
    event_type: str,
    reference_id: str,
    entries: Sequence[Entry],
    currency: str = "INR",
    metadata: Optional[Mapping[str, Any]] = None,
) -> Optional[str]:
    """Insert one balanced journal atomically on an open connection/transaction.

    Returns the new `journal_id` (str), or `None` if `idempotency_key` was already posted (no-op).
    Filters out any zero-amount entries is the caller's responsibility; every passed `Entry` must be > 0.
    """
    verify_balanced(entries)
    key = str(idempotency_key or "").strip()
    if not key:
        raise LedgerError("idempotency_key is required")

    row = await conn.fetchrow(
        """INSERT INTO ledger_journals (idempotency_key, event_type, reference_id, currency, metadata)
           VALUES ($1, $2, $3, $4, $5::jsonb)
           ON CONFLICT (idempotency_key) DO NOTHING
           RETURNING id::text AS id""",
        key,
        str(event_type),
        str(reference_id),
        str(currency or "INR").upper(),
        json.dumps(dict(metadata or {})),
    )
    if row is None:
        return None
    journal_id = str(row["id"])
    for entry in entries:
        await conn.execute(
            """INSERT INTO ledger_entries (journal_id, account, direction, amount_paise)
               VALUES ($1::uuid, $2, $3, $4)""",
            journal_id,
            entry.account,
            entry.direction,
            int(entry.amount_paise),
        )
    return journal_id


def build_settlement_entries(
    *,
    gross_paise: int,
    fee_paise: int,
    platform_paise: int,
    cogs_paise: int,
    actor_credits: Sequence[tuple[str, int]],
    gateway_account: str = "asset:gateway_razorpay",
) -> list[Entry]:
    """Construct balanced double-entry legs for a settled run.

    `actor_credits` is a sequence of `(creator_user_id, amount_paise)` pairs for all held creator
    accruals (`sale`, `subway_usage`, `tool_usage`, `model_usage`, `harness_usage`, `verifier`,
    `upstream`, `referral_bonus`).
    """
    gross = int(gross_paise)
    if gross <= 0:
        return []
    entries: list[Entry] = [debit(gateway_account, gross)]
    if int(fee_paise) > 0:
        entries.append(credit("expense:gateway_and_gst", int(fee_paise)))
    if int(cogs_paise) > 0:
        entries.append(credit("expense:compute_cogs", int(cogs_paise)))
    if int(platform_paise) > 0:
        entries.append(credit("revenue:platform_margin", int(platform_paise)))
    for uid, amt in actor_credits:
        if int(amt) > 0:
            entries.append(credit(f"liability:creator_held:{uid}", int(amt)))
    verify_balanced(entries)
    return entries


async def check_zero_drift(conn: Any) -> dict[str, Any]:
    """Verify ledger integrity: every journal balances and settlements match creator_earnings."""
    unbalanced = await conn.fetch(
        """SELECT j.id::text AS id, j.event_type, j.reference_id,
                  COALESCE(SUM(CASE WHEN e.direction = 'debit' THEN e.amount_paise ELSE 0 END), 0)::bigint AS debits,
                  COALESCE(SUM(CASE WHEN e.direction = 'credit' THEN e.amount_paise ELSE 0 END), 0)::bigint AS credits
             FROM ledger_journals j
             LEFT JOIN ledger_entries e ON e.journal_id = j.id
            GROUP BY j.id, j.event_type, j.reference_id
           HAVING COALESCE(SUM(CASE WHEN e.direction = 'debit' THEN e.amount_paise ELSE 0 END), 0)
               <> COALESCE(SUM(CASE WHEN e.direction = 'credit' THEN e.amount_paise ELSE 0 END), 0)
            LIMIT 25"""
    )
    settlement_drift = await conn.fetch(
        """SELECT s.room_id::text AS room_id,
                  (s.creator_paise + s.subway_paise + s.verifier_paise + s.upstream_paise
                   + s.referral_bonus_paise + s.model_creator_paise + s.tool_creator_paise
                   + s.harness_agent_paise)::bigint AS expected_paise,
                  COALESCE(SUM(e.amount_paise), 0)::bigint AS accrued_paise
             FROM room_settlements s
             LEFT JOIN creator_earnings e
               ON e.purchase_id = s.purchase_id
              AND e.kind IN ('sale', 'subway_usage', 'tool_usage', 'model_usage',
                             'harness_usage', 'verifier', 'upstream', 'referral_bonus')
              AND e.status <> 'reversed'
            WHERE s.settled_at > now() - interval '30 days'
            GROUP BY s.room_id, s.creator_paise, s.subway_paise, s.verifier_paise, s.upstream_paise,
                     s.referral_bonus_paise, s.model_creator_paise, s.tool_creator_paise, s.harness_agent_paise
           HAVING (s.creator_paise + s.subway_paise + s.verifier_paise + s.upstream_paise
                   + s.referral_bonus_paise + s.model_creator_paise + s.tool_creator_paise
                   + s.harness_agent_paise) <> COALESCE(SUM(e.amount_paise), 0)
            LIMIT 25"""
    )
    return {
        "ok": len(unbalanced) == 0 and len(settlement_drift) == 0,
        "unbalanced_journals": [dict(r) for r in unbalanced],
        "settlement_drift": [dict(r) for r in settlement_drift],
    }
