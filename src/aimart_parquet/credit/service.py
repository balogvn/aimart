"""Prepaid credit from the order to the last call it pays for (docs/credit.md).

``Credit.pay_for`` is the one place a call is charged to credit, for REST and MCP alike: the
price is set aside before the work and charged only once the work succeeded, and in every other
case it is given back and what the call stored is deleted, as an unsettled x402 call's is.

A payment is credited from two sides, and either is enough: Moove's signed webhook, saved
before it is answered and applied after, and a timer (``run``) that asks Moove about every
unpaid order once a minute. Both say how much has arrived through a link in all, so hearing it
twice changes nothing. What arrived and cannot be credited is marked for a person to look at,
and an unpaid order is deleted only once Moove has said that nobody paid it: no payment is
dropped in silence.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import secrets
import sqlite3
import time
from collections import OrderedDict, deque
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import anyio
import anyio.lowlevel
import anyio.to_thread
from pydantic import BaseModel, ConfigDict, Field

from aimart_parquet.api.middleware import client_ip
from aimart_parquet.artifacts import discard_withheld, outputs_of
from aimart_parquet.credit.keys import key_hash, new_key, read_key
from aimart_parquet.credit.ledger import (
    BUSY_S,
    UNREADABLE,
    Account,
    Ledger,
    Order,
    key_refused,
    no_key,
)
from aimart_parquet.credit.moove import Event, Moove, MooveError, read_event, signed_by_moove
from aimart_parquet.demand import (
    CREDIT,
    INTERRUPTED,
    NOT_CHARGED,
    REFUSED,
    SETTLE_FAILED,
    payment_outcome,
)
from aimart_parquet.errors import (
    AimartError,
    CreditKeyRefused,
    CreditUnavailable,
    InvalidRequest,
    NotEnoughCredit,
    TooManyRequests,
)
from aimart_parquet.payments.pricing import usd
from aimart_parquet.redact import keep_out

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

    from starlette.requests import Request

    from aimart_parquet.artifacts import ArtifactStore
    from aimart_parquet.config import Settings
    from aimart_parquet.demand import DemandSignals

log = logging.getLogger("aimart.credit")

DOLLAR = 1_000_000  # in atomic units of USDC
LINK_OPEN_S = 86_400  # a link can be paid for a day
CHECK_S = 60.0  # how often the timer asks Moove about unpaid orders
# New payment links in any minute. Moove takes 60 a minute from one key, and only a person's
# payment is worth one, so these sit far below it. Held in memory: a restart forgets them.
LINKS_PER_CALLER = 5
LINKS_IN_ALL = 20
CALLERS_KEPT = 10_000
# Open at once on one key: every call with it reads all of its orders. Calls refused in the same
# instant each open one, up to LINKS_PER_CALLER, and that must leave room to buy.
LINKS_PER_KEY = 20


class CreditOrder(BaseModel):
    """What ``POST /v1/credit`` takes."""

    model_config = ConfigDict(extra="forbid")

    amount_usd: int = Field(ge=1, description="How much credit to buy, in whole US dollars.")


class CreditOffer(BaseModel):
    """A page where a person can pay, and the key their payment puts credit on."""

    amount: str = Field(
        description="The credit it adds, e.g. '$5'. The person pays that in crypto, with the "
        "network's fee on top."
    )
    payment_page: str = Field(
        description="Show the person this whole link, with the part after '#'. It says what they "
        "are buying and from whom, and leads to Moove, where they pay."
    )
    closes_at: datetime = Field(description="When the link stops taking a payment.")
    credit_key: str = Field(
        description="Secret. Send it with each paid call: whoever has it can spend the credit."
    )
    next_step: str


class CreditStatus(BaseModel):
    """How much credit a key has."""

    credit_left: str = Field(description="What the key can still spend, e.g. '$4.98'.")
    expires_at: datetime | None = Field(
        default=None, description="A year after the latest payment."
    )
    payment_page: str | None = Field(
        default=None,
        description="A page to show the person: one that can still be paid, or that says whom to "
        "write to about a payment that has to be added by hand.",
    )
    message: str


class _Limit:
    """At most ``most`` in any minute for each name."""

    def __init__(self, most: int) -> None:
        self._most = most
        self._used: OrderedDict[str, deque[float]] = OrderedDict()

    def take(self, name: str, now: float) -> bool:
        used = self._used.setdefault(name, deque())
        self._used.move_to_end(name)
        while len(self._used) > CALLERS_KEPT:
            self._used.popitem(last=False)
        while used and used[0] <= now - 60:
            used.popleft()
        if len(used) >= self._most:
            return False
        used.append(now)
        return True


class Credit:
    """Sells credit, and charges calls to it."""

    def __init__(
        self,
        settings: Settings,
        ledger: Ledger,
        moove: Moove,
        *,
        store: ArtifactStore | None = None,
        demand: DemandSignals | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._settings = settings
        self._ledger = ledger
        self._moove = moove
        self._store = store
        self._demand = demand
        self._clock = clock
        self._per_caller = _Limit(LINKS_PER_CALLER)
        self._in_all = _Limit(LINKS_IN_ALL)
        self._under_way = 0  # calls whose price is set aside: ``aclose`` waits for their end

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        store: ArtifactStore,
        demand: DemandSignals,
        moove: Moove | None = None,
    ) -> Credit:
        """For settings that turn credit on (``credit.credit_enabled``)."""
        if (
            settings.credit_db is None
            or settings.moove_api_key is None
            or settings.moove_webhook_secret is None
        ):
            raise ValueError("prepaid credit is not configured")
        key = settings.moove_api_key.get_secret_value()
        keep_out(key, settings.moove_webhook_secret.get_secret_value())
        ledger = Ledger(settings.credit_db)
        if ledger.new:
            # Once, for a new service. Any other time the setting, the disk or a copy of the
            # books is wrong, and everybody's credit would seem to be gone.
            log.warning("new, empty credit books are made", extra={"file": str(settings.credit_db)})
        return cls(settings, ledger, moove or Moove(key), store=store, demand=demand)

    def now(self) -> int:
        return int(self._clock())

    async def _books[R](
        self, work: Callable[[], R], threads: anyio.CapacityLimiter | None = None
    ) -> R:
        """Ledger work, off the event loop. Once it has begun, one of anyio's cancellations waits
        for it (``to_thread``'s default). A server that stops cancels the task itself, which does
        not wait: what is written then, nobody hears of (``Ledger.release``)."""
        try:
            return await anyio.to_thread.run_sync(work, limiter=threads)
        except sqlite3.Error as exc:
            log.exception("the credit books did not answer")
            raise CreditUnavailable(
                "The credit balance could not be read.", hint="Retry shortly; you were not charged."
            ) from exc

    async def _account(self, key: str) -> tuple[str, Account]:
        """A key as it was issued, and its account; raises CreditKeyRefused."""
        if not key:
            raise no_key()
        known = read_key(key)
        if known is None:
            raise key_refused()
        account = await self._books(lambda: self._ledger.account(key_hash(known), self.now()))
        if account is None or account.cancelled:
            raise key_refused(cancelled=account is not None)
        return known, account

    # ------------------------------------------------------------------ buying
    def caller(self, request: Request | None) -> str:
        """Who asks for a payment link, for the limit on them: the address, as the service's
        rate limit reads it."""
        if request is None:
            return "unknown"
        return client_ip(
            request.scope,
            trust_forwarded_for=self._settings.trust_forwarded_for,
            trusted_hops=self._settings.trusted_proxy_hops,
        )

    async def buy(self, amount_usd: int, *, key: str | None, caller: str) -> CreditOffer:
        """Open an order for a person to pay: on ``key``'s credit, or on a new key."""
        most = self._settings.credit_max_usd
        if not 1 <= amount_usd <= most:
            raise InvalidRequest(
                f"amount_usd must be from 1 to {most}.",
                hint="Ask the person how many whole dollars of credit they want.",
            )
        known = new_key()
        if key:
            known, account = await self._account(key)
            now = self.now()
            if sum(order.awaited(now) for order in account.orders) >= LINKS_PER_KEY:
                raise TooManyRequests(
                    f"This key already has {LINKS_PER_KEY} payment links open.",
                    hint="Show the person a payment_page you already have for this key.",
                )
        return self._offer(await self._open(amount_usd * DOLLAR, known, caller), known)

    async def _open(self, asked: int, key: str, caller: str) -> Order:
        """A new payment link at Moove, and the order that waits for it."""
        now, moment = self.now(), self._clock()
        if not self._per_caller.take(caller, moment) or not self._in_all.take("", moment):
            raise TooManyRequests(
                "Too many payment links were opened.",
                hint="Wait a minute, or show the person a payment_page you already have.",
            )
        closes_at = now + LINK_OPEN_S
        try:
            link_id = await self._moove.create_link(
                asked,
                f"{usd(asked)} of AImart Parquet credit",
                datetime.fromtimestamp(closes_at, UTC),
            )
            link = await self._moove.link(link_id)
            if not link.is_for(asked):
                raise MooveError("the link asks for something else")
        except MooveError as exc:
            # The last is the owner's to fix: Moove's default wallet must be set to USDC on Base.
            log.error("no payment link", extra={"error": str(exc)})
            raise CreditUnavailable(
                "Moove did not open a payment link.",
                hint="Try again in a minute, or pay for the call with x402.",
            ) from None
        order_id = secrets.token_hex(16)  # no '-' to start it: the operator types it
        await self._books(
            lambda: self._ledger.add_order(
                order_id=order_id,
                link_id=link_id,
                link_url=link.url,
                asked=asked,
                key_hash=key_hash(key),
                closes_at=closes_at,
                now=now,
            )
        )
        order = await self.order(order_id)
        if order is None:
            raise CreditUnavailable("The order was not kept.", hint="Try again.")
        return order

    def _page(self, order: Order, key: str) -> str:
        # The key goes after '#', which no browser sends: only the person's own page shows it.
        return f"{self._settings.public_base_url}/credit/{order.id}#{key}"

    def _offer(self, order: Order, key: str) -> CreditOffer:
        return CreditOffer(
            amount=usd(order.asked),
            payment_page=self._page(order, key),
            closes_at=datetime.fromtimestamp(order.closes_at, UTC),
            credit_key=key,
            next_step=(
                "Show the person payment_page as a link and wait for them to pay. Then ask "
                "check_credit (GET /v1/credit) whether it has arrived, and send credit_key with "
                "each paid call. Tell them to keep the key too: it works in a new chat."
            ),
        )

    async def order(self, order_id: str) -> Order | None:
        return await self._books(lambda: self._ledger.order(order_id))

    async def check(self, key: str) -> CreditStatus:
        """What is left on a key, and what it is waiting for."""
        known, account = await self._account(key)
        now = self.now()
        waiting = next((order for order in account.orders if order.awaited(now)), None)
        stuck = next((order for order in account.orders if order.problem), None)
        ready = f"{usd(account.available)} can be spent now. " if account.available else ""
        if stuck is not None:
            message = (
                f"{ready}A payment arrived that has to be added by hand: the person should write "
                "to the contact on payment_page."
            )
            if waiting is not None:
                message += (
                    f" The payment of {usd(waiting.asked)} on another page has not arrived yet."
                )
        elif ready and waiting is not None:
            message = (
                f"{ready}The payment of {usd(waiting.asked)} on payment_page has not arrived yet."
            )
        elif ready:
            message = "Ready: send credit_key with each paid call."
        elif waiting is not None:
            message = "The payment has not arrived yet. It usually takes a few minutes."
        elif account.expires_at is not None and account.expires_at <= now:
            message = "This credit expired. Buy more to use the key again."
        else:
            message = "There is no credit on this key. Buy more to use it."
        shown = stuck or waiting
        return CreditStatus(
            credit_left=usd(account.available),
            expires_at=(
                datetime.fromtimestamp(account.expires_at, UTC) if account.expires_at else None
            ),
            payment_page=self._page(shown, known) if shown else None,
            message=message,
        )

    # ------------------------------------------------------------------ spending
    async def pay_for[R](
        self,
        key: str,
        price: int,
        surface: str,
        caller: str,
        work: Callable[[], Awaitable[R]],
        failure: Callable[[R], str | None],
    ) -> tuple[R, int | None]:
        """Run ``work`` and charge ``price`` for it once it succeeded: its result, and the
        credit then left, or None when it was not charged.

        ``failure`` says why a result is not one to charge for (a code), or None. Raises before
        the work CreditKeyRefused, or NotEnoughCredit with a page where a person can add more;
        after it CreditUnavailable when it could not be charged, and the result is withheld.
        """
        try:
            known, account = await self._account(key)
            hold = await self._books(
                lambda: self._ledger.hold(key_hash(known), price, surface, self.now())
            )
            if hold is None:
                raise await self._not_enough(known, account, price, caller)
        except (CreditKeyRefused, NotEnoughCredit) as exc:
            self._count(surface, REFUSED, exc.code)
            raise
        # What a cancellation (the caller left) finds here is what it is counted as.
        outcome, reason, left = INTERRUPTED, None, None
        with self._call(), outputs_of(self._store) as produced:
            try:
                result = await work()
                reason = failure(result)
                if reason is not None:
                    outcome = NOT_CHARGED
                else:
                    outcome, reason = SETTLE_FAILED, "credit_error"
                    charged = await self._charge(hold)
                    # Cut off while that was written: nobody gets the result, so it is undone.
                    outcome, reason = INTERRUPTED, None
                    await anyio.lowlevel.checkpoint_if_cancelled()
                    outcome, left = CREDIT, charged
            except Exception:
                if outcome == INTERRUPTED:  # the work's own
                    outcome, reason = NOT_CHARGED, "internal_error"
                raise
            finally:
                self._count(surface, outcome, reason)
                if left is None:
                    await self._give_back(hold, produced)
                elif self._store is not None and produced:
                    self._store.commit(produced)
        if left is not None:
            log.info("credit charged", extra={"surface": surface, "amount": price})
        return result, left

    @contextlib.contextmanager
    def _call(self) -> Iterator[None]:
        self._under_way += 1
        try:
            yield
        finally:
            self._under_way -= 1

    async def _charge(self, hold: str) -> int:
        left = await self._books(lambda: self._ledger.charge(hold, self.now()))
        if left is None:
            raise CreditUnavailable(
                "The credit set aside for this call was spent before it finished.",
                hint="Check what is left, then send the call again. You were not charged.",
            )
        return left

    async def _give_back(self, hold: str, produced: list[str]) -> None:
        """End an uncharged call: its credit is free again, and what it stored is deleted.
        Never raises: a hold nothing ended lapses by itself."""
        if self._store is not None and produced:
            discard_withheld(self._store, list(produced), reason="credit_not_charged")
        with anyio.CancelScope(shield=True):  # after a cancellation too: the caller left
            try:
                # With a limit of its own, so that it waits for no other call's thread.
                await self._books(lambda: self._ledger.release(hold), anyio.CapacityLimiter(1))
            except CreditUnavailable:
                log.warning("a credit hold is left to lapse")

    async def _not_enough(
        self, key: str, account: Account, price: int, caller: str
    ) -> NotEnoughCredit:
        """The refusal of a call the credit cannot pay, with a page where a person can add
        more: the one still open, else a new one for what they bought last. Unless the last
        payment that came has to be added by hand: then its page, and nothing more to pay."""
        now, orders = self.now(), account.orders
        came = next((order for order in orders if order.problem or order.paid_at is not None), None)
        stuck = came if came is not None and came.problem else None
        order = None if stuck else next((order for order in orders if order.awaited(now)), None)
        unpaid = order is not None and account.expires_at is None
        have = (
            "no credit yet: its payment has not arrived"
            if unpaid
            else (f"{usd(account.available)} left")
        )
        details = {"price": usd(price), "credit_left": usd(account.available)}
        hint = "Buy more credit, or pay this call with x402. You were not charged."
        if stuck is not None:
            details["payment_page"] = self._page(stuck, key)
            hint = (
                "Do not pay again: a payment arrived that has to be added by hand. The person "
                "should write to the contact on payment_page. Or pay this call with x402. You were "
                "not charged."
            )
        elif order is None and orders:
            # What they bought last, within today's limit: a free order can be above it.
            again = min(orders[0].asked, self._settings.credit_max_usd * DOLLAR)
            try:
                order = await self._open(again, key, caller)
            except AimartError:
                order = None  # Moove is down, or too many links: x402 is still offered
        if order is not None:
            details |= {"payment_page": self._page(order, key), "amount": usd(order.asked)}
            hint = (
                "Show the person payment_page to add credit, then send the call again; or pay "
                "this call with x402. You were not charged."
            )
        return NotEnoughCredit(
            f"This call costs {usd(price)}, and the credit key has {have}.", hint=hint, **details
        )

    def _count(self, surface: str, outcome: str, reason: object = None) -> None:
        if self._demand is not None:
            self._demand.payment(surface, payment_outcome(outcome, reason))

    # ------------------------------------------------------------------ payments that arrive
    async def hear(self, raw: bytes, signature: str | None, timestamp: str | None) -> bool:
        """Save a webhook that Moove signed; False, with nothing kept, for any other. ``work``
        applies it: Moove waits ten seconds for an answer, and asks for one before the work."""
        secret = self._settings.moove_webhook_secret
        if secret is None or not signed_by_moove(
            raw, signature, timestamp, secret.get_secret_value(), self._clock()
        ):
            log.warning("a webhook without Moove's signature was refused")
            return False
        # By its content: the id Moove sends in a header is not part of what it signs.
        event_id = hashlib.sha256(raw).hexdigest()
        await self._books(lambda: self._ledger.save_event(event_id, raw, self.now()))
        return True

    async def work(self) -> None:
        """Apply every webhook saved and not yet applied."""
        for event_id, raw in await self._books(self._ledger.waiting_events):
            try:
                event = read_event(raw)
            except ValueError:
                log.error("a webhook from Moove could not be read")
                outcome = "unreadable"
            else:
                outcome = "not used" if event is None else await self._receive(event)
            await self._books(
                lambda event_id=event_id, outcome=outcome: self._ledger.event_applied(  # type: ignore[misc]
                    event_id, outcome, self.now()
                )
            )

    async def _receive(self, told: Event) -> str:
        """Credit what has arrived through a link; what that came to, for the books. What cannot
        be credited is marked on its order, whose page then says whom to write to."""
        link, total = {"link": told.link_id}, told.received
        try:
            if total is None or not told.in_usdc:
                problem = UNREADABLE if total is None else "not in USDC on Base"
                order = await self._books(lambda: self._ledger.set_problem(told.link_id, problem))
                if order is not None:
                    log.error(
                        "a payment for credit needs a person: %s",
                        problem,
                        extra={**link, "order": order},
                    )
                return problem
            added = await self._books(
                lambda: self._ledger.receive(told.link_id, total, self.now(), told.source_tx)
            )
        except KeyError:
            # Another of the owner's links on the same account. Or an order's, paid after it was
            # deleted: that page tells the person to write, and this line says what came.
            log.warning("a payment came through a link that is no order's", extra=link)
            return "not an order's link"
        if not added:
            return "said before"
        log.info("credit bought", extra={**link, "amount": added})
        if await self._books(lambda: self._ledger.owed_back(told.link_id)):
            log.error("a payment came for a cancelled credit key: send it back", extra=link)
        return "credited"

    async def _catch_up(self) -> None:
        """Ask Moove about every order nobody is known to have paid, then delete those that are
        over. One step, so that nothing is deleted while Moove does not answer: a payment whose
        webhooks were lost meanwhile is still found when it does. And by the clock as it was
        before Moove was asked: a machine that sleeps through the answer can wake days later."""
        asked_at = self.now()
        orders = await self._books(lambda: self._ledger.unpaid(asked_at))
        wanted = {order.link_id for order in orders if order.link_id}
        if wanted:
            async for told in self._moove.paid(wanted, orders[0].created_at):
                await self._receive(told)
        await self._books(lambda: self._ledger.purge(asked_at))

    async def tick(self) -> None:
        """What the timer does: finish what the webhooks left, find payments they missed, and
        forget what is over."""
        for step in (self.work, self._catch_up):
            try:
                await step()
            except MooveError as exc:
                log.warning("payments could not be looked up at Moove", extra={"error": str(exc)})
            except Exception:  # the timer must outlive any one bad round
                log.exception("a credit check failed")

    async def run(self) -> None:
        while True:
            await self.tick()
            await anyio.sleep(CHECK_S)

    async def aclose(self) -> None:
        await self._moove.aclose()
        # A server that stops cuts off the calls under way without waiting for them, and each
        # needs the books once more, to give its credit back.
        with anyio.move_on_after(2 * BUSY_S):
            while self._under_way:  # noqa: ASYNC110 - once, as the server stops
                await anyio.sleep(0.02)
        self._ledger.close()
