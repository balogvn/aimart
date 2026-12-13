"""``rest_payment_outcome``: what became of a request to a paid REST route, read from what the
x402 SDK answered it (its 402's PAYMENT-REQUIRED ``error``, its PAYMENT-RESPONSE receipt) and
from what ``_Answered`` noted while it ran (a verify or a settle that raised).

The SDK states a facilitator that could not answer only in the exception's own words, as if it
were the payment's reason; the note says it instead. A header that is no base64 JSON object is
no answer: nothing in it is read. Every value here is synthetic.
"""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest
from starlette.requests import Request
from starlette.responses import Response

from aimart_parquet import payments as payments_module
from aimart_parquet.demand import DemandSignals
from aimart_parquet.payments import rest_payment_outcome

PAID = "rest:POST /v1/convert"


def request(**headers: str) -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/v1/convert",
            "query_string": b"",
            "headers": [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()],
        }
    )


def b64(value: Any) -> str:
    return base64.b64encode(json.dumps(value).encode()).decode()


def answered(status: int, **headers: str) -> Response:
    return Response(
        status_code=status, headers={k.replace("_", "-"): v for k, v in headers.items()}
    )


def quoted_with(error: Any) -> Response:
    return answered(402, payment_required=b64({"x402Version": 2, "error": error, "accepts": []}))


SIGNED = {"payment_signature": "eyJzeW50aGV0aWMiOiB0cnVlfQ=="}


def test_an_unpaid_request_quoted_is_a_quote() -> None:
    assert rest_payment_outcome(request(), quoted_with("Payment required")) == "quoted"


@pytest.mark.parametrize("status", [200, 400, 500, 502, 503])
def test_an_unpaid_request_answered_with_no_quote_is_no_payment_event(status: int) -> None:
    # A 400 or a 503 is counted where it is decided (the body check, the initialization).
    assert rest_payment_outcome(request(), answered(status)) is None


@pytest.mark.parametrize(
    ("headers", "error", "outcome"),
    [
        (SIGNED, "Payment required", "refused: unreadable_payment"),  # sent, not readable
        ({"x_payment": "eyJ4NDAyVmVyc2lvbiI6MX0="}, "Payment required", "refused: x402_v1_header"),
        (SIGNED, "No matching payment requirements", "refused: no_matching_requirement"),
        (SIGNED, "insufficient_funds", "refused: insufficient_funds"),  # the facilitator's code
        (SIGNED, "extension_echo_mismatch", "refused: extension_echo_mismatch"),  # the SDK's
        (SIGNED, "All connection attempts failed", "refused: (other)"),  # words, not a code
        (SIGNED, "0x" + "cd" * 20, "refused: (other)"),
        (SIGNED, None, "refused: (other)"),
        (SIGNED, ["insufficient_funds"], "refused: (other)"),
    ],
)
def test_a_refused_payment_is_counted_with_its_reason(
    headers: dict[str, str], error: Any, outcome: str
) -> None:
    assert rest_payment_outcome(request(**headers), quoted_with(error)) == outcome


@pytest.mark.parametrize(
    "required",
    [
        None,  # no header
        "not base64 at all!",
        base64.b64encode(b"\xff\xfe not utf-8").decode(),
        base64.b64encode(b"{not json").decode(),
        b64(["a", "list"]),
        base64.b64encode(b"[" * 100_000 + b"]" * 100_000).decode(),  # nested too deep
    ],
)
def test_a_402_whose_header_is_no_answer_is_refused_for_no_stated_reason(
    required: str | None,
) -> None:
    response = answered(402) if required is None else answered(402, payment_required=required)
    assert rest_payment_outcome(request(**SIGNED), response) == "refused: (other)"


def test_a_verify_that_raised_is_named_so_whatever_the_sdk_said() -> None:
    said = quoted_with("All connection attempts failed")
    assert rest_payment_outcome(request(**SIGNED), said, ["verify_error"]) == (
        "refused: verify_error"
    )
    # A settle that raised changes nothing before a settlement.
    assert rest_payment_outcome(request(**SIGNED), said, ["settle_error"]) == "refused: (other)"


@pytest.mark.parametrize(
    ("receipt", "failed", "outcome"),
    [
        ({"success": True, "transaction": "0x" + "ef" * 32}, [], "settled"),
        (
            {"success": False, "errorReason": "insufficient_funds"},
            [],
            "settle failed: insufficient_funds",
        ),
        (
            {"success": False, "errorReason": "settlement_pending"},
            [],
            "settle failed: settlement_pending",
        ),
        (
            {"success": False, "errorReason": "boom: All connection attempts failed"},
            [],
            "settle failed: (other)",
        ),
        ({"success": False}, [], "settle failed: (other)"),
        (
            {"success": "true", "errorReason": "unexpected_settle_error"},
            [],
            "settle failed: unexpected_settle_error",
        ),
        (
            {"success": False, "errorReason": "All connection attempts failed"},
            ["settle_error"],
            "settle failed: settle_error",
        ),
    ],
)
def test_a_settlement_is_counted_from_its_receipt(
    receipt: dict[str, Any], failed: list[str], outcome: str
) -> None:
    response = answered(402, payment_response=b64(receipt))
    assert rest_payment_outcome(request(**SIGNED), response, failed) == outcome


def test_a_receipt_that_is_no_answer_is_not_read() -> None:
    response = answered(404, payment_response="not base64 at all!")
    assert rest_payment_outcome(request(**SIGNED), response) == "not charged: http_404"


@pytest.mark.parametrize("status", [400, 404, 413, 499, 500, 502, 503])
def test_a_paying_request_answered_with_an_error_is_not_charged(status: int) -> None:
    assert rest_payment_outcome(request(**SIGNED), answered(status)) == (
        f"not charged: http_{status}"
    )


def test_nothing_is_counted_without_a_report_and_no_outcome_is_asked_for() -> None:
    def never() -> str:
        raise AssertionError("asked for an outcome with nowhere to count it")

    payments_module._count_payment(None, request(), never)


def test_an_outcome_of_none_is_not_counted() -> None:
    demand = DemandSignals()
    payments_module._count_payment(demand, request(), lambda: None)
    payments_module._count_payment(demand, request(), lambda: "settled")
    assert demand.snapshot()["payments"] == {PAID: {"settled": 1}}


def test_a_failure_noted_outside_a_paid_request_goes_nowhere() -> None:
    assert payments_module._FAILED.get() is None
    payments_module._note_failure("verify_error")  # MCP's verify: no REST request is noting
    assert payments_module._FAILED.get() is None


def test_a_failure_noted_during_a_paid_request_is_kept_for_it() -> None:
    noted: list[str] = []
    token = payments_module._FAILED.set(noted)
    try:
        payments_module._note_failure("verify_error")
    finally:
        payments_module._FAILED.reset(token)
    assert noted == ["verify_error"]
