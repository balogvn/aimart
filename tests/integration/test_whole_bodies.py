"""A request is taken in once all of its body is here (``WholeBodyMiddleware``).

The app's memory is planned for a few large requests at once, and a host may run many more. A body
waits outside the app, on disk, until it is whole. Then it goes in, large ones and paid calls, whose
answers are held until they are settled and sent, a few at a time.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import random
import time
from tempfile import SpooledTemporaryFile
from typing import TYPE_CHECKING, Any

import pytest
from starlette.requests import Request
from x402 import parse_payment_required

import aimart_testkit as kit
from aimart_parquet.api import middleware
from aimart_parquet.api.middleware import WholeBodyMiddleware
from aimart_parquet.payments import ClientDisconnected, carries_payment
from aimart_parquet.payments.mcp_gate import PAYMENT_META_KEY

if TYPE_CHECKING:
    from collections.abc import Callable

    from starlette.types import ASGIApp, Message, Receive, Scope, Send
    from x402.schemas import SettleResponse

    from aimart_parquet.config import Settings

pytestmark = pytest.mark.anyio

PLACES = middleware.places_for(2)  # of the default settings
SMALL = b'{"url":"https://example.com/a.csv"}'
LARGE = b" " * (middleware.LARGE_BODY + 1)
CONVERT = {"content_base64": kit.b64(b"a,b\n1,2\n3,4\n"), "filename": "x.csv"}


class Call:
    """One request, whose body comes as the test sends it."""

    def __init__(
        self,
        app: ASGIApp,
        path: str = "/v1/convert",
        method: str = "POST",
        headers: dict[str, str] | None = None,
    ) -> None:
        self._coming: asyncio.Queue[Message] = asyncio.Queue()
        self.sent: list[Message] = []
        headers = {"host": "test", "content-type": "application/json", **(headers or {})}
        scope = {"type": "http", "method": method, "path": path, "raw_path": path.encode()}
        scope |= {"headers": [(k.encode(), v.encode()) for k, v in headers.items()]}
        scope |= {"query_string": b"", "scheme": "http", "http_version": "1.1", "root_path": ""}
        scope |= {"client": ("127.0.0.1", 1), "server": ("test", 80), "asgi": {"version": "3.0"}}
        self.task = asyncio.ensure_future(self._run(app, scope))

    async def _run(self, app: ASGIApp, scope: Scope) -> None:
        async def send(message: Message) -> None:
            self.sent.append(message)

        await app(scope, self._coming.get, send)

    def body(self, piece: bytes, *, more: bool = False) -> Call:
        self._coming.put_nowait({"type": "http.request", "body": piece, "more_body": more})
        return self

    def leave(self) -> Call:
        self._coming.put_nowait({"type": "http.disconnect"})
        return self

    async def answer(self) -> tuple[int, Any]:
        await asyncio.wait_for(asyncio.shield(self.task), 20)
        whole = b"".join(m.get("body", b"") for m in self.sent[1:])
        return self.sent[0]["status"], json.loads(whole or b"null")


class Inside:
    """An app that reads its body, then stays until the test lets it out."""

    def __init__(self) -> None:
        self.bodies: list[bytes] = []
        self.after: list[str] = []
        self.now = self.most = 0
        self.out = asyncio.Event()
        self.out.set()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.now += 1
        self.most = max(self.most, self.now)
        try:
            body, more = b"", scope["method"] == "POST"
            while more:
                message = await receive()
                assert message["type"] == "http.request"
                body, more = body + message["body"], message["more_body"]
            self.bodies.append(body)
            await self.out.wait()
            if body == b"and then?":
                self.after.append((await receive())["type"])
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"{}"})
        finally:
            self.now -= 1


def message(arguments: dict[str, Any], meta: Any = None, tool: Any = "convert_to_parquet") -> bytes:
    params = {"name": tool, "arguments": arguments}
    params |= {"_meta": meta} if meta else {}
    whole = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    return json.dumps(whole).encode()


async def signed(h: kit.AppHarness, path: str) -> dict[str, str]:
    """The header that pays for one call of ``path``."""
    quote = await h.http.post(path, json={})
    required = parse_payment_required(base64.b64decode(quote.headers["payment-required"]))
    payload = await kit.paying_client().create_payment_payload(required)
    return {"payment-signature": kit.b64(payload.model_dump_json(by_alias=True).encode())}


async def paying_meta(h: kit.AppHarness) -> dict[str, Any]:
    """What pays for one call of ``convert_to_parquet`` over MCP."""
    async with kit.mcp_over_http(h.app) as client:
        quote = await client.call_tool("convert_to_parquet", CONVERT)
    return await kit.mcp_payment_meta(kit.paying_client(), quote.structured_content or {})


def counted(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """Where a paid call came and what became of it, as the owner's report counts them."""
    signals = [r.__dict__ for r in caplog.records if r.name == "aimart.demand"]
    return [(r["surface"], r["outcome"]) for r in signals if r.get("kind") == "payment"]


async def until(true: Any) -> None:
    async with asyncio.timeout(20):
        while not true():  # noqa: ASYNC110 - no event exists
            await asyncio.sleep(0.002)


# ------------------------------------------------------------------- what the app is given
SIZES = {
    "none": 0,
    "one byte": 1,
    "all in memory": middleware.IN_MEMORY,
    "on disk": middleware.IN_MEMORY + 1,
    "one piece": middleware.PIECE_BYTES,
    "four pieces": 3 * middleware.PIECE_BYTES + 7,
}


@pytest.mark.parametrize("size", SIZES.values(), ids=SIZES)
async def test_the_app_is_given_the_whole_body_unchanged_and_not_before(size: int) -> None:
    rnd = random.Random(size)
    content = rnd.randbytes(size)
    cuts = [0, *sorted(rnd.randrange(size + 1) for _ in range(9)), size]
    inside = Inside()
    call = Call(WholeBodyMiddleware(inside))
    for i, start in enumerate(cuts[:-1]):
        assert inside.most == 0
        call.body(content[start : cuts[i + 1]], more=i < len(cuts) - 2)
        await asyncio.sleep(0.005)
    assert await call.answer() == (200, {})
    assert inside.bodies == [content]


@pytest.mark.parametrize("paid", [False, True], ids=["unpaid", "paid"])
async def test_what_comes_after_the_body_is_what_the_client_does_next(paid: bool) -> None:
    # How the app hears that a caller has left: before settling, it asks. For a paid call the
    # door has listened too, while it asked for a place.
    inside = Inside()
    door = WholeBodyMiddleware(inside, paying=pays)
    call = Call(door, headers=PAID if paid else {}).body(b"and then?")
    await until(lambda: inside.bodies)
    await asyncio.sleep(0.05)
    assert not inside.after  # it waits, as it would on the client itself
    call.leave()
    assert await call.answer() == (200, {})
    assert inside.after == ["http.disconnect"]


@pytest.mark.parametrize("method", ["GET", "HEAD", "PUT", "DELETE"])
async def test_a_request_whose_body_nobody_reads_does_not_wait_for_it(method: str) -> None:
    inside = Inside()
    call = Call(WholeBodyMiddleware(inside), method=method).body(b"{", more=True)
    assert await call.answer() == (200, {})


async def test_a_body_over_the_limit_is_refused_before_it_is_whole(
    paid_app: kit.AppHarness,
) -> None:
    call = Call(paid_app.app, "/v1/feedback")
    for _ in range(3):  # its length is not declared, and it does not end
        call.body(b"x" * (middleware.SMALL_BODY_LIMIT // 2), more=True)
    status, body = await call.answer()
    assert (status, body["error"]["code"]) == (413, "input_too_large")


async def test_a_body_waits_on_disk_and_no_longer_than_until_it_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Many wait at once, so none may wait in memory. On a host whose disk is memory, a copy kept
    # after the app has read the body would hold it twice.
    spools: list[Any] = []

    class Spool(SpooledTemporaryFile[bytes]):
        def __init__(self, max_size: int) -> None:
            super().__init__(max_size=max_size)
            spools.append(self)

    monkeypatch.setattr(middleware, "SpooledTemporaryFile", Spool)
    inside = Inside()
    inside.out.clear()
    door = WholeBodyMiddleware(inside)
    calls = [Call(door).body(content) for content in (SMALL, LARGE)]
    await until(lambda: len(inside.bodies) == 2)
    assert [spool._rolled for spool in spools] == [False, True]
    assert [spool.closed for spool in spools] == [True, True]
    inside.out.set()
    assert [await call.answer() for call in calls] == [(200, {})] * 2


async def test_a_client_that_leaves_before_its_body_is_whole_calls_nothing() -> None:
    inside = Inside()
    door = WholeBodyMiddleware(inside)
    status, body = await Call(door).body(SMALL, more=True).leave().answer()
    assert (status, body["error"]["message"]) == (400, "The body did not arrive whole.")
    assert inside.most == 0


# ------------------------------------------------------------------- bodies that take their time
@pytest.mark.parametrize("path", ["/v1/convert", "/mcp"])
async def test_a_body_has_so_long_to_arrive(path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(middleware, "ARRIVE_S", 0.1)
    inside = Inside()
    status, body = await Call(WholeBodyMiddleware(inside), path).body(SMALL, more=True).answer()
    error = body["error"]
    if path == "/mcp":  # of an answer over 399 a client shows its caller nothing but this text
        assert (body["jsonrpc"], body["id"]) == ("2.0", None)
        assert error["message"] == f"{error['data']['message']} {error['data']['hint']}"
        error = error["data"]
    assert (status, error["code"]) == (408, "timeout")
    assert error["message"] == "The body took too long to arrive."
    assert "not charged" in error["hint"]
    assert inside.most == 0


async def test_when_too_many_take_their_time_the_slowest_is_let_go(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(middleware, "PROMPT_S", 0.05)
    monkeypatch.setattr(middleware, "MAX_SLOW", 2)
    inside = Inside()
    door = WholeBodyMiddleware(inside)
    fast = Call(door).body(b"x" * 9_000, more=True)
    slow = Call(door).body(b"x" * 10, more=True)
    await until(lambda: len(door._slow) == 2)
    assert not slow.task.done()  # there is room for two
    third = Call(door).body(b"x" * 6_000, more=True)
    status, body = await slow.answer()
    assert (status, body["error"]["code"]) == (503, "busy")  # not that it took too long
    # The others are not touched, and are served once their bodies are here.
    assert not fast.task.done()
    assert not third.task.done()
    assert await fast.body(b"y").answer() == (200, {})
    assert await third.body(b"y").answer() == (200, {})
    assert door._slow == set()


async def test_of_many_that_take_their_time_the_fastest_stay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(middleware, "PROMPT_S", 0.05)
    monkeypatch.setattr(middleware, "MAX_SLOW", 4)
    door = WholeBodyMiddleware(Inside())
    sizes = [500, 8_000, 1_000, 64_000, 2_000, 32_000, 250, 16_000]  # so far, of each
    calls = {size: Call(door).body(b"x" * size, more=True) for size in sizes}
    await until(lambda: sum(call.task.done() for call in calls.values()) == 4)
    assert sorted(size for size in sizes if not calls[size].task.done()) == sorted(sizes)[4:]
    for size in sorted(sizes)[4:]:
        assert await calls[size].body(b"y").answer() == (200, {})


async def test_it_is_the_speed_that_counts_not_what_has_come(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A large upload that has run for a while has brought more than a quick one just begun.
    monkeypatch.setattr(middleware, "PROMPT_S", 0.05)
    monkeypatch.setattr(middleware, "MAX_SLOW", 1)
    door = WholeBodyMiddleware(Inside())
    old = Call(door).body(b"x" * 3_000, more=True)
    await until(lambda: door._slow)
    await asyncio.sleep(0.95)  # 3,000 bytes in a second
    quick = Call(door).body(b"x" * 2_500, more=True)  # 2,500 in the first 0.05 s
    assert (await old.answer())[0] == 503
    assert await quick.body(b"y").answer() == (200, {})


async def test_a_body_that_is_here_at_once_is_never_one_of_the_slow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(middleware, "PROMPT_S", 0.05)
    monkeypatch.setattr(middleware, "MAX_SLOW", 0)
    inside = Inside()
    inside.out.clear()
    door = WholeBodyMiddleware(inside)
    calls = [Call(door).body(SMALL) for _ in range(5)]
    await until(lambda: inside.now == 5)
    await asyncio.sleep(0.1)  # its call may take as long as it takes
    inside.out.set()
    assert [await call.answer() for call in calls] == [(200, {})] * 5


async def test_a_request_that_is_over_is_not_one_of_the_slow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Counted all the same, those that were quick would push out others for as long as they stay.
    monkeypatch.setattr(middleware, "PROMPT_S", 0.05)
    door = WholeBodyMiddleware(Inside())
    assert await Call(door).body(SMALL).answer() == (200, {})
    assert (await Call(door).body(SMALL, more=True).leave().answer())[0] == 400
    await asyncio.sleep(0.15)
    assert door._slow == set()


async def test_quotes_go_out_while_many_bodies_are_on_their_way(
    paid_app: kit.AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(middleware, "PROMPT_S", 0.05)
    whole = json.dumps(CONVERT).encode()
    coming = [Call(paid_app.app).body(whole[:i], more=True) for i in range(1, 41)]
    await until(lambda: sum(call.task.done() for call in coming) == 40 - middleware.MAX_SLOW)
    quote = await paid_app.http.post("/v1/convert", json=CONVERT)
    sold = await paid_app.paying.post("/v1/convert", json=CONVERT)
    assert (quote.status_code, sold.status_code) == (402, 200)
    # Those who are still there get their own once the rest has come.
    statuses = []
    for i, call in enumerate(coming, start=1):
        if not call.task.done():
            call.body(whole[i:])
        statuses.append((await call.answer())[0])
    assert (statuses.count(402), statuses.count(503)) == (middleware.MAX_SLOW, 8)


# ------------------------------------------------------------------- large bodies
async def test_large_bodies_go_in_a_few_at_a_time_and_small_ones_pass_them() -> None:
    inside = Inside()
    inside.out.clear()
    door = WholeBodyMiddleware(inside)
    large = [Call(door).body(LARGE) for _ in range(PLACES + 2)]
    await until(lambda: inside.now == PLACES)
    small = Call(door).body(SMALL)
    await until(lambda: SMALL in inside.bodies)
    await asyncio.sleep(0.05)
    assert inside.now == PLACES + 1
    inside.out.set()
    assert await small.answer() == (200, {})
    assert [await call.answer() for call in large] == [(200, {})] * len(large)
    assert inside.most == PLACES + 1
    assert door._places.borrowed_tokens == 0


async def test_a_body_of_the_size_that_is_not_yet_large_takes_no_place() -> None:
    inside = Inside()
    inside.out.clear()
    door = WholeBodyMiddleware(inside)
    calls = [Call(door).body(LARGE[1:]) for _ in range(PLACES + 1)]
    await until(lambda: inside.now == PLACES + 1)
    inside.out.set()
    assert [await call.answer() for call in calls] == [(200, {})] * len(calls)


@pytest.mark.parametrize("path", ["/v1/convert", "/mcp"])
async def test_a_large_body_that_gets_no_place_is_refused_uncharged(
    path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(middleware, "PLACE_WAIT_S", 0.1)
    inside = Inside()
    inside.out.clear()
    door = WholeBodyMiddleware(inside)
    first = [Call(door).body(LARGE) for _ in range(PLACES)]
    await until(lambda: inside.now == PLACES)
    status, body = await Call(door, path).body(LARGE).answer()
    error = body["error"]["data"] if path == "/mcp" else body["error"]
    assert (status, error["code"]) == (503, "busy")
    assert error["hint"] == "Retry in a few seconds; you were not charged."
    inside.out.set()
    assert [await call.answer() for call in first] == [(200, {})] * len(first)
    assert await Call(door).body(LARGE).answer() == (200, {})  # and there is room again
    assert door._places.borrowed_tokens == 0


async def test_a_body_that_took_its_time_has_only_the_rest_to_wait_for_a_place(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The host's clock runs from the request's first line: one let in after a long upload and a
    # long wait could be charged for an answer that comes too late.
    monkeypatch.setattr(middleware, "ARRIVE_S", 3.0)
    monkeypatch.setattr(middleware, "PLACE_WAIT_S", 20.0)
    inside = Inside()
    inside.out.clear()
    door = WholeBodyMiddleware(inside)
    first = [Call(door).body(LARGE) for _ in range(PLACES)]
    await until(lambda: inside.now == PLACES)
    late = Call(door).body(LARGE, more=True)
    await asyncio.sleep(1.0)
    began = time.monotonic()
    status, body = await late.body(b"").answer()
    assert (status, body["error"]["code"]) == (503, "busy")
    assert time.monotonic() - began < 10
    inside.out.set()
    assert [await call.answer() for call in first] == [(200, {})] * len(first)


async def test_only_so_many_large_bodies_wait_for_a_place(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(middleware, "MAX_WAITING", 1)
    inside = Inside()
    inside.out.clear()
    door = WholeBodyMiddleware(inside)
    first = [Call(door).body(LARGE) for _ in range(PLACES + 1)]
    await until(lambda: door._places.statistics().tasks_waiting == 1)
    assert (await Call(door).body(LARGE).answer())[0] == 503  # at once: the first still waits
    assert not any(call.task.done() for call in first)
    inside.out.set()
    assert [await call.answer() for call in first] == [(200, {})] * len(first)


async def test_one_that_leaves_while_it_waits_makes_room_for_another(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(middleware, "MAX_WAITING", 1)
    inside = Inside()
    inside.out.clear()
    door = WholeBodyMiddleware(inside)
    first = [Call(door).body(LARGE) for _ in range(PLACES)]
    await until(lambda: inside.now == PLACES)
    gone = Call(door).body(LARGE)
    await until(lambda: door._places.statistics().tasks_waiting == 1)
    status, body = await gone.leave().answer()
    assert (status, body["error"]["code"]) == (
        ClientDisconnected.http_status,
        "client_disconnected",
    )
    stays = Call(door).body(LARGE)
    await until(lambda: door._places.statistics().tasks_waiting == 1)
    inside.out.set()
    assert [await call.answer() for call in [*first, stays]] == [(200, {})] * (PLACES + 1)
    assert len(inside.bodies) == PLACES + 1
    assert door._places.borrowed_tokens == 0


async def test_one_that_has_left_is_given_no_place() -> None:
    inside = Inside()
    door = WholeBodyMiddleware(inside, paying=pays)
    for headers, body in ((PAID, SMALL), ({}, LARGE)):
        call = Call(door, headers=headers).body(body).leave()
        assert (await call.answer())[0] == 499
    assert inside.most == 0
    assert door._places.borrowed_tokens == 0


async def test_only_a_caller_that_leaves_loses_its_turn() -> None:
    # Whatever else a host says once the body is whole.
    inside = Inside()
    call = Call(WholeBodyMiddleware(inside, paying=pays), headers=PAID).body(SMALL).body(b"")
    assert await call.answer() == (200, {})


async def test_a_call_that_fails_gives_its_place_back() -> None:
    async def fails(scope: Scope, receive: Receive, send: Send) -> None:
        msg = "synthetic"
        raise RuntimeError(msg)

    door = WholeBodyMiddleware(fails)
    for _ in range(PLACES + 1):
        with pytest.raises(RuntimeError, match="synthetic"):
            await Call(door).body(LARGE).answer()
    assert door._places.borrowed_tokens == 0


# ------------------------------------------------------------------- paid calls
MCP = {"accept": "application/json, text/event-stream"}
PAID = {"payment-signature": "cGFpZA=="}


def pays(scope: Scope) -> bool:
    return carries_payment(Request(scope))


class SlowFacilitator(kit.FakeFacilitator):
    """It settles nothing until the test lets it."""

    def __init__(self) -> None:
        super().__init__()
        self.settling = 0
        self.go_on = asyncio.Event()

    async def settle(self, payload: Any, requirements: Any) -> SettleResponse:
        self.settling += 1
        await self.go_on.wait()
        return await super().settle(payload, requirements)


async def paid_convert(h: kit.AppHarness, how: str) -> tuple[str, dict[str, str], bytes, str]:
    """A paid call: its address, headers and body, and where the owner's report counts it."""
    if how == "rest":
        sent = json.dumps(CONVERT).encode()
        return "/v1/convert", await signed(h, "/v1/convert"), sent, "rest:POST /v1/convert"
    return "/mcp", MCP, message(CONVERT, await paying_meta(h)), "mcp:convert_to_parquet"


async def test_paid_calls_go_in_a_few_at_a_time_and_quotes_pass_them() -> None:
    inside = Inside()
    inside.out.clear()
    door = WholeBodyMiddleware(inside, paying=pays)
    paid = [Call(door, headers=PAID).body(SMALL) for _ in range(PLACES + 3)]
    await until(lambda: inside.now == PLACES)
    quotes = [Call(door).body(b"{}") for _ in range(20)]
    await until(lambda: inside.bodies.count(b"{}") == 20)
    await asyncio.sleep(0.05)
    assert inside.bodies.count(SMALL) == PLACES
    inside.out.set()
    assert [await call.answer() for call in [*paid, *quotes]] == [(200, {})] * 27
    assert door._places.borrowed_tokens == 0


async def test_a_large_body_that_pays_takes_one_place() -> None:
    inside = Inside()
    inside.out.clear()
    door = WholeBodyMiddleware(inside, paying=pays)
    calls = [Call(door, headers=PAID).body(LARGE) for _ in range(PLACES)]
    await until(lambda: inside.now == PLACES)
    inside.out.set()
    assert [await call.answer() for call in calls] == [(200, {})] * len(calls)
    assert door._places.borrowed_tokens == 0


async def test_a_large_message_that_pays_takes_one_place(paid_app: kit.AppHarness) -> None:
    rows = b"".join(b"%d,Lagos\n" % i for i in range(middleware.LARGE_BODY // 8))
    arguments = {"content_base64": kit.b64(b"id,city\n" + rows), "filename": "x.csv"}
    paid = message(arguments, await paying_meta(paid_app))
    assert len(paid) > middleware.LARGE_BODY
    for _ in range(PLACES + 1):
        status, body = await Call(paid_app.app, "/mcp", headers=MCP).body(paid).answer()
        assert (status, body["result"]["isError"]) == (200, False)


def test_the_door_looks_for_a_payment_where_the_gate_reads_it() -> None:
    assert middleware.PAYMENT_META_KEY == PAYMENT_META_KEY


NOTHING_PAID = {"x402/payment": None}


@pytest.mark.parametrize(
    ("meta", "tool"),
    [
        ("x402/payment", "convert_to_parquet"),
        (["x402/payment"], "convert_to_parquet"),
        (5, "convert_to_parquet"),
        (NOTHING_PAID, "convert_to_parquet"),
        ({"x402/payment": {"x402Version": 2}}, 7),
    ],
    ids=["a text", "a list", "a number", "nothing paid", "no tool's name"],
)
async def test_a_message_that_pays_for_no_tool_is_the_sdks_to_answer(
    meta: Any, tool: Any, paid_app: kit.AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(middleware, "MAX_WAITING", -1)  # whoever asks for a place is refused
    sent = message(CONVERT, meta, tool)
    status, body = await Call(paid_app.app, "/mcp", headers=MCP).body(sent).answer()
    assert status == 200
    if meta is NOTHING_PAID:
        assert body["result"]["isError"]  # the price
    else:
        assert body["error"]["code"] == -32602


@pytest.mark.parametrize("how", ["rest", "mcp"])
async def test_an_answer_keeps_its_place_until_it_is_settled_and_sent(
    how: str,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Up to 64 MB each, they would fill the instance's memory while a facilitator takes its
    time. Whoever finds no place in time is not charged, and a quote waits for none of them."""
    monkeypatch.setattr(middleware, "PLACE_WAIT_S", 2.0)
    facilitator = SlowFacilitator()
    async with kit.running_app(settings, facilitator=facilitator) as h:
        path, headers, paid, surface = await paid_convert(h, how)
        free = paid if how == "rest" else message(CONVERT)
        unpaid = {k: v for k, v in headers.items() if k != "payment-signature"}
        calls = [Call(h.app, path, headers=headers).body(paid) for _ in range(PLACES)]
        await until(lambda: facilitator.settling == PLACES)
        fifth = Call(h.app, path, headers=headers).body(paid)
        # Meanwhile a price is quoted at the same address.
        status, _ = await Call(h.app, path, headers=unpaid).body(free).answer()
        assert status == (402 if how == "rest" else 200)
        assert not fifth.task.done()
        with caplog.at_level(logging.INFO, logger="aimart.demand"):
            status, body = await fifth.answer()
        error = body["error"] if how == "rest" else body["error"]["data"]
        assert (status, error["code"]) == (503, "busy")
        # Counted, as every paid call is: it is a sale that was missed.
        assert counted(caplog) == [(surface, "not charged: busy")]
        facilitator.go_on.set()
        assert [(await call.answer())[0] for call in calls] == [200] * PLACES
        assert (len(facilitator.verified), len(facilitator.settled)) == (PLACES, PLACES)
        # And there is room again.
        assert (await Call(h.app, path, headers=headers).body(paid).answer())[0] == 200


@pytest.mark.parametrize("how", ["rest", "mcp"])
async def test_a_paying_caller_that_leaves_while_it_waits_is_neither_run_nor_charged(
    how: str, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    """Over MCP nothing asks later whether it is still there, and it would be charged."""
    facilitator = SlowFacilitator()
    async with kit.running_app(settings, facilitator=facilitator) as h:
        path, headers, paid, surface = await paid_convert(h, how)
        calls = [Call(h.app, path, headers=headers).body(paid) for _ in range(PLACES)]
        await until(lambda: facilitator.settling == PLACES)
        waits = Call(h.app, path, headers=headers).body(paid)
        await asyncio.sleep(0.1)
        assert not waits.task.done()
        with caplog.at_level(logging.INFO, logger="aimart.demand"):
            status, _ = await waits.leave().answer()  # at once, while the others still settle
        assert status == ClientDisconnected.http_status
        assert counted(caplog) == [(surface, f"not charged: {ClientDisconnected.code}")]
        facilitator.go_on.set()
        assert [(await call.answer())[0] for call in calls] == [200] * PLACES
    assert (len(facilitator.verified), len(facilitator.settled)) == (PLACES, PLACES)


async def test_more_job_slots_make_more_places(make_settings: Callable[..., Settings]) -> None:
    # With places for 4 only, a deployment told to run 3 jobs at once would seldom have a third.
    assert [middleware.places_for(jobs) for jobs in (0, 1, 2, 3, 8)] == [4, 4, 4, 6, 16]
    facilitator = SlowFacilitator()
    async with kit.running_app(make_settings(max_concurrent_jobs=3), facilitator=facilitator) as h:
        path, headers, paid, _ = await paid_convert(h, "rest")
        calls = [Call(h.app, path, headers=headers).body(paid) for _ in range(8)]
        await until(lambda: facilitator.settling == 6)
        await asyncio.sleep(0.1)
        assert facilitator.settling == 6
        facilitator.go_on.set()
        assert [(await call.answer())[0] for call in calls] == [200] * 8


async def test_only_paid_calls_that_are_refused_are_counted(
    paid_app: kit.AppHarness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(middleware, "ARRIVE_S", 0.1)
    slow = message(CONVERT)[:9]
    whole = json.dumps(CONVERT).encode()
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        for path in ("/v1/convert", "/v1/verify", "/mcp", "/v1/nothing-here"):
            for headers in ({}, PAID):
                call = Call(paid_app.app, path, headers=headers).body(slow, more=True)
                assert (await call.answer())[0] == 408
        # A call cut short was counted before a request had to be whole, and still is.
        call = Call(paid_app.app, headers=PAID).body(slow, more=True).leave()
        assert (await call.answer())[0] == 400
        assert (await Call(paid_app.app, headers=PAID).body(whole).leave().answer())[0] == 499
        # A tool is counted by its name only if it is one.
        monkeypatch.setattr(middleware, "MAX_WAITING", -1)
        for tool in ("inspect_parquet", "no_such_tool"):
            sent = message(CONVERT, {"x402/payment": {"x402Version": 2}}, tool)
            assert (await Call(paid_app.app, "/mcp", headers=MCP).body(sent).answer())[0] == 503
    assert counted(caplog) == [
        ("rest:POST /v1/convert", "not charged: timeout"),
        ("rest:POST /v1/convert", "not charged: invalid_request"),
        ("rest:POST /v1/convert", "not charged: client_disconnected"),
        ("mcp:inspect_parquet", "not charged: busy"),
    ]


async def test_without_payments_a_small_call_needs_no_place(
    free_app: kit.AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(middleware, "MAX_WAITING", 0)
    calls = [Call(free_app.app, headers=PAID).body(json.dumps(CONVERT).encode()) for _ in range(8)]
    assert [(await call.answer())[0] for call in calls] == [200] * 8


@pytest.mark.parametrize("padding", [0, middleware.LARGE_BODY], ids=["small", "large"])
async def test_twenty_files_sent_at_once_are_all_converted(
    padding: int, paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    # More than there are job slots, and than large bodies go in at a time.
    rows = b"".join(b"%d,Lagos\n" % i for i in range(padding // 8 or 2))
    body = {"content_base64": kit.b64(b"id,city\n" + rows), "filename": "x.csv"}
    assert (len(json.dumps(body)) > middleware.LARGE_BODY) == bool(padding)
    answers = await asyncio.gather(
        *(paid_app.paying.post("/v1/convert", json=body) for _ in range(20))
    )
    assert [a.status_code for a in answers] == [200] * 20
    assert len(facilitator.settled) == 20


# ------------------------------------------------------------------- upload forms
UPLOAD = "/v1/convert/upload"
FORM = {"content-type": "multipart/form-data; boundary=cut"}
FILE = b'--cut\r\nContent-Disposition: form-data; name="file"; filename="x.csv"\r\n\r\n'


def field(name: str, value: str) -> bytes:
    return f'--cut\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()


async def test_an_upload_gets_its_price_before_all_of_the_file_has_come(
    paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    """Many clients stop sending once they have an answer, and the file may be 50 MB."""
    for options, status in (('{"format": "csv"}', 402), ("{", 400)):
        call = Call(paid_app.app, UPLOAD, headers=FORM)
        call.body(field("options", options) + FILE, more=True)
        for _ in range(3):  # and its end does not come
            call.body(b"1,2\n" * (middleware.PIECE_BYTES // 4), more=True)
        assert (await call.answer())[0] == status, options
    # One that pays would be verified next, so that has to be here.
    call = Call(paid_app.app, UPLOAD, headers={**FORM, **await signed(paid_app, "/v1/convert")})
    call.body(FILE + b"a,b\n", more=True).body(b"1,2\n" * 700_000, more=True)
    await asyncio.sleep(0.2)
    assert not call.task.done()
    assert (await call.leave().answer())[0] == 400
    assert not facilitator.verified


async def test_the_start_of_a_form_is_all_that_its_price_takes(paid_app: kit.AppHarness) -> None:
    # The longest that is read: a field that begins just inside the first 1 MiB and is too long.
    begins = field("options", " " * (3 * middleware.PIECE_BYTES))
    file = FILE + b"1" * (middleware.PEEK_BYTES - len(FILE) - 80) + b"\r\n"
    assert len(file) + len(field("options", "")) < middleware.PEEK_BYTES
    call = Call(paid_app.app, UPLOAD, headers=FORM)
    status, body = await call.body((file + begins)[: middleware.FORM_START], more=True).answer()
    assert status == 400
    assert "Form field 'options' is larger than 1024 KB" in json.dumps(body, ensure_ascii=False)


async def test_an_unpaid_form_goes_in_with_its_start_and_the_rest_follows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(middleware, "FORM_START", 100)
    inside = Inside()
    door = WholeBodyMiddleware(inside, paying=pays, quoted_forms=("/form",))
    call = Call(door, "/form").body(b"a" * 60, more=True)
    await asyncio.sleep(0.05)
    assert inside.now == 0
    call.body(b"b" * 60, more=True)
    await until(lambda: inside.now == 1)
    assert await call.body(b"c" * 60, more=True).body(b"d").answer() == (200, {})
    assert inside.bodies == [b"a" * 60 + b"b" * 60 + b"c" * 60 + b"d"]
    # Of one that pays, and of any other request, all has to be here.
    for path, headers in (("/form", PAID), ("/v1/convert", {})):
        call = Call(door, path, headers=headers).body(b"a" * 200, more=True)
        await asyncio.sleep(0.05)
        assert inside.now == 0, path
        assert await call.body(b"b").answer() == (200, {})


async def test_a_large_unpaid_form_needs_a_place_too() -> None:
    # What is read of it is up to 2 MB, in memory.
    inside = Inside()
    inside.out.clear()
    door = WholeBodyMiddleware(inside, quoted_forms=("/form",))
    calls = [Call(door, "/form").body(LARGE) for _ in range(PLACES + 2)]
    await until(lambda: inside.now == PLACES)
    await asyncio.sleep(0.05)
    assert inside.now == PLACES
    inside.out.set()
    assert [await call.answer() for call in calls] == [(200, {})] * len(calls)


async def test_what_comes_of_a_form_while_it_waits_for_a_place_is_not_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The door listens meanwhile, to hear whether the caller leaves.
    monkeypatch.setattr(middleware, "FORM_START", len(LARGE))
    inside = Inside()
    inside.out.clear()
    door = WholeBodyMiddleware(inside, quoted_forms=("/form",))
    first = [Call(door).body(LARGE) for _ in range(PLACES)]
    await until(lambda: inside.now == PLACES)
    waits = Call(door, "/form").body(LARGE, more=True)
    await until(lambda: door._places.statistics().tasks_waiting == 1)
    for piece in (b"a", b"b", b"c"):
        waits.body(piece, more=True)
        await asyncio.sleep(0.01)
    inside.out.set()
    assert await waits.body(b"d").answer() == (200, {})
    assert inside.bodies[-1] == LARGE + b"abcd"
    assert [await call.answer() for call in first] == [(200, {})] * PLACES


async def test_a_body_sent_to_the_health_check_is_rate_limited(
    make_settings: Callable[..., Settings],
) -> None:
    # Hosts ask for it as often as they like, but with no body, and one of those is waited for.
    async with kit.running_app(make_settings(rate_limit_per_minute=2), paid=False) as h:
        assert [(await h.http.get("/health")).status_code for _ in range(5)] == [200] * 5
        assert 429 not in [(await h.http.head("/health")).status_code for _ in range(5)]
        sent = [(await h.http.post("/health", content=b"{}")).status_code for _ in range(3)]
        assert sent == [405, 405, 429]
        assert (await h.http.get("/health")).status_code == 200
