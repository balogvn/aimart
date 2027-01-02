"""The books of prepaid credit: what arrived, what is set aside for running calls, what was
charged.

Three rules, each kept inside one database transaction:

* What an order **received** is *set* to the total Moove reports, never added to and never
  lowered. One payment sends two webhooks, each can come twice, late or out of order, and the
  timer reads the same total again: adding would credit one payment several times.
* A call's price is **held** before the work and becomes a charge only once the work succeeded.
  A hold that nothing ends (the process died) lapses, and its credit is free again.
* What was **charged** never passes what was received: credit is held, and a hold charged, only
  against credit that is there when it happens.

Amounts are whole atomic units of USDC (1,000,000 to the dollar) and times whole seconds since
1970: no floats touch money. The balance is always worked out from the rows, never kept beside
them, so there is no second figure to disagree with.

SQLite, on a disk one service writes. Not Modal's Volume: it has no file locks, and two copies
of the service (every deploy overlaps two) would each write their own version of the file, the
last one winning. A hosted database replaces this class before the feature goes live.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import sqlite3
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from aimart_parquet.config import PAYMENT_WINDOW_S
from aimart_parquet.errors import CreditKeyRefused

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

DAY_S = 86_400
CREDIT_LASTS_S = 365 * DAY_S  # after the latest payment
HOLD_S = PAYMENT_WINDOW_S  # no paid call may run longer (Payments._check_payment_window)
# An unpaid order is kept this long after its link closes, for a payment that was on its way (a
# bridge can take a while), and then deleted with the key nobody paid for, once Moove has said
# that nobody did.
UNPAID_KEPT_S = 2 * DAY_S
EVENTS_KEPT_S = 90 * DAY_S
UNREADABLE = "an amount that could not be read"  # the one problem that Moove may yet put right
BUSY_S = 5.0  # how long a write waits for another process's
VERSION = 1

_SCHEMA = """
CREATE TABLE accounts (
    id INTEGER PRIMARY KEY,
    key_hash TEXT NOT NULL UNIQUE,
    created_at INTEGER NOT NULL,
    expires_at INTEGER,
    cancelled_at INTEGER
) STRICT;
CREATE TABLE orders (
    id TEXT PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts (id),
    link_id TEXT UNIQUE,
    link_url TEXT,
    asked INTEGER NOT NULL CHECK (asked > 0),
    received INTEGER NOT NULL DEFAULT 0 CHECK (received >= 0),
    created_at INTEGER NOT NULL,
    closes_at INTEGER NOT NULL,
    paid_at INTEGER,
    source_tx TEXT,
    problem TEXT
) STRICT;
CREATE INDEX orders_account ON orders (account_id);
CREATE TABLE holds (
    id TEXT PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts (id),
    amount INTEGER NOT NULL CHECK (amount >= 0),
    surface TEXT NOT NULL,
    lapses_at INTEGER NOT NULL
) STRICT;
CREATE INDEX holds_account ON holds (account_id);
CREATE TABLE charges (
    id TEXT PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts (id),
    amount INTEGER NOT NULL CHECK (amount >= 0),
    surface TEXT NOT NULL,
    charged_at INTEGER NOT NULL
) STRICT;
CREATE INDEX charges_account ON charges (account_id);
CREATE TABLE events (
    id TEXT PRIMARY KEY,
    body BLOB NOT NULL,
    saved_at INTEGER NOT NULL,
    applied_at INTEGER,
    outcome TEXT
) STRICT;
"""


@dataclass(frozen=True)
class Order:
    """One payment link: what it asks for, and what has arrived through it.

    Or, with no link, credit the owner gave away (``Ledger.give``): no money arrived.
    """

    id: str
    link_id: str | None
    link_url: str | None
    asked: int
    received: int
    created_at: int
    closes_at: int
    paid_at: int | None
    problem: str | None  # why what arrived was not credited: a person has to look
    cancelled: bool  # its account was

    def awaited(self, now: int) -> bool:
        """Whether its link can still be paid and nothing has arrived."""
        return (
            self.paid_at is None
            and self.problem is None
            and not self.cancelled
            and now < self.closes_at
        )


@dataclass(frozen=True)
class Account:
    """The credit behind one key."""

    id: int
    available: int  # what a call may be charged now: 0 once the credit expired
    expires_at: int | None  # None until the first payment
    cancelled: bool
    orders: tuple[Order, ...]  # newest first


_ORDERS = (
    "SELECT o.id, link_id, link_url, asked, received, o.created_at, closes_at, paid_at, problem,"
    " cancelled_at IS NOT NULL FROM orders o JOIN accounts a ON a.id = o.account_id "
)


def _order(row: tuple[Any, ...]) -> Order:
    return Order(*row[:-1], *map(bool, row[-1:]))


class Ledger:
    """Every method is one transaction and returns when it is on disk. Any thread may call."""

    new = False  # whether its tables were made just now: there was no file, or an empty one

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Made here first, readable by this user alone: sqlite3 would follow the umask.
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self._lock = threading.Lock()
        self._db = sqlite3.connect(
            path, timeout=BUSY_S, isolation_level=None, check_same_thread=False
        )
        try:
            self._open()
        except BaseException:
            self._db.close()
            raise

    def _open(self) -> None:
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA synchronous = FULL")  # a charge survives a power cut
        self._db.execute("PRAGMA foreign_keys = ON")
        with self._write() as db:
            (version,) = db.execute("PRAGMA user_version").fetchone()
            if version == 0:
                for statement in filter(str.strip, _SCHEMA.split(";")):
                    db.execute(statement)
                db.execute(f"PRAGMA user_version = {VERSION}")
                self.new = True
            elif version != VERSION:
                msg = f"the credit books are version {version}, and this release reads {VERSION}"
                raise ValueError(msg)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextlib.contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """One transaction, holding the write lock from its start: what it reads cannot change
        before it writes, whoever else is spending the same credit."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise

    # ------------------------------------------------------------------ reading
    @staticmethod
    def _left(db: sqlite3.Connection, account_id: int, now: int) -> int:
        """What was received, less what was charged and what running calls hold."""
        (left,) = db.execute(
            "SELECT (SELECT COALESCE(SUM(received), 0) FROM orders WHERE account_id = :account)"
            " - (SELECT COALESCE(SUM(amount), 0) FROM charges WHERE account_id = :account)"
            " - (SELECT COALESCE(SUM(amount), 0) FROM holds"
            "    WHERE account_id = :account AND lapses_at > :now)",
            {"account": account_id, "now": now},
        ).fetchone()
        return int(left)

    def _account(self, db: sqlite3.Connection, key_hash: str, now: int) -> Account | None:
        row = db.execute(
            "SELECT id, expires_at, cancelled_at FROM accounts WHERE key_hash = ?", (key_hash,)
        ).fetchone()
        if row is None:
            return None
        account_id, expires_at, cancelled_at = row
        orders = db.execute(
            _ORDERS + "WHERE account_id = ? ORDER BY o.created_at DESC, o.rowid DESC", (account_id,)
        ).fetchall()
        live = expires_at is not None and now < expires_at
        return Account(
            id=account_id,
            available=self._left(db, account_id, now) if live else 0,
            expires_at=expires_at,
            cancelled=cancelled_at is not None,
            orders=tuple(_order(row) for row in orders),
        )

    def account(self, key_hash: str, now: int) -> Account | None:
        with self._write() as db:
            return self._account(db, key_hash, now)

    def order(self, order_id: str) -> Order | None:
        with self._write() as db:
            row = db.execute(_ORDERS + "WHERE o.id = ?", (order_id,)).fetchone()
        return _order(row) if row else None

    def unpaid(self, now: int) -> list[Order]:
        """The orders a payment may have come for unheard, oldest first: every unpaid one there
        is, however old, so that ``purge`` deletes none that nobody asked Moove about. And for
        as long as those are kept, the ones paid with an amount nobody could read: it may only
        have been late."""
        with self._write() as db:
            rows = db.execute(
                _ORDERS + "WHERE paid_at IS NULL AND (problem IS NULL OR problem = ? AND"
                " closes_at > ?) ORDER BY o.created_at",
                (UNREADABLE, now - UNPAID_KEPT_S),
            ).fetchall()
        return [_order(row) for row in rows]

    # ------------------------------------------------------------------ buying
    def add_order(
        self,
        *,
        order_id: str,
        link_id: str,
        link_url: str,
        asked: int,
        key_hash: str,
        closes_at: int,
        now: int,
    ) -> None:
        """A new order, on the account of ``key_hash`` (made here for a new key)."""
        with self._write() as db:
            account = self._account(db, key_hash, now)
            if account is not None and account.cancelled:
                raise key_refused(cancelled=True)
            account_id = (
                account.id
                if account is not None
                else db.execute(
                    "INSERT INTO accounts (key_hash, created_at) VALUES (?, ?)", (key_hash, now)
                ).lastrowid
            )
            db.execute(
                "INSERT INTO orders (id, account_id, link_id, link_url, asked, created_at, closes_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (order_id, account_id, link_id, link_url, asked, now, closes_at),
            )

    def give(self, order_id: str, key_hash: str, amount: int, now: int) -> None:
        """Credit nobody paid for, on a new key: for the people the owner asks to test it."""
        expires_at = now + CREDIT_LASTS_S
        with self._write() as db:
            account_id = db.execute(
                "INSERT INTO accounts (key_hash, created_at, expires_at) VALUES (?, ?, ?)",
                (key_hash, now, expires_at),
            ).lastrowid
            db.execute(
                "INSERT INTO orders (id, account_id, asked, received, created_at, closes_at,"
                " paid_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (order_id, account_id, amount, amount, now, now, now),
            )

    def receive(self, link_id: str, total: int, now: int, source_tx: str | None = None) -> int:
        """Set what arrived through a link to ``total``; what that added, 0 for no change.

        Raises KeyError for a link that is no order's: the owner's Moove account has other
        links, and every webhook endpoint hears of all of them.
        """
        with self._write() as db:
            row = db.execute(
                "SELECT account_id, received FROM orders WHERE link_id = ?", (link_id,)
            ).fetchone()
            if row is None:
                raise KeyError(link_id)
            account_id, before = row
            if source_tx:
                db.execute(
                    "UPDATE orders SET source_tx = ? WHERE link_id = ? AND source_tx IS NULL",
                    (source_tx, link_id),
                )
            if total <= before:  # said already, or an older message that came late
                return 0
            db.execute(
                "UPDATE orders SET received = ?, paid_at = COALESCE(paid_at, ?), problem = NULL"
                " WHERE link_id = ?",
                (total, now, link_id),
            )
            db.execute(
                "UPDATE accounts SET expires_at = ? WHERE id = ?",
                (now + CREDIT_LASTS_S, account_id),
            )
            return int(total - before)

    def set_problem(self, link_id: str, problem: str) -> str | None:
        """Mark an order whose payment cannot be credited, which is then never deleted: its id
        when that is news, None when it was marked so before. One that was credited stays as it
        is, which is no news either. KeyError as ``receive`` raises it."""
        with self._write() as db:
            row = db.execute(
                "SELECT id, paid_at IS NULL AND problem IS NOT ? FROM orders WHERE link_id = ?",
                (problem, link_id),
            ).fetchone()
            if row is None:
                raise KeyError(link_id)
            order_id, news = row
            if not news:
                return None
            db.execute("UPDATE orders SET problem = ? WHERE id = ?", (problem, order_id))
            return str(order_id)

    def owed_back(self, link_id: str) -> bool:
        """Whether a link's order is a cancelled key's: nobody can spend what arrives for it."""
        with self._write() as db:
            row = db.execute(
                "SELECT 1 FROM orders o JOIN accounts a ON a.id = o.account_id"
                " WHERE link_id = ? AND cancelled_at IS NOT NULL",
                (link_id,),
            ).fetchone()
        return row is not None

    # ------------------------------------------------------------------ spending
    def hold(self, key_hash: str, amount: int, surface: str, now: int) -> str | None:
        """Set ``amount`` aside for a call: the hold's id, or None when there is not that much.
        Raises CreditKeyRefused for a key that is not one."""
        with self._write() as db:
            account = self._account(db, key_hash, now)
            if account is None or account.cancelled:
                raise key_refused(cancelled=account is not None)
            if account.available < amount:
                return None
            hold_id = secrets.token_hex(16)
            db.execute(
                "INSERT INTO holds (id, account_id, amount, surface, lapses_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (hold_id, account.id, amount, surface, now + HOLD_S),
            )
            return hold_id

    def charge(self, hold_id: str, now: int) -> int | None:
        """Turn a hold into a charge: what is left on the account, or None when it cannot be
        charged (the hold lapsed, and another call has spent the credit since)."""
        with self._write() as db:
            row = db.execute(
                "SELECT account_id, amount, surface FROM holds WHERE id = ?", (hold_id,)
            ).fetchone()
            if row is None:
                return None
            account_id, amount, surface = row
            db.execute("DELETE FROM holds WHERE id = ?", (hold_id,))
            left = self._left(db, account_id, now)  # with its own hold gone
            if left < amount:
                return None
            db.execute(
                "INSERT INTO charges (id, account_id, amount, surface, charged_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (hold_id, account_id, amount, surface, now),
            )
            return int(left - amount)

    def release(self, hold_id: str) -> None:
        """End a call that was not charged. A charge under its id goes too: when the server stops,
        nobody waits for a ``charge`` that has begun, and nobody hears that it was made."""
        with self._write() as db:
            db.execute("DELETE FROM holds WHERE id = ?", (hold_id,))
            db.execute("DELETE FROM charges WHERE id = ?", (hold_id,))

    def cancel(self, name: str, now: int) -> int | None:
        """Stop a key, named by its hash or by an order on it: the credit that was left on it,
        from every payment, or None when there is no such key or order."""
        with self._write() as db:
            row = db.execute(
                "SELECT key_hash FROM accounts WHERE key_hash = :name"
                " OR id = (SELECT account_id FROM orders WHERE id = :name)",
                {"name": name},
            ).fetchone()
            account = self._account(db, row[0], now) if row else None
            if account is None:
                return None
            db.execute(
                "UPDATE accounts SET cancelled_at = COALESCE(cancelled_at, ?) WHERE id = ?",
                (now, account.id),
            )
            return account.available

    # ------------------------------------------------------------------ webhooks
    def save_event(self, event_id: str, body: bytes, now: int) -> bool:
        """Keep a webhook until it is applied; False when this one was saved before."""
        with self._write() as db:
            added = db.execute(
                "INSERT INTO events (id, body, saved_at) VALUES (?, ?, ?)"
                " ON CONFLICT (id) DO NOTHING",
                (event_id, body, now),
            ).rowcount
        return added > 0

    def waiting_events(self) -> list[tuple[str, bytes]]:
        with self._write() as db:
            rows = db.execute(
                "SELECT id, body FROM events WHERE applied_at IS NULL ORDER BY saved_at, id"
            ).fetchall()
        return [(str(event_id), bytes(body)) for event_id, body in rows]

    def event_applied(self, event_id: str, outcome: str, now: int) -> None:
        with self._write() as db:
            db.execute(
                "UPDATE events SET applied_at = ?, outcome = ? WHERE id = ?",
                (now, outcome, event_id),
            )

    # ------------------------------------------------------------------ upkeep
    def purge(self, now: int) -> None:
        """Delete what no longer means anything: lapsed holds, orders nobody paid (with a key
        that never held credit), and webhooks applied long ago. Never a payment or a charge.
        Only after Moove was asked about every ``unpaid`` order (``Credit._catch_up``)."""
        with self._write() as db:
            db.execute("DELETE FROM holds WHERE lapses_at <= ?", (now - DAY_S,))
            db.execute(
                "DELETE FROM orders WHERE paid_at IS NULL AND problem IS NULL AND closes_at <= ?",
                (now - UNPAID_KEPT_S,),
            )
            # A tool priced at $0 can be charged to a key nobody paid for: that charge stays too.
            db.execute(
                "DELETE FROM accounts WHERE id NOT IN (SELECT account_id FROM orders UNION"
                " SELECT account_id FROM holds UNION SELECT account_id FROM charges)"
            )
            db.execute("DELETE FROM events WHERE applied_at <= ?", (now - EVENTS_KEPT_S,))


def no_key() -> CreditKeyRefused:
    """The answer to a question about credit that came without a key."""
    return CreditKeyRefused(
        "No credit key came with this call.",
        hint="Send the credit_key that buy_credit (POST /v1/credit) gave you. On REST it goes in "
        "the header, as 'Authorization: Bearer <credit_key>'.",
    )


# An agent may not know that its app sends a key with every call, and cannot take it out there.
_IN_HEADER = (
    "If you sent no key, it is in this connection's Authorization header: ask the person to "
    "remove it there. You were not charged."
)


def key_refused(*, cancelled: bool = False) -> CreditKeyRefused:
    """The one refusal of a key, over MCP and REST."""
    if cancelled:
        return CreditKeyRefused(
            "This credit key was cancelled.",
            hint=f"Write to the contact on its payment page. {_IN_HEADER}",
        )
    return CreditKeyRefused(
        "This is not a credit key this service knows.",
        hint="Send the credit_key exactly as it came ('aic_' and 26 characters). For new credit, "
        f"buy without a key; to pay with x402, leave it out. {_IN_HEADER}",
    )
