# Prepaid credit (a first version, not live)

Most apps that run an agent give it no wallet, so it cannot sign an x402 payment. With prepaid
credit a **person pays once**, through a [Moove](https://www.moove.xyz) payment link, and their
agent spends that credit call by call at the same prices.

**Status, 30 December 2026:** the hosted service does not sell credit. The code is off unless an
operator sets it up, and it has only been run against a stand-in for Moove, never the real
service or real money. [Before it goes live](#before-it-goes-live) says what is missing.

Why it is built this way: [ADR 0010](adr/0010-prepaid-credit-through-moove.md).

## What happens

1. The agent calls the free `buy_credit` tool (or `POST /v1/credit`) with 1 to 5 dollars.
2. AImart makes a Moove payment link for exactly that, for one payment, open for 24 hours. It
   reads the link back and shows it to nobody unless it asks for that amount in USDC on Base.
3. The agent gets a page to show the person, and a secret **credit key**.
4. The page says who sells the credit and how to reach them, what it buys, and the terms,
   delivery, cancellation and refunds. The Moove link is at the bottom.
5. The person pays on Moove, in crypto from their own wallet, with their network's fee on top.
   Moove tells AImart with a signed webhook. If that never comes, a timer that asks Moove once a
   minute finds the payment.
6. The agent sends the key with each paid call. The price is **set aside, the work is done, and
   the price is charged only if it succeeded**. A failed call gives the credit back and its
   output is deleted, as for x402.
7. When the credit runs out, the agent gets a page to add more, beside the usual x402 price.

## What an agent sends

| | MCP | REST |
|---|---|---|
| buy, or add to a key it has | `buy_credit(amount_usd, credit_key)` | `POST /v1/credit` `{"amount_usd": 5}` |
| what is left | `check_credit(credit_key)` | `GET /v1/credit` |
| pay for a call | the `credit_key` argument, or the connection's header | `Authorization: Bearer <credit_key>` |

A charged call says so: a last line of text and `_meta["aimart/credit"]` on MCP, the
`AImart-Credit-Charged` and `AImart-Credit-Left` headers on REST. A call that carries both an
x402 payment and a key is paid with x402.

| code | HTTP | what it means |
|---|---:|---|
| `not_enough_credit` | 402 | the message says what is left; `payment_page` is where a person can add more |
| `credit_key_refused` | 403 | not a key this service knows, or a cancelled one; or no key came with a question about credit |
| `rate_limited` | 429 | too many payment links in a minute (5 a caller, 20 in all), or 20 open on one key |
| `credit_unavailable` | 503 | Moove did not open a link, or the books did not answer; never charged |

On MCP, too little credit comes as the usual x402 quote, with the same words in `error`, and
`price`, `credit_left`, `payment_page` and `amount` in `credit`. When the last payment that came
has to be added by hand, `amount` is left out, there and on REST: nobody should pay again.

## The rules it keeps

- **One payment is credited once.** One payment sends two webhooks, each can come again, and the
  timer sees the same payment. All of them say how much has arrived *in all*, so the books set
  that total and never add to it.
- **Nobody spends more than was paid**, however many calls run at once: every change to the books
  is one transaction that holds the write lock from its start.
- **Only Moove can say that money arrived.** A webhook counts only with Moove's signature over
  its exact bytes, less than 5 minutes old. It is saved before it is answered.
- **No payment is dropped in silence.** Money that is not USDC on Base, or whose amount cannot be
  read, is never turned into credit: the order is marked, an error is logged, and the page tells
  the person to write to the seller. An amount that could not be read is looked up again until two
  days after the link closed, in case Moove only named it late. An unpaid order is deleted only
  once Moove has answered that nobody paid it, however long Moove was out of reach.
- **The key is a secret, and is treated as one.** Only its SHA-256 is stored, every log line and
  every `request_capability` text is cleaned of it, and on the page it sits after the `#` of the
  address, which a browser never sends. The service holds no wallet key, as before: Moove's API
  key can only make and read payment links.

## Setting it up

All five are needed, on `AIMART_NETWORK_MODE=mainnet` (Moove has no test network). With some of
them, the service logs what is missing and sells no credit.

| setting | what it is |
|---|---|
| `AIMART_MOOVE_API_KEY` | the key of a Moove **Receive Agent** (secret) |
| `AIMART_MOOVE_WEBHOOK_SECRET` | the signing secret of the webhook endpoint (secret) |
| `AIMART_CREDIT_DB` | the SQLite file of the books, on a disk that one running service writes and that outlives it; inside `AIMART_ARTIFACT_DIR` only in a folder whose name starts with a dot |
| `AIMART_CREDIT_SELLER_NAME` | who sells the credit, shown before the person pays |
| `AIMART_CREDIT_SELLER_CONTACT` | an email or `https://` address for questions and refunds |
| `AIMART_CREDIT_MAX_USD` | the most one payment buys; 5 unless set |

At Moove, the account needs a claimed Moove Handle and a default wallet set to USDC on Base: it
makes no payment link without them, or one this service refuses to show. The webhook endpoint is
`https://YOUR-SERVICE/v1/credit/moove`.

## The operator's part

On the machine that holds the books:

- `aimart-parquet credit give 5` makes a key with free credit, 1 to 20 whole dollars, for someone
  who tests it, and prints its page. It needs `AIMART_PUBLIC_BASE_URL`, for the address.
- `aimart-parquet credit cancel "<address>"` stops a key that leaked or was refunded. Paste the
  page's address in quotes, or the order id in it, or the key itself. It stops the **whole key**,
  with the credit from every payment on it, and says how much was left.
- Refunds are sent by hand from the seller's own wallet. Cancel the key first, and close an open
  link in Moove's dashboard: its API cannot.
- **Back up the books with `sqlite3 <file> ".backup copy.sqlite3"`.** While the service runs, the
  newest payments are in two files beside the one `AIMART_CREDIT_DB` names (`-wal` and `-shm`),
  and a copy of that one alone can be empty. After a clean stop there is only the one.

Both commands can run beside the service. The log lines to watch for are errors and warnings from
`aimart.credit`:

| it says | what to do |
|---|---|
| a payment for credit needs a person | Look the `link` beside it up in Moove's dashboard. Send the money back, or give the same credit with `credit give`. Then cancel the `order` beside it, and give back what the command says was left on that key too. |
| a payment came for a cancelled credit key | Send it back, unless you already did for the same `link`. |
| a payment came through a link that is no order's | Nothing, for another link of your own. Else somebody paid after their order was deleted, and their page tells them to write to you. |
| new, empty credit books are made | Nothing, the first time. After that, stop the service: it did not find its books, so everybody's credit seems gone. |
| no payment link | The `error` beside it says why. `http_401` or `http_403`: Moove refuses the API key, so set a new one. Otherwise check the Handle and the default wallet at Moove. |
| payments could not be looked up at Moove | `http_401` or `http_403` beside it: as above. "more paid links than one search reads": the search needs more pages (`MAX_PAGES` in `credit/moove.py`). Anything else: nothing, it asks again every minute. No order is deleted until Moove answers. |
| a webhook without Moove's signature was refused | Nothing, now and then: anybody can send one. With every payment: `AIMART_MOOVE_WEBHOOK_SECRET` is wrong. |
| a webhook from Moove could not be read | What Moove sends has changed, and `credit/moove.py` has to follow. Until then the timer finds the payments. |
| the credit books did not answer | Check the disk, and that no other program keeps the file locked. Calls with credit fail until then, and are not charged. |

## See it work

`python scripts/credit_demo.py` runs the real service on this machine with the stand-in for Moove
and an agent that buys credit and spends it. Open the page it prints and press the button. No
account, wallet or money is involved.

## Before it goes live

1. **A hosted database for the books.** Modal's storage has no file locks, and every deploy runs
   two copies of the service for a moment, so SQLite there could lose a payment. `Ledger`
   (`credit/ledger.py`) is the one class to replace.
2. **A first real payment.** What Moove sends was taken from its documentation, read on 29
   December 2026. A $1 purchase has to confirm the token and amount of a link, the exact form of
   both webhooks and their signature, and that a paid link is listed as `completed`, newest first.
3. **The seller's side:** a Moove account and key, the webhook endpoint, and a public name and
   contact.
4. **Legal advice** on selling prepaid credit, and on taking stablecoins, where the seller lives.
5. **An outside review of this code.** Until it is done, one payment stays at $5.
6. **The rest of the service:** pass the settings in the deploy, check that the host gives the
   service each caller's own address (the limit of 5 links a minute counts by it), add `credit/` to
   the weekly mutation run (`tool.mutmut` in `pyproject.toml`), and describe credit in the agents
   guide, the README and the listings.

## Known gaps

- The person needs crypto in a wallet. Moove also has links that are paid by card, for people who
  installed its app and verified their identity. They settle on Solana, and this version does not
  make them.
- The limit of 5 links a minute is per address, and people using the same chat app can share one.
- 20 links a minute in all protects Moove's own limit, so someone with many addresses could use
  them up and keep others from buying. Calls with existing credit, and x402, are not affected.
- Requests that open links on one key at the same moment can take it a few past the limit of 20.
- A payment that arrives more than two days after its link closed is not credited by itself. The
  page asks the person to write to the seller, and the log has the link it came through.
- If both webhooks of a payment are lost **and** Moove lists its link as anything but `completed`,
  the timer does not find it.
- Somebody who pays just as a link closes, and again on the new one, has paid twice. Both payments
  are credited: to one key if the agent sent its key when it asked for the new link, else each to
  its own.
- An MCP caller that hangs up while a tool runs is still charged when the tool succeeds. On REST it
  is not.
- A plain REST 402, for a call with no key, does not mention credit. `/openapi.json`, `/pricing`
  and `/llms.txt` do.
- Some chat and mail apps open a link, or rewrite it to pass through their own servers, and can see
  the key in it. The page also shows any key of the right form that its address holds, whether or
  not it is that order's.
- A key that an agent writes in pieces (`aic\_...`, or with a line break in it) is not recognised in
  what it tells the operator through `request_capability`, and stays readable in that report.
- A payment link on a Moove account with its own domain is not at `moove.xyz`, so this service
  refuses to show it.
- The timer reads ten paid links at a time, back to the oldest unpaid order. Some hundreds of
  payments in three days would mean dozens of requests a minute, of the 300 Moove allows.
- Another program that keeps the books locked for more than 5 seconds makes calls with credit
  answer 503, never charged. Several copies that start at once on books that do not exist yet can
  fail to start: start again.
- A refund is not recorded in the books, beyond the key being cancelled.
- The books keep every payment and charge for good, and nothing totals them for the owner yet.
