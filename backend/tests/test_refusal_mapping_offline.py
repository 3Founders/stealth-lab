"""The refusal mapping, in one place and at both surfaces (docs/blinkit/slice03spec.md §3.3).

A client must not have to know whether it reached the API app or the MCP service: the same refusal
gets the same status and code on either. These pin the four the slice names, plus the shared helper
they both call.
"""
from __future__ import annotations

import pytest
from starlette.requests import Request

from app.mcp_server import chat_routes
from app.providers import attempts
from app.providers.types import ProviderCallDenied, ProviderCallFailed


def _request() -> Request:
    return Request({"type": "http", "method": "POST", "path": "/v1/chat/completions",
                    "headers": [(b"content-type", b"application/json")], "query_string": b""})


def _body(exc: BaseException) -> dict:
    response = chat_routes._failure(_request(), exc)
    import json

    return {"status": response.status_code, "body": json.loads(response.body)}


@pytest.mark.parametrize(("message", "status", "code"), [
    ("no connection available to you offers 'x'", 404, "model_not_found"),
    ("MODEL_UNAVAILABLE: x could not be reached (503), and this request pinned it", 503, "model_unavailable"),
    ("BUDGET_EXCEEDED: x has used 1.0 of its 1.0 USD cap", 402, "budget_exceeded"),
    ("connection 'k' has not declared zero data retention, so PERSONAL_DATA data may not be sent to it",
     422, "data_class_not_allowed"),
])
def test_the_shared_decision(message, status, code):
    assert attempts.answer_for(ProviderCallDenied(message)) == (status, {
        404: "invalid_request_error", 503: "api_error", 402: "permission_error", 422: "invalid_request_error",
    }[status], code)


def test_a_model_nobody_offers_is_404_even_when_a_pin_wrapped_it():
    # The pinned wrapper spells the same reason with MODEL_UNAVAILABLE in front; the model still does
    # not exist for this caller, so it is 404 rather than "try later".
    exc = ProviderCallDenied("MODEL_UNAVAILABLE: x could not be reached (no connection available to you offers x)")
    assert attempts.answer_for(exc) == (404, "invalid_request_error", "model_not_found")


def test_an_untouched_call_is_not_a_refusal():
    assert attempts.answer_for(RuntimeError("something else")) is None


def test_the_mcp_route_answers_404():
    out = _body(ProviderCallDenied("no connection available to you offers 'x'"))
    assert out["status"] == 404
    assert out["body"]["error"]["code"] == "model_not_found"


def test_the_mcp_route_answers_503_for_a_pinned_model_that_could_not_answer():
    out = _body(ProviderCallDenied("MODEL_UNAVAILABLE: x could not be reached (503), and this request pinned it"))
    assert out["status"] == 503
    assert out["body"]["error"]["code"] == "model_unavailable"


def test_the_mcp_route_answers_402_at_the_cap():
    out = _body(ProviderCallDenied("BUDGET_EXCEEDED: x has used 1.0 of its 1.0 USD cap"))
    assert out["status"] == 402
    assert out["body"]["error"]["code"] == "budget_exceeded"


def test_the_mcp_route_answers_422_for_a_strict_class_on_a_non_zdr_endpoint():
    out = _body(ProviderCallDenied("connection 'k' has not declared zero data retention, so PERSONAL_DATA may not be sent"))
    assert out["status"] == 422
    assert out["body"]["error"]["code"] == "data_class_not_allowed"


def test_the_mcp_route_keeps_429_and_upstream_4xx_distinct():
    out = _body(ProviderCallFailed("slow down", status=429))
    assert out["status"] == 429 and out["body"]["error"]["code"] == "upstream_rate_limited"
    out = _body(ProviderCallFailed("bad request", status=400))
    assert out["status"] == 400 and out["body"]["error"]["code"] == "upstream_rejected_request"
