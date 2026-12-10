"""A run parked on a tool credential (S04 §3.5, exit tests 8 and 9).

The room must be able to say *why* it is waiting and *what* to connect, without the panel guessing. The record is
the refused `tool_calls` row the gateway wrote: it already carries the registration, the resource and the scopes.
"""

from __future__ import annotations

import asyncio
from typing import Any

from app.services import room_runs as rr


class _Pool:
    def __init__(self, row: Any = None, *, raises: bool = False) -> None:
        self.row = row
        self.raises = raises
        self.queries: list[str] = []

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        self.queries.append(sql)
        if self.raises:
            raise RuntimeError("relation tool_calls does not exist")
        return self.row


def test_a_refused_call_becomes_a_connect_row():
    pool = _Pool({"registration": "reg-1", "tool_name": "send_email",
                  "code": "TOOL_CREDENTIAL_MISSING",
                  "detail": {"resource": "https://mail.example.com/mcp",
                             "scopes": ["write:mail"], "oauth_supported": True,
                             "reason": "no usable credential for this tool"}})

    found = asyncio.run(rr._needs_credential(pool, "00000000-0000-0000-0000-000000000001"))

    assert found == {"registration": "reg-1", "tool": "send_email",
                     "resource": "https://mail.example.com/mcp", "scopes": ["write:mail"],
                     "oauth": True, "code": "TOOL_CREDENTIAL_MISSING",
                     "provider_name": "mail.example.com",
                     "signup_url": "https://mail.example.com", "signup_host": None,
                     "free_tier_note": None,
                     "reason": "no usable credential for this tool"}


def test_a_scope_escalation_is_a_pause_and_is_oauth_by_definition():
    # Exit test 11: a 403 insufficient_scope parks the run and the room offers a re-consent for that scope.
    pool = _Pool({"registration": "reg-1", "tool_name": "send_email", "code": "TOOL_INSUFFICIENT_SCOPE",
                  "detail": {"resource": "https://mail.example.com/mcp", "scopes": ["write:mail"],
                             "reason": "the tool needs more scope"}})

    found = asyncio.run(rr._needs_credential(pool, "run-1"))

    assert found["code"] == "TOOL_INSUFFICIENT_SCOPE" and found["oauth"] is True
    assert found["scopes"] == ["write:mail"]


def test_a_key_based_tool_is_not_offered_oauth():
    pool = _Pool({"registration": "reg-1", "tool_name": "lookup", "code": "TOOL_CREDENTIAL_MISSING",
                  "detail": {"scopes": [], "oauth_supported": False, "reason": "no usable credential"}})

    assert asyncio.run(rr._needs_credential(pool, "run-1"))["oauth"] is False


def test_no_refusal_means_no_pause():
    assert asyncio.run(rr._needs_credential(_Pool(None), "run-1")) is None


def test_an_older_database_has_no_tool_pause_instead_of_a_500():
    assert asyncio.run(rr._needs_credential(_Pool(raises=True), "run-1")) is None


def test_a_row_without_detail_still_names_the_tool():
    pool = _Pool({"registration": None, "tool_name": "lookup", "detail": None})

    found = asyncio.run(rr._needs_credential(pool, "run-1"))

    assert found["tool"] == "lookup" and found["registration"] is None
    assert found["scopes"] == [] and found["reason"]


def test_a_row_from_another_query_is_not_mistaken_for_a_refusal():
    # The room-readiness fakes return purchase rows for any SQL; a row without `tool_name` is not a tool refusal.
    pool = _Pool({"status": "paid", "consumed_at": None})

    assert asyncio.run(rr._needs_credential(pool, "run-1")) is None
