"""What became of each paid call reaches the owner's demand report, and changes nothing else.

Incident (2026-12-11): the robot wallets that had paid for a week stopped, and nothing could
say whether they had stopped calling or their payments were refused. A refused payment was a
402 like any quote, in the access log and everywhere else, and an MCP refusal was "/mcp 200".

Each request to a paid route or tool now adds one count: quoted, refused and why, not charged
and why, settlement failed and why, settled, unavailable, interrupted. A reason is a code
('insufficient_funds'), never the payment, the payer, an address, a transaction or the amount.
Counting must never change an answer, a refusal or a settlement.

Every payment here goes to the fake facilitator, from a test wallet funded nowhere.
"""

from __future__ import annotations

import base64
import copy
import json
import logging
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import eth_account
import pytest
from x402 import SettleResponse, VerifyResponse, parse_payment_required

import aimart_testkit as kit
from aimart_parquet import payments as payments_module
from aimart_parquet.demand import DemandSignals
from aimart_parquet.payments import Payments

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from pathlib import Path

    from mcp_types import CallToolResult

    from aimart_parquet.config import Settings

pytestmark = pytest.mark.anyio

TOKEN = "synthetic-admin-token-0123456789abcdef"
CSV = b"region,units\nNorth,10\nSouth,5\n"
CONVERT = {"content_base64": kit.b64(CSV), "filename": "sales.csv"}
ARTIFACT = "Zz" * 12  # well-formed, never issued
REST = "rest:POST /v1/convert"
MCP = "mcp:convert_to_parquet"
DOWN = "All connection attempts failed"  # what httpx says when a facilitator is unreachable


@pytest.fixture
def kept(make_settings: Callable[..., Settings], tmp_path: Path) -> Settings:
    """Settings as on Modal: the report kept in the artifact directory's ``.demand``."""
    return make_settings(admin_token=TOKEN, demand_state_dir=tmp_path / "artifacts" / ".demand")


@pytest.fixture
async def h(kept: Settings, facilitator: kit.FakeFacilitator) -> AsyncIterator[kit.AppHarness]:
    async with kit.running_app(kept, facilitator=facilitator) as harness:
        yield harness


async def counted(h: kit.AppHarness) -> dict[str, dict[str, int]]:
    r = await h.http.get("/v1/demand", headers={"authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200, r.text
    got: dict[str, dict[str, int]] = r.json()["payments"]
    return got


def payment_lines(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.name == "aimart.demand" and getattr(r, "kind", None) == "payment"
    ]


async def signed(
    h: kit.AppHarness, path: str = "/v1/convert", body: dict[str, Any] = CONVERT, **change: Any
) -> str:
    """A PAYMENT-SIGNATURE for ``path``'s quote (which counts as a quote), from the test wallet;
    ``change`` alters the requirement it says it accepted, so that it matches none."""
    quote = await h.http.post(path, json=body)
    assert quote.status_code == 402, quote.text
    required = parse_payment_required(base64.b64decode(quote.headers["payment-required"]))
    payload = await kit.paying_client().create_payment_payload(required)
    sent = payload.model_dump(by_alias=True, exclude_none=True)
    sent["accepted"].update(change)
    return base64.b64encode(json.dumps(sent).encode()).decode()


async def paid_tool(
    h: kit.AppHarness,
    tool: str,
    args: dict[str, Any],
    before_paying: Callable[[], None] = lambda: None,
    **change: Any,
) -> CallToolResult:
    """A tool call quoted, then paid by the test wallet (``change`` as in ``signed``)."""
    async with kit.mcp_over_http(h.app) as client:
        unpaid = await client.call_tool(tool, args)
        assert unpaid.structured_content is not None
        meta = await kit.mcp_payment_meta(kit.paying_client(), unpaid.structured_content)
        meta["x402/payment"]["accepted"].update(change)
        before_paying()
        return await client.call_tool(tool, args, meta=meta)


def scripted(facilitator: kit.FakeFacilitator, **script: Any) -> Callable[[], None]:
    def apply() -> None:
        for name, value in script.items():
            setattr(facilitator, name, value)

    return apply


# ------------------------------------------------------------------------------ quoted, settled
async def test_a_quote_is_counted_but_not_logged(
    h: kit.AppHarness, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        r = await h.http.post("/v1/convert", json=CONVERT)
        async with kit.mcp_over_http(h.app) as client:
            tool = await client.call_tool("convert_to_parquet", CONVERT)
    assert r.status_code == 402
    assert tool.is_error
    assert await counted(h) == {MCP: {"quoted": 1}, REST: {"quoted": 1}}
    assert payment_lines(caplog) == []  # most of the traffic, and each REST one is logged


async def test_a_settled_payment_is_counted_with_its_quote_and_logged(
    h: kit.AppHarness, facilitator: kit.FakeFacilitator, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        r = await h.paying.post("/v1/convert", json=CONVERT)
        tool = await paid_tool(h, "convert_to_parquet", CONVERT)
    assert r.status_code == 200, r.text
    assert not tool.is_error
    assert len(facilitator.settled) == 2
    assert await counted(h) == {
        MCP: {"quoted": 1, "settled": 1},
        REST: {"quoted": 1, "settled": 1},
    }
    assert [(r.surface, r.outcome) for r in payment_lines(caplog)] == [  # type: ignore[attr-defined]
        (REST, "settled"),
        (MCP, "settled"),
    ]


# ------------------------------------------------------------------------------ refused, failed
OUTCOMES: dict[str, tuple[dict[str, Any], dict[str, Any], str]] = {
    # case: (the facilitator's script, a change to the payment, what is counted)
    "insufficient funds": ({"valid": False}, {}, "refused: insufficient_funds"),
    "verify raised": ({"verify_error": RuntimeError(DOWN)}, {}, "refused: verify_error"),
    "no matching requirement": ({}, {"amount": "1"}, "refused: no_matching_requirement"),
    "settle refused": ({"settle_ok": False}, {}, "settle failed: insufficient_funds"),
    "settle raised": ({"settle_error": RuntimeError(DOWN)}, {}, "settle failed: settle_error"),
}


@pytest.mark.parametrize("case", OUTCOMES)
async def test_a_paid_rest_call_is_counted_with_what_became_of_it(
    case: str, h: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    script, change, outcome = OUTCOMES[case]
    header = await signed(h, **change)
    scripted(facilitator, **script)()
    r = await h.http.post("/v1/convert", json=CONVERT, headers={"payment-signature": header})
    assert r.status_code == 402, r.text
    assert await counted(h) == {REST: {"quoted": 1, outcome: 1}}


@pytest.mark.parametrize("case", OUTCOMES)
async def test_a_paid_tool_call_is_counted_with_what_became_of_it(
    case: str, h: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    script, change, outcome = OUTCOMES[case]
    result = await paid_tool(
        h, "convert_to_parquet", CONVERT, scripted(facilitator, **script), **change
    )
    assert result.is_error
    assert await counted(h) == {MCP: {"quoted": 1, outcome: 1}}


@pytest.mark.parametrize(
    ("headers", "outcome"),
    [
        ({"payment-signature": "not a payment"}, "refused: unreadable_payment"),
        ({"x-payment": kit.b64(b'{"x402Version": 1}')}, "refused: x402_v1_header"),
    ],
    ids=["unreadable", "v1-header"],
)
async def test_a_payment_the_sdk_cannot_read_is_counted_as_refused(
    headers: dict[str, str], outcome: str, h: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    r = await h.http.post("/v1/convert", json=CONVERT, headers=headers)
    assert r.status_code == 402
    assert facilitator.verified == []
    assert await counted(h) == {REST: {outcome: 1}}


@pytest.mark.parametrize(
    ("raw", "outcome"),
    [
        ({"x402Version": 2, "junk": True}, "refused: unreadable_payment"),
        (
            {"x402Version": 1, "scheme": "exact", "network": "base-sepolia", "payload": {}},
            "refused: x402_v1",
        ),
    ],
    ids=["unreadable", "v1"],
)
async def test_a_tool_payment_the_gate_cannot_read_is_counted_as_refused(
    raw: dict[str, Any], outcome: str, h: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    async with kit.mcp_over_http(h.app) as client:
        result = await client.call_tool("convert_to_parquet", CONVERT, meta={"x402/payment": raw})
    assert result.is_error
    assert facilitator.verified == []
    assert await counted(h) == {MCP: {outcome: 1}}


# ------------------------------------------------------------------------------ not charged
async def test_a_paid_call_that_fails_is_counted_as_not_charged(
    h: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    missing = {"artifact_id": ARTIFACT}
    r = await h.paying.post("/v1/inspect", json=missing)
    tool = await paid_tool(h, "inspect_parquet", missing)
    assert r.status_code == 404, r.text
    assert tool.is_error
    assert tool.structured_content is not None
    assert tool.structured_content["error"]["code"] == "artifact_not_found"
    assert len(facilitator.verified) == 2
    assert facilitator.settled == []
    assert await counted(h) == {
        "mcp:inspect_parquet": {"not charged: artifact_not_found": 1, "quoted": 1},
        "rest:POST /v1/inspect": {"not charged: http_404": 1, "quoted": 1},
    }


async def test_a_paid_call_with_invalid_arguments_is_counted_as_not_charged(
    h: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    good = {"artifact_id": ARTIFACT}
    header = await signed(h, "/v1/inspect", good)
    bad = good | {"bogus": 1}
    r = await h.http.post("/v1/inspect", json=bad, headers={"payment-signature": header})
    unpaid_rest = await h.http.post("/v1/inspect", json=bad)
    async with kit.mcp_over_http(h.app) as client:
        unpaid = await client.call_tool("inspect_parquet", {"artifact_id": "x" * 65})
        paying = await client.call_tool(
            "inspect_parquet", {"artifact_id": "x" * 65}, meta={"x402/payment": {}}
        )
    assert r.status_code == 400
    assert unpaid_rest.status_code == 400
    assert unpaid.is_error
    assert paying.is_error
    assert facilitator.verified == []
    # The unpaid ones were refused before any quote: they are the demand report's other counters'.
    assert await counted(h) == {
        "mcp:inspect_parquet": {"not charged: invalid_request": 1},
        "rest:POST /v1/inspect": {"not charged: invalid_request": 1, "quoted": 1},
    }


# ------------------------------------------------------------------------------ unavailable
async def test_a_call_no_facilitator_can_quote_is_counted_as_unavailable(kept: Settings) -> None:
    dead = kit.FakeFacilitator(supported_error=RuntimeError(DOWN))
    async with kit.running_app(kept, facilitator=dead) as h:
        r = await h.http.post("/v1/convert", json=CONVERT)
        async with kit.mcp_over_http(h.app) as client:
            tool = await client.call_tool("convert_to_parquet", CONVERT)
        assert r.status_code == 503
        assert tool.is_error
        assert await counted(h) == {MCP: {"unavailable": 1}, REST: {"unavailable": 1}}


# ------------------------------------------------------------------------------ interrupted
class _Gone(BaseException):
    """Stands for a cancellation (the client went away): no ``Exception``, so nothing on the
    way handles it. A crash in the work is the service's typed 500 instead: not charged."""


@dataclass
class _GoneWhileSettling(kit.FakeFacilitator):
    async def settle(self, payload: Any, requirements: Any) -> SettleResponse:
        self.settled.append((payload, requirements))
        raise _Gone


async def test_a_paid_call_cut_short_is_counted_as_interrupted(kept: Settings) -> None:
    gone = _GoneWhileSettling()
    async with kit.running_app(kept, facilitator=gone) as h:
        with pytest.raises((_Gone, BaseExceptionGroup)):
            await h.paying.post("/v1/convert", json=CONVERT)
        with pytest.raises((_Gone, BaseExceptionGroup)):
            await paid_tool(h, "convert_to_parquet", CONVERT)
        assert len(gone.settled) == 2
        assert await counted(h) == {
            MCP: {"interrupted": 1, "quoted": 1},
            REST: {"interrupted": 1, "quoted": 1},
        }


# ------------------------------------------------------------------------------ uploads, crashes
async def test_a_paying_upload_the_form_check_refuses_is_counted_as_not_charged(
    h: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    # The form check runs before the payment middleware: the JSON routes' refusal was counted,
    # the upload's was not (review 2026-12-12).
    form = {"options": '{"bogus": 1}'}
    files = {"file": ("sales.csv", CSV, "text/csv")}
    unpaid = await h.http.post("/v1/convert/upload", files=files, data=form)
    paying = await h.http.post(
        "/v1/convert/upload", files=files, data=form, headers={"payment-signature": "synthetic"}
    )
    assert unpaid.status_code == 400, unpaid.text
    assert paying.status_code == 400, paying.text
    assert facilitator.verified == []
    assert await counted(h) == {"rest:POST /v1/convert/upload": {"not charged: invalid_request": 1}}


async def test_a_v1_payment_sent_as_v2_is_counted_as_refused(
    h: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    v1 = {"x402Version": 1, "scheme": "exact", "network": "base-sepolia", "payload": {}}
    sent = kit.b64(json.dumps(v1).encode())
    r = await h.http.post("/v1/convert", json=CONVERT, headers={"payment-signature": sent})
    assert r.status_code == 500  # the SDK's own, before any verify: not what MCP answers
    assert facilitator.verified == []
    assert await counted(h) == {REST: {"refused: x402_v1": 1}}


async def test_a_paid_call_that_crashes_is_counted_as_not_charged(
    h: kit.AppHarness, facilitator: kit.FakeFacilitator, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def crashed(*_: Any, **__: Any) -> Any:
        raise RuntimeError("synthetic crash")

    monkeypatch.setattr(h.app.state.service, "convert", crashed)
    r = await h.paying.post("/v1/convert", json=CONVERT)
    assert r.status_code == 500, r.text
    assert len(facilitator.verified) == 1
    assert facilitator.settled == []  # raised before any settlement: counted so, not cut short
    assert await counted(h) == {REST: {"not charged: internal_error": 1, "quoted": 1}}


async def test_a_tool_call_that_crashes_past_the_tool_is_counted_as_not_charged(
    settings: Settings,
) -> None:
    fake = kit.FakeFacilitator()
    payments = Payments(settings, [fake])
    demand = DemandSignals()
    gate = payments.mcp_extension(demand=demand)
    op = payments.tool_operation("convert_to_parquet")
    assert op is not None
    reqs, resource = await payments.mcp_requirements(op)
    pr = await payments.server.create_payment_required_response(reqs, resource, error="x")
    meta = await kit.mcp_payment_meta(
        kit.paying_client(), pr.model_dump(by_alias=True, exclude_none=True)
    )

    async def tool(_: Any) -> Any:
        raise RuntimeError("synthetic crash")

    params = SimpleNamespace(name="convert_to_parquet", arguments={}, meta=meta)
    with pytest.raises(RuntimeError, match="synthetic crash"):
        await gate.intercept_tool_call(params, None, tool)
    assert fake.settled == []
    assert demand.snapshot()["payments"] == {MCP: {"not charged: internal_error": 1}}


# ------------------------------------------------------------------------------ one server
@dataclass
class _SwappedWhileVerifying(kit.FakeFacilitator):
    """A re-initialization (an unpaid request's retry round) replaces ``payments.server``
    while this facilitator verifies."""

    swap: Callable[[], None] = lambda: None

    async def verify(self, payload: Any, requirements: Any) -> VerifyResponse:
        self.swap()
        return await super().verify(payload, requirements)


async def test_a_tool_payment_is_settled_by_the_server_that_verified_it(kept: Settings) -> None:
    # The gate's refactor read ``payments.server`` again after the verify, so the settlement
    # could go to a facilitator that never verified the payment (review 2026-12-12).
    verifier = _SwappedWhileVerifying()
    elsewhere: list[Any] = []
    async with kit.running_app(kept, facilitator=verifier) as h:
        assert h.payments is not None
        payments = h.payments

        def swap() -> None:
            other = copy.copy(payments.server)

            async def settle_payment(*args: Any, **_: Any) -> Any:
                elsewhere.append(args)
                raise AssertionError("settled by a server that did not verify it")

            other.settle_payment = settle_payment  # type: ignore[method-assign]
            payments.server = other

        verifier.swap = swap
        result = await paid_tool(h, "convert_to_parquet", CONVERT)
        assert not result.is_error, result.structured_content
        assert elsewhere == []
        assert len(verifier.settled) == 1
        assert await counted(h) == {MCP: {"quoted": 1, "settled": 1}}


# ------------------------------------------------------------------------------ privacy
async def test_no_payment_detail_is_ever_recorded(
    h: kit.AppHarness, facilitator: kit.FakeFacilitator, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        await h.paying.post("/v1/convert", json=CONVERT)
        await paid_tool(h, "convert_to_parquet", CONVERT)
        facilitator.settle_ok = False
        await h.paying.post("/v1/convert", json=CONVERT)
        facilitator.valid = False
        await paid_tool(h, "convert_to_parquet", CONVERT)
    report = json.dumps(await counted(h))
    lines = "\n".join(json.dumps(r.__dict__, default=str) for r in payment_lines(caplog))
    payer = eth_account.Account.from_key(kit.PAYER_KEY).address
    amount = str(facilitator.verified[0][1].amount)
    for detail in (payer, kit.PAYER, kit.PAY_TO_EVM, kit.TX_HASH, amount, "0x"):
        assert detail.lower() not in report.lower(), detail
        assert detail.lower() not in lines.lower(), detail


BASE58 = "DRpbCBMxVnDK7maPM5tGv6MvB3v1sRMC86PZ8okm21hy"  # shaped like a Solana key: synthetic


@dataclass
class _Wordy(kit.FakeFacilitator):
    """Refuses, and fails to settle, in words that quote the payment."""

    reason: str = ""

    async def verify(self, payload: Any, requirements: Any) -> VerifyResponse:
        self.verified.append((payload, requirements))
        if self.valid:
            return VerifyResponse(is_valid=True, payer=kit.PAYER)
        return VerifyResponse(is_valid=False, invalid_reason=self.reason)

    async def settle(self, payload: Any, requirements: Any) -> SettleResponse:
        self.settled.append((payload, requirements))
        return SettleResponse(
            success=False, error_reason=self.reason, transaction="", network=requirements.network
        )


@pytest.mark.parametrize(
    "reason",
    [
        f"insufficient_funds_{kit.PAYER}",
        f"insufficient_funds_{BASE58}",
        "amount_19999_exceeds_balance_1234",
        f"nonce_{'cd' * 16}_already_used",
        f"payer_{kit.PAYER[2:12]}_{kit.PAYER[12:22]}",  # an address split into words
    ],
    ids=["address", "base58", "amounts", "hex", "split-address"],
)
async def test_a_reason_that_quotes_the_payment_is_recorded_as_other(
    reason: str, kept: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    wordy = _Wordy(reason=reason)
    async with kit.running_app(kept, facilitator=wordy) as h:
        with caplog.at_level(logging.INFO, logger="aimart.demand"):
            wordy.valid = False
            await h.paying.post("/v1/convert", json=CONVERT)
            await paid_tool(h, "convert_to_parquet", CONVERT)
            wordy.valid = True
            await h.paying.post("/v1/convert", json=CONVERT)  # verified, then not settled
        report = await counted(h)
    assert report == {
        MCP: {"quoted": 1, "refused: (other)": 1},
        REST: {"quoted": 2, "refused: (other)": 1, "settle failed: (other)": 1},
    }
    lines = "\n".join(json.dumps(r.__dict__, default=str) for r in payment_lines(caplog))
    for detail in (kit.PAYER[2:], BASE58, "19999", "1234", "cd" * 16, kit.PAYER[2:12]):
        assert detail.lower() not in json.dumps(report).lower(), detail
        assert detail.lower() not in lines.lower(), detail


# ------------------------------------------------------------------------------ never in the way
class _BrokenLock:
    def __enter__(self) -> None:
        raise RuntimeError("synthetic")

    def __exit__(self, *_: object) -> None:  # pragma: no cover - never entered
        return None


async def test_a_failure_to_count_changes_no_answer(
    h: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    h.app.state.service.demand._lock = _BrokenLock()  # every recorder now fails
    r = await h.paying.post("/v1/convert", json=CONVERT)
    tool = await paid_tool(h, "convert_to_parquet", CONVERT)
    facilitator.valid = False
    refused = await h.paying.post("/v1/convert", json=CONVERT)
    assert r.status_code == 200, r.text
    assert not tool.is_error
    assert len(facilitator.settled) == 2
    assert refused.status_code == 402
    assert kit.payment_required(refused)["error"] == "insufficient_funds"


async def test_a_failure_to_classify_changes_no_answer_and_is_logged_by_its_type(
    h: kit.AppHarness,
    facilitator: kit.FakeFacilitator,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(*_: Any) -> str:
        raise KeyError("synthetic detail")

    monkeypatch.setattr(payments_module, "rest_payment_outcome", broken)
    with caplog.at_level(logging.WARNING, logger="aimart.payments"):
        r = await h.paying.post("/v1/convert", json=CONVERT)  # its quote, then its payment
    assert r.status_code == 200, r.text
    assert len(facilitator.settled) == 1
    assert await counted(h) == {}
    lines = [x for x in caplog.records if x.getMessage() == "payment outcome not counted"]
    assert [x.error for x in lines] == ["KeyError", "KeyError"]  # type: ignore[attr-defined]
    assert "synthetic detail" not in json.dumps([x.__dict__ for x in lines], default=str)
