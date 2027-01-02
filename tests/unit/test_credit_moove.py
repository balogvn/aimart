"""What the service sends Moove and what it believes of the answers (``credit/moove.py``), and
the credit key (``credit/keys.py``)."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

import aimart_testkit as kit
from aimart_parquet.credit import moove
from aimart_parquet.credit.keys import bearer_key, key_hash, key_in, new_key, read_key
from aimart_parquet.credit.moove import (
    Event,
    Moove,
    MooveError,
    atomic,
    read_event,
    signed_by_moove,
)
from aimart_parquet.payments.pricing import atomic_to_usd, usd, usd_to_atomic

pytestmark = pytest.mark.anyio
FIVE = 5_000_000
CLOSES = datetime(2027, 1, 2, 3, 4, 5, tzinfo=UTC)


async def paid(client: Moove, wanted: set[str], since: int = 0) -> dict[str, Event]:
    return {told.link_id: told async for told in client.paid(wanted, since)}


# ------------------------------------------------------------------------ amounts
@pytest.mark.parametrize(
    ("text", "units"),
    [("5", FIVE), ("5.00", FIVE), ("4.98", 4_980_000), ("0.000001", 1), ("1.500000000", 1_500_000)],
)
def test_amounts_are_read_exactly(text: str, units: int) -> None:
    assert atomic(text) == units


@pytest.mark.parametrize("text", ["", "-5", "+5", "5e3", "NaN", " 5", "5.", ".5", "0.0000001", "٥"])
def test_what_is_not_an_amount_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match=r"amount|decimals"):
        atomic(text)


@pytest.mark.parametrize(
    ("units", "plain", "written"),
    [
        (FIVE, "5", "$5"),
        (4_980_000, "4.98", "$4.98"),
        (4_900_000, "4.9", "$4.90"),
        (2_000, "0.002", "$0.002"),
        (0, "0", "$0"),
        (1, "0.000001", "$0.000001"),
    ],
)
def test_amounts_are_written_exactly(units: int, plain: str, written: str) -> None:
    assert atomic_to_usd(units) == plain
    assert usd(units) == written
    assert usd_to_atomic(written) == units


# ------------------------------------------------------------------------ links
async def test_a_link_asks_for_one_payment_of_the_amount_and_closes() -> None:
    fake = kit.FakeMoove()
    client = fake.client()
    link_id = await client.create_link(4_980_000, "Credit", CLOSES)
    (sent,) = fake.requests
    assert (sent.method, str(sent.url)) == ("POST", "https://api.moove.xyz/v1/payment-link")
    assert sent.headers["x-api-key"] == kit.MOOVE_KEY
    assert json.loads(sent.content) == {
        "toAmount": "4.98",
        "description": "Credit",
        "maxUsage": 1,
        "expirationDate": "2027-01-02T03:04:05Z",
    }
    link = await client.link(link_id)
    assert link.is_for(4_980_000)
    assert "x-api-key" not in fake.requests[-1].headers, "the public endpoint needs no key"
    await client.aclose()


@pytest.mark.parametrize(
    "changed",
    [
        {"toAmount": "50"},
        {"toAmount": "5.0000001"},
        {"toAmount": "five"},
        {"maxUsage": 2},
        {"maxUsage": None},
        {"url": "https://moove.xyz.evil.test/@ada/pay/1"},
        {"url": "http://moove.xyz/@ada/pay/1"},
        {"url": "javascript:alert(1)//moove.xyz"},
        {"url": "https://moove.xyz@evil.test/pay/1"},
        {"token": {"address": kit.USDC_BASE_MAINNET, "chain": {"id": "1"}}},
        {"token": {"address": "0x" + "00" * 20, "chain": {"id": "8453"}}},
    ],
    ids=str,
)
async def test_a_link_for_anything_else_is_not_for_the_order(changed: dict[str, Any]) -> None:
    fake = kit.FakeMoove()
    client = fake.client()
    link_id = await client.create_link(FIVE, "Credit", CLOSES)
    assert (await client.link(link_id)).is_for(FIVE)
    fake.changed = changed
    assert not (await client.link(link_id)).is_for(FIVE)
    await client.aclose()


async def test_paid_links_are_found_across_pages_and_no_further_than_the_oldest_wanted() -> None:
    clock = [1_800_000_000]
    fake = kit.FakeMoove(now=lambda: clock[0])
    client = fake.client()
    made = []
    for _ in range(45):
        made.append(await client.create_link(FIVE, "Credit", CLOSES))
        clock[0] += 3600
        fake.pay(made[-1])
    unpaid = await client.create_link(FIVE, "Credit", CLOSES)
    fake.requests.clear()
    wanted = {made[24], made[44], unpaid}  # the second is on the first page, the first on the third
    found = await paid(client, wanted, since=1_800_000_000 + 24 * 3600)
    assert found == {made[n]: Event(made[n], FIVE, in_usdc=True) for n in (24, 44)}
    pages = [r.url.params["offset"] for r in fake.requests]
    assert pages == ["0", "10", "20", "30"], "not all five: the fourth is older throughout"
    assert {r.url.params["status"] for r in fake.requests} == {"completed"}
    await client.aclose()


async def test_a_clock_of_moove_s_that_is_behind_does_not_end_the_search() -> None:
    """Made at 08:00 by this service's clock, a link was made at 07:50 by one ten minutes slow."""
    clock = [1_800_000_000 - 600]
    fake = kit.FakeMoove(now=lambda: clock[0])
    client = fake.client()
    for _ in range(12):
        await client.create_link(FIVE, "Credit", CLOSES)
        fake.pay()
        clock[0] += 10
    wanted = fake.links[0]["id"]  # on the second page, and the first is all "older" than it
    assert set(await paid(client, {wanted}, since=1_800_000_000)) == {wanted}
    await client.aclose()


async def test_a_search_cut_short_is_an_error_not_an_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Orders are deleted once Moove has answered for them, so "not found" must mean searched."""
    monkeypatch.setattr(moove, "MAX_PAGES", 2)
    fake = kit.FakeMoove()
    client = fake.client()
    for _ in range(25):
        await client.create_link(FIVE, "Credit", CLOSES)
        fake.pay()
    with pytest.raises(MooveError, match="more paid links"):
        await paid(client, {fake.links[0]["id"]})
    assert set(await paid(client, {fake.links[5]["id"]})) == {fake.links[5]["id"]}
    await client.aclose()


async def test_what_was_found_is_kept_when_a_later_page_fails() -> None:
    fake = kit.FakeMoove()
    client = fake.client()
    for _ in range(12):
        await client.create_link(FIVE, "Credit", CLOSES)
        fake.pay()
    found = []

    async def look_up() -> None:
        async for told in client.paid({link["id"] for link in fake.links}, since=0):
            found.append(told.link_id)
            fake.status = 500  # from the second page on

    with pytest.raises(MooveError, match="http_500"):
        await look_up()
    assert found == [link["id"] for link in reversed(fake.links[2:])]
    await client.aclose()


def answering(answer: dict[str, Any]) -> Moove:
    http = httpx.MockTransport(lambda _: httpx.Response(200, json=answer))
    return Moove(kit.MOOVE_KEY, http=httpx.AsyncClient(base_url=moove.API, transport=http))


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {"data": {}, "nextOffset": None},
        {"data": [], "nextOffset": "10"},
        {"data": [], "nextOffset": 0},
    ],
)
async def test_a_list_that_is_not_as_documented_is_an_error(answer: dict[str, Any]) -> None:
    client = answering(answer)
    with pytest.raises(MooveError, match="unreadable answer"):
        await paid(client, {"one"})
    await client.aclose()


@pytest.mark.parametrize("answer", [{"data": [], "nextOffset": None}, {"data": []}])
async def test_the_last_page_names_no_other(answer: dict[str, Any]) -> None:
    client = answering(answer)
    assert await paid(client, {"one"}) == {}
    await client.aclose()


async def test_an_empty_page_is_not_the_end_while_another_follows() -> None:
    """Moove counts a link whose token it no longer supports, and leaves it out of its page."""
    fake = kit.FakeMoove()
    maker = fake.client()
    link_id = await maker.create_link(FIVE, "Credit", CLOSES)
    fake.pay()
    pages = {
        "0": {"data": [], "nextOffset": 10},
        "10": {"data": fake.links, "nextOffset": None},
    }
    http = httpx.MockTransport(
        lambda asked: httpx.Response(200, json=pages[asked.url.params["offset"]])
    )
    client = Moove(kit.MOOVE_KEY, http=httpx.AsyncClient(base_url=moove.API, transport=http))
    assert set(await paid(client, {link_id}, since=2_000_000_000)) == {link_id}
    await client.aclose()
    await maker.aclose()


async def test_a_paid_link_that_cannot_be_read_is_named_and_hides_no_other() -> None:
    fake = kit.FakeMoove()
    client = fake.client()
    ids = [await client.create_link(FIVE, "Credit", CLOSES) for _ in range(3)]
    for link_id in ids:
        fake.pay(link_id)
    del fake.links[2]["token"]  # the first in the answer
    fake.links[1]["dateCreated"] = "yesterday"
    assert await paid(client, set(ids)) == {
        ids[0]: Event(ids[0], FIVE, in_usdc=True),
        ids[1]: Event(ids[1], FIVE, in_usdc=True),
        ids[2]: Event(ids[2], None, in_usdc=False),
    }
    await client.aclose()


@pytest.mark.parametrize("amount", ["5.0000001", "a lot", "0", "0.00", "", None])
async def test_a_paid_link_without_an_amount_to_read_says_so(amount: str | None) -> None:
    """Paid, so something arrived: "0" would be believed, and its order forgotten."""
    fake = kit.FakeMoove()
    client = fake.client()
    link_id = await client.create_link(FIVE, "Credit", CLOSES)
    fake.pay()
    fake.links[0]["receivedAmount"] = amount
    assert await paid(client, {link_id}) == {link_id: Event(link_id, None, in_usdc=True)}
    fake.links[0]["token"]["address"] = "0x" + "42" * 20  # and nor is it read of another token
    assert await paid(client, {link_id}) == {link_id: Event(link_id, 0, in_usdc=False)}
    await client.aclose()


async def test_a_link_of_another_kind_in_the_list_is_not_read() -> None:
    fake = kit.FakeMoove()
    client = fake.client()
    ours = await client.create_link(FIVE, "Credit", CLOSES)
    fake.pay(ours)
    fake.links.append({"id": "made by hand", "status": "completed"})
    assert set(await paid(client, {ours})) == {ours}
    await client.aclose()


@pytest.mark.parametrize("status", [400, 401, 403, 409, 422, 429, 500, 503])
async def test_a_refusal_is_named_by_its_code_never_its_words(status: int) -> None:
    fake = kit.FakeMoove(status=status)
    client = fake.client()
    with pytest.raises(MooveError) as caught:
        await client.create_link(FIVE, "Credit", CLOSES)
    assert str(caught.value) == f"http_{status} something_went_wrong"
    await client.aclose()


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, content=b"<html>"),
        httpx.Response(200, json=[1]),
        httpx.Response(200, json={"id": "../elsewhere"}),
        httpx.Response(200, json={"id": 5}),
        httpx.Response(302, headers={"location": "https://evil.test"}),
        httpx.Response(500, content=b"no json"),
    ],
    ids=["html", "list", "path", "number", "redirect", "500"],
)
async def test_an_answer_that_is_not_moove_s_is_an_error(answer: httpx.Response) -> None:
    asked: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return answer

    http = httpx.AsyncClient(base_url=moove.API, transport=httpx.MockTransport(handler))
    client = moove.Moove(kit.MOOVE_KEY, http=http)
    with pytest.raises(MooveError):
        await client.create_link(FIVE, "Credit", CLOSES)
    assert len(asked) == 1, "a redirect would carry the key somewhere else"
    await client.aclose()


async def test_no_connection_is_an_error_without_its_address() -> None:
    fake = kit.FakeMoove(error=httpx.ConnectError("could not reach 10.0.0.1"))
    client = fake.client()
    with pytest.raises(MooveError) as caught:
        await client.link("one")
    assert str(caught.value) == "ConnectError"
    await client.aclose()


async def test_the_real_client_talks_to_moove_and_follows_no_redirect() -> None:
    client = moove.Moove(kit.MOOVE_KEY)
    assert str(client._http.base_url) == "https://api.moove.xyz"
    assert client._http.follow_redirects is False
    await client.aclose()


# ------------------------------------------------------------------------ webhooks
BODY = b'{"id":"1","type":"payment_link.completed"}'
AT = 1_800_000_000


def signature(body: bytes = BODY, at: int = AT, secret: str = kit.MOOVE_SECRET) -> str:
    return "v1=" + hmac.new(secret.encode(), b"%d." % at + body, hashlib.sha256).hexdigest()


def test_a_signature_is_checked_as_moove_makes_it() -> None:
    # Worked out by openssl, from the documentation's recipe, so it shares no code with ours:
    # printf '1800000000.<body>' | openssl dgst -sha256 -hmac <the whole secret>
    from_openssl = "v1=2330eca2e68273657ce01b722b0ec6d449c1485f1aa8609d792e4e0baf6c5eb3"
    assert signature() == from_openssl
    for now in (AT, AT + 300, AT - 300):
        assert signed_by_moove(BODY, from_openssl, str(AT), kit.MOOVE_SECRET, now)


@pytest.mark.parametrize(
    ("given", "timestamp", "now"),
    [
        (None, str(AT), AT),
        ("", str(AT), AT),
        (signature(), None, AT),
        (signature(), "", AT),
        (signature(), str(AT), AT + 301),
        (signature(), str(AT), AT - 301),
        (signature(), str(AT + 1), AT),  # an old message with a new time
        (signature(BODY + b" "), str(AT), AT),
        (signature(secret="whsec" + "_other"), str(AT), AT),
        (signature(secret=kit.MOOVE_SECRET.removeprefix("whsec_")), str(AT), AT),
        (signature().removeprefix("v1="), str(AT), AT),
        (signature().upper(), str(AT), AT),
        (signature(), f"{AT}.0", AT),
        (signature(), f" {AT}", AT),
        (signature(), "1٨00000000", AT),
        ("v1=é", str(AT), AT),
        ("v1=", str(AT), AT),
    ],
)
def test_anything_else_is_not_moove_s(given: str | None, timestamp: str | None, now: int) -> None:
    assert not signed_by_moove(BODY, given, timestamp, kit.MOOVE_SECRET, now)


def event(kind: str = "payment_link.completed", **changed: Any) -> bytes:
    data = {
        "paymentLinkId": "link-1",
        "receivedAmount": "5",
        "chainId": "8453",
        "tokenAddress": kit.USDC_BASE_MAINNET.lower(),
        **changed,
    }
    return json.dumps({"id": "1", "type": kind, "data": data}).encode()


def test_both_payment_webhooks_are_read_alike() -> None:
    paid = {"sourceTransaction": kit.TX_HASH}
    told = read_event(event("payment_link.transaction.succeeded", transaction=paid))
    assert told == moove.Event("link-1", FIVE, in_usdc=True, source_tx=kit.TX_HASH)
    assert read_event(event()) == moove.Event("link-1", FIVE, in_usdc=True, source_tx=None)


def test_a_webhook_this_service_has_no_use_for_is_left_alone() -> None:
    assert read_event(event("payment_link.created")) is None


@pytest.mark.parametrize(
    "changed",
    [{"chainId": "1"}, {"chainId": 1}, {"tokenAddress": "0x" + "00" * 20}, {"tokenAddress": None}],
)
def test_another_token_or_chain_is_not_usdc(changed: dict[str, Any]) -> None:
    told = read_event(event(**changed))
    assert told is not None
    assert not told.in_usdc


def test_an_amount_of_another_token_is_not_read() -> None:
    """It has decimals of its own, and nothing is credited from it whatever it says."""
    told = read_event(event(tokenAddress="0x" + "42" * 20, receivedAmount="0.001234567890123456"))
    assert told is not None
    assert (told.received, told.in_usdc) == (0, False)


def test_the_chain_may_come_as_a_number() -> None:
    told = read_event(event(chainId=8453, tokenAddress=kit.USDC_BASE_MAINNET))
    assert told is not None
    assert told.in_usdc


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"[]",
        b"{}",
        b'"text"',
        event(receivedAmount=None),
        event(receivedAmount=5.0),
        event(receivedAmount="-5"),
        event(transaction="text"),
        b'{"type":"payment_link.completed","data":null}',
        b'{"type":["payment_link.completed"],"data":{}}',
    ],
)
def test_a_webhook_that_is_not_as_documented_is_an_error(raw: bytes) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - any of json's, atomic's or its own
        read_event(raw)


def test_an_odd_transaction_id_is_not_kept() -> None:
    told = read_event(event(transaction={"sourceTransaction": "<script>"}))
    assert told is not None
    assert told.source_tx is None


# ------------------------------------------------------------------------ the credit key
def test_keys_are_long_random_and_forgive_how_they_are_pasted() -> None:
    keys = {new_key() for _ in range(200)}
    assert len(keys) == 200
    for key in keys:
        assert len(key) == 30
        assert key.startswith("aic_")
        assert read_key(key) == key
        assert read_key(f" {key.upper()}\n") == key
    assert key_hash("aic_x") == hashlib.sha256(b"aic_x").hexdigest()


@pytest.mark.parametrize(
    "text", ["", "aic_", "aic_" + "a" * 25, "aic_" + "a" * 27, "aic_" + "1" * 26]
)
def test_what_is_not_a_key_is_none(text: str) -> None:
    assert read_key(text) is None


def test_a_key_is_found_in_whatever_holds_it() -> None:
    key = new_key()
    for text in (key, f"see https://x.test/credit/0a1b#{key}.", f"MY KEY IS {key.upper()}"):
        assert key_in(text) == key, text
    assert key_in("aic_ is how a key starts") is None


@pytest.mark.parametrize(
    ("header", "key"),
    [
        ("Bearer aic_abc", "aic_abc"),
        ("bearer  AIC_abc ", "AIC_abc"),
        ("Bearer another-service-s-token", None),
        ("Basic aic_abc", None),
        ("aic_abc", None),
        ("", None),
    ],
)
def test_only_a_credit_key_in_the_header_is_a_payment(header: str, key: str | None) -> None:
    assert bearer_key({"authorization": header}) == key
    assert bearer_key({}) is None
