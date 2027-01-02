"""Buying prepaid credit, on the wire (``credit/``): what the agent and the person are shown,
what a payment does, and that nothing about it shows where it is not sold.

Moove is ``kit.FakeMoove``: its documentation's API behind the service's own client.
"""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any

import anyio
import httpx
import pytest

import aimart_testkit as kit
from aimart_parquet.api.middleware import SMALL_BODY_LIMIT
from aimart_parquet.credit import SETTINGS, credit_enabled, why_off
from aimart_parquet.credit.keys import key_hash, new_key
from aimart_parquet.credit.ledger import UNPAID_KEPT_S
from aimart_parquet.credit.service import (
    LINK_OPEN_S,
    LINKS_IN_ALL,
    LINKS_PER_CALLER,
    LINKS_PER_KEY,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from pathlib import Path

    from aimart_parquet.config import Settings

pytestmark = pytest.mark.anyio
HOOK = "/v1/credit/moove"


class Shop:
    """The app selling credit, and the person's side of a purchase."""

    def __init__(self, harness: kit.AppHarness, moove: kit.FakeMoove, clock: list[float]) -> None:
        self.http = harness.http
        self.app = harness.app
        self.moove = moove
        self.clock = clock
        self.credit = harness.app.state.credit

    async def buy(self, dollars: int = 5, key: str | None = None) -> dict[str, Any]:
        response = await self.http.post(
            "/v1/credit", json={"amount_usd": dollars}, headers=bearer(key)
        )
        assert response.status_code == 200, response.text
        offer: dict[str, Any] = response.json()
        return offer

    async def tell(self, body: bytes, **signing: Any) -> httpx.Response:
        """Moove sends a webhook."""
        return await self.http.post(HOOK, content=body, headers=self.moove.signed(body, **signing))

    async def left(self, key: str) -> str:
        said = await self.http.get("/v1/credit", headers=bearer(key))
        assert said.status_code == 200, said.text
        return str(said.json()["credit_left"])

    async def page(self, offer: dict[str, Any]) -> httpx.Response:
        return await self.http.get(offer["payment_page"].partition("#")[0])


def bearer(key: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"} if key else {}


def order_of(offer: dict[str, Any]) -> str:
    return str(offer["payment_page"]).partition("#")[0].rpartition("/")[2]


@pytest.fixture
async def shop(
    make_settings: Callable[..., Settings], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Shop]:
    settings = make_settings(**kit.credit_settings(tmp_path))
    clock = [1_800_000_000.0]
    moove = kit.FakeMoove(now=lambda: clock[0])
    async with kit.running_app(
        settings, facilitator=kit.FakeFacilitator(networks=(kit.BASE_MAINNET,)), moove=moove
    ) as harness:
        monkeypatch.setattr(harness.app.state.credit, "_clock", lambda: clock[0])
        yield Shop(harness, moove, clock)


# ------------------------------------------------------------------------ from order to credit
async def test_an_agent_orders_a_person_pays_and_the_credit_is_there(shop: Shop) -> None:
    async with kit.mcp_over_http(shop.app) as agent:
        offered = await agent.call_tool("buy_credit", {"amount_usd": 5})
        offer = offered.structured_content
        assert offer is not None
        assert offer["amount"] == "$5"
        key = offer["credit_key"]
        assert offer["payment_page"].endswith(f"#{key}")
        waiting = (await agent.call_tool("check_credit", {"credit_key": key})).structured_content
        assert waiting is not None
        assert waiting["credit_left"] == "$0"
        assert waiting["payment_page"] == offer["payment_page"]

        for body in shop.moove.pay():
            assert (await shop.tell(body)).status_code == 200
        ready = (await agent.call_tool("check_credit", {"credit_key": key})).structured_content
        assert ready is not None
        assert ready["credit_left"] == "$5"
        assert "payment_page" not in ready
        assert ready["message"].startswith("Ready")
    (link,) = shop.moove.links
    assert (link["toAmount"], link["maxUsage"]) == ("5", 1)
    assert link["expirationDate"] == "2027-01-16T08:00:00Z"  # a day after 1,800,000,000


@pytest.mark.parametrize("order", [(0, 1), (1, 0), (0, 0, 1, 1), (1, 1, 0, 0), (0, 1, 0, 1)])
async def test_one_payment_is_credited_once_however_it_is_told(
    shop: Shop, order: tuple[int, ...]
) -> None:
    key = (await shop.buy())["credit_key"]
    told = shop.moove.pay()
    for which in order:
        assert (await shop.tell(told[which])).status_code == 200
        await shop.credit.tick()
    assert await shop.left(key) == "$5"


async def test_a_payment_whose_webhooks_never_came_is_found_by_the_timer(shop: Shop) -> None:
    key = (await shop.buy())["credit_key"]
    await shop.credit.tick()
    assert await shop.left(key) == "$0"
    late = shop.moove.pay()
    await shop.credit.tick()
    assert await shop.left(key) == "$5"
    for body in late:
        await shop.tell(body)
    assert await shop.left(key) == "$5"
    asked = len(shop.moove.requests)
    await shop.credit.tick()
    assert len(shop.moove.requests) == asked, "nothing is unpaid: Moove is not asked again"


async def test_the_timer_runs_by_itself_and_outlives_a_bad_round(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from aimart_parquet.credit import service

    monkeypatch.setattr(service, "CHECK_S", 0.01)
    key = (await shop.buy())["credit_key"]
    shop.moove.error = httpx.ConnectError("no route")
    async with anyio.create_task_group() as tg:
        tg.start_soon(shop.credit.run)
        with anyio.fail_after(10):
            while "could not be looked up" not in caplog.text:  # noqa: ASYNC110 - its own loop
                await anyio.sleep(0.01)
            shop.moove.error = None
            shop.moove.pay()
            while await shop.left(key) != "$5":  # noqa: ASYNC110
                await anyio.sleep(0.01)
        tg.cancel_scope.cancel()


async def test_the_app_starts_the_timer(
    make_settings: Callable[..., Settings], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aimart_parquet.credit import service

    monkeypatch.setattr(service, "CHECK_S", 0.01)
    moove = kit.FakeMoove()
    settings = make_settings(**kit.credit_settings(tmp_path))
    facilitator = kit.FakeFacilitator(networks=(kit.BASE_MAINNET,))
    async with kit.running_app(settings, facilitator=facilitator, moove=moove) as h:
        key = (await h.http.post("/v1/credit", json={"amount_usd": 1})).json()["credit_key"]
        moove.pay()
        with anyio.fail_after(10):
            while True:
                said = await h.http.get("/v1/credit", headers=bearer(key))
                if said.json()["credit_left"] == "$1":
                    break
                await anyio.sleep(0.01)


async def test_a_payment_is_found_however_long_moove_was_out_of_reach(shop: Shop) -> None:
    """Paid in time, its webhooks lost, and no answer from Moove until days after the order
    would have been forgotten: it is not, until Moove has answered for it."""
    key = (await shop.buy())["credit_key"]
    shop.moove.pay()
    shop.moove.status = 500
    for _ in range(2):
        shop.clock[0] += LINK_OPEN_S + UNPAID_KEPT_S
        await shop.credit.tick()
    assert await shop.left(key) == "$0"
    shop.moove.status = 200
    await shop.credit.tick()
    assert await shop.left(key) == "$5"


async def test_an_order_nobody_paid_is_forgotten_two_days_after_its_link_closed(
    shop: Shop,
) -> None:
    offer = await shop.buy()
    shop.clock[0] += LINK_OPEN_S + UNPAID_KEPT_S - 1
    await shop.credit.tick()
    assert (await shop.page(offer)).status_code == 200
    shop.clock[0] += 1
    await shop.credit.tick()
    missing = await shop.page(offer)
    assert missing.status_code == 404
    # Whoever did pay it, late, is told what to do.
    assert "If you did pay, write to" in missing.text
    assert f"mailto:{kit.SELLER_CONTACT}" in missing.text
    assert (await shop.http.get("/v1/credit", headers=bearer(offer["credit_key"]))).is_error


@pytest.mark.parametrize(
    "said",
    [
        {"receivedAmount": "5.0000001"},
        {"receivedAmount": None},
        {"receivedAmount": "0"},
        {"token": None},
    ],
    ids=str,
)
async def test_a_paid_link_that_cannot_be_read_is_for_a_person_to_look_at(
    shop: Shop, said: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    offer = await shop.buy()
    shop.moove.pay()
    shop.moove.links[-1].update(said)
    await shop.credit.tick()
    assert "an amount that could not be read" in caplog.text
    shop.clock[0] += 30 * 86_400
    await shop.credit.tick()
    page = (await shop.page(offer)).text
    assert "needs a person to look at it" in page, "and it is never forgotten"
    status = (await shop.http.get("/v1/credit", headers=bearer(offer["credit_key"]))).json()
    assert status["credit_left"] == "$0"
    assert "added by hand" in status["message"]
    assert status["payment_page"] == offer["payment_page"]


async def test_a_later_message_that_can_be_read_puts_it_right(shop: Shop) -> None:
    offer = await shop.buy()
    told = shop.moove.pay()
    shop.moove.links[-1]["receivedAmount"] = None  # not there yet, as the timer looks
    await shop.credit.tick()
    assert "needs a person" in (await shop.page(offer)).text
    await shop.tell(told[0])
    assert "Paid: $5 of credit added" in (await shop.page(offer)).text
    assert await shop.left(offer["credit_key"]) == "$5"


async def test_an_amount_that_shows_a_moment_late_is_still_credited(shop: Shop) -> None:
    """Its webhooks were lost, and the timer looked just before Moove had the amount."""
    offer = await shop.buy()
    shop.moove.pay()
    shop.moove.links[-1]["receivedAmount"] = None
    await shop.credit.tick()
    assert "needs a person" in (await shop.page(offer)).text
    shop.moove.links[-1]["receivedAmount"] = "5"
    await shop.credit.tick()
    assert "Paid: $5 of credit added" in (await shop.page(offer)).text
    assert await shop.left(offer["credit_key"]) == "$5"


async def test_a_payment_that_needs_a_person_is_logged_once_with_its_order(
    shop: Shop, caplog: pytest.LogCaptureFixture
) -> None:
    offers = [await shop.buy()]
    shop.moove.links[-1]["token"]["address"] = "0x" + "00" * 20
    for body in shop.moove.pay() * 2:
        await shop.tell(body)
    offers.append(await shop.buy())
    shop.moove.pay()
    shop.moove.links[-1]["receivedAmount"] = None
    for _ in range(3):  # the timer looks at it every minute, for three days
        await shop.credit.tick()
    said = [r for r in caplog.records if "needs a person" in r.getMessage()]
    assert [r.getMessage().partition(": ")[2] for r in said] == [
        "not in USDC on Base",
        "an amount that could not be read",
    ]
    # What the operator needs: the order to cancel, and the link to look up at Moove.
    assert [r.order for r in said] == [order_of(offer) for offer in offers]  # type: ignore[attr-defined]
    assert [r.link for r in said] == [link["id"] for link in shop.moove.links]  # type: ignore[attr-defined]


async def test_a_machine_that_sleeps_during_the_search_loses_no_payment(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = (await shop.buy())["credit_key"]
    paid = shop.credit._moove.paid

    async def and_sleeps(*args: Any) -> AsyncIterator[Any]:
        async for told in paid(*args):
            yield told
        shop.moove.pay()  # just after Moove answered that nobody had
        shop.clock[0] += LINK_OPEN_S + UNPAID_KEPT_S

    with monkeypatch.context() as asleep:
        asleep.setattr(shop.credit._moove, "paid", and_sleeps)
        await shop.credit.tick()
    await shop.credit.tick()
    assert await shop.left(key) == "$5"


async def test_what_arrived_is_credited_not_what_was_asked(shop: Shop) -> None:
    key = (await shop.buy(5))["credit_key"]
    for body in shop.moove.pay(amount="4.5"):
        await shop.tell(body)
    assert await shop.left(key) == "$4.50"


async def test_more_credit_goes_on_the_same_key(shop: Shop) -> None:
    offer = await shop.buy(5)
    for body in shop.moove.pay():
        await shop.tell(body)
    again = await shop.buy(2, key=offer["credit_key"])
    assert again["credit_key"] == offer["credit_key"]
    assert again["payment_page"] != offer["payment_page"]
    waiting = (await shop.http.get("/v1/credit", headers=bearer(offer["credit_key"]))).json()
    assert waiting["message"] == (
        "$5 can be spent now. The payment of $2 on payment_page has not arrived yet."
    )
    assert waiting["payment_page"] == again["payment_page"]
    for body in shop.moove.pay():
        await shop.tell(body)
    assert await shop.left(offer["credit_key"]) == "$7"


async def test_a_payment_to_add_by_hand_is_shown_before_one_still_awaited(shop: Shop) -> None:
    offer = await shop.buy(5)
    key = offer["credit_key"]
    shop.moove.links[-1]["token"]["address"] = "0x" + "00" * 20
    for body in shop.moove.pay():
        await shop.tell(body)
    await shop.buy(2, key=key)
    by_hand = (
        "A payment arrived that has to be added by hand: the person should write to the contact "
        "on payment_page."
    )
    said = (await shop.http.get("/v1/credit", headers=bearer(key))).json()
    assert said["message"] == f"{by_hand} The payment of $2 on another page has not arrived yet."
    assert said["payment_page"] == offer["payment_page"]
    for body in shop.moove.pay():
        await shop.tell(body)
    said = (await shop.http.get("/v1/credit", headers=bearer(key))).json()
    assert said["message"] == f"$2 can be spent now. {by_hand}"
    assert said["payment_page"] == offer["payment_page"]


@pytest.mark.parametrize("webhooks", [True, False])
@pytest.mark.parametrize("amount", ["5000", "0.001234567890123456"])
async def test_a_payment_in_another_token_is_for_a_person_to_look_at(
    shop: Shop, amount: str, webhooks: bool, caplog: pytest.LogCaptureFixture
) -> None:
    offer = await shop.buy()
    shop.moove.links[-1]["token"]["address"] = "0x" + "00" * 20  # the owner's wallet changed
    with caplog.at_level(logging.ERROR):
        told = shop.moove.pay(amount=amount)
        for body in told if webhooks else ():
            await shop.tell(body)
        await shop.credit.tick()
    assert "not in USDC on Base" in caplog.text
    assert await shop.left(offer["credit_key"]) == "$0"
    page = (await shop.page(offer)).text
    assert "needs a person to look at it" in page
    assert kit.SELLER_CONTACT in page


async def test_a_payment_through_another_of_the_owner_s_links_is_not_an_order_s(
    shop: Shop, caplog: pytest.LogCaptureFixture
) -> None:
    key = (await shop.buy())["credit_key"]
    body = shop.moove.pay()[1]
    other = json.loads(body)
    other["data"]["paymentLinkId"] = "made-by-hand"
    assert (await shop.tell(json.dumps(other).encode())).status_code == 200
    assert await shop.left(key) == "$0"
    # Or an order's, paid after it was forgotten: its person will write, so it has to be there.
    (said,) = [r for r in caplog.records if "no order's" in r.getMessage()]
    assert said.levelno == logging.WARNING
    assert said.link == "made-by-hand"  # type: ignore[attr-defined]


async def test_money_that_comes_for_a_cancelled_key_is_said_to_be_owed(
    shop: Shop, caplog: pytest.LogCaptureFixture
) -> None:
    order_id = order_of(await shop.buy())
    # Typed after ``credit cancel``: never a '-', which the command line takes for an option.
    assert re.fullmatch(r"[0-9a-f]{32}", order_id)
    shop.credit._ledger.cancel(order_id, int(shop.clock[0]))
    for body in shop.moove.pay():
        await shop.tell(body)
    (said,) = [r for r in caplog.records if "cancelled" in r.getMessage()]
    assert said.levelno == logging.ERROR
    assert "send it back" in said.getMessage()


# ------------------------------------------------------------------------ who may say it was paid
async def test_only_moove_can_say_a_payment_arrived(shop: Shop) -> None:
    key = (await shop.buy())["credit_key"]
    body = shop.moove.pay()[1]
    good = shop.moove.signed(body)
    more = body.replace(b'"receivedAmount": "5"', b'"receivedAmount": "5000"')
    assert more != body
    now = int(shop.clock[0])
    attempts: list[tuple[bytes, dict[str, str]]] = [
        (body, {}),
        (more, good),
        (body, shop.moove.signed(body, secret="whsec" + "_guessed")),
        (body, shop.moove.signed(body, at=now - 301)),
        (body, shop.moove.signed(body, at=now + 301)),
        (body, {**good, "Moove-Timestamp": str(now + 1)}),
        (body, {k: v for k, v in good.items() if k != "Moove-Timestamp"}),
        (body, {k: v for k, v in good.items() if k != "Moove-Signature"}),
    ]
    for content, headers in attempts:
        refused = await shop.http.post(HOOK, content=content, headers=headers)
        assert refused.status_code == 400, headers
        assert refused.json()["error"]["code"] == "invalid_request"
    assert shop.credit._ledger.waiting_events() == []
    assert await shop.left(key) == "$0"
    assert (await shop.http.post(HOOK, content=body, headers=good)).status_code == 200
    assert await shop.left(key) == "$5"


async def test_a_webhook_is_kept_before_it_is_answered(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service stops between the answer and the work: the timer applies what was kept."""

    async def stopped() -> None:
        return None

    key = (await shop.buy())["credit_key"]
    with monkeypatch.context() as patched:
        patched.setattr(shop.credit, "work", stopped)
        assert (await shop.tell(shop.moove.pay()[0])).status_code == 200
    assert await shop.left(key) == "$0"
    shop.moove.error = httpx.ConnectError("no route")  # so only the webhook can say it
    await shop.credit.tick()
    assert await shop.left(key) == "$5"


async def test_a_webhook_that_cannot_be_read_does_not_stop_the_next(
    shop: Shop, caplog: pytest.LogCaptureFixture
) -> None:
    key = (await shop.buy())["credit_key"]
    odd = b'{"type":"payment_link.completed","data":{"paymentLinkId":"private words"}}'
    assert (await shop.tell(odd)).status_code == 200
    for body in shop.moove.pay():
        await shop.tell(body)
    assert await shop.left(key) == "$5"
    assert "could not be read" in caplog.text
    assert "private words" not in kit.logged_text(caplog.records)


async def test_a_webhook_cut_off_on_its_way_is_refused_not_a_crash(
    shop: Shop, caplog: pytest.LogCaptureFixture
) -> None:
    body = b'{"type":"payment_link.comp'
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": HOOK,
        "raw_path": HOOK.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"content-type", b"application/json"), (b"content-length", b"500")],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    said = iter([{"type": "http.request", "body": body, "more_body": True}])
    messages: list[Any] = []

    async def receive() -> Any:
        return next(said, {"type": "http.disconnect"})

    async def send(message: Any) -> None:
        messages.append(message)

    await shop.app(scope, receive, send)
    assert messages[0]["status"] == 400
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


# ------------------------------------------------------------------------ links nobody should pay
@pytest.mark.parametrize(
    "wrong",
    [
        {"toAmount": "50"},
        {"maxUsage": None},
        {"url": "https://moove.example/@ada/pay/1"},
        {"token": {"address": "0x" + "00" * 20, "chain": {"id": "8453"}}},
        {"token": {"address": kit.USDC_BASE_MAINNET, "chain": {"id": "1"}}},
    ],
    ids=str,
)
async def test_a_link_for_something_else_is_shown_to_nobody(
    shop: Shop, wrong: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """toAmount counts in the token of the owner's default wallet: "5" can mean five ETH."""
    shop.moove.changed = wrong
    refused = await shop.http.post("/v1/credit", json={"amount_usd": 5})
    assert refused.status_code == 503
    assert refused.json()["error"]["code"] == "credit_unavailable"
    assert "moove.xyz" not in refused.text
    assert shop.credit._ledger.unpaid(int(shop.clock[0])) == []
    assert "the link asks for something else" in kit.logged_text(caplog.records)


@pytest.mark.parametrize("trouble", [{"status": 500}, {"error": httpx.ReadTimeout("slow")}])
async def test_moove_being_down_is_said_plainly(shop: Shop, trouble: dict[str, Any]) -> None:
    for name, value in trouble.items():
        setattr(shop.moove, name, value)
    refused = await shop.http.post("/v1/credit", json={"amount_usd": 5})
    assert refused.status_code == 503
    assert refused.json()["error"]["message"] == "Moove did not open a payment link."
    assert kit.MOOVE_KEY not in refused.text


@pytest.mark.parametrize("amount", [0, -1, 6, 1.5, "five", None])
async def test_an_amount_out_of_range_opens_no_link(shop: Shop, amount: object) -> None:
    refused = await shop.http.post("/v1/credit", json={"amount_usd": amount})
    assert refused.status_code == 400, refused.text
    async with kit.mcp_over_http(shop.app) as agent:
        assert (await agent.call_tool("buy_credit", {"amount_usd": amount})).is_error
    assert shop.moove.requests == []


async def test_an_order_is_a_small_body(shop: Shop) -> None:
    order = b'{"amount_usd": 5}'
    for spaces, status in ((SMALL_BODY_LIMIT - len(order), 200), (SMALL_BODY_LIMIT, 413)):
        r = await shop.http.post(
            "/v1/credit",
            content=order + b" " * spaces,
            headers={"content-type": "application/json"},
        )
        assert r.status_code == status, r.text
    assert len(shop.moove.links) == 1


async def test_a_key_that_is_not_one_buys_and_shows_nothing(shop: Shop) -> None:
    for key in ("aic_" + "a" * 26, "aic_short"):
        for answer in (
            await shop.http.post("/v1/credit", json={"amount_usd": 1}, headers=bearer(key)),
            await shop.http.get("/v1/credit", headers=bearer(key)),
        ):
            assert answer.status_code == 403
            assert answer.json()["error"]["code"] == "credit_key_refused"
            # An agent may not know that its app sends one with every call.
            assert "Authorization header" in answer.json()["error"]["hint"]
    assert shop.moove.requests == []


async def test_who_asks_without_a_key_is_told_to_send_one(shop: Shop) -> None:
    said = await shop.http.get("/v1/credit")
    assert said.status_code == 403
    error = said.json()["error"]
    assert error["code"] == "credit_key_refused"
    assert error["message"] == "No credit key came with this call."
    assert "Authorization: Bearer <credit_key>" in error["hint"]
    async with kit.mcp_over_http(shop.app) as agent:
        told = await agent.call_tool("check_credit", {})
        assert told.is_error
        assert "No credit key came with this call." in str(told.content)
        # Buying needs none, and some agents send an empty text for what they leave out.
        bought = await agent.call_tool("buy_credit", {"amount_usd": 1, "credit_key": ""})
        assert not bought.is_error, bought.content


async def test_a_cancelled_key_shows_nothing_and_buys_nothing(shop: Shop) -> None:
    offer = await shop.buy()
    key = offer["credit_key"]
    for body in shop.moove.pay():
        await shop.tell(body)
    assert shop.credit._ledger.cancel(order_of(offer), int(shop.clock[0])) == 5_000_000
    shop.moove.requests.clear()
    for answer in (
        await shop.http.get("/v1/credit", headers=bearer(key)),
        await shop.http.post("/v1/credit", json={"amount_usd": 1}, headers=bearer(key)),
    ):
        assert answer.status_code == 403
        assert answer.json()["error"]["message"] == "This credit key was cancelled."
        assert "Authorization header" in answer.json()["error"]["hint"]
    assert shop.moove.requests == [], "no link is opened for it"


# ------------------------------------------------------------------------ limits
async def test_one_caller_opens_only_so_many_links_a_minute(shop: Shop) -> None:
    for _ in range(LINKS_PER_CALLER):
        await shop.buy(1)
    refused = await shop.http.post("/v1/credit", json={"amount_usd": 1})
    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "rate_limited"
    assert len(shop.moove.links) == LINKS_PER_CALLER
    shop.clock[0] += 60
    await shop.buy(1)


async def test_one_key_waits_for_only_so_many_payments(shop: Shop) -> None:
    """Every call with a key reads all its orders, so nobody can pile them up on one."""
    key = (await shop.buy(1))["credit_key"]
    for _ in range(LINKS_PER_KEY - 1):
        shop.clock[0] += 60
        await shop.buy(1, key=key)
    shop.clock[0] += 60
    refused = await shop.http.post("/v1/credit", json={"amount_usd": 1}, headers=bearer(key))
    assert refused.status_code == 429
    assert "a payment_page you already have" in refused.json()["error"]["hint"]
    assert len(shop.moove.links) == LINKS_PER_KEY
    for body in shop.moove.pay():  # one is paid: there is room for another
        await shop.tell(body)
    await shop.buy(1, key=key)


async def test_all_callers_together_stay_far_under_moove_s_limit(shop: Shop) -> None:
    from aimart_parquet.errors import TooManyRequests

    for n in range(LINKS_IN_ALL):
        await shop.credit.buy(1, key=None, caller=f"caller {n}")
    with pytest.raises(TooManyRequests):
        await shop.credit.buy(1, key=None, caller="one more")
    assert len(shop.moove.links) == LINKS_IN_ALL


async def test_callers_are_told_apart_by_address_not_by_what_they_claim(shop: Shop) -> None:
    for n in range(LINKS_PER_CALLER):
        response = await shop.http.post(
            "/v1/credit", json={"amount_usd": 1}, headers={"X-Forwarded-For": f"10.0.0.{n}"}
        )
        assert response.status_code == 200
    spoofed = await shop.http.post(
        "/v1/credit", json={"amount_usd": 1}, headers={"X-Forwarded-For": "10.0.0.99"}
    )
    assert spoofed.status_code == 429


# ------------------------------------------------------------------------ the page
async def test_the_person_reads_who_and_what_before_the_link(shop: Shop) -> None:
    offer = await shop.buy(5)
    page = await shop.page(offer)
    assert page.status_code == 200
    text = page.text
    link = shop.moove.links[-1]["url"]
    assert text.count(link) == 1
    before = text[: text.index(link)]
    for said in (
        "Buy $5 of AImart credit",
        kit.SELLER,
        f"mailto:{kit.SELLER_CONTACT}",
        "$0.02 each, up to 250 files",
        "$0.005 each, up to 1,000 questions",
        "Show the first rows of a table</td><td>$0.002 each, up to 2,500 times",
        "Describe a table</td><td>$0.002 each, up to 2,500 times",
        "Delivery",
        "Changing your mind",
        "Refunds",
        "A year from your latest payment",
        "16 January 2027, 08:00 UTC",  # when the link closes
    ):
        assert said in before, said
    after = text[text.index(link) :]
    assert "you pay in crypto from your own wallet" in after
    assert "network's fee comes on top" in after
    assert offer["credit_key"] not in text, "the key is only in the address, after the '#'"
    policy = page.headers["content-security-policy"]
    nonce = re.search(r"script-src 'nonce-([^']+)'", policy)
    assert nonce is not None
    assert f'<script nonce="{nonce[1]}">' in text
    assert "default-src 'none'" in policy
    assert page.headers["referrer-policy"] == "no-referrer"
    assert page.headers["cache-control"] == "no-store"
    assert "noindex" in page.headers["x-robots-tag"]
    assert (await shop.page(offer)).text != text, "a nonce is used once"


async def test_the_page_says_what_became_of_the_order(shop: Shop) -> None:
    paid, unpaid, cancelled = [await shop.buy(n) for n in (3, 4, 5)]
    link = shop.moove.links[0]["id"]
    for body in shop.moove.pay(link, amount="2.5"):
        await shop.tell(body)
    text = (await shop.page(paid)).text
    assert "Paid: $2.50 of credit added" in text
    assert "Your agent already has it." in text
    assert "moove.xyz" not in text, "it cannot be paid twice from here"
    assert "Until you pay" not in text
    assert "This link closes" not in text
    assert "Refunds" in text

    assert shop.credit._ledger.cancel(order_of(cancelled), int(shop.clock[0])) == 0
    text = (await shop.page(cancelled)).text
    assert "This credit was cancelled" in text
    assert "moove.xyz" not in text

    shop.clock[0] += 86_400
    text = (await shop.page(unpaid)).text
    assert "This payment link has closed" in text
    assert "No payment has arrived through it" in text, "which is all that is known"
    assert "moove.xyz" not in text
    status = await shop.http.get("/v1/credit", headers=bearer(unpaid["credit_key"]))
    assert status.json()["payment_page"] is None

    shop.credit._ledger.give("given", key_hash(new_key()), 2_000_000, int(shop.clock[0]))
    text = (await shop.http.get("/credit/given")).text
    assert "Free: $2 of credit added" in text
    assert "Give your agent the key below" in text, "no agent asked for it, so none has it"
    assert "already has it" not in text
    assert "Refunds" not in text, "nothing was paid"

    missing = await shop.http.get("/credit/no-such-order")
    assert missing.status_code == 404
    assert "There is no such order" in missing.text


async def test_what_is_free_is_free_on_the_page_and_with_a_key(
    make_settings: Callable[..., Settings], tmp_path: Path
) -> None:
    settings = make_settings(**kit.credit_settings(tmp_path), price_inspect="$0")
    facilitator = kit.FakeFacilitator(networks=(kit.BASE_MAINNET,))
    async with kit.running_app(settings, facilitator=facilitator, moove=kit.FakeMoove()) as h:
        offer = (await h.http.post("/v1/credit", json={"amount_usd": 1})).json()
        page = await h.http.get(offer["payment_page"].partition("#")[0])
        assert page.status_code == 200
        assert "<td>Describe a table</td><td>free</td>" in page.text
        ledger = h.app.state.credit._ledger
        key = new_key()
        ledger.give("given", key_hash(key), 1_000_000, h.app.state.credit.now())
        hold = ledger.hold(key_hash(key), 0, "x", h.app.state.credit.now())
        assert ledger.charge(hold, h.app.state.credit.now()) == 1_000_000


async def test_the_seller_s_name_is_text_not_markup(
    make_settings: Callable[..., Settings], tmp_path: Path
) -> None:
    changed = {
        "credit_seller_name": "<b>Ada</b> & Co",
        "credit_seller_contact": "https://ada.test/?a=1&b=2",
    }
    settings = make_settings(**{**kit.credit_settings(tmp_path), **changed})
    facilitator = kit.FakeFacilitator(networks=(kit.BASE_MAINNET,))
    async with kit.running_app(settings, facilitator=facilitator, moove=kit.FakeMoove()) as h:
        offer = (await h.http.post("/v1/credit", json={"amount_usd": 1})).json()
        text = (await h.http.get(offer["payment_page"].partition("#")[0])).text
    assert "&lt;b&gt;Ada&lt;/b&gt; &amp; Co" in text
    assert '<a href="https://ada.test/?a=1&amp;b=2">' in text


# ------------------------------------------------------------------------ secrets
async def test_no_secret_reaches_the_logs_or_the_books(
    shop: Shop, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    caplog.set_level(logging.DEBUG)
    offer = await shop.buy()
    key = offer["credit_key"]
    for body in shop.moove.pay():
        await shop.tell(body)
    async with kit.mcp_over_http(shop.app) as agent:
        await agent.call_tool("check_credit", {"credit_key": key})
        await agent.call_tool("preview_parquet", {"artifact_id": "a" * 32, "credit_key": key})
        await agent.call_tool("preview_parquet", {"credit_key": key})
    await shop.http.post("/v1/preview", json={"artifact_id": "a" * 32}, headers=bearer(key))
    shop.moove.status = 500
    await shop.http.post("/v1/credit", json={"amount_usd": 1})
    await shop.credit.tick()
    ours = [r for r in caplog.records if r.name.startswith(("aimart", "uvicorn"))]
    assert ours
    logged = kit.logged_text(ours)
    stored = b"".join(file.read_bytes() for file in (tmp_path / "credit").iterdir())
    for secret in (key, kit.MOOVE_KEY, kit.MOOVE_SECRET):
        assert secret not in logged
        assert secret.encode() not in stored


async def test_a_key_told_to_the_owner_is_not_kept(
    shop: Shop, caplog: pytest.LogCaptureFixture
) -> None:
    """An agent reports trouble with its key, or sends it in a field of the wrong name."""
    caplog.set_level(logging.DEBUG)
    key = (await shop.buy())["credit_key"]
    words = {
        "task": f"My key {key} is refused",
        "desired_output": f"credit on {key.upper()}",
        "agent": key,
        "input_formats": [key, f"as pdf, {key}"],  # and the second is cut at 32 characters
    }
    assert (await shop.http.post("/v1/feedback", json=words)).status_code == 200
    async with kit.mcp_over_http(shop.app) as agent:
        told = await agent.call_tool("request_capability", {"request": words})
        assert not told.is_error
        await agent.call_tool("convert_to_parquet", {key: "1"})
    await shop.http.post("/v1/convert", json={key: "1"})
    report = json.dumps(shop.app.state.service.demand.snapshot())
    assert "is refused" in report, "the rest of what it said is"
    ours = kit.logged_text(r for r in caplog.records if r.name.startswith(("aimart", "uvicorn")))
    for kept in (report, ours):
        assert key[4:12] not in kept.lower(), "nor any part of it"


async def test_answers_with_the_key_are_not_to_be_kept(shop: Shop) -> None:
    bought = await shop.http.post("/v1/credit", json={"amount_usd": 1})
    seen = await shop.http.get("/v1/credit", headers=bearer(bought.json()["credit_key"]))
    assert bought.headers["cache-control"] == seen.headers["cache-control"] == "no-store"


# ------------------------------------------------------------------------ where it is not sold
async def _public(h: kit.AppHarness) -> dict[str, str]:
    """Everything the service says about itself, and its tools."""
    said = {}
    for path in (
        "/openapi.json",
        "/pricing",
        "/llms.txt",
        "/robots.txt",
        "/health",
        "/.well-known/x402",
        "/.well-known/mcp/server-card.json",
        "/.well-known/glama.json",
    ):
        answer = await h.http.get(path)
        assert answer.status_code == 200, path
        said[path] = answer.text
    async with kit.mcp_over_http(h.app) as agent:
        said["tools"] = "\n".join(
            tool.model_dump_json() for tool in (await agent.list_tools()).tools
        )
        said["instructions"] = str(agent.instructions)
        quote = await agent.call_tool("convert_to_parquet", {})
        said["quote"] = json.dumps(quote.structured_content)
    return said


async def test_without_its_settings_nothing_mentions_credit(
    make_settings: Callable[..., Settings],
) -> None:
    settings = make_settings()
    assert not credit_enabled(settings)
    assert why_off(settings) is None
    async with kit.running_app(settings) as h:
        for where, text in (await _public(h)).items():
            assert "credit" not in text.lower(), where
        for method, path in (("POST", "/v1/credit"), ("GET", "/v1/credit"), ("POST", HOOK)):
            assert (await h.http.request(method, path, json={})).status_code == 404
        assert (await h.http.get("/credit/x")).status_code == 404
        # And a key is not a payment here: the call is quoted like any other.
        quote = await h.http.post("/v1/preview", json={}, headers=bearer("aic_" + "a" * 26))
        assert quote.status_code == 402


async def test_with_them_everything_an_agent_reads_does(
    make_settings: Callable[..., Settings], tmp_path: Path
) -> None:
    settings = make_settings(**kit.credit_settings(tmp_path))
    facilitator = kit.FakeFacilitator(networks=(kit.BASE_MAINNET,))
    async with kit.running_app(settings, facilitator=facilitator, moove=kit.FakeMoove()) as h:
        said = await _public(h)
        pricing = (await h.http.get("/pricing")).json()
    for where in ("/openapi.json", "/pricing", "/llms.txt", "tools", "instructions", "quote"):
        assert "credit" in said[where].lower(), where
    assert "Disallow: /credit/" in said["/robots.txt"]
    assert HOOK not in said["/openapi.json"], "for Moove alone"
    assert "$1 to $5" in pricing["prepaid_credit"]["buy"]
    assert "Moove takes the payment" in pricing["data_retention"]["sharing"]
    assert "in crypto" in said["tools"], "a person with a card alone cannot pay"
    assert any("buy_credit" in free for free in pricing["free"])


@pytest.mark.parametrize("missing", SETTINGS)
async def test_half_a_configuration_sells_nothing_and_says_why(
    make_settings: Callable[..., Settings],
    tmp_path: Path,
    missing: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = make_settings(**{**kit.credit_settings(tmp_path), missing: None})
    assert not credit_enabled(settings)
    facilitator = kit.FakeFacilitator(networks=(kit.BASE_MAINNET,))
    async with kit.running_app(settings, facilitator=facilitator) as h:
        assert h.app.state.credit is None
        assert (await h.http.post("/v1/credit", json={"amount_usd": 1})).status_code == 404
    assert f"set AIMART_{missing.upper()}" in kit.logged_text(caplog.records)
    assert not (tmp_path / "credit").exists()


async def test_a_test_network_or_a_free_service_sells_none(
    make_settings: Callable[..., Settings], tmp_path: Path
) -> None:
    testnet = make_settings(**{**kit.credit_settings(tmp_path), "network_mode": "testnet"})
    assert "mainnet" in str(why_off(testnet))
    free = make_settings(**kit.credit_settings(tmp_path), payments_enabled=False)
    assert "free" in str(why_off(free))
    assert not credit_enabled(testnet)
    assert not credit_enabled(free)
    async with kit.running_app(make_settings(**kit.credit_settings(tmp_path)), paid=False) as h:
        assert h.app.state.credit is None


@pytest.mark.parametrize("empty_file", [False, True])
async def test_new_empty_books_are_never_made_in_silence(
    make_settings: Callable[..., Settings],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    empty_file: bool,
) -> None:
    """A path mistyped, a disk that did not come back or a copy that failed: everybody's credit
    would be gone."""
    settings = make_settings(**kit.credit_settings(tmp_path))
    if empty_file:
        settings.credit_db.parent.mkdir()  # type: ignore[union-attr]
        settings.credit_db.touch()  # type: ignore[union-attr]
    for _ in range(2):
        async with kit.running_app(
            settings,
            facilitator=kit.FakeFacilitator(networks=(kit.BASE_MAINNET,)),
            moove=kit.FakeMoove(),
        ):
            pass
    (said,) = [r for r in caplog.records if "new, empty credit books" in r.getMessage()]
    assert said.levelno == logging.WARNING
    assert said.file == str(settings.credit_db)  # type: ignore[attr-defined]
