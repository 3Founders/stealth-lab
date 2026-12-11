"""Recording which model actually ran, and why (docs/blinkit/slice03spec.md §3.3).

The gateway already fails over between models. What it did not do is say so: `ChatOutcome.fell_back` is a list on a
reply that nobody keeps, so "this Way is priced on deepseek-v4-pro" was a claim no query could check.

This module is the record. One `model_attempts` row per provider attempt — including the ones that failed and the ones
that were refused — so four questions have an answer:

  * *what was asked for, and what ran* — `requested`, `mode`, `model`;
  * *on whose credential* — `tier` (platform | creator | byo);
  * *why this attempt happened at all* — `reason` ("the first choice", "primary 503", "cost order");
  * *what it cost and whether it worked* — `outcome`, `cost_usd`, `latency_ms`.

Two rules the spec locks, both enforced here:

  * **`pinned` never substitutes.** A pinned model that is down is a refusal with `MODEL_UNAVAILABLE`, not a quieter,
    cheaper model. A Way's price was measured on that model.
  * **A budget cap is not a downgrade.** At the cap the call is refused (`BUDGET_EXCEEDED`); rerouting it would make
    the sample that produced the price disagree with the run.

Recording must never break the answer: every write here swallows its own failure and logs it. A missing ledger row is a
worse system, and an answer that could not be sent because its ledger write failed is a broken one.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Optional

log = logging.getLogger(__name__)

MODES = ("auto", "pinned")
TIERS = ("platform", "creator", "byo")
OUTCOMES = ("ok", "failed", "refused")

#: The two refusals that name themselves, so the client can tell "try later" from "this cannot work here".
MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
BUDGET_EXCEEDED = "BUDGET_EXCEEDED"

#: How a reason is worded. Kept here, not in chat.py, so the record reads the same whoever wrote it.
REASON_FIRST = "the first choice"
REASON_ORDER = "the next in the order"


@dataclass(frozen=True)
class Attempt:
    """One provider attempt, as it is about to be written."""

    requested: str
    mode: str
    tier: str
    connection: str
    provider: str
    model: str
    outcome: str
    reason: str = ""
    run_id: Optional[str] = None
    step_coord: Optional[str] = None
    owner_id: Optional[str] = None
    latency_ms: Optional[int] = None
    cost_usd: Optional[float] = None
    #: Structured token counters (S08) + Slice 14 multi-actor metering fields.
    input_tokens: Optional[int] = None
    cached_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    listing_id: Optional[str] = None
    cost_paise: Optional[int] = None
    harness: str = "none"

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}, got {self.mode!r}")
        if self.tier not in TIERS:
            raise ValueError(f"tier must be one of {TIERS}, got {self.tier!r}")
        if self.outcome not in OUTCOMES:
            raise ValueError(f"outcome must be one of {OUTCOMES}, got {self.outcome!r}")


def message_of(exc: BaseException) -> str:
    """The exception's message, whole.

    Python truncates `str(e)` to 511 characters with no ellipsis once `args` holds a single string
    longer than that, and our refusals are long (they say which model, why it failed, and that it
    was not substituted). Read `args[0]` so the detail survives into the client's error envelope.
    """
    first = exc.args[0] if exc.args else None
    return first if isinstance(first, str) and first else str(exc)


def answer_for(exc: BaseException) -> Optional[tuple[int, str, str]]:
    """How a provider refusal is answered over HTTP: (status, kind, code), or None.

    One place, because there are two surfaces (the API app's `/v1/chat/completions` and the MCP
    server's own route) and a client must not have to know which one it reached. The rules are the
    slice's own (§3.3):

      * a model nobody offers is 404 `model_not_found`, even when a pin wrapped that reason in
        MODEL_UNAVAILABLE (the model does not exist for this caller);
      * a pin that could not reach the model it named is 503 `model_unavailable` — the request was
        fine, the model was not there, and it was not substituted;
      * a run at its cap is 402 `budget_exceeded`, never a downgrade;
      * a strict data class on an endpoint that has not declared zero retention is 422.

    None means "this is the caller's own 400" (a malformed body), which the caller maps itself.
    """
    from app.providers.types import ProviderCallDenied, ProviderCallFailed

    text = message_of(exc)
    if isinstance(exc, ProviderCallDenied) and text.startswith("unknown data_class"):
        return 403, "permission_error", "policy_denied"
    if isinstance(exc, ProviderCallDenied) and "has not declared zero data retention" in text:
        return 422, "invalid_request_error", "data_class_not_allowed"
    if (isinstance(exc, ProviderCallFailed) and exc.status is not None and 400 <= exc.status < 500
            and exc.status not in (401, 402, 403, 429) and not text.startswith(MODEL_UNAVAILABLE)):
        return 400, "invalid_request_error", "upstream_rejected_request"
    if text.startswith(MODEL_UNAVAILABLE) and "no connection available" not in text:
        return 503, "api_error", "model_unavailable"
    if text.startswith(BUDGET_EXCEEDED):
        return 402, "permission_error", "budget_exceeded"
    if isinstance(exc, ProviderCallDenied):
        if "no connection available" in text:
            return 404, "invalid_request_error", "model_not_found"
        if text.startswith(MODEL_UNAVAILABLE):
            return 503, "api_error", "model_unavailable"
        return 403, "permission_error", "policy_denied"
    if isinstance(exc, ProviderCallFailed):
        if exc.status == 429:
            return 429, "rate_limit_error", "upstream_rate_limited"
        if exc.status is not None and 400 <= exc.status < 500 and exc.status not in (401, 402, 403):
            return 400, "invalid_request_error", "upstream_rejected_request"
        return 502, "api_error", "upstream_unavailable"
    return None


def mode_of(requested: str, *, pinned: Optional[bool] = None) -> str:
    """`auto` or `pinned`, from the request.

    An explicit flag wins. Otherwise the name decides, the way the gateway already reads it: the literal `auto` is the
    routing mode, and naming a model is a pin — a caller that names a model has said which model it wants.
    """
    if pinned is True:
        return "pinned"
    if pinned is False:
        return "auto"
    return "auto" if (requested or "").strip().lower() in ("", "auto") else "pinned"


def tier_of(connection_owner: str, *, way_row_id: Optional[str] = None,
            scope: Optional[str] = None) -> str:
    """Which of the three credential tiers a connection belongs to (§3.2).

    It is the registry's own `owner` field, not a new concept: `platform` is kell's key, `user:<creator>` on a Way's
    credential is the creator's, and `user:<subject>` is that person's own.
    """
    owner = (connection_owner or "platform").strip()
    if owner == "platform":
        return "platform"
    if owner.startswith("user:") and (scope == "way" or way_row_id):
        return "creator"
    return "byo"


def substitute_error(requested: str, *, mode: str, why: str) -> Optional[str]:
    """The refusal to raise INSTEAD of trying the next model, or None when falling over is allowed.

    Only `pinned` refuses to move. An outage on an `auto` request is what `auto` is for.
    """
    if mode != "pinned":
        return None
    return (f"{MODEL_UNAVAILABLE}: {requested} could not be reached ({why}), and this request pinned it — a model is not "
            f"substituted for one this Way names")


def budget_error(requested: str, *, cap_usd: Optional[float], spent_usd: Optional[float]) -> Optional[str]:
    """The refusal at a cap. Deliberately NOT a reroute to something cheaper (§3.3)."""
    if cap_usd is None or spent_usd is None:
        return None
    if float(spent_usd) < float(cap_usd):
        return None
    return (f"{BUDGET_EXCEEDED}: {requested} has used {float(spent_usd):.4f} of its {float(cap_usd):.4f} USD cap; "
            f"this is refused rather than run on a cheaper model, because the price was measured on this one")


def key_refusal(*, key_provider: str, connection_provider: str, key_host: str, connection_host: str) -> Optional[str]:
    """Why a stored key may not be used for this connection, or None when it may (§3.4).

    A key for provider X presented for provider Y is a refusal, not a fallback, and so is a key bound to a host the
    connection does not reach: the binding is what stops a stolen row being replayed somewhere its owner never named.
    """
    if (key_provider or "").strip().lower() != (connection_provider or "").strip().lower():
        return (f"this key is for {key_provider!r} and the connection speaks to {connection_provider!r}: "
                f"a key is not used for another provider")
    if _host(key_host) != _host(connection_host):
        return (f"this key may only be sent to {key_host!r}; the connection reaches {connection_host!r}")
    return None


def _host(url: str) -> str:
    from urllib.parse import urlparse

    try:
        return (urlparse(url or "").hostname or "").strip().lower()
    except ValueError:
        return ""


async def record(pool: Any, attempts: list[Attempt]) -> int:
    """Write the attempts, newest last. Returns how many were written; never raises.

    `pool` is the product's asyncpg pool. One INSERT per attempt rather than one statement for the list: an attempt
    that fails to write must not take the others down with it, and a run's three attempts are never worth a batch.
    """
    if not attempts:
        return 0
    if pool is None:
        # No database in this deployment (a test, or a standalone run): the record is simply not kept. It is never a
        # reason to refuse the call it describes.
        return 0
    written = 0
    for a in attempts:
        try:
            await pool.execute(
                """INSERT INTO model_attempts
                     (owner_id, run_id, step_coord, requested, mode, tier, connection, provider, model, outcome,
                      reason, latency_ms, cost_usd, input_tokens, cached_tokens,
                      listing_id, tokens_in, tokens_out, cost_paise, harness)
                   VALUES ($1, $2::uuid, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15,
                           $16::uuid, $17, $18, $19, $20)""",
                a.owner_id, _uuid_or_none(a.run_id), a.step_coord, a.requested, a.mode, a.tier, a.connection,
                a.provider, a.model, a.outcome, a.reason[:400], a.latency_ms, a.cost_usd,
                a.input_tokens, a.cached_tokens,
                _uuid_or_none(a.listing_id), int(a.input_tokens or 0), int(a.output_tokens or 0),
                int(a.cost_paise or 0), str(a.harness or "none")[:40])
            written += 1
        except Exception:  # noqa: BLE001 -- fall back to pre-273 columns if migration not applied yet
            try:
                await pool.execute(
                    """INSERT INTO model_attempts
                         (owner_id, run_id, step_coord, requested, mode, tier, connection, provider, model, outcome,
                          reason, latency_ms, cost_usd, input_tokens, cached_tokens)
                       VALUES ($1, $2::uuid, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)""",
                    a.owner_id, _uuid_or_none(a.run_id), a.step_coord, a.requested, a.mode, a.tier, a.connection,
                    a.provider, a.model, a.outcome, a.reason[:400], a.latency_ms, a.cost_usd,
                    a.input_tokens, a.cached_tokens)
                written += 1
            except Exception:  # noqa: BLE001 -- the record must never break the call it is describing
                log.warning("could not record a model attempt (%s/%s/%s)", a.tier, a.connection, a.outcome, exc_info=True)
    return written


def _uuid_or_none(value: Optional[str]) -> Optional[str]:
    import uuid

    if not value:
        return None
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return None


def attempts_for(fell_back: list[dict[str, Any]], *, requested: str, mode: str, tier: str,
                 final: Optional[dict[str, Any]] = None) -> list[Attempt]:
    """Turn `ChatOutcome.fell_back` plus the winning attempt into the rows to write.

    `chat()` records one entry per losing attempt (`{"unit", "error"}` or `{"unit", "refused"}`); the winner is the
    `final` outcome. The reconstruction lives here so a test can assert the record without a provider.
    """
    rows: list[Attempt] = []
    for position, lost in enumerate(fell_back):
        reason = str(lost.get("error") or lost.get("refused") or "")
        rows.append(Attempt(
            requested=requested,
            mode=mode,
            tier=tier,
            connection=str(lost.get("connection_id") or lost.get("unit") or ""),
            provider=str(lost.get("unit") or ""),
            model=str(lost.get("unit") or ""),
            outcome="failed" if "error" in lost else "refused",
            reason=reason or ("the first choice" if position == 0 else "the next in the order"),
        ))
    if final is not None:
        rows.append(Attempt(
            requested=requested,
            mode=mode,
            tier=tier,
            connection=str(final.get("connection_id") or ""),
            provider=str(final.get("provider") or ""),
            model=str(final.get("model") or ""),
            outcome="ok",
            reason=REASON_FIRST if not rows else _why_after(rows),
            latency_ms=final.get("latency_ms"),
            cost_usd=final.get("cost_usd"),
            input_tokens=final.get("input_tokens"),
            cached_tokens=final.get("cached_tokens"),
        ))
    return rows


def _why_after(rows: list[Attempt]) -> str:
    """The reason the winning attempt happened: it ran because the ones before it did not."""
    first = rows[0]
    detail = first.reason.strip()
    return f"{REASON_ORDER}: {first.model or first.connection} {detail}".strip()
