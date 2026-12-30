"""Moove's side of prepaid credit: payment links through its API, and its signed webhooks.

Written from Moove's documentation (docs.moove.xyz, read 2026-12-29) and not yet run against
the real service: it has no test mode, and only the owner can make a key. What the docs say and
this relies on:

* ``POST /v1/payment-link`` answers with the link's ``id`` and ``url`` alone. The money settles
  in the token of the account's *default wallet*, and ``toAmount`` counts in that token: "5" on
  an account that settles in ETH asks for five ETH. So a new link is read back, and shown to
  nobody unless it asks for what was meant, in USDC on Base (``is_for``).
* ``receivedAmount`` is the total that has settled through the link, and one payment makes a
  single-use link ``completed``.
* One payment on a single-use link sends two webhooks, each with its own event id, in either
  order, and each up to six times over about 15 hours until it is answered with a 2xx. After
  that only the timer finds the payment.

The API key is a Receive Agent's: it creates and reads payment links and can move nothing.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from aimart_parquet.demand import payment_reason
from aimart_parquet.payments.pricing import atomic_to_usd

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Collection

API = "https://api.moove.xyz"
HOSTS = ("moove.xyz", "www.moove.xyz")  # where a payment link may lead
BASE = "8453"
USDC_ON_BASE = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
TIMEOUT_S = 15.0
MAX_PAGES = 100  # of 10 links; a search that needs more has not finished, and says so
CLOCK_SLACK_S = 3600  # between Moove's clock and this one
TOLERANCE_S = 300  # how old a webhook's signature may be
_AMOUNT = re.compile(r"[0-9]{1,12}(\.[0-9]{1,18})?")
_TX = re.compile(r"[0-9A-Za-z]{32,128}")  # a transaction's hash (EVM) or signature (Solana)


class MooveError(Exception):
    """Moove did not do what was asked. Its text is a short code, never an answer's words."""


def atomic(text: str) -> int:
    """'4.98' -> 4980000. Exact: ValueError for anything that is not a whole number of units."""
    if not _AMOUNT.fullmatch(text):
        raise ValueError("not an amount")
    units = Decimal(text) * 10**6
    if units != units.to_integral_value():
        raise ValueError("more decimals than USDC has")
    return int(units)


# ------------------------------------------------------------------------------ links
class _Chain(BaseModel):
    id: str


class _Token(BaseModel):
    address: str
    chain: _Chain


class PaymentLink(BaseModel):
    """What the service reads of a link; Moove's other fields are left alone."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    url: str
    status: str
    to_amount: str = Field(alias="toAmount")
    received_amount: str | None = Field(default=None, alias="receivedAmount")
    max_usage: int | None = Field(default=None, alias="maxUsage")
    token: _Token

    @property
    def in_usdc(self) -> bool:
        return is_usdc(self.token.chain.id, self.token.address)

    def is_for(self, asked: int) -> bool:
        """Whether paying it once pays exactly ``asked``, in USDC on Base, on Moove's site."""
        try:
            url, wants = urlsplit(self.url), atomic(self.to_amount)
        except ValueError:
            return False
        return (
            self.in_usdc
            and wants == asked
            and self.max_usage == 1
            and url.scheme == "https"
            and url.netloc in HOSTS
        )


def is_usdc(chain_id: object, token_address: object) -> bool:
    return str(chain_id) == BASE and str(token_address).lower() == USDC_ON_BASE


@dataclass(frozen=True)
class Event:
    """What Moove says has arrived through one link: in a webhook, or in its list of paid ones."""

    link_id: str
    # In all, in USDC. None when it was paid and how much cannot be read; 0 for another token,
    # whose amount is not read: it has decimals of its own, and nothing is credited from it.
    received: int | None
    in_usdc: bool
    source_tx: str | None = None  # the payer's transaction, on the chain they paid from


class Moove:
    def __init__(self, api_key: str, *, http: httpx.AsyncClient | None = None) -> None:
        self._key = api_key
        # httpx follows no redirect unless told to, so the key goes to this one host.
        self._http = http or httpx.AsyncClient(base_url=API, timeout=TIMEOUT_S)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _ask(self, method: str, path: str, *, public: bool = False, **sent: Any) -> Any:
        headers = {} if public else {"X-API-Key": self._key}
        try:
            answer = await self._http.request(method, path, headers=headers, **sent)
        except httpx.HTTPError as exc:
            raise MooveError(type(exc).__name__) from None
        try:
            body = answer.json()
        except ValueError:
            body = None
        if not answer.is_success:
            raise MooveError(f"http_{answer.status_code} {_code(body)}")
        if not isinstance(body, dict):
            raise MooveError("unreadable answer")
        return body

    async def create_link(self, asked: int, description: str, closes_at: datetime) -> str:
        """A new single-use link for ``asked``; its id. Read it back before showing it."""
        body = await self._ask(
            "POST",
            "/v1/payment-link",
            json={
                "toAmount": atomic_to_usd(asked),
                "description": description,
                "maxUsage": 1,
                "expirationDate": closes_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        )
        link_id = body.get("id")
        if not isinstance(link_id, str) or not re.fullmatch(r"[\w-]{1,100}", link_id, re.ASCII):
            raise MooveError("unreadable answer")
        return link_id

    async def link(self, link_id: str) -> PaymentLink:
        """One link, from the public endpoint its checkout page reads (no key sent)."""
        return _link(await self._ask("GET", f"/v1/payment-link/{link_id}", public=True))

    async def paid(self, wanted: Collection[str], since: int) -> AsyncIterator[Event]:
        """What arrived through each of the ``wanted`` links that was paid.

        From the account's list of completed links, newest first and ten a page, so it stops
        at a page that is older throughout than the oldest one wanted (made at ``since``). Only
        completed ones: however many links are opened and never paid, the search is no longer
        for them.

        One it does not name was not paid: a search that could not be finished raises
        MooveError, after what it found. The books delete an order on that word.
        """
        missing, offset = set(wanted), 0
        for _ in range(MAX_PAGES):
            page = await self._ask(
                "GET", "/v1/payment-link", params={"status": "completed", "offset": offset}
            )
            links, following = page.get("data"), page.get("nextOffset")
            last = following is None
            if not isinstance(links, list) or not (
                last or (isinstance(following, int) and following > offset)
            ):
                raise MooveError("unreadable answer")
            for entry in links:
                # Only ours are read: one the owner made by hand can be of another kind.
                link_id = entry.get("id") if isinstance(entry, dict) else None
                if isinstance(link_id, str) and link_id in missing:
                    missing.discard(link_id)
                    yield _arrived(link_id, entry)
            # A page can be empty and not the last: Moove counts links it leaves out.
            past = links and all(_made_at(link) < since - CLOCK_SLACK_S for link in links)
            if not missing or last or past:
                return
            offset = following
        raise MooveError("more paid links than one search reads")


def _link(entry: dict[str, Any]) -> PaymentLink:
    try:
        return PaymentLink.model_validate(entry)
    except ValidationError:
        raise MooveError("unreadable link") from None


def _arrived(link_id: str, entry: dict[str, Any]) -> Event:
    """What a paid link in the list says. It was paid, so no amount, or none that can be read,
    is None and not 0: that would be believed, and its order forgotten."""
    try:
        link = _link(entry)
    except MooveError:
        return Event(link_id, None, in_usdc=False)
    if not link.in_usdc:
        return Event(link_id, 0, in_usdc=False)
    try:
        total = atomic(link.received_amount or "0")
    except ValueError:
        total = 0
    return Event(link_id, total or None, in_usdc=True)


def _made_at(entry: Any) -> float:
    """When a link in the list was made; never "too old" when that cannot be read."""
    try:
        return datetime.fromisoformat(entry["dateCreated"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return float("inf")


def _code(body: Any) -> str:
    """Moove's own error code ('payment_link_account_not_ready'), as a word safe to log."""
    try:
        return payment_reason(body["errors"][0]["code"])
    except (KeyError, IndexError, TypeError):
        return "no code"


# ------------------------------------------------------------------------------ webhooks
def signed_by_moove(
    raw: bytes, signature: str | None, timestamp: str | None, secret: str, now: float
) -> bool:
    """Whether Moove signed exactly these bytes, less than ``TOLERANCE_S`` ago.

    ``Moove-Signature`` is ``v1=`` and the hex HMAC-SHA256 of ``<Moove-Timestamp>.<raw body>``,
    keyed by the endpoint's secret with its ``whsec_`` prefix. The time is part of what is
    signed, so an old message cannot be sent again with a new one.
    """
    if not signature or not timestamp or not re.fullmatch(r"[0-9]{1,12}", timestamp, re.ASCII):
        return False
    if abs(now - int(timestamp)) > TOLERANCE_S:
        return False
    signed = hmac.new(secret.encode(), timestamp.encode() + b"." + raw, hashlib.sha256)
    # Bytes: compare_digest refuses text that is not ASCII, and a header can hold any byte.
    return hmac.compare_digest(f"v1={signed.hexdigest()}".encode(), signature.encode())


def read_event(raw: bytes) -> Event | None:
    """A signed webhook's content; None for a type this service has no use for.

    Raises ValueError when it is not what the docs describe: the timer finds the payment then.
    """
    body = json.loads(raw)  # its errors are ValueErrors
    try:
        if body["type"] not in {"payment_link.transaction.succeeded", "payment_link.completed"}:
            return None
        data = body["data"]
        paid = data.get("transaction") or {}
        source = paid.get("sourceTransaction")
        in_usdc = is_usdc(data["chainId"], data["tokenAddress"])
        return Event(
            link_id=str(data["paymentLinkId"]),
            received=atomic(data["receivedAmount"]) if in_usdc else 0,
            in_usdc=in_usdc,
            source_tx=source if isinstance(source, str) and _TX.fullmatch(source) else None,
        )
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("not a payment link event") from exc
