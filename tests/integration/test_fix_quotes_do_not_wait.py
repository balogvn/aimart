"""A price quote does not wait for facilitators it can do without.

2026-12-30, the live service: 12 of the day's 3,755 quotes took 10 s and 218 more took 0.4 s
or longer, where the others took 0.085 s. Each of them had run a retry round: while a
facilitator is skipped, one quote every ``RETRY_SKIPPED_S`` asked them all for GET /supported
again and waited for the slowest. xpay failed every time and Dexter sometimes took the
connection and never answered (``SUPPORTED_TIMEOUT_S``), while CDP, which served Base all day,
needed neither. httpx gives up after 5 s unless it is told otherwise.

Now the quote that starts a round is answered at once from what is known, and the first quote
after the round takes its answers in. A payment does neither while somebody is known to serve:
the quote it answers is often the one that started the round.
A quote waits at the start, while nobody serves, after a refused key, and once after a round the
host stopped (Cloud Run runs a container only while a request is in flight).

"While the round runs" is asserted on the round, never on a stopwatch.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import TYPE_CHECKING, Any

import anyio
import anyio.to_thread
import pytest

import aimart_parquet.payments as payments_module
import aimart_testkit as kit
from aimart_parquet.payments import Payments, PaymentsUnavailable

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from aimart_parquet.config import Settings

pytestmark = pytest.mark.anyio

A = "Zz" * 12  # well-formed, never issued
CONVERT = {"content_base64": kit.b64(b"a,b\n1,2\n3,4\n"), "filename": "x.csv"}
ROUND = payments_module.RETRY_SKIPPED_S + 1
OTHER_FEE_PAYER = "9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Slow(kit.FakeFacilitator):
    """Answers GET /supported, or fails it, only once ``go`` is set."""

    def __init__(self, name: str, **kwargs: Any) -> None:
        super().__init__(url=f"https://{name}.example", **kwargs)
        self.go = threading.Event()
        self.go.set()
        self.reached = threading.Event()
        self.asked = 0  # also while it has not answered, unlike ``supported_calls``

    def get_supported(self) -> Any:
        self.asked += 1
        self.reached.set()
        assert self.go.wait(30), "the test never let it answer"
        return super().get_supported()


@pytest.fixture
def serving() -> Iterator[Slow]:
    facilitator = Slow("serving")
    yield facilitator
    facilitator.go.set()  # a failed test must not leave a thread waiting


@pytest.fixture
def backup() -> Iterator[Slow]:
    """Skipped at the start, so that rounds are due."""
    facilitator = Slow("backup", supported_error=RuntimeError("down"))
    yield facilitator
    facilitator.go.set()


def lines(caplog: pytest.LogCaptureFixture, message: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "aimart.payments" and message in r.message]


def serves(payments: Payments) -> Any:
    return payments.server._facilitator_clients_map[kit.BASE_SEPOLIA]["exact"].client


def running(payments: Payments) -> bool:
    return payments._round is not None and not payments._round.done()


async def start(payments: Payments) -> Clock:
    """The first round, waited for; then the clock is the test's."""
    clock = payments._clock = Clock()
    await payments.ensure_initialized()
    return clock


async def begin_round(payments: Payments, clock: Clock, *silent: Slow) -> None:
    """A round a quote started, with ``silent`` asked by now and not answering."""
    for facilitator in silent:
        facilitator.go.clear()
        facilitator.reached.clear()
    clock.now += ROUND
    await payments.ensure_initialized()
    for facilitator in silent:
        assert await anyio.to_thread.run_sync(facilitator.reached.wait, 20)
    assert running(payments)


# ------------------------------------------------------------------- nobody waits for it
async def test_a_quote_is_answered_while_a_backup_does_not_answer(
    settings: Settings, serving: Slow, backup: Slow
) -> None:
    async with (
        kit.running_app(settings, facilitators=[serving, backup]) as h,
        kit.mcp_over_http(h.app) as client,
    ):
        assert h.payments is not None
        clock = h.payments._clock = Clock()
        first = await h.http.post("/v1/inspect", json={"artifact_id": A})
        backup.go.clear()  # it takes the connection and says nothing, as Dexter did
        clock.now += ROUND

        rest = await h.http.post("/v1/inspect", json={"artifact_id": A})
        # Before: ten seconds later, the round's deadline.
        assert running(h.payments)
        tool = await client.call_tool("inspect_parquet", {"artifact_id": A})
        paid = await h.paying.post("/v1/convert", json=CONVERT)
        assert running(h.payments)
        assert backup.asked == 2

    # The same quote as ever, on both interfaces, and a sale in the middle of the round.
    accepts = kit.payment_required(rest)["accepts"]
    assert accepts == kit.payment_required(first)["accepts"]
    assert [(a["network"], a["payTo"], a["amount"]) for a in accepts] == [
        (kit.BASE_SEPOLIA, kit.PAY_TO_EVM, "2000")
    ]
    assert tool.structured_content is not None
    assert tool.structured_content["accepts"] == accepts
    assert paid.status_code == 200, paid.text
    assert (len(serving.verified), len(serving.settled)) == (1, 1)


async def test_an_mcp_quote_starts_the_round_and_does_not_wait_either(
    settings: Settings, serving: Slow, backup: Slow
) -> None:
    async with (
        kit.running_app(settings, facilitators=[serving, backup]) as h,
        kit.mcp_over_http(h.app) as client,
    ):
        assert h.payments is not None
        clock = h.payments._clock = Clock()
        await client.call_tool("inspect_parquet", {})
        backup.go.clear()
        clock.now += ROUND
        tool = await client.call_tool("inspect_parquet", {})
        assert running(h.payments)
    assert tool.structured_content is not None
    assert tool.structured_content["accepts"][0]["amount"] == "2000"


async def test_the_quote_after_the_round_has_what_it_brought(
    make_settings: Callable[..., Settings],
) -> None:
    # Two payees; the only facilitator that settles Solana is down, then back.
    settings = make_settings(pay_to_svm=kit.PAY_TO_SVM)
    solana = Slow("solana", networks=(kit.SOLANA_DEVNET,), supported_error=RuntimeError("down"))
    async with kit.running_app(settings, facilitators=[Slow("base"), solana]) as h:
        assert h.payments is not None
        clock = h.payments._clock = Clock()

        async def quoted() -> list[str]:
            r = await h.http.post("/v1/inspect", json={"artifact_id": A})
            return [a["network"] for a in kit.payment_required(r)["accepts"]]

        assert await quoted() == [kit.BASE_SEPOLIA]
        solana.supported_error = None
        clock.now += ROUND
        assert await quoted() == [kit.BASE_SEPOLIA]  # starts the round
        await kit.round_over(h.payments)
        assert await quoted() == [kit.BASE_SEPOLIA, kit.SOLANA_DEVNET]


async def test_a_network_nobody_offers_is_asked_for_again_though_everybody_answered(
    make_settings: Callable[..., Settings], serving: Slow
) -> None:
    payments = Payments(make_settings(pay_to_svm=kit.PAY_TO_SVM), [serving])
    clock = await start(payments)
    assert [network for network, _ in payments.served] == [kit.BASE_SEPOLIA]
    serving.networks = (kit.BASE_SEPOLIA, kit.SOLANA_DEVNET)
    clock.now += ROUND
    await payments.ensure_initialized()
    await kit.round_over(payments)
    await payments.ensure_initialized()
    assert [n for n, _ in payments.served] == [kit.BASE_SEPOLIA, kit.SOLANA_DEVNET]


async def test_a_payment_is_matched_with_the_quote_it_answers_not_with_the_round_after_it(
    make_settings: Callable[..., Settings],
) -> None:
    # A Solana quote names the facilitator's fee payer, which may be another in every answer,
    # and the SDK refuses a payment whose fee payer is not the one it would quote now. The quote
    # that starts a round is answered before it, so its payment always comes after it.
    settings = make_settings(pay_to_svm=kit.PAY_TO_SVM)
    solana = Slow("solana", networks=(kit.SOLANA_DEVNET,))
    backup = Slow("backup", supported_error=RuntimeError("down"))
    async with (
        kit.running_app(settings, facilitators=[solana, backup]) as h,
        kit.mcp_over_http(h.app) as client,
    ):
        assert h.payments is not None
        clock = h.payments._clock = Clock()

        async def fee_payer(**headers: str) -> str:
            r = await h.http.post("/v1/inspect", json={"artifact_id": A}, headers=headers)
            (quoted,) = kit.payment_required(r)["accepts"]
            return str(quoted["extra"]["feePayer"])

        async def tool_fee_payer(meta: dict[str, Any] | None) -> str:
            r = await client.call_tool("inspect_parquet", {"artifact_id": A}, meta=meta)
            assert r.structured_content is not None
            return str(r.structured_content["accepts"][0]["extra"]["feePayer"])

        before = await fee_payer()
        solana.kind_extra = {kit.SOLANA_DEVNET: {"feePayer": OTHER_FEE_PAYER}}
        clock.now += ROUND
        assert await fee_payer() == before  # this quote starts the round
        await kit.round_over(h.payments)
        # Its payment (unreadable here: what matters is the quote it is held against).
        assert await fee_payer(**{"PAYMENT-SIGNATURE": "bm90IGpzb24="}) == before
        assert await tool_fee_payer({"x402/payment": {"x402Version": 2}}) == before
        assert await fee_payer() == OTHER_FEE_PAYER  # the next quote takes the round in
        assert await tool_fee_payer(None) == OTHER_FEE_PAYER


# ------------------------------------------------------------------- one round at a time
async def test_a_round_asks_the_facilitators_all_at_once(settings: Settings) -> None:
    # One after the other, two silent ones would hold a first quote for 20 s, and make a round
    # look like one the host stopped (ROUND_STOPPED_S).
    together = threading.Barrier(2)

    class Meets(kit.FakeFacilitator):
        def get_supported(self) -> Any:
            together.wait(20)  # raises unless the other is being asked meanwhile
            return super().get_supported()

    payments = Payments(settings, [Meets(url="https://a.example"), Meets(url="https://b.example")])
    await payments.ensure_initialized()
    assert sorted(payments._answers) == [0, 1]


async def test_rounds_do_not_pile_up_behind_one_that_does_not_end(
    settings: Settings, serving: Slow, backup: Slow
) -> None:
    payments = Payments(settings, [serving, backup])
    clock = await start(payments)
    await begin_round(payments, clock, backup)
    for _ in range(5):  # each of them due, had the first ended
        clock.now += ROUND
        async with anyio.create_task_group() as tg:
            for _ in range(4):
                tg.start_soon(payments.ensure_initialized)
    assert running(payments)
    assert (serving.asked, backup.asked) == (2, 2)


async def test_a_round_is_due_a_cool_down_after_the_last_one_started(
    settings: Settings, serving: Slow, backup: Slow
) -> None:
    # Quotes can be far apart: counted from when its answers were taken in, a round would have
    # waited for two quotes and a cool-down between them.
    payments = Payments(settings, [serving, backup])
    clock = await start(payments)
    clock.now += ROUND
    await payments.ensure_initialized()
    await kit.round_over(payments)
    assert backup.asked == 2
    clock.now += payments_module.RETRY_SKIPPED_S - 1
    await payments.ensure_initialized()  # takes it in; too early for the next
    await kit.round_over(payments)
    assert backup.asked == 2
    clock.now += 2
    await payments.ensure_initialized()
    await kit.round_over(payments)
    assert backup.asked == 3


# ------------------------------------------------------------------- where a quote waits
async def test_a_refused_key_makes_the_next_quote_wait_for_the_round_that_is_running(
    settings: Settings, serving: Slow, backup: Slow
) -> None:
    serving.refused = False  # type: ignore[attr-defined]  # as CDP's client has it (cdp.py)
    second = Slow("second")
    payments = Payments(settings, [serving, second, backup])
    clock = await start(payments)
    await begin_round(payments, clock, serving, backup)
    serving.go.set()
    serving.refused = True  # type: ignore[attr-defined]  # by a verify, meanwhile
    async with anyio.create_task_group() as tg:
        tg.start_soon(payments.ensure_initialized)
        await anyio.sleep(0.05)
        assert serves(payments) is serving  # it waits: nothing is taken in yet
        await payments.ensure_initialized(paying=True)  # a payment does not
        assert running(payments)
        backup.go.set()
    # Built without the key that was refused, from the one round.
    assert serves(payments) is second
    assert [f.asked for f in (serving, second, backup)] == [2, 2, 2]
    # And that is the end of it: the refused one is not waited for by every quote from now on.
    second.go.clear()
    with anyio.fail_after(20):
        await payments.ensure_initialized()
    second.go.set()
    assert [f.asked for f in (serving, second, backup)] == [2, 2, 2]


async def test_a_round_that_leaves_nobody_is_asked_again_before_anybody_is_refused(
    settings: Settings, serving: Slow, backup: Slow, caplog: pytest.LogCaptureFixture
) -> None:
    payments = Payments(settings, [serving, backup])
    clock = await start(payments)
    serving.supported_error = RuntimeError("down")
    for _ in range(payments_module.KEPT_ROUNDS + 1):
        clock.now += ROUND
        await payments.ensure_initialized()
        await kit.round_over(payments)
    serving.supported_error = None  # back since: that round is minutes old by now
    calls = serving.asked
    with caplog.at_level(logging.ERROR, logger="aimart.payments"):
        await payments.ensure_initialized()
    assert serving.asked == calls + 1
    assert serves(payments) is serving
    assert not lines(caplog, "no facilitator offers")  # nobody was refused


async def test_when_that_round_finds_nobody_either_the_quote_is_refused_with_one_error_line(
    settings: Settings, serving: Slow, backup: Slow, caplog: pytest.LogCaptureFixture
) -> None:
    payments = Payments(settings, [serving, backup])
    clock = await start(payments)
    serving.supported_error = RuntimeError("down")
    for _ in range(payments_module.KEPT_ROUNDS + 1):
        clock.now += ROUND
        await payments.ensure_initialized()
        await kit.round_over(payments)
    with (
        caplog.at_level(logging.ERROR, logger="aimart.payments"),
        pytest.raises(PaymentsUnavailable),
    ):
        await payments.ensure_initialized()
    assert len(lines(caplog, "no facilitator offers")) == 1


async def test_callers_refused_by_one_round_leave_one_error_line(
    settings: Settings, serving: Slow, caplog: pytest.LogCaptureFixture
) -> None:
    serving.supported_error = RuntimeError("down")
    payments = Payments(settings, [serving])
    with caplog.at_level(logging.ERROR, logger="aimart.payments"):
        refused = await asyncio.gather(
            *(payments.ensure_initialized() for _ in range(3)), return_exceptions=True
        )
    assert [type(e) for e in refused] == [PaymentsUnavailable] * 3
    assert serving.asked == 1
    assert len(lines(caplog, "no facilitator offers")) == 1


async def test_a_caller_refused_after_another_took_the_round_in_leaves_the_error_line_too(
    settings: Settings, serving: Slow, caplog: pytest.LogCaptureFixture
) -> None:
    payments = Payments(settings, [serving])
    serving.supported_error = RuntimeError("down")
    serving.go.clear()
    with anyio.move_on_after(0.05):
        await payments.ensure_initialized()  # begins the round, and leaves
    others: list[asyncio.Task[None]] = []

    def another(_: object) -> None:
        # In line before the one that waits below: it takes the round in, and asks again.
        serving.supported_error = None
        others.append(asyncio.create_task(payments.ensure_initialized()))

    assert payments._round is not None
    payments._round.add_done_callback(another)
    waiting = asyncio.create_task(payments.ensure_initialized())
    await anyio.sleep(0.05)
    serving.go.set()
    with (
        caplog.at_level(logging.ERROR, logger="aimart.payments"),
        pytest.raises(PaymentsUnavailable),
    ):
        await waiting
    await others[0]
    assert payments.is_initialized()
    assert serving.asked == 2
    assert len(lines(caplog, "no facilitator offers")) == 1


async def test_a_payment_waits_too_while_nobody_is_known_to_serve(
    settings: Settings, serving: Slow
) -> None:
    # Its quote came from the process before this one.
    payments = Payments(settings, [serving])
    await payments.ensure_initialized(paying=True)
    assert payments.is_initialized()


async def test_a_payment_that_takes_the_first_round_in_does_not_wait_for_another(
    settings: Settings, serving: Slow, backup: Slow
) -> None:
    # The quote that began the first round has left, and the host stopped that round; or the
    # round is so old that the next is due. Somebody serves now: the payment goes ahead.
    payments = Payments(settings, [serving, backup])
    clock = payments._clock = Clock()
    backup.go.clear()
    with anyio.move_on_after(0.05):
        await payments.ensure_initialized()
    clock.now += ROUND
    backup.go.set()
    await kit.round_over(payments)
    assert not payments.is_initialized()
    await payments.ensure_initialized(paying=True)
    assert payments.is_initialized()
    assert not running(payments)
    assert (serving.asked, backup.asked) == (1, 1)


# ------------------------------------------------------------------- callers that leave
async def test_a_caller_that_leaves_does_not_take_the_round_with_it(
    settings: Settings, serving: Slow
) -> None:
    payments = Payments(settings, [serving])
    serving.go.clear()
    async with anyio.create_task_group() as tg:
        with anyio.move_on_after(0.05) as left:
            await payments.ensure_initialized()
        assert left.cancelled_caught
        assert running(payments)
        tg.start_soon(payments.ensure_initialized)  # the next caller joins it
        await anyio.sleep(0.05)
        serving.go.set()
    assert payments.is_initialized()
    assert serving.asked == 1  # before: 2, from the start again


async def test_a_first_round_nobody_waited_for_is_used_when_it_serves(
    settings: Settings, serving: Slow
) -> None:
    payments = Payments(settings, [serving])
    serving.go.clear()
    with anyio.move_on_after(0.05):
        await payments.ensure_initialized()
    serving.go.set()
    await kit.round_over(payments)
    await payments.ensure_initialized()
    assert payments.is_initialized()
    assert serving.asked == 1


async def test_a_first_round_nobody_waited_for_refuses_nobody_when_it_fails(
    settings: Settings, serving: Slow
) -> None:
    payments = Payments(settings, [serving])
    serving.supported_error = RuntimeError("down")
    serving.go.clear()
    with anyio.move_on_after(0.05):
        await payments.ensure_initialized()
    serving.go.set()
    await kit.round_over(payments)
    serving.supported_error = None
    await payments.ensure_initialized()  # asks again rather than go by an old failure
    assert payments.is_initialized()
    assert serving.asked == 2


# ------------------------------------------------------------------- a host that stops
async def stopped_round(payments: Payments, clock: Clock, *slow: Slow) -> None:
    """A round in a process the host stopped for a minute as soon as the quote was answered."""
    await begin_round(payments, clock, *slow)
    clock.now += 60
    for facilitator in slow:
        facilitator.go.set()
    await kit.round_over(payments)


async def test_a_round_the_host_stopped_is_not_held_against_a_facilitator(
    settings: Settings, serving: Slow, backup: Slow, caplog: pytest.LogCaptureFixture
) -> None:
    payments = Payments(settings, [serving, backup])
    clock = await start(payments)
    with caplog.at_level(logging.WARNING, logger="aimart.payments"):
        for _ in range(payments_module.KEPT_ROUNDS + 1):
            serving.supported_error = TimeoutError()  # what its deadline makes of the minute
            await stopped_round(payments, clock, serving, backup)
            serving.supported_error = None
            calls = serving.asked
            await payments.ensure_initialized(paying=True)
            assert serving.asked == calls  # a payment does not wait for it
            await payments.ensure_initialized()  # a quote does, and the host lets it run
            assert serving.asked == calls + 1
            assert payments._misses[0] == 0
            assert serves(payments) is serving
            await payments.ensure_initialized()  # once: the next is not made to wait
            assert serving.asked == calls + 1
    assert not lines(caplog, "facilitator dropped")
    assert not lines(caplog, "no facilitator offers")


async def test_one_quote_waits_for_the_round_that_repeats_a_stopped_one(
    settings: Settings, serving: Slow, backup: Slow
) -> None:
    # Every quote that came during those ten seconds used to wait for the rest of them.
    payments = Payments(settings, [serving, backup])
    clock = await start(payments)
    await stopped_round(payments, clock, backup)
    backup.go.clear()
    async with anyio.create_task_group() as tg:
        tg.start_soon(payments.ensure_initialized)  # the one that waits
        await anyio.sleep(0.05)
        assert running(payments)
        with anyio.fail_after(20):
            await payments.ensure_initialized()
            await payments.ensure_initialized(paying=True)
        assert running(payments)
        backup.go.set()
    assert (serving.asked, backup.asked) == (3, 3)


async def test_callers_that_leave_early_do_not_make_every_quote_wait(
    settings: Settings, serving: Slow, backup: Slow
) -> None:
    # Clients give up after 5 s and a round with a silent facilitator lasts 10: each quote cut
    # its own round short by leaving, the next waited for another, and none got a price.
    payments = Payments(settings, [serving, backup])
    clock = await start(payments)
    await stopped_round(payments, clock, backup)
    waited = []
    for _ in range(12):  # a quote a minute
        backup.go.clear()
        quote = asyncio.create_task(payments.ensure_initialized())
        await anyio.sleep(0.05)
        waited.append(not quote.done())
        quote.cancel()  # its caller leaves, and the host stops the process
        await asyncio.wait({quote})
        clock.now += 60
        backup.go.set()
        await kit.round_over(payments)
    # The sixth starts the next round, in the background; the one after it waits, and so on.
    assert waited == [True, *[False] * 5, True, *[False] * 5]
    assert serves(payments) is serving


async def test_a_facilitator_that_died_is_dropped_though_the_host_stops_every_round(
    settings: Settings, serving: Slow, backup: Slow
) -> None:
    second = Slow("second")
    payments = Payments(settings, [serving, second, backup])
    clock = await start(payments)
    serving.supported_error = RuntimeError("down")
    for failed in range(1, payments_module.KEPT_ROUNDS + 2):
        assert serves(payments) is serving
        await stopped_round(payments, clock, serving)  # counts for nothing ...
        await payments.ensure_initialized()  # ... and the round this quote waits for counts
        if failed <= payments_module.KEPT_ROUNDS:
            assert payments._misses[0] == failed
    assert serves(payments) is second


async def test_a_round_the_host_stopped_blames_no_facilitator_in_the_log(
    settings: Settings, serving: Slow, backup: Slow, caplog: pytest.LogCaptureFixture
) -> None:
    payments = Payments(settings, [serving, backup])
    clock = await start(payments)
    caplog.clear()
    serving.supported_error = TimeoutError()
    with caplog.at_level(logging.INFO, logger="aimart.payments"):
        await stopped_round(payments, clock, serving, backup)
        assert not lines(caplog, "facilitator skipped")
        assert len(lines(caplog, "outlasted its deadline")) == 2  # still says who was silent
        serving.supported_error = None
        await payments.ensure_initialized()  # a round of its own: that one tells
    (skipped,) = lines(caplog, "facilitator skipped")
    assert (skipped.facilitator, skipped.error) == (  # type: ignore[attr-defined]
        "https://backup.example",
        "RuntimeError",
    )


async def test_a_silence_in_a_stopped_round_and_in_the_one_that_replaces_it_counts_once(
    settings: Settings, serving: Slow, backup: Slow
) -> None:
    payments = Payments(settings, [serving, backup])
    clock = await start(payments)
    serving.supported_error = RuntimeError("down")
    await stopped_round(payments, clock, serving)
    await payments.ensure_initialized()  # waits for its own round, which finds it silent too
    assert serving.asked == 3
    assert payments._misses[0] == 1


async def test_an_answer_counts_however_late_it_came(
    settings: Settings, serving: Slow, backup: Slow
) -> None:
    payments = Payments(settings, [backup, serving])  # the one that is down is preferred
    clock = await start(payments)
    assert serves(payments) is serving
    backup.supported_error = None
    await stopped_round(payments, clock, backup)
    calls = backup.asked
    await payments.ensure_initialized()
    assert serves(payments) is backup
    assert backup.asked == calls  # everybody answered: nothing to ask again


async def test_a_slow_round_is_not_mistaken_for_a_stopped_one(
    settings: Settings, serving: Slow, backup: Slow
) -> None:
    payments = Payments(settings, [serving, backup])
    clock = await start(payments)
    serving.supported_error = RuntimeError("down")
    await begin_round(payments, clock, serving)
    clock.now += payments_module.SUPPORTED_TIMEOUT_S + 1  # as long as a round can take
    serving.go.set()
    await kit.round_over(payments)
    calls = serving.asked
    await payments.ensure_initialized()
    assert payments._misses[0] == 1  # its silence counts
    assert serving.asked == calls


async def test_a_round_a_request_waited_for_is_not_repeated_however_long_it_took(
    settings: Settings, serving: Slow, backup: Slow
) -> None:
    # A request in flight keeps the process running, so a round that long is a slow process:
    # asked again by every quote, it would hold each of them up.
    payments = Payments(settings, [serving, backup])
    clock = payments._clock = Clock()
    backup.go.clear()
    async with anyio.create_task_group() as tg:
        tg.start_soon(payments.ensure_initialized)
        await anyio.sleep(0.05)
        clock.now += 60
        backup.go.set()
    assert payments.is_initialized()
    await payments.ensure_initialized()
    assert serving.asked == 1


# ------------------------------------------------------------------- the end
async def test_shutting_down_ends_the_round_that_is_running(
    settings: Settings, serving: Slow, backup: Slow
) -> None:
    async with kit.running_app(settings, facilitators=[serving, backup]) as h:
        assert h.payments is not None
        clock = h.payments._clock = Clock()
        await h.http.post("/v1/inspect", json={"artifact_id": A})
        backup.go.clear()
        clock.now += ROUND
        await h.http.post("/v1/inspect", json={"artifact_id": A})
        asking = h.payments._round
        assert asking is not None
        assert not asking.done()
    # Left running it would be destroyed with the loop, an error line at every such stop.
    assert asking.cancelled()
    assert h.payments._round is None


async def test_a_round_that_was_cancelled_is_only_a_round_that_brought_nothing(
    settings: Settings, serving: Slow, backup: Slow
) -> None:
    payments = Payments(settings, [serving, backup])
    clock = await start(payments)
    await begin_round(payments, clock, backup)
    assert payments._round is not None
    payments._round.cancel()
    await kit.round_over(payments)
    backup.go.set()
    await payments.ensure_initialized()
    assert serves(payments) is serving
    clock.now += ROUND
    await payments.ensure_initialized()
    await kit.round_over(payments)
    assert backup.asked == 3


async def test_callers_waiting_when_the_service_stops_get_the_typed_unpaid_503(
    settings: Settings, serving: Slow
) -> None:
    payments = Payments(settings, [serving])
    serving.go.clear()
    waiting = asyncio.create_task(payments.ensure_initialized())
    await anyio.sleep(0.05)
    await payments.aclose()
    with pytest.raises(PaymentsUnavailable):
        await waiting
