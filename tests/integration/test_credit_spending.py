"""Paying for calls from prepaid credit, on the wire (``Credit.pay_for``), over REST and MCP.

The rule is the one x402 calls follow: the price is taken only for a call that succeeded, and
what an unpaid call stored is deleted. Credit needs no facilitator, and one call can never
spend what another already has.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import sqlite3
import threading
import time
from typing import TYPE_CHECKING, Any

import anyio
import pytest
from tests.integration.test_whole_bodies import MCP, PLACES, Call, counted, message, until

import aimart_testkit as kit
from aimart_parquet.api import middleware
from aimart_parquet.credit.keys import key_hash, new_key
from aimart_parquet.credit.ledger import CREDIT_LASTS_S, HOLD_S, Ledger
from aimart_parquet.credit.service import LINKS_PER_CALLER
from aimart_parquet.errors import CreditUnavailable

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from pathlib import Path

    import httpx

    from aimart_parquet.config import Settings

pytestmark = pytest.mark.anyio
CSV = b"name,joined\nAda,2024-01-05\nBo,2024-02-06\n"
FILE = {"content_base64": kit.b64(CSV), "filename": "a.csv"}
BROKEN = {"content_base64": kit.b64(b"PK\x03\x04 not a workbook"), "filename": "a.xlsx"}
PRICE = 20_000  # of one conversion


class Till:
    """The app selling credit, with keys that already hold some."""

    def __init__(self, harness: kit.AppHarness, moove: kit.FakeMoove) -> None:
        self.h = harness
        self.http = harness.http
        self.app = harness.app
        self.moove = moove
        self.credit = harness.app.state.credit
        self.books: Ledger = self.credit._ledger

    def key(self, amount: int) -> str:
        key = new_key()
        self.books.give(secrets.token_hex(8), key_hash(key), amount, int(time.time()))
        return key

    def left(self, key: str) -> int:
        account = self.books.account(key_hash(key), int(time.time()))
        assert account is not None
        return account.available

    async def rest(self, key: str, body: dict[str, Any] | None = None) -> httpx.Response:
        return await self.http.post(
            "/v1/convert", json=body or FILE, headers={"Authorization": f"Bearer {key}"}
        )

    def provisional(self) -> set[str]:
        """Files of calls not yet paid for, which are never evicted: none, once a call ended."""
        return set(self.app.state.service.store._provisional)

    def stored(self) -> list[str]:
        root = self.h.settings.artifact_dir
        return [p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")]


@pytest.fixture
def facilitator() -> kit.FakeFacilitator:
    return kit.FakeFacilitator(networks=(kit.BASE_MAINNET,))


@pytest.fixture
async def till(
    request: pytest.FixtureRequest,
    make_settings: Callable[..., Settings],
    tmp_path: Path,
    facilitator: kit.FakeFacilitator,
) -> AsyncIterator[Till]:
    moove = kit.FakeMoove()
    settings = make_settings(**kit.credit_settings(tmp_path), **getattr(request, "param", {}))
    async with kit.running_app(
        settings,
        facilitator=facilitator,
        moove=moove,
        client=kit.paying_client(network=kit.BASE_MAINNET),
    ) as harness:
        yield Till(harness, moove)


# ------------------------------------------------------------------------ paid
async def test_a_rest_call_is_done_and_charged_to_the_credit(
    till: Till, facilitator: kit.FakeFacilitator
) -> None:
    key = till.key(5_000_000)
    answer = await till.rest(key)
    assert answer.status_code == 200, answer.text
    assert answer.json()["report"]["rows"] == 2
    assert answer.headers["aimart-credit-charged"] == "$0.02"
    assert answer.headers["aimart-credit-left"] == "$4.98"
    assert till.left(key) == 5_000_000 - PRICE
    assert facilitator.verified == facilitator.settled == []
    # It was paid for, so its file is kept and can be downloaded.
    (kept,) = till.stored()
    file = await till.http.get(answer.json()["artifact"]["download_url"])
    assert file.status_code == 200
    assert kept in answer.json()["artifact"]["download_url"]
    assert till.provisional() == set(), "a paid file ages like any other"


async def test_an_mcp_call_is_done_and_charged_to_the_credit(
    till: Till, facilitator: kit.FakeFacilitator
) -> None:
    key = till.key(5_000_000)
    async with kit.mcp_over_http(till.app) as agent:
        done = await agent.call_tool("convert_to_parquet", {**FILE, "credit_key": key})
    assert not done.is_error, done.content
    assert done.structured_content is not None
    assert done.structured_content["report"]["rows"] == 2
    assert done.content[-1].text == "Paid $0.02 from prepaid credit; $4.98 is left."  # type: ignore[union-attr]
    assert done.meta is not None
    assert done.meta["aimart/credit"] == {"charged": "$0.02", "credit_left": "$4.98"}
    assert till.left(key) == 5_000_000 - PRICE
    assert facilitator.verified == facilitator.settled == []
    assert len(till.stored()) == 1
    assert till.provisional() == set()


async def test_a_connection_s_header_pays_for_its_tool_calls(till: Till) -> None:
    import httpx2
    import mcp
    from mcp.client.streamable_http import streamable_http_client

    key = till.key(PRICE)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=till.app),
        base_url=kit.BASE_URL,
        headers={"Authorization": f"Bearer {key}"},
    ) as http:
        transport = streamable_http_client(f"{kit.BASE_URL}/mcp", http_client=http)
        async with mcp.Client(transport) as agent:
            assert not (await agent.call_tool("convert_to_parquet", FILE)).is_error
            status = (await agent.call_tool("check_credit", {})).structured_content
    assert status is not None
    assert status["credit_left"] == "$0"


async def test_an_uploaded_form_is_paid_from_credit_too(till: Till) -> None:
    key = till.key(PRICE)
    answer = await till.http.post(
        "/v1/convert/upload",
        files={"file": ("a.csv", CSV, "text/csv")},
        headers={"Authorization": f"Bearer {key}"},
    )
    assert answer.status_code == 200, answer.text
    assert till.left(key) == 0


async def test_the_tool_never_sees_the_key(till: Till, monkeypatch: pytest.MonkeyPatch) -> None:
    """It is taken out of the arguments before anything that could log or keep them."""
    from aimart_parquet.mcp import server

    seen: list[object] = []
    guard = server._guard

    async def watching(*args: Any, **kwargs: Any) -> Any:
        import inspect

        frame = inspect.currentframe()
        while frame is not None:
            seen.append(repr(frame.f_locals.get("arguments")))
            frame = frame.f_back
        return await guard(*args, **kwargs)

    monkeypatch.setattr(server, "_guard", watching)
    key = till.key(PRICE)
    async with kit.mcp_over_http(till.app) as agent:
        done = await agent.call_tool("convert_to_parquet", {**FILE, "credit_key": key})
    assert not done.is_error, done.content
    assert seen
    assert key not in " ".join(map(str, seen))


async def test_credit_works_while_every_facilitator_is_down(
    make_settings: Callable[..., Settings], tmp_path: Path
) -> None:
    down = kit.FakeFacilitator(supported_error=RuntimeError("down"))
    settings = make_settings(**kit.credit_settings(tmp_path))
    async with (
        kit.running_app(settings, facilitator=down, moove=kit.FakeMoove()) as h,
        kit.mcp_over_http(h.app) as agent,
    ):
        till = Till(h, kit.FakeMoove())
        key = till.key(2 * PRICE)
        assert (await till.http.post("/v1/convert", json=FILE)).status_code == 503
        assert (await till.rest(key)).status_code == 200
        done = await agent.call_tool("convert_to_parquet", {**FILE, "credit_key": key})
        assert not done.is_error
        # Out of credit now: the page still sells it, though x402 cannot be quoted.
        short = await till.rest(key)
        assert short.status_code == 402
        assert "payment-required" not in short.headers
        assert short.json()["error"]["code"] == "not_enough_credit"
        assert "payment_page" in short.json()["error"]["details"]
        told = await agent.call_tool("convert_to_parquet", {**FILE, "credit_key": key})
        assert told.is_error
        assert told.structured_content is not None
        assert told.structured_content["error"]["code"] == "not_enough_credit"


# ------------------------------------------------------------------------ not paid
async def test_a_call_that_fails_is_not_charged(till: Till) -> None:
    key = till.key(PRICE)
    failed = await till.rest(key, BROKEN)
    assert failed.status_code >= 400
    assert "aimart-credit-charged" not in failed.headers
    async with kit.mcp_over_http(till.app) as agent:
        done = await agent.call_tool("convert_to_parquet", {**BROKEN, "credit_key": key})
        assert done.is_error
        assert "aimart/credit" not in (done.meta or {})
        assert till.left(key) == PRICE, "and nothing stays set aside"
        assert till.stored() == []
        # So the same credit still pays for a call that works.
        good = await agent.call_tool("convert_to_parquet", {**FILE, "credit_key": key})
        assert not good.is_error
    assert till.left(key) == 0


async def test_a_call_that_breaks_is_not_charged(
    till: Till, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aimart_parquet.service import Service

    async def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("a bug")

    monkeypatch.setattr(Service, "convert", broken)
    key = till.key(PRICE)
    assert (await till.rest(key)).status_code == 500
    async with kit.mcp_over_http(till.app) as agent:
        assert (await agent.call_tool("convert_to_parquet", {**FILE, "credit_key": key})).is_error
    assert till.left(key) == PRICE


async def test_what_the_service_would_refuse_is_refused_before_anything_is_set_aside(
    till: Till, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: list[int] = []
    monkeypatch.setattr(till.books, "hold", lambda *a: held.append(1))
    key = till.key(PRICE)
    assert (await till.rest(key, {"content": "x"})).status_code == 400
    form = await till.http.post(
        "/v1/convert/upload",
        data={"filename": "a.csv"},
        headers={"Authorization": f"Bearer {key}"},
    )
    assert form.status_code == 400, form.text
    async with kit.mcp_over_http(till.app) as agent:
        refused = await agent.call_tool("convert_to_parquet", {"nope": 1, "credit_key": key})
        assert refused.is_error
        # A key and nothing else is not a price probe: it is a call that lacks its file.
        empty = await agent.call_tool("convert_to_parquet", {"credit_key": key})
        assert empty.structured_content is not None
        assert empty.structured_content["error"]["code"] == "invalid_request"
    assert held == []


def on_credit(key: str, how: str, **more: Any) -> tuple[str, dict[str, str], bytes, str]:
    """A call paid with ``key``: its address, headers and body, and where the report counts it."""
    held = {"authorization": f"Bearer {key}"}
    if how == "rest":
        return "/v1/convert", held, json.dumps({**FILE, **more}).encode(), "rest:POST /v1/convert"
    if how == "mcp, in the header":
        return "/mcp", {**MCP, **held}, message({**FILE, **more}), "mcp:convert_to_parquet"
    return "/mcp", MCP, message({**FILE, **more, "credit_key": key}), "mcp:convert_to_parquet"


WAYS = ["rest", "mcp, in the header", "mcp, as an argument"]


async def test_a_caller_who_left_is_not_charged(
    till: Till, monkeypatch: pytest.MonkeyPatch
) -> None:
    # While its call runs. Before a request had to be whole, this test's caller was gone as soon
    # as its body was sent; such a one is now turned away before that (below).
    key = till.key(PRICE)
    path, headers, body, _ = on_credit(key, "rest")
    call, held, hold = Call(till.app, path, headers=headers), [], till.books.hold

    def leave(*about: Any) -> Any:
        held.append(hold(*about))
        call.leave()
        return held[-1]

    monkeypatch.setattr(till.books, "hold", leave)
    status, _ = await call.body(body).answer()
    assert (status, len(held)) == (499, 1)
    assert till.left(key) == PRICE
    assert till.stored() == []


@pytest.mark.parametrize("how", WAYS)
async def test_a_caller_gone_before_its_call_begins_is_not_even_asked_for_credit(
    how: str, till: Till, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    held: list[Any] = []
    monkeypatch.setattr(till.books, "hold", lambda *about: held.append(about))
    path, headers, body, surface = on_credit(till.key(PRICE), how)
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        status, _ = await Call(till.app, path, headers=headers).body(body).leave().answer()
    assert (status, held) == (499, [])
    assert counted(caplog) == [(surface, "not charged: client_disconnected")]


class SlowBooks:
    """Calls that are done, and wait for their charge until the test lets it happen."""

    def __init__(self, till: Till, monkeypatch: pytest.MonkeyPatch) -> None:
        self.waiting = 0
        self.go_on = asyncio.Event()
        self._charge = till.credit._charge
        monkeypatch.setattr(till.credit, "_charge", self.charge)

    async def charge(self, hold: str) -> int:
        self.waiting += 1
        await self.go_on.wait()
        return int(await self._charge(hold))


@pytest.mark.parametrize("how", WAYS)
async def test_calls_on_credit_go_in_a_few_at_a_time(
    how: str, till: Till, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """As paid calls do: each holds its answer until it is charged and sent. One that leaves
    while it waits is neither run nor charged: over MCP nothing asks later."""
    books, key = SlowBooks(till, monkeypatch), till.key(10 * PRICE)
    path, headers, body, surface = on_credit(key, how)
    calls = [Call(till.app, path, headers=headers).body(body) for _ in range(PLACES)]
    await until(lambda: books.waiting == PLACES)
    waits, leaves = (Call(till.app, path, headers=headers).body(body) for _ in range(2))
    await asyncio.sleep(0.1)
    assert (waits.task.done(), leaves.task.done(), books.waiting) == (False, False, PLACES)
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        status, _ = await leaves.leave().answer()
    assert status == 499
    assert counted(caplog) == [(surface, "not charged: client_disconnected")]
    books.go_on.set()
    assert [(await call.answer())[0] for call in [*calls, waits]] == [200] * (PLACES + 1)
    assert till.left(key) == (10 - PLACES - 1) * PRICE


async def test_a_key_makes_only_the_calls_it_pays_for_wait_for_a_place(
    till: Till, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """An MCP client sends its headers with every message, also with those that cost nothing."""
    monkeypatch.setattr(middleware, "MAX_WAITING", -1)  # whoever asks for a place is refused
    key = till.key(PRICE)
    held = {**MCP, "authorization": f"Bearer {key}"}

    async def send(body: bytes) -> int:
        return (await Call(till.app, "/mcp", headers=held).body(body).answer())[0]

    listing = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        assert await send(listing) == 200
        assert await send(message({"credit_key": key}, tool="check_credit")) == 200
        assert await send(message({}, tool="no_such_tool")) == 200
        assert await send(message(FILE)) == 503
        rest = Call(till.app, headers={"authorization": f"Bearer {key}"})
        assert (await rest.body(json.dumps(FILE).encode()).answer())[0] == 503
        # Another service's token is no payment: its call gets the price, and needs no place.
        other = Call(till.app, headers={"authorization": "Bearer " + "x" * 30})
        assert (await other.body(json.dumps(FILE).encode()).answer())[0] == 402
    assert counted(caplog)[:2] == [
        ("mcp:convert_to_parquet", "not charged: busy"),
        ("rest:POST /v1/convert", "not charged: busy"),
    ]
    assert till.left(key) == PRICE


async def test_where_no_credit_is_sold_its_key_pays_for_nothing(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(middleware, "MAX_WAITING", -1)
    async with kit.running_app(settings, facilitator=kit.FakeFacilitator()) as h:
        for how in WAYS:
            path, headers, body, _ = on_credit(new_key(), how)
            status, _ = await Call(h.app, path, headers=headers).body(body).answer()
            assert status == (402 if how == "rest" else 200), how  # the price


async def test_a_cancelled_call_gives_its_credit_back(till: Till) -> None:
    key = till.key(PRICE)
    started = anyio.Event()

    async def forever() -> str:
        started.set()
        await anyio.sleep_forever()
        return ""

    async with anyio.create_task_group() as tg:
        tg.start_soon(till.credit.pay_for, key, PRICE, "x", "me", forever, lambda _: None)
        await started.wait()
        assert till.left(key) == 0
        tg.cancel_scope.cancel()
    assert till.left(key) == PRICE


class SlowCharge:
    """A charge that is in the books while the thread that wrote it has not come back."""

    def __init__(self, books: Ledger, monkeypatch: pytest.MonkeyPatch) -> None:
        self._charge = books.charge
        self._written = threading.Semaphore(0)
        self.go_on = threading.Event()
        monkeypatch.setattr(books, "charge", self._slow)

    def _slow(self, *args: Any) -> int | None:
        left = self._charge(*args)
        self._written.release()
        self.go_on.wait(10)
        return left

    async def written(self) -> None:
        assert await asyncio.to_thread(self._written.acquire, timeout=10)


async def a_result() -> str:
    return "a result"


async def test_a_charge_cut_short_by_the_server_stopping_is_taken_back(
    till: Till, monkeypatch: pytest.MonkeyPatch
) -> None:
    """asyncio's own cancellation does not wait for the thread that writes the charge."""
    slow, key = SlowCharge(till.books, monkeypatch), till.key(PRICE)
    call = asyncio.create_task(
        till.credit.pay_for(key, PRICE, "x", "me", a_result, lambda _: None)  # type: ignore[arg-type]
    )
    await slow.written()
    assert till.left(key) == 0
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    slow.go_on.set()
    assert till.left(key) == PRICE, "nobody got the result"


async def test_a_call_cancelled_while_its_charge_is_written_is_not_charged(
    till: Till, monkeypatch: pytest.MonkeyPatch
) -> None:
    """anyio's cancellation does wait for that thread, and the charge comes back as if the caller
    were still there."""
    slow, key, name = SlowCharge(till.books, monkeypatch), till.key(PRICE), "rest:POST /v1/convert"
    async with anyio.create_task_group() as tg:
        tg.start_soon(till.credit.pay_for, key, PRICE, name, "me", a_result, lambda _: None)
        await slow.written()
        assert till.left(key) == 0
        tg.cancel_scope.cancel()
        slow.go_on.set()
    assert till.left(key) == PRICE
    assert till.app.state.service.demand.snapshot()["payments"][name] == {"interrupted": 1}


async def test_calls_cut_off_by_a_stop_have_their_credit_back_when_the_books_close(
    till: Till, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server that stops cancels its calls and goes on at once, without waiting for them."""
    slow, keys = SlowCharge(till.books, monkeypatch), [till.key(PRICE) for _ in range(20)]
    calls = [
        asyncio.create_task(
            till.credit.pay_for(key, PRICE, "x", "me", a_result, lambda _: None)  # type: ignore[arg-type]
        )
        for key in keys
    ]
    for _ in calls:
        await slow.written()
    for call in calls:
        call.cancel()
    slow.go_on.set()
    await till.credit.aclose()
    await asyncio.gather(*calls, return_exceptions=True)
    assert till.h.settings.credit_db is not None
    again = Ledger(till.h.settings.credit_db)
    now = int(time.time())
    left = [found.available for key in keys if (found := again.account(key_hash(key), now))]
    again.close()
    assert left == [PRICE] * len(keys)


async def test_credit_spent_while_a_call_ran_too_long_withholds_its_result(
    till: Till, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What was set aside lapses, so that a call nobody ended cannot keep credit for ever."""
    key, now = till.key(PRICE), [time.time()]
    monkeypatch.setattr(till.credit, "_clock", lambda: now[0])

    async def too_long() -> str:
        now[0] += HOLD_S
        other = till.books.hold(key_hash(key), PRICE, "mcp:another", int(now[0]))
        assert other is not None
        assert till.books.charge(other, int(now[0])) == 0
        return "a result"

    with pytest.raises(CreditUnavailable, match="was spent before it finished"):
        await till.credit.pay_for(key, PRICE, "x", "me", too_long, lambda _: None)
    assert till.left(key) == 0


async def test_when_the_charge_cannot_be_written_the_result_is_withheld(
    till: Till, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(till.books, "charge", broken)
    key = till.key(PRICE)
    answer = await till.rest(key)
    assert answer.status_code == 503
    assert answer.json()["error"]["code"] == "credit_unavailable"
    assert "report" not in answer.text
    async with kit.mcp_over_http(till.app) as agent:
        done = await agent.call_tool("convert_to_parquet", {**FILE, "credit_key": key})
        assert done.is_error
        assert "report" not in json.dumps(done.structured_content)
    assert till.stored() == []
    assert till.left(key) == PRICE


async def test_books_that_do_not_answer_stop_the_call_before_its_work(
    till: Till, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aimart_parquet.service import Service

    def broken(*_: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    async def never(*_: Any, **__: Any) -> None:
        raise AssertionError("the work was done")

    key = till.key(PRICE)
    monkeypatch.setattr(till.books, "hold", broken)
    monkeypatch.setattr(Service, "convert", never)
    answer = await till.rest(key)
    assert answer.status_code == 503
    assert answer.json()["error"]["code"] == "credit_unavailable"


# ------------------------------------------------------------------------ never more than was paid
async def test_calls_at_once_cannot_spend_the_same_credit(
    till: Till, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Credit for two conversions, five at the same moment: two are done, three are told."""
    from aimart_parquet.service import Service

    convert = Service.convert
    gate = asyncio.Event()

    async def together(self: Service, *args: Any, **kwargs: Any) -> Any:
        await gate.wait()  # nobody's work ends before everybody has asked
        return await convert(self, *args, **kwargs)

    monkeypatch.setattr(Service, "convert", together)
    key = till.key(2 * PRICE)
    calls = [asyncio.create_task(till.rest(key)) for _ in range(5)]
    done, _ = await asyncio.wait(calls, timeout=30, return_when=asyncio.FIRST_COMPLETED)
    while len(done) < 3:
        more, _ = await asyncio.wait(
            set(calls) - done, timeout=30, return_when=asyncio.FIRST_COMPLETED
        )
        done |= more
    assert {task.result().status_code for task in done} == {402}
    gate.set()
    statuses = sorted(answer.status_code for answer in await asyncio.gather(*calls))
    assert statuses == [200, 200, 402, 402, 402]
    assert till.left(key) == 0


# ------------------------------------------------------------------------ keys that do not pay
async def test_keys_that_are_not_good_are_refused_before_the_work(
    till: Till, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aimart_parquet.service import Service

    async def never(*_: Any, **__: Any) -> None:
        raise AssertionError("the work was done")

    monkeypatch.setattr(Service, "convert", never)
    cancelled = new_key()
    till.books.give("to-cancel", key_hash(cancelled), PRICE, int(time.time()))
    till.books.cancel("to-cancel", int(time.time()))
    async with kit.mcp_over_http(till.app) as agent:
        for key, said in (
            (new_key(), "not a credit key"),
            ("aic_mistyped", "not a credit key"),
            (cancelled, "cancelled"),
        ):
            answer = await till.rest(key)
            assert answer.status_code == 403
            assert answer.json()["error"]["code"] == "credit_key_refused"
            assert said in answer.json()["error"]["message"]
            told = await agent.call_tool("convert_to_parquet", {**FILE, "credit_key": key})
            assert told.is_error
            assert told.structured_content == answer.json()


async def test_expired_credit_does_not_pay(till: Till) -> None:
    key = new_key()
    long_ago = int(time.time()) - CREDIT_LASTS_S
    till.books.give("old", key_hash(key), PRICE, long_ago)
    status = await till.http.get("/v1/credit", headers={"Authorization": f"Bearer {key}"})
    assert "expired" in status.json()["message"]
    answer = await till.rest(key)
    assert answer.status_code == 402
    assert answer.json()["error"]["details"]["credit_left"] == "$0"


# ------------------------------------------------------------------------ too little credit
async def test_too_little_credit_is_quoted_with_both_ways_to_pay(till: Till) -> None:
    offer = (await till.http.post("/v1/credit", json={"amount_usd": 3})).json()
    key = offer["credit_key"]
    waiting = await till.rest(key)  # not paid yet: the page it already has
    assert waiting.status_code == 402
    error = waiting.json()["error"]
    assert error["code"] == "not_enough_credit"
    assert "its payment has not arrived" in error["message"]
    assert error["details"]["payment_page"] == offer["payment_page"]
    assert len(till.moove.links) == 1
    # The x402 quote is there too, as on any unpaid call.
    quote = kit.payment_required(waiting)
    assert quote["accepts"][0]["amount"] == str(PRICE)

    for body in till.moove.pay(amount="0.01"):
        await till.http.post("/v1/credit/moove", content=body, headers=till.moove.signed(body))
    async with kit.mcp_over_http(till.app) as agent:
        told = await agent.call_tool("convert_to_parquet", {**FILE, "credit_key": key})
        assert told.is_error
        said = told.structured_content
        assert said is not None
        assert said["accepts"][0]["amount"] == str(PRICE)
        assert "$0.01 left" in said["error"]
        # A new page now, for what they bought last, on the same key.
        assert said["credit"]["amount"] == "$3"
        assert said["credit"]["payment_page"].endswith(f"#{key}")
        assert said["credit"]["payment_page"] != offer["payment_page"]
        again = await agent.call_tool("convert_to_parquet", {**FILE, "credit_key": key})
        assert again.structured_content is not None
        assert again.structured_content["credit"] == said["credit"], "one page, not one a call"
    assert len(till.moove.links) == 2
    assert till.left(key) == 10_000


async def test_free_credit_that_ran_out_asks_for_no_more_than_the_limit(till: Till) -> None:
    key = till.key(20_000_000)
    account = till.books.account(key_hash(key), int(time.time()))
    assert account is not None
    for _ in range(4):  # spend it in the books: 1,000 conversions would take a while
        hold = till.books.hold(key_hash(key), 5_000_000, "x", int(time.time()))
        assert hold is not None
        till.books.charge(hold, int(time.time()))
    short = await till.rest(key)
    assert short.json()["error"]["details"]["amount"] == "$5"


@pytest.mark.parametrize("another_open", [False, True])
async def test_nobody_is_asked_to_pay_again_while_a_payment_needs_a_person(
    till: Till, another_open: bool
) -> None:
    offer = (await till.http.post("/v1/credit", json={"amount_usd": 3})).json()
    paid = till.moove.links[-1]
    if another_open:  # a page made since, which nobody paid
        held = {"Authorization": f"Bearer {offer['credit_key']}"}
        await till.http.post("/v1/credit", json={"amount_usd": 2}, headers=held)
    links = len(till.moove.links)
    paid["token"]["address"] = "0x" + "00" * 20
    for body in till.moove.pay(paid["id"], amount="3000"):
        await till.http.post("/v1/credit/moove", content=body, headers=till.moove.signed(body))
    short = await till.rest(offer["credit_key"])
    assert short.status_code == 402
    assert kit.payment_required(short)["accepts"], "x402 still pays"
    error = short.json()["error"]
    assert "Do not pay again" in error["hint"]
    assert error["details"] == {
        "price": "$0.02",
        "credit_left": "$0",
        "payment_page": offer["payment_page"],
    }
    async with kit.mcp_over_http(till.app) as agent:
        told = await agent.call_tool(
            "convert_to_parquet", {**FILE, "credit_key": offer["credit_key"]}
        )
        assert told.structured_content is not None
        assert told.structured_content["credit"] == error["details"]
        assert "Do not pay again" in told.structured_content["error"]
    assert len(till.moove.links) == links, "no new link"


async def test_a_payment_marked_before_the_last_one_stops_nobody_from_buying(till: Till) -> None:
    offer = (await till.http.post("/v1/credit", json={"amount_usd": 3})).json()
    key = offer["credit_key"]
    till.moove.links[-1]["token"]["address"] = "0x" + "00" * 20
    for body in till.moove.pay():
        await till.http.post("/v1/credit/moove", content=body, headers=till.moove.signed(body))
    # In the same second, most likely: the last one is still told from the one before.
    bought = {"json": {"amount_usd": 2}, "headers": {"Authorization": f"Bearer {key}"}}
    second = (await till.http.post("/v1/credit", **bought)).json()
    for body in till.moove.pay(amount="0.01"):
        await till.http.post("/v1/credit/moove", content=body, headers=till.moove.signed(body))
    details = (await till.rest(key)).json()["error"]["details"]
    assert (details["credit_left"], details["amount"]) == ("$0.01", "$2")
    assert details["payment_page"] not in {offer["payment_page"], second["payment_page"]}


# Places for more paid calls at once than one caller may open links: each asks for its own.
@pytest.mark.parametrize("till", [{"max_concurrent_jobs": LINKS_PER_CALLER}], indirect=True)
async def test_calls_refused_at_once_leave_room_to_buy(
    till: Till, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each can open a payment link before it sees another's, and all count for the key."""
    key, asked, all_asked = till.key(1), 0, anyio.Event()
    create_link = till.credit._moove.create_link

    async def together(*link: Any) -> str:  # no link is there before each of them has asked
        nonlocal asked
        asked += 1
        if asked == LINKS_PER_CALLER:
            all_asked.set()
        with anyio.fail_after(10):
            await all_asked.wait()
        return str(await create_link(*link))

    monkeypatch.setattr(till.credit._moove, "create_link", together)
    short = await asyncio.gather(*(till.rest(key) for _ in range(LINKS_PER_CALLER + 3)))
    assert {answer.status_code for answer in short} == {402}
    assert len(till.moove.links) == LINKS_PER_CALLER, "or it would not test what it says"
    later = time.time() + 60
    monkeypatch.setattr(till.credit, "_clock", lambda: later)
    held = {"Authorization": f"Bearer {key}"}
    bought = await till.http.post("/v1/credit", json={"amount_usd": 1}, headers=held)
    assert bought.status_code == 200, bought.text


async def test_too_little_credit_while_moove_is_down_still_quotes_x402(till: Till) -> None:
    key = till.key(1)
    till.moove.status = 500
    short = await till.rest(key)
    assert short.status_code == 402
    assert kit.payment_required(short)["accepts"]
    assert "payment_page" not in short.json()["error"]["details"]
    assert "x402" in short.json()["error"]["hint"]


async def test_a_short_call_can_be_paid_with_x402_instead(
    till: Till, facilitator: kit.FakeFacilitator
) -> None:
    """The 402 for too little credit is a quote the x402 client pays by itself."""
    key = till.key(1)
    answer = await till.h.paying.post(
        "/v1/convert", json=FILE, headers={"Authorization": f"Bearer {key}"}
    )
    assert answer.status_code == 200, answer.text
    assert len(facilitator.settled) == 1
    assert "aimart-credit-charged" not in answer.headers
    assert till.left(key) == 1


async def test_a_signed_payment_goes_before_the_credit(
    till: Till, facilitator: kit.FakeFacilitator
) -> None:
    key = till.key(5_000_000)
    async with kit.mcp_over_http(till.app) as agent:
        quote = await agent.call_tool("convert_to_parquet", FILE)
        assert quote.structured_content is not None
        assert "buy_credit" in quote.structured_content["error"]
        wallet = kit.paying_client(network=kit.BASE_MAINNET)
        meta = await kit.mcp_payment_meta(wallet, quote.structured_content)
        done = await agent.call_tool("convert_to_parquet", {**FILE, "credit_key": key}, meta=meta)
    assert not done.is_error, done.content
    assert len(facilitator.settled) == 1
    assert till.left(key) == 5_000_000


async def test_a_signed_payment_goes_before_the_credit_on_rest_too(
    till: Till, facilitator: kit.FakeFacilitator
) -> None:
    from x402 import parse_payment_required

    key = till.key(5_000_000)
    quote = kit.payment_required(await till.http.post("/v1/convert", json=FILE))
    wallet = kit.paying_client(network=kit.BASE_MAINNET)
    signed = await wallet.create_payment_payload(parse_payment_required(quote))
    paid = signed.model_dump_json(by_alias=True, exclude_none=True).encode()
    answer = await till.http.post(
        "/v1/convert",
        json=FILE,
        headers={"Authorization": f"Bearer {key}", "PAYMENT-SIGNATURE": kit.b64(paid)},
    )
    assert answer.status_code == 200, answer.text
    assert len(facilitator.settled) == 1
    assert "aimart-credit-charged" not in answer.headers
    assert till.left(key) == 5_000_000


async def test_another_service_s_token_is_not_a_payment(till: Till) -> None:
    quote = await till.http.post("/v1/convert", json=FILE, headers={"Authorization": "Bearer abc"})
    assert quote.status_code == 402
    assert kit.payment_required(quote)["accepts"]


# ------------------------------------------------------------------------ what the owner sees
async def test_each_outcome_is_counted_once_under_its_own_name(till: Till) -> None:
    key = till.key(PRICE)
    await till.rest(key, BROKEN)
    await till.rest(key, {"nope": 1})
    await till.rest(key)
    await till.rest(key)
    await till.rest(new_key())
    counted = till.app.state.service.demand.snapshot()["payments"]["rest:POST /v1/convert"]
    assert counted == {
        "not charged: http_422": 1,
        "not charged: invalid_request": 1,
        "paid with credit": 1,
        "refused: not_enough_credit": 1,
        "refused: credit_key_refused": 1,
    }
