"""Prepaid credit: a person pays once through a Moove payment link, and their agent spends it.

For agents that cannot sign an x402 payment, which is most apps that run one. ``buy_credit``
opens an order and answers with a page to show the person and a secret credit key; the page
says who sells the credit and on what terms, and links to Moove, where the person pays from a
wallet they already have. The agent then sends its key with each paid call, and AImart sets the
price aside, does the work, and charges only when it succeeded: the rule x402 calls follow.

* ``keys.py``: the credit key, and where a call carries it.
* ``ledger.py``: the books (SQLite): orders, what arrived, what is set aside, what was charged.
* ``moove.py``: Moove's API and its signed webhooks.
* ``page.py``: what the person reads before paying.
* ``service.py``: ``Credit``, which ties them together, and the timer that finds missed payments.

Off unless every setting in ``SETTINGS`` is there: then no tool, route or text mentions it. It
has only been run against a stand-in for Moove (tests), never the real API: docs/credit.md says
what is missing before it can go live.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from aimart_parquet.config import NetworkMode

if TYPE_CHECKING:
    from aimart_parquet.config import Settings

SETTINGS = (
    "moove_api_key",
    "moove_webhook_secret",
    "credit_db",
    "credit_seller_name",
    "credit_seller_contact",
)


def why_off(settings: Settings) -> str | None:
    """What keeps credit from being served though some of it is configured; None when nothing
    is configured, or everything is."""
    missing = [name for name in SETTINGS if not getattr(settings, name)]
    if len(missing) == len(SETTINGS):
        return None
    if missing:
        return "set " + ", ".join(f"AIMART_{name.upper()}" for name in missing)
    if settings.network_mode is not NetworkMode.MAINNET:
        # Moove has no test network: a link made on a test deployment asks for real money.
        return "it takes real money, so it needs AIMART_NETWORK_MODE=mainnet"
    if not settings.payments_enabled:
        return "payments are off, so every call is free"
    return None


def credit_enabled(settings: Settings) -> bool:
    """Whether this deployment sells prepaid credit."""
    return bool(settings.moove_api_key) and why_off(settings) is None
