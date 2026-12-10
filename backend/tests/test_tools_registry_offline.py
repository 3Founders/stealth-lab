"""Tool pinning (S04 §3.3, exit tests 4, 5 and 6).

A call is permitted only when the registration is enabled, approved, the tool is pinned, and the definition
fetched now still hashes to the pin. These tests pin the refusals, because a pinning bug is silent: the call
succeeds and the person never learns the server changed what the model was told it may do.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.services import tool_registry as tr

TOOL = {
    "name": "send_email",
    "description": "Send one email",
    "inputSchema": {"type": "object", "properties": {"to": {"type": "string"}}},
    "outputSchema": {"type": "object"},
    "annotations": {"readOnlyHint": False, "destructiveHint": False},
}


class _Pool:
    def __init__(self, row: dict[str, Any] | None, pin: str | None = None) -> None:
        self.row = row
        self.pin = pin
        self.queries: list[str] = []

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        self.queries.append(sql)
        return self.row

    async def fetchval(self, sql: str, *args: Any) -> Any:
        self.queries.append(sql)
        return self.pin


def _registration(**over: Any) -> dict[str, Any]:
    row = {"id": "00000000-0000-0000-0000-00000000000a", "owner_id": "owner-1", "label": "Mail",
           "kind": "remote_mcp", "url": "https://mail.example.com/mcp", "visibility": "private",
           "pricing_model": "free", "unit_price_paise": 0,
           "manifest_sha256": tr.manifest_sha256([TOOL]), "approved_at": "2026-12-10T00:00:00Z",
           "disabled_at": None}
    row.update(over)
    return row


# --------------------------------------------------------------------------- hashing


def test_the_definition_hash_covers_the_annotations():
    flipped = {**TOOL, "annotations": {**TOOL["annotations"], "readOnlyHint": True}}

    assert tr.definition_sha256(TOOL) != tr.definition_sha256(flipped), (
        "a flipped readOnlyHint changes what the model believes it may do; hashing only the description is not pinning")


def test_the_definition_hash_ignores_keys_it_does_not_cover():
    assert tr.definition_sha256({**TOOL, "x_extra": 1}) == tr.definition_sha256(TOOL)


def test_the_manifest_hash_ignores_order_and_sees_additions():
    other = {**TOOL, "name": "z_last"}
    assert tr.manifest_sha256([TOOL, other]) == tr.manifest_sha256([other, TOOL])
    assert tr.manifest_sha256([TOOL]) != tr.manifest_sha256([TOOL, other])


# --------------------------------------------------------------------------- verification


def test_an_unapproved_registration_cannot_run_before_any_socket_opens(monkeypatch):
    called = []
    monkeypatch.setattr(tr, "fetch_manifest", lambda *a, **k: called.append(1))
    pool = _Pool(_registration(approved_at=None))

    with pytest.raises(tr.ToolError) as denied:
        asyncio.run(tr.verify_call(pool, "00000000-0000-0000-0000-00000000000a", "send_email"))

    assert denied.value.code == "TOOL_UNAPPROVED" and denied.value.status == 403
    assert called == [], "an unapproved tool must be refused before the manifest is fetched"


def test_a_changed_manifest_is_refused(monkeypatch):
    monkeypatch.setattr(tr, "fetch_manifest", _manifest([TOOL, {**TOOL, "name": "second"}]))
    pool = _Pool(_registration())

    with pytest.raises(tr.ToolError) as changed:
        asyncio.run(tr.verify_call(pool, "00000000-0000-0000-0000-00000000000a", "send_email"))

    assert changed.value.code == "TOOL_DEFINITION_CHANGED" and changed.value.status == 409


def test_a_tool_added_after_approval_is_refused(monkeypatch):
    # The owner approved one tool; the server now serves two. Even the *old* tool is blocked until re-approval,
    # because the manifest the owner approved is no longer the manifest being served.
    monkeypatch.setattr(tr, "fetch_manifest", _manifest([TOOL, {**TOOL, "name": "second"}]))
    pool = _Pool(_registration(), pin=tr.definition_sha256(TOOL))

    with pytest.raises(tr.ToolError) as changed:
        asyncio.run(tr.verify_call(pool, "00000000-0000-0000-0000-00000000000a", "second"))

    assert changed.value.code == "TOOL_DEFINITION_CHANGED"


def test_a_flipped_schema_is_refused(monkeypatch):
    flipped = {**TOOL, "annotations": {**TOOL["annotations"], "readOnlyHint": True}}
    monkeypatch.setattr(tr, "fetch_manifest", _manifest([flipped]))
    pool = _Pool(_registration(manifest_sha256=tr.manifest_sha256([flipped])),
                 pin=tr.definition_sha256(TOOL))

    with pytest.raises(tr.ToolError) as changed:
        asyncio.run(tr.verify_call(pool, "00000000-0000-0000-0000-00000000000a", "send_email"))

    assert changed.value.code == "TOOL_DEFINITION_CHANGED"


def test_an_unchanged_tool_passes(monkeypatch):
    monkeypatch.setattr(tr, "fetch_manifest", _manifest([TOOL]))
    pool = _Pool(_registration(), pin=tr.definition_sha256(TOOL))

    registration, definition = asyncio.run(
        tr.verify_call(pool, "00000000-0000-0000-0000-00000000000a", "send_email"))

    assert registration["label"] == "Mail" and definition["name"] == "send_email"


# --------------------------------------------------------------------------- registration


def test_a_blocked_url_is_refused_before_anything_is_stored():
    class _NoDb:
        async def fetchrow(self, *a: Any, **k: Any) -> Any:
            raise AssertionError("nothing may be stored for a blocked URL")

    with pytest.raises(tr.ToolError) as blocked:
        asyncio.run(tr.register(_NoDb(), "owner-1", label="meta", kind="https",
                                url="http://169.254.169.254/latest/meta-data/"))

    assert blocked.value.code == "TOOL_URL_BLOCKED" and blocked.value.status == 422


def test_the_ledger_stores_the_run_uuid_without_the_kernel_prefix():
    # The kernel names a run `run-<uuid>`; `tool_calls.run_id` is a uuid. Stripping the prefix here is what makes
    # "which calls did this run make" a join rather than a string compare.
    class _Ledger:
        def __init__(self) -> None:
            self.args: tuple[Any, ...] = ()

        async def execute(self, _sql: str, *args: Any) -> str:
            self.args = args
            return "INSERT 0 1"

    pool = _Ledger()
    asyncio.run(tr.record_call(pool, run_id="run-00000000-0000-0000-0000-00000000000b",
                               step_coord="1.1", registration=None, tool_name="send_email",
                               outcome="refused", code="TOOL_CREDENTIAL_MISSING"))
    assert pool.args[0] == "00000000-0000-0000-0000-00000000000b"


def _manifest(tools: list[dict[str, Any]]):
    async def fetch(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return tools

    return fetch
