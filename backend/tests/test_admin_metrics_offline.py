"""`GET /v1/admin/metrics` (docs/blinkit/slice08spec.md 3.3): the numbers, the alert, and the gate."""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.api import admin_billing
from app.mcp_server import rest_routes
from app.services import way_margins


class _Pool:
    """Answers the scorecard's queries by matching a fragment of each statement."""

    def __init__(self, values: dict[str, object] | None = None, rows: dict[str, list] | None = None):
        self.values = values or {}
        self.rows = rows or {}

    def _pick(self, table: dict, sql: str):
        # The LONGEST matching fragment wins: otherwise a generic key shadows a specific one.
        hits = [(len(fragment), value) for fragment, value in table.items() if fragment in sql]
        return max(hits)[1] if hits else None

    async def fetchval(self, sql, *args):
        return self._pick(self.values, sql)

    async def fetchrow(self, sql, *args):
        return self._pick(self.rows, sql) if False else self.values.get("__row__")

    async def fetch(self, sql, *args):
        return self._pick(self.rows, sql) or []


@pytest.mark.asyncio
async def test_the_investor_block_is_computed_from_settlements_and_purchases():
    class _Ledger:
        async def fetchval(self, sql, *args):
            if "SUM(gross_paise)" in sql:
                return 10_000_000                      # Rs 100,000 gross
            if "SUM(fee_paise + platform_paise)" in sql:
                return 2_840_000
            if "SUM(model_paise + tool_paise)" in sql:
                return 3_180_000
            if "status = 'verified' AND attempt_count <= 1" in sql:
                return 89
            if "FROM way_runs WHERE status = 'verified'" in sql:
                return 100
            if "achieves_goal_id IS NOT NULL" in sql:
                return 31
            if "buyer_user_id IN" in sql:
                return 11_800_000                       # repeat buyers
            if "SUM(amount_paise)" in sql:
                return 10_000_000                       # all paid
            if "COUNT(*)" in sql:
                return 100
            return None

    investor = await way_margins.investor_metrics(_Ledger(), days=30)
    assert investor["verified_gmv_inr"] == 100000.0
    assert investor["net_take_rate_pct"] == 28.4
    assert investor["inference_gross_margin_pct"] == 68.2
    assert investor["first_pass_verified_pct"] == 89.0
    assert investor["goal_match_to_paid_pct"] == 31.0
    assert investor["nrr_pct"] == 118.0


@pytest.mark.asyncio
async def test_a_way_over_the_cogs_ceiling_is_an_alert():
    pool = _Pool(rows={
        "v_way_unit_economics": [{"procedure_row_id": "p1", "name": "Deck Way", "p95_cogs_pct": 84.0}],
    })
    alerts = await way_margins.margin_alerts(pool, days=30)
    assert alerts and alerts[0]["p95_cogs_pct"] == 84.0
    # The alert query asks the database for the ceiling, so the rule cannot drift from the page.
    assert way_margins.COGS_ALERT_PCT == 80.0


@pytest.mark.asyncio
async def test_settlement_drift_counts_both_directions():
    class _Drift(_Pool):
        async def fetchrow(self, sql, *args):
            return {"paid_without_settlement": 2, "settlement_without_purchase": 1}

    assert await way_margins.settlement_drift(_Drift(), days=30) == 3


@pytest.mark.asyncio
async def test_a_missing_optional_table_is_zero_not_an_error():
    class _Broken:
        async def fetchval(self, sql, *args):
            raise RuntimeError("no such table")

        async def fetchrow(self, sql, *args):
            raise RuntimeError("no such table")

        async def fetch(self, sql, *args):
            raise RuntimeError("no such table")

    body = await way_margins.scorecard(_Broken(), days=30)
    assert body["window_days"] == 30
    assert body["investor"]["verified_gmv_inr"] == 0.0
    assert body["operations"]["settlement_drift_count"] == 0


# ---------------------------------------------------------------- the gate

def _ctx(*, admin=True, aal="aal1"):
    from app.services import auth_context as ac

    scopes = frozenset({ac.ADMIN_OPS}) if admin else frozenset()
    return ac.AuthContext(user_id="u1", subject="user:u1", scopes=scopes, claims={"aal": aal})


def test_a_person_without_the_admin_scope_is_forbidden(monkeypatch):
    monkeypatch.delenv("ADMIN_REQUIRE_MFA", raising=False)
    with pytest.raises(HTTPException) as caught:
        admin_billing.check_billing_admin(_ctx(admin=False))
    assert caught.value.status_code == 403


def test_mfa_is_enforced_when_the_deployment_asks(monkeypatch):
    monkeypatch.setenv("ADMIN_REQUIRE_MFA", "on")
    with pytest.raises(HTTPException) as caught:
        admin_billing.check_billing_admin(_ctx(admin=True, aal="aal1"))
    assert caught.value.status_code == 403 and "multi-factor" in str(caught.value.detail)
    # aal2 passes
    admin_billing.check_billing_admin(_ctx(admin=True, aal="aal2"))


def test_a_non_auth_context_is_forbidden():
    with pytest.raises(HTTPException):
        admin_billing.check_billing_admin(object(), mfa=False)


# ---------------------------------------------------------------- deployed parity

def test_the_deployed_origin_serves_admin_metrics_but_not_the_margins_route():
    assert rest_routes.is_user_path("/v1/admin/metrics")
    assert rest_routes.is_user_path("/v1/studio/rollouts/p1")
    # `/v1/admin/margins` is served by procedure_billing_routes on its own path; it must not be
    # captured by the prefix added here.
    assert not rest_routes.is_user_path("/v1/admin/margins")
