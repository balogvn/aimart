"""The page a person reads before they pay for credit: who sells it, what it buys, the terms.

Moove asks a seller to show who they are, how to reach them, and their terms, delivery,
cancellation and refund policy before the payment. Its own checkout shows the seller's handle
and name, and none of the rest. The Moove link is at the bottom, after all of it.

The credit key is in the page's address after '#', the part a browser never sends: the page
shows it to its owner with a small script, and neither the server, its logs nor Moove sees it.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from html import escape
from typing import TYPE_CHECKING

from aimart_parquet.payments.pricing import BY_KEY, usd, usd_to_atomic

if TYPE_CHECKING:
    from aimart_parquet.config import Settings
    from aimart_parquet.credit.ledger import Order

_STYLE = """
:root { color-scheme: light dark; --ink: #1c2430; --soft: #5b6675; --paper: #fff;
  --line: #d9dee5; --tint: #f3f6f9; --go: #0b6b4f; --on-go: #fff; }
@media (prefers-color-scheme: dark) { :root { --ink: #e8ecf1; --soft: #a3afbd; --paper: #12171e;
  --line: #2f3945; --tint: #1b222b; --go: #4fd1a5; --on-go: #06231a; } }
* { box-sizing: border-box; }
body { margin: 0; background: var(--paper); color: var(--ink);
  font: 1rem/1.55 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 38rem; margin: 0 auto; padding: 2rem 1.25rem 4rem; }
h1 { font-size: 1.75rem; line-height: 1.2; margin: 0 0 .5rem; text-wrap: balance; }
h2 { font-size: 1.05rem; margin: 2rem 0 .5rem; }
p, dl, table { margin: 0 0 1rem; }
a { color: var(--go); }
.soft { color: var(--soft); }
table { width: 100%; border-collapse: collapse; }
td { padding: .5rem 0; border-top: 1px solid var(--line); }
td + td { text-align: right; font-variant-numeric: tabular-nums; }
dt { font-weight: 600; }
dd { margin: 0 0 .75rem; }
.box { background: var(--tint); border: 1px solid var(--line); border-radius: .5rem;
  padding: 1rem; margin: 1.5rem 0; }
.box p:last-child { margin: 0; }
code { font: .95rem/1.4 ui-monospace, "SF Mono", Menlo, monospace; overflow-wrap: anywhere; }
.pay { display: block; text-align: center; background: var(--go); color: var(--on-go);
  font-weight: 600; text-decoration: none; padding: .9rem 1rem; border-radius: .5rem;
  margin: 1.5rem 0 .75rem; }
.pay:focus-visible, a:focus-visible { outline: 3px solid var(--ink); outline-offset: 2px; }
"""

# The key is read from the address and shown as text; coming back from Moove's tab reloads the
# page, which then says whether the payment has arrived.
_SCRIPT = """
const key = location.hash.slice(1), box = document.getElementById("keybox");
if (box && /^aic_[a-z2-7]{26}$/.test(key)) {
  document.getElementById("key").textContent = key;
  box.hidden = false;
}
let left = false;
document.addEventListener("visibilitychange", () => {
  if (document.hidden) left = true;
  else if (left && document.getElementById("pay")) location.reload();
});
"""


def _day(at: int) -> str:
    """'29 December 2026, 14:05 UTC'"""
    when = datetime.fromtimestamp(at, UTC)
    return f"{when.day} {when:%B %Y, %H:%M} UTC"


def _contact(contact: str) -> str:
    link = contact if contact.startswith("https://") else f"mailto:{contact}"
    return f'<a href="{escape(link)}">{escape(contact)}</a>'


def _prices(settings: Settings, amount: int) -> str:
    """What the amount buys, from the one price table."""
    rows = []
    for key, what, unit in (
        ("convert", "Turn a messy file into a clean table", "files"),
        ("query", "Answer a question about a table", "questions"),
        ("preview", "Show the first rows of a table", "times"),
        ("inspect", "Describe a table", "times"),
    ):
        price = usd_to_atomic(BY_KEY[key].price(settings))
        cost = f"{usd(price)} each, up to {amount // price:,} {unit}" if price else "free"
        rows.append(f"<tr><td>{what}</td><td>{cost}</td></tr>")
    return f"<table>{''.join(rows)}</table>"


def _terms(settings: Settings, order: Order) -> str:
    """The terms that apply to an order as it stands: before it is paid, once it was, or given."""
    contact = _contact(settings.credit_seller_contact or "")
    seller = (
        f"{escape(settings.credit_seller_name or '')}, who runs AImart Parquet. "
        f"Questions: {contact}."
    )
    use = (
        "What it can be used for",
        "Calls to AImart Parquet only. A call that fails isn't charged. Credit can't be "
        "cashed out or moved to someone else.",
    )
    lasts = ("How long it lasts", "A year from your latest payment.")
    refunds = (
        "Refunds",
        "If a payment goes wrong, or AImart closes while you have credit left, write to "
        f"{contact} and the money is sent back by hand, in USDC.",
    )
    if order.link_id is None:  # given, not sold: there is nothing to send back
        terms = [("Who it is from", seller), use, ("How long it lasts", "A year.")]
    elif order.paid_at is not None:
        terms = [("Who you paid", seller), use, lasts, refunds]
    else:
        delivery = (
            "Delivery",
            "The credit is added when Moove confirms your payment, usually within minutes. "
            "There is nothing to install and no account to make.",
        )
        cancelling = (
            "Changing your mind",
            "Until you pay, just close this page. This link closes by itself on "
            f"{_day(order.closes_at)}.",
        )
        terms = [("Who you are paying", seller), delivery, use, lasts, cancelling, refunds]
    return "<dl>" + "".join(f"<dt>{name}</dt><dd>{text}</dd>" for name, text in terms) + "</dl>"


_KEY_BOX = """
<div class="box" id="keybox" hidden>
<p><strong>Your credit key</strong><br><code id="key"></code></p>
<p class="soft">{who_has_it}Keep a copy to use this credit in a new chat, and keep
it private: anyone who has it can spend the credit.</p>
</div>
"""


def _key_box(order: Order) -> str:
    # No agent asked for free credit, so none has its key yet.
    return _KEY_BOX.format(who_has_it="Your agent already has it. " if order.link_id else "")


def order_page(settings: Settings, order: Order, now: int) -> tuple[str, dict[str, str]]:
    """The page of one order, and the headers it needs."""
    asked, contact = usd(order.asked), _contact(settings.credit_seller_contact or "")
    if order.cancelled:
        body = (
            "<h1>This credit was cancelled</h1>"
            f"<p>Its key no longer works. If you didn't ask for that, write to {contact} and "
            f"mention order <code>{escape(order.id)}</code>.</p>"
        )
    elif order.problem:
        body = (
            "<h1>Your payment needs a person to look at it</h1>"
            "<p>Something arrived, but not in the form this service can add by itself. "
            f"Your money isn't lost: write to {contact} and mention order "
            f"<code>{escape(order.id)}</code>.</p>"
        )
    elif order.paid_at is not None:
        added, then = "Paid", "You can close this page and tell your agent to carry on."
        if order.link_id is None:
            added = "Free"
            then = "Give your agent the key below: it sends the key with each paid call."
        body = (
            f"<h1>{added}: {usd(order.received)} of credit added</h1><p>{then}</p>"
            f"{_key_box(order)}<h2>Your terms</h2>{_terms(settings, order)}"
        )
    elif not order.awaited(now):
        body = (
            "<h1>This payment link has closed</h1>"
            "<p>No payment has arrived through it. If you still want credit, ask your agent for a new "
            f"link. If you did pay, write to {contact} and mention order "
            f"<code>{escape(order.id)}</code>.</p>"
        )
    else:
        body = (
            f"<h1>Buy {asked} of AImart credit</h1>"
            "<p>Your AI agent asked for this. You pay once, and it spends the credit on "
            "cleaning and reading data files. It can never spend more than you put in.</p>"
            f"<h2>What {asked} buys</h2>{_prices(settings, order.asked)}"
            f"<h2>Before you pay</h2>{_terms(settings, order)}{_key_box(order)}"
            f'<a class="pay" id="pay" href="{escape(order.link_url or "")}" target="_blank" '
            f'rel="noopener noreferrer">Pay {asked} with Moove</a>'
            '<p class="soft">This opens moove.xyz, where you pay in crypto from your own wallet. '
            "Your network's fee comes on top, and so does the cost of converting if you pay with "
            "anything but USDC on Base. Come back to this page afterwards to see that it arrived.</p>"
        )
    return _document("AImart credit", body)


def missing_page(settings: Settings) -> tuple[str, dict[str, str]]:
    contact = _contact(settings.credit_seller_contact or "")
    return _document(
        "AImart credit",
        "<h1>There is no such order</h1><p>Check the link, or ask your agent for a new one. An "
        "order nobody pays for is deleted two days after its link closes.</p>"
        f"<p>If you did pay, write to {contact} and say when, and how much.</p>",
    )


def _document(title: str, body: str) -> tuple[str, dict[str, str]]:
    nonce = secrets.token_urlsafe(16)
    html = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{title}</title><style nonce="{nonce}">{_STYLE}</style></head>'
        f'<body><main>{body}</main><script nonce="{nonce}">{_SCRIPT}</script></body></html>'
    )
    headers = {
        "Content-Security-Policy": (
            f"default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        ),
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "X-Robots-Tag": "noindex",
        "Cache-Control": "no-store",
    }
    return html, headers
