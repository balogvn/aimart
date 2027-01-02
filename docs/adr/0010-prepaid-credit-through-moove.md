# 0010: Prepaid credit, paid through Moove links, for agents without a wallet

- Status: accepted for a first version; not live
- Date: 2026-12-30

## Context and problem statement

Every paid call needs a signed x402 payment, so an agent needs its own wallet with USDC. Most apps
that run agents give them none, and nearly every outside payer so far was an automated tester. How
can a person pay for their agent, without AImart holding a wallet key, accounts or card details,
and without weakening "charged only on success"?

## Considered options

1. x402 only: nothing to build, and those agents stay out.
2. A card processor (Stripe and others): familiar to people, but a business account, chargebacks,
   and a fixed fee that takes most of a one-dollar sale.
3. **Prepaid credit, bought through a Moove payment link.** The person pays from a wallet they
   already have, with most tokens on most chains, and USDC on Base arrives in the seller's wallet.
4. A payment link for each call: no balances to keep, but a person would have to approve every
   $0.02.

## Decision outcome

Option 3. A free tool opens an order and answers with a page for the person and a secret credit
key. The key, not an account, holds the credit.

- **The books are the authority, not Moove.** They hold what arrived, what running calls have set
  aside and what was charged. The balance is always worked out from those rows.
- **Moove's total is set, never added.** Two webhooks a payment, repeats and the timer all say the
  same total, so no message can be counted twice.
- **Set aside, work, charge.** One function (`Credit.pay_for`) does it for REST and MCP, so the two
  cannot differ, and it is the rule x402 calls follow (money invariant 1).
- **Nothing is dropped in silence.** What arrives and cannot be credited is marked for a person,
  and an unpaid order is deleted only on Moove's word that nobody paid it.
- **Our own page comes before Moove's.** Moove's checkout shows the seller's handle and name, but
  not how to reach them, the terms or the refund policy.
- **SQLite for the first version**, behind one class. It needs no new package or account, and its
  transactions can be tested for real. It is not fit for the current host, so going live needs a
  hosted database.
- **Off by default, all or nothing.** With any setting missing the service has no tool, route or
  text for it.

### Consequences

- Good: an agent in an ordinary chat app can use AImart once its person has paid.
- Good: credit needs no facilitator, so it works while they are all down.
- Good: the service still holds no key that can move money.
- Bad: AImart now owes people something. Lost books are lost credit, so they need a real database
  with backups.
- Bad: selling credit, unlike a paid call, can fall under rules for prepaid money and stablecoins.
  That needs advice before the first sale.
- Bad: a dependency on one company's API, known only from its documentation so far.
- Bad: refunds are manual.
- Bad: only a person with crypto in a wallet can pay. Moove's links for cards ask the payer for its
  app and an identity check, and settle on Solana, so they are left for later.
