"""The books of prepaid credit (``credit/ledger.py``): one payment is credited once, and what is
spent never passes what was paid, whoever asks at the same moment."""

from __future__ import annotations

import sqlite3
import stat
import threading
from typing import TYPE_CHECKING

import pytest

from aimart_parquet.credit.ledger import (
    CREDIT_LASTS_S,
    EVENTS_KEPT_S,
    HOLD_S,
    UNPAID_KEPT_S,
    UNREADABLE,
    Account,
    Ledger,
    Order,
)
from aimart_parquet.errors import CreditKeyRefused

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

NOW = 1_800_000_000
DAY = 86_400
KEY = "hash-of-a-key"
FIVE = 5_000_000


@pytest.fixture
def books(tmp_path: Path) -> Iterator[Ledger]:
    ledger = Ledger(tmp_path / "books.sqlite3")
    yield ledger
    ledger.close()


def order(books: Ledger, name: str = "one", *, key: str = KEY, now: int = NOW) -> None:
    books.add_order(
        order_id=f"order-{name}",
        link_id=f"link-{name}",
        link_url=f"https://moove.xyz/@ada/pay/{name}",
        asked=FIVE,
        key_hash=key,
        closes_at=now + DAY,
        now=now,
    )


def account(books: Ledger, now: int = NOW, key: str = KEY) -> Account:
    found = books.account(key, now)
    assert found is not None
    return found


def left(books: Ledger, now: int = NOW) -> int:
    return account(books, now).available


def held(books: Ledger, amount: int, now: int = NOW) -> str:
    hold = books.hold(KEY, amount, "rest:POST /v1/convert", now)
    assert hold is not None
    return hold


def the_order(books: Ledger, name: str = "one") -> Order:
    found = books.order(f"order-{name}")
    assert found is not None
    return found


# ------------------------------------------------------------------------ money in
def test_an_order_holds_no_credit_until_it_is_paid(books: Ledger) -> None:
    order(books)
    assert left(books) == 0
    assert account(books).expires_at is None
    assert books.hold(KEY, 1, "x", NOW) is None
    assert the_order(books).awaited(NOW)


def test_what_arrived_is_set_never_added(books: Ledger) -> None:
    """One payment is told twice by webhook and again by the timer."""
    order(books)
    assert books.receive("link-one", FIVE, NOW) == FIVE
    assert books.receive("link-one", FIVE, NOW + 1) == 0
    assert left(books) == FIVE
    assert the_order(books).received == FIVE


def test_an_older_smaller_total_lowers_nothing(books: Ledger) -> None:
    order(books)
    assert books.receive("link-one", 2_000_000, NOW) == 2_000_000
    assert books.receive("link-one", FIVE, NOW) == 3_000_000
    assert books.receive("link-one", 2_000_000, NOW) == 0
    assert left(books) == FIVE


def test_nothing_arrived_is_not_a_payment(books: Ledger) -> None:
    order(books)
    assert books.receive("link-one", 0, NOW) == 0
    assert the_order(books).paid_at is None
    assert account(books).expires_at is None


def test_a_link_that_is_no_order_s_is_said_so(books: Ledger) -> None:
    with pytest.raises(KeyError):
        books.receive("the owner's own link", FIVE, NOW)
    with pytest.raises(KeyError):
        books.set_problem("the owner's own link", "x")


def test_the_first_source_transaction_is_kept(books: Ledger) -> None:
    order(books)
    books.receive("link-one", FIVE, NOW)  # the timer, which does not know it
    books.receive("link-one", FIVE, NOW, "0xfirst")
    books.receive("link-one", FIVE, NOW, "0xsecond")
    (kept,) = books._db.execute("SELECT source_tx FROM orders").fetchone()
    assert kept == "0xfirst"


def test_a_second_payment_adds_to_the_same_key_and_lasts_a_year_from_then(books: Ledger) -> None:
    order(books)
    books.receive("link-one", FIVE, NOW)
    order(books, "two", now=NOW + DAY)
    books.receive("link-two", 1_000_000, NOW + DAY)
    assert left(books, NOW + DAY) == 6_000_000
    assert account(books).expires_at == NOW + DAY + CREDIT_LASTS_S
    assert [found.id for found in account(books).orders] == ["order-two", "order-one"]


def test_a_key_s_orders_come_newest_first_even_from_one_second(books: Ledger) -> None:
    """Which page a person is shown rests on it. Real ids are random, so no order in them."""
    for name in ("b", "c", "a"):
        order(books, name)
    order(books, "before", now=NOW - 1)
    ids = [each.id for each in account(books).orders]
    assert ids == ["order-a", "order-c", "order-b", "order-before"]


def test_another_key_s_credit_is_not_this_one_s(books: Ledger) -> None:
    order(books)
    order(books, "two", key="another")
    books.receive("link-two", FIVE, NOW)
    assert left(books) == 0
    assert account(books, key="another").available == FIVE
    assert books.account("nobody's", NOW) is None


def test_a_payment_that_cannot_be_credited_is_marked_and_cleared_by_a_good_one(
    books: Ledger,
) -> None:
    order(books)
    assert books.set_problem("link-one", "not in USDC on Base") == "order-one"
    assert books.set_problem("link-one", "not in USDC on Base") is None, "no news"
    assert the_order(books).problem == "not in USDC on Base"
    assert not the_order(books).awaited(NOW)
    assert books.unpaid(NOW) == []
    books.receive("link-one", FIVE, NOW)
    assert the_order(books).problem is None
    assert left(books) == FIVE


def test_a_problem_never_covers_a_payment_that_was_credited(books: Ledger) -> None:
    """The timer can hold a list that Moove made just before the webhook it crossed."""
    order(books)
    books.receive("link-one", FIVE, NOW)
    assert books.set_problem("link-one", UNREADABLE) is None
    assert the_order(books).problem is None
    assert left(books) == FIVE


def test_an_amount_that_could_not_be_read_is_looked_up_for_two_days_more(books: Ledger) -> None:
    """Moove may only name it a moment after it lists the link as paid."""
    order(books)
    assert books.set_problem("link-one", UNREADABLE) == "order-one"
    end = NOW + DAY + UNPAID_KEPT_S
    assert [found.id for found in books.unpaid(end - 1)] == ["order-one"]
    assert books.unpaid(end) == []
    books.purge(end)
    assert the_order(books).problem == UNREADABLE, "money arrived for it: it is never deleted"


# ------------------------------------------------------------------------ money out
def test_a_price_is_set_aside_then_charged(books: Ledger) -> None:
    order(books)
    books.receive("link-one", FIVE, NOW)
    hold = held(books, 20_000)
    assert left(books) == FIVE - 20_000
    assert books.charge(hold, NOW) == FIVE - 20_000
    assert left(books) == FIVE - 20_000
    assert books.charge(hold, NOW) is None, "a hold is charged once"
    assert left(books) == FIVE - 20_000


def test_a_released_price_is_free_again(books: Ledger) -> None:
    order(books)
    books.receive("link-one", 20_000, NOW)
    hold = held(books, 20_000)
    assert books.hold(KEY, 1, "x", NOW) is None
    books.release(hold)
    assert left(books) == 20_000
    assert books.charge(hold, NOW) is None


def test_money_for_a_cancelled_key_can_be_told_apart(books: Ledger) -> None:
    order(books)
    books.receive("link-one", FIVE, NOW)
    assert not books.owed_back("link-one")
    books.cancel("order-one", NOW)
    assert books.owed_back("link-one")
    assert not books.owed_back("no order's")


def test_a_charge_nobody_heard_of_is_taken_back(books: Ledger) -> None:
    """A server that is shut down stops waiting for a charge while it is still being written."""
    order(books)
    books.receive("link-one", FIVE, NOW)
    charged = held(books, 20_000)
    assert books.charge(charged, NOW) == FIVE - 20_000
    books.release(charged)
    assert left(books) == FIVE
    released = held(books, 20_000)
    books.release(released)
    assert books.charge(released, NOW) is None, "released first, there is nothing to charge"
    assert left(books) == FIVE


def test_the_last_unit_can_be_spent_and_no_more(books: Ledger) -> None:
    order(books)
    books.receive("link-one", 20_000, NOW)
    assert books.hold(KEY, 20_001, "x", NOW) is None
    assert books.charge(held(books, 20_000), NOW) == 0
    assert books.hold(KEY, 1, "x", NOW) is None


def test_a_hold_nothing_ended_lapses(books: Ledger) -> None:
    order(books)
    books.receive("link-one", 20_000, NOW)
    held(books, 20_000)
    assert left(books, NOW + HOLD_S - 1) == 0
    assert left(books, NOW + HOLD_S) == 20_000


def test_a_lapsed_hold_is_charged_only_if_its_credit_is_still_there(books: Ledger) -> None:
    order(books)
    books.receive("link-one", 20_000, NOW)
    late = NOW + HOLD_S
    slow = held(books, 20_000)
    assert books.charge(slow, late) == 0, "nobody else spent it"

    books.receive("link-one", 40_000, NOW)
    slow = held(books, 20_000)
    assert books.charge(held(books, 20_000, late), late) == 0  # another call spends it
    assert books.charge(slow, late) is None
    assert left(books, late) == 0


def test_expired_credit_cannot_be_spent_and_a_payment_revives_it(books: Ledger) -> None:
    order(books)
    books.receive("link-one", FIVE, NOW)
    over = NOW + CREDIT_LASTS_S
    running = held(books, 20_000, over - 1)
    assert left(books, over) == 0
    assert books.hold(KEY, 1, "x", over) is None
    assert books.charge(running, over) is not None, "a call begun in time is paid for"
    order(books, "two", now=over)
    books.receive("link-two", 1_000_000, over)
    assert left(books, over) == FIVE + 1_000_000 - 20_000


def test_a_cancelled_key_spends_and_buys_nothing(books: Ledger) -> None:
    order(books)
    books.receive("link-one", FIVE, NOW)
    assert books.cancel("order-one", NOW) == FIVE
    assert books.cancel("no such order", NOW) is None
    assert account(books).cancelled
    assert the_order(books).cancelled
    with pytest.raises(CreditKeyRefused, match="cancelled"):
        books.hold(KEY, 1, "x", NOW)
    with pytest.raises(CreditKeyRefused, match="cancelled"):
        order(books, "two")
    with pytest.raises(CreditKeyRefused, match="not a credit key"):
        books.hold("nobody's", 1, "x", NOW)


def test_cancelling_says_what_was_left_on_the_whole_key(books: Ledger) -> None:
    """The operator sends one payment back, and the key's other credit is gone with it."""
    order(books)
    order(books, "two")
    order(books, "other", key="another key")
    for name, amount in (("one", FIVE), ("two", 3_000_000), ("other", FIVE)):
        books.receive(f"link-{name}", amount, NOW)
    books.charge(held(books, 20_000), NOW)
    for name in ("order-one", "order-two", KEY):  # and says it again when asked again
        assert books.cancel(name, NOW) == 7_980_000
    assert account(books).cancelled
    assert not account(books, key="another key").cancelled


def test_free_credit_is_spent_like_any_other(books: Ledger) -> None:
    books.give("order-free", KEY, 2_000_000, NOW)
    assert left(books) == 2_000_000
    assert the_order(books, "free").link_id is None
    assert account(books).expires_at == NOW + CREDIT_LASTS_S
    assert books.unpaid(NOW) == []
    assert books.charge(held(books, 20_000), NOW) == 1_980_000


def test_callers_at_once_never_spend_more_than_was_paid(tmp_path: Path) -> None:
    """Two services on one file, eight threads each, for ten calls' worth of credit."""
    path = tmp_path / "books.sqlite3"
    services = [Ledger(path), Ledger(path)]
    order(services[0])
    services[0].receive("link-one", 200_000, NOW)
    charged: list[int] = []

    def spend(books: Ledger) -> None:
        for _ in range(4):
            hold = books.hold(KEY, 20_000, "x", NOW)
            if hold is not None and books.charge(hold, NOW) is not None:
                charged.append(20_000)

    threads = [threading.Thread(target=spend, args=(books,)) for books in services * 8]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(charged) == 200_000
    assert left(services[0]) == 0
    for books in services:
        books.close()


# ------------------------------------------------------------------------ webhooks, upkeep
def test_a_webhook_is_kept_once_until_it_is_applied(books: Ledger) -> None:
    assert books.save_event("a", b"{1}", NOW) is True
    assert books.save_event("a", b"{1}", NOW) is False
    books.save_event("b", b"{2}", NOW + 1)
    assert books.waiting_events() == [("a", b"{1}"), ("b", b"{2}")]
    books.event_applied("a", "credited", NOW)
    assert books.waiting_events() == [("b", b"{2}")]
    assert books.save_event("a", b"{1}", NOW) is False, "an applied one is not kept again"


def test_an_unpaid_order_is_looked_up_as_long_as_the_books_have_it(books: Ledger) -> None:
    """Its person may have paid in time while this service, or Moove, was down for days."""
    order(books, "newer", now=NOW + 1)
    order(books)
    assert not the_order(books).awaited(NOW + DAY)
    later = NOW + 30 * DAY
    assert [found.id for found in books.unpaid(later)] == ["order-one", "order-newer"]
    books.receive("link-one", FIVE, later)
    assert [found.id for found in books.unpaid(later)] == ["order-newer"]


def test_upkeep_deletes_what_nobody_paid_and_nothing_else(books: Ledger) -> None:
    order(books, "unpaid", key="nobody paid")
    order(books, "wrong", key="wrong token")
    books.set_problem("link-wrong", "not in USDC on Base")
    order(books)
    books.receive("link-one", FIVE, NOW)
    order(books, "topup")  # on the paid key, never paid
    books.charge(held(books, 20_000), NOW)
    held(books, 20_000)
    books.save_event("applied", b"{}", NOW)
    books.event_applied("applied", "credited", NOW)
    books.save_event("waiting", b"{}", NOW)

    books.purge(NOW + DAY + UNPAID_KEPT_S - 1)
    assert books.order("order-unpaid") is not None
    end = NOW + DAY + UNPAID_KEPT_S
    books.purge(end)
    assert books.order("order-unpaid") is None
    assert books.account("nobody paid", end) is None
    assert books.order("order-topup") is None
    assert books.order("order-wrong") is not None, "money arrived for it: a person must look"
    assert left(books, end) == FIVE - 20_000

    books.purge(NOW + EVENTS_KEPT_S)
    ids = {row[0] for row in books._db.execute("SELECT id FROM events").fetchall()}
    assert ids == {"waiting"}
    assert books._db.execute("SELECT COUNT(*) FROM holds").fetchone() == (0,)
    assert books._db.execute("SELECT COUNT(*) FROM charges").fetchone() == (1,)


def test_a_free_tool_on_a_key_nobody_paid_for_does_not_stop_the_upkeep(books: Ledger) -> None:
    """A tool priced at $0 needs no credit, only a key."""
    order(books)
    order(books, "unpaid", key="nobody paid")
    books.charge(held(books, 0), NOW)
    end = NOW + DAY + UNPAID_KEPT_S
    running = books.hold("nobody paid", 0, "x", end)
    assert running is not None
    books.purge(end)
    assert books.order("order-one") is None
    assert books.order("order-unpaid") is None
    assert books.charge(running, end) == 0
    books.save_event("old", b"{}", NOW)
    books.event_applied("old", "credited", NOW)
    books.purge(NOW + EVENTS_KEPT_S)
    assert books._db.execute("SELECT COUNT(*) FROM events").fetchone() == (0,)
    assert books._db.execute("SELECT COUNT(*) FROM charges").fetchone() == (2,)


# ------------------------------------------------------------------------ the file
def test_books_are_new_when_their_tables_are_made(tmp_path: Path) -> None:
    path = tmp_path / "books.sqlite3"
    path.touch()  # as a copy that failed leaves one
    for new in (True, False):
        ledger = Ledger(path)
        ledger.close()
        assert ledger.new is new


def test_the_books_survive_a_restart_and_only_this_user_reads_them(tmp_path: Path) -> None:
    path = tmp_path / "new folder" / "books.sqlite3"
    first = Ledger(path)
    order(first)
    first.receive("link-one", FIVE, NOW)
    first.close()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    again = Ledger(path)
    assert left(again) == FIVE
    again.close()


def test_books_of_another_version_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "books.sqlite3"
    Ledger(path).close()
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(ValueError, match="version 99"):
        Ledger(path)


def test_a_change_that_fails_halfway_changes_nothing(books: Ledger) -> None:
    order(books)
    with pytest.raises(sqlite3.IntegrityError):  # the account is made first, then the order
        books.add_order(
            order_id="order-one",
            link_id="link-new",
            link_url="https://moove.xyz/@ada/pay/new",
            asked=FIVE,
            key_hash="a new key",
            closes_at=NOW + DAY,
            now=NOW,
        )
    assert books.account("a new key", NOW) is None
    order(books, "two")  # and the next change still works
